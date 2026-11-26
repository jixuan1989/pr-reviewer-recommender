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
        # under the title an earlier version used: a record at its end does not make it this action's
        {"id": 8, "user": author, "body": action.OLD_MARKERS[0] + "\n旧内容\n\n" + record("dave")},
    ]
    ours = action._our_comments(OWNER, NAME, NUMBER)
    assert [(c.id, c.requested) for c in ours] == [(2, ("alice", "bobhu"))]   # the 123rd comment; oldest first
    assert ours[0].body.startswith(MARKER)
    out = capsys.readouterr().out
    for said in (5, 6, 7, 8):   # the token's, but not known to be this action's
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


def test_our_comments_fails_rather_than_reads_the_same_page_over_and_over(monkeypatch):
    """A page that says there is a next one and does not say where it starts.
    Asked again from nowhere, the API would answer this same page."""
    asked = []

    def a_page(args):
        asked.append(args)
        assert len(asked) < 3, "the same page was asked for a third time"   # a loop, not an answer

        return {"data": {"repository": {"pullRequest": {"comments": {
            "pageInfo": {"hasNextPage": True, "endCursor": ""}, "nodes": []}}}}}

    monkeypatch.setattr(action, "gh_json", a_page)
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


@pytest.mark.parametrize("top_n, asked", [(3, ORDER), (4, ORDER + ["frank"])])
def test_action_lets_nobody_take_the_place_of_a_reviewer_who_was_refused(scenario, monkeypatch, top_n, asked):
    """The next in the ranking is not asked in the place of one GitHub refused,
    and is not named either: the recommendations were made before. The one
    refused takes no place in the record, so a later run has a place to give,
    to whoever ranks high enough then. With `top-n` 4 the fourth is asked for
    his own sake: he is a candidate, only not among the three."""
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
    the person would not be found and asked again."""
    scenario.drop_answer = "requested_reviewers"
    scenario.requested_as = {"alice": "Alice", "bobhu": "BobHu", "carol": "Carol"}
    assert action.main() == 0
    assert [body for _, body in scenario.calls("POST", "requested_reviewers")] == \
        [{"reviewers": [login]} for login in ORDER]          # each asked once
    assert scenario.pull["requested_reviewers"] == ORDER
    assert REQUESTED in scenario.comments[0]["body"]
    assert scenario.comments[0]["body"].endswith("\n" + record("alice", "bobhu", "carol"))
    assert ("note: the answer to the review request for @alice was lost; GitHub lists them as requested"
            in capsys.readouterr().out)


def test_action_asks_again_when_a_review_request_did_not_land(scenario, monkeypatch):
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 1))   # the first try, for alice: not carried out
    assert action.main() == 0
    assert [body["reviewers"][0] for _, body in scenario.calls("POST", "requested_reviewers")] == \
        ["alice", "alice", "bobhu", "carol"]
    assert scenario.pull["requested_reviewers"] == ORDER and REQUESTED in scenario.comments[0]["body"]


def test_action_reports_a_review_request_that_never_landed(scenario, monkeypatch):
    monkeypatch.setattr(action.time, "sleep", lambda seconds: None)
    scenario.fail_queue.append(("requested_reviewers", 502, 3))
    assert action.main() == 0
    assert len(scenario.calls("POST", "requested_reviewers")) == 3 + 2   # alice three times, then the others
    assert scenario.pull["requested_reviewers"] == ["bobhu", "carol"]
    body = scenario.comments[0]["body"]
    assert "Could not request a review from @alice (injected 502 (HTTP 502)); add @alice in the Reviewers box." in body
    assert body.endswith("\n" + record("bobhu", "carol"))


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
    """The reviewers asked for are on no record once the comment that would
    have carried the record is not posted. The log names them."""
    scenario.comment_status = 403
    assert action.main() == 1
    assert ("note: reviews were requested on this run from @alice, @bobhu and @carol; they are on no record, "
            "and the next run finds them on the pull request's list of requested reviewers"
            in capsys.readouterr().err)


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
    printed = out.split("--- comment ---\n")[1].split("\n---------------")[0]
    assert printed.endswith("\n" + record("alice", "bobhu", "carol"))  # the record it would have written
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


def test_action_does_not_request_who_reviews_while_the_files_are_read(scenario):
    """BobHu was requested by hand. He submits a review while the files of the
    pull request are read, and GitHub takes him off the list of requested
    reviewers as soon as he does: the list, read again before the first write,
    no longer says he was asked. Who has reviewed is read there, after the
    files: read before them, he would be asked for the review he just gave."""
    scenario.pull["requested_reviewers"] = ["BobHu"]

    def reviews():
        if "BobHu" in scenario.pull["requested_reviewers"]:
            scenario.pull["requested_reviewers"].remove("BobHu")
            scenario.reviews = [{"user": {"login": "BobHu"}, "state": "APPROVED"}]

    scenario.on_files = reviews
    assert action.main() == 0
    assert [b["reviewers"][0] for _, b in scenario.calls("POST", "requested_reviewers")] == ["alice", "carol"]
    body = scenario.comments[0]["body"]
    assert "Already reviewed: @BobHu." in body and "Reviews requested from @alice and @carol." in body
    assert body.endswith("\n" + record("alice", "carol"))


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


def test_action_says_when_the_files_listed_are_fewer_than_github_counts(scenario, capsys):
    """GitHub counts the changed files on the pull request, and the files come
    from a list of their own. Where the two disagree the recommendation was made
    on less than the whole diff, and the log says so: quietly, it would look
    like the diff was that small."""
    scenario.pull_files = scenario.pull_files[:149]
    assert action.main() == 0
    assert "note: GitHub lists 150 changed files; the API returned 149" in capsys.readouterr().out
    scenario.pull_files = scenario.pull_files + ["README.md"]        # as many as GitHub counts: nothing to say
    assert action.main() == 0
    out = capsys.readouterr().out
    assert "changed files;" not in out and "updated recommendation comment" in out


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


def test_action_recommends_once_the_pull_request_stops_changing_while_it_is_read(scenario, monkeypatch, capsys):
    """A new head under each of the first four readings, and then the same one:
    the files of that one are scored, and that is what is written. Four changes
    are the most the action takes; the fifth reading is its last."""
    reads = []
    real = action._pr_info

    def pr_info(*args):
        info = real(*args)
        reads.append(info["head"])
        return info

    monkeypatch.setattr(action, "_pr_info", pr_info)

    def push():                 # while the files of each of the first four readings are read
        if len(reads) <= 4:
            scenario.pull["head_sha"] = "abcd"[len(reads) - 1] * 40

    scenario.on_files = push
    assert action.main() == 0
    assert len(scenario.comments) == 1 and len(scenario.calls("POST", "requested_reviewers")) == 3
    assert _pull_reads(scenario) == 1 + 5                        # once at the start, once after each reading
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
    assert ("error: PR #7: its head or its base changed 4 times while it was being read; "
            "nothing was written, and no run is sure to come for the last change") in err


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
