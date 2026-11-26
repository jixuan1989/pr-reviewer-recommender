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
import os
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
from fake_github import FakeGitHub, merged_pr   # noqa: E402  (tests/ is on sys.path under pytest)

OWNER, NAME, NUMBER = "acme", "widgets", 7
REF = "2026-11-10T00:00:00Z"          # creation time of the PR under review
COMMIT_DAY = "2026-10-01T00:00:00+00:00"
SLUG = f"repos/{OWNER}/{NAME}"
MARKER = action.MARKER

# Hands `gh api <endpoint>` to the fake server and leaves everything else
# (flags, field serialization, pagination, --jq) to the real CLI.
SHIM = """#!/usr/bin/env bash
real={real!r}
base={base!r}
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


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    gh, bash = shutil.which("gh"), shutil.which("bash")
    if not gh or not bash:
        pytest.skip("needs the gh CLI and bash")
    server = FakeGitHub()
    base = server.start()
    shim = tmp_path / "gh-shim.sh"
    shim.write_text(SHIM.format(real=gh, base=base), encoding="utf-8")
    shim.chmod(0o755)
    config = tmp_path / "gh-config"
    config.mkdir()
    monkeypatch.setenv("GH_BIN", str(shim))
    # A dummy token, an empty config dir and the default host: the CLI must
    # not touch the developer's own gh login, and nothing here can reach
    # github.com anyway (every endpoint is rewritten to the fake server).
    monkeypatch.setenv("GH_TOKEN", "dummy-not-a-real-token")
    monkeypatch.setenv("GH_ENTERPRISE_TOKEN", "dummy-not-a-real-token")
    monkeypatch.setenv("GH_CONFIG_DIR", str(config))
    monkeypatch.setenv("GH_HOST", "github.com")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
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


def record(*logins: str) -> str:
    """The last line of a comment of this action, with `logins` on it."""
    return action._record_line(list(logins))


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
    ]
    ours = action._our_comments(OWNER, NAME, NUMBER)
    assert [(c.id, c.requested) for c in ours] == [(2, ("alice", "bobhu"))]   # the 122nd comment; oldest first
    assert ours[0].body.startswith(MARKER)
    out = capsys.readouterr().out
    for said in (5, 6, 7):   # the token's and under our title, but no record where this action puts it
        assert f"note: comment {said} is under the title of this action but has no record of this " \
            "action in it: left alone" in out
    assert "note: comment 1" not in out and "note: comment 3" not in out and "note: comment 4" not in out
    first, second = [body for _, body in fake_gh.calls("POST", "graphql")]
    assert len(fake_gh.calls("POST", "graphql")) == 2       # 127 comments, 100 on a page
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
    fake_gh.merged = [merged_pr(3, "2026-05-01T00:00:00Z", "frank", ["java/a/His.java"],
                                [("frank", "COMMENTED", "2026-05-02T00:00:00Z")])]
    monkeypatch.setenv("GITHUB_REPOSITORY", f"{OWNER}/{NAME}")
    monkeypatch.setenv("PR_NUMBER", str(NUMBER))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(repo))
    for name in ("TOP_N", "WINDOW_DAYS", "DRY_RUN", "REQUEST_REVIEWERS"):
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


def _pull_reads(fake: FakeGitHub) -> int:
    """How often the pull request itself was read."""
    return len(_at(fake, f"/pulls/{NUMBER}"))


def _listings(fake: FakeGitHub) -> int:
    """How often the comments of the pull request were listed."""
    return sum("comments(first" in body.get("query", "") for _, _, body in fake.requests if isinstance(body, dict))


def _old(*logins: str) -> dict:
    """A comment of this action, from an earlier run that asked `logins`."""
    return {"id": 55, "user": "github-actions[bot]", "body": MARKER + "\nthe earlier run\n\n" + record(*logins)}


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
    # Read once at the start and once more right before the first write: reading
    # the files and scoring them takes a while, in which the pull request can change.
    files = _at(scenario, "/files")
    first_write = next(i for i, (m, p, _) in enumerate(scenario.requests)
                       if m != "GET" and not p.endswith("graphql"))
    reads = _at(scenario, f"/pulls/{NUMBER}")
    assert len(reads) == 2 and files[-1] < reads[-1] < first_write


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
    assert parse_qs(urlparse(scenario.calls("GET", "commits")[0][0]).query)["sha"] == [head]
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
    assert body.endswith("\n" + record("alice", "carol"))   # BobHu was not asked: he is not on the record


def test_action_exits_nonzero_when_the_comment_cannot_be_posted(scenario, capsys):
    scenario.comment_status = 403                   # e.g. a fork PR on `pull_request`
    scenario.reject_reviewers = dict.fromkeys(ORDER, 403)
    assert action.main() == 1
    err = capsys.readouterr().err
    assert "(HTTP 403)" in err and "pull_request_target" in err
    assert scenario.comments == []
    # A refusal is an answer, not a lost one: asked once.
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]


def test_action_comment_only_mode(scenario, monkeypatch):
    monkeypatch.setenv("REQUEST_REVIEWERS", "false")
    scenario.comments = [_old("alice")]                  # an earlier run, with requests on
    assert action.main() == 0
    assert scenario.calls("POST", "requested_reviewers") == []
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
    assert "dry-run: nothing was posted" in out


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
    assert "note: comment 56 is under the title of this action but has no record of this action in it: " \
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
    assert "note: comment 56 is under the title of this action" in capsys.readouterr().out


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
    assert "note: recommendation comment 55 is gone since it was listed; posting a new one" \
        in capsys.readouterr().out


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


def test_action_sends_the_edit_again_when_its_first_answer_was_lost(scenario, capsys):
    """An edit sets the text: sent again, it changes nothing — as posting again would."""
    scenario.comments = [_old()]
    scenario.drop_answer = "issues/comments/55"
    assert action.main() == 0
    assert _issue_writes(scenario) == [("PATCH", f"/{SLUG}/issues/comments/55")] * 2
    assert [c["id"] for c in scenario.comments] == [55] and REQUESTED in scenario.comments[0]["body"]
    assert "updated recommendation comment 55 in place" in capsys.readouterr().out


# ---------- the post ----------

def test_action_does_not_post_twice_when_the_answer_to_its_comment_was_lost(scenario, capsys):
    """GitHub created the comment and the answer never arrived. Sent again, the
    POST would leave two from one job; so the comments are listed first, and
    one of this action's with exactly that body is the comment of this run."""
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert len(scenario.comments) == 1 and REQUESTED in scenario.comments[0]["body"]
    assert "posted recommendation comment 100 (the answer to the request was lost)" in capsys.readouterr().out


def test_action_sends_the_comment_again_when_the_first_try_did_not_land(scenario, capsys):
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 1))
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 2
    assert len(scenario.comments) == 1
    assert "posted recommendation comment 100" in capsys.readouterr().out


def test_action_fails_when_the_comment_does_not_land_three_times(scenario):
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 99))
    assert action.main() == 1
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 3
    assert scenario.comments == []
    assert _listings(scenario) == 1 + 3      # looked for after every try that got no answer, the last as well


def test_action_accepts_a_comment_that_landed_on_the_last_try_whose_answer_was_lost(scenario, capsys):
    """Not before the last try did it land, and that try's answer was lost:
    looked for after that try as after the others, it is the comment of this
    run. No fourth try."""
    scenario.fail_queue.append((f"POST /{SLUG}/issues/{NUMBER}/comments", 502, 2))   # the first two tries
    scenario.drop_answer, scenario.drop_after = f"/issues/{NUMBER}/comments", 2      # the third lands unseen
    assert action.main() == 0
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")] * 3
    assert len(scenario.comments) == 1 and _listings(scenario) == 1 + 3
    assert "posted recommendation comment 100 (the answer to the request was lost)" in capsys.readouterr().out


def test_action_does_not_post_again_when_it_cannot_look_after_a_lost_answer(scenario, capsys):
    """The answer to the POST was lost, and the comments cannot be listed to
    tell whether it landed: not known either way, so the POST is not repeated.
    The run fails on the POST's own error."""
    listings = []

    def status(query: str) -> int | None:
        if "comments(first" in query:
            listings.append(query)
            return 500 if len(listings) > 1 else None       # every listing after the first one fails
        return None

    scenario.query_status = status
    scenario.drop_answer = f"/issues/{NUMBER}/comments"
    assert action.main() == 1
    assert _issue_writes(scenario) == [("POST", f"/{SLUG}/issues/{NUMBER}/comments")]
    assert len(scenario.comments) == 1                      # it did land
    assert "error: could not list the comments to tell whether the last try landed" in capsys.readouterr().err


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


@pytest.mark.parametrize("on_disk", [None, "release/2.0", " release/2.0 ", "  "])
def test_action_adds_no_such_line_when_it_read_the_branch_targeted(scenario, monkeypatch, on_disk):
    """Not set (the action used on its own), the same branch, the same branch with
    spaces around it, or blank: nothing to point out."""
    scenario.pull["base_ref"] = "release/2.0"
    if on_disk is not None:
        monkeypatch.setenv("BASE_REF", on_disk)
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert body.splitlines()[:4] == [MARKER, "", "This PR touches `java/a` and `java/b`.", ""]
    assert "Based on" not in body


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
    count as her workload, the next run on the same modules would demote her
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
    assert f"the state of pull request 7 came back as {state!r}, not open or closed" in capsys.readouterr().err


@pytest.mark.parametrize("user, kind", [("dependabot[bot]", None),      # says so in the name
                                        ("some-integration", "Bot")])   # only GitHub knows
def test_action_ignores_pull_requests_opened_by_bots(scenario, user, kind):
    scenario.pull.update(user=user, user_type=kind)
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []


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


def test_action_asks_nobody_twice_over_runs_even_when_the_request_is_gone(scenario):
    """The first run asked all three. Since then BobHu's request was removed, as
    GitHub does when he submits a review and as anybody may do by hand: the list
    of requested reviewers then no longer says he was asked. The record at the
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
    scenario.pull["requested_reviewers"].remove("alice")        # her request is gone since, as when she reviews
    scenario.open_prs = [{"requested_reviewers": [{"login": "alice"}]}] * 10   # busy elsewhere: last place now
    assert action.main() == 0                                   # after a push
    assert scenario.calls("POST", "requested_reviewers") == []
    body = scenario.comments[0]["body"]
    assert ("Already requested: @BobHu. Not asked, as this action asks at most 2 reviewers per pull "
            "request: @carol.") in body
    assert body.endswith("\n" + record("alice", "bobhu"))


# ---------- the pull request as it is when written to, not as it was first read ----------

@pytest.mark.parametrize("changed, said", [
    ({"state": "closed"}, f"PR #{NUMBER}: not open any more (GitHub says closed), nothing to recommend"),
    ({"draft": True}, f"PR #{NUMBER}: a draft, nothing to recommend until it is marked ready for review"),
])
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


def test_action_recommends_for_the_head_the_pull_request_has_when_it_writes(scenario, capsys):
    """A push between reading the files and writing: those were the files of
    the old head, and reviewers asked on them would be asked for a diff that is
    gone. The files of the new head are read and scored instead."""
    def push():
        scenario.pull["head_sha"] = "f" * 40
        scenario.pull_files = ["java/b/H{i}.java" for i in range(5)]
        scenario.on_files = None

    scenario.on_files = push
    assert action.main() == 0
    body = scenario.comments[0]["body"]
    assert "This PR touches `java/b`." in body and _reviewers(body)[0] == "@BobHu"
    assert _pull_reads(scenario) == 3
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
    assert _pull_reads(scenario) == 3
    assert (f"note: PR #{NUMBER} was made to target main instead of release/2.0 while it was being read: "
            "reading it again") in capsys.readouterr().out


def test_action_writes_nothing_when_the_pull_request_keeps_changing_while_it_is_read(scenario, capsys):
    """Changed each time it was read. That is for the run the last change
    started; this one writes nothing rather than score anything but the head of
    the moment."""
    pushes = itertools.count(1)
    scenario.on_files = lambda: scenario.pull.update(head_sha=f"{next(pushes):040x}")
    assert action.main() == 0
    assert _no_writes(scenario) == [] and scenario.comments == []
    assert _pull_reads(scenario) == 1 + 3
    assert (f"PR #{NUMBER}: its head or its base changed 2 times while it was being read; nothing written. "
            "The run started by the last of these changes recommends") in capsys.readouterr().out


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
