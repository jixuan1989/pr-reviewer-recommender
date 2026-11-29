# SPDX-License-Identifier: Apache-2.0
"""Tests that run the real `gh` CLI against an in-process fake GitHub.

They cover what a fake argv cannot: the body gh really sends (`reviewers[]`
has to serialize to an array), the output shape of `--paginate --jq`, how gh
reports HTTP errors, and the action's whole write path. Skipped when `gh` or
`bash` is not installed.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from reviewer_recommender import action, reviewlog
from reviewer_recommender.history import head_commit
from reviewer_recommender.reviewlog import (
    GhError,
    build_identity_index,
    fetch_merged_prs,
    gh_api,
    gh_json,
    gh_json_values,
    pr_files,
)
from fake_github import HEAD_SHA, FakeGitHub, merged_pr   # noqa: E402  (tests/ is on sys.path under pytest)
import test_workflows  # noqa: E402  (the lookup step, as the workflow spells it)

OWNER, NAME, NUMBER = "acme", "widgets", 7
REF = "2026-11-10T00:00:00Z"          # creation time of the PR under review
TIP_SHA = "ab" * 20                  # where the branch the pull request targets is at
COMMIT_DAY = "2026-10-01T00:00:00+00:00"
SLUG = f"repos/{OWNER}/{NAME}"
MARKER = action.MARKER

# Hands `gh api <endpoint>` to the fake server and leaves everything else
# (flags, field serialization, pagination, --jq) to the real CLI. Where that
# server is, the environment of the call says (GH_FAKE_API): so one file
# serves every test, and it stops rather than answer a call it is not told
# where to take. Written for a test at a time instead, it would work the same,
# only slower: on macOS a script takes a third of a second to run the first
# time after it was written, and milliseconds after that.
SHIM = """#!/usr/bin/env bash
real={real!r}
base="${{GH_FAKE_API:?}}"
args=(); skip=0; in_api=0; placed=0
for a in "$@"; do
  if (( skip )); then args+=("$a"); skip=0; continue; fi
  if (( in_api && ! placed )); then
    case "$a" in
      -X|-f|-F|-H|--jq|--input|--hostname|--cache|--field|--header|--raw-field) skip=1 ;;
      -*) ;;
      *) a="$base/$a"; placed=1 ;;
    esac
  fi
  [ "$a" = api ] && in_api=1
  args+=("$a")
done
exec "$real" "${{args[@]}}"
"""


@pytest.fixture(scope="session")
def gh_shim(tmp_path_factory):
    """The shim for `gh`, written once for the run and named as the step of
    the workflow calls it. Its directory holds it and nothing else, so that
    the directory goes ahead in PATH as it is."""
    gh, bash = shutil.which("gh"), shutil.which("bash")
    if not gh or not bash:
        pytest.skip("needs the gh CLI and bash")
    shim = tmp_path_factory.mktemp("shim") / "gh"
    shim.write_text(SHIM.format(real=gh), encoding="utf-8")
    shim.chmod(0o755)
    return shim


@pytest.fixture
def fake_gh(tmp_path, monkeypatch, gh_shim):
    server = FakeGitHub()
    base = server.start()
    config = tmp_path / "gh-config"
    config.mkdir()
    monkeypatch.setenv("GH_BIN", str(gh_shim))
    monkeypatch.setenv("GH_FAKE_API", base)
    # A dummy token, an empty config dir and the default host: the CLI must
    # not touch the developer's own gh login, and nothing here can reach
    # github.com anyway (every endpoint is rewritten to the fake server).
    monkeypatch.setenv("GH_TOKEN", "dummy-not-a-real-token")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "dummy-not-a-real-token")
    monkeypatch.setenv("GH_CONFIG_DIR", str(config))
    monkeypatch.setenv("GH_HOST", "github.com")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    # Set in every job of GitHub Actions: a comment would name the run there
    # (`RUN_LINE`), and no comment written here would be the text a test says.
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    monkeypatch.setattr(reviewlog.time, "sleep", lambda seconds: None)  # no back-off waits
    yield server
    server.stop()


def _no_writes(fake: FakeGitHub) -> list[tuple[str, str]]:
    """Requests other than reads and GraphQL queries (GraphQL is a POST)."""
    return [(method, path) for method, path, _ in fake.requests
            if method != "GET" and not path.endswith("graphql")]


# ---------- what gh sends and reports ----------

def test_reviewer_request_is_sent_as_an_array(fake_gh):
    endpoint = f"{SLUG}/pulls/{NUMBER}/requested_reviewers"
    for login in ("alice", "bob"):
        gh_api(["api", "-X", "POST", endpoint, "-f", f"reviewers[]={login}"])
    bodies = [body for _, body in fake_gh.calls("POST", "requested_reviewers")]
    assert bodies == [{"reviewers": ["alice"]}, {"reviewers": ["bob"]}]


def test_comma_joined_reviewers_is_the_rejected_string_form(fake_gh):
    """The original defect: `-f reviewers=a,b` posts a string; GitHub answers 422."""
    endpoint = f"{SLUG}/pulls/{NUMBER}/requested_reviewers"
    with pytest.raises(GhError) as info:
        gh_api(["api", "-X", "POST", endpoint, "-f", "reviewers=alice,bob"])
    # (the server sees the path without host)
    assert fake_gh.calls("POST", "requested_reviewers") == [(f"/{endpoint}", {"reviewers": "alice,bob"})]
    assert info.value.status == 422
    assert "is not an array" in action._reason(info.value)


def test_transient_errors_are_retried_client_errors_fail_fast(fake_gh):
    commits = ["api", "-X", "GET", f"{SLUG}/commits", "-f", "per_page=100", "-f", "page=1"]

    fake_gh.fail_queue.append(("commits", 500, 2))          # twice, then fine
    assert gh_json(commits) == []
    assert len(fake_gh.calls("GET", "commits")) == 3

    fake_gh.requests.clear()
    fake_gh.fail_queue.append(("commits", 403, 1))          # deterministic: no point in retrying
    with pytest.raises(GhError) as info:
        gh_json(commits)
    assert info.value.status == 403
    assert len(fake_gh.calls("GET", "commits")) == 1

    fake_gh.requests.clear()
    fake_gh.fail_queue.append(("commits", 429, 99))         # retryable, here forever
    with pytest.raises(GhError) as info:
        gh_json(commits)
    assert info.value.status == 429
    assert len(fake_gh.calls("GET", "commits")) == 3


def test_list_endpoints_must_not_take_f_fields(fake_gh):
    """`gh api --paginate <path> -f k=v` becomes a POST, which GitHub answers 404.
    That is why list calls put their parameters in the path."""
    with pytest.raises(GhError) as info:
        gh_json_values(["api", "--paginate", f"{SLUG}/pulls/{NUMBER}/files",
                        "-f", "per_page=100", "--jq", ".[] | {filename}"])
    assert info.value.status == 404
    assert fake_gh.calls("POST", "/files")


def test_big_file_lists_are_paged_completely(fake_gh):
    fake_gh.pull_files = [f"src/{i}.py" for i in range(250)]
    assert pr_files(OWNER, NAME, NUMBER) == fake_gh.pull_files
    assert len(fake_gh.calls("GET", f"/pulls/{NUMBER}/files")) == 3


def test_json_values_parse_one_object_per_line_and_whole_documents(fake_gh):
    fake_gh.comments = [{"id": i, "user": "u", "body": f"c{i}"} for i in range(5)]
    rows = gh_json_values(["api", "--paginate", f"{SLUG}/issues/{NUMBER}/comments",
                           "--jq", ".[] | {id, body}"])
    assert rows == [{"id": i, "body": f"c{i}"} for i in range(5)]
    # without `--jq`: one whole JSON document per page
    pages = gh_json_values(["api", "--paginate", f"{SLUG}/issues/{NUMBER}/comments?per_page=2"])
    assert [c["id"] for page in pages for c in page] == list(range(5))


def test_gh_error_keeps_the_first_words_of_the_invocation_only(fake_gh):
    with pytest.raises(GhError) as info:
        gh_api(["api", "-X", "POST", f"{SLUG}/pulls/{NUMBER}/requested_reviewers",
                "-f", "reviewers=alice,bob"], retries=1)
    assert info.value.cmd == "gh api -X POST"
    assert "alice,bob" in info.value.stderr      # the API's answer is kept ...
    assert "alice,bob" not in info.value.cmd     # ... but the payload is not echoed as a command


def test_the_shim_stops_when_it_is_not_told_where_the_fake_server_is(fake_gh, monkeypatch):
    """One shim serves every test, so where to take a call comes from the
    environment of the call. Without that the shim stops: the call is not
    passed on to the real CLI, and nothing is asked of the server."""
    monkeypatch.delenv("GH_FAKE_API")
    with pytest.raises(GhError) as info:
        gh_api(["api", "-X", "GET", f"{SLUG}/pulls/{NUMBER}/files"], retries=1)
    assert "GH_FAKE_API" in info.value.stderr
    assert fake_gh.requests == []


# ---------- the lookup step of the workflow_run example, through the real gh ----------
# Which pull request started a signal run: the step reads the run, then asks for
# the pull requests whose head is the branch the run was on. Its reading of what
# comes back is put to the proof in test_workflows.py, against lines written by
# hand; here the real `gh` brings them, through the workflow's own jq filter,
# from what the API answers. The stand-in lists every pull request it holds,
# whatever the filters say — what the step asked for is read off its requests.

RUN_ID = "123"                                      # the signal run the step is given
RUN_CREATED = "2026-11-26T12:00:00Z"                # when it was created
OTHER_SHA = "f" * 40                                # a head commit that is not the run's
LISTING_FAILED = "::error::could not list the pull requests whose head is the branch the run was on"


def _pull(number, state, sha, branch="feature/x", head="someone/fork", closed_at=None,
          created_at="2026-11-25T12:00:00Z", merged_at=None) -> dict:
    """A pull request as the listing gives it. `head` is the owner and the name
    of the repository its head is in; none for one whose fork is gone."""
    owner, _, name = (head or "").partition("/")
    repo = {"owner": {"login": owner}, "name": name} if head else None
    return {"number": number, "state": state, "merged_at": merged_at, "closed_at": closed_at,
            "created_at": created_at, "head": {"sha": sha, "ref": branch, "repo": repo}}


def _lookup(fake_gh, tmp_path, run=None, run_id=RUN_ID, head_sha=HEAD_SHA):
    """Run the find job's step as the workflow spells it — `bash -e`, the real
    `gh` through the shim — for the signal run `run_id` on `head_sha` of
    someone/fork:feature/x. Returns the process and what it wrote to GITHUB_OUTPUT."""
    script = tmp_path / "lookup.sh"
    script.write_text("\n".join(test_workflows._run_scripts(test_workflows._lookup_step())) + "\n",
                      encoding="utf-8")
    output = tmp_path / "output"
    fake_gh.runs[int(run_id)] = run or {"id": int(run_id), "head_sha": HEAD_SHA, "head_branch": "feature/x",
                                        "head_repository": {"full_name": "someone/fork"},
                                        "created_at": RUN_CREATED}
    proc = subprocess.run(
        [shutil.which("bash"), "-e", str(script)],
        # The shim's directory ahead in PATH: it holds the shim and nothing else.
        env={**os.environ, "PATH": f"{Path(os.environ['GH_BIN']).parent}:/usr/bin:/bin",
             "REPO": f"{OWNER}/{NAME}", "RUN_ID": run_id,
             "HEAD_SHA": head_sha, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True)
    return proc, output.read_text(encoding="utf-8") if output.exists() else ""


def _pages(fake_gh) -> list[tuple[str, dict]]:
    """(raw query, decoded query) of each page of the listing the step asked for."""
    return [(path.split("?", 1)[1], parse_qs(urlparse(path).query))
            for path, _ in fake_gh.calls("GET", f"/{SLUG}/pulls?")]


def test_lookup_step_reads_the_run_then_lists_by_its_head(fake_gh, tmp_path):
    """Two calls, both GET. The head asked for is the owner of the repository
    the run's head is in and the branch the run was on, as the run names them:
    one query parameter, encoded whatever the branch name holds. Open, closed
    and merged pull requests are listed alike, and the step weighs each line
    as it reads it."""
    branch = "feature/x#1&=(a)+b%20c"
    run = {"id": int(RUN_ID), "event": "pull_request", "head_sha": HEAD_SHA, "head_branch": branch,
           "head_repository": {"full_name": "SomeOne/Fork"}, "created_at": RUN_CREATED}
    before = "2026-11-25T13:00:00Z"
    fake_gh.open_prs = [
        _pull(7, "closed", OTHER_SHA, branch=branch, closed_at=before),          # closed before it, at another head
        _pull(8, "closed", OTHER_SHA, branch=branch, closed_at=before, merged_at=before),   # merged before it
        _pull(9, "open", HEAD_SHA, branch="feature/y"),                          # the commit on another branch
        _pull(10, "closed", OTHER_SHA, branch=branch, head=None, closed_at=before),   # a fork that is gone
        _pull(12, "open", HEAD_SHA, branch=branch, head="other/fork"),           # … nor the commit from another fork
        _pull(42, "open", HEAD_SHA, branch=branch, head="SomeOne/Fork"),         # GitHub does not mind the case
    ]
    proc, output = _lookup(fake_gh, tmp_path, run=run)
    assert (proc.returncode, output, proc.stdout, proc.stderr) == (0, "number=42\n", "", "")
    assert [(m, path.split("?")[0]) for m, path, _ in fake_gh.requests] == [
        ("GET", f"/{SLUG}/actions/runs/{RUN_ID}"), ("GET", f"/{SLUG}/pulls")]
    [(raw, query)] = _pages(fake_gh)
    assert query == {"head": [f"SomeOne:{branch}"], "state": ["all"], "per_page": ["100"]}
    # Whatever the branch name holds, it makes one parameter and no more.
    assert re.fullmatch(r"[A-Za-z0-9._~+%-]*", re.search(r"(?:^|&)head=([^&]*)", raw)[1])


@pytest.mark.parametrize("listed, count", [
    ([_pull(42, "open", OTHER_SHA)], 1),            # pushed to again: listed, with the head it has now
    ([], 0),                                        # the branch is gone, and nothing has that head
])
def test_lookup_step_asks_once_and_says_when_no_pull_request_has_the_head(fake_gh, tmp_path, listed, count):
    fake_gh.open_prs = listed
    proc, output = _lookup(fake_gh, tmp_path)
    said = ("no pull request that was open when the run was created has the head commit of the run now, on the "
            f"branch the run was on, among the {count} the listing listed: nothing to recommend")
    assert (proc.returncode, output, proc.stderr) == (0, "number=\n", "")
    assert proc.stdout.rstrip("\n") == said
    assert len(_pages(fake_gh)) == 1                # asked once, whatever came back


def test_lookup_step_leaves_two_alone_when_another_was_open_on_the_branch_when_the_run_was_created(fake_gh, tmp_path):
    """Through the real `gh` and the workflow's own jq filter. Another pull
    request was open on the branch when the run was created and has another
    head now: pushed to since, merged since, or its fork gone. It may be the
    one that started the run — the listing gives each head as it is now, and
    cannot tell — so it is a candidate all the same. Two, or more: none is
    named, and the one with the head commit of the run is not written to."""
    later = "2026-11-26T12:00:01Z"
    fake_gh.open_prs = [
        _pull(7, "open", OTHER_SHA),                                    # pushed to again since the run
        _pull(8, "closed", OTHER_SHA, closed_at=later, merged_at=later),   # merged since
        _pull(10, "open", HEAD_SHA, head=None),                         # a fork that is gone
        _pull(42, "open", HEAD_SHA),
    ]
    proc, output = _lookup(fake_gh, tmp_path)
    said = ("several pull requests on the branch the run was on may be the one that started the run: "
            "#7, #8, #10, #42 — with the head commit of the run now: #10, #42. "
            "Nothing tells which one did, nothing to recommend")
    assert (proc.returncode, output, proc.stderr) == (0, "number=\n", "")
    assert proc.stdout.rstrip("\n") == said and len(_pages(fake_gh)) == 1


def test_lookup_step_names_nobody_when_the_one_pull_request_does_not_say_where_its_head_is(fake_gh, tmp_path):
    """Alone on the branch, with the head commit of the run, and its fork gone:
    the listing does not say which repository its head is in, so whether it is
    the run's. Not named, and said so."""
    fake_gh.open_prs = [_pull(7, "closed", HEAD_SHA, head=None, closed_at="2026-11-26T12:00:01Z")]
    proc, output = _lookup(fake_gh, tmp_path)
    said = ("the pull request with the head commit of the run on the branch the run was on (#7) does not say "
            "which repository its head is in: nothing to recommend")
    assert (proc.returncode, output, proc.stderr) == (0, "number=\n", "")
    assert proc.stdout.rstrip("\n") == said


AFTER_RUN = "2026-11-26T12:00:01Z"                    # a second after the run was created
BEFORE_RUN = "2026-11-25T13:00:00Z"                    # a day before it


@pytest.mark.parametrize("rival, heads", [
    # Opened after the run, and a rival whatever its state and its head now: the
    # times may be off, and it the one that started the run, with the other one
    # opened after it, on the branch brought back to the run's commit.
    pytest.param(_pull(7, "open", HEAD_SHA, created_at=AFTER_RUN), " #7, #42", id="opened-after-open-with-the-head"),
    pytest.param(_pull(7, "open", OTHER_SHA, created_at=AFTER_RUN), " #42", id="opened-after-open-another-head"),
    pytest.param(_pull(7, "closed", HEAD_SHA, created_at=AFTER_RUN, closed_at="2026-11-26T13:00:00Z"), " #7, #42",
                 id="opened-after-closed-with-the-head"),
    pytest.param(_pull(7, "closed", OTHER_SHA, created_at=AFTER_RUN, closed_at="2026-11-26T13:00:00Z"), " #42",
                 id="opened-after-closed-another-head"),
    # Closed before the run, at the head commit of the run still: as the one
    # would be, the times being off, closed right after it started the run and
    # before anything was pushed.
    pytest.param(_pull(7, "closed", HEAD_SHA, closed_at=BEFORE_RUN), " #7, #42", id="closed-before-with-the-head"),
    pytest.param(_pull(7, "closed", HEAD_SHA, head=None, closed_at=BEFORE_RUN), " #7, #42",
                 id="closed-before-fork-gone"),
])
def test_lookup_step_leaves_the_one_open_with_the_head_alone_when_a_rival_is_on_the_branch(fake_gh, tmp_path, rival, heads):
    """Through the real `gh` and the workflow's own jq filter. One pull request
    open now, at the head commit of the run, and open when the run was
    created; and another that its times leave out, which may be the one all
    the same: the times come from another place than the run's own. Nothing
    tells, and alone the other would be named and written to. The ones with
    the head commit of the run now are named with it."""
    fake_gh.open_prs = [rival, _pull(42, "open", HEAD_SHA)]
    proc, output = _lookup(fake_gh, tmp_path)
    assert (proc.returncode, output, proc.stderr) == (0, "number=\n", "")
    assert proc.stdout.rstrip("\n") == test_workflows.SEVERAL.format(all="7, #42", heads=heads)
    assert len(_pages(fake_gh)) == 1


@pytest.mark.parametrize("other", [
    pytest.param(_pull(7, "open", HEAD_SHA, head="other/fork", created_at=AFTER_RUN), id="another-fork"),
    pytest.param(_pull(7, "open", HEAD_SHA, branch="feature/y", created_at=AFTER_RUN), id="another-branch"),
])
def test_lookup_step_names_the_one_when_the_other_is_on_another_branch_or_in_another_repository(fake_gh, tmp_path, other):
    """As above, where the other is not on the branch the run was on, or its head
    is not in the repository of the run's head: whatever its times say, it did
    not start the run. The stand-in lists it whatever the head asked for; the
    step leaves it out. The one left is named."""
    fake_gh.open_prs = [other, _pull(42, "open", HEAD_SHA)]
    proc, output = _lookup(fake_gh, tmp_path)
    assert (proc.returncode, output, proc.stdout, proc.stderr) == (0, "number=42\n", "", "")


@pytest.mark.parametrize("change, answered", [
    ({"head_branch": None}, f"{HEAD_SHA}  someone/fork {RUN_CREATED}"),           # said null of the branch
    ({"head_repository": None}, f"{HEAD_SHA} feature/x  {RUN_CREATED}"),         # … of the repository of its head
])
def test_lookup_step_fails_when_the_api_says_null_of_where_the_run_was(fake_gh, tmp_path, change, answered):
    """A field the API says null of comes back empty and in its place — through
    the real `gh` too — and the step fails on it before the listing is asked
    for. It says what it was answered, with a blank where each separator was:
    the log would not show the separators. Read as a name instead, null would
    be looked for, and nothing found — a green run with nothing recommended."""
    run = {"id": int(RUN_ID), "head_sha": HEAD_SHA, "head_branch": "feature/x",
           "head_repository": {"full_name": "someone/fork"}, "created_at": RUN_CREATED}
    run.update(change)
    proc, output = _lookup(fake_gh, tmp_path, run=run)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == f"::error::run {RUN_ID} does not say what it ran on; the API answered: {answered}"
    assert proc.stderr == ""
    assert [path for _, path, _ in fake_gh.requests] == [f"/{SLUG}/actions/runs/{RUN_ID}"]


@pytest.mark.parametrize("change, said", [
    ({"head_sha": 123}, "error: not a string"),                             # a number where a commit SHA is
    ({"head_branch": 5}, "error: not a string"),                            # … where a branch name is
    ({"head_repository": {"full_name": {"name": "fork"}}}, "error: not a string"),   # … where the repository of the head is
    ({"created_at": 1764158400}, "error: not a string"),                    # … where a time is
    ({"head_repository": "someone/fork"}, 'expected an object but got: string ("someone/fork")'),
])
def test_lookup_step_fails_when_the_api_says_a_field_of_the_run_in_another_shape_than_a_string(fake_gh, tmp_path,
                                                                                             change, said):
    """Through the real `gh`: jq fails on the field, which fails gh, which fails
    the step, before the listing is asked for. The filter of the step before
    wrote each field out as text, and a number or an object went by as a name:
    a branch called "5" would be looked for, and nothing found — a green run
    with nothing recommended."""
    run = {"id": int(RUN_ID), "head_sha": HEAD_SHA, "head_branch": "feature/x",
           "head_repository": {"full_name": "someone/fork"}, "created_at": RUN_CREATED}
    run.update(change)
    proc, output = _lookup(fake_gh, tmp_path, run=run)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == f"::error::could not read what run {RUN_ID} was"
    assert proc.stderr == said + "\n"                  # what gh says of a jq error: the error, and no more
    assert [path for _, path, _ in fake_gh.requests] == [f"/{SLUG}/actions/runs/{RUN_ID}"]


@pytest.mark.parametrize("page", ["{}", "null", '{"message": "Not Found"}', '"[]"', "0"])
def test_lookup_step_fails_on_a_page_that_comes_back_well_and_is_not_a_list(fake_gh, tmp_path, page):
    """The last page of the listing comes back well with what is not a list of
    pull requests. Not a thing seen from GitHub: checked for as everything else
    the step reads is. Through the real `gh`, jq fails on the page, which fails
    gh, which fails the step, and nobody is named. The page holds the one
    closed since the run was created, which may have started it; the one open
    with the commit of the run is on the page before, and the filter of the
    step before read an empty object as a page with nothing in it: it named
    that one."""
    later = "2026-11-26T12:00:01Z"
    fake_gh.open_prs = ([_pull(42, "open", HEAD_SHA)]
                        + [_pull(1000 + i, "open", OTHER_SHA, created_at=later) for i in range(99)]
                        + [_pull(8, "closed", HEAD_SHA, closed_at=later)])
    fake_gh.listing_as = {2: json.loads(page)}
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == LISTING_FAILED
    assert proc.stderr == "error: not an array\n"
    assert [query.get("page", ["1"])[0] for _, query in _pages(fake_gh)] == ["1", "2"]


@pytest.mark.parametrize("change, said", [
    ({"head": {"sha": HEAD_SHA, "ref": 7, "repo": {"owner": {"login": "someone"}, "name": "fork"}}},
     "error: not a string"),                               # its branch, in a number
    ({"number": "7"}, "error: not a whole number"),        # its number, in a string
    ({"number": None}, "error: not a whole number"),       # … or not said
    ({"state": ["open"]}, "error: not a string"),          # its state, in a list
    ({"head": "feature/x"}, 'expected an object but got: string ("feature/x")'),
])
def test_lookup_step_fails_when_the_listing_says_a_field_of_a_pull_request_in_another_shape_than_a_string(
        fake_gh, tmp_path, change, said):
    """Through the real `gh` and the workflow's own jq filter. One the listing
    says was opened after the run, at the head commit of the run, on the branch
    — a rival — with one of its fields in a shape that is neither a string nor
    null. jq fails on the line, which fails gh, which fails the step. The
    filter of the step before wrote the branch out as text: read as another
    branch, the rival was passed over, and the one other, with the head commit
    of the run, named."""
    later = "2026-11-26T12:00:01Z"
    rival = _pull(7, "open", HEAD_SHA, created_at=later)
    rival.update(change)
    fake_gh.open_prs = [_pull(42, "open", HEAD_SHA), rival]
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == LISTING_FAILED and proc.stderr == said + "\n"
    assert len(_pages(fake_gh)) == 1


def test_lookup_step_counts_a_pull_request_the_listing_has_on_two_pages_once(fake_gh, tmp_path):
    """The pages of the listing are asked for one after the other, and the
    listing moves on meanwhile: one opened then comes first, and every other
    goes down by one. The last of the first page is the one open with the
    commit of the run, and it is the first of the second page too. Counted
    twice, it would be two candidates, and none named. The rest are on another
    branch, which the stand-in lists whatever the head asked for."""

    def elsewhere(number):
        return _pull(number, "open", OTHER_SHA, branch="feature/y")
    fake_gh.open_prs = ([elsewhere(1000 + i) for i in range(99)] + [_pull(42, "open", HEAD_SHA)]
                        + [elsewhere(2000 + i) for i in range(50)])

    def one_opened_in_the_meantime(page):
        if page == 2:
            fake_gh.open_prs.insert(0, elsewhere(3000))
    fake_gh.on_listing_page = one_opened_in_the_meantime
    proc, output = _lookup(fake_gh, tmp_path)
    assert (proc.returncode, output, proc.stdout, proc.stderr) == (0, "number=42\n", "", "")
    pages = _pages(fake_gh)
    assert [query.get("page", ["1"])[0] for _, query in pages] == ["1", "2"]
    # The first page was cut before the listing moved on, the second after: the
    # one that was the last of the first is the first of the second.
    assert (fake_gh.open_prs[0]["number"], fake_gh.open_prs[100]["number"], fake_gh.open_prs[101]["number"]) == (
        3000, 42, 2000)


def test_lookup_step_fails_when_the_listing_says_two_things_of_one_pull_request(fake_gh, tmp_path):
    """As above, and the pull request that is on two pages was closed in the
    meantime. Read as one pull request, as it is the last time, the open one
    would be gone from the listing: a green run with nothing recommended. As
    it was the first time, it would be written to, closed since. The step
    fails, and says both lines."""

    def elsewhere(number):
        return _pull(number, "open", OTHER_SHA, branch="feature/y")
    fake_gh.open_prs = ([elsewhere(1000 + i) for i in range(99)] + [_pull(42, "open", HEAD_SHA)]
                        + [elsewhere(2000 + i) for i in range(50)])
    done = []

    def closed_in_the_meantime(page):
        if page == 2 and not done:                      # called before every page is cut; once is enough
            done.append(True)
            fake_gh.open_prs.insert(0, elsewhere(3000))
            the_one = fake_gh.open_prs[100]
            assert the_one["number"] == 42
            the_one.update(state="closed", closed_at=AFTER_RUN)
    fake_gh.on_listing_page = closed_in_the_meantime
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == "" and proc.stderr == ""
    row = test_workflows._row
    assert proc.stdout.rstrip("\n") == test_workflows.TWO_WAYS.format(
        met=row(42, "open", HEAD_SHA).replace(test_workflows.SEP, " "),
        again=row(42, "closed", HEAD_SHA, closed=AFTER_RUN).replace(test_workflows.SEP, " "))
    assert [query.get("page", ["1"])[0] for _, query in _pages(fake_gh)] == ["1", "2"]


@pytest.mark.parametrize("created", ["2026-02-29T12:00:00Z", "2026-13-01T12:00:00Z", "2026-11-26T12:60:00Z"])
def test_lookup_step_fails_when_the_run_says_it_was_created_at_a_time_there_is_not(fake_gh, tmp_path, created):
    """Through the real `gh`: a time of the shape of one, and in the calendar
    not. Told apart digit by digit, it would pass for a time later than any
    there is — and a pull request opened before the run for one opened after
    it, or the other way round. The step fails before the listing is asked
    for, as on a time not of the shape."""
    run = {"id": int(RUN_ID), "head_sha": HEAD_SHA, "head_branch": "feature/x",
           "head_repository": {"full_name": "someone/fork"}, "created_at": created}
    proc, output = _lookup(fake_gh, tmp_path, run=run)
    assert proc.returncode != 0 and output == "" and proc.stderr == ""
    answered = f"{HEAD_SHA} feature/x someone/fork {created}"
    assert proc.stdout.rstrip("\n") == f"::error::run {RUN_ID} does not say what it ran on; the API answered: {answered}"
    assert [path for _, path, _ in fake_gh.requests] == [f"/{SLUG}/actions/runs/{RUN_ID}"]


@pytest.mark.parametrize("change, line", [
    ({"state": "locked"}, test_workflows._row(8, "locked", OTHER_SHA)),             # not a state the API documents
    ({"merged_at": "2026-11-26T12:00:01Z"}, test_workflows._row(8, "open", OTHER_SHA, merged="yes")),
    ({"created_at": None}, test_workflows._row(8, "open", OTHER_SHA, opened="")),   # no time of opening
    ({"created_at": "2026-02-29T12:00:00Z"},                                        # … of the shape of one, and no time there is
     test_workflows._row(8, "open", OTHER_SHA, opened="2026-02-29T12:00:00Z")),
])
def test_lookup_step_fails_on_what_the_api_says_of_a_pull_request_that_is_not_as_expected(fake_gh, tmp_path,
                                                                                        change, line):
    """Through the real `gh` and the workflow's own jq filter. Another pull
    request that was open on the branch when the run was created, told of in a
    shape the step does not know: the step fails, and names nobody. Passed
    over as one that does not match, the other, with the head commit of the
    run, would be named."""
    other = _pull(8, "open", OTHER_SHA)
    other.update(change)
    fake_gh.open_prs = [_pull(42, "open", HEAD_SHA), other]
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == test_workflows._not_as_expected(line) and proc.stderr == ""
    assert len(_pages(fake_gh)) == 1


def test_lookup_step_reads_the_whole_listing_before_it_names_a_pull_request(fake_gh, tmp_path):
    """250 pull requests are listed: three pages, each asked for with the same
    head and state. The one open with the commit of the run is on the first
    page; the one closed since the run was created, which may have started it,
    is on the last. The rest are on another branch, which the stand-in lists
    whatever the head asked for. Read to the end there are two candidates, and
    none is named. Were the first page taken for the listing, the open one
    would be written to for the pull request that started the run."""
    later = "2026-11-26T12:00:01Z"
    fake_gh.open_prs = ([_pull(42, "open", HEAD_SHA)]
                        + [_pull(1000 + i, "open", OTHER_SHA, branch="feature/y") for i in range(248)]
                        + [_pull(8, "closed", HEAD_SHA, closed_at=later)])
    proc, output = _lookup(fake_gh, tmp_path)
    said = ("several pull requests on the branch the run was on may be the one that started the run: #8, #42 — "
            "with the head commit of the run now: #8, #42. Nothing tells which one did, nothing to recommend")
    assert (proc.returncode, output, proc.stderr) == (0, "number=\n", "")
    assert proc.stdout.rstrip("\n") == said
    pages = _pages(fake_gh)
    assert [query.get("page", ["1"])[0] for _, query in pages] == ["1", "2", "3"]
    assert all(query["head"] == ["someone:feature/x"] and query["state"] == ["all"] for _, query in pages)


@pytest.mark.parametrize("failing_page", [2, 3])
def test_lookup_step_fails_when_a_page_of_the_listing_cannot_be_read(fake_gh, tmp_path, failing_page):
    """What was listed up to a page that failed is not the listing: the pull
    request that page has may be the one that started the run. So the step
    fails, and names nobody — not the open one it read before, though that is
    what the first page alone would have it name. The pages before the last
    hold none but others, opened after the run; the last, the one closed since
    the run was created."""
    later = "2026-11-26T12:00:01Z"
    fake_gh.open_prs = ([_pull(42, "open", HEAD_SHA)]
                        + [_pull(1000 + i, "open", OTHER_SHA, created_at=later) for i in range(298)]
                        + [_pull(8, "closed", HEAD_SHA, closed_at=later)])
    fake_gh.fail_queue.append((f"page={failing_page}", 502, 1))
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == LISTING_FAILED and proc.stderr != ""
    assert len(_pages(fake_gh)) == failing_page      # and it stopped there


@pytest.mark.parametrize("what, part, status, said", [
    ("the listing", f"/{SLUG}/pulls?head", 403, LISTING_FAILED),
    ("the listing", f"/{SLUG}/pulls?head", 502, LISTING_FAILED),
    ("the run", "actions/runs", 404, f"::error::could not read what run {RUN_ID} was"),
])
def test_lookup_step_fails_when_the_api_will_not_answer(fake_gh, tmp_path, what, part, status, said):
    """A call that fails ends the step with an error. It must not read as "no
    pull request": that would skip the recommendation and leave a green run."""
    fake_gh.fail_queue.append((part, status, 1))
    proc, output = _lookup(fake_gh, tmp_path)
    assert proc.returncode != 0 and output == ""
    assert proc.stdout.rstrip("\n") == said and proc.stderr != ""
    if what == "the run":
        assert _pages(fake_gh) == []                # the listing was not even asked for


# ---------- reviewlog against the fake API ----------

def test_fetch_merged_prs_pages_and_completes_truncated_file_lists(fake_gh):
    fake_gh.merged = [merged_pr(i, "2026-01-01T00:00:00Z", "u", [f"f/{i}"]) for i in range(120)]
    big = fake_gh.merged[7]
    big["changedFiles"] = 150                      # GraphQL keeps only 100 of them
    fake_gh.merged_files[7] = [f"big/{i}" for i in range(150)]
    prs = fetch_merged_prs(OWNER, NAME, max_prs=120)
    assert [p["number"] for p in prs] == list(range(120))
    assert [f["path"] for f in prs[7]["files"]["nodes"]] == fake_gh.merged_files[7]
    assert len(fake_gh.calls("POST", "graphql")) == 3
    assert len(fake_gh.calls("GET", "/pulls/7/files")) == 2


def test_fetch_merged_prs_keeps_the_longer_of_the_two_lists_of_files(fake_gh):
    """The REST list is asked for where GitHub counts more files than GraphQL's
    first hundred. Shorter than those hundred, it is no better than they are:
    they are kept. (Either may still be short of the count — REST lists 3000 at
    most — and is used as it is.)"""
    files = [f"big/{i}" for i in range(150)]
    fake_gh.merged = [merged_pr(7, "2026-01-01T00:00:00Z", "u", files)]   # counts 150; GraphQL has the first 100
    fake_gh.merged_files[7] = files[:40]
    prs = fetch_merged_prs(OWNER, NAME)
    assert [f["path"] for f in prs[0]["files"]["nodes"]] == files[:100]
    assert len(fake_gh.calls("GET", "/pulls/7/files")) == 1


def test_fetch_merged_prs_freezes_the_sample_at_the_cutoff(fake_gh):
    """Newest first. PRs updated after the cutoff are skipped — and paging
    goes on past them instead of stopping at the first trimmed page."""
    t0 = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    fake_gh.merged = [merged_pr(i, "2025-12-01T00:00:00Z", "u", ["f"],
                                updated=(t0 + dt.timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ"))
                      for i in reversed(range(120))]         # 119 (newest) .. 0
    prs = fetch_merged_prs(OWNER, NAME, max_prs=100, updated_before=t0 + dt.timedelta(days=110))
    assert [p["number"] for p in prs] == list(range(109, 9, -1))
    assert len(fake_gh.calls("POST", "graphql")) == 3


def test_identity_index_scans_the_window_and_reports_truncation(fake_gh):
    fake_gh.commits = [{"login": "Alice", "email": "alice@x", "date": "2026-10-01T00:00:00Z"},
                       {"login": "bob", "email": "BOB@x", "date": "2026-10-02T00:00:00Z"},
                       {"login": "", "email": "ghost@x", "date": "2026-10-03T00:00:00Z"}] * 100
    idx = build_identity_index(OWNER, NAME, "2025-11-10T00:00:00+00:00", until=REF, max_commits=10000)
    assert idx.commits_scanned == 300 and not idx.truncated
    assert idx.resolve("Any Name <ALICE@x>") == "alice"      # by email, whatever the name
    assert idx.resolve("Any Name <bob@x>") == "bob"
    assert idx.resolve("Ghost <ghost@x>") is None
    assert idx.display("alice") == "Alice"
    query = parse_qs(urlparse(fake_gh.calls("GET", "commits")[0][0]).query)
    assert query["since"] == ["2025-11-10T00:00:00+00:00"] and query["until"] == [REF]
    assert "sha" not in query                                 # no ref given: the default branch

    cut = build_identity_index(OWNER, NAME, "2025-11-10T00:00:00+00:00", until=REF, max_commits=150)
    assert cut.commits_scanned == 150 and cut.truncated


def test_identity_index_can_be_built_from_another_branch_or_commit(fake_gh):
    """`sha` names the commit whose history git reads: the commits API lists the
    default branch unless it is told."""
    fake_gh.commits = [{"login": "alice", "email": "alice@x", "date": "2026-10-01T00:00:00Z"}]
    fake_gh.commits_by_ref["c0ffee"] = [{"login": "bob", "email": "bob@x", "date": "2026-10-02T00:00:00Z"}]
    since = "2025-11-10T00:00:00+00:00"
    idx = build_identity_index(OWNER, NAME, since, until=REF, ref="c0ffee")
    assert idx.commits_scanned == 1 and idx.resolve("Bob <bob@x>") == "bob"
    assert parse_qs(urlparse(fake_gh.calls("GET", "commits")[0][0]).query)["sha"] == ["c0ffee"]

    with pytest.raises(GhError) as info:                     # a ref GitHub does not know
        build_identity_index(OWNER, NAME, since, until=REF, ref="deadbeef")
    assert info.value.status == 404


def record(*logins: str, unconfirmed=()) -> str:
    """The last line of a comment of this action: `logins` asked for, and
    `unconfirmed` asked for without its being known to have landed."""
    return action._record_line(list(logins), unconfirmed)


@pytest.mark.parametrize("token_login, author", [
    ("github-actions", "github-actions[bot]"),   # GITHUB_TOKEN
    ("some-app", "some-app[bot]"),               # an App installation token
    ("alice", "Alice"),                          # a user's own token
])
def test_our_comments_are_told_by_github_s_answer_and_by_the_record(fake_gh, capsys, token_login, author):
    """With GITHUB_TOKEN every workflow of a repository writes as one account,
    and that account may edit and delete the comments of every account. So who
    wrote a comment is neither asked of `/user` (which answers 403 to that
    token) nor guessed from the author's name: GitHub says of each comment
    whether the account behind the token wrote it. That is not enough either:
    a comment is this action's when it also starts with our title and ends with
    our record."""
    fake_gh.token_login = token_login
    fake_gh.comments = [
        {"id": 1, "user": "someone", "body": MARKER + "\nunder our title, with a record\n\n" + record("alice")},
        *[{"id": 1000 + i, "user": "u", "body": f"filler {i}"} for i in range(120)],
        {"id": 2, "user": author, "body": MARKER + "\nold\n\n" + record("alice", "BobHu")},
        {"id": 3, "user": author, "body": "a plain comment of the same account"},
        {"id": 4, "user": "other-tool[bot]", "body": MARKER + "\ntheirs\n\n" + record("carol")},
        {"id": 5, "user": author, "body": action.OLD_MARKERS[0] + "\n旧内容"},
        {"id": 6, "user": author, "body": MARKER + "\nunder our title, without a record"},
        {"id": 7, "user": author, "body": MARKER + "\nthe record not at the end\n\n" + record("dave") + "\nsaid by hand"},
        # under the title an earlier version used: a record at its end does not make it this action's
        {"id": 8, "user": author, "body": action.OLD_MARKERS[0] + "\n旧内容\n\n" + record("dave")},
        # the part after `; unconfirmed:` is no list of logins: changed by hand, so none of it is relied on
        {"id": 9, "user": author, "body": MARKER + "\nunder our title\n\n"
                                         "<!-- pr-reviewer-recommender requested: alice; unconfirmed: who knows -->"},
    ]
    ours = action._our_comments(OWNER, NAME, NUMBER)
    assert [(c.id, c.record) for c in ours] == [(2, action.Record(requested=("alice", "bobhu")))]   # the 123rd; oldest first
    assert ours[0].body.startswith(MARKER)
    out = capsys.readouterr().out
    for said in (5, 6, 7, 8, 9):   # the token's, but not known to be this action's
        assert f"note: comment {said} is under a title of this action but is not known to be this " \
            "action's: left alone" in out
    assert "note: comment 1" not in out and "note: comment 3" not in out and "note: comment 4" not in out
    first, second = [body for _, body in fake_gh.calls("POST", "graphql")]
    assert len(fake_gh.calls("POST", "graphql")) == 2       # 128 comments, 100 on a page
    assert (first["owner"], first["name"], first["number"]) == (OWNER, NAME, NUMBER) and "after" not in first
    assert second["after"] == "100" and "viewerDidAuthor" in first["query"]


def test_our_comments_fails_rather_than_guesses_when_github_does_not_say_who_wrote(fake_gh):
    """Taken for "not the token's", such an answer would pass every comment for
    somebody else's, and each run would post one more."""
    fake_gh.comments = [{"id": 55, "user": "github-actions[bot]", "body": MARKER + "\n\n" + record()}]
    fake_gh.silent_on_author = True
    with pytest.raises(GhError) as info:
        action._our_comments(OWNER, NAME, NUMBER)
    assert "the answer on the comments of pull request 7 has no viewerDidAuthor" in str(info.value)


def test_our_comments_fails_rather_than_reads_the_same_page_over_and_over(fake_gh, monkeypatch):
    """A page that says there is a next one and does not say where it starts.
    Asked again from nowhere, the API would answer this same page."""
    asked = []

    def a_page(args):
        asked.append(args)
        assert len(asked) < 3, "the same page was asked for a third time"   # a loop, not an answer

        return {"data": {"repository": {"pullRequest": {"comments": {
            "pageInfo": {"hasNextPage": True, "endCursor": ""}, "nodes": []}}}}}

    monkeypatch.setattr(action, "graphql_json", a_page)
    with pytest.raises(GhError) as info:
        action._our_comments(OWNER, NAME, NUMBER)
    assert "the comments of pull request 7 do not say where the next page is" in str(info.value)
    assert len(asked) == 1


# ---------- the action, end to end ----------

def _commit(repo, author, email, path):
    path = repo / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
    who = dict(GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email,
               GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email,
               GIT_AUTHOR_DATE=COMMIT_DAY, GIT_COMMITTER_DATE=COMMIT_DAY)
    subprocess.run([*git, "commit", "-q", "-m", "c"],
                   env={**os.environ, **who}, check=True, capture_output=True)


def _workspace(repo) -> None:
    """Two Maven modules; commits as listed in AUTHORS."""
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "pom.xml").write_text("<project><modules><module>java/a</module>"
                                  "<module>java/b</module></modules></project>")
    for name, email, commits, _ in AUTHORS:
        for module, n in commits.items():
            for i in range(n):
                _commit(repo, name, email, f"{module}/{name}-{i}.java")


# git author name / email / commits per module / login the commits API reports
AUTHORS = [
    ("alice", "alice@x", {"java/a": 6}, "alice"),
    ("BobHu", "bob@x", {"java/b": 6}, "BobHu"),   # ties with alice; key "bobhu" sorts after
    ("carol", "carol@x", {"java/a": 1, "java/b": 1}, "carol"),
    ("dave", "dave@x", {"java/a": 5}, "dave"),     # the PR author: never a candidate
    ("eve", "eve@x", {"java/a": 3}, ""),           # no GitHub account: dropped, not @-mentioned
    ("ci[bot]", "ci@x", {"java/a": 6}, "ci[bot]"),  # a bot
]


@pytest.fixture
def scenario(fake_gh, tmp_path, monkeypatch):
    repo = tmp_path / "workspace"
    _workspace(repo)
    fake_gh.pull = {"number": NUMBER, "user": "dave", "created_at": REF,
                    "changed_files": 150, "requested_reviewers": []}
    fake_gh.pull_files = [f"java/a/F{i}.java" for i in range(120)] + \
                         [f"java/b/G{i}.java" for i in range(30)]
    fake_gh.commits = [{"login": login, "email": email, "date": "2026-10-01T00:00:00Z"}
                       for _, email, _, login in AUTHORS]
    fake_gh.commits.append({"login": "some-integration", "email": "app@x",   # a GitHub App
                            "date": "2026-10-01T00:00:00Z", "type": "Bot"})
    fake_gh.commits_by_ref[head_commit(repo)] = fake_gh.commits   # reachable from what is checked out
    fake_gh.tips = {"main": TIP_SHA, "release/2.0": TIP_SHA}     # where the branches it may target are at
    fake_gh.merged = [merged_pr(3, "2026-05-01T00:00:00Z", "frank", ["java/a/His.java"],
                                [("frank", "COMMENTED", "2026-05-02T00:00:00Z")])]
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{NAME}")
    monkeypatch.setenv("PR_NUMBER", str(NUMBER))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(repo))
    for name in ("TOP_N", "WINDOW_DAYS", "DRY_RUN", "REQUEST_REVIEWERS", "EVENT_PR_NUMBER"):
        monkeypatch.delenv(name, raising=False)
    return fake_gh


ORDER = ["alice", "bobhu", "carol"]
REQUESTED = "Reviews requested from @alice, @BobHu and @carol."


def _reviewers(body: str) -> list[str]:
    return [line.split("|")[1].strip() for line in body.splitlines() if line.startswith("| @")]


def _issue_writes(fake: FakeGitHub) -> list[tuple[str, str]]:
    """Writes to comments; the review requests are not among them."""
    return [(method, path) for method, path, _ in fake.requests if method != "GET" and "/issues/" in path]


def _at(fake: FakeGitHub, part: str) -> list[int]:
    """Where in the request log the requests whose path ends with `part` are."""
    return [i for i, (_, path, _) in enumerate(fake.requests) if path.split("?")[0].endswith(part)]


def _pr_readings(fake: FakeGitHub) -> list[int]:
    """Where in the request log the readings of the pull request are: one
    GraphQL request each, answered for the pull request and for where the
    branch it targets is at."""
    return [i for i, (method, path, body) in enumerate(fake.requests)
            if method == "POST" and path.endswith("graphql") and isinstance(body, dict)
            and "baseRef {" in body.get("query", "")]


def _pull_reads(fake: FakeGitHub) -> int:
    """How often the pull request itself was read."""
    return len(_pr_readings(fake))


def _first_write(fake: FakeGitHub) -> int:
    """Where in the request log the first write is: anything but a read or a
    GraphQL query."""
    return next(i for i, (method, path, _) in enumerate(fake.requests)
                if method != "GET" and not path.endswith("graphql"))


def _readings_before_the_writes(fake: FakeGitHub) -> int:
    """How often the pull request was read before anything was written: at the
    start, and after each reading of its files. Of the readings that follow a
    review request, before the next, none is among them."""
    return sum(i < _first_write(fake) for i in _pr_readings(fake))


def _asked(fake: FakeGitHub) -> list[str]:
    """Whom review was requested of on the run, in order."""
    return [body["reviewers"][0] for _, body in fake.calls("POST", "requested_reviewers")]


def _listings(fake: FakeGitHub) -> int:
    """How often the comments of the pull request were listed."""
    return sum("comments(first" in body.get("query", "") for _, _, body in fake.requests if isinstance(body, dict))


def _old(*logins: str, unconfirmed=()) -> dict:
    """A comment of this action, from an earlier run that asked `logins` — and
    could not confirm a request for `unconfirmed`."""
    return {"id": 55, "user": "github-actions[bot]",
            "body": MARKER + "\nthe earlier run\n\n" + record(*logins, unconfirmed=unconfirmed)}


def test_action_requests_each_reviewer_then_posts_a_comment_that_matches(scenario, capsys):
    assert action.main() == 0
    sent = [body for _, body in scenario.calls("POST", "requested_reviewers")]
    assert sent == [{"reviewers": [login]} for login in ORDER]     # one array per request
    assert len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert body.startswith(MARKER) and "This PR touches `java/a` and `java/b`." in body
    assert _reviewers(body) == ["@alice", "@BobHu", "@carol"]      # logins shown as GitHub spells them
    assert REQUESTED in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))  # whom it asked, for the next run
    for unwanted in ("@dave", "@eve", "@ci", "Low confidence", "dropped"):
        assert unwanted not in body                                     # diagnostics stay in the log
    out = capsys.readouterr().out
    assert "without a linked GitHub account dropped" in out
    # Read once at the start and once more right before the first request —
    # after the files were read and scored, and after it is known who has
    # reviewed: all that takes a while, in which the pull request can change —
    # and before each request that follows, who has reviewed first and the
    # pull request after it, the last reading before the request: a request
    # takes time too, and gh waits before it sends a failed one again. And once
    # more before the comment, which reports on the requests.
    files = _at(scenario, "/files")
    reviews = _at(scenario, "/reviews")
    readings = _pr_readings(scenario)
    asks = _at(scenario, "/requested_reviewers")
    assert len(readings) == 5 and len(reviews) == 3 and len(asks) == 3
    assert files[-1] < reviews[0] < readings[1] < asks[0] < reviews[1] < readings[2] < asks[1] \
        < reviews[2] < readings[3] < asks[2] < readings[4] \
        < _at(scenario, f"/issues/{NUMBER}/comments")[0]
    # One request a reading, for the pull request and for where its branch is
    # at: no reading of the branch on its own.
    assert _at(scenario, f"/pulls/{NUMBER}") == [] and len(scenario.calls("GET", "commits")) == 1


@pytest.mark.parametrize("of_the_event", ["", " ", str(NUMBER)], ids=["no_event_pull_request", "blank", "the_same"])
def test_action_goes_on_where_the_event_is_of_the_same_pull_request_or_of_none(scenario, monkeypatch, of_the_event):
    """The event's pull request is passed to the action as EVENT_PR_NUMBER:
    the event's own under pull_request and pull_request_target — the number
    given is it —, and nothing under workflow_run, where the workflow gives
    the number."""
    monkeypatch.setenv("EVENT_PR_NUMBER", of_the_event)
    assert action.main() == 0 and _asked(scenario) == ORDER


def test_action_refuses_a_pull_request_other_than_the_one_of_the_event(fake_gh, monkeypatch, capsys):
    """Under pull_request and pull_request_target the history on disk is that
    of the base of the pull request of the event, whatever number the workflow
    gives the action. Given another, the action would score it against
    another's branch, and end as if it had been made to target another branch
    since. Refused before anything is read, and both numbers named."""
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{NAME}")
    monkeypatch.setenv("PR_NUMBER", str(NUMBER + 1))
    monkeypatch.setenv("EVENT_PR_NUMBER", f" {NUMBER} ")
    assert action.main() == 2
    assert capsys.readouterr().err.startswith(
        f"error: PR_NUMBER is {NUMBER + 1}, and this run is of pull request {NUMBER}: ")
    assert fake_gh.requests == []


def test_action_honours_top_n(scenario, monkeypatch):
    monkeypatch.setenv("TOP_N", "2")
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == \
        [{"reviewers": ["alice"]}, {"reviewers": ["bobhu"]}]


def test_action_looks_identities_up_in_the_history_it_reads(scenario):
    """A pull request against a branch other than the default one. The commits
    API lists the default branch unless it is asked for a ref, so an author who
    only committed on the PR's base branch came out as "without a linked GitHub
    account" and was dropped (seen on a real run)."""
    head = head_commit(Path(os.environ["GITHUB_WORKSPACE"]))
    scenario.commits_by_ref[head] = scenario.commits                   # the base branch
    scenario.commits = [{"login": "dave", "email": "dave@x", "date": "2026-10-01T00:00:00Z"}]
    assert action.main() == 0
    # Of the reads of the commits, the one with a window is the identity scan.
    scanned = [path for path, _ in scenario.calls("GET", "commits") if "since=" in path]
    assert parse_qs(urlparse(scanned[0]).query)["sha"] == [head]
    assert _reviewers(scenario.comments[0]["body"]) == ["@alice", "@BobHu", "@carol"]


def test_action_reports_requests_that_failed(scenario):
    scenario.reject_reviewers = {"bobhu": 422}
    assert action.main() == 0
    assert len(scenario.calls("POST", "requested_reviewers")) == 3
    body = scenario.comments[0]["body"]
    assert ("Reviews requested from @alice and @carol. Could not request a review from @BobHu "
            "(Reviews may only be requested from collaborators. (HTTP 422)); "
            "add @BobHu in the Reviewers box.") in body
    assert REQUESTED not in body                    # never claims what did not happen
    assert body.endswith("\n" + record("alice", "carol"))   # BobHu was not asked: they are not on the record


@pytest.mark.parametrize("top_n, asked", [(3, ORDER), (4, ORDER + ["frank"])])
def test_action_lets_nobody_take_the_place_of_a_reviewer_who_was_refused(scenario, monkeypatch, top_n, asked):
    """The next in the ranking is not asked in the place of one GitHub refused,
    and is not named either: the recommendations were made before. The one
    refused takes no place in the record, so a later run has a place to give,
    to whoever ranks high enough then. With `top-n` 4 the fourth is asked for
    their own sake: they are a candidate, only not among the three."""
    repo = Path(os.environ["GITHUB_WORKSPACE"])
    for i in range(2):
        _commit(repo, "frank", "frank@x", f"java/a/frank-{i}.java")   # below carol: fourth
    scenario.commits_by_ref[head_commit(repo)] = scenario.commits + [
        {"login": "frank", "email": "frank@x", "date": "2026-10-01T00:00:00Z"}]
    monkeypatch.setenv("TOP_N", str(top_n))
    scenario.reject_reviewers = {"bobhu": 422}
    assert action.main() == 0
    assert [body["reviewers"][0] for _, body in scenario.calls("POST", "requested_reviewers")] == asked
    body = scenario.comments[0]["body"]
    assert _reviewers(body) == [f"@{login}" if login != "bobhu" else "@BobHu" for login in asked]
    assert "Could not request a review from @BobHu" in body
    assert body.endswith("\n" + record(*[login for login in asked if login != "bobhu"]))


def test_action_does_not_ask_twice_when_the_answer_to_a_review_request_was_lost(scenario, capsys):
    """GitHub made the request and the answer never arrived. Sent again blind,
    the person would be asked — and told — once more; so the list of requested
    reviewers is read first, and the person is on it. GitHub lists a login as
    its owner spells it, whatever case it was asked in: compared as spelled,
    the person would not be found there, and the request would be tried again
    after a wait — kept from it only by the reading of the pull request before
    the try again. Found at once, there is no wait and no such reading."""
    scenario.drop_answer = "requested_reviewers"
    scenario.requested_as = {"alice": "Alice", "bobhu": "BobHu", "carol": "Carol"}
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == \
        [{"reviewers": [login]} for login in ORDER]          # each asked once
    assert scenario.pull["requested_reviewers"] == ORDER
    assert REQUESTED in scenario.comments[0]["body"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "bobhu", "carol"))
    out = capsys.readouterr().out
    assert "note: the answer to the review request for @alice did not confirm it; GitHub lists them as requested" in out
    assert "was not to be found as soon as" not in out
    assert _pull_reads(scenario) == 5        # at the start, after the files, before two requests and the comment


def test_action_asks_again_when_a_review_request_did_not_land(scenario, monkeypatch):
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 1))   # the first try, for alice: not carried out
    assert action.main() == 0
    assert [body["reviewers"][0] for _, body in scenario.calls("POST", "requested_reviewers")] == \
        ["alice", "alice", "bobhu", "carol"]
    assert scenario.pull["requested_reviewers"] == ORDER and REQUESTED in scenario.comments[0]["body"]


def test_action_counts_a_request_that_landed_on_its_last_try_whose_answer_was_lost(scenario, monkeypatch, capsys):
    """Two tries answered 502 and not carried out; the third lands and its
    answer is lost. The list of requested reviewers is read after the last try
    as after the others: on it, the request is one that was made, and the
    comment says so. Taken for one that failed, the comment would send the
    author to ask somebody who was asked, and the record would leave them out,
    for the next run to ask again."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 2))              # the first two tries, for alice
    scenario.drop_answer, scenario.drop_after = "requested_reviewers", 2     # the third lands unseen
    assert action.main() == 0
    assert [body["reviewers"][0] for _, body in scenario.calls("POST", "requested_reviewers")] == \
        ["alice"] * 3 + ["bobhu", "carol"]
    assert scenario.pull["requested_reviewers"] == ORDER
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "Could not request" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))
    assert ("note: the answer to the review request for @alice did not confirm it; GitHub lists them as requested"
            in capsys.readouterr().out)


def test_action_does_not_ask_again_when_github_said_later_but_had_carried_the_request_out(scenario, monkeypatch, capsys):
    """GitHub carried the request out and answered 502. The list of requested
    reviewers is read after an answer of "later" as after none at all, and the
    person is on it: asked again, they would be told once more."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    real = scenario.route

    def route(method, path, body):
        if method == "POST" and "requested_reviewers" in path:
            scenario.pull["requested_reviewers"].extend(body["reviewers"])   # GitHub did it ...
            return 502, {"message": "injected 502"}, ""                      # ... and said "later"
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 0
    assert [body["reviewers"][0] for _, body in scenario.calls("POST", "requested_reviewers")] == ORDER   # once each
    assert scenario.pull["requested_reviewers"] == ORDER
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "Could not request" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))
    assert capsys.readouterr().out.count("did not confirm it; GitHub lists them as requested") == 3


def test_action_fails_when_it_cannot_tell_whether_a_review_request_landed(scenario, monkeypatch, capsys):
    """The request got no answer that settles it, and the list of requested
    reviewers cannot be read: not known either way, so the request is not
    repeated and nothing is claimed. The run fails on that; the next run finds
    the person on the list, or asks then."""
    scenario.fail_queue.append(("requested_reviewers", 502, 1))

    def unreadable(*_):
        raise GhError(["api", "pulls"], "connection reset by peer")

    monkeypatch.setattr(action, "_requested", unreadable)
    assert action.main() == 1
    assert len(scenario.calls("POST", "requested_reviewers")) == 1
    assert scenario.comments == [] and scenario.pull["requested_reviewers"] == []
    out, err = capsys.readouterr()
    assert ("review request for @alice: it is not known whether the request landed, and the list of requested "
            "reviewers could not be read to tell (connection reset by peer)") in err
    assert "on this run from" not in err          # nobody was asked before that one: nobody to name


def test_action_says_whom_it_asked_when_it_cannot_tell_whether_a_request_landed(scenario, monkeypatch, capsys):
    """As above, on the second request: the first was made, and no comment
    follows to record it. The log names the one known to be asked; the one in
    doubt is named by the error."""
    scenario.drop_answer, scenario.drop_after = "requested_reviewers", 1

    def unreadable(*_):
        raise GhError(["api", "pulls"], "connection reset by peer")

    monkeypatch.setattr(action, "_requested", unreadable)
    assert action.main() == 1
    assert len(scenario.calls("POST", "requested_reviewers")) == 2
    assert scenario.comments == []
    out, err = capsys.readouterr()
    assert ("note: reviews were requested on this run from @alice; they are on no record, and the next run "
            "finds them on the pull request's list of requested reviewers") in err
    assert "review request for @bobhu: it is not known whether the request landed" in err
    assert "on this run from" not in out


def test_action_names_those_it_could_not_confirm_when_it_cannot_tell_whether_a_request_landed(
        scenario, monkeypatch, capsys):
    """The request for alice got no answer that confirms it, and the list said
    each time that it did not land — it may have landed late all the same. The
    next request, for BobHu, leaves it not known either way, and that ends the
    run. No comment follows, so the log names alice as well: they may have been
    asked, and nothing holds their place."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 3))            # alice: three tries, none carried out
    scenario.drop_answer, scenario.drop_after = "requested_reviewers", 3   # BobHu's: carried out, not answered
    real, listings = action._requested, []

    def requested(*args):
        if len(listings) < 5:            # after each of alice's tries, and after each wait before the next ...
            listings.append(1)
            return real(*args)
        raise GhError(["api", "pulls"], "connection reset by peer")   # ... and not after BobHu's

    monkeypatch.setattr(action, "_requested", requested)
    assert action.main() == 1
    assert scenario.comments == []
    err = capsys.readouterr().err
    assert ("review request for @bobhu: it is not known whether the request landed, and the list of requested "
            "reviewers could not be read to tell (connection reset by peer)") in err
    assert ("note: it is not known whether the review request for @alice reached GitHub (injected 502 (HTTP 502)); "
            "they are on no record, and the next run goes by the pull request's list of requested reviewers for them"
            ) in err
    assert "on this run from" not in err          # nobody is known to have been asked on this run


def test_action_exits_nonzero_when_the_comment_cannot_be_posted(scenario, capsys):
    scenario.comment_status = 403                   # e.g. a fork PR on `pull_request`
    scenario.reject_reviewers = dict.fromkeys(ORDER, 403)
    assert action.main() == 1
    err = capsys.readouterr().err
    assert "(HTTP 403)" in err and "pull_request_target" in err
    assert scenario.comments == []
    # A refusal is an answer, not a lost one: asked once.
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]


def test_action_says_whom_it_asked_when_the_comment_cannot_be_posted(scenario, capsys):
    """The API refused the comment: the reviewers asked for are on no record,
    and the log names them."""
    scenario.comment_status = 403
    assert action.main() == 1
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; they are on no record, "
            "and the next run finds them on the pull request's list of requested reviewers"
            in capsys.readouterr().err)


def test_action_names_those_it_could_not_confirm_when_the_comment_cannot_be_posted(scenario, monkeypatch, capsys):
    """The API refused the comment: the reviewers asked for, and those whose
    request this run could not confirm, are on no record. The log names both."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    scenario.comment_status = 403
    assert action.main() == 1
    assert scenario.comments == []
    err = capsys.readouterr().err
    assert ("note: reviews were requested on this run from @alice and @carol; they are on no record, and the next "
            "run finds them on the pull request's list of requested reviewers") in err
    assert ("note: it is not known whether the review request for @bobhu reached GitHub (Reviews may only be "
            "requested from collaborators. (HTTP 502)); they are on no record, and the next run goes by the pull "
            "request's list of requested reviewers for them") in err


def test_action_says_whom_it_asked_when_it_cannot_edit_its_comment(scenario, capsys):
    """Reviewers asked for, then the API refuses to let the earlier comment be
    edited: this run's comment is known not to be up, whatever may be up from
    an earlier run. The log names them and says they are on no record."""
    scenario.comments = [_old()]
    scenario.comment_status = 403                  # the API refuses to let the comment be edited
    assert action.main() == 1
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")]
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; they are on no record, "
            "and the next run finds them on the pull request's list of requested reviewers"
            in capsys.readouterr().err)


def test_action_comment_only_mode(scenario, monkeypatch):
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    scenario.comments = [_old("alice")]                  # an earlier run, with requests on
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    assert scenario.calls("GET", "/reviews") == []       # nobody is to be asked: who reviewed is not read
    assert _pull_reads(scenario) == 2                    # and the pull request is not read again for them
    body = scenario.comments[0]["body"]
    assert _reviewers(body) == ["@alice", "@BobHu", "@carol"]
    assert "No review was requested (`request-reviewers: false`)." in body
    assert "Reviews requested from" not in body
    assert body.endswith("\n" + record("alice"))         # whom an earlier run asked stays on the record


def test_action_dry_run_writes_nothing(scenario, monkeypatch, capsys):
    monkeypatch.setenv("DRY_RUN", "true")
    scenario.comments = [_old("alice")]
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == [_old("alice")]
    out = capsys.readouterr().out
    assert "Would request reviews from @BobHu and @carol." in out     # alice: asked by the earlier run
    printed = out.split("--- comment ---\n")[1].split("\n---------------")[0]
    assert printed.endswith("\n" + record("alice", "bobhu", "carol"))  # the record it would have written
    assert "dry-run: nothing was posted" in out
    assert _pull_reads(scenario) == 2


# ---------- whose comment is edited ----------

def test_action_updates_its_earlier_comment_in_place(scenario):
    scenario.comments = [_old("alice")]
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")]
    assert [(c["id"], c["user"]) for c in scenario.comments] == [(55, "github-actions[bot]")]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol." in body     # alice was asked by the earlier run
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))


def test_action_leaves_a_comment_of_an_earlier_version_alone(scenario, capsys):
    """Comments posted before 2026-11-26 start with the Chinese title and carry
    no record. Nothing says they are this action's — who wrote them does not,
    as that is the account of every workflow of the repository. The
    recommendation goes up as a new comment next to it, and the log says which
    one was left alone."""
    old = action.OLD_MARKERS[0] + "\n旧内容"
    scenario.comments = [{"id": 56, "user": "github-actions[bot]", "body": old}]
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert [(c["id"], c["body"]) for c in scenario.comments][:1] == [(56, old)]
    assert "note: comment 56 is under a title of this action but is not known to be this action's: " \
        "left alone" in capsys.readouterr().out


def test_action_leaves_one_comment_when_overlapping_runs_posted_two(scenario, capsys):
    """Two runs of one pull request that overlapped each found no comment of
    theirs and each posted one. The next run edits the newer and takes out the
    older; what other people wrote stays."""
    scenario.comments = [_old("alice"),
                         {"id": 90, "user": "someone", "body": "a person's comment in between"},
                         {**_old("bobhu"), "id": 56}]
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/56"),
                                       ("DELETE", f"/{SLUG}/issues/comments/55")]
    assert [c["id"] for c in scenario.comments] == [90, 56]
    assert "took out recommendation comment 55, left behind by an earlier run" in capsys.readouterr().out
    assert scenario.comments[-1]["body"].endswith("\n" + record("alice", "bobhu", "carol"))


def test_action_touches_no_comment_but_its_own(scenario, capsys):
    """The token may edit and delete the comments of every account — GitHub lets
    those who may write to a repository moderate — so it is not GitHub that
    keeps this action off other comments. One that merely carries our title is
    left as it is: another account's, even with a record like ours in it; and
    one written by the same account for another workflow, which has no record.
    A new comment is posted instead."""
    theirs = MARKER + "\ntheirs, down to a record like ours\n\n" + record("alice")
    other_workflow = MARKER + "\nwritten by the same account, for another workflow"
    scenario.comments = [{"id": 55, "user": "someone", "body": theirs},
                         {"id": 56, "user": "github-actions[bot]", "body": other_workflow}]
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert [(c["id"], c["body"]) for c in scenario.comments][:2] == [(55, theirs), (56, other_workflow)]
    assert len(scenario.comments) == 3 and scenario.comments[2]["body"].startswith(MARKER)
    out = capsys.readouterr().out
    assert "note: comment 56 is under a title of this action" in out      # the other workflow's
    assert "note: comment 55" not in out                                   # somebody else's: not our business


@pytest.mark.parametrize("how", ["refused", "no answer on the author"])
def test_action_writes_nothing_when_it_cannot_tell_its_comments_from_other_ones(scenario, capsys, how):
    """Reviewers are requested before the comment is posted. Were the comments
    not told apart, the next run would post one more, and the one after."""
    scenario.comments = [_old("alice")]
    if how == "refused":
        scenario.query_status = lambda query: 403 if "comments(first" in query else None
    else:
        scenario.silent_on_author = True
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == [_old("alice")]
    err = capsys.readouterr().err
    assert ("(HTTP 403)" in err if how == "refused" else "has no viewerDidAuthor" in err)


# ---------- the edit ----------

def test_action_posts_again_when_its_comment_vanished_before_it_could_be_edited(scenario, capsys):
    """Listed, then deleted by somebody in the moment before the edit. GitHub
    said so, so the recommendation goes up as a new comment."""
    scenario.comments = [_old()]
    scenario.fail_queue.append(("issues/comments/55", 404, 1))
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55"),
                                       ("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert scenario.comments[-1]["id"] == 100 and REQUESTED in scenario.comments[-1]["body"]
    out = capsys.readouterr().out
    assert "note: recommendation comment 55 is gone since it was listed" in out
    assert "note: no comment of this action is left on the pull request; posting a new one" in out


@pytest.mark.parametrize("older", [[_old()], [{**_old(), "id": 53}, _old()]],
                         ids=["two-comments", "three-comments"])
def test_action_edits_the_comment_that_is_left_when_a_newer_one_is_gone(scenario, capsys, older):
    """Of the comments runs that overlapped left behind, the newest is gone
    since they were listed. The next one is edited: a new comment next to the
    one that is left would be two again. Those older than it are taken out, as
    before; the one found gone is not asked for a second time."""
    left = older[-1]
    scenario.comments = [*older, {**_old(), "id": 56}]
    scenario.fail_queue.append(("issues/comments/56", 404, 1))
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/56"),
                                       ("PATCH", f"/{SLUG}/issues/comments/{left['id']}")] + \
        [("DELETE", f"/{SLUG}/issues/comments/{old['id']}") for old in older[:-1]]
    assert [c["id"] for c in scenario.comments] == [left["id"], 56]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "bobhu", "carol"))
    assert scenario.comments[1]["body"] == _old()["body"]      # gone, as far as the action knows: not touched
    out = capsys.readouterr().out
    assert "note: recommendation comment 56 is gone since it was listed" in out
    assert f"updated recommendation comment {left['id']} in place" in out and "posting a new one" not in out


def test_action_fails_rather_than_edit_an_older_comment_when_the_newest_may_carry_the_text_already(scenario, capsys):
    """The newest could not be edited, and the answers say nothing either way.
    It may carry this run's text already: to edit an older one as well would
    make two."""
    scenario.comments = [_old(), {**_old(), "id": 56}]
    scenario.fail_queue.append(("PATCH", 502, 99))
    assert action.main() == 1
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/56")] * 3
    assert [c["body"] for c in scenario.comments] == [_old()["body"]] * 2


def test_action_posts_no_second_comment_when_it_cannot_tell_whether_its_edit_landed(scenario, capsys):
    """The edit was sent three times and never answered. It may have landed: a
    new comment would then make two. The run fails instead, and the next run
    edits that comment."""
    scenario.comments = [_old()]
    scenario.fail_queue.append(("PATCH", 502, 99))
    assert action.main() == 1
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")] * 3
    assert [c["id"] for c in scenario.comments] == [55]
    err = capsys.readouterr().err
    assert "error:" in err and "(HTTP 502)" in err
    # The edit may have landed, and with it the record: the log does not claim there is none.
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; whether the comment that "
            "keeps the record was posted is not known: where it was not, they are on no record, and the next "
            "run finds them on the pull request's list of requested reviewers") in err


def test_action_names_those_it_could_not_confirm_when_its_comment_may_or_may_not_be_up(scenario, monkeypatch, capsys):
    """As above — the edit was sent three times and never answered — with one
    request this run could not confirm. Where the comment is up, that one is
    on its record as unconfirmed; where it is not, on none. The log says as
    much, and not that nothing is held for them."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    scenario.comments = [_old()]
    scenario.fail_queue.append(("PATCH", 502, 99))
    assert action.main() == 1
    assert ("note: it is not known whether the review request for @bobhu reached GitHub (Reviews may only be "
            "requested from collaborators. (HTTP 502)); whether the comment that keeps the record was posted is "
            "not known: where it was not, they are on no record, and the next run goes by the pull request's list "
            "of requested reviewers for them") in capsys.readouterr().err


def test_action_does_not_send_the_edit_again_when_it_landed_and_the_answer_was_lost(scenario, capsys):
    """The edit was carried out and the answer never arrived. It is looked for —
    the comment carries this run's text — and not sent again: sent again blind,
    it would be one too many whenever the one before had not landed."""
    scenario.comments = [_old()]
    scenario.drop_answer = "issues/comments/55"
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")]
    assert [c["id"] for c in scenario.comments] == [55] and REQUESTED in scenario.comments[0]["body"]
    assert "updated recommendation comment 55 in place (the answer to the request did not confirm it)" \
        in capsys.readouterr().out


def test_action_does_not_send_the_edit_again_when_the_comment_shows_its_new_text_after_a_while(
        scenario, monkeypatch, capsys):
    """As with the POST: the edit was carried out, the answer never arrived,
    and the listing right after still has the comment as it was. Listed once
    more after the wait, it carries this run's text: edited once."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.comments = [_old()]
    scenario.drop_answer = "issues/comments/55"
    real, listings = action._our_comments, []

    def ours(*args):
        listings.append(1)
        if len(listings) == 2:
            return [action.Comment(55, _old()["body"], action.Record((), ()))]   # the text as it was before the edit
        return real(*args)

    monkeypatch.setattr(action, "_our_comments", ours)
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")]
    out = capsys.readouterr().out
    assert "updated recommendation comment 55 in place (the answer to the request did not confirm it)" in out
    assert ("note: the edit of recommendation comment 55 was not to be found as soon as its answer went astray, "
            "and is after a while: taken as done") in out


@pytest.mark.parametrize("listing", [500, 403])
def test_action_does_not_send_the_edit_again_when_it_cannot_look_after_a_lost_answer(scenario, capsys, listing):
    """As with the POST: the answer to the edit was lost, and the comments
    cannot be listed to tell whether it landed. The edit is not sent again, and
    the run fails on its own error — not on a refusal to tell, which would
    have the comment known not to be up and those asked on no record, where it
    may carry the record of them."""
    scenario.comments = [_old()]
    scenario.query_status = _listings_fail_from_the_second(listing)
    scenario.drop_answer = "issues/comments/55"
    assert action.main() == 1
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")]
    assert REQUESTED in scenario.comments[0]["body"]         # the edit did land
    err = capsys.readouterr().err
    assert "error: could not list the comments to tell whether the edit of recommendation comment 55 landed" in err
    assert MAY_BE_UP in err and ON_NO_RECORD not in err
    last = err.rstrip("\n").splitlines()[-1]
    assert last.startswith("error: gh api -X PATCH failed") and f"(HTTP {listing})" not in last


def test_action_says_the_record_may_be_up_when_the_retry_of_its_edit_is_refused(scenario, capsys):
    """The first try of the edit got no answer and was not carried out; the
    second is refused. Of the first try that says nothing — sent again, it
    might make two comments — so the comment is looked at once more; it does
    not carry this run's text. The run fails on the first try's failure, and
    the log does not say that nobody is on a record."""
    scenario.comments = [_old("alice")]
    scenario.fail_queue.append(("PATCH", 502, 1))
    scenario.comment_status = 403
    assert action.main() == 1
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")] * 2
    assert scenario.comments == [_old("alice")]
    out, err = capsys.readouterr()
    assert ("note: the edit of recommendation comment 55 was sent again after an answer that did not confirm the "
            "try before, and was refused this time (Resource not accessible by integration (HTTP 403))") in out
    assert "error:" in err and "(HTTP 502)" in err
    assert ("note: reviews were requested on this run from @bobhu and @carol; whether the comment that keeps the "
            "record was posted is not known: where it was not, they are on no record, and the next run finds "
            "them on the pull request's list of requested reviewers") in err
    assert "; they are on no record, and the next run" not in err


def test_action_takes_its_edit_as_done_when_the_retry_is_refused_and_the_comment_carries_its_text_afterwards(
        scenario, capsys):
    """As above where the first try landed, and the listings after it — the one
    right after, the one after the wait — did not show it yet; the second try
    is refused. Listed again, the comment carries this run's text: edited once,
    and the run goes on."""
    scenario.comments = [_old()]
    scenario.drop_answer = "issues/comments/55"
    real, edited, hidden = scenario.route, [], []

    def route(method, path, body):
        status, payload, link = real(method, path, body)
        if method == "PATCH":
            edited.append(1)
        elif method == "POST" and edited and len(hidden) < 2:
            hidden.append(1)                 # the listings after the first try: the comment is not in them yet
            comments = payload["data"]["repository"]["pullRequest"]["comments"]
            comments["nodes"] = [n for n in comments["nodes"] if n["databaseId"] != 55]
            scenario.comment_status = 403    # the next PATCH is refused: the second try is
        return status, payload, link

    scenario.route = route
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")] * 2 and _listings(scenario) == 1 + 3
    assert [c["id"] for c in scenario.comments] == [55] and REQUESTED in scenario.comments[0]["body"]
    out = capsys.readouterr().out
    assert "updated recommendation comment 55 in place (the answer to the request did not confirm it)" in out
    assert "taken as done" not in out


# ---------- the post ----------

def test_action_does_not_post_twice_when_the_answer_to_its_comment_was_lost(scenario, capsys):
    """GitHub created the comment and the answer never arrived. Sent again, the
    POST would leave two from one job; so the comments are listed first, and
    one of this action's with exactly that body is the comment of this run."""
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert len(scenario.comments) == 1 and REQUESTED in scenario.comments[0]["body"]
    assert "posted recommendation comment 100 (the answer to the request did not confirm it)" \
        in capsys.readouterr().out


def test_action_sends_the_comment_again_when_the_first_try_did_not_land(scenario, capsys):
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 2
    assert len(scenario.comments) == 1
    assert "posted recommendation comment 100" in capsys.readouterr().out


def test_action_fails_when_the_comment_does_not_land_three_times(scenario, monkeypatch):
    waited = []
    monkeypatch.setattr(action.time, "sleep", waited.append)
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 99))
    assert action.main() == 1
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 3
    assert scenario.comments == []
    # after every try that got no answer, the last as well, and after each wait before the next
    assert _listings(scenario) == 1 + 2 * 2 + 1
    assert waited == [2, 4]                   # … and waited before each try that followed, the longer the later


def test_action_accepts_a_comment_that_landed_on_the_last_try_whose_answer_was_lost(scenario, capsys):
    """Not before the last try did it land, and that try's answer was lost:
    looked for after that try as after the others, it is the comment of this
    run. No fourth try."""
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 2))   # the first two tries
    scenario.drop_answer, scenario.drop_after = f"/issues/{NUMBER}/comments", 2      # the third lands unseen
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 3
    assert _listings(scenario) == 1 + 2 * 2 + 1   # as above: after the last try as well, and there it is
    assert "posted recommendation comment 100 (the answer to the request did not confirm it)" \
        in capsys.readouterr().out


def test_action_does_not_post_again_when_the_comment_shows_after_a_while(scenario, monkeypatch, capsys):
    """GitHub created the comment, the answer never arrived, and the listing
    right after has it not yet: what was written takes a moment to show. Sent
    again from there, it would be the first of two. Listed once more after the
    wait before the second try, it is there: posted once."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    real, listings = action._our_comments, []

    def ours(*args):
        listings.append(1)
        if len(listings) == 2:            # the listing right after the try whose answer was lost
            return []
        return real(*args)

    monkeypatch.setattr(action, "_our_comments", ours)
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert len(listings) == 3                   # looked for once more after the wait, and there it is
    assert len(scenario.comments) == 1 and REQUESTED in scenario.comments[0]["body"]
    assert ("note: the comment was not to be found as soon as its answer went astray, and is after a while: "
            "taken as done") in capsys.readouterr().out


def test_action_sends_the_comment_again_when_it_shows_neither_then_nor_after_a_while(scenario, monkeypatch, capsys):
    """Still not to be found after the wait: sent again, as after a try that was
    not carried out at all. That it was, and shows later still, is what is left
    open — GitHub took it, and this run cannot know."""
    waited = []
    monkeypatch.setattr(action.time, "sleep", waited.append)
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    real, listings = action._our_comments, []

    def ours(*args):
        listings.append(1)
        return [] if len(listings) == 2 or len(listings) == 3 else real(*args)

    monkeypatch.setattr(action, "_our_comments", ours)
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 2
    assert len(listings) == 3                    # looked for after the lost answer, and after the wait
    assert waited == [2]                         # the one wait, before the second try
    assert [c["id"] for c in scenario.comments] == [100, 101]      # GitHub took both: what is left open
    assert "taken as done" not in capsys.readouterr().out


def test_action_says_the_record_may_be_up_when_the_retry_of_its_comment_is_refused(scenario, capsys):
    """The first try of the comment got no answer and was not carried out; the
    second is refused. Of the first try that says nothing — sent again, it
    might make two comments — so the comment is looked for again; not there,
    neither right after nor after the wait nor after the refusal, the run fails
    on the first try's failure. The log says that those asked may be on a
    record, not that nobody is."""
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    scenario.comment_status = 403
    assert action.main() == 1
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 2
    assert scenario.comments == [] and _listings(scenario) == 1 + 3
    out, err = capsys.readouterr()
    assert ("note: the comment was sent again after an answer that did not confirm the try before, and was "
            "refused this time (Resource not accessible by integration (HTTP 403))") in out
    assert "error:" in err and "(HTTP 502)" in err
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; whether the comment that "
            "keeps the record was posted is not known: where it was not, they are on no record, and the next "
            "run finds them on the pull request's list of requested reviewers") in err
    assert "; they are on no record, and the next run" not in err


def test_action_takes_its_comment_as_posted_when_the_retry_is_refused_and_it_is_there_afterwards(scenario, capsys):
    """As above where the first try landed, and the listings after it — the one
    right after, the one after the wait — did not show it yet; the second try
    is refused. Listed again, it is there: posted once, and the run goes on."""
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    real, posted, hidden = scenario.route, [], []

    def route(method, path, body):
        status, payload, link = real(method, path, body)
        if method == "POST" and f"/issues/{NUMBER}/comments" in path:
            posted.append(1)
        elif method == "POST" and posted and len(hidden) < 2:
            hidden.append(1)                 # the listings after the first try: the comment is not in them yet
            comments = payload["data"]["repository"]["pullRequest"]["comments"]
            comments["nodes"] = [n for n in comments["nodes"] if not n["body"].startswith(MARKER)]
            scenario.comment_status = 403    # the next POST is refused: the second try is
        return status, payload, link

    scenario.route = route
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 2
    assert _listings(scenario) == 1 + 3 and len(scenario.comments) == 1
    assert REQUESTED in scenario.comments[0]["body"]
    out = capsys.readouterr().out
    assert "posted recommendation comment 100 (the answer to the request did not confirm it)" in out
    assert "taken as done" not in out


def _listings_fail_from_the_second(status: int):
    """For `scenario.query_status`: the comments are listed once, as before anything is
    written; every listing after that is answered with `status`."""
    seen = []

    def answer(query: str) -> int | None:
        if "comments(first" in query:
            seen.append(query)
            return status if len(seen) > 1 else None
        return None

    return answer


MAY_BE_UP = ("note: reviews were requested on this run from @alice, @bobhu and @carol; whether the comment that "
             "keeps the record was posted is not known: where it was not, they are on no record, and the next "
             "run finds them on the pull request's list of requested reviewers")
ON_NO_RECORD = "; they are on no record, and the next run"


@pytest.mark.parametrize("listing", [500, 403])
def test_action_does_not_post_again_when_it_cannot_look_after_a_lost_answer(scenario, capsys, listing):
    """The answer to the POST was lost, and the comments cannot be listed to
    tell whether it landed — the API broke down, or refused to tell: not known
    either way, so the POST is not repeated. The run fails on the POST's own
    error, whichever way the listing failed. Were a refusal to tell raised as
    it is, it would pass for a refusal to carry the comment: known not to be
    up, and those asked said to be on no record."""
    scenario.query_status = _listings_fail_from_the_second(listing)
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    assert action.main() == 1
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert len(scenario.comments) == 1                      # it did land
    err = capsys.readouterr().err
    assert "error: could not list the comments to tell whether the last try landed" in err
    # The comment is up, and with it the record. The action does not know: it says that, and
    # not that nobody is on the record.
    assert MAY_BE_UP in err and ON_NO_RECORD not in err
    last = err.rstrip("\n").splitlines()[-1]
    assert last.startswith("error: gh api -X POST failed") and f"(HTTP {listing})" not in last


# ---------- a comment an overlapping run left behind ----------

def test_action_goes_on_when_an_old_comment_cannot_be_taken_out(scenario, capsys):
    scenario.delete_status = 403
    scenario.comments = [_old(), {**_old(), "id": 56}]
    assert action.main() == 0                        # the comment of this run is up: that is what counts
    assert [c["id"] for c in scenario.comments] == [55, 56]
    assert scenario.comments[-1]["body"].startswith(MARKER) and REQUESTED in scenario.comments[-1]["body"]
    assert "warning: could not take out recommendation comment 55: " \
        "Resource not accessible by integration (HTTP 403)" in capsys.readouterr().out


def test_action_takes_a_missing_old_comment_as_taken_out(scenario, capsys):
    """Two runs that overlapped listed the same two comments and each went for
    the older one: the second of them finds it gone."""
    scenario.comments = [_old(), {**_old(), "id": 56}]
    scenario.fail_queue.append(("DELETE", 404, 1))
    assert action.main() == 0
    assert "recommendation comment 55 was gone already" in capsys.readouterr().out


@pytest.mark.parametrize("on_disk, targeted", [
    ("release/2.0", "release/2.0\u00a0"),
    ("release/2.0\u00a0", "release/2.0"),
])
def test_action_tells_the_branch_on_disk_from_one_with_a_blank_git_allows_at_its_end(
        scenario, monkeypatch, on_disk, targeted):
    """The branch on disk and the one the pull request targets differ by
    U+00A0 at the end of one of them: two branches, and the comment says
    which was read. Stripped of it, either name would pass for the other."""
    scenario.pull["base_ref"] = targeted
    scenario.tips[targeted] = TIP_SHA
    monkeypatch.setenv("BASE_REF", on_disk)
    assert action.main() == 0
    assert f"> ℹ️ Based on `{on_disk}`, not on `{targeted}`" in scenario.comments[0]["body"]


def test_action_names_the_branch_it_read_when_it_is_not_the_one_targeted(scenario, monkeypatch, capsys):
    """Under workflow_run the default branch is what is on disk, whatever branch
    the PR targets: the modules are looked up in that tree, and the commit
    history is that of that branch. The comment says so, and no more than that:
    the merged PRs the review records come from are the repository's."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    assert action.main() == 0
    lines = scenario.comments[0]["body"].splitlines()
    assert lines[:5] == [MARKER, "", "This PR touches `java/a` and `java/b`.", "",
                         "> ℹ️ Based on `main`, not on `release/2.0`, the branch this PR targets: "
                         "the modules and the commit history are those of `main`. "
                         "The review records are those of the whole repository."]
    assert "note: the pull request targets release/2.0 and main is what is on disk: " \
        "the modules and the history are those of the latter" in capsys.readouterr().out


@pytest.mark.parametrize("on_disk", [None, "release/2.0", " release/2.0 ", "  ", "\trelease/2.0\n"])
def test_action_adds_no_such_line_when_it_read_the_branch_targeted(scenario, monkeypatch, on_disk):
    """Not set (the action used on its own), the same branch, the same branch with
    blanks around it that git allows in no name, or blank: nothing to point
    out."""
    scenario.pull["base_ref"] = "release/2.0"
    if on_disk is not None:
        monkeypatch.setenv("BASE_REF", on_disk)
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert body.splitlines()[:4] == [MARKER, "", "This PR touches `java/a` and `java/b`.", ""]
    assert "Based on" not in body


HELD_RUN = ("No review was requested on this run: the reviewers above were chosen for `main`, and the pull request "
            "targets `release/2.0` (see the note above). Add them in the Reviewers box if they fit the change.")


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target", " pull_request_target "])
def test_action_requests_nobody_on_a_run_of_a_pull_request_event_that_read_another_branch(
        scenario, monkeypatch, event, capsys):
    """On pull_request and pull_request_target what is on disk is the base
    commit as the event had it, and a re-run keeps it. Where the pull request
    targets another branch now, it was made to since. Scored against a branch
    it no longer targets, the people chosen are not those a run on the new one
    would choose, and a request cannot be taken back. The comment is posted,
    says which branch was read, and says that no review was requested."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == [] and len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert "> ℹ️ Based on `main`, not on `release/2.0`" in body and _reviewers(body) == ["@alice", "@BobHu", "@carol"]
    assert f"\n{HELD_RUN}\n" in body
    assert "Reviews requested from" not in body and "Would request" not in body
    assert body.endswith("\n" + record())
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("event", ["", "workflow_run", "push", "workflow_dispatch", "pull_request_comment"])
def test_action_requests_reviewers_on_a_run_of_any_other_event_that_read_another_branch(scenario, monkeypatch, event):
    """Under workflow_run another branch is the usual case — only the default
    branch may be checked out there — and the comment says so and requests all
    the same. The action used on its own, and any other event: likewise."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    if event:
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    else:
        monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ORDER
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "> ℹ️ Based on `main`, not on `release/2.0`" in body
    assert "No review was requested" not in body and body.endswith("\n" + record(*ORDER))


def test_action_names_the_setting_and_not_the_branch_when_reviews_are_off(scenario, monkeypatch):
    """With `request-reviewers: false` no review is requested whatever branch
    was read: the comment says that, and not that another branch was."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert "No review was requested (`request-reviewers: false`)." in body and "if they fit the change" not in body


def test_action_says_in_a_dry_run_that_no_review_would_be_requested_for_another_branch(scenario, monkeypatch, capsys):
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.setenv("DRY_RUN", "true")
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    body = capsys.readouterr().out.split("--- comment ---\n")[1].split("\n---------------")[0]
    assert f"\n{HELD_RUN}\n" in body and body.endswith("\n" + record())


def test_action_requests_nobody_after_the_pull_request_was_made_to_target_another_branch_while_it_was_read(
        scenario, monkeypatch):
    """Read against the branch the workflow has on disk, then seen to target
    another one when read again: as if it had targeted that one from the
    start. Whom an earlier run asked stays on the record."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "release/2.0")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    scenario.comments = [_old("alice")]

    def retarget():
        scenario.pull["base_ref"] = "main"
        scenario.on_files = None

    scenario.on_files = retarget
    assert action.main() == 0
    assert _pull_reads(scenario) == 3 and scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "the reviewers above were chosen for `release/2.0`, and the pull request targets `main`" in body
    assert body.endswith("\n" + record("alice"))


def test_action_keeps_what_an_earlier_run_could_not_confirm_when_it_requests_nobody_for_another_branch(
        scenario, monkeypatch, capsys):
    """On a run that requests nobody, what became of an unconfirmed request is
    read all the same, and the record says it."""
    scenario.pull["base_ref"] = "release/2.0"
    monkeypatch.setenv("BASE_REF", "main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    scenario.comments = [_old("bobhu", unconfirmed=["alice"])]
    scenario.pull["requested_reviewers"] = ["bobhu", "alice"]
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "It is not known whether the review request for @alice" not in body


def test_action_does_not_request_who_is_already_on_the_list(scenario):
    scenario.pull["requested_reviewers"] = ["Alice"]
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == \
        [{"reviewers": ["bobhu"]}, {"reviewers": ["carol"]}]
    assert "Already requested: @alice." in scenario.comments[0]["body"]


def test_action_weighs_pending_reviews(scenario):
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 2
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert _reviewers(body) == ["@BobHu", "@alice", "@carol"]   # alice is busy: two reviews pending
    assert "2 reviews pending" in body


def test_action_does_not_count_the_reviews_this_pull_request_is_waiting_on(scenario):
    """The first run requested alice. Were the requests this PR itself holds to
    count as their workload, the next run on the same modules would demote them
    and, ranks being close, request other people on top: one push, one more
    reviewer."""
    scenario.open_prs = [{"number": NUMBER, "requested_reviewers": [{"login": "alice"}]}]
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert _reviewers(body) == ["@alice", "@BobHu", "@carol"] and "pending" not in body
    assert [b["reviewers"] for _, b in scenario.calls("POST", "requested_reviewers")] == \
        [["alice"], ["bobhu"], ["carol"]]


def test_action_leaves_a_pull_request_that_is_no_longer_open_alone(scenario, capsys):
    """Under workflow_run the job of a run can wait a long time for its turn on
    a pull request, and its author may close or merge it meanwhile (a merged PR
    is closed, to the API). The action reads the PR as it is then, and writes
    nothing: no request, no comment."""
    scenario.pull["state"] = "closed"
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert scenario.calls("GET", "/files") == []            # nothing else was even read
    assert f"PR #{NUMBER}: not open any more (GitHub says closed), nothing to recommend" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["locked", ""])        # not documented by GitHub; and missing altogether
def test_action_fails_when_it_cannot_tell_whether_the_pull_request_is_open(scenario, capsys, state):
    """A state GitHub does not document is no answer to go on: taken for closed
    it would skip the recommendation without a word, taken for open it would write."""
    scenario.pull["state"] = state
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert scenario.calls("GET", "/files") == []
    assert f"the state of pull request 7 came back as {state!r}, not OPEN, CLOSED or MERGED" in capsys.readouterr().err


@pytest.mark.parametrize("user, kind", [("dependabot[bot]", "User"),    # GitHub says User; the name says bot
                                        ("some-integration", "Bot")])   # only GitHub knows
def test_action_ignores_pull_requests_opened_by_bots(scenario, user, kind):
    scenario.pull.update(user=user, user_type=kind)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []


@pytest.mark.parametrize("over, said", [
    pytest.param({"author": "dave"}, "the author of pull request 7 came back as 'dave', not an object", id="author"),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"requestedReviewer": "alice"}]}},
                 "a requested reviewer of pull request 7 came back as 'alice', not an object", id="reviewer"),
    pytest.param({"baseRef": ["main"]}, "the branch pull request 7 targets came back as ['main'], not an object",
                 id="branch"),
])
def test_action_writes_nothing_when_an_object_of_the_answer_comes_back_as_something_else(scenario, capsys, over, said):
    """Taken for null, an author that is not an object would pass for an account
    that is gone — and get past the filters of the author and of bots — and a
    requested reviewer for nobody, to be asked again. Raised instead: nothing is
    read further, and nothing is written."""
    scenario.pull_node = over
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert scenario.calls("GET", "/files") == []
    assert f"error: gh api graphql -f failed: {said}" in capsys.readouterr().err


def test_action_leaves_a_draft_alone_until_it_is_ready(scenario, capsys):
    """A workflow_run workflow has no trustworthy draft flag in its event, so
    the action reads it from the pull request itself and stops there."""
    scenario.pull["draft"] = True
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert scenario.calls("GET", "/files") == []            # nothing else was even read
    assert "a draft, nothing to recommend" in capsys.readouterr().out


# ---------- who is asked, and how often ----------

def test_action_does_not_request_who_has_reviewed_already(scenario):
    """GitHub takes a reviewer off the list of requested reviewers as soon as
    they submit. Going by that list alone, the next push would request them
    again."""
    scenario.reviews = [{"user": {"login": "Alice"}, "state": "APPROVED"},
                        {"user": {"login": "BobHu"}, "state": "CHANGES_REQUESTED"},
                        {"user": {"login": "carol"}, "state": "DISMISSED"}]   # by a new commit: seen all the same
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already reviewed: @alice, @BobHu and @carol." in body and "Reviews requested from" not in body
    assert body.endswith("\n" + record())


@pytest.mark.parametrize("who, shown, said, asked", [
    pytest.param("alice", "alice", "@BobHu and @carol", ["bobhu", "carol"]),
    pytest.param("BobHu", "BobHu", "@alice and @carol", ["alice", "carol"]),
    pytest.param("carol", "carol", "@alice and @BobHu", ["alice", "bobhu"]),
])
@pytest.mark.parametrize("by_hand", [True, False], ids=["requested-by-hand", "nobody-requested"])
def test_action_does_not_request_who_reviews_while_the_files_are_read(scenario, who, shown, said, asked, by_hand):
    """One of the three submits a review while the files of the pull request are
    read, and GitHub takes them off the list of requested reviewers as soon as
    they do: the list, read again before a request that follows, no longer says
    they were asked. Who has reviewed is read after the files and before the
    first request. Read before the files instead, the one asked first would be
    asked for the review just given — nothing is read again before a first
    request — and, put on the list by hand, said to be on it still. Each of the
    three, requested by hand and not."""
    scenario.pull["requested_reviewers"] = [who] if by_hand else []

    def reviews():
        if who in scenario.pull["requested_reviewers"]:
            scenario.pull["requested_reviewers"].remove(who)
        scenario.reviews = [{"user": {"login": who}, "state": "APPROVED"}]

    scenario.on_files = reviews
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == asked
    body = scenario.comments[0]["body"]
    assert f"Already reviewed: @{shown}." in body and f"Reviews requested from {said}." in body
    assert body.endswith("\n" + record(*asked))


def test_action_asks_nobody_twice_over_runs_even_when_the_request_is_gone(scenario):
    """The first run asked all three. Since then BobHu's request was removed, as
    GitHub does when they submit a review and as anybody may do by hand: the list
    of requested reviewers then no longer says they were asked. The record at the
    end of the action's comment does."""
    assert action.main() == 0                                   # the first run
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ORDER
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "bobhu", "carol"))
    scenario.requests.clear()
    scenario.pull["requested_reviewers"].remove("bobhu")
    assert action.main() == 0                                   # a later run, after a push
    assert scenario.calls("POST", "requested_reviewers") == []
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/100")]
    body = scenario.comments[0]["body"]
    assert "Already requested: @alice and @carol." in body
    assert "Asked before on this pull request, and not asked again: @BobHu." in body
    assert "Reviews requested from" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))


def test_action_asks_no_more_reviewers_in_all_than_top_n(scenario, monkeypatch):
    """`top-n` bounds what this action asks on a pull request in all, not on
    each run. Ranks move from one push to the next — other pull requests change
    who is busy — and every push would otherwise bring one more notification."""
    monkeypatch.setenv("TOP_N", "2")
    assert action.main() == 0                                   # the first run: alice and BobHu
    scenario.requests.clear()
    scenario.pull["requested_reviewers"].remove("alice")        # their request is gone since, as when they review
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 10   # busy elsewhere: last place now
    assert action.main() == 0                                   # after a push
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert ("Already requested: @BobHu. Not asked, as this action asks at most 2 reviewers per pull "
            "request: @carol.") in body
    assert body.endswith("\n" + record("alice", "bobhu"))


@pytest.mark.parametrize("dry_run", [False, True])
def test_action_asks_up_to_top_n_in_all_when_the_record_is_short(scenario, monkeypatch, capsys, dry_run):
    """One reviewer is on the record from an earlier run; the two at the top now
    are new to the pull request. The one asked before and the ones asked on
    this run count alike: on their own, this run asked for as many again. The
    dry run keeps to it as well: what it would have asked is bounded the same."""
    monkeypatch.setenv("TOP_N", "2")
    if dry_run:
        monkeypatch.setenv("DRY_RUN", "true")
    scenario.comments = [_old("carol")]                     # at the top then; not at the top now
    assert action.main() == 0
    asked = [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")]
    if dry_run:
        assert asked == [] and scenario.comments == [_old("carol")]
        body = capsys.readouterr().out.split("--- comment ---\n")[1].split("\n---------------")[0]
        assert "Would request reviews from @alice." in body
    else:
        assert asked == ["alice"]
        body = scenario.comments[0]["body"]
        assert "Reviews requested from @alice." in body
    assert "Not asked, as this action asks at most 2 reviewers per pull request: @BobHu." in body
    assert body.endswith("\n" + record("carol", "alice"))


def test_action_asks_past_top_n_after_a_run_that_left_no_comment(scenario, monkeypatch):
    """`top-n` is kept from one run to the next by the record at the end of the
    comment. A run that asked for reviewers and then could not post its comment
    — a request left not known made nor not made ends a run the same way — puts
    nobody on the record. The next run finds those still on the PR's list of
    requested reviewers, where they do not count towards `top-n`, and asks for
    that many more."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comment_status = 403
    assert action.main() == 1                                   # alice and BobHu asked, the comment refused
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["alice", "bobhu"]
    assert scenario.comments == []
    scenario.requests.clear()
    scenario.comment_status = 200
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 10   # busy elsewhere: last place now
    assert action.main() == 0                                   # a later run, after a push
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["carol"]
    assert len(scenario.pull["requested_reviewers"]) == 3        # one more than `top-n`, in all
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and "Reviews requested from @carol." in body
    assert body.endswith("\n" + record("carol"))                 # the first run's requests are on no record


# ---------- a request that could not be confirmed ----------

NOT_CONFIRMED = ("It is not known whether the review request for @alice reached GitHub (injected 502 (HTTP 502)); "
                 "add @alice in the Reviewers box.")
HELD = "Not asked, as this action asks at most 2 reviewers per pull request: @carol."


def _could_not_confirm(scenario, monkeypatch) -> None:
    """A run with `top-n` 2 in which the request for alice could not be confirmed:
    three tries, each answered 502 and not carried out, and they not on the list
    after any of them. BobHu is asked; the request log is emptied after it."""
    monkeypatch.setenv("TOP_N", "2")
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 3))
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["alice"] * 3 + ["bobhu"]
    assert scenario.pull["requested_reviewers"] == ["bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("bobhu", unconfirmed=["alice"]))
    scenario.requests.clear()


def _busy_elsewhere(scenario) -> None:
    """Alice with ten open pull requests waiting on them: more than the action
    takes off a candidate, so they are none now, and carol is at the top in
    their place."""
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 10


def test_action_keeps_a_place_for_a_review_request_it_could_not_confirm(scenario, monkeypatch):
    """Not known whether the request landed — GitHub may make one and only the
    answer go astray — so alice is neither claimed as asked nor called one that
    failed: the comment says what is known and what to do. Their place is kept
    all the same, and they are set apart on the record for a later run to tell."""
    _could_not_confirm(scenario, monkeypatch)
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu." in body and NOT_CONFIRMED in body
    assert "Could not request" not in body and "Reviews requested from @alice" not in body


def test_action_names_those_it_could_not_confirm_apart_from_those_it_asked(scenario, monkeypatch):
    """Asked, not confirmed, asked: the record has each under what is known of them."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == \
        ["alice"] + ["bobhu"] * 3 + ["carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @carol." in body
    assert ("It is not known whether the review request for @BobHu reached GitHub (Reviews may only be requested "
            "from collaborators. (HTTP 502)); add @BobHu in the Reviewers box.") in body
    assert body.endswith("\n" + record("alice", "carol", unconfirmed=["bobhu"]))


def test_action_counts_a_request_it_could_not_confirm_on_this_run_towards_top_n(scenario, monkeypatch):
    """One reviewer is on the record from an earlier run, and the request this
    run makes for the next in the ranking could not be confirmed. That request
    takes a place as much as the one on the record does — it may have reached
    the person — so with `top-n` at 2 nobody is asked after it: carol, next in
    the ranking, is passed over and named. Were the place theirs, three people
    would have been told with `top-n` at 2."""
    monkeypatch.setenv("TOP_N", "2")
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.comments = [_old("alice")]                     # asked before; not at the top now
    _busy_elsewhere(scenario)                               # BobHu and carol at the top in alice's place
    scenario.fail_queue.append(("requested_reviewers", 502, 3))   # every try for BobHu: not carried out
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu"] * 3
    body = scenario.comments[0]["body"]
    assert ("Not asked, as this action asks at most 2 reviewers per pull request: @carol. "
            "It is not known whether the review request for @BobHu reached GitHub (injected 502 (HTTP 502)); "
            "add @BobHu in the Reviewers box.") in body
    assert body.endswith("\n" + record("alice", unconfirmed=["bobhu"]))


def test_action_keeps_a_place_for_a_request_whose_retry_is_refused(scenario, monkeypatch, capsys):
    """The first try got no answer that confirms it, and the list did not show
    the request; the second try is refused outright. The refusal says nothing
    of the first try — the request may have landed, and the second one been
    refused for want of a right that was there a moment ago — so it is not
    called one that failed, which would free the place and have a third person
    told with `top-n` at 2. It is one not known to have landed: the place is
    kept, and a later run tells what became of it."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.fail_queue.append(("requested_reviewers", 502, 1))   # the first try for alice: not carried out
    scenario.reject_reviewers = {"alice": 422}                     # the second: refused
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == \
        ["alice", "alice", "bobhu"]
    assert scenario.pull["requested_reviewers"] == ["bobhu"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu." in body
    assert ("It is not known whether the review request for @alice reached GitHub (injected 502 (HTTP 502)); "
            "add @alice in the Reviewers box.") in body
    assert "Could not request" not in body and "Not asked" not in body      # carol does not get alice's place
    assert body.endswith("\n" + record("bobhu", unconfirmed=["alice"]))
    out = capsys.readouterr().out
    assert ("note: the review request for @alice was sent again after an answer that did not confirm the try "
            "before, and was refused this time (Reviews may only be requested from collaborators. (HTTP 422))"
            ) in out
    # A later run finds them on the list: the first try landed after all. Asked,
    # and nobody else is: their place stays theirs, though they are not among the top.
    scenario.pull["requested_reviewers"].append("alice")
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 10   # carol at the top in alice's place
    scenario.requests.clear()
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert NOT_CONFIRMED not in body and "Reviews requested from" not in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "could not confirm" not in capsys.readouterr().out


def test_action_counts_a_request_as_made_when_its_retry_is_refused_and_the_list_has_it_afterwards(
        scenario, monkeypatch, capsys):
    """As above, where the first try landed and the list did not show it yet,
    neither right after nor after the wait, nor at the reading of the pull
    request before the try again; the second try is refused — the right to ask
    is gone in the meantime. The list is read again after the refusal, as after
    a lost answer, and has the request now: asked, once."""
    scenario.drop_answer = "requested_reviewers"        # the first try: carried out, not answered
    real, readings = action._requested, []
    pr_readings = itertools.count(1)

    def lagging():
        """The reading before the try again — the third of the run — does not show
        the request yet either; the ones after it do."""
        n = next(pr_readings)
        scenario.pull_node = ({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": []}}
                              if n == 3 else {})

    scenario.on_pr = lagging

    def requested(*args):
        readings.append(1)
        if len(readings) <= 2:
            scenario.reject_reviewers["alice"] = 422         # from here on, asking for them is refused
            return set()                                     # not visible at once: GitHub's lists lag a little
        return real(*args)

    monkeypatch.setattr(action, "_requested", requested)
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == \
        ["alice", "alice", "bobhu", "carol"]
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "Could not request" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))
    out = capsys.readouterr().out
    assert "was refused this time (Reviews may only be requested from collaborators. (HTTP 422))" in out
    assert out.count("did not confirm it; GitHub lists them as requested") == 1


def test_action_does_not_ask_again_when_the_request_shows_on_the_list_after_a_while(scenario, monkeypatch, capsys):
    """GitHub made the request and the answer never arrived; the list, read right
    after, has it not yet. Asked again from there, the person would be told once
    more. The list is read again after the wait before the second try, and has
    the request: asked once."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.drop_answer = "requested_reviewers"
    real, readings = action._requested, []

    def requested(*args):
        readings.append(1)
        if len(readings) == 1:
            return set()
        return real(*args)

    monkeypatch.setattr(action, "_requested", requested)
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == [{"reviewers": [login]} for login in ORDER]
    assert scenario.pull["requested_reviewers"] == ORDER
    assert ("note: the review request for @alice was not to be found as soon as its answer went astray, and is after "
            "a while: taken as done") in capsys.readouterr().out


REVIEWED_SINCE = ("note: the answer to the review request for @alice did not confirm it; they are not on the list of "
                  "requested reviewers, but have submitted a review since: it is not sent again, and their place is "
                  "kept, as whether it reached them is not known")


def _frank_as_the_fourth(scenario, repo) -> None:
    """A fourth candidate, below carol: frank, with two commits in `java/a`."""
    for i in range(2):
        _commit(repo, "frank", "frank@x", f"java/a/frank-{i}.java")
    scenario.commits_by_ref[head_commit(repo)] = scenario.commits + [
        {"login": "frank", "email": "frank@x", "date": "2026-10-01T00:00:00Z"}]


def _reviewed_before_the_request_was_looked_for(scenario, login: str = "alice") -> None:
    """The request for `login` is carried out and its answer is lost; before the
    list of requested reviewers is read to tell whether it landed, they submit
    a review — GitHub takes a reviewer off that list the moment they review."""
    real = scenario.route

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path and body["reviewers"] == [login]:
            scenario.pull["requested_reviewers"].remove(login)
            scenario.reviews = [{"user": {"login": login}, "state": "APPROVED"}]
        return answer

    scenario.route = route
    scenario.drop_answer = "requested_reviewers"


def test_action_does_not_ask_again_one_who_reviewed_before_the_request_could_be_found(scenario, capsys):
    """Off the list — GitHub takes a reviewer off it the moment they review —
    the request would be sent again, and they would be told once more of a pull
    request they have just reviewed. The reviews are read as well: theirs is
    among them, and the request is not sent again. Said as one who reviewed, and
    on the record as one whose request is not known to have landed: it did reach
    them here, and their place is kept."""
    _reviewed_before_the_request_was_looked_for(scenario)
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == \
        [{"reviewers": [login]} for login in ORDER]            # each once
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already reviewed: @alice." in body
    assert body.endswith("\n" + record("bobhu", "carol", unconfirmed=["alice"]))
    out = capsys.readouterr().out
    assert REVIEWED_SINCE in out and "GitHub lists them as requested" not in out


def test_action_does_not_ask_again_one_who_reviews_while_the_action_waits_to_ask_again(scenario, monkeypatch, capsys):
    """The first try was not carried out, and the list, read right after, says
    so; the wait before the second try is when the person asked for reviews on
    their own. Sent again, they would be told once more. The reviews are read
    after the wait as the list is. That the request did not reach them is not
    to be seen — the first try left it open —, and their place is kept."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.reviews.append(
        {"user": {"login": "alice"}, "state": "APPROVED"}))
    scenario.fail_queue.append(("requested_reviewers", 502, 1))
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ORDER   # alice's: not carried out
    assert len(scenario.reviews) == 1               # the one wait, before the second try that is not sent
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already reviewed: @alice." in body
    assert body.endswith("\n" + record("bobhu", "carol", unconfirmed=["alice"]))
    out = capsys.readouterr().out
    assert REVIEWED_SINCE in out and "taken as done" not in out     # a review is not a request "taken as done"


@pytest.mark.parametrize("nth", [1, 3])
def test_action_takes_one_whom_the_look_right_after_a_try_finds_reviewed_as_reviewed_at_once(
        scenario, monkeypatch, capsys, nth):
    """The tries for alice before the `nth` are not carried out (502); the
    `nth` is, and its answer is lost — alice submits a review right then,
    which takes them off the list. The look right after that try reads the
    reviews: alice has reviewed. Not asked again, and taken as reviewed at
    once — no wait follows that try, on the first as on the last — and the
    log says so."""
    waits = []
    monkeypatch.setattr(action.time, "sleep", waits.append)
    if nth > 1:
        scenario.fail_queue.append(("requested_reviewers", 502, nth - 1))
    real = scenario.route

    def route(method, path, body):
        answer = real(method, path, body)
        if (method == "POST" and "requested_reviewers" in path and body["reviewers"] == ["alice"]
                and "alice" in scenario.pull["requested_reviewers"]):
            scenario.pull["requested_reviewers"].remove("alice")
            scenario.reviews = [{"user": {"login": "alice"}, "state": "APPROVED"}]
        return answer

    scenario.route = route
    scenario.drop_answer, scenario.drop_after = "requested_reviewers", nth - 1
    assert action.main() == 0
    assert _asked(scenario) == ["alice"] * nth + ["bobhu", "carol"]
    assert len(waits) == nth - 1                     # one before each try that follows a first; none after the last
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already reviewed: @alice." in body
    assert body.endswith("\n" + record("bobhu", "carol", unconfirmed=["alice"]))
    assert REVIEWED_SINCE in capsys.readouterr().out


def test_action_keeps_the_place_of_one_who_reviewed_before_the_request_could_be_found_on_a_later_run(scenario):
    """A second run on the pull request of the test before, after a push: alice
    is no candidate now — more reviews wait on them elsewhere than the action
    takes —, and frank is third. The record sets alice apart as one whose
    request is not known to have landed; they are among the reviewers, so their
    place stays theirs: frank is not asked, and three people have been told of
    the pull request in all. Off the record, as alice was, the place was free,
    and frank would have been the fourth."""
    _frank_as_the_fourth(scenario, Path(os.environ["GITHUB_WORKSPACE"]))
    as_it_is = scenario.route                                       # the API as it is: the request is answered
    _reviewed_before_the_request_was_looked_for(scenario)
    assert action.main() == 0
    assert scenario.comments[0]["body"].endswith("\n" + record("bobhu", "carol", unconfirmed=["alice"]))
    scenario.route = as_it_is
    scenario.drop_answer = ""
    scenario.pull["head_sha"] = "f" * 40                          # pushed to since
    _busy_elsewhere(scenario)                                     # alice out; BobHu, carol and frank the top three
    scenario.requests.clear()
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu and @carol. Not asked, as this action asks at most 3 reviewers per pull " \
           "request: @frank." in body
    assert "Could not request" not in body and "Already reviewed" not in body   # alice is no candidate, so not in the table
    assert body.endswith("\n" + record("bobhu", "carol", "alice"))   # the place is alice's: on the record among the asked


def test_action_counts_one_who_reviewed_before_the_request_could_be_found_towards_top_n(scenario, monkeypatch, capsys):
    """As the test of a request that could not be confirmed and `top-n` at 2,
    where the person reviews before the request is looked for. That the request
    reached them is not known, so the place is held as well: with one reviewer
    on the record from an earlier run, nobody is asked after them — carol, next
    in the ranking, is passed over and named. Were the place carol's, three
    people would have been told with `top-n` at 2."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old("alice")]                     # asked before; not at the top now
    _busy_elsewhere(scenario)                               # BobHu and carol at the top in alice's place
    _reviewed_before_the_request_was_looked_for(scenario, "bobhu")
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu"]   # carol: not asked
    body = scenario.comments[0]["body"]
    assert ("Already reviewed: @BobHu. "
            "Not asked, as this action asks at most 2 reviewers per pull request: @carol.") in body
    assert body.endswith("\n" + record("alice", unconfirmed=["bobhu"]))
    assert "could not confirm" not in capsys.readouterr().out


def test_action_names_one_who_reviewed_before_the_request_could_be_found_when_the_comment_is_not_posted(
        scenario, capsys):
    """The run fails after it asked — the comment is refused —, so the record
    is not up. The log names alice, and says that the next run finds them among
    the reviewers, by which no place is held."""
    _reviewed_before_the_request_was_looked_for(scenario)
    scenario.comment_status = 403
    assert action.main() == 1
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ORDER
    err = capsys.readouterr().err
    assert ("note: it is not known whether the review request for @alice reached GitHub before they reviewed; "
            "they are on no record, and the next run finds them among the reviewers") in err
    assert "note: reviews were requested on this run from @bobhu and @carol" in err


def test_action_fails_when_it_cannot_tell_whether_one_who_is_off_the_list_has_reviewed(scenario, monkeypatch, capsys):
    """The request reached GitHub and its answer was lost; off the list since —
    GitHub takes a reviewer off it when they review — and the reviews cannot be
    read: whether the request reached them is not known, and nor is whether they
    reviewed. The request is not sent again, and nothing is claimed."""
    scenario.drop_answer = "requested_reviewers"
    real, asked = action.submitted_reviewers, []

    def reviews(*args):
        if asked:
            raise GhError(["api", "pulls"], "connection reset by peer")
        return real(*args)

    real_route = scenario.route

    def route(method, path, body):
        answer = real_route(method, path, body)
        if method == "POST" and "requested_reviewers" in path:
            asked.append(1)
            scenario.pull["requested_reviewers"].remove(body["reviewers"][0])
        return answer

    scenario.route = route
    monkeypatch.setattr(action, "submitted_reviewers", reviews)
    assert action.main() == 1
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["alice"]
    assert scenario.comments == []
    err = capsys.readouterr().err
    assert ("review request for @alice: it is not known whether the request landed: they are not on the list of "
            "requested reviewers, and the reviews could not be read to tell whether they submitted one "
            "(connection reset by peer)") in err


def test_action_counts_a_request_that_landed_after_the_last_reading_once_a_later_run_sees_it(scenario, monkeypatch, capsys):
    """The request landed after the list was read for the last time. A later run
    finds alice on the list: asked after all. Their place stays theirs, so that
    no more are asked than `top-n` — were they passed over as one somebody else put
    there, carol would be asked, and three would have been told."""
    _could_not_confirm(scenario, monkeypatch)
    scenario.pull["requested_reviewers"].append("alice")        # it landed, after all
    _busy_elsewhere(scenario)
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []  # and nobody else: two places, two people
    assert sorted(scenario.pull["requested_reviewers"]) == ["alice", "bobhu"]
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert NOT_CONFIRMED not in body and "Reviews requested from" not in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "could not confirm" not in capsys.readouterr().out


def test_action_counts_as_asked_one_it_could_not_confirm_once_they_have_reviewed(scenario, monkeypatch):
    """Off the list because their review came in: they were told of the pull
    request. Asked, as far as the places go."""
    _could_not_confirm(scenario, monkeypatch)
    scenario.reviews = [{"user": {"login": "alice"}, "state": "APPROVED"}]
    _busy_elsewhere(scenario)
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []  # carol, at the top now, is not asked in alice's place
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body and "Already reviewed" not in body
    assert body.endswith("\n" + record("bobhu", "alice"))


@pytest.mark.parametrize("dry_run", [False, True])
def test_action_asks_again_for_one_it_could_not_confirm_when_nothing_is_left_of_the_request(
        scenario, monkeypatch, capsys, dry_run):
    """Neither on the list nor among the reviewers: nothing came of the request,
    as far as can be seen. The place is free again, and they are asked for like
    any other candidate — the request may have landed and been taken off since
    without a review; nothing tells. The dry run keeps to the places as well."""
    _could_not_confirm(scenario, monkeypatch)
    if dry_run:
        monkeypatch.setenv("DRY_RUN", "true")
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ([] if dry_run else ["alice"])
    out = capsys.readouterr().out
    assert ("note: an earlier run could not confirm a review request for @alice; they are neither on the pull "
            "request's list of requested reviewers nor among its reviewers, so nothing is held for them (the "
            "record keeps the request as not confirmed)") in out
    if dry_run:
        # the comment this run would have posted, not the one the run before printed
        printed = out.rsplit("--- comment ---\n", 1)[1].split("\n---------------")[0]
        assert "Would request reviews from @alice. Already requested: @BobHu." in printed
        assert scenario.comments[0]["body"].endswith("\n" + record("bobhu", unconfirmed=["alice"]))   # as it was
    else:
        body = scenario.comments[0]["body"]
        assert "Reviews requested from @alice. Already requested: @BobHu." in body and NOT_CONFIRMED not in body
        assert body.endswith("\n" + record("bobhu", "alice"))
        # Asked on this run, they are on the list for that: not the earlier request seen at last.
        assert "the review request an earlier run could not confirm for @alice is to be seen" not in out


def test_action_leaves_the_place_to_another_when_nothing_is_left_of_a_request_it_could_not_confirm(scenario, monkeypatch):
    """As above, with alice no longer among the top: the place goes to whoever
    is. The record keeps the request for alice as not confirmed: it holds no
    place on this run, and a later run holds one only where it sees the
    request or a review."""
    _could_not_confirm(scenario, monkeypatch)
    _busy_elsewhere(scenario)
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @carol. Already requested: @BobHu." in body
    assert "Not asked" not in body                              # the second place is carol's now
    assert body.endswith("\n" + record("bobhu", "carol", unconfirmed=["alice"]))


def _gone_between(scenario, login: str, state: str = "") -> None:
    """`login` leaves the list of requested reviewers after the action listed
    the reviews and before it read the pull request again — by submitting a
    review (`state`), as GitHub takes a reviewer off that list the moment they
    do, or by the request's being taken off (`state` empty). The reviews,
    listed before, do not say they reviewed; the list, read after, does not say
    they were asked."""
    real = scenario.route
    gone = []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "GET" and f"/pulls/{NUMBER}/reviews" in path and not gone:
            gone.append(1)
            scenario.pull["requested_reviewers"].remove(login)
            if state:
                scenario.reviews = [{"user": {"login": login}, "state": state}]
        return answer

    scenario.route = route


def test_action_does_not_ask_again_one_who_reviewed_between_the_listing_of_the_reviews_and_the_last_reading(
        scenario, capsys):
    """Alice was requested by hand, so is on no record of this action, and
    submits their review in that moment. On neither the reviews, listed before
    they did, nor the list, read after, they would be asked for the review they
    just gave. The list as read before the files were read has them on it:
    asked for already."""
    scenario.pull["requested_reviewers"] = ["alice"]
    _gone_between(scenario, "alice", "APPROVED")
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already requested: @alice." in body
    assert "Already reviewed" not in body
    assert body.endswith("\n" + record("bobhu", "carol"))


def test_action_keeps_the_place_of_one_who_reviewed_between_the_listing_of_the_reviews_and_the_last_reading(
        scenario, monkeypatch, capsys):
    """An earlier run could not confirm its request for alice; it landed. They
    submit their review in the moment between the listing of the reviews and
    the last reading of the pull request, and are no longer among the top. Gone
    by those two, their place would be carol's, and three people would be told
    with `top-n` at 2. The list of requested reviewers as read before the files
    were read has them on it: the request landed, and the place stays theirs."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old("bobhu", unconfirmed=["alice"])]
    scenario.pull["requested_reviewers"] = ["bobhu", "alice"]
    _busy_elsewhere(scenario)
    _gone_between(scenario, "alice", "APPROVED")
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "nothing is held for them" not in capsys.readouterr().out


def test_action_does_not_ask_again_one_whose_request_was_taken_off_between_the_listing_of_the_reviews_and_the_last_reading(
        scenario, capsys):
    """BobHu was requested by hand, and the request is taken off in that moment
    — somebody with a say in it did not want them asked. Gone by the list as
    read last, they would be asked for the review that was just un-asked for."""
    scenario.pull["requested_reviewers"] = ["BobHu"]
    _gone_between(scenario, "BobHu")
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["alice", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @carol. Already requested: @BobHu." in body
    assert body.endswith("\n" + record("alice", "carol"))


def _while_the_reviews_are_listed(scenario, change) -> None:
    """`change` while the reviews of the pull request are listed: after its
    files were read and scored, and before it is read again — the reading before
    the first request is made on the strength of it."""
    def hook():
        scenario.on_reviews = None
        change()

    scenario.on_reviews = hook


def test_action_does_not_ask_one_who_was_put_on_the_list_while_the_reviews_are_listed(scenario, capsys):
    """Alice is put on the list in that moment — in the Reviewers box. They are
    waited for already: not asked again. The list as read last has them on it."""
    _while_the_reviews_are_listed(scenario, lambda: scenario.pull["requested_reviewers"].append("alice"))
    assert action.main() == 0
    assert _asked(scenario) == ["bobhu", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already requested: @alice." in body
    assert body.endswith("\n" + record("bobhu", "carol"))


def test_action_counts_a_request_it_could_not_confirm_as_landed_by_the_last_reading_only(
        scenario, monkeypatch, capsys):
    """An earlier run could not confirm its request for alice. The list, read
    at the start, does not have it; they are put on it while the reviews are
    listed — the request may have landed late, or somebody may have asked for
    them by hand. By the list as read last the place is theirs, and stays
    theirs though they are no longer among the top: gone by that list, carol would be
    asked in it, and three people would have been told with `top-n` at 2."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old("bobhu", unconfirmed=["alice"])]
    scenario.pull["requested_reviewers"] = ["bobhu"]
    _busy_elsewhere(scenario)
    _while_the_reviews_are_listed(scenario, lambda: scenario.pull["requested_reviewers"].append("alice"))
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []  # and nobody else: two places, two people
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "nothing is held for them" not in capsys.readouterr().out


def test_action_keeps_what_it_saw_on_the_list_over_another_reading_of_the_files(scenario, monkeypatch, capsys):
    """An earlier run could not confirm its request for alice. The first reading
    of the pull request has them on the list: it landed. Then the pull request is
    pushed to, and the request taken off by hand, before it is read again — its
    files are read once more in between. Gone by both readings that bound that
    reading, their place would be carol's, and three people would be told with
    `top-n` at 2. Seen on the list at one reading is on it for the run."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old("bobhu", unconfirmed=["alice"])]
    scenario.pull["requested_reviewers"] = ["bobhu", "alice"]
    _busy_elsewhere(scenario)

    def push_and_take_off():
        scenario.pull["requested_reviewers"].remove("alice")
        scenario.pull["head_sha"] = "f" * 40
        scenario.on_files = None

    scenario.on_files = push_and_take_off
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "nothing is held for them" not in capsys.readouterr().out


def test_action_keeps_what_it_saw_on_the_list_at_a_reading_in_between(scenario, monkeypatch, capsys):
    """As above, with a third reading of the pull request. Alice is on the list
    at neither end — not at the first reading, not at the last — only at the
    one in between: put on and taken off while the files were read twice. Kept
    would be the first and the last only, their place would be carol's. Seen at
    one reading is on it for the run."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old("bobhu", unconfirmed=["alice"])]
    scenario.pull["requested_reviewers"] = ["bobhu"]
    _busy_elsewhere(scenario)

    def put_on():
        scenario.pull["requested_reviewers"].append("alice")
        scenario.pull["head_sha"] = "f" * 40

    def take_off():
        scenario.pull["requested_reviewers"].remove("alice")
        scenario.pull["head_sha"] = "e" * 40

    # Before the reviews are listed — once a reading, there are none to page
    # through — and so before the pull request is read again.
    readings = [put_on, take_off]
    scenario.on_reviews = lambda: readings and readings.pop(0)()
    assert action.main() == 0
    assert _pull_reads(scenario) == 4                  # the first, and one after each of the three readings
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert "Already requested: @BobHu." in body and HELD in body
    assert body.endswith("\n" + record("bobhu", "alice"))
    assert "nothing is held for them" not in capsys.readouterr().out


@pytest.mark.parametrize("landed", [False, True], ids=["nothing-left-of-it", "landed-after-all"])
def test_action_tells_what_became_of_an_unconfirmed_request_on_a_run_that_asks_nobody(
        scenario, monkeypatch, capsys, landed):
    """With requests off nobody is asked. What became of the request an earlier
    run could not confirm is read off the pull request all the same, so that
    the record is no older than the pull request: who has reviewed is read for
    it, and only for it. Not seen, it stays on the record as not confirmed."""
    _could_not_confirm(scenario, monkeypatch)
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    if landed:
        scenario.pull["requested_reviewers"].append("alice")
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    assert len(scenario.calls("GET", "/reviews")) == 1
    body = scenario.comments[0]["body"]
    assert "No review was requested (`request-reviewers: false`)." in body
    assert body.endswith("\n" + (record("bobhu", "alice") if landed else record("bobhu", unconfirmed=["alice"])))
    assert ("could not confirm a review request" in capsys.readouterr().out) is not landed


def test_action_takes_one_asked_for_again_on_a_later_run_as_asked(scenario, monkeypatch, capsys):
    """Two comments of this action: the earlier one could not confirm a request
    for alice, the later one asked for them. Asked, and nothing left to tell."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [{**_old(unconfirmed=["alice"]), "id": 53}, _old("alice", "bobhu")]
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[-1]["body"]
    assert "Asked before on this pull request, and not asked again: @alice and @BobHu." in body
    assert body.endswith("\n" + record("alice", "bobhu")) and "could not confirm" not in capsys.readouterr().out


# ---------- the pull request as it is when written to, not as it was first read ----------

NOT_OPEN = f"PR #{NUMBER}: not open any more (GitHub says closed), nothing to recommend"
A_DRAFT = f"PR #{NUMBER}: a draft, nothing to recommend until it is marked ready for review"
CLOSED_OR_DRAFT = [({"state": "closed"}, NOT_OPEN), ({"draft": True}, A_DRAFT)]


@pytest.mark.parametrize("changed, said", CLOSED_OR_DRAFT)
def test_action_writes_nothing_when_the_pull_request_is_closed_or_a_draft_again_while_it_is_read(
        scenario, capsys, changed, said):
    """Closed, merged or turned back into a draft between the first read of the
    pull request and the writes: reviewers would be asked for a pull request
    that is not waiting on one."""
    scenario.on_files = lambda: scenario.pull.update(changed)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 2
    assert said in capsys.readouterr().out


@pytest.mark.parametrize("changed, said", CLOSED_OR_DRAFT)
def test_action_writes_nothing_when_the_pull_request_is_closed_or_a_draft_again_while_it_is_known_who_reviewed(
        scenario, capsys, changed, said):
    """The listing of the reviews takes a moment of its own. The pull request is
    read after it, not before: closed in that moment, reviewers would be asked
    for a pull request that is not waiting on one."""
    scenario.on_reviews = lambda: scenario.pull.update(changed)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 2 and said in capsys.readouterr().out


def test_action_leaves_a_pull_request_closed_meanwhile_alone_though_its_branch_is_gone(scenario, capsys):
    """Closed, and its branch deleted after it — the usual way of a merged or an
    abandoned one — both while its files were read. That GitHub says nothing
    of the branch is no error here: nothing is written for it, and where the
    branch is does not matter."""
    def close():                   # page by page, while the files are read
        scenario.pull["state"] = "closed"
        scenario.tips.pop("main", None)

    scenario.on_files = close
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 2 and NOT_OPEN in capsys.readouterr().out


def test_action_fails_naming_the_branch_when_it_is_gone_meanwhile_and_the_pull_request_stays_open(
        scenario, capsys):
    """As above, where the pull request is open still: it is to be written to,
    and where its branch is would not be seen to move. Nothing is written, and
    the run fails, naming the branch as the first reading found it."""
    scenario.on_files = lambda: scenario.tips.pop("main", None)
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 2             # the reading that found it gone came before anything was raised
    err = capsys.readouterr().err
    assert (f"error: gh api graphql -f failed: the branch 'main' of {OWNER}/{NAME}, which the pull request "
            "targeted, is gone since: GitHub says nothing of it") in err
    assert "changed" not in err                   # not passed off as a base that moved
    assert "hint:" not in err                     # and no hint of the token: of the branch, the error says all


def test_action_reads_again_when_the_pull_request_changes_while_it_is_known_who_reviewed(scenario, capsys):
    """Pushed to while the reviews are listed — and a review submitted in the
    same moment: the files of the new head are read and scored, and who has
    reviewed is read again, so that the one who just reviewed is not asked."""
    def change():
        scenario.on_reviews = None
        scenario.pull.update(head_sha="f" * 40, changed_files=5)
        scenario.pull_files = ["java/b/H{i}.java" for i in range(5)]
        scenario.reviews = [{"user": {"login": "carol"}, "state": "APPROVED"}]

    scenario.on_reviews = change
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body)[0] == "@BobHu"
    assert "Already reviewed: @carol." in body
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu"]   # alice: no history in java/b
    # Read once with each reading of the files, and once more before the candidate after the request
    assert _readings_before_the_writes(scenario) == 3 and len(scenario.calls("GET", "/reviews")) == 3


def test_action_reads_again_when_the_pull_request_is_retargeted_while_it_is_known_who_reviewed(scenario, capsys):
    """Made to target another branch while the reviews are listed — the moment
    before the last reading of the pull request. The files read before are not
    those of the pull request any more: they are read again, and who has
    reviewed with them."""
    scenario.pull["base_ref"] = "release/2.0"

    def retarget():
        scenario.pull["base_ref"] = "main"
        scenario.on_reviews = None

    scenario.on_reviews = retarget
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 3
    assert len(scenario.calls("GET", "/files")) == 2 * 2     # two pages at each of two readings
    # once at each of those, and once before each of the two requests after the first
    assert len(scenario.calls("GET", "/reviews")) == 2 + 2
    assert len(scenario.comments) == 1
    assert (f"note: PR #{NUMBER} was made to target main instead of release/2.0 while it was being read: "
            "reading it again") in capsys.readouterr().out


# ---------- a reading that comes to nothing ----------

def _module_nobody_knows(scenario) -> None:
    """The pull request touches `java/c` alone: a module of the workspace that
    nobody has ever committed to, so nobody is a candidate for it."""
    root = Path(os.environ["GITHUB_WORKSPACE"])
    (root / "pom.xml").write_text("<project><modules><module>java/a</module><module>java/b</module>"
                                  "<module>java/c</module></modules></project>")
    (root / "java" / "c").mkdir()
    (root / "java" / "c" / "pom.xml").write_text("<project/>")
    scenario.pull_files = ["java/c/X.java"]
    scenario.pull["changed_files"] = 1


def _no_files(scenario) -> None:
    """A pull request without changed files: GitHub counts none, and lists none."""
    scenario.pull_files = []
    scenario.pull["changed_files"] = 0


NOTHING = [                                       # how a reading of the files comes to nothing, and what is said
    pytest.param(lambda scenario, monkeypatch: _no_files(scenario),
                 f"PR #{NUMBER}: no changed files, nothing to recommend", id="no-files"),
    pytest.param(lambda scenario, monkeypatch: _module_nobody_knows(scenario),
                 "no candidate survived filtering; nothing to post", id="no-candidate"),
]


@pytest.mark.parametrize("nothing, said", NOTHING)
def test_action_recommends_nothing_when_a_reading_comes_to_nothing(scenario, monkeypatch, capsys, nothing, said):
    nothing(scenario, monkeypatch)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert said in capsys.readouterr().out
    # Nothing to write, so who has reviewed is not read. The pull request is
    # read again all the same: a push in the meantime may have brought files
    # that recommend somebody.
    assert _pull_reads(scenario) == 2 and scenario.calls("GET", "/reviews") == []


def test_action_asks_for_nothing_but_the_pull_request_when_it_has_no_files(scenario, capsys):
    """A pull request without changed files: nothing to recommend, and nothing
    that a recommendation is made of is read — the commit history, the merged
    pull requests, who waits for a review where, the comments of this action —
    which is a good many requests. The pull request is read again all the
    same: a push in the meantime may have brought files."""
    _no_files(scenario)
    assert action.main() == 0
    out = capsys.readouterr().out
    assert f"PR #{NUMBER}: no changed files, nothing to recommend" in out and "history:" not in out
    assert _no_writes(scenario) == []
    assert [(method, path.split("?")[0]) for method, path, _ in scenario.requests] == [
        ("POST", "/graphql"),                              # the pull request, and where its branch is at
        ("GET", f"/{SLUG}/pulls/{NUMBER}/files"),          # nothing in it
        ("POST", "/graphql"),                              # read again: a push may have brought files meanwhile
    ]


# ---------- files GitHub counts, and does not list ----------

def _lists_no_files(scenario, none_on) -> None:
    """`none_on(n)`: whether GitHub lists none of the files it counts, on the
    n-th reading of the list (from 1)."""
    readings, real = itertools.count(1), scenario.route

    def route(method, path, body):
        if (method == "GET" and f"/pulls/{NUMBER}/files" in path and "&page=" not in path   # its first page
                and none_on(next(readings))):
            return 200, [], ""
        return real(method, path, body)

    scenario.route = route


def test_action_reads_the_files_again_when_github_counts_changed_files_and_lists_none(scenario, capsys):
    """GitHub counts changed files on the pull request, and its list of them
    comes back empty. Not a pull request without files: taken for one, the run
    would end with nothing recommended, and nothing said. The list is read
    again, as it is after a change, and what comes then is what is scored.
    Nothing that a recommendation is made of is read for the empty list."""
    _lists_no_files(scenario, lambda n: n == 1)
    assert action.main() == 0
    assert len(scenario.calls("GET", "/files")) == 1 + 2               # none listed, then both pages
    assert _readings_before_the_writes(scenario) == 3
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and body.endswith("\n" + record(*ORDER))
    out = capsys.readouterr().out
    assert (f"note: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back empty: "
            "reading it again") in out
    assert out.count("history:") == 1 and "no changed files" not in out


def test_action_fails_rather_than_recommends_nothing_when_github_never_lists_the_files_it_counts(scenario, capsys):
    """Empty under every reading, the fifth as well: nothing is written, and
    the run fails rather than pass on "no changed files"."""
    _lists_no_files(scenario, lambda n: True)
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert len(scenario.calls("GET", "/files")) == action.READS and _pull_reads(scenario) == 1 + action.READS
    out, err = capsys.readouterr()
    assert out.count("came back empty: reading it again") == action.READS - 1
    assert "history:" not in out and "no changed files" not in out
    assert (f"error: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back empty on 5 of 5 "
            "readings; nothing was written") in err


def test_action_says_on_how_many_readings_the_files_came_back_empty_when_the_pull_request_keeps_changing(
        scenario, capsys):
    """Empty on one reading, files on the next, and pushed to in between —
    five readings, the list empty on three of them. Nothing is written, and the
    run fails, saying on how many readings the list came back empty."""
    _lists_no_files(scenario, lambda n: n % 2 == 1)
    pushes = itertools.count(1)
    scenario.on_files = lambda: scenario.pull.update(head_sha=f"{next(pushes):040x}")   # under each reading that lists files
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 1 + action.READS
    out, err = capsys.readouterr()
    assert out.count("got a new head while it was being read") == 2
    assert out.count("came back empty: reading it again") == 2          # the third empty reading is the last: said in the error
    assert (f"error: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back empty on 3 of 5 "
            "readings; nothing was written") in err


def test_action_fails_saying_the_pull_request_changed_when_no_list_ever_comes_and_it_keeps_changing(
        scenario, capsys):
    """Empty under every reading, and pushed to in between as well: the run
    fails saying that the pull request changed at each of the five readings, as
    no run is sure to come for the last change, and that the list fell short of
    GitHub's count at each."""
    pushes = itertools.count(1)

    def pushed_and_empty(n):
        scenario.pull.update(head_sha=f"{next(pushes):012x}{'0' * 28}")
        return True

    _lists_no_files(scenario, pushed_and_empty)
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert len(scenario.calls("GET", "/files")) == action.READS and _pull_reads(scenario) == 1 + action.READS
    out, err = capsys.readouterr()
    assert out.count("got a new head while it was being read") == action.READS - 1
    assert "came back empty" not in out and "history:" not in out
    assert (f"error: PR #{NUMBER}: its head or its base changed while its files were being read, at 5 of 5 "
            "readings, the last one included; at 5, the list of its files fell short of GitHub's count. Nothing was "
            "written, and no run is sure to come for the last change") in err


@pytest.mark.parametrize("nothing, came_to", NOTHING)
@pytest.mark.parametrize("changed, said", CLOSED_OR_DRAFT)
def test_action_leaves_alone_a_pull_request_that_is_closed_or_a_draft_again_when_nothing_came_of_the_reading(
        scenario, monkeypatch, capsys, nothing, came_to, changed, said):
    """Closed in the meantime, it is left alone whatever its files say. The
    pull request is read once more before the run ends on a reading that came
    to nothing, as before one that did not."""
    nothing(scenario, monkeypatch)
    scenario.on_files = lambda: scenario.pull.update(changed)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    out = capsys.readouterr().out
    assert said in out and came_to not in out


@pytest.mark.parametrize("nothing, _", NOTHING)
def test_action_reads_again_when_the_pull_request_is_pushed_to_and_nothing_came_of_the_reading(
        scenario, monkeypatch, capsys, nothing, _):
    """No files, or nobody to recommend, and pushed to in the meantime: the
    files of the new head are read and scored. The pull_request_target example
    does not run on a push, so no other run would come to recommend for them."""
    def push():
        scenario.pull.update(head_sha="f" * 40, changed_files=5)
        scenario.pull_files = ["java/b/H{i}.java" for i in range(5)]
        scenario.on_files = None

    nothing(scenario, monkeypatch)
    scenario.on_files = push
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body)[0] == "@BobHu"
    asked = [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")]
    assert asked == ["bobhu", "carol"]                            # alice has no history in java/b
    assert _readings_before_the_writes(scenario) == 3


@pytest.mark.parametrize("nothing, _", NOTHING)
def test_action_fails_when_the_pull_request_keeps_changing_and_nothing_came_of_the_readings(
        scenario, monkeypatch, capsys, nothing, _):
    """Changed under every reading though none had anything to post: nothing is
    written, and the run fails rather than pass. Were it to pass on "nothing to
    post" for a head that is gone, the last head would have a green run and no
    recommendation."""
    nothing(scenario, monkeypatch)
    pushes = itertools.count(1)
    scenario.on_files = lambda: scenario.pull.update(head_sha=f"{next(pushes):012x}{'0' * 28}")
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 1 + 5
    err = capsys.readouterr().err
    assert ("error: PR #7: its head or its base changed while its files were being read, at 5 of 5 readings, the "
            "last one included. Nothing was written, and no run is sure to come for the last change") in err


def test_action_reads_the_files_again_when_github_lists_fewer_than_it_counts(scenario, capsys):
    """GitHub counts the changed files on the pull request, and the files come
    from a list of their own. A list short of the count is not the list of the
    pull request's files — a recommendation made on it would be made on part of
    the diff — and it is read again, as after a change. The whole list, when it
    comes, is what is scored, and the comment says nothing of a shortfall."""
    whole = scenario.pull_files
    scenario.pull_files = whole[:149]
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == 2 and setattr(scenario, "pull_files", whole)   # after the first list
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 3
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "Made on" not in body
    out = capsys.readouterr().out
    assert (f"note: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back with 149: "
            "reading it again") in out
    assert out.count("history:") == 1 and "the recommendation is made on those" not in out


def test_action_says_in_the_comment_when_github_never_lists_all_the_files_it_counts(scenario, capsys):
    """Short of the count at every reading, the fifth as well, and the pull
    request as it was: the files listed are scored — they are all there is to
    go by — and the comment says how many of how many they are. Quietly, it
    would look like the diff was that small."""
    scenario.pull_files = scenario.pull_files[:149]
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 1 + action.READS
    body = scenario.comments[0]["body"]
    assert "\n> ℹ️ Made on 149 of the 150 files this PR changes: GitHub listed no more.\n" in body
    assert REQUESTED in body
    out = capsys.readouterr().out
    assert out.count("and its list of them came back with 149: reading it again") == action.READS - 1
    assert (f"note: PR #{NUMBER}: GitHub counts 150 changed files, and lists 149: the recommendation is made on "
            "those") in out


def test_action_takes_as_many_files_as_github_lists_of_a_pull_request_with_more(scenario, monkeypatch, capsys):
    """GitHub lists so many files of a pull request and no more (FILES_LISTED;
    3000 in its documentation). A pull request with more is not read again for
    them — no more are to be had — and the comment says what the recommendation
    is made on."""
    monkeypatch.setattr(action, "FILES_LISTED", 120)
    scenario.pull_files = scenario.pull_files[:120]
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 2
    body = scenario.comments[0]["body"]
    assert "\n> ℹ️ Made on 120 of the 150 files this PR changes: GitHub listed no more (it lists 120 at most).\n" in body
    assert "reading it again" not in capsys.readouterr().out


def test_action_reads_the_files_again_when_github_counts_them_only_at_the_reading_after_the_list(scenario, capsys):
    """GitHub counted no changed files at the first reading — a diff it had not
    worked out yet — and the list came back empty; at the reading after the
    list, it counts them. Not a pull request without files: the list is read
    again, and what comes then is scored. Gone by the first count, the run would
    end with nothing recommended, and nothing said."""
    whole = scenario.pull_files
    scenario.pull_files, scenario.pull["changed_files"] = [], 0
    readings = itertools.count(1)

    def worked_out():
        if next(readings) == 2:
            scenario.pull_files, scenario.pull["changed_files"] = whole, 150

    scenario.on_pr = worked_out
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and body.endswith("\n" + record(*ORDER))
    out = capsys.readouterr().out
    assert (f"note: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back empty: "
            "reading it again") in out
    assert "no changed files" not in out


def test_action_reads_the_files_again_when_github_counts_fewer_at_the_reading_after_the_list(scenario, capsys):
    """GitHub counted 150 files at the reading before the list and counts 149
    at the reading after it, and the list has 149. Which count was right is
    not known — the larger of the two counts — so the list is read once more;
    the counts agree then, and the 149 are scored, with nothing said in the
    comment of a shortfall."""
    scenario.pull_files = scenario.pull_files[:149]
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == 2 and scenario.pull.update(changed_files=149)
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 3
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and "Made on" not in body
    out = capsys.readouterr().out
    assert out.count(f"note: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back with 149: "
                     "reading it again") == 1


@pytest.mark.parametrize("listed_at, code", [
    pytest.param(3, 0, id="listed-at-the-third-reading"),
    pytest.param(None, 1, id="never-listed"),
])
def test_action_does_not_let_a_count_of_none_undo_the_count_given_before_for_the_same_diff(
        scenario, capsys, listed_at, code):
    """GitHub counts 150 changed files at the first reading of the pull
    request and none at the readings after it — the head, and the tip of the
    branch, as they were — and lists none of them. A count of 0 is what a
    reading made while GitHub was still working the diff out may say: it does
    not undo the 150 given before for the same diff, and the run does not end
    on "no changed files". The files are read again: listed at the third
    reading, they are scored; never listed, the run fails, as where the count
    stays."""
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == 2 and scenario.pull.update(changed_files=0)
    _lists_no_files(scenario, lambda n: listed_at is None or n < listed_at)
    assert action.main() == code
    out, err = capsys.readouterr()
    assert "no changed files" not in out
    if code:
        assert _no_writes(scenario) == [] and scenario.comments == []
        assert len(scenario.calls("GET", "/files")) == action.READS
        assert (f"error: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back empty on 5 "
                "of 5 readings; nothing was written") in err
    else:
        body = scenario.comments[0]["body"]
        assert REQUESTED in body and "Made on" not in body
        assert out.count(f"note: PR #{NUMBER}: GitHub counts 150 changed files, and its list of them came back "
                         "empty: reading it again") == 2


def test_action_takes_no_count_over_from_a_head_that_is_gone(scenario, capsys):
    """GitHub counts 150 files at the first reading; while they are read, the
    pull request is pushed to a head that changes none — GitHub counts none,
    and lists none. The count of the head before is not the new head's: the
    run ends on "no changed files", with nothing written."""
    def push():
        scenario.pull.update(head_sha="f" * 40, changed_files=0)
        scenario.pull_files = []
        scenario.on_files = None

    scenario.on_files = push
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    out = capsys.readouterr().out
    assert "got a new head while it was being read" in out
    assert f"PR #{NUMBER}: no changed files, nothing to recommend" in out


def test_action_says_how_often_the_pull_request_changed_and_how_often_its_list_fell_short(scenario, capsys):
    """Empty at the first four readings, and pushed to under the fifth: the run
    fails, for no run is sure to come for the last change, and says that it
    changed at one reading of five — not at five — and that the list fell short
    at four."""
    _lists_no_files(scenario, lambda n: n <= 4)
    scenario.on_files = lambda: scenario.pull.update(head_sha="f" * 40)     # only the fifth lists any
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    err = capsys.readouterr().err
    assert (f"error: PR #{NUMBER}: its head or its base changed while its files were being read, at 1 of 5 "
            "readings, the last one included; at 4, the list of its files fell short of GitHub's count. Nothing was "
            "written, and no run is sure to come for the last change") in err


def test_action_recommends_for_the_head_the_pull_request_has_when_it_writes(scenario, capsys):
    """A push between reading the files and writing: those were the files of
    the old head, and reviewers asked on them would be asked for a diff that is
    gone. The files of the new head are read and scored instead."""
    def push():
        scenario.pull.update(head_sha="f" * 40, changed_files=5)
        scenario.pull_files = ["java/b/H{i}.java" for i in range(5)]
        scenario.on_files = None

    scenario.on_files = push
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body)[0] == "@BobHu"
    assert _readings_before_the_writes(scenario) == 3
    assert (f"note: PR #{NUMBER} got a new head while it was being read "
            "(1234567890ab -> ffffffffffff): reading that one instead") in capsys.readouterr().out


def test_action_reads_again_when_the_pull_request_is_retargeted_while_it_is_read(scenario, capsys):
    """Against another branch it is another diff: the files read before are not
    those of the pull request any more."""
    scenario.pull["base_ref"] = "release/2.0"

    def retarget():
        scenario.pull["base_ref"] = "main"
        scenario.on_files = None

    scenario.on_files = retarget
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 3
    assert (f"note: PR #{NUMBER} was made to target main instead of release/2.0 while it was being read: "
            "reading it again") in capsys.readouterr().out


def test_action_scores_the_files_of_the_new_diff_when_the_pull_request_is_retargeted(scenario, capsys):
    """As above, where the diff is another one: what the pull request brings
    to the branch it was against is in that branch's history already, and
    against the other one it shows in another module. The files are read again,
    and it is those that are scored — on the files read before, alice would be
    asked as well, for a change that is no longer the pull request's."""
    scenario.pull["base_ref"] = "release/2.0"
    real, pages = scenario.route, []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "GET" and f"/pulls/{NUMBER}/files" in path:
            pages.append(1)
            if len(pages) == 2:                                        # the old files are read: two pages
                scenario.pull.update(base_ref="main", changed_files=5)
                scenario.pull_files = [f"java/b/H{i}.java" for i in range(5)]     # the diff against main
        return answer

    scenario.route = route
    assert action.main() == 0
    assert len(scenario.calls("GET", "/files")) == 2 + 1                # two pages of the old files, one of the new
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body)[0] == "@BobHu"
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu", "carol"]
    assert (f"note: PR #{NUMBER} was made to target main instead of release/2.0 while it was being read: "
            "reading it again") in capsys.readouterr().out


def _moved(scenario, sha: str) -> None:
    """A commit lands on the base branch of the pull request."""
    scenario.tips["main"] = sha


def test_action_reads_again_when_the_base_branch_moves_while_it_is_read(scenario, capsys):
    """The head stays and the branch targeted stays, but that branch moves on.
    The files GitHub lists are those of the pull request's diff against the
    branch, and may be others now — a pull request stacked on another, with the
    one below merged meanwhile. The files are read again, and that is what is
    scored."""
    after = "b" * 40

    def move():
        _moved(scenario, after)
        scenario.on_files = None

    scenario.on_files = move
    assert action.main() == 0
    assert len(scenario.calls("GET", "/files")) == 2 * 2                # two pages a reading
    assert _readings_before_the_writes(scenario) == 3 and len(scenario.comments) == 1
    assert (f"note: PR #{NUMBER}: the tip of its base branch moved while it was being read "
            f"({TIP_SHA[:12]} -> {after[:12]}): the diff may be another one now, reading it again") \
        in capsys.readouterr().out


def test_action_scores_the_files_of_the_new_diff_when_the_base_branch_moved(scenario, capsys):
    """As above, where the diff is another one: what the parent brought into it
    was merged with the move, and what is left of the pull request is in a
    module nobody has touched. The files are read again, and it is those that
    are scored — nothing is recommended, and nothing written. Scored on the
    files read before, reviewers would be asked for a change that is no longer
    the pull request's."""
    root = Path(os.environ["GITHUB_WORKSPACE"])
    (root / "pom.xml").write_text("<project><modules><module>java/a</module><module>java/b</module>"
                                  "<module>java/c</module></modules></project>")
    (root / "java" / "c").mkdir()
    (root / "java" / "c" / "pom.xml").write_text("<project/>")

    def move():
        _moved(scenario, "b" * 40)
        scenario.pull_files = ["java/c/X.java"]       # the diff against the new tip
        scenario.pull["changed_files"] = 1
        scenario.on_files = None

    scenario.on_files = move
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    out = capsys.readouterr().out
    assert "the tip of its base branch moved while it was being read" in out
    assert "no candidate survived filtering; nothing to post" in out


def test_action_fails_when_the_base_branch_keeps_moving_while_it_is_read(scenario, capsys):
    """Moved on under every reading, the fifth as well. As with a pull request
    that keeps getting a new head: nothing is written, and the run fails, for no
    run is sure to come for a push to the base branch."""
    tips = itertools.count(1)
    scenario.on_files = lambda: _moved(scenario, f"{next(tips):040x}")
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 1 + 5
    out, err = capsys.readouterr()
    assert ("error: PR #7: its head or its base changed while its files were being read, at 5 of 5 readings, the "
            "last one included. Nothing was written, and no run is sure to come for the last change") in err
    assert out.count("the tip of its base branch moved") == 4


def test_action_reads_where_the_branch_targeted_is_at_and_of_no_other(scenario, capsys):
    """Not the default branch's: a move of that one changes nothing for a pull
    request against another. Asked for by name, in one request with the pull
    request; the commits of the default branch within a window are another
    asking, the identity scan's, and not a reading of where it is at."""
    scenario.pull["base_ref"] = "release/2.0"
    moves = itertools.count(1)
    scenario.on_files = lambda: scenario.tips.update(main=f"{next(moves):040x}")   # the default branch moves on
    assert action.main() == 0
    assert _readings_before_the_writes(scenario) == 2 and len(scenario.comments) == 1   # not once more for it
    assert "moved" not in capsys.readouterr().out
    assert all("since=" in path for path, _ in scenario.calls("GET", "/commits"))


@pytest.mark.parametrize("reading", [1, 3, 5],
                         ids=["at-the-start", "before-the-second-request", "before-the-comment"])
def test_action_tries_a_reading_again_when_it_cannot_be_read_for_the_moment(scenario, reading):
    """A reading of the pull request fails as a request can that gh retries:
    answered 502, it is asked for again, and the run goes on as if nothing had
    happened."""
    readings = []

    def before():
        readings.append(1)
        # Queued while a reading is made — after the queue was looked at, for
        # that request —, a failure takes the next GraphQL request. Queued
        # while the second is made, that is the third: the signals were read
        # before it. Queued while the fourth is made — the one before the
        # third request —, it is the fifth, the one before the comment.
        if len(readings) == reading - 1:
            scenario.fail_queue.append(("graphql", 502, 1))

    if reading == 1:
        scenario.fail_queue.append(("graphql", 502, 1))      # the run's first request is the first reading
    else:
        scenario.on_pr = before
    assert action.main() == 0
    assert len(scenario.comments) == 1 and _pull_reads(scenario) == 5 + 1   # five readings in a run, one tried twice


def test_action_does_not_ask_where_the_branch_of_a_closed_pull_request_is(scenario, capsys):
    """Nothing is written for a pull request that is not open, so where its
    branch is does not matter — and the branch may be gone."""
    scenario.pull["state"] = "closed"
    del scenario.tips["main"]
    assert action.main() == 0
    assert scenario.calls("GET", "commits") == [] and _no_writes(scenario) == []
    assert _pull_reads(scenario) == 1                   # nothing else was even read
    assert NOT_OPEN in capsys.readouterr().out


NO_TIP = [                       # how the answer on the branch targeted falls short, and what is said of it
    pytest.param({"name": "main", "target": None},
                 f"the branch 'main' of {OWNER}/{NAME}, which the pull request targets, is gone since: GitHub says "
                 "nothing of where it is at"),
    pytest.param({"name": "main", "target": {}},
                 f"the tip of branch 'main' of {OWNER}/{NAME} came back as '', not a commit SHA"),
    pytest.param({"name": "main", "target": {"oid": "abc"}},
                 f"the tip of branch 'main' of {OWNER}/{NAME} came back as 'abc', not a commit SHA"),
]


@pytest.mark.parametrize("base, said", NO_TIP)
def test_action_fails_before_it_reads_anything_when_the_tip_of_the_base_branch_is_no_commit(
        scenario, capsys, base, said):
    """Gone by, a move of the branch would not be seen: the tip read before the
    files and the one read after would both be "nothing", and be the same."""
    scenario.pull_node = {"baseRef": base}
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.calls("GET", "/files") == []
    err = capsys.readouterr().err
    assert f"error: gh api graphql -f failed: {said}" in err and "hint:" not in err


@pytest.mark.parametrize("meanwhile, said", [
    pytest.param(False, "pull request {number} does not say which branch it targets: it is gone since, or is not to "
                        "be read with this token"),
    pytest.param(True, "the branch 'main' of {o}/{n}, which the pull request targeted, is gone since: GitHub says "
                       "nothing of it"),
], ids=["at-the-start", "while-its-files-are-read"])
def test_action_names_the_branch_when_it_cannot_be_read(scenario, capsys, meanwhile, said):
    """A 404 here names the branch the pull request says it targets — gone
    since, usually — and says that a token may not read it as well, for GitHub
    answers nothing of it either way and the two are not told apart. No hint of
    the token: that is for the errors that are about it."""
    if meanwhile:
        scenario.on_files = lambda: scenario.tips.pop("main", None)
    else:
        del scenario.tips["main"]
    assert action.main() == 1
    assert _no_writes(scenario) == []
    # the two pages of one reading, and the reading of the pull request after them found the branch gone
    assert len(scenario.calls("GET", "/files")) == (2 * 1 if meanwhile else 0)
    err = capsys.readouterr().err
    assert f"error: gh api graphql -f failed: {said.format(number=NUMBER, o=OWNER, n=NAME)}" in err
    assert "hint:" not in err


def test_action_recommends_once_the_pull_request_stops_changing_while_it_is_read(scenario, monkeypatch, capsys):
    """A new head under each of the first four readings, and then the same one:
    the files of that one are scored, and that is what is written. Four changes
    are the most the action takes; the fifth reading is its last."""
    reads = []
    real = action._pr_info

    def pr_info(*args, **kwargs):
        info = real(*args, **kwargs)
        reads.append(info["head"])
        return info

    monkeypatch.setattr(action, "_pr_info", pr_info)

    def push():                 # while the files of each of the first four readings are read
        if len(reads) <= 4:
            scenario.pull["head_sha"] = "abcd"[len(reads) - 1] * 40
            if len(reads) == 4:                    # the last push changes the files as well
                scenario.pull_files = ["java/b/H{i}.java" for i in range(5)]
                scenario.pull["changed_files"] = 5

    scenario.on_files = push
    assert action.main() == 0
    assert len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body) == ["@BobHu", "@carol"]   # not java/a: the old files
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["bobhu", "carol"]
    assert _readings_before_the_writes(scenario) == 1 + 5         # once at the start, once after each reading
    out, err = capsys.readouterr()
    assert ("note: PR #7 got a new head while it was being read (1234567890ab -> aaaaaaaaaaaa): "
            "reading that one instead") in out
    assert ("note: PR #7 got a new head while it was being read (cccccccccccc -> dddddddddddd): "
            "reading that one instead") in out
    assert out.count("got a new head") == 4 and err == ""


def test_action_fails_when_the_pull_request_keeps_changing_while_it_is_read(scenario, capsys):
    """Changed under every reading, the fifth as well. Nothing is written —
    rather than recommend for anything but the head of the moment — and the run
    fails rather than pass: no run is sure to come for the last change (the
    pull_request_target example does not run on a push, and neither example
    runs when the base branch is changed), so a green run would be the last
    word on the pull request."""
    pushes = itertools.count(1)
    scenario.on_files = lambda: scenario.pull.update(head_sha=f"{next(pushes):012x}{'0' * 28}")
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 1 + 5                        # the fifth reading is the last: not begun again
    err = capsys.readouterr().err
    assert ("error: PR #7: its head or its base changed while its files were being read, at 5 of 5 readings, the "
            "last one included. Nothing was written, and no run is sure to come for the last change") in err


# ---------- read again before each request but the first ----------

FORBIDDEN = {"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}], "data": None}
STOPPED = [                       # how the pull request is found changed before another request, and what is said
    pytest.param({"state": "closed"},
                 f"PR #{NUMBER}: not open any more (GitHub says closed) while reviews were being requested: nothing "
                 "more on this run", id="closed"),
    pytest.param({"draft": True},
                 f"PR #{NUMBER}: a draft again while reviews were being requested: nothing more on this run",
                 id="draft"),
]
NO_RECORD = ("note: reviews were requested on this run from @alice; they are on no record, and the next run finds "
             "them on the pull request's list of requested reviewers")
STOPPED_BODY = ("No recommendation is made on this run: the pull request {what} while the run was at work on it. "
                "Reviews were requested on it from {asked}.")


def _stopped(what: str, asked: str, *record_args, **record_kwargs) -> str:
    """The comment of a run that stopped once it had requested a review."""
    return "\n".join([MARKER, "", STOPPED_BODY.format(what=what, asked=asked), "",
                      record(*record_args, **record_kwargs)])


def _after_the_first_request(scenario, change) -> None:
    """`change` as soon as GitHub answered the first review request of the run,
    and not before. The next would be sent on the strength of a reading of the
    pull request made before that one."""
    real = scenario.route

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path:
            scenario.route = real
            change()
        return answer

    scenario.route = route


@pytest.mark.parametrize("changed, said", STOPPED)
def test_action_stops_when_the_pull_request_is_closed_or_a_draft_again_before_another_request(
        scenario, capsys, changed, said):
    """The first request took time, in which the pull request was closed — or
    turned back into a draft. Not waiting on a review now, no more is asked for
    it, and the recommendation is not posted: the run ends as one does that
    found it so at the start. The comment that says the run stopped keeps the
    record of the one asked."""
    _after_the_first_request(scenario, lambda: scenario.pull.update(changed))
    assert action.main() == 0
    what = "was closed" if "closed" in said else "was made a draft again"
    assert _asked(scenario) == ["alice"] and [c["body"] for c in scenario.comments] == [
        _stopped(what, "`alice`", "alice")]
    out, err = capsys.readouterr()
    assert said in out and NO_RECORD not in err


ANOTHER = [                        # what the pull request became in the time the first request took, and what is said
    pytest.param({"head_sha": "f" * 40},
                 f"error: PR #{NUMBER} got a new head while reviews were being requested "
                 "(1234567890ab -> ffffffffffff): no more was requested and the recommendation was not posted. The "
                 "run of that head recommends; where none comes, re-run this job", id="another-head"),
    pytest.param({"base_ref": "release/2.0"},
                 f"error: PR #{NUMBER} was made to target 'release/2.0' instead of 'main' while reviews were being "
                 "requested: no more was requested and the recommendation was not posted. No run comes for that: "
                 "re-run this job", id="another-branch"),
]


@pytest.mark.parametrize("changed, said", ANOTHER)
def test_action_fails_when_the_pull_request_got_another_head_or_branch_before_another_request(
        scenario, capsys, changed, said):
    """Pushed to, or made to target another branch, in the time the first
    request took. The files scored are not the pull request's any more, and
    reviewers would be asked for a diff that is gone. No more is requested, the
    recommendation is not posted — the comment that says the run stopped and
    keeps the record is —, and the run fails: a run that passed would be the
    last word on the pull request."""
    _after_the_first_request(scenario, lambda: scenario.pull.update(changed))
    assert action.main() == 1
    what = "got a new head" if "head_sha" in changed else "was made to target another branch"
    assert _asked(scenario) == ["alice"] and [c["body"] for c in scenario.comments] == [
        _stopped(what, "`alice`", "alice")]
    out, err = capsys.readouterr()
    assert said in err and NO_RECORD not in err and "error: PR #" not in out


def test_action_reads_who_has_reviewed_before_the_pull_request_ahead_of_another_request(scenario, capsys):
    """Before the second request, who has submitted a review is read first, and
    the pull request after it: that is the last reading before the request.
    Here the pull request is pushed to while the reviews are being listed. The
    other way round, the reading before would have found it as it was, and the
    request would have gone out for a diff that is gone."""
    _after_the_first_request(scenario, lambda: setattr(
        scenario, "on_reviews", lambda: scenario.pull.update(head_sha="f" * 40)))
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and [c["body"] for c in scenario.comments] == [
        _stopped("got a new head", "`alice`", "alice")]
    after = scenario.requests[_at(scenario, "requested_reviewers")[-1] + 1:]
    assert [(method, path.split("?")[0]) for method, path, _ in after] == [
        ("GET", f"/{SLUG}/pulls/{NUMBER}/reviews"), ("POST", "/graphql"),
        ("POST", "/graphql"),                                    # the comments listed again
        ("POST", f"/{SLUG}/issues/{NUMBER}/comments")]          # the comment that keeps the record
    assert _listings(scenario) == 2
    assert f"error: PR #{NUMBER} got a new head while reviews were being requested" in capsys.readouterr().err


@pytest.mark.parametrize("seen_at, asked, said, recorded", [
    pytest.param(3, ["alice"], "Reviews requested from @alice. Not asked, as this action asks at most 3 reviewers per "
                 "pull request: @BobHu and @carol.", record("zed", "alice", "yan"), id="before-a-request"),
    pytest.param(5, ["alice", "bobhu"], "Reviews requested from @alice and @BobHu. Not asked, as this action asks at "
                 "most 3 reviewers per pull request: @carol.", record("zed", "alice", "bobhu", "yan"),
                 id="before-the-comment"),
])
def test_action_holds_the_place_of_a_request_an_earlier_run_could_not_confirm_once_it_shows(
        scenario, capsys, seen_at, asked, said, recorded):
    """An earlier run asked yan and could not confirm it; at the start of this
    run yan is on neither list, and nothing is held for them. The request shows
    on the pull request at a later reading — before the second request, or only
    before the comment — and from then on it holds its place: no one more is
    asked in it, and the record the comment keeps has them."""
    scenario.comments = [_old("zed", unconfirmed=["yan"])]
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == seen_at and scenario.pull["requested_reviewers"].append("yan")
    assert action.main() == 0
    assert _asked(scenario) == asked
    body = scenario.comments[0]["body"]
    assert said in body and body.endswith("\n" + recorded)
    assert ("note: the review request an earlier run could not confirm for @yan is to be seen on the pull request "
            "now: their place is held") in capsys.readouterr().out


def test_action_finds_on_the_list_who_a_run_that_stopped_asked(scenario, capsys):
    """The run before asked alice, and stopped: the pull request got a new
    head. Its comment keeps the record; the next run finds them on the pull
    request's list of requested reviewers as well, asks for the other two, and
    edits that comment in place, the record kept."""
    _after_the_first_request(scenario, lambda: scenario.pull.update(head_sha="f" * 40))
    assert action.main() == 1
    scenario.requests.clear()
    assert action.main() == 0
    assert _asked(scenario) == ["bobhu", "carol"] and len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @BobHu and @carol. Already requested: @alice." in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))


@pytest.mark.parametrize("changed, code", [
    pytest.param({"state": "closed"}, 0, id="closed"),
    pytest.param({"head_sha": "f" * 40}, 1, id="another-head"),
    pytest.param({"base_ref": "release/2.0"}, 1, id="another-branch"),
])
def test_action_does_not_send_a_request_again_when_the_pull_request_changed_while_gh_waited(
        scenario, monkeypatch, capsys, changed, code):
    """The first try of the request for alice failed as gh retries a failure,
    and gh waits before it sends it again. In that wait the pull request
    changed. Before the try that follows the wait the pull request is read once
    more (`_ask`): not sent again, and nothing more on this run. The first try
    may have landed all the same, answer or no answer: the log says so, and
    nothing else claims the place: the comment that says the run stopped
    keeps it, unconfirmed."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(changed))
    scenario.fail_queue.append(("requested_reviewers", 502, 1))
    assert action.main() == code
    what = {0: "was closed"}.get(code) or ("got a new head" if "head_sha" in changed else
                                           "was made to target another branch")
    assert _asked(scenario) == ["alice"] and [c["body"] for c in scenario.comments] == ["\n".join([
        MARKER, "", f"No recommendation is made on this run: the pull request {what} while the run was at work on "
        "it. It is not known whether the review request for `alice` reached GitHub (injected 502 (HTTP 502)).", "",
        record(unconfirmed=["alice"])])]
    out, err = capsys.readouterr()
    assert "they are on no record" not in err
    assert ("while reviews were being requested: nothing more on this run" in out) is (code == 0)
    assert ("error: PR #" in err and "while reviews were being requested" in err) is (code == 1)


def test_action_fails_when_the_pull_request_cannot_be_read_before_a_request_is_sent_again(
        scenario, monkeypatch, capsys):
    """As above, where the pull request cannot be read in the wait: the reading
    is refused. Whether the pull request is still as it was read for the run is
    not known, nor whether the first try landed. The request is not sent again,
    nobody else is asked, no comment is posted, and the run fails, saying both:
    taken for the answer to the request, the refusal would say it was not
    carried out, and gone on from, the requests that follow would be sent on the
    strength of a reading that may no longer hold. The next run goes by the pull
    request's list of requested reviewers for alice."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 1))   # the first try for alice: not confirmed
    readings = []

    def before_the_try_again(text, body):
        """The reading before the try that follows the wait is refused: the third
        of the run, the first being at the start and the second after the files."""
        if "baseRef {" in text:
            readings.append(1)
            if len(readings) == 3:
                return 200, FORBIDDEN
        return None

    scenario.graphql_as = before_the_try_again
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and _issue_writes(scenario) == [] and scenario.comments == []
    assert len(readings) == _pull_reads(scenario) == 3
    assert (f"error: gh api {SLUG}/pulls/{NUMBER}/requested_reviewers failed: review request for @alice: it is not "
            "known whether it landed (injected 502 (HTTP 502)), and the pull request could not be read before it was "
            "to be sent again (GraphQL answered with errors: FORBIDDEN: Resource not accessible by integration)"
            ) in capsys.readouterr().err


def test_action_does_not_send_a_request_again_that_the_reading_before_it_finds_on_the_list(
        scenario, monkeypatch, capsys):
    """The first try of the request for alice was not confirmed, and they were on
    neither list at the asking after it nor at the one after the wait. The
    reading of the pull request before the try again finds them requested — a
    request can take a moment to show. It landed: it is not sent again."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 1))   # the first try for alice: not confirmed
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == 3 and scenario.pull["requested_reviewers"].append("alice")
    assert action.main() == 0
    assert _asked(scenario) == ORDER                               # alice once
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and body.endswith("\n" + record(*ORDER))
    out = capsys.readouterr().out
    assert ("note: the review request for @alice was not to be found as soon as its answer went astray, and is by "
            "the reading before it was to be sent again: taken as done") in out


@pytest.mark.parametrize("answered", ["nothing, three times", "errors", "another shape"],
                         ids=["no-answer", "errors", "another-shape"])
def test_action_fails_when_it_cannot_read_the_pull_request_again_before_another_request(
        scenario, capsys, answered):
    """The reading before the second request fails. Whether the pull request is
    still as it was read for the run is not known: no more is asked, and the
    run fails. No request is in the air — the one before being settled — and no
    comment was posted, so the log names who was asked."""
    readings = []

    def before():
        readings.append(1)
        # Set up while the reading before is made, the one after the files: a
        # failure queued takes the next GraphQL request, the third reading.
        if len(readings) == 2:
            if answered == "errors":
                scenario.graphql_as = lambda text, body: (200, FORBIDDEN) if "baseRef {" in text else None
            elif answered == "nothing, three times":
                scenario.fail_queue.append(("graphql", 502, 3))
        if len(readings) == 3 and answered == "another shape":
            scenario.pull_node = {"author": "dave"}        # this very reading: called before it is answered

    scenario.on_pr = before
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and _issue_writes(scenario) == [] and scenario.comments == []
    said = {"errors": "GraphQL answered with errors: FORBIDDEN: Resource not accessible by integration",
            "nothing, three times": "gh: injected 502 (HTTP 502)",
            "another shape": "the author of pull request 7 came back as 'dave', not an object"}[answered]
    err = capsys.readouterr().err
    assert f"error: gh api graphql -f failed: {said}" in err and NO_RECORD in err


# ---------- read again before the comment ----------

BEFORE_THE_COMMENT = [            # how the pull request is found changed after the last request, and what is said
    pytest.param({"state": "closed"},
                 f"PR #{NUMBER}: not open any more (GitHub says closed) before its comment was posted: nothing more "
                 "on this run", 0, id="closed"),
    pytest.param({"draft": True},
                 f"PR #{NUMBER}: a draft again before its comment was posted: nothing more on this run", 0,
                 id="draft"),
    pytest.param({"head_sha": "f" * 40},
                 f"error: PR #{NUMBER} got a new head before its comment was posted (1234567890ab -> ffffffffffff): "
                 "no more was requested and the recommendation was not posted. The run of that head recommends; where "
                 "none comes, re-run this job", 1, id="another-head"),
    pytest.param({"base_ref": "release/2.0"},
                 f"error: PR #{NUMBER} was made to target 'release/2.0' instead of 'main' before its comment was "
                 "posted: no more was requested and the recommendation was not posted. No run comes for that: re-run "
                 "this job", 1, id="another-branch"),
]
NO_RECORD_ALL = ("note: reviews were requested on this run from @alice, @bobhu and @carol; they are on no record, "
                 "and the next run finds them on the pull request's list of requested reviewers")


def _after_the_last_request(scenario, change) -> None:
    """`change` as soon as GitHub answered the last review request of the run,
    and not before. The comment would be posted on the strength of a reading of
    the pull request made before the first."""
    real = scenario.route
    answered = []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path:
            answered.append(1)
            if len(answered) == len(ORDER):
                scenario.route = real
                change()
        return answer

    scenario.route = route


@pytest.mark.parametrize("changed, said, code", BEFORE_THE_COMMENT)
def test_action_posts_no_recommendation_when_the_pull_request_changed_while_reviews_were_requested(
    scenario, capsys, changed, said, code):
    """The requests took time, in which the pull request was closed, turned
    back into a draft, was pushed to, or made to target another branch. The
    recommendation would be for the pull request as it was: not posted, and
    the run ends as one does that found it so before a request that follows.
    The comment that says the run stopped keeps the record of those asked."""
    _after_the_last_request(scenario, lambda: scenario.pull.update(changed))
    assert action.main() == code
    what = {"state": "was closed", "draft": "was made a draft again", "head_sha": "got a new head",
            "base_ref": "was made to target another branch"}[next(iter(changed))]
    assert _asked(scenario) == ORDER and [c["body"] for c in scenario.comments] == [
        _stopped(what, "`alice`, `BobHu` and `carol`", *ORDER)]
    assert _pull_reads(scenario) == 5                  # the last is the one before the comment
    out, err = capsys.readouterr()
    assert said in (out if code == 0 else err) and "while reviews were being requested" not in out + err
    assert NO_RECORD_ALL not in err and ("error: PR #" not in out)
    if code == 0:
        assert "error:" not in err


def test_action_posts_its_comment_when_only_the_base_branch_moved_while_reviews_were_requested(scenario):
    """As between two requests (`_unchanged`): a move of the branch is not
    compared before the comment either."""
    _after_the_last_request(scenario, lambda: scenario.tips.update(main="b" * 40))
    assert action.main() == 0
    assert _asked(scenario) == ORDER and len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and body.endswith("\n" + record(*ORDER))


def test_action_finds_on_the_list_whom_a_run_that_stopped_before_its_comment_asked(scenario):
    """The run before asked all three, and stopped before its comment: the
    pull request got a new head. Its comment keeps the record; the next run
    finds all three on the pull request's list of requested reviewers as well,
    asks nobody, names them as already requested, and keeps the record."""
    _after_the_last_request(scenario, lambda: scenario.pull.update(head_sha="f" * 40))
    assert action.main() == 1
    scenario.requests.clear()
    assert action.main() == 0
    assert _asked(scenario) == [] and len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert "Already requested: @alice, @BobHu and @carol." in body
    assert body.endswith("\n" + record(*ORDER))


@pytest.mark.parametrize("answered", ["nothing, three times", "errors"], ids=["no-answer", "errors"])
def test_action_fails_when_it_cannot_read_the_pull_request_again_before_its_comment(scenario, capsys, answered):
    """The reading before the comment fails. Whether the pull request is still
    as it was read for the run is not known: no comment is posted, and the run
    fails. No request is in the air — each answered — and no comment was
    posted, so the log names who was asked."""
    readings = []

    def before():
        readings.append(1)
        # Set up while the fourth reading is made, the one before the third
        # request: a failure queued takes the next GraphQL request, the reading
        # before the comment.
        if len(readings) == 4:
            if answered == "errors":
                scenario.graphql_as = lambda text, body: (200, FORBIDDEN) if "baseRef {" in text else None
            else:
                scenario.fail_queue.append(("graphql", 502, 3))

    scenario.on_pr = before
    assert action.main() == 1
    assert _asked(scenario) == ORDER and _issue_writes(scenario) == [] and scenario.comments == []
    said = ("GraphQL answered with errors: FORBIDDEN: Resource not accessible by integration"
            if answered == "errors" else "gh: injected 502 (HTTP 502)")
    err = capsys.readouterr().err
    assert f"error: gh api graphql -f failed: {said}" in err and NO_RECORD_ALL in err


def test_action_does_not_request_one_who_reviewed_after_the_request_before(scenario, capsys):
    """BobHu gives their review while the request for alice is being made —
    asked for it by hand before. Who has submitted a review is read again
    before the next request, and they are not asked for the review they just gave."""
    _after_the_first_request(
        scenario, lambda: scenario.reviews.append({"user": {"login": "BobHu"}, "state": "APPROVED"}))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @carol. Already reviewed: @BobHu." in body
    assert body.endswith("\n" + record("alice", "carol"))


def test_action_does_not_request_one_who_was_put_on_the_list_after_the_request_before(scenario, capsys):
    """Carol is put on the list — in the Reviewers box — while the request for
    alice is being made. Waited for already: not asked again."""
    _after_the_first_request(scenario, lambda: scenario.pull["requested_reviewers"].append("carol"))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @BobHu. Already requested: @carol." in body


def test_action_goes_on_requesting_when_the_base_branch_moves_while_reviews_are_being_requested(scenario):
    """A move of the branch is not compared once the requests begin
    (`_unchanged`): on a busy branch it moves every few minutes, and stopped
    for every move, a run would fail as a rule."""
    _after_the_first_request(scenario, lambda: scenario.tips.update(main="b" * 40))
    assert action.main() == 0
    assert _asked(scenario) == ORDER
    body = scenario.comments[0]["body"]
    assert REQUESTED in body and body.endswith("\n" + record(*ORDER))


def test_action_fails_naming_the_branch_when_it_is_gone_before_another_request(scenario, capsys):
    """Gone in the time the first request took, and the pull request open
    still: as if gone while its files were read."""
    _after_the_first_request(scenario, lambda: scenario.tips.pop("main"))
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and _issue_writes(scenario) == [] and scenario.comments == []
    err = capsys.readouterr().err
    assert (f"error: gh api graphql -f failed: the branch 'main' of {OWNER}/{NAME}, which the pull request "
            "targeted, is gone since: GitHub says nothing of it") in err
    assert NO_RECORD in err


# ---------- one answer, for the pull request and for where its branch is ----------

def _answered(fake: FakeGitHub, part: str, answer, status: int = 200) -> None:
    """Every GraphQL query whose text holds `part` is answered with `answer`,
    as the test gives it, instead of what the API would say."""
    fake.graphql_as = lambda text, body: (status, answer) if part in text else None


def test_pr_info_asks_for_the_pull_request_and_its_branch_in_one_request(fake_gh):
    """Lowercase logins and SHAs, as GitHub spells them anywhere else; the name
    of the branch without the spaces round it; who is requested, as a set."""
    fake_gh.pull = {"number": NUMBER, "user": "Dave", "created_at": REF, "changed_files": 3,
                    "base_ref": "release/2.0", "head_sha": HEAD_SHA.upper(), "requested_reviewers": ["alice"]}
    fake_gh.requested_as["alice"] = "Alice"
    fake_gh.tips = {"release/2.0": "A" * 40}
    assert action._pr_info(OWNER, NAME, NUMBER) == {
        "state": "open", "author": "dave", "authorType": "User", "createdAt": REF, "draft": False,
        "changedFiles": 3, "baseRef": "release/2.0", "head": HEAD_SHA, "reviewers": {"alice"}, "baseTip": "a" * 40}
    assert len(fake_gh.requests) == 1
    _, _, body = fake_gh.requests[0]
    assert (body["owner"], body["name"], body["number"]) == (OWNER, NAME, NUMBER)     # the number, as a number
    asked = " ".join(body["query"].split())
    for field in ("state", "isDraft", "createdAt", "changedFiles", "author { login __typename }", "headRefOid",
                  "baseRef { name target { ... on Commit { oid } } }",
                  "reviewRequests(first: 100) { pageInfo { hasNextPage } nodes { requestedReviewer { "
                  "... on User { login } } } } }"):
        assert field in asked


ANSWERED_WITH_ERRORS = [      # an answer with errors, and the status its REST answer would have had
    pytest.param({"errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a PullRequest with the number of 7."}],
                  "data": {"repository": None}}, 404, id="not-found"),
    pytest.param({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}],
                  "data": {"repository": {"pullRequest": None}}}, 403, id="forbidden"),
    pytest.param({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded."}], "data": None},
                 429, id="rate-limited"),
    pytest.param({"errors": [{"message": "Some field errored."}], "data": {"repository": {"pullRequest": {}}}},
                 None, id="no-type"),
]


@pytest.mark.parametrize("answer, status", ANSWERED_WITH_ERRORS)
def test_pr_info_raises_an_answer_with_errors_rather_than_reads_what_came_of_it(fake_gh, answer, status):
    """`gh` exits 0 on such an answer and prints it as it is (2.88.0): the
    errors, and null where something was not read. Read on from, the null would
    pass for a repository without the pull request, and the run would end
    without a word. The failure carries the status its REST answer would have
    had, for what `_hint` makes of it."""
    _answered(fake_gh, "baseRef {", answer)
    with pytest.raises(GhError) as info:
        action._pr_info(OWNER, NAME, NUMBER)
    error = answer["errors"][0]
    said = f"{error['type']}: {error['message']}" if "type" in error else error["message"]
    assert str(info.value) == f"gh api graphql -f failed: GraphQL answered with errors: {said}"
    assert info.value.status == status and len(fake_gh.requests) == 1


@pytest.mark.parametrize("answer, said", [
    pytest.param({"data": {"repository": None}},
                 "there is no repository acme/widgets, or none this token may read (GitHub says nothing of it)"),
    pytest.param({"data": {"repository": {"pullRequest": None}}},
                 "there is no pull request 7 in acme/widgets, or none this token may read (GitHub says nothing of it)"),
], ids=["no-repository", "no-pull-request"])
def test_pr_info_raises_github_s_silence_as_not_found(fake_gh, answer, said):
    """Null, and no error to say why: a 404 that came in another shape. Raised
    as one, and with the hint that goes with it."""
    _answered(fake_gh, "baseRef {", answer)
    with pytest.raises(GhError) as info:
        action._pr_info(OWNER, NAME, NUMBER)
    assert str(info.value) == f"gh api graphql -f failed: {said}" and info.value.status == 404
    assert action._hint(info.value).startswith("the token was not allowed to do this")


@pytest.mark.parametrize("answer, said", [
    pytest.param({"data": {"repository": {"pullRequest": "OPEN"}}},
                 "the answer on pull request 7 is not an object, as GraphQL gives one"),
    pytest.param({"data": {"repository": ["acme/widgets"]}},
                 "the answer on the repository is not an object, as GraphQL gives one"),
], ids=["pull-request", "repository"])
def test_pr_info_raises_an_answer_in_another_shape_than_graphql_gives(fake_gh, answer, said):
    """Not a 404, and no hint of the token with it: of the token, such an answer says nothing."""
    _answered(fake_gh, "baseRef {", answer)
    with pytest.raises(GhError) as info:
        action._pr_info(OWNER, NAME, NUMBER)
    assert str(info.value) == f"gh api graphql -f failed: {said}"
    assert info.value.status is None and action._hint(info.value) == ""


ARGS = ["api", "graphql", "-f", "query=..."]   # what a failure says of itself: `gh`, and three words of the call


def _node(**over) -> dict:
    """A pull request as one GraphQL answer has it, with `over` in place of its
    fields."""
    return {
        "state": "OPEN", "isDraft": False, "createdAt": REF, "changedFiles": 3,
        "author": {"login": "Dave", "__typename": "User"},
        "baseRef": {"name": " main ", "target": {"oid": TIP_SHA.upper()}}, "headRefOid": " " + HEAD_SHA.upper(),
        "reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"requestedReviewer": {"login": " Alice "}},
            {"requestedReviewer": {}},              # a team: nothing is asked of it
            {"requestedReviewer": None},            # asked of nobody
        ]},
        **over,
    }


def _fields(node: dict, known_base: str = "") -> dict:
    return action._pr_fields(node, ARGS, OWNER, NAME, NUMBER, known_base)


def test_pr_fields_reads_the_answer_as_the_action_needs_it():
    assert _fields(_node()) == {
        "state": "open", "author": "dave", "authorType": "User", "createdAt": REF, "draft": False,
        "changedFiles": 3, "baseRef": "main", "head": HEAD_SHA, "reviewers": {"alice"}, "baseTip": TIP_SHA}


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_pr_fields_keeps_a_blank_in_a_branch_name_that_git_allows(state):
    """git allows a branch name to end in U+00A0. Stripped, `main` and that
    one would pass for one branch, and a pull request made to target the
    other for one unchanged."""
    node = _node(state=state, baseRef={"name": "\u00a0main\u00a0 ", "target": {"oid": TIP_SHA}})
    assert _fields(node)["baseRef"] == "\u00a0main\u00a0"


NO_LIST = "the list of requested reviewers of pull request 7 came back in another shape than the API's"
ANOTHER_SHAPE = [            # a field as it must not come back, and what is said of it
    pytest.param({"state": "locked"}, "the state of pull request 7 came back as 'locked', not OPEN, CLOSED or MERGED"),
    pytest.param({"state": None}, "the state of pull request 7 came back as None, not OPEN, CLOSED or MERGED"),
    pytest.param({"state": 1}, "the state of pull request 7 came back as 1, not OPEN, CLOSED or MERGED"),
    pytest.param({"isDraft": None}, "the draft mark of pull request 7 came back as None, not true or false"),
    pytest.param({"isDraft": "false"}, "the draft mark of pull request 7 came back as 'false', not true or false"),
    pytest.param({"createdAt": None}, "the time pull request 7 was created at came back as None, not a time"),
    pytest.param({"createdAt": "yesterday"},
                 "the time pull request 7 was created at came back as 'yesterday', not a time"),
    pytest.param({"createdAt": 7}, "the time pull request 7 was created at came back as 7, not a string"),
    pytest.param({"changedFiles": None},
                 "the number of changed files of pull request 7 came back as None, not a whole number"),
    pytest.param({"changedFiles": True},
                 "the number of changed files of pull request 7 came back as True, not a whole number"),
    pytest.param({"changedFiles": -1},
                 "the number of changed files of pull request 7 came back as -1, not a whole number"),
    pytest.param({"changedFiles": "3"},
                 "the number of changed files of pull request 7 came back as '3', not a whole number"),
    pytest.param({"changedFiles": 1.5},
                 "the number of changed files of pull request 7 came back as 1.5, not a whole number"),
    pytest.param({"author": {"login": 7, "__typename": "User"}},
                 "the author of pull request 7 came back as 7, not a string"),
    pytest.param({"author": {"login": "dave", "__typename": 1}},
                 "the type of the account that opened pull request 7 came back as 1, not a string"),
    # Taken for null, an author that is not an object would pass for an account
    # that is gone, past the filters of the author and of bots.
    pytest.param({"author": "dave"}, "the author of pull request 7 came back as 'dave', not an object"),
    pytest.param({"author": ["dave"]}, "the author of pull request 7 came back as ['dave'], not an object"),
    pytest.param({"author": {}}, "the author of pull request 7 came back as {}, without a login and a type"),
    pytest.param({"author": {"login": "dave"}},
                 "the author of pull request 7 came back as {'login': 'dave'}, without a login and a type"),
    pytest.param({"author": {"login": " ", "__typename": "User"}},
                 "the author of pull request 7 came back as {'login': ' ', '__typename': 'User'}, without a login and "
                 "a type"),
    pytest.param({"headRefOid": None}, "the head commit of pull request 7 came back as '', not a commit SHA"),
    pytest.param({"headRefOid": "main"}, "the head commit of pull request 7 came back as 'main', not a commit SHA"),
    pytest.param({"headRefOid": HEAD_SHA[:-1]},
                 f"the head commit of pull request 7 came back as '{HEAD_SHA[:-1]}', not a commit SHA"),
    pytest.param({"headRefOid": 5}, "the head commit of pull request 7 came back as 5, not a commit SHA"),
    pytest.param({"baseRef": {}}, "the branch pull request 7 targets came back as None, not the name of a branch"),
    pytest.param({"baseRef": {"name": "  "}},
                 "the branch pull request 7 targets came back as '  ', not the name of a branch"),
    pytest.param({"baseRef": "main"}, "the branch pull request 7 targets came back as 'main', not an object"),
    pytest.param({"state": "MERGED", "baseRef": ["main"]},
                 "the branch pull request 7 targets came back as ['main'], not an object"),
    pytest.param({"baseRef": {"name": "main", "target": "abc"}},
                 "the tip of branch 'main' of acme/widgets came back as 'abc', not an object"),
    pytest.param({"reviewRequests": None}, NO_LIST),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": {}}}, NO_LIST),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": "false"}, "nodes": []}}, NO_LIST),
    pytest.param({"reviewRequests": {"pageInfo": {}, "nodes": []}}, NO_LIST),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": True}, "nodes": []}},
                 "more than 100 reviewers are requested on pull request 7: it is not read whether a candidate is "
                 "among them, and nothing is written"),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"requestedReviewer": {"login": 7}}]}},
                 "a requested reviewer of pull request 7 came back as 7, not a string"),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [7]}},
                 "a requested reviewer of pull request 7 came back as 7, not an object"),
    # Taken for nobody, a reviewer who is requested would be asked again.
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"requestedReviewer": "alice"}]}},
                 "a requested reviewer of pull request 7 came back as 'alice', not an object"),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"requestedReviewer": {"login": None}}]}},
                 "a requested reviewer of pull request 7 came back as None, not a string"),
    pytest.param({"reviewRequests": {"pageInfo": {"hasNextPage": False}, "nodes": [{"requestedReviewer": {"login": " "}}]}},
                 "a requested reviewer of pull request 7 came back as ' ', not a login"),
]


@pytest.mark.parametrize("over, said", ANOTHER_SHAPE)
def test_pr_fields_raises_a_field_in_another_shape_rather_than_reads_it_as_something(over, said):
    """Read as something it is not, the run would end without a word — a state
    as closed, a count as 0 — or write for another state of things: a missing
    draft mark as false, a list not read as a list of nobody, a branch not
    named, so that a change of it would not be seen."""
    with pytest.raises(GhError) as info:
        _fields(_node(**over))
    assert str(info.value) == f"gh api graphql -f failed: {said}"
    assert info.value.status is None and action._hint(info.value) == ""


SILENT = [            # how the answer says nothing of the branch targeted, and what is made of it
    pytest.param({"baseRef": None}, "",
                 "pull request 7 does not say which branch it targets: it is gone since, or is not to be read with "
                 "this token", 404),
    pytest.param({"baseRef": None}, "main",
                 "the branch 'main' of acme/widgets, which the pull request targeted, is gone since: GitHub says "
                 "nothing of it", 404),
    pytest.param({"baseRef": {"name": "main", "target": None}}, "",
                 "the branch 'main' of acme/widgets, which the pull request targets, is gone since: GitHub says "
                 "nothing of where it is at", 200),
    pytest.param({"baseRef": {"name": "main", "target": {}}}, "",
                 "the tip of branch 'main' of acme/widgets came back as '', not a commit SHA", 200),
    pytest.param({"baseRef": {"name": "main", "target": {"oid": "abc"}}}, "",
                 "the tip of branch 'main' of acme/widgets came back as 'abc', not a commit SHA", 200),
]


@pytest.mark.parametrize("over, known_base, said, status", SILENT)
def test_pr_fields_raises_github_s_silence_on_the_branch_as_one_gh_would_not_retry(over, known_base, said, status):
    """Not to be had once and for all — asked again, the answer comes the same
    — so it is raised as such (`_NoTip`), with a status by which `is_transient`
    tells it from a failure gh retries. Gone by as one of those, the run would
    go on to write against a branch whose moves it cannot see."""
    with pytest.raises(action._NoTip) as info:
        _fields(_node(**over), known_base)
    assert str(info.value) == f"gh api graphql -f failed: {said}"
    assert info.value.status == status and not reviewlog.is_transient(info.value)
    assert action._hint(info.value) == ""


@pytest.mark.parametrize("state, read", [("CLOSED", "closed"), ("MERGED", "merged")])
def test_pr_fields_asks_nothing_of_the_branch_of_a_pull_request_that_is_not_open(state, read):
    """Its branch may be gone since — deleted after the pull request was merged
    — and its tip is compared for nobody: gone, or no commit, the answer raises
    nothing."""
    for base in (None, {"name": " main ", "target": None}, {"name": "main", "target": {"oid": "abc"}}):
        got = _fields(_node(state=state, baseRef=base))
        assert (got["state"], got["baseTip"]) == (read, "")
        assert got["baseRef"] == (base["name"].strip() if base else "")


# ---------- GraphQL answers that are no answer ----------

QUERY = ["api", "graphql", "-f", "query={ viewer { login } }"]
WITH_ERRORS = [
    pytest.param({"errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a Repository."}]},
                 "GraphQL answered with errors: NOT_FOUND: Could not resolve to a Repository.", 404, id="not-found"),
    pytest.param({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}]},
                 "GraphQL answered with errors: FORBIDDEN: Resource not accessible by integration", 403,
                 id="forbidden"),
    pytest.param({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded."}]},
                 "GraphQL answered with errors: RATE_LIMITED: API rate limit exceeded.", 429, id="rate-limited"),
    pytest.param({"errors": [{"message": "Some field errored."}], "data": {"repository": None}},
                 "GraphQL answered with errors: Some field errored.", None, id="no-type"),
    pytest.param({"errors": [{"type": "X", "message": "One."}, "yesterday"]},
                 "GraphQL answered with errors: X: One.; 'yesterday'", None, id="one-no-object"),
    pytest.param({"errors": {"message": "odd"}}, "GraphQL answered with errors: odd", None, id="not-a-list"),
]
NO_ANSWER = [
    *WITH_ERRORS,
    pytest.param({"data": None}, "GraphQL answered with no data", None, id="no-data"),
    pytest.param({"errors": []}, "GraphQL answered with no data", None, id="neither"),
    pytest.param([], "GraphQL answered something else than an object", None, id="a-list"),
]


@pytest.mark.parametrize("answer, said, status", NO_ANSWER)
def test_graphql_json_raises_an_answer_that_is_no_answer(fake_gh, answer, said, status):
    """`gh` exits 0 on such an answer and prints it as it is (2.88.0). Gone on
    with, null would pass for a repository without pull requests, or a pull
    request without comments, and a run would go on to write on the strength of
    that. The error carries the status its REST answer would have had, for what
    the callers make of it. It is not asked for again: the answer would be the
    same."""
    _answered(fake_gh, "viewer", answer)
    with pytest.raises(GhError) as info:
        reviewlog.graphql_json(QUERY)
    assert str(info.value) == f"gh api graphql -f failed: {said}"
    assert info.value.status == status and len(fake_gh.requests) == 1


def test_graphql_json_answers_with_what_came_when_nothing_is_wrong_with_it(fake_gh):
    answer = {"data": {"viewer": {"login": "x"}}, "errors": []}
    _answered(fake_gh, "viewer", answer)
    assert reviewlog.graphql_json(QUERY) == answer


def test_graphql_json_raises_gh_s_own_failure_when_no_answer_is_2xx(fake_gh):
    """The answer never being 2xx, gh is the one to fail — after its tries —
    and that failure is raised as it is."""
    fake_gh.query_status = lambda text: 502
    with pytest.raises(GhError) as info:
        reviewlog.graphql_json(QUERY)
    assert str(info.value) == "gh api graphql -f failed: gh: injected 502 (HTTP 502)"
    assert info.value.status == 502 and reviewlog.is_transient(info.value)
    assert len(fake_gh.requests) == 3


def test_our_comments_raises_an_answer_with_errors(fake_gh):
    """Read on from, null would pass for a pull request without comments: each
    run would post one more."""
    _answered(fake_gh, "comments(first", FORBIDDEN)
    with pytest.raises(GhError) as info:
        action._our_comments(OWNER, NAME, NUMBER)
    assert str(info.value) == ("gh api graphql -f failed: GraphQL answered with errors: FORBIDDEN: Resource not "
                               "accessible by integration")
    assert info.value.status == 403


def test_fetch_merged_prs_raises_an_answer_with_errors(fake_gh):
    """Read on from, null would pass for a repository without merged pull
    requests: reviewers would be asked without their review records."""
    _answered(fake_gh, "states: MERGED", FORBIDDEN)
    with pytest.raises(GhError) as info:
        fetch_merged_prs(OWNER, NAME)
    assert info.value.status == 403 and len(fake_gh.requests) == 1


@pytest.mark.parametrize("part", ["states: MERGED", "comments(first"])
def test_action_writes_nothing_when_graphql_answers_with_errors(scenario, capsys, part):
    """Neither list would say what it was asked for the absence of — a
    repository without merged pull requests, a pull request without comments —
    and reviewers would be asked on the strength of that."""
    _answered(scenario, part, FORBIDDEN)
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.comments == []
    err = capsys.readouterr().err
    assert ("error: gh api graphql -f failed: GraphQL answered with errors: FORBIDDEN: Resource not accessible by "
            "integration") in err
    assert "hint: the token was not allowed to do this" in err      # a 403, to the token


@pytest.mark.parametrize("head, said", [
    (None, "''"), ("main", "'main'"), ("12345678", "'12345678'"),
    ("1234567890abcdef1234567890abcdef1234567", "'1234567890abcdef1234567890abcdef1234567'"),   # one short
])
def test_action_fails_when_the_head_commit_does_not_come_back_as_one(scenario, capsys, head, said):
    """Without the head commit, the pull request as it was scored could not be
    told from the one it is when written to."""
    scenario.pull["head_sha"] = head
    assert action.main() == 1
    assert _no_writes(scenario) == [] and scenario.calls("GET", "/files") == []
    assert f"the head commit of pull request {NUMBER} came back as {said}, not a commit SHA" \
        in capsys.readouterr().err


@pytest.mark.parametrize("name, value", [("PR_NUMBER", "abc"), ("PR_NUMBER", "²"),   # a digit to isdigit(), not to int()
                                         ("PR_NUMBER", "\u0660"),   # an Arabic-Indic zero: a digit to isdecimal() as well,
                                         ("PR_NUMBER", "\u0661\u0662"),  # and so are these; int() reads them as 0 and 12
                                         ("PR_NUMBER", "007"), ("PR_NUMBER", "1_0"), ("PR_NUMBER", "+7"),
                                         ("TOP_N", "three"), ("REQUEST_REVIEWERS", "maybe"), ("WINDOW_DAYS", "0")])
def test_action_rejects_malformed_input(fake_gh, monkeypatch, capsys, name, value):
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{NAME}")
    monkeypatch.setenv("PR_NUMBER", str(NUMBER))
    monkeypatch.setenv(name, value)
    assert action.main() == 2
    assert name in capsys.readouterr().err
    assert fake_gh.requests == []                  # refused before anything was asked


@pytest.mark.parametrize("value, complaint", [
    ("", "PR_NUMBER must be set: the number of the pull request"),
    (" ", "PR_NUMBER must be the number of a pull request, not ' '"),
    ("0", "PR_NUMBER must be the number of a pull request, not '0'"),
    ("#12", "PR_NUMBER must be the number of a pull request, not '#12'"),
    ("00", "PR_NUMBER must be the number of a pull request, not '00'"),
    ("007", "PR_NUMBER must be the number of a pull request, not '007'"),
    pytest.param("9" * 5000, "PR_NUMBER must be the number of a pull request, not", id="long"),
])
def test_action_says_what_is_wrong_with_the_pull_request_number(fake_gh, monkeypatch, capsys, value, complaint):
    """`inputs.pull-request-number || github.event.pull_request.number` passes
    anything but an empty string on, so " " or "#12" can arrive here. The answer
    is given before the API is asked: a 404 from the API would point at the token."""
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{NAME}")
    monkeypatch.setenv("PR_NUMBER", value)
    assert action.main() == 2
    assert complaint in capsys.readouterr().err
    assert fake_gh.requests == []


# ---------- the eleventh round: the places, the record of a run that stops, the comment's tries ----------

def test_action_does_not_send_a_request_again_when_the_places_are_taken_by_then(scenario, monkeypatch, capsys):
    """top-n 2. An earlier run asked yan and could not confirm it, and at the
    start of this run yan is on neither list: nothing is held for them. alice
    is asked; the answer to the first try for bobhu is lost, and they are not on
    the list. In the wait, yan's request shows on the pull request: alice and
    yan take the two places, and bobhu's try may have landed. It is not sent
    again — one more would be past top-n — and their place is held, unconfirmed."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old(unconfirmed=["yan"])]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull["requested_reviewers"].append("yan"))
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]                      # bobhu's one try, and no other
    body = scenario.comments[0]["body"]
    assert body.endswith("\n" + record("alice", "yan", unconfirmed=["bobhu"]))
    assert "It is not known whether the review request for @BobHu reached GitHub (injected 502 (HTTP 502))" in body
    out = capsys.readouterr().out
    assert ("note: the review request for @bobhu was not sent again after an answer that did not confirm it: the "
            "requests seen on the pull request since take the 2 places this action holds on it, and it holds one "
            "too, as it may have landed") in out


def test_action_sends_a_request_again_when_a_place_is_left_by_then(scenario, monkeypatch):
    """As above with top-n 3: yan's request shows in the wait, and a place is
    left for bobhu's. Sent again, it lands; carol is left out."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull["requested_reviewers"].append("yan"))
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "yan", "bobhu"))


def _after_the_answer(scenario, nth: int, change) -> None:
    """`change` as soon as GitHub answered the `nth` review request of the run."""
    real = scenario.route
    answered = []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path:
            answered.append(1)
            if len(answered) == nth:
                scenario.route = real
                change()
        return answer

    scenario.route = route


@pytest.mark.parametrize("who, after, seen_at, asked", [
    # 1 at the start, 2 after the files, 3 before bobhu's request, 4 and 5
    # before their tries again, 6 before carol's.
    pytest.param("bobhu", 1, 6, ["alice", "bobhu", "bobhu", "bobhu", "carol"], id="before-the-next-request"),
    # … 4 before carol's request, 5 and 6 before their tries again, 7 before
    # the comment.
    pytest.param("carol", 2, 7, ["alice", "bobhu", "carol", "carol", "carol"], id="before-the-comment"),
])
def test_action_takes_a_request_it_could_not_confirm_as_made_once_the_list_shows_it(
        scenario, monkeypatch, capsys, who, after, seen_at, asked):
    """No answer to any of the three tries for one of them, who is on neither
    list after them: not known to have landed. A later reading of the pull
    request — before the next request, or only the one before the comment —
    has them on its list: it landed, and the comment says so, among the
    requests made, after those confirmed at once; nobody is told to add them
    by hand."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    _after_the_answer(scenario, after, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 3)))
    readings = itertools.count(1)
    scenario.on_pr = lambda: next(readings) == seen_at and scenario.pull["requested_reviewers"].append(who)
    assert action.main() == 0
    assert _asked(scenario) == asked
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice, @BobHu and @carol." in body and "It is not known" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))
    assert (f"note: the review request for @{who} that this run could not confirm is to be seen on the pull request "
            "now: it landed") in capsys.readouterr().out


@pytest.mark.parametrize("stop", [
    pytest.param(False, id="before-the-next-request"),
    pytest.param(True, id="by-the-reading-that-stops-the-run"),
])
def test_action_takes_a_request_it_could_not_confirm_as_reviewed_once_the_reviews_show_it(
        scenario, monkeypatch, capsys, stop):
    """No answer to any of the three tries for bobhu, who is on neither list
    after them: not known to have landed. bobhu submits a review before the
    reading before carol's request, which reads it — a review takes the
    reviewer off the list, had the request landed. bobhu is not to be added by
    hand: the comment says they have reviewed, and their place is held as one
    whose request is not known to have reached them before they reviewed. So
    too where that reading finds the pull request closed: the comment that
    says the run stopped says so of bobhu."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    _after_the_answer(scenario, 1, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 3)))
    since_the_last_try = []

    def reviews():
        # After bobhu's third try: the look that follows it, then the reading
        # before carol's request.
        if len(scenario.calls("POST", "requested_reviewers")) == 4:
            since_the_last_try.append(1)
            if len(since_the_last_try) == 2:
                scenario.reviews.append({"user": {"login": "BobHu"}, "state": "COMMENTED"})
                if stop:
                    scenario.pull["state"] = "closed"

    scenario.on_reviews = reviews
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu", "bobhu"] + ([] if stop else ["carol"])
    body = scenario.comments[0]["body"]
    assert len(scenario.comments) == 1
    if stop:
        assert body == "\n".join([MARKER, "", STOPPED_BODY.format(what="was closed", asked="`alice`")
                                  + " It is not known whether the review request for `BobHu` reached GitHub before "
                                  "they reviewed.", "", record("alice", unconfirmed=["bobhu"])])
    else:
        assert "Reviews requested from @alice and @carol. Already reviewed: @BobHu." in body
        assert "It is not known" not in body and "add @BobHu" not in body
        assert body.endswith("\n" + record("alice", "carol", unconfirmed=["bobhu"]))
    assert ("note: @bobhu, whose review request this run could not confirm (injected 502 (HTTP 502)), has "
            "submitted a review since: their place is held") in capsys.readouterr().out


def test_action_reads_who_has_reviewed_before_the_comment_while_an_earlier_request_is_not_seen(scenario):
    """An earlier run asked yan and could not confirm it; at the start of this
    run yan is on neither list. Once the last request is answered, yan submits
    a review — which takes them off the list, had the request landed. The
    reviews are read again before the comment: the place is theirs, and the
    record keeps it."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    _after_the_last_request(scenario, lambda: scenario.reviews.append({"user": {"login": "yan"}, "state": "APPROVED"}))
    assert action.main() == 0
    assert _asked(scenario) == ORDER
    assert scenario.comments[0]["body"].endswith("\n" + record(*ORDER, "yan"))
    assert len(_at(scenario, "/reviews")) == 4                      # the fourth before the comment


def test_action_does_not_read_the_reviews_again_before_the_comment_when_no_earlier_request_waits(scenario):
    """Nothing of an earlier run is unconfirmed, and nothing of this one: the
    reviews are read as before, once after the files and once before each
    request but the first, and not before the comment."""
    assert action.main() == 0
    assert len(_at(scenario, "/reviews")) == 3


def test_action_reads_who_has_reviewed_before_the_comment_while_a_request_of_its_own_is_not_confirmed(
        scenario, monkeypatch, capsys):
    """No request of an earlier run is waiting. None of the three tries for
    carol, the last to be asked, is carried out or answered: not known to have
    landed. carol submits a review after the look that follows the last try.
    The reading before the comment reads who has submitted a review first — a
    request of this run is not confirmed — and the comment says carol has
    reviewed: not to be added by hand, their place held. Without that reading,
    the comment would have carol added by hand, to be told once more of a pull
    request they have reviewed."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"carol": 502}                   # every try for carol: not carried out
    since_the_last_try = []

    def reviews():
        # After carol's third try: the look that follows it, then the reading
        # before the comment.
        if len(scenario.calls("POST", "requested_reviewers")) == 5:
            since_the_last_try.append(1)
            if len(since_the_last_try) == 2:
                scenario.reviews.append({"user": {"login": "carol"}, "state": "COMMENTED"})

    scenario.on_reviews = reviews
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "carol", "carol", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @BobHu. Already reviewed: @carol." in body
    assert "It is not known" not in body and "add @carol" not in body
    assert body.endswith("\n" + record("alice", "bobhu", unconfirmed=["carol"]))
    out = capsys.readouterr().out
    assert "note: @carol, whose review request this run could not confirm (" in out
    assert "), has submitted a review since: their place is held" in out


@pytest.mark.parametrize("changed, what, code", [
    pytest.param({"state": "closed"}, "was closed", 0, id="closed"),
    pytest.param({"state": "merged"}, "was merged", 0, id="merged"),
    pytest.param({"draft": True}, "was made a draft again", 0, id="draft"),
    pytest.param({"head_sha": "f" * 40}, "got a new head", 1, id="another-head"),
    pytest.param({"base_ref": "release/2.0"}, "was made to target another branch", 1, id="another-branch"),
])
def test_action_keeps_the_record_when_it_stops_after_a_request(scenario, capsys, changed, what, code):
    """The pull request changed after alice was asked, and the run stops. No
    recommendation is posted — it was for the pull request as it was — but a
    comment that says the run stopped and keeps the record is: without it,
    the next run would not know alice was asked by this action, and could ask
    top-n more. alice is named without an @: they were told of the request."""
    _after_the_first_request(scenario, lambda: scenario.pull.update(changed))
    assert action.main() == code
    assert _asked(scenario) == ["alice"]
    assert [c["body"] for c in scenario.comments] == [_stopped(what, "`alice`", "alice")]
    assert "@" not in scenario.comments[0]["body"]
    assert ON_NO_RECORD not in capsys.readouterr().err


def test_action_counts_the_place_a_stopped_run_took(scenario, monkeypatch):
    """top-n 2. The run before asked alice and stopped: the pull request was
    made a draft. Ready again, with alice's request taken off by hand, the
    next run asks bobhu alone: the record has alice's place. Without it, both
    would be asked, and alice a second time."""
    monkeypatch.setenv("TOP_N", "2")
    _after_the_first_request(scenario, lambda: scenario.pull.update(draft=True))
    assert action.main() == 0
    scenario.pull.update(draft=False, requested_reviewers=[])
    scenario.requests.clear()
    assert action.main() == 0
    assert _asked(scenario) == ["bobhu"] and len(scenario.comments) == 1
    body = scenario.comments[0]["body"]
    assert "Asked before on this pull request, and not asked again: @alice." in body
    assert body.endswith("\n" + record("alice", "bobhu"))


def test_action_posts_nothing_for_a_stopped_run_whose_requests_were_all_refused(scenario):
    """alice is refused (422): they hold no place. The pull request is closed
    before bobhu's request; nothing of this run is to be kept, and the comment
    of an earlier run is left as it is."""
    scenario.comments = [_old("zed")]
    before = scenario.comments[0]["body"]
    scenario.reject_reviewers["alice"] = 422
    _after_the_first_request(scenario, lambda: scenario.pull.update(state="closed"))
    assert action.main() == 0
    assert _asked(scenario) == ["alice"] and _issue_writes(scenario) == []
    assert [c["body"] for c in scenario.comments] == [before]


@pytest.mark.parametrize("request_reviewers, written", [
    pytest.param("true", 1, id="after-requests"),
    pytest.param("false", 0, id="no-request"),
])
def test_action_does_not_send_its_comment_again_once_the_pull_request_changed(
        scenario, monkeypatch, capsys, request_reviewers, written):
    """The answer to the POST of the comment is lost, and it is not up; in the
    wait before it is sent again, the pull request is closed. The
    recommendation is not sent again. Where reviews were requested, the
    comment that keeps the record is posted in its place; where none was,
    nothing more is written. The log says the first may be up."""
    monkeypatch.setenv("REQUEST_REVIEWERS", request_reviewers)
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(state="closed"))
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    assert action.main() == 0
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 1 + written
    assert [c["body"] for c in scenario.comments] == (
        [_stopped("was closed", "`alice`, `BobHu` and `carol`", *ORDER)] if written else [])
    out, err = capsys.readouterr()
    assert (f"PR #{NUMBER}: not open any more (GitHub says closed) before its comment was sent again: nothing more "
            "on this run") in out
    assert ("note: the comment of this run may be up all the same: the answer to the try before did not confirm it "
            "(injected 502 (HTTP 502))") in err


def test_action_sends_its_comment_again_when_the_pull_request_is_as_it_was(scenario, monkeypatch):
    """As above, the pull request unchanged in the wait: read once more, and
    the comment sent again."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    assert action.main() == 0
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 2 and len(scenario.comments) == 1
    assert REQUESTED in scenario.comments[0]["body"]
    assert _pull_reads(scenario) == 6                  # the sixth before the comment was sent again


def test_action_does_not_send_an_edit_again_once_the_pull_request_changed(scenario, monkeypatch, capsys):
    """The answer to the edit of the earlier comment is lost, and the edit is
    not up; in the wait, the pull request gets a new head. The edit is not
    sent again; the comment that keeps the record is written in its place."""
    scenario.comments = [_old()]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(head_sha="f" * 40))
    scenario.fail_queue.append(("PATCH", 502, 1))
    assert action.main() == 1
    assert len(scenario.calls("PATCH")) == 2 and len(scenario.comments) == 1
    assert scenario.comments[0]["body"] == _stopped("got a new head", "`alice`, `BobHu` and `carol`", *ORDER)
    assert (f"error: PR #{NUMBER} got a new head before its comment was sent again (1234567890ab -> ffffffffffff): "
            "the recommendation was not written.") in capsys.readouterr().err


def test_action_reads_the_pull_request_before_it_posts_a_new_comment_in_place_of_one_gone(scenario, capsys):
    """The comment to be edited is gone by the time it is edited (404), and a
    new one would be posted: the pull request is read before, and it was
    pushed to meanwhile. The recommendation is not posted; the comment that
    keeps the record is, and the run fails, as it does for a new head."""
    scenario.comments = [_old()]
    real = scenario.route

    def route(method, path, body):
        if method == "PATCH":
            scenario.route = real
            scenario.comments.clear()
            scenario.pull.update(head_sha="f" * 40)
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 1
    assert [c["body"] for c in scenario.comments] == [
        _stopped("got a new head", "`alice`, `BobHu` and `carol`", *ORDER)]
    out, err = capsys.readouterr()
    assert (f"error: PR #{NUMBER} got a new head before its comment was written in place of one gone "
            "(1234567890ab -> ffffffffffff): the recommendation was not written.") in err
    assert "posting a new one" not in out             # the pull request is read before that is said


def test_action_fails_on_a_page_of_reviews_that_is_not_a_list(scenario, capsys):
    """A page of the reviews comes back as an object. Read as no review, it
    would let bobhu be asked though they had reviewed — a review takes them off
    the list. The run fails before the second request."""
    real = scenario.route

    def route(method, path, body):
        if method == "GET" and path.split("?")[0].endswith("/reviews") and _asked(scenario):
            return 200, {}, ""
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and scenario.comments == []
    assert "not a list of reviews" in capsys.readouterr().err


def test_action_tells_two_branches_apart_by_a_blank_at_the_end_of_a_name(scenario, capsys):
    """git allows a branch name to end in a blank that is not a space. Made to
    target `main` followed by U+00A0 after the first request, the pull request
    targets another branch than `main`: stripped, the two would pass for one."""
    scenario.tips["main "] = "c" * 40
    _after_the_first_request(scenario, lambda: scenario.pull.update(base_ref="main "))
    assert action.main() == 1
    assert _asked(scenario) == ["alice"]
    assert (f"error: PR #{NUMBER} was made to target 'main\\xa0' instead of 'main' while reviews were being "
            "requested") in capsys.readouterr().err


@pytest.mark.parametrize("data", [{}, None, [None], ["alice", ""], ["alice", 7]])
def test_requested_fails_on_an_answer_that_is_not_a_list_of_logins(monkeypatch, data):
    """Read as nobody, a list in another shape would have a request that landed
    taken as not landed, and sent again."""
    monkeypatch.setattr(action, "gh_json", lambda args: data)
    with pytest.raises(GhError, match="not a list of logins"):
        action._requested(OWNER, NAME, NUMBER)


def test_requested_asks_for_the_list_and_fails_where_there_is_none(monkeypatch):
    asked = []
    monkeypatch.setattr(action, "gh_json", lambda args: asked.append(args) or ["Alice", "bob"])
    assert action._requested(OWNER, NAME, NUMBER) == {"alice", "bob"}
    assert asked == [["api", f"repos/{OWNER}/{NAME}/pulls/{NUMBER}", "--jq",
                      'if (.requested_reviewers | type) != "array" then error("no list of requested reviewers") '
                      'else [.requested_reviewers[] | .login] end']]


def test_requested_fails_where_github_answers_no_list(fake_gh):
    """Through gh: a pull request without its list of requested reviewers is
    an error, not a list of nobody."""
    real = fake_gh.route
    fake_gh.route = lambda method, path, body: ((200, {"number": NUMBER}, "")
                                                if path.split("?")[0].endswith(f"/pulls/{NUMBER}") else
                                                real(method, path, body))
    with pytest.raises(GhError, match="no list of requested reviewers"):
        action._requested(OWNER, NAME, NUMBER)


def test_action_fails_when_the_pull_request_cannot_be_read_before_its_comment_is_sent_again(
        scenario, monkeypatch, capsys):
    """The answer to the POST of the comment is lost, and it is not up; the
    reading of the pull request before it is sent again is refused. Whether
    the pull request is still as the comment was written for is not known,
    nor whether the first try landed: not sent again, and the run fails,
    saying both, and that the record may not be up."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    readings = []

    def the_sixth_refused(text, body):
        """The fifth reading is the one before the comment; the sixth, the one
        before it is sent again."""
        if "baseRef {" in text:
            readings.append(1)
            if len(readings) == 6:
                return 200, FORBIDDEN
        return None

    scenario.graphql_as = the_sixth_refused
    assert action.main() == 1
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 1 and scenario.comments == []
    err = capsys.readouterr().err
    assert (f"error: PR #{NUMBER}: the comment: it is not known whether it landed (injected 502 (HTTP 502)), and the "
            "pull request could not be read before it was to be sent again (GraphQL answered with errors: FORBIDDEN: "
            "Resource not accessible by integration)") in err
    assert MAY_BE_UP in err


def test_action_reads_the_pull_request_before_it_edits_the_next_comment_in_place_of_one_gone(scenario, capsys):
    """Two comments of this action are up; the newer is gone by the time it is
    edited (404), and the older would be edited instead: the pull request is
    read before, and it was closed meanwhile. The recommendation is not
    written to the older one; the comment that keeps the record is."""
    scenario.comments = [_old(), {**_old(), "id": 56}]
    real = scenario.route

    def route(method, path, body):
        if method == "PATCH" and path.endswith("/56"):
            scenario.route = real
            scenario.comments[:] = [c for c in scenario.comments if c["id"] != 56]
            scenario.pull.update(state="closed")
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 0
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (55, _stopped("was closed", "`alice`, `BobHu` and `carol`", *ORDER))]
    assert (f"PR #{NUMBER}: not open any more (GitHub says closed) before its comment was written in place of one "
            "gone: nothing more on this run") in capsys.readouterr().out


def test_action_keeps_the_place_of_one_who_reviewed_when_it_stops_after_their_request(scenario, monkeypatch):
    """The answer to the request for alice is lost and it did not land; in the
    wait they submit a review, and are not asked again — whether the request
    reached them is not known. The pull request is closed before bobhu's
    request. The comment that says the run stopped says so of them, and the
    record holds their place, unconfirmed."""
    scenario.fail_queue.append(("requested_reviewers", 502, 1))
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.reviews.append(
        {"user": {"login": "alice"}, "state": "COMMENTED"}))
    _after_the_first_request(scenario, lambda: scenario.pull.update(state="closed"))
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [c["body"] for c in scenario.comments] == ["\n".join([
        MARKER, "", "No recommendation is made on this run: the pull request was closed while the run was at work on "
        "it. It is not known whether the review request for `alice` reached GitHub before they reviewed.", "",
        record(unconfirmed=["alice"])])]


@pytest.mark.parametrize("failure, code, said", [
    pytest.param("refused", 1, "they are on no record", id="refused"),
    pytest.param("no-answer", 1, "whether the comment that keeps the record was posted is not known: where it was "
                 "not, they are on no record", id="no-answer"),
])
def test_action_names_whom_it_asked_when_the_comment_of_a_stopped_run_cannot_be_posted(
        scenario, monkeypatch, capsys, failure, code, said):
    """The pull request is closed after alice was asked, and the comment that
    keeps the record cannot be posted: refused, or never answered three times.
    The run fails, and the log names them and says what became of the record."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)

    def closed_and_the_comment_fails():
        scenario.pull.update(state="closed")
        if failure == "refused":
            scenario.comment_status = 403
        else:
            scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 3))

    _after_the_first_request(scenario, closed_and_the_comment_fails)
    assert action.main() == code
    assert _asked(scenario) == ["alice"] and scenario.comments == []
    assert (f"note: reviews were requested on this run from @alice; {said}, and the next run finds them on the pull "
            "request's list of requested reviewers") in capsys.readouterr().err


def test_action_does_not_wait_on_the_earlier_request_of_one_it_asks_again(scenario, capsys):
    """An earlier run asked carol and could not confirm it, and nothing of the
    request is to be seen: they are asked again, last. What became of that
    request is this run's to say, not the earlier one's: the reviews are not
    read once more before the comment for them, and nothing is said of the
    earlier request being seen at last."""
    scenario.comments = [_old(unconfirmed=["carol"])]
    assert action.main() == 0
    assert _asked(scenario) == ORDER
    assert scenario.comments[0]["body"].endswith("\n" + record(*ORDER))
    assert len(_at(scenario, "/reviews")) == 3
    assert "is to be seen on the pull request now" not in capsys.readouterr().out


def test_action_counts_a_review_given_in_the_wait_before_a_request_is_sent_again(scenario, monkeypatch, capsys):
    """top-n 2. An earlier run asked yan and could not confirm it; at the start
    of this run yan is on neither list. alice is asked; the answer to the first
    try for bobhu is lost, and in the wait yan submits a review — which takes
    yan off the list, had the request landed. The reviews are read before the
    pull request ahead of the try again: yan's place is held, the places are
    full, and bobhu's request is not sent again."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old(unconfirmed=["yan"])]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.reviews.append(
        {"user": {"login": "yan"}, "state": "APPROVED"}))
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "yan", unconfirmed=["bobhu"]))
    assert ("note: the review request an earlier run could not confirm for @yan is to be seen on the pull request "
            "now: their place is held") in capsys.readouterr().out


def test_action_counts_a_review_given_after_the_look_that_follows_the_wait_before_a_request_is_sent_again(
        scenario, monkeypatch):
    """As above, with yan's review submitted after the look that follows the
    wait — which read the reviews too — and by the reading before the try
    again. Who has submitted a review is read there once more, first, while an
    earlier request is not seen: yan's place is held, the places are full,
    and bobhu's request is not sent again."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old(unconfirmed=["yan"])]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    since_the_try = []

    def reviews():
        # After bobhu's first try: the look that follows it, the look after the
        # wait, and the reading before the try again.
        if len(scenario.calls("POST", "requested_reviewers")) == 2:
            since_the_try.append(1)
            if len(since_the_try) == 3:
                scenario.reviews.append({"user": {"login": "yan"}, "state": "APPROVED"})

    scenario.on_reviews = reviews
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "yan", unconfirmed=["bobhu"]))


def test_action_counts_what_the_reading_before_a_try_again_shows_on_the_list_after_the_looks(scenario, monkeypatch):
    """top-n 2. An earlier run asked yan and could not confirm it; at the start
    of this run yan is on neither list. alice is asked; the answer to the first
    try for bobhu is lost. yan's request shows on the pull request after the
    looks that follow the try and the wait — which read the list of requested
    reviewers — and by the reading of the pull request before the try again:
    what that reading shows of the list counts as well. alice and yan take the
    two places, and bobhu's request is not sent again."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old(unconfirmed=["yan"])]
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    since_the_try = []

    def reading():
        # The first reading of the pull request after bobhu's first try is the
        # one before the try again: the looks read the list on its own.
        if len(scenario.calls("POST", "requested_reviewers")) == 2:
            since_the_try.append(1)
            if len(since_the_try) == 1:
                scenario.pull["requested_reviewers"].append("yan")

    scenario.on_pr = reading
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "yan", unconfirmed=["bobhu"]))


@pytest.mark.parametrize("by_the_other", [
    pytest.param("edited", id="the-comment-edited"),
    pytest.param("posted", id="a-comment-posted"),
])
def test_action_does_not_write_the_record_over_the_comment_of_the_run_of_a_new_head(scenario, capsys, by_the_other):
    """The pull request gets a new head after alice was asked, and the run of
    that head — which starts with the push — writes its recommendation before
    this run's comment that it stopped is written: it edits the comment this
    run listed, or posts one where there was none. Written over, the
    recommendation for the new head would give way to a stale one: nothing is
    written, and the log names alice."""
    if by_the_other == "edited":
        scenario.comments = [_old()]
    theirs = MARKER + "\nthe run of the new head\n\n" + record("bobhu")

    def the_new_head_and_its_run():
        scenario.pull.update(head_sha="f" * 40)
        if scenario.comments:
            scenario.comments[0]["body"] = theirs
        else:
            scenario.comments.append({"id": 77, "user": "github-actions[bot]", "body": theirs})

    _after_the_first_request(scenario, the_new_head_and_its_run)
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and [c["body"] for c in scenario.comments] == [theirs]
    assert _issue_writes(scenario) == []
    err = capsys.readouterr().err
    assert ("note: a comment of this action was written by another run since this run listed them: the comment that "
            "says this run stopped is not written over it") in err
    assert NO_RECORD in err


def test_action_writes_the_record_over_its_own_recommendation_when_it_shows(scenario, monkeypatch, capsys):
    """The answer to the POST of the recommendation is lost, and the comment is
    not to be seen when it is looked for, after the try and after the wait; in
    the wait the pull request is closed. It is not sent again. The comments are
    listed again before the comment that says the run stopped is written, and
    the recommendation of this run shows by then: that comment is written over
    it — one comment, and no stale advice left up."""
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(state="closed"))
    real = scenario.route
    hidden, listings = [], []

    def route(method, path, body):
        if method == "POST" and path.endswith("graphql") and "comments(first" in (body or {}).get("query", ""):
            listings.append(1)
            if len(listings) == 4:      # at the start, after the try, after the wait, and before the record
                scenario.comments.extend(hidden)
                hidden.clear()
        answer = real(method, path, body)
        if method == "POST" and path.split("?")[0].endswith(f"/issues/{NUMBER}/comments") and len(listings) < 4:
            hidden.extend(scenario.comments)          # carried out, and not to be seen for a while
            scenario.comments.clear()
        return answer

    scenario.route = route
    assert action.main() == 0
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 1          # not sent again
    assert len(scenario.calls("PATCH")) == 1 and len(listings) == 4                 # written over, once listed again
    assert [c["body"] for c in scenario.comments] == [_stopped("was closed", "`alice`, `BobHu` and `carol`", *ORDER)]
    assert "note: the comment of this run may be up all the same" in capsys.readouterr().err


# ---------- the twelfth round: a review read before a try again, the record of a run that stops ----------

def test_action_does_not_send_a_request_again_to_one_whose_review_the_reading_before_it_finds(
        scenario, monkeypatch, capsys):
    """An earlier run asked yan and could not confirm it, and nothing of it is
    to be seen: so the reviews are read before each reading of the pull
    request, the one before a try again included. The answer to the first try
    for bobhu is lost, and it did not land; after the wait bobhu is on neither
    list, and submits a review in the moment before the reading ahead of the
    try again. That reading has the review: the request is not sent again —
    bobhu would be told once more of a pull request they have just reviewed —
    and bobhu's place is held, as of one whose request is not known to have
    reached them before they reviewed. yan stays on the record as not
    confirmed."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    waited = []
    monkeypatch.setattr(action.time, "sleep", lambda seconds: waited.append("the wait"))

    def on_reviews():
        if waited:
            waited.append("a listing of the reviews")
            if len(waited) == 3:        # the second since the wait: the one before the try again
                scenario.reviews.append({"user": {"login": "BobHu"}, "state": "COMMENTED"})

    scenario.on_reviews = on_reviews
    _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "carol"]          # bobhu's one try, and no other
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @carol. Already reviewed: @BobHu." in body
    assert body.endswith("\n" + record("alice", "carol", unconfirmed=["bobhu", "yan"]))
    assert ("note: the answer to the review request for @bobhu did not confirm it; they are not on the list of "
            "requested reviewers, but have submitted a review since: it is not sent again") in capsys.readouterr().out


def _yan_reviews_and_it_is_closed(scenario) -> None:
    scenario.reviews.append({"user": {"login": "yan"}, "state": "APPROVED"})
    scenario.pull.update(state="closed")


def _yan_is_listed_and_it_is_closed(scenario) -> None:
    scenario.pull["requested_reviewers"].append("yan")
    scenario.pull.update(state="closed")


@pytest.mark.parametrize("when", ["a-review-before-the-next-request", "on-the-list-before-the-next-request",
                                  "a-review-before-a-try-again", "a-review-before-the-comment"])
def test_action_keeps_on_the_record_of_a_stopped_run_an_earlier_request_seen_by_then(scenario, monkeypatch, when):
    """An earlier run asked yan and could not confirm it; at the start of this
    run nothing of it is to be seen, and nothing is held for yan. Then yan's
    request shows — a review by yan, or yan on the list — by the reading that
    finds the pull request closed: the one before the next request, the one
    before a try again after a lost answer, or the one before the comment. The
    comment of the stopped run keeps yan's place: written over the earlier
    comment without it, the place would be given away on the next run, and one
    more asked than top-n."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    if when == "a-review-before-the-next-request":
        _after_the_first_request(scenario, lambda: _yan_reviews_and_it_is_closed(scenario))
        asked, expected = ["alice"], _stopped("was closed", "`alice`", "alice", "yan")
    elif when == "on-the-list-before-the-next-request":
        _after_the_first_request(scenario, lambda: _yan_is_listed_and_it_is_closed(scenario))
        asked, expected = ["alice"], _stopped("was closed", "`alice`", "alice", "yan")
    elif when == "a-review-before-a-try-again":
        monkeypatch.setattr(action.time, "sleep", lambda seconds: _yan_reviews_and_it_is_closed(scenario))
        _after_the_first_request(scenario, lambda: scenario.fail_queue.append(("requested_reviewers", 502, 1)))
        asked = ["alice", "bobhu"]
        expected = "\n".join([
            MARKER, "", "No recommendation is made on this run: the pull request was closed while the run was at work "
            "on it. Reviews were requested on it from `alice`. It is not known whether the review request for "
            "`BobHu` reached GitHub (injected 502 (HTTP 502)).", "", record("alice", "yan", unconfirmed=["bobhu"])])
    else:
        _after_the_answer(scenario, 3, lambda: _yan_reviews_and_it_is_closed(scenario))
        asked = ORDER
        expected = _stopped("was closed", "`alice`, `BobHu` and `carol`", "alice", "bobhu", "carol", "yan")
    assert action.main() == 0
    assert _asked(scenario) == asked
    assert [c["body"] for c in scenario.comments] == [expected]


def test_action_names_whom_it_asked_when_the_comments_cannot_be_listed_for_the_comment_of_a_stopped_run(
        scenario, capsys):
    """The pull request is closed after alice was asked, and the comments are
    not to be listed again before the comment that keeps the record is
    written: refused. Nothing is written, the run fails, and the log names
    alice: the record is not up."""
    def closed_and_the_listing_refused():
        scenario.pull.update(state="closed")
        scenario.query_status = lambda query: 403 if "comments(first" in query else None

    _after_the_first_request(scenario, closed_and_the_listing_refused)
    assert action.main() == 1
    assert _asked(scenario) == ["alice"] and scenario.comments == []
    assert NO_RECORD in capsys.readouterr().err


@pytest.mark.parametrize("named_twice", ["asked", "unconfirmed"])
def test_action_counts_once_a_login_a_record_names_twice(scenario, monkeypatch, named_twice):
    """The record of the earlier comment names one login twice — edited by
    hand, say: alice as asked, or yan as asked without its being known to
    have landed, yan's request to be seen on the pull request now. One person
    takes one place: with top-n 2, one more is asked."""
    monkeypatch.setenv("TOP_N", "2")
    if named_twice == "asked":
        scenario.comments = [_old("alice", "alice")]
        asked, kept = ["bobhu"], record("alice", "bobhu")
    else:
        scenario.comments = [_old(unconfirmed=["yan", "yan"])]
        scenario.pull["requested_reviewers"] = ["yan"]
        asked, kept = ["alice"], record("yan", "alice")
    assert action.main() == 0
    assert _asked(scenario) == asked
    assert scenario.comments[0]["body"].endswith("\n" + kept)


@pytest.mark.parametrize("shows, said", [
    pytest.param(lambda scenario: scenario.pull["requested_reviewers"].append("alice"), "Already requested: @alice.",
                 id="on-the-list"),
    pytest.param(lambda scenario: scenario.reviews.append({"user": {"login": "alice"}, "state": "COMMENTED"}),
                 "Already reviewed: @alice.", id="a-review"),
])
def test_action_holds_the_place_of_an_earlier_request_that_shows_after_a_refusal(
        scenario, monkeypatch, capsys, shows, said):
    """top-n 2. An earlier run asked alice and could not confirm it, and at the
    start of this run nothing of it is to be seen. alice is asked again, and
    the request is refused (422): that settles this request, not the earlier
    one. The earlier one shows before the next request — alice on the list,
    or a review by alice — and holds its place: bobhu is asked, and carol is
    not — passed over as settled, the earlier request would leave carol a
    place, and three people would be told with top-n 2. The comment says what
    is to be seen of alice, not that they are to be added by hand; the
    refusal is in the log."""
    monkeypatch.setenv("TOP_N", "2")
    scenario.comments = [_old(unconfirmed=["alice"])]
    scenario.reject_reviewers["alice"] = 422
    _after_the_first_request(scenario, lambda: shows(scenario))
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu"]
    body = scenario.comments[0]["body"]
    assert f"Reviews requested from @BobHu. {said}" in body and "Could not request" not in body
    assert body.endswith("\n" + record("alice", "bobhu"))
    out = capsys.readouterr().out
    assert ("note: the review request an earlier run could not confirm for @alice is to be seen on the pull request "
            "now: their place is held") in out
    assert "note: the review request for @alice was refused on this run (" in out and "(HTTP 422))" in out


@pytest.mark.parametrize("review", [
    pytest.param({"state": "APPROVED"}, id="no-user"),
    pytest.param({"user": {}, "state": "APPROVED"}, id="a-user-without-a-login"),
    pytest.param({"user": "alice", "state": "APPROVED"}, id="a-user-that-is-no-object"),
])
def test_action_fails_on_a_review_whose_user_is_not_as_the_api_gives_it(scenario, capsys, review):
    """A review comes back without its user, or with one in another shape.
    Read as nobody's, it would leave its reviewer — off the list of requested
    reviewers for having given it — to be asked again. The run fails before
    anything is requested or written."""
    scenario.reviews = [review]
    assert action.main() == 1
    assert _asked(scenario) == [] and scenario.comments == []
    assert "not as the API lists one" in capsys.readouterr().err


def test_action_takes_the_review_of_an_account_that_is_gone_as_nobody_s(scenario):
    """A review whose user is null — the account is gone — names nobody, and
    the run goes on as before."""
    scenario.reviews = [{"user": None, "state": "APPROVED"}]
    assert action.main() == 0
    assert _asked(scenario) == ORDER


def _in_the_first_wait_after_an_edit(scenario, monkeypatch, change) -> None:
    """`change`, once, in the wait that follows the first edit of a comment."""
    done = []

    def wait(seconds):
        if scenario.calls("PATCH") and not done:
            done.append(1)
            change(scenario)

    monkeypatch.setattr(action.time, "sleep", wait)


def _yan_is_listed(scenario) -> None:
    scenario.pull["requested_reviewers"].append("yan")


def _yan_reviews(scenario) -> None:
    scenario.reviews.append({"user": {"login": "yan"}, "state": "APPROVED"})


@pytest.mark.parametrize("show", [
    pytest.param(_yan_is_listed, id="on-the-list"),
    pytest.param(_yan_reviews, id="a-review"),
])
def test_action_writes_its_comment_again_with_what_the_reading_before_it_shows_of_an_earlier_request(
        scenario, monkeypatch, capsys, show):
    """An earlier run asked yan and could not confirm it; nothing of it is to
    be seen at this run's readings up to the comment, and nothing is held for
    yan. The answer to the edit of that run's comment is lost, and the edit is
    not up; in the wait, yan's request shows — yan on the list, or a review by
    yan, read first while their request is not seen. The reading before the
    edit is sent again has it: the place is yan's, and the edit sent again
    has it on the record as made. Sent as it was, the record would have yan
    as not confirmed, and yan's place would rest on what a later run sees:
    none, where the request is taken off by then with no review."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    _in_the_first_wait_after_an_edit(scenario, monkeypatch, show)
    scenario.fail_queue.append(("PATCH", 502, 1))
    assert action.main() == 0
    assert _asked(scenario) == ORDER
    sent = [body["body"] for _, body in scenario.calls("PATCH")]
    first = record(*ORDER, unconfirmed=["yan"])
    assert len(sent) == 2 and sent[0].endswith("\n" + first)
    assert sent[1] == sent[0][: -len(first)] + record(*ORDER, "yan")
    assert [c["body"] for c in scenario.comments] == [sent[1]]
    assert (f"note: the reading of PR #{NUMBER} before its comment was sent again shows more of the review requests "
            "than the comment did: it is written as that reading shows them") in capsys.readouterr().out


def test_action_posts_once_with_what_the_reading_before_its_try_again_shows_where_the_first_try_landed_unseen(
        scenario, monkeypatch):
    """An earlier run asked yan and could not confirm it; its comment is gone
    by the time this run edits it (404), and this run posts one in its place.
    GitHub carries the POST out, the answer is lost, and the comment shows
    neither at once nor after the wait. yan is on the list by the reading
    before the try again: the comment is sent again with yan's place on its
    record. GitHub carries that one out as well and answers 502: the comment
    looked for is the one with the text sent last, and it is there — not sent
    a third time. The first shows to no look of this run: it is a copy of this
    run's, with the record as it was (yan on it as not confirmed), and a later
    run that writes edits the newest and takes it out."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    real_route, posts = scenario.route, []

    def route(method, path, body):
        if method == "PATCH" and not scenario.calls("PATCH")[1:]:
            scenario.comments.clear()                                 # gone by the time it is edited
        if method == "POST" and path.endswith(f"/issues/{NUMBER}/comments"):
            posts.append(1)
            if len(posts) == 2:
                real_route(method, path, body)                        # carried out ...
                return 502, {"message": "injected 502"}, ""           # ... and said "later"
        return real_route(method, path, body)

    scenario.route = route
    monkeypatch.setattr(action.time, "sleep", lambda seconds: _yan_is_listed(scenario))
    scenario.drop_answer = f"/issues/{NUMBER}/comments"              # the first: carried out, no answer
    real = action._our_comments
    monkeypatch.setattr(action, "_our_comments", lambda *args: [c for c in real(*args) if c.id != 100])
    assert action.main() == 0
    posted = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(posts) == 2 and len(posted) == 2 and posted[0].endswith("\n" + record(*ORDER, unconfirmed=["yan"]))
    assert posted[1].endswith("\n" + record(*ORDER, "yan"))
    assert [c["body"] for c in scenario.comments] == posted          # both up, the newer with the record seen last


def _first_try_shows_after_the_second(scenario, monkeypatch, second_carried_out=False) -> list:
    """The case of the test below: the comment of an earlier run that could not
    confirm its request for yan is gone by the time it is edited (404); the
    first POST of this run's comment is carried out and its answer lost, and
    it shows to no look before the second try; yan is on the list by the
    reading before that try, which is not carried out and is answered 502 —
    or, `second_carried_out`, is carried out and its answer lost. The
    listings of the comments, one entry each."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    real_route = scenario.route

    def route(method, path, body):
        if method == "PATCH" and not scenario.calls("PATCH")[1:]:
            scenario.comments.clear()                                 # gone by the time it is edited
        return real_route(method, path, body)

    scenario.route = route
    waits = []

    def wait(seconds):
        waits.append(1)
        _yan_is_listed(scenario)
        if len(waits) == 1 and second_carried_out:
            scenario.drop_answer = f"/issues/{NUMBER}/comments"                              # the try again
        elif len(waits) == 1:
            scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))   # the try again

    monkeypatch.setattr(action.time, "sleep", wait)
    scenario.drop_answer = f"/issues/{NUMBER}/comments"              # the first: carried out, no answer
    real, listings = action._our_comments, []

    def ours(*args):
        # The second and third listings are the looks after the first try: it
        # does not show to them.
        listings.append(1)
        return [c for c in real(*args) if c.id != 100] if len(listings) in (2, 3) else real(*args)

    monkeypatch.setattr(action, "_our_comments", ours)
    return listings


def test_action_edits_to_the_text_sent_last_the_comment_of_a_try_before_it_that_shows_late(
        scenario, monkeypatch, capsys):
    """An earlier run asked yan and could not confirm it; its comment is gone
    by the time this run edits it, and this run posts one in its place. GitHub
    carries the POST out and the answer is lost, and the comment shows neither
    at once nor after the wait. yan is on the list by the reading before the
    try again, and the comment is sent again with yan's place on its record;
    that try is not carried out, and is answered 502. The look after it finds
    the comment of the first try: it is this run's, and up — posted once more,
    the comment would be up twice. It is edited to the text sent last, which
    keeps yan's place."""
    listings = _first_try_shows_after_the_second(scenario, monkeypatch)
    assert action.main() == 0
    posted = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(posted) == 2 and posted[0].endswith("\n" + record(*ORDER, unconfirmed=["yan"]))
    assert posted[1].endswith("\n" + record(*ORDER, "yan"))
    assert [path for path, _ in scenario.calls("PATCH")] == [f"/{SLUG}/issues/comments/55",
                                                             f"/{SLUG}/issues/comments/100"]
    assert [c["body"] for c in scenario.comments] == [posted[1]] and len(listings) == 4
    out = capsys.readouterr().out
    assert ("note: recommendation comment 100 is up with the text of a try before the last: it is edited to the "
            "text sent last") in out
    assert "updated recommendation comment 100 in place\n" in out


def test_action_takes_the_newest_of_its_tries_that_show_for_its_comment(scenario, monkeypatch, capsys):
    """As above, with the try again carried out as well, and its answer lost:
    the look after it finds both. The newest, with the text sent last, is the
    comment of the run, and nothing is edited; the first is a copy of it, up
    until a later run that writes edits the newest and takes the other out."""
    _first_try_shows_after_the_second(scenario, monkeypatch, second_carried_out=True)
    assert action.main() == 0
    posted = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(posted) == 2 and [c["body"] for c in scenario.comments] == posted
    assert [path for path, _ in scenario.calls("PATCH")] == [f"/{SLUG}/issues/comments/55"]
    assert "posted recommendation comment 101 (the answer to the request did not confirm it)" \
        in capsys.readouterr().out


@pytest.mark.parametrize("changed, what, code", [
    pytest.param({"state": "closed"}, "was closed", 0, id="closed"),
    pytest.param({"head_sha": "f" * 40}, "got a new head", 1, id="another-head"),
    pytest.param({"base_ref": "release/2.0"}, "was made to target another branch", 1, id="another-branch"),
])
def test_action_reads_the_pull_request_before_it_edits_the_comment_of_a_try_before_it_to_the_text_sent_last(
        scenario, monkeypatch, capsys, changed, what, code):
    """As above, and the pull request changes by the look that finds the
    comment of the first try: closed, pushed to, made to target another
    branch. It is read before that comment is edited to the text sent last:
    the recommendation is not written there. The comment of the run is up all
    the same, and the comment that says the run stopped is written over it,
    with the record — yan's place on it."""
    listings = _first_try_shows_after_the_second(scenario, monkeypatch)
    ours = action._our_comments

    def changed_by_the_look(*args):
        found = ours(*args)
        if len(listings) == 4:                                        # the look after the second try
            scenario.pull.update(changed)
        return found

    monkeypatch.setattr(action, "_our_comments", changed_by_the_look)
    assert action.main() == code
    posted = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    stopped = _stopped(what, "`alice`, `BobHu` and `carol`", *ORDER, "yan")
    assert [body["body"] for _, body in scenario.calls("PATCH")][1:] == [stopped]
    assert len(posted) == 2 and [c["body"] for c in scenario.comments] == [stopped]
    assert ("note: the comment of this run is up all the same: a try before the last landed, with the text of that "
            "try") in capsys.readouterr().err


def test_action_says_its_comment_may_keep_the_record_where_it_stopped_before_the_corrective_edit_and_cannot_list(
        scenario, monkeypatch, capsys):
    """As above, closed by the look that finds the comment of the first try,
    and the comments cannot be listed for the comment that says the run
    stopped. Nothing more is written, and the run fails; the comment of the
    first try is up, with its record, and the log says the record may be up."""
    listings = _first_try_shows_after_the_second(scenario, monkeypatch)
    ours = action._our_comments

    def closed_by_the_look(*args):
        if len(listings) == 4:                                        # the listing for the comment of a stopped run
            raise action.GhError(["api", "graphql"], "injected 502 (HTTP 502)", 502)
        found = ours(*args)
        if len(listings) == 4:                                        # the look after the second try
            scenario.pull.update(state="closed")
        return found

    monkeypatch.setattr(action, "_our_comments", closed_by_the_look)
    assert action.main() == 1
    assert len(scenario.calls("PATCH")) == 1 and len(scenario.comments) == 1
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; " + action._MAYBE_ON_RECORD
            + ", and the next run finds them on the pull request's list of requested reviewers") \
        in capsys.readouterr().err


def test_action_edits_the_comment_of_a_try_before_it_to_what_the_reading_before_the_edit_shows(
        scenario, monkeypatch):
    """As above, and the earlier run had asked zoe as well, without its being
    confirmed either; zoe is on the list by the look that finds the comment of
    the first try. The reading before that comment is edited shows it: the
    edit carries zoe's place on the record with yan's, where the text sent
    last had zoe as not confirmed."""
    listings = _first_try_shows_after_the_second(scenario, monkeypatch)
    scenario.comments[:] = [_old(unconfirmed=["yan", "zoe"])]
    ours = action._our_comments

    def zoe_by_the_look(*args):
        found = ours(*args)
        if len(listings) == 4:                                        # the look after the second try
            scenario.pull["requested_reviewers"].append("zoe")
        return found

    monkeypatch.setattr(action, "_our_comments", zoe_by_the_look)
    assert action.main() == 0
    posted = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(posted) == 2 and posted[1].endswith("\n" + record(*ORDER, "yan", unconfirmed=["zoe"]))
    edited = [body["body"] for _, body in scenario.calls("PATCH")][1:]
    assert len(edited) == 1 and edited[0].endswith("\n" + record(*ORDER, "yan", "zoe"))
    assert [c["body"] for c in scenario.comments] == edited


@pytest.mark.parametrize("status", [
    pytest.param(404, id="gone"),
    pytest.param(403, id="refused"),
])
def test_action_fails_saying_its_comment_may_be_up_where_the_edit_to_the_text_sent_last_fails(
        scenario, monkeypatch, capsys, status):
    """As above, and the edit of the comment of the first try to the text sent
    last fails: the comment is gone, or the edit is refused. A comment of this
    run may be up all the same — that one, where the edit was refused; the
    second try, whose answer did not say it was not carried out — and the run
    fails, saying so of the requests."""
    _first_try_shows_after_the_second(scenario, monkeypatch)
    if status == 404:
        real_route = scenario.route

        def route(method, path, body):
            if method == "PATCH" and path.endswith("/issues/comments/100"):
                scenario.comments.clear()                             # gone by the time it is edited
            return real_route(method, path, body)

        scenario.route = route
    else:
        scenario.fail_queue.append((f"PATCH /{SLUG}/issues/comments/100", status, 1))
    assert action.main() == 1
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 2 and len(scenario.calls("PATCH")) == 2
    out, err = capsys.readouterr()
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; " + action._MAYBE_ON_RECORD
            + ", and the next run finds them on the pull request's list of requested reviewers") in err
    assert "recommendation comment 100 is gone since it was listed" not in out
    assert "posted recommendation comment 100" in out
    if status == 404:
        # Not said to be the token's doing: the comment was taken down.
        assert ("recommendation comment 100, posted on this run, is gone since it was found up (" in err
                and "hint:" not in err)
    else:
        assert "hint: the token was not allowed to do this" in err


def test_action_looks_for_the_edit_with_the_text_sent_last_where_its_answer_went_astray(scenario, monkeypatch, capsys):
    """As the first case above, the edit sent again carried out and its answer
    lost: the comment looked for is the one with the text sent last, which has
    yan's place on its record, and it is there — not sent a third time."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    _in_the_first_wait_after_an_edit(scenario, monkeypatch, _yan_is_listed)
    scenario.fail_queue.append(("PATCH", 502, 1))
    scenario.drop_answer, scenario.drop_after = "/issues/comments/55", 1     # the second: carried out, no answer
    assert action.main() == 0
    assert len(scenario.calls("PATCH")) == 2
    assert scenario.comments[0]["body"].endswith("\n" + record(*ORDER, "yan"))
    assert "updated recommendation comment 55 in place (the answer to the request did not confirm it)" \
        in capsys.readouterr().out


@pytest.mark.parametrize("show", [
    pytest.param(_yan_is_listed_and_it_is_closed, id="on-the-list"),
    pytest.param(_yan_reviews_and_it_is_closed, id="a-review"),
])
def test_action_keeps_on_the_record_of_a_stopped_run_what_the_reading_before_its_comment_is_sent_again_shows(
        scenario, monkeypatch, show):
    """As above, with the pull request closed in the same wait: the reading
    that finds it closed has yan's request, and the comment that says the run
    stopped keeps yan's place on its record."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    _in_the_first_wait_after_an_edit(scenario, monkeypatch, show)
    scenario.fail_queue.append(("PATCH", 502, 1))
    assert action.main() == 0
    assert len(scenario.calls("PATCH")) == 2
    assert [c["body"] for c in scenario.comments] == [
        _stopped("was closed", "`alice`, `BobHu` and `carol`", *ORDER, "yan")]


def test_action_writes_its_comment_again_with_a_request_of_its_own_that_the_reading_before_it_shows_landed(
        scenario, monkeypatch, capsys):
    """None of the three tries for bobhu is carried out or answered: not known
    to have landed, and no reading up to the comment shows bobhu on the list.
    The POST of the comment is not carried out, and its answer is lost; in the
    wait, bobhu shows on the list. The reading before the comment is sent
    again has it: the request landed, and the comment sent again says so —
    among the requests made, the record with it as made."""
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))

    def wait(seconds):
        if scenario.calls("POST", f"/issues/{NUMBER}/comments") and "bobhu" not in scenario.pull["requested_reviewers"]:
            scenario.pull["requested_reviewers"].append("bobhu")

    monkeypatch.setattr(action.time, "sleep", wait)
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu", "bobhu", "carol"]
    sent = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(sent) == 2 and "add @BobHu in the Reviewers box" in sent[0]
    assert sent[0].endswith("\n" + record("alice", "carol", unconfirmed=["bobhu"]))
    body = scenario.comments[0]["body"]
    assert [c["body"] for c in scenario.comments] == [sent[1]]
    assert "Reviews requested from @alice, @carol and @BobHu." in body and "It is not known" not in body
    assert body.endswith("\n" + record("alice", "bobhu", "carol"))
    assert ("note: the review request for @bobhu that this run could not confirm is to be seen on the pull request "
            "now: it landed") in capsys.readouterr().out


def test_action_writes_its_comment_again_as_reviewed_for_one_it_could_not_confirm_who_reviews_in_the_wait(
        scenario, monkeypatch):
    """No request of an earlier run is waiting. None of the three tries for
    carol is carried out or answered: not known to have landed. The POST of
    the comment is not carried out, and its answer is lost; in the wait, carol
    submits a review. The reading before the comment is sent again reads who
    has submitted a review first — a request of this run is not confirmed —
    and the comment sent again says carol has reviewed: not to be added by
    hand. The record holds carol's place either way, and the comment up is the
    one sent last: nothing is edited."""
    scenario.reject_reviewers = {"carol": 502}                   # every try for carol: not carried out
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    done = []

    def wait(seconds):
        if scenario.calls("POST", f"/issues/{NUMBER}/comments") and not done:
            done.append(1)
            scenario.reviews.append({"user": {"login": "carol"}, "state": "COMMENTED"})

    monkeypatch.setattr(action.time, "sleep", wait)
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "carol", "carol", "carol"]
    sent = [body["body"] for _, body in scenario.calls("POST", f"/issues/{NUMBER}/comments")]
    assert len(sent) == 2 and "add @carol in the Reviewers box" in sent[0]
    assert [c["body"] for c in scenario.comments] == [sent[1]]
    assert "Reviews requested from @alice and @BobHu. Already reviewed: @carol." in sent[1]
    assert "It is not known" not in sent[1] and "add @carol" not in sent[1]
    assert all(text.endswith("\n" + record("alice", "bobhu", unconfirmed=["carol"])) for text in sent)
    assert scenario.calls("PATCH") == []


def test_action_writes_the_record_over_a_text_of_its_own_sent_after_the_first_when_it_shows(
        scenario, monkeypatch, capsys):
    """None of the three tries for bobhu is carried out or answered. The first
    POST of the comment is not carried out; in the wait, bobhu shows on the
    list, and the comment is sent again as the reading before shows it. GitHub
    carries that one out and answers 502, and it is not to be seen when it is
    looked for; in the wait that follows, the pull request is closed. The
    comment that says the run stopped is written, and the comments are listed
    first: the comment sent second is up by then. It is a text of this run's,
    not another run's, and the record is written over it."""
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))

    def wait(seconds):
        posts = len(scenario.calls("POST", f"/issues/{NUMBER}/comments"))
        if posts == 1 and "bobhu" not in scenario.pull["requested_reviewers"]:
            scenario.pull["requested_reviewers"].append("bobhu")
        elif posts == 2:
            scenario.pull["state"] = "closed"

    monkeypatch.setattr(action.time, "sleep", wait)
    real_route, posts = scenario.route, []

    def route(method, path, body):
        if method == "POST" and path.endswith(f"/issues/{NUMBER}/comments"):
            posts.append(1)
            if len(posts) == 2:
                real_route(method, path, body)                        # carried out ...
                return 502, {"message": "injected 502"}, ""           # ... and said "later"
        return real_route(method, path, body)

    scenario.route = route
    real, listings = action._our_comments, []

    def ours(*args):
        # The fourth and fifth listings are the looks after the second try:
        # it does not show to them.
        listings.append(1)
        return [c for c in real(*args) if c.id != 100] if len(listings) in (4, 5) else real(*args)

    monkeypatch.setattr(action, "_our_comments", ours)
    assert action.main() == 0
    assert len(posts) == 2 and len(listings) == 6
    assert [c["body"] for c in scenario.comments] == [
        _stopped("was closed", "`alice`, `carol` and `BobHu`", "alice", "bobhu", "carol")]
    assert "written by another run" not in capsys.readouterr().err


def test_action_that_asks_nobody_writes_its_comment_again_with_what_the_reading_before_it_shows(
        scenario, monkeypatch):
    """`request-reviewers: false`. An earlier run asked yan and could not
    confirm it; nothing of it is to be seen at the start, and nothing is held
    for yan. The answer to the edit of that run's comment is lost, and the edit
    is not up; in the wait, yan shows on the list. The reading before the edit
    is sent again has it: the place is yan's, on the record of the edit sent
    again as made, as on a run that asks; the first had it as not confirmed."""
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    scenario.comments = [_old(unconfirmed=["yan"])]
    _in_the_first_wait_after_an_edit(scenario, monkeypatch, _yan_is_listed)
    scenario.fail_queue.append(("PATCH", 502, 1))
    assert action.main() == 0
    assert _asked(scenario) == []
    sent = [body["body"] for _, body in scenario.calls("PATCH")]
    assert len(sent) == 2 and sent[0].endswith("\n" + record(unconfirmed=["yan"]))
    assert [c["body"] for c in scenario.comments] == [sent[1]] and sent[1].endswith("\n" + record("yan"))


def test_action_posts_in_place_of_a_comment_gone_what_the_reading_before_shows_of_an_earlier_request(scenario):
    """The comment of the earlier run that could not confirm its request for
    yan is gone by the time it is edited (404). Before a new one is posted, the
    pull request is read, and yan is on its list by then: the new comment
    keeps yan's place on its record."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    real = scenario.route

    def route(method, path, body):
        if method == "PATCH":
            scenario.route = real
            scenario.comments.clear()
            scenario.pull["requested_reviewers"].append("yan")
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 0
    assert len(scenario.calls("POST", f"/issues/{NUMBER}/comments")) == 1 and len(scenario.comments) == 1
    assert REQUESTED in scenario.comments[0]["body"]
    assert scenario.comments[0]["body"].endswith("\n" + record(*ORDER, "yan"))


@pytest.mark.parametrize("seen_at", ["the-start", "the-reading-that-finds-it-closed"])
def test_action_writes_the_record_of_a_stopped_run_whose_requests_were_refused_where_it_saw_an_earlier_request(
        scenario, seen_at):
    """An earlier run asked yan and could not confirm it. alice is refused
    (422): no request of this run holds a place. yan's request is seen — on
    the list at the start, or by the reading before bobhu's request, which
    finds the pull request closed. The comment that says the run stopped is
    written all the same: its record has yan's request as landed, and the
    place stays held should the request be taken off later. Left as it was,
    the record would have it unconfirmed, and a later run that finds nothing
    of the request then would give the place away."""
    scenario.comments = [_old(unconfirmed=["yan"])]
    scenario.reject_reviewers["alice"] = 422
    if seen_at == "the-start":
        _yan_is_listed(scenario)
        _after_the_first_request(scenario, lambda: scenario.pull.update(state="closed"))
    else:
        _after_the_first_request(scenario, lambda: _yan_is_listed_and_it_is_closed(scenario))
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [c["body"] for c in scenario.comments] == ["\n".join([
        MARKER, "", "No recommendation is made on this run: the pull request was closed while the run was at work "
        "on it.", "", record("yan")])]


def test_action_writes_the_comment_of_a_stopped_run_over_a_late_copy_of_an_earlier_comment(scenario, capsys):
    """A comment of an earlier run shows twice by the time this run lists the
    comments again to write that it stopped: the answer to that run's first
    try went astray, the try after wrote the same text, and the first shows
    only now. The copy has the text of the one listed, and its record: it is
    not another run's, and the comment that says this run stopped is written
    — over the newer, the older taken out. Not written, alice's place would
    be on no record."""
    scenario.comments = [_old("zed")]

    def a_late_copy_and_closed():
        scenario.comments.append({**_old("zed"), "id": 56})
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, a_late_copy_and_closed)
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (56, _stopped("was closed", "`alice`", "zed", "alice"))]
    assert "written by another run" not in capsys.readouterr().err


def test_action_takes_a_request_it_could_not_confirm_as_reviewed_once_the_look_after_a_lost_answer_shows_a_review(
        scenario, monkeypatch, capsys):
    """None of the three tries for bobhu is carried out or answered: not known
    to have landed. The first try for carol, the last to be asked, is not
    carried out either, and its answer is lost; bobhu submits a review just
    then. The look at the reviews that tells whether carol's request landed is
    a reading of the run like the others: bobhu has reviewed, and is not to
    be added by hand; their place is held. The reading before the comment
    reads the reviews as well — a request of the run, bobhu's, is not
    confirmed — and shows the same; in the test below no later reading does."""
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    real = scenario.route
    first = []

    def route(method, path, body):
        if method == "POST" and "requested_reviewers" in path and body["reviewers"] == ["carol"] and not first:
            first.append(1)
            scenario.reviews.append({"user": {"login": "BobHu"}, "state": "COMMENTED"})
            return 502, {"message": "injected 502"}, ""
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu", "bobhu", "carol", "carol"]
    body = scenario.comments[0]["body"]
    assert "Reviews requested from @alice and @carol. Already reviewed: @BobHu." in body
    assert "It is not known" not in body and "add @BobHu" not in body
    assert body.endswith("\n" + record("alice", "carol", unconfirmed=["bobhu"]))
    out = capsys.readouterr().out
    assert "note: @bobhu, whose review request this run could not confirm (" in out
    assert "(HTTP 502)), has submitted a review since: their place is held" in out


def test_action_says_in_the_comment_of_a_stopped_run_who_the_look_after_a_lost_answer_shows_has_reviewed(
        scenario, monkeypatch, capsys):
    """As above, and the pull request is closed in the wait after carol's
    first try: the reading before the try again finds it so, and the run
    stops. Nothing of an earlier run is waited for, so neither that reading
    nor the stop reads the reviews: the looks after carol's lost answer are
    the only readings that show bobhu's review. The comment that says the run
    stopped has it: whether bobhu's request reached them before they reviewed
    is not known."""
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    real = scenario.route
    first = []

    def route(method, path, body):
        if method == "POST" and "requested_reviewers" in path and body["reviewers"] == ["carol"] and not first:
            first.append(1)
            scenario.reviews.append({"user": {"login": "BobHu"}, "state": "COMMENTED"})
            return 502, {"message": "injected 502"}, ""
        return real(method, path, body)

    scenario.route = route
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(state="closed") if first else None)
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu", "bobhu", "carol"]
    [body] = [c["body"] for c in scenario.comments]
    assert "It is not known whether the review request for `BobHu` reached GitHub before they reviewed." in body
    assert "It is not known whether the review request for `carol` reached GitHub (injected 502 (HTTP 502))." in body
    assert body.endswith("\n" + record("alice", unconfirmed=["carol", "bobhu"]))
    assert ("(HTTP 502)), has submitted a review since: their place is held" in capsys.readouterr().out)


def test_action_counts_an_earlier_request_the_look_after_a_lost_answer_shows(scenario, monkeypatch, capsys):
    """top-n 2. An earlier run asked alice, and yan without its being
    confirmed; yan's request is not to be seen at the start, and the second
    place is bobhu's to take. The answer to bobhu's request is lost; the look
    at the list that follows, to tell whether it landed, has yan on it — taken
    off again before the reading before the try again. That look is a reading
    of the run like the others: yan's place is held, the places are full, and
    the request for bobhu is not sent again."""
    monkeypatch.setenv("TOP_N", "2")
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.comments = [_old("alice", unconfirmed=["yan"])]
    scenario.fail_queue.append(("requested_reviewers", 502, 1))
    real = scenario.route
    looks = []

    def route(method, path, body):
        if method == "GET" and path.split("?")[0].endswith(f"/pulls/{NUMBER}") and not looks:
            looks.append(1)
            scenario.pull["requested_reviewers"].append("yan")
            answer = real(method, path, body)
            scenario.pull["requested_reviewers"].remove("yan")
            return answer
        return real(method, path, body)

    scenario.route = route
    assert action.main() == 0
    assert looks and _asked(scenario) == ["bobhu"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "yan", unconfirmed=["bobhu"]))
    assert "note: the review request for @bobhu was not sent again after an answer" in capsys.readouterr().out


# ---------- the fifteenth round: the run named in the comment ----------

RUN = "12345678901.3"


def _of_run(body: str, run: str) -> str:
    """`body` as a job of GitHub Actions writes it: the run named on the line
    before the record."""
    head, _, last = body.rpartition("\n")
    return f"{head}\n{action.RUN_HEAD}{run}{action.RUN_TAIL}\n{last}"


def _in_a_job_of_run(monkeypatch, run: str) -> None:
    identifier, attempt = run.split(".")
    monkeypatch.setenv("GITHUB_RUN_ID", identifier)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)


def _stopped_between_requests(scenario, monkeypatch) -> list[str]:
    _after_the_first_request(scenario, lambda: scenario.pull.update(state="closed"))
    return [_of_run(_stopped("was closed", "`alice`", "alice"), RUN)]


def _stopped_before_the_comment_is_sent_again(scenario, monkeypatch) -> list[str]:
    monkeypatch.setattr(action.time, "sleep", lambda seconds: scenario.pull.update(state="closed"))
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    return [_of_run(_stopped("was closed", "`alice`, `BobHu` and `carol`", *ORDER), RUN)]


@pytest.mark.parametrize("stop", [
    pytest.param(None, id="the-recommendation"),
    pytest.param(_stopped_between_requests, id="stopped-between-requests"),
    pytest.param(_stopped_before_the_comment_is_sent_again, id="stopped-before-the-comment-is-sent-again"),
])
def test_action_names_its_run_on_the_line_before_the_record(scenario, monkeypatch, stop):
    """In a job of GitHub Actions, the action names the run and its attempt on
    the line before the record of each comment it writes: its recommendation,
    and the comment of a run that stopped — between two review requests, or
    before its comment was sent again."""
    _in_a_job_of_run(monkeypatch, RUN)
    expected = stop(scenario, monkeypatch) if stop else None
    assert action.main() == 0
    bodies = [c["body"] for c in scenario.comments]
    if expected is None:
        assert len(bodies) == 1 and bodies[0].endswith(
            f"</details>\n\n<!-- pr-reviewer-recommender run: {RUN} -->\n" + record(*ORDER))
    else:
        assert bodies == expected


def test_action_writes_the_comment_of_a_stopped_run_over_a_late_try_of_an_earlier_comment_with_another_text(
        scenario, monkeypatch, capsys):
    """As above (the late copy), with the comments named for the runs that
    wrote them. The earlier run sent its comment again with another text —
    the reading before the try again showed yan's request — and the first try
    shows only now, with the text it was sent with. That text is none listed,
    and it names the run of the one listed: a try of that run, not another
    run's, and the comment that says this run stopped is written over the
    newer, the older taken out. Not written, alice's place would be on no
    record."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old("zed", "yan"), "body": _of_run(_old("zed", "yan")["body"], "111.1")}]

    def a_late_try_and_closed():
        scenario.comments.insert(0, {**_old("zed"), "id": 54, "body": _of_run(_old("zed")["body"], "111.1")})
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, a_late_try_and_closed)
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (55, _of_run(_stopped("was closed", "`alice`", "zed", "yan", "alice"), RUN))]
    assert "written by another run" not in capsys.readouterr().err


@pytest.mark.parametrize("written", [
    pytest.param("posted", id="a-comment-posted-by-another-run"),
    pytest.param("edited", id="the-comment-listed-edited-by-its-run"),
])
def test_action_does_not_write_the_comment_of_a_stopped_run_over_one_written_since_whatever_run_it_names(
        scenario, monkeypatch, capsys, written):
    """The comment listed names an earlier run. By the time the comments are
    listed again to write that this run stopped, a comment new since names
    another run — with the text of the one listed but for the run — or the
    one listed has another text, written since by the run it names: without
    the `concurrency` block, a run can be at work while this one is. Neither
    is a try that shows late, and the comment that says this run stopped is
    not written over them; the log names alice."""
    _in_a_job_of_run(monkeypatch, RUN)
    listed = _of_run(_old("zed")["body"], "111.1")
    scenario.comments = [{**_old("zed"), "body": listed}]
    since = (_of_run(_old("zed")["body"], "333.1") if written == "posted"
             else _of_run(_old("zed", "yan")["body"], "111.1"))

    def written_since_and_closed():
        if written == "posted":
            scenario.comments.append({**_old("zed"), "id": 56, "body": since})
        else:
            scenario.comments[0]["body"] = since
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, written_since_and_closed)
    assert action.main() == 0
    assert [c["body"] for c in scenario.comments] == ([listed, since] if written == "posted" else [since])
    assert _issue_writes(scenario) == []
    err = capsys.readouterr().err
    assert ("note: a comment of this action was written by another run since this run listed them: the comment that "
            "says this run stopped is not written over it") in err
    assert NO_RECORD in err


# ---------- the sixteenth round: what a late comment of an earlier run has on its record ----------

def _named(*logins: str, run: str = "111.1", **kwargs) -> str:
    """The text of `_old`, as a job of run `run` writes it."""
    return _of_run(_old(*logins, **kwargs)["body"], run)


def test_action_carries_over_into_the_comment_of_a_stopped_run_a_request_a_late_try_has_as_made(
        scenario, monkeypatch, capsys):
    """An earlier run asked zed, and yan without its being confirmed; this
    run lists that comment at the start, sees nothing of yan's request, and
    holds no place for yan. That run had sent its comment again with yan's
    request as made — a reading between its tries showed it — and that try
    shows only once this run, which asked alice and then found the pull
    request closed, lists the comments again to write that it stopped. The
    comment that says the run stopped is written over that try, with yan on
    its record as made: with this run's record alone, yan's place would be
    given away. The next run, the pull request opened again, honours it: the
    three places of `top-n` are taken, and nobody more is asked."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["yan"])}]

    def a_late_try_and_closed():
        scenario.comments.append({**_old(), "id": 56, "body": _named("zed", "yan")})
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, a_late_try_and_closed)
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (56, _of_run(_stopped("was closed", "`alice`", "zed", "alice", "yan"), RUN))]
    assert ("note: a comment of an earlier run that shows only now has on its record what this run's does not: the "
            "comment that says this run stopped has it too") in capsys.readouterr().out

    scenario.pull.update(state="open")
    _in_a_job_of_run(monkeypatch, "12345678902.1")
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]                    # zed, alice and yan hold the three places
    body = scenario.comments[0]["body"]
    assert "Not asked, as this action asks at most 3 reviewers per pull request: @BobHu and @carol." in body
    assert body.endswith("\n" + record("zed", "alice", "yan"))


def test_action_carries_over_a_request_a_late_comment_has_as_not_confirmed_for_the_next_run_to_settle(
        scenario, monkeypatch):
    """As above, the comment that shows late a copy of the one listed, with
    yan's request as not confirmed: this run read the pull request for it and
    found nothing, and the copy is carried over all the same, as not
    confirmed. A try of that run may have seen what this run's readings did
    not — yan's review given after the last of them, which a record does not
    tell from a request not confirmed. Here yan reviews after this run; the
    next run, the pull request opened again, sees the review and holds yan's
    place: with alice's and zed's, the three of `top-n`, and nobody more is
    asked. Left off the record of the comment that says this run stopped, it
    would have asked one more."""
    _in_a_job_of_run(monkeypatch, RUN)
    listed = _named("zed", unconfirmed=["yan"])
    scenario.comments = [{**_old(), "body": listed}]

    def a_late_copy_and_closed():
        scenario.comments.append({**_old(), "id": 56, "body": listed})
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, a_late_copy_and_closed)
    assert action.main() == 0
    [body] = [c["body"] for c in scenario.comments]
    assert body.endswith("\n" + record("zed", "alice", unconfirmed=["yan"]))

    scenario.reviews.append({"user": {"login": "yan"}, "state": "COMMENTED"})
    scenario.pull.update(state="open")
    _in_a_job_of_run(monkeypatch, "12345678902.1")
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]                    # zed, alice and yan hold the three places
    assert scenario.comments[0]["body"].endswith("\n" + record("zed", "alice", "yan"))


def test_action_takes_a_request_of_its_own_it_could_not_confirm_as_made_where_a_late_try_has_it_so(
        scenario, monkeypatch):
    """An earlier run asked zed, and bobhu without its being confirmed; this
    run sees nothing of bobhu's request at the start, asks alice, and asks
    bobhu itself — no try is carried out or answered: not known to have
    landed. The pull request is closed then, and a try of the earlier run's
    comment shows, with bobhu's request as made. The record of the comment
    that says this run stopped has it as made: whatever became of this run's
    request, that run's reached bobhu."""
    _in_a_job_of_run(monkeypatch, RUN)
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.reject_reviewers = {"bobhu": 502}                  # every try for BobHu: not carried out
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["bobhu"])}]
    real = scenario.route
    tries = []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path and body["reviewers"] == ["bobhu"]:
            tries.append(1)
            if len(tries) == 3:                                     # the last try for bobhu
                scenario.comments.append({**_old(), "id": 56, "body": _named("zed", "bobhu")})
                scenario.pull.update(state="closed")
        return answer

    scenario.route = route
    assert action.main() == 0
    assert _asked(scenario) == ["alice", "bobhu", "bobhu", "bobhu"]
    [body] = [c["body"] for c in scenario.comments]
    assert "It is not known whether the review request for `BobHu` reached GitHub (" in body
    assert body.endswith("\n" + record("zed", "alice", "bobhu"))


def test_action_takes_a_comment_listed_and_written_to_since_for_another_runs_whatever_text_it_has_now(
        scenario, monkeypatch, capsys):
    """Two comments of an earlier run are listed at the start, with other
    texts. By the time the comments are listed again to write that this run
    stopped, the older has the text of the newer: it was written to since it
    was listed — that its text now is one listed then does not make it what
    it was. It is taken for another run's, and nothing is written over it;
    the log names alice."""
    _in_a_job_of_run(monkeypatch, RUN)
    older, newer = _named("zed"), _named("zed", "yan")
    scenario.comments = [{**_old(), "id": 54, "body": older}, {**_old(), "id": 55, "body": newer}]

    def written_to_and_closed():
        scenario.comments[0]["body"] = newer
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, written_to_and_closed)
    assert action.main() == 0
    assert [c["body"] for c in scenario.comments] == [newer, newer]
    assert _issue_writes(scenario) == []
    err = capsys.readouterr().err
    assert "written by another run since this run listed them" in err and NO_RECORD in err


# ---------- the seventeenth round: requests not confirmed stay on the record; a stop while the files are scored ----------

def test_action_keeps_on_the_record_of_a_stopped_run_a_request_not_confirmed_that_its_readings_did_not_show(
        scenario, monkeypatch):
    """An earlier run asked zed, and yan without its being confirmed; this
    run sees nothing of yan's request, asks alice, and finds the pull request
    closed. No comment shows late: the one listed at the start is all there
    is, and the comment that says this run stopped is written over it. yan
    reviews once the reviews were read for the last time on this run, ahead
    of the reading that finds the pull request closed. The record keeps yan's
    request as not confirmed all the same; the next run, the pull request
    opened again, sees the review and holds yan's place: with alice's and
    zed's, the three of `top-n`, and nobody more is asked. Left off the
    record, yan's place would go to one more."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["yan"])}]
    real, asked = scenario.route, []

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path:
            asked.append(1)
        elif method == "GET" and f"/pulls/{NUMBER}/reviews" in path and asked:
            scenario.route = real                     # read, without the review; given just after
            scenario.reviews.append({"user": {"login": "yan"}, "state": "COMMENTED"})
            scenario.pull.update(state="closed")
        return answer

    scenario.route = route
    assert action.main() == 0
    assert _asked(scenario) == ["alice"] and scenario.route is real
    assert [c["body"] for c in scenario.comments] == [
        _of_run(_stopped("was closed", "`alice`", "zed", "alice", unconfirmed=["yan"]), RUN)]

    scenario.pull.update(state="open")
    _in_a_job_of_run(monkeypatch, "12345678902.1")
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]                    # zed, alice and yan hold the three places
    assert scenario.comments[0]["body"].endswith("\n" + record("zed", "alice", "yan"))


def test_action_holds_the_place_of_a_request_not_confirmed_that_a_run_asking_nobody_kept_on_its_record(
        scenario, monkeypatch):
    """As above, on a run that writes its recommendation. An earlier run asked
    zed, and yan without its being confirmed; with `request-reviewers: false`,
    nothing of yan's request is to be seen, and the record keeps it as not
    confirmed. yan reviews after that run; the next, which asks, sees the
    review and holds yan's place: with zed's, two of the three of `top-n`, and
    only alice is asked."""
    scenario.comments = [_old("zed", unconfirmed=["yan"])]
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    assert action.main() == 0
    assert scenario.comments[0]["body"].endswith("\n" + record("zed", unconfirmed=["yan"]))

    scenario.reviews.append({"user": {"login": "yan"}, "state": "COMMENTED"})
    monkeypatch.delenv("REQUEST_REVIEWERS")
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert scenario.comments[0]["body"].endswith("\n" + record("zed", "yan", "alice"))


def test_action_carries_over_as_not_confirmed_a_request_it_has_nothing_of_from_a_late_comment_naming_a_listed_run(
        scenario, monkeypatch, capsys):
    """A comment that names the run of one listed before shows only once this
    run lists the comments again to write that it stopped, and has a request
    as not confirmed that nothing this run listed has: two runs of the action
    in one attempt of a workflow run name the same run (`RUN_LINE`). The
    comment that says this run stopped is written over it, with that request
    on its record as not confirmed: no place is held for it on this run, and
    a later run holds one where it sees the request or a review."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed")}]

    def a_late_comment_and_closed():
        scenario.comments.append({**_old(), "id": 56, "body": _named("zed", unconfirmed=["yan"])})
        scenario.pull.update(state="closed")

    _after_the_first_request(scenario, a_late_comment_and_closed)
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (56, _of_run(_stopped("was closed", "`alice`", "zed", "alice", unconfirmed=["yan"]), RUN))]
    assert ("note: a comment of an earlier run that shows only now has on its record what this run's does not: the "
            "comment that says this run stopped has it too") in capsys.readouterr().out


def _stopped_while_scored(what: str, *record_args, **record_kwargs) -> str:
    """The comment of a run that stopped before it asked anybody, where an
    earlier run's request was seen."""
    return "\n".join([MARKER, "", f"No recommendation is made on this run: the pull request {what} while the run "
                      "was at work on it.", "", record(*record_args, **record_kwargs)])


@pytest.mark.parametrize("show", [
    pytest.param(_yan_is_listed, id="on-the-list"),
    pytest.param(_yan_reviews, id="a-review"),
])
@pytest.mark.parametrize("changed, what", [
    pytest.param({"state": "closed"}, "was closed", id="closed"),
    pytest.param({"draft": True}, "was made a draft again", id="a-draft"),
])
def test_action_writes_the_record_of_a_run_stopped_while_the_files_are_scored_where_an_earlier_request_shows(
        scenario, monkeypatch, capsys, changed, what, show):
    """An earlier run asked zed, and yan without its being confirmed; nothing
    of yan's request is to be seen at the start. While the files are read,
    yan's request shows — yan on the list, or a review by yan — and the pull
    request is closed, or made a draft again. Nobody is asked, and no
    recommendation is made; the comment that says the run stopped has yan's
    request as made, as after a request: should it be taken off before the
    pull request is open again, its place stays held."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["yan"])}]

    def shows_and_stops():
        scenario.on_files = None
        show(scenario)
        scenario.pull.update(changed)

    scenario.on_files = shows_and_stops
    assert action.main() == 0
    assert _asked(scenario) == []
    assert [c["body"] for c in scenario.comments] == [_of_run(_stopped_while_scored(what, "zed", "yan"), RUN)]
    assert (NOT_OPEN if "state" in changed else A_DRAFT) in capsys.readouterr().out


@pytest.mark.parametrize("seen", [False, True], ids=["nothing-seen", "seen-on-a-dry-run"])
def test_action_writes_nothing_for_a_run_stopped_while_the_files_are_scored_where_no_request_is_to_be_written(
        scenario, monkeypatch, seen):
    """As above, with nothing of yan's request to be seen — the earlier comment
    keeps the record as it was — or seen on a dry run, which writes nothing."""
    scenario.comments = [_old("zed", unconfirmed=["yan"])]
    if seen:
        monkeypatch.setenv("DRY_RUN", "true")

    def stops():
        scenario.on_files = None
        if seen:
            _yan_is_listed(scenario)
        scenario.pull.update(state="closed")

    scenario.on_files = stops
    assert action.main() == 0
    assert _no_writes(scenario) == [] and _issue_writes(scenario) == []
    assert [c["body"] for c in scenario.comments] == [_old("zed", unconfirmed=["yan"])["body"]]


# ---------- the eighteenth round: what a reading showed, for what comes in later; a refusal, and what shows since ----------

def test_action_takes_as_made_a_request_a_late_comment_has_as_not_confirmed_where_a_reading_of_this_run_saw_it(
        scenario, monkeypatch):
    """An earlier run asked zed. yan is on the pull request's list at the
    first reading of this run, and taken off while the files are read, with
    no review; nothing this run listed names yan. This run asks alice, and
    finds the pull request closed; a comment that names the run of the one
    listed shows only then, with a request for yan not confirmed. The first
    reading had that request: it is taken as made — its place stays held. The
    next run, the pull request opened again, with nothing of the request left
    to see: zed, alice and yan hold the three places of `top-n`, and nobody
    more is asked."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed")}]
    scenario.pull["requested_reviewers"].append("yan")

    def taken_off():
        scenario.on_files = None
        scenario.pull["requested_reviewers"].remove("yan")

    def a_late_comment_and_closed():
        scenario.comments.append({**_old(), "id": 56, "body": _named("zed", unconfirmed=["yan"])})
        scenario.pull.update(state="closed")

    scenario.on_files = taken_off
    _after_the_first_request(scenario, a_late_comment_and_closed)
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]
    assert [(c["id"], c["body"]) for c in scenario.comments] == [
        (56, _of_run(_stopped("was closed", "`alice`", "zed", "alice", "yan"), RUN))]

    scenario.pull.update(state="open")
    _in_a_job_of_run(monkeypatch, "12345678902.1")
    assert action.main() == 0
    assert _asked(scenario) == ["alice"]                    # zed, alice and yan hold the three places
    assert scenario.comments[0]["body"].endswith("\n" + record("zed", "alice", "yan"))


def test_action_writes_the_record_of_a_run_stopped_while_the_files_are_scored_with_a_review_read_on_a_pass_before(
        scenario, monkeypatch):
    """An earlier run asked zed, and yan without its being confirmed; yan has
    reviewed since. The first pass over the files reads the review, and by its
    end the pull request has a new head; the second lists no files — nobody
    to recommend, and the reviews not read on it — and finds the pull request
    closed. Who has submitted a review is read then for the earlier request:
    the comment that says the run stopped has it as made."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["yan"])}]
    scenario.reviews.append({"user": {"login": "yan"}, "state": "APPROVED"})

    def pushed():
        scenario.on_reviews = None
        scenario.pull.update(head_sha="f" * 40)

    def no_files_and_closed():
        if scenario.pull.get("head_sha") == "f" * 40:
            scenario.on_files = None
            scenario.pull_files = []
            scenario.pull.update(state="closed")

    scenario.on_reviews, scenario.on_files = pushed, no_files_and_closed
    assert action.main() == 0
    assert _asked(scenario) == [] and len(scenario.calls("GET", "/reviews")) == 2
    assert [c["body"] for c in scenario.comments] == [_of_run(_stopped_while_scored("was closed", "zed", "yan"), RUN)]


def test_action_writes_the_record_of_a_run_stopped_while_the_files_are_scored_where_an_earlier_reading_listed_it(
        scenario, monkeypatch):
    """An earlier run asked zed, and yan without its being confirmed. yan is on
    the pull request's list at the first reading of this run; while the files
    are read, the request is taken off with no review, and the pull request
    is closed. The reading that finds it closed does not have yan; the first
    did: the comment that says the run stopped has yan's request as made."""
    _in_a_job_of_run(monkeypatch, RUN)
    scenario.comments = [{**_old(), "body": _named("zed", unconfirmed=["yan"])}]
    scenario.pull["requested_reviewers"].append("yan")

    def taken_off_and_closed():
        scenario.on_files = None
        scenario.pull["requested_reviewers"].remove("yan")
        scenario.pull.update(state="closed")

    scenario.on_files = taken_off_and_closed
    assert action.main() == 0
    assert _asked(scenario) == []
    assert [c["body"] for c in scenario.comments] == [_of_run(_stopped_while_scored("was closed", "zed", "yan"), RUN)]


@pytest.mark.parametrize("since, said", [
    pytest.param(lambda s: s.reviews.append({"user": {"login": "BobHu"}, "state": "COMMENTED"}),
                 "Already reviewed: @BobHu.", id="a-review"),
    pytest.param(lambda s: s.pull["requested_reviewers"].append("bobhu"), "Already requested: @BobHu.",
                 id="added-by-hand"),
])
def test_action_does_not_ask_to_add_by_hand_one_refused_whom_a_later_reading_shows(scenario, capsys, since, said):
    """GitHub refuses the request for bobhu; bobhu then submits a review, or
    is added by hand, and the reading before the request for carol shows it.
    The comment says what is to be seen of bobhu, and does not ask for them to
    be added by hand — added, a reviewer would be told once more of a pull
    request they have reviewed. The log keeps the refusal; bobhu holds no
    place on the record."""
    scenario.reject_reviewers = {"bobhu": 422}
    real = scenario.route

    def route(method, path, body):
        answer = real(method, path, body)
        if method == "POST" and "requested_reviewers" in path and body["reviewers"] == ["bobhu"]:
            scenario.route = real
            since(scenario)
        return answer

    scenario.route = route
    assert action.main() == 0
    assert _asked(scenario) == ORDER
    body = scenario.comments[0]["body"]
    assert "Could not request" not in body and "Reviews requested from @alice and @carol." in body and said in body
    assert body.endswith("\n" + record("alice", "carol"))
    assert ("note: the review request for @bobhu was refused on this run (Reviews may only be requested from "
            "collaborators. (HTTP 422)); they are to be seen on the pull request now: not to be added by hand") \
        in capsys.readouterr().out
