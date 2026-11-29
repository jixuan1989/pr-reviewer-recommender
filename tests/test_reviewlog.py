# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the GitHub-side signals and for what the comment says about
review requests — plain Python, no gh and no network."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from fake_github import merged_pr

from reviewer_recommender import action, reviewlog
from reviewer_recommender.config import Config, UNASSIGNED
from reviewer_recommender.history import AuthorHistory, ModuleSignal
from reviewer_recommender.reviewlog import (
    GhError,
    IdentityIndex,
    decayed_counts,
    merge_identities,
    review_events,
    reviewers_of,
    unresolved_authors,
)
from reviewer_recommender.score import Candidate

CFG = Config()


def _at(day: int) -> dt.datetime:
    return reviewlog.parse_time(f"2026-05-{day:02d}T00:00:00Z")


class _TwoModules:
    """path -> module, for files under java/a or java/b; anything else is (root)."""

    def of(self, path: str) -> str:
        return "/".join(path.split("/")[:2]) if "/" in path else "(root)"


# ---------- who counts as a reviewer ----------

def test_reviewers_of_counts_other_humans_only():
    pr = merged_pr(1, "2026-05-01T00:00:00Z", "Alice", ["java/a/X.java"], [
        ("alice", "COMMENTED", "2026-05-02T00:00:00Z"),        # the author replying inline
        ("Bob", "APPROVED", "2026-05-02T00:00:00Z"),
        ("bob", "CHANGES_REQUESTED", "2026-05-03T00:00:00Z"),  # same person, once, lowercase
        ("codecov-commenter", "COMMENTED", "2026-05-02T00:00:00Z"),
        ("carol", "PENDING", "2026-05-02T00:00:00Z"),          # not submitted yet
    ])
    pr["reviews"]["nodes"].append({"author": None, "state": "APPROVED",   # deleted account
                                   "submittedAt": "2026-05-02T00:00:00Z"})
    assert reviewers_of(pr, CFG) == {"bob"}


def test_accounts_github_labels_as_bots_never_review():
    """`github-advanced-security` posts code-scanning remarks as reviews. Its
    name gives no hint; GitHub types the account as a Bot."""
    scanner = {"author": {"login": "github-advanced-security", "__typename": "Bot"},
               "state": "COMMENTED", "submittedAt": "2026-05-02T00:00:00Z"}
    pr = merged_pr(1, "2026-05-01T00:00:00Z", "alice", ["java/a/X.java"], [])
    pr["reviews"]["nodes"].append(scanner)
    assert reviewers_of(pr, CFG) == set()
    assert review_events([pr], _TwoModules(), CFG, _at(5)) == []
    # a person is whatever their handle looks like, when GitHub says "User"
    person = merged_pr(2, "2026-05-01T00:00:00Z", "alice", ["java/a/X.java"],
                       [("bob", "APPROVED", "2026-05-02T00:00:00Z")])
    person["reviews"]["nodes"][0]["author"]["__typename"] = "User"
    assert reviewers_of(person, CFG) == {"bob"}


def test_review_signals_use_only_what_existed_at_the_time():
    pr = merged_pr(1, "2026-05-01T00:00:00Z", "alice",
                   ["java/a/X.java", "java/b/Y.java", "README.md"],
                   [("alice", "APPROVED", "2026-05-02T00:00:00Z"),   # self-review: no signal
                    ("bob", "APPROVED", "2026-05-02T00:00:00Z"),
                    ("carol", "APPROVED", "2026-05-20T00:00:00Z")])
    later = merged_pr(2, "2026-05-10T00:00:00Z", "dave", ["java/a/Z.java"],
                      [("bob", "APPROVED", "2026-05-02T00:00:00Z")])
    mmap = _TwoModules()

    assert review_events([pr, later], mmap, CFG, _at(5)) == [
        ("bob", "java/a", _at(2)), ("bob", "java/b", _at(2)),   # README.md is (root): not scored
    ]
    assert review_events([pr, later], mmap, CFG, _at(10)) == [
        ("bob", "java/a", _at(2)), ("bob", "java/b", _at(2)),   # PR 2 created at the reference time
    ]
    assert review_events([pr, later], mmap, CFG, _at(12)) == [
        ("bob", "java/a", _at(2)), ("bob", "java/b", _at(2)), ("bob", "java/a", _at(2)),
    ]                                                        # carol's review was submitted later
    assert review_events([pr, later], mmap, CFG, _at(25)) == [
        ("bob", "java/a", _at(2)), ("bob", "java/b", _at(2)),
        ("carol", "java/a", _at(20)), ("carol", "java/b", _at(20)),   # one review, both modules
        ("bob", "java/a", _at(2)),
    ]


def test_decayed_counts_sums_the_weights():
    events = [("bob", "java/a", _at(2)), ("bob", "java/a", _at(3))]
    assert decayed_counts(events, CFG, _at(10)) == {
        ("bob", "java/a"): (2, pytest.approx(CFG.decay(_at(2), _at(10)) + CFG.decay(_at(3), _at(10))))
    }


# ---------- what the API says of this pull request's reviews, and of the open ones ----------

def test_submitted_reviewers_counts_a_review_once_given_however_it_ended(monkeypatch):
    """A dismissed review counts: the reviewer has seen the pull request and
    was told of it, and asking them is asking twice. One still being written
    does not: nothing was said yet. A review of an account that is gone is
    nobody's: its user is null. Logins come back lowercase, as they are
    compared everywhere. The list is read page by page, as it is listed — no
    field arguments, which would keep gh from making a GET of it."""
    rows = [_review("APPROVED", {"login": "Alice"}), _review("DISMISSED", {"login": "BobHu"}),
            _review("PENDING", {"login": "carol"}), _review("COMMENTED", None),
            _review("CHANGES_REQUESTED", {"login": ""})]
    asked = []

    def api(args):
        asked.append(args)
        return rows

    monkeypatch.setattr(reviewlog, "gh_json_values", api)
    assert reviewlog.submitted_reviewers("o", "n", 7) == {"alice", "bobhu"}
    assert asked == [["api", "--paginate", "repos/o/n/pulls/7/reviews",
                      "--jq", 'if type != "array" then error("not a list of reviews") else .[] | '
                              '{state, has_user: has("user"), user: (.user | if type == "object" then {login} '
                              'else . end)} end']]


def _review(state, user, has_user=True) -> dict:
    """A review as the reading of the reviews projects it."""
    return {"state": state, "has_user": has_user, "user": user}


@pytest.mark.parametrize("row", [
    {"has_user": True, "user": {"login": "alice"}},       # no state
    _review(None, {"login": "alice"}),
    _review("SOMETHING_ELSE", {"login": "alice"}),        # a state the API does not document
    _review("APPROVED", {"login": 7}),
    _review("APPROVED", None, has_user=False),            # no user at all
    _review("APPROVED", {"login": None}),                 # a user without a login
    _review("APPROVED", "alice"),                         # a user that is not an object
    "alice",
])
def test_submitted_reviewers_fails_on_a_review_in_another_shape(monkeypatch, row):
    """Passed over, a review in another shape would be one not given, and its
    reviewer — off the list of requested reviewers for having given it — would
    be asked again."""
    monkeypatch.setattr(reviewlog, "gh_json_values", lambda args: [_review("APPROVED", {"login": "bob"}), row])
    with pytest.raises(reviewlog.GhError, match="not as the API lists one"):
        reviewlog.submitted_reviewers("o", "n", 7)


def test_pending_reviews_count_what_the_open_pull_requests_wait_for_over_all_pages(monkeypatch):
    """Every open pull request but the one this runs for — its own requests
    would count against the people just asked on it — and every page of them:
    a repository with more open pull requests than fit on a page has its busiest
    reviewers on the later ones. Logins are counted lowercase, as everywhere."""
    pages = {
        1: [{"number": 1, "requested_reviewers": [{"login": "Alice"}, {"login": "BobHu"}]},
            {"number": 7, "requested_reviewers": [{"login": "Alice"}]},         # the one this runs for
            {"number": 2, "requested_reviewers": []}, {"number": 3},            # none: two ways of saying it
            *[{"number": 100 + i, "requested_reviewers": [{"login": "carol"}]} for i in range(96)]],
        2: [{"number": 501, "requested_reviewers": [{"login": "alice"}]},
            {"number": 502, "requested_reviewers": [{"login": "Eve"}]}],
    }
    read = []

    def api(args):
        read.append(args)
        return pages[int(args[-1].rsplit("page=", 1)[1])]

    monkeypatch.setattr(reviewlog, "gh_json", api)
    assert reviewlog.fetch_pending_reviews("o", "n", skip=7) == {"alice": 2, "bobhu": 1, "carol": 96, "eve": 1}
    assert len(pages[1]) == 100 and read == [
        ["api", f"repos/o/n/pulls?state=open&per_page=100&page={page}"] for page in (1, 2)]


def test_pending_reviews_stop_at_ten_pages(monkeypatch):
    """Ten pages of 100 are read and no more: a repository with more open pull
    requests than that is counted on its first thousand."""
    asked = []

    def api(args):
        asked.append(args)
        return [{"number": len(asked), "requested_reviewers": [{"login": "alice"}]}] * 100

    monkeypatch.setattr(reviewlog, "gh_json", api)
    assert reviewlog.fetch_pending_reviews("o", "n") == {"alice": 1000}
    assert len(asked) == 10


# ---------- identity: git author -> GitHub login ----------

def test_identity_is_resolved_by_email_and_never_by_name():
    idx = IdentityIndex(email_to_login={"alice@x": "alice"}, login_case={"alice": "Alice"})
    assert idx.resolve("Alice <alice@x>") == "alice"
    assert idx.resolve("A. Smith <ALICE@X>") == "alice"   # the address is what GitHub links
    assert idx.resolve("alice <other@x>") is None         # a name that happens to be a login
    assert idx.resolve("alice") is None                   # no address at all
    assert idx.display("alice") == "Alice" and idx.display("bob") == "bob"


def _history(commits: dict[str, int], last: dt.datetime | None = None) -> AuthorHistory:
    """module -> commit count (the decayed weight is made half the count)."""
    h = AuthorHistory(total_commits=sum(commits.values()), last_active=last)
    for m, n in commits.items():
        h.modules[m] = ModuleSignal(commits=n, weight=0.5 * n, last=last)
    return h


def test_history_is_keyed_by_login_and_unlinked_authors_are_dropped():
    history = {
        "Alice <alice@x>": _history({"java/a": 3}, _at(2)),
        "A. Smith <ALICE@X>": _history({"java/a": 2, "java/b": 2}, _at(9)),
        "alice <other@x>": _history({"java/a": 9}),      # same name, another account
        "Ghost <ghost@x>": _history({"java/a": 5}),      # no GitHub account
        "dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>": _history({}, _at(9)),
    }
    idx = IdentityIndex(email_to_login={"alice@x": "alice", "other@x": "someone"})
    merged = merge_identities(history, idx)
    assert set(merged) == {"alice", "someone"}
    assert merged["alice"].total_commits == 7
    assert merged["alice"].modules["java/a"].commits == 5
    assert merged["alice"].modules["java/a"].weight == pytest.approx(2.5)
    assert merged["alice"].modules["java/b"].commits == 2
    assert merged["someone"].modules["java/a"].commits == 9 and "java/b" not in merged["someone"].modules
    assert merged["alice"].last_active == _at(9)
    assert unresolved_authors(history, idx) == ["Ghost <ghost@x>"]   # the bot is not "unlinked"


# ---------- gh failures ----------

@pytest.mark.parametrize("stderr, status, retryable", [
    ("gh: Server Error (HTTP 500)\n", 500, True),
    ("gh: Request Timeout (HTTP 408)\n", 408, True),
    ("gh: API rate limit exceeded (HTTP 403)\n", 403, True),
    ("gh: Too many requests (HTTP 429)\n", 429, True),
    ('gh: Get "http://x/y": dial tcp 127.0.0.1:1: connect: connection refused\n', None, True),
    ("gh: Resource not accessible by integration (HTTP 403)\n", 403, False),
    ("gh: Not Found (HTTP 404)\n", 404, False),
    ('gh: {"message":"Validation Failed"} (HTTP 422)\n', 422, False),
    ("unknown flag: --nope\n", None, False),
    ("Usage:\n  gh api <endpoint>\n", None, False),
])
def test_which_failures_are_worth_retrying(stderr, status, retryable):
    assert reviewlog._http_status(stderr) == status
    assert reviewlog._retryable(stderr, status) is retryable


def test_gh_output_must_be_json(monkeypatch):
    import subprocess

    monkeypatch.setattr(reviewlog.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="not json", stderr=""))
    with pytest.raises(GhError) as info:
        reviewlog.gh_json(["api", "user"])
    assert "non-JSON" in str(info.value)
    assert reviewlog._json_values('{"id": 1}\n{"id": 2}\n[3]\n', []) == [{"id": 1}, {"id": 2}, [3]]


def test_a_missing_gh_binary_is_an_error_not_a_traceback(monkeypatch):
    monkeypatch.setenv("GH_BIN", "/nonexistent/gh")
    with pytest.raises(GhError) as info:
        reviewlog.gh_api(["api", "user"])
    assert "not found" in str(info.value)


def test_hint_names_the_fix_for_a_read_only_token():
    hint = lambda stderr, status: action._hint(GhError([], stderr, status))  # noqa: E731
    assert "pull_request_target" in hint("gh: Resource not accessible by integration (HTTP 403)", 403)
    limited = hint("gh: API rate limit exceeded (HTTP 403)", 403)
    assert "rate limit" in limited.lower() and "pull_request_target" not in limited
    assert hint("gh: Not Found (HTTP 404)", 404)
    assert hint("gh: Validation Failed (HTTP 422)", 422) == ""


def test_env_flags_accept_the_usual_spellings(monkeypatch):
    for raw, value in (("TRUE", True), ("1", True), ("yes", True), ("False", False), ("0", False), ("no", False)):
        monkeypatch.setenv("FLAG", raw)
        assert action._env_flag("FLAG") is value
    monkeypatch.delenv("FLAG")
    assert action._env_flag("FLAG", default=True) is True
    monkeypatch.setenv("FLAG", "on")
    with pytest.raises(ValueError):
        action._env_flag("FLAG")


# ---------- what the comment says ----------

def _outcome(enabled=True, dry_run=False, requested=(), already=(), reviewed=(), asked_before=(), capped=(),
             failed=(), unconfirmed=(), budget=3, record=None, held=""):
    """`record` is whose places the comment will say are taken, this run done;
    `requested` and `unconfirmed` when left out."""
    return action.Requests(
        enabled, dry_run, requested=list(requested), already=list(already), reviewed=list(reviewed),
        asked_before=list(asked_before), capped=list(capped), failed=list(failed),
        unconfirmed=list(unconfirmed), budget=budget, held=held,
        record=(list(requested) + [login for login, _ in unconfirmed]) if record is None else list(record),
        unresolved=[login for login, _ in unconfirmed])


def test_comment_reports_review_requests_as_they_happened():
    foot = lambda outcome: action._footer(outcome, str)  # noqa: E731
    assert foot(_outcome(requested=["alice", "bob"])) == ["Reviews requested from @alice and @bob."]
    assert foot(_outcome(requested=["alice"], already=["bob"])) == [
        "Reviews requested from @alice. Already requested: @bob."]
    refused = "Reviews may only be requested from collaborators. (HTTP 422)"
    assert foot(_outcome(requested=["alice"], failed=[("bob", refused)])) == [
        f"Reviews requested from @alice. Could not request a review from @bob ({refused}); "
        "add @bob in the Reviewers box."]
    assert foot(_outcome(failed=[("bob", "x (HTTP 403)"), ("carol", "y (HTTP 403)")])) == [
        "Could not request a review from @bob (x (HTTP 403)); add @bob in the Reviewers box. "
        "Could not request a review from @carol (y (HTTP 403)); add @carol in the Reviewers box."]
    assert foot(_outcome(failed=[("bob", refused), ("carol", refused)])) == [   # one reason: said once
        f"Could not request a review from @bob and @carol ({refused}); "
        "add @bob and @carol in the Reviewers box."]
    # asked for, and not known whether it landed: neither claimed as asked nor called a failure
    assert foot(_outcome(requested=["alice"], unconfirmed=[("bob", "HTTP 502")], capped=["carol"], budget=2)) == [
        "Reviews requested from @alice. Not asked, as this action asks at most 2 reviewers per pull request: @carol. "
        "It is not known whether the review request for @bob reached GitHub (HTTP 502); add @bob in the Reviewers box."]
    assert foot(_outcome(unconfirmed=[("bob", "HTTP 502"), ("carol", "HTTP 502")])) == [
        "It is not known whether the review request for @bob and @carol reached GitHub (HTTP 502); "
        "add @bob and @carol in the Reviewers box."]
    # who was passed over, and why — in the order of the table
    assert foot(_outcome(requested=["carol"], reviewed=["alice", "bob"])) == [
        "Reviews requested from @carol. Already reviewed: @alice and @bob."]
    assert foot(_outcome(already=["alice"], asked_before=["bob"], capped=["carol"], budget=2)) == [
        "Already requested: @alice. Asked before on this pull request, and not asked again: @bob. "
        "Not asked, as this action asks at most 2 reviewers per pull request: @carol."]
    assert foot(_outcome(enabled=False, requested=["alice"])) == [
        "No review was requested (`request-reviewers: false`)."]
    # A run that asks nobody for a reason of its own says that, and nothing of
    # who was passed over: nobody was up to be asked.
    held = ("No review was requested on this run: the reviewers above were chosen for `main`, and the pull request "
            "targets `release/2.0` (see the note above). Add them in the Reviewers box if they fit the change.")
    assert foot(_outcome(enabled=False, already=["alice"], capped=["bob"], budget=2, held=held)) == [held]
    assert foot(_outcome(dry_run=True, requested=["alice", "bob"], already=["carol"])) == [
        "Would request reviews from @alice and @bob. Already requested: @carol."]
    assert foot(_outcome(dry_run=True)) == []


def test_comment_ends_with_a_record_of_whom_this_action_asked():
    """Its last line is an HTML comment, which GitHub does not show: whom this
    action asked on the pull request, before this run and on it, and for whom
    that is not known to have landed, set apart after `; unconfirmed:`. The
    next run reads it there, as no API keeps it: a review request leaves the
    pull request when the review comes in."""
    body = action._render([_candidate("alice", 9.0)], ["java/a"], CFG,
                          _outcome(requested=["alice"], record=["bob", "alice"]))
    assert body.endswith("</details>\n\n<!-- pr-reviewer-recommender requested: bob,alice -->")
    assert action._recorded(body) == action.Record(requested=("bob", "alice"))
    assert action._render([_candidate("alice", 9.0)], ["java/a"], CFG, _outcome(enabled=False)).endswith(
        "</details>\n\n<!-- pr-reviewer-recommender requested: -->")
    unconfirmed = _outcome(requested=["bob"], unconfirmed=[("alice", "HTTP 502")])
    body = action._render([_candidate("alice", 9.0), _candidate("bob", 8.0)], ["java/a"], CFG, unconfirmed)
    assert body.endswith("</details>\n\n<!-- pr-reviewer-recommender requested: bob; unconfirmed: alice -->")
    assert action._recorded(body) == action.Record(requested=("bob",), unconfirmed=("alice",))
    only = action._render([_candidate("alice", 9.0)], ["java/a"], CFG, _outcome(unconfirmed=[("alice", "x")]))
    assert only.endswith("<!-- pr-reviewer-recommender requested:; unconfirmed: alice -->")
    assert action._recorded(only) == action.Record(unconfirmed=("alice",))


def test_the_record_is_read_from_the_last_line_and_nowhere_else():
    read = action._recorded
    head, apart, tail = "<!-- pr-reviewer-recommender requested:", "; unconfirmed:", "-->"
    assert read(f"x\n{head} {tail}") == action.Record()
    assert read(f"x\n{head} alice,bob-hu_1 {tail}") == action.Record(requested=("alice", "bob-hu_1"))
    assert read(f"x\n{head} Alice,BOB {tail}\r\n") == action.Record(requested=("alice", "bob"))   # as stored, or trimmed
    assert read(f"{head} alice{apart} Bob {tail}") == action.Record(requested=("alice",), unconfirmed=("bob",))
    assert read(f"{head}{apart} bob {tail}") == action.Record(unconfirmed=("bob",))
    for not_a_record in (f"x\n{head} alice {tail}\nsaid by hand after it",   # no longer the last line
                         f"{head} alice,bob, {tail}",                       # not a list of logins
                         f"{head} alice bob {tail}",
                         f"{head} alice {tail} and more",
                         f"{head} @alice {tail}",
                         f"{head} alice{apart} {tail}",                      # said to be apart, and nobody is
                         f"{head} alice{apart} bob, {tail}",                 # not a list of logins after it
                         f"{head} alice{apart} @bob {tail}",
                         f"{head} alice{apart} bob {apart} carol {tail}",    # apart twice
                         f"{head} alice{apart} not a login {tail}",          # changed by hand
                         f"{head} alice ; unconfirmed: bob {tail}",         # the word apart is not theirs
                         "<!-- some other workflow's line -->",
                         "<!-- pr-reviewer-recommender requested: alice --x>",
                         "", None):
        assert read(not_a_record) is None


def test_comment_names_the_run_that_wrote_it_on_the_line_before_the_record():
    """Written by a job of GitHub Actions, the comment names the run and its
    attempt on the line before the record, an HTML comment as well; so does
    the comment of a run that stopped. Where the run is not known, no such
    line is written."""
    outcome = _outcome(requested=["alice"], record=["alice"])
    named = "\n<!-- pr-reviewer-recommender run: 12345678901.2 -->\n<!-- pr-reviewer-recommender requested: alice -->"
    body = action._render([_candidate("alice", 9.0)], ["java/a"], CFG, outcome, run="12345678901.2")
    assert body.endswith("</details>\n" + named)
    assert action._recorded(body) == action.Record(requested=("alice",))
    assert action._run_of(body) == "12345678901.2"
    stopped = action._render_stopped(outcome, None, "was closed", "12345678901.2")
    assert stopped.endswith("from `alice`.\n" + named) and action._run_of(stopped) == "12345678901.2"
    assert action._render_stopped(outcome, None, "was closed").endswith(
        "from `alice`.\n\n<!-- pr-reviewer-recommender requested: alice -->")


def test_the_run_is_read_from_the_line_before_the_record_and_nowhere_else():
    run_of = action._run_of
    named, record = "<!-- pr-reviewer-recommender run: 123.1 -->", "<!-- pr-reviewer-recommender requested: -->"
    assert run_of(f"x\n{named}\n{record}") == "123.1"
    assert run_of(f"x\r\n{named}\r\n{record}\r\n") == "123.1"                  # as stored, or trimmed
    for not_named in (f"x\n{record}",                                           # none
                      f"{named}\nx\n{record}",                                  # not the line before the record
                      f"x\n{named} \n{record}",
                      f"x\n {named}\n{record}",
                      "x\n<!-- pr-reviewer-recommender run: 123 -->\n" + record,         # no attempt
                      "x\n<!-- pr-reviewer-recommender run: 123.1.2 -->\n" + record,
                      "x\n<!-- pr-reviewer-recommender run: 12a.1 -->\n" + record,
                      "x\n<!-- pr-reviewer-recommender run:  123.1 -->\n" + record,
                      "x\n<!-- pr-reviewer-recommender run: 123.1-->\n" + record):
        assert run_of(not_named) is None, not_named


@pytest.mark.parametrize("identifier, attempt, run", [
    pytest.param("12345678901", "2", "12345678901.2", id="both"),
    pytest.param(" 12345678901\n", "1 ", "12345678901.1", id="trimmed"),
    pytest.param("12345678901", None, None, id="no-attempt"),
    pytest.param(None, "1", None, id="no-run"),
    pytest.param("", "1", None, id="an-empty-run"),
    pytest.param("12a", "1", None, id="not-a-number"),
    pytest.param("1.2", "3", None, id="a-point-in-it"),
    pytest.param("12", "\u0661", None, id="a-digit-of-another-script"),
])
def test_the_run_is_the_one_github_sets_in_the_job(monkeypatch, identifier, attempt, run):
    """What `GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT` say, where both are
    numbers in ASCII digits; else none."""
    for var, value in (("GITHUB_RUN_ID", identifier), ("GITHUB_RUN_ATTEMPT", attempt)):
        if value is None:
            monkeypatch.delenv(var, raising=False)
        else:
            monkeypatch.setenv(var, value)
    assert action._this_run() == run


def test_reason_keeps_the_first_sentence_and_the_status():
    reason = lambda stderr, status=None: action._reason(GhError([], stderr, status))  # noqa: E731
    github = ("gh: Reviews may only be requested from collaborators. One or more of the users "
              "or teams you specified is not a collaborator  (HTTP 422)\n")
    assert reason(github, 422) == "Reviews may only be requested from collaborators. (HTTP 422)"
    assert reason('gh: For \'properties/reviewers\', "a,b" is not an array. (HTTP 422)\n') == \
        'For \'properties/reviewers\', "a,b" is not an array. (HTTP 422)'
    assert reason("gh: Resource not accessible by integration (HTTP 403)\n") == \
        "Resource not accessible by integration (HTTP 403)"
    long = "gh: " + "x" * 300 + "\n"                  # no sentence to cut at: capped, marked as cut
    assert len(reason(long)) == 121 and reason(long).endswith("…")
    assert reason("", 503) == "HTTP 503" and reason("") == "gh failed"


def _candidate(login: str, score: float, evidence: int = 10) -> Candidate:
    c = Candidate(name=login, score=score)
    c.module_detail = {"java/a": (evidence, float(evidence), 0, 0.0)}
    return c


def test_comment_table_shows_logins_the_way_github_does():
    ident = IdentityIndex(email_to_login={"bob@x": "bobhu"}, login_case={"bobhu": "BobHu"})
    body = action._render([_candidate("bobhu", 9.0), _candidate("alice", 8.0)], ["java/a"], CFG,
                          _outcome(requested=["bobhu", "alice"]), ident)
    assert body.splitlines()[0] == action.MARKER
    assert "| @BobHu | 9.0 | `java/a` 10 commits |" in body
    assert "| @alice | 8.0 | `java/a` 10 commits |" in body
    assert "Reviews requested from @BobHu and @alice." in body
    assert "Low confidence" not in body
    assert body.index("Reviews requested from") < body.index("<details>")   # the status is not folded away


def test_comment_warns_when_the_evidence_is_thin():
    body = action._render([_candidate("alice", 1.0, evidence=4)], ["java/a"], CFG,
                          _outcome(requested=["alice"]))
    assert "Low confidence" in body and "only 4 commits" in body


def test_comment_counts_say_commit_and_review_when_there_is_one():
    c = Candidate(name="alice", score=3.0)
    c.module_detail = {"java/a": (1, 1.0, 0, 0.0), "java/b": (0, 0.0, 1, 0.5)}
    assert action._why(c) == "`java/a` 1 commit · `java/b` 1 review"
    c.module_detail = {"java/a": (2, 1.0, 3, 0.5)}
    assert action._why(c) == "`java/a` 2 commits, 3 reviews"


def test_comment_names_the_three_bonuses_and_the_workload():
    c = Candidate(name="alice", score=3.0, coupling=0.5, pending=1,
                  seams=["java/a↔java/c", "java/a↔java/d", "java/b↔java/e"])
    c.module_detail = {"java/a": (2, 1.0, 3, 0.5)}
    assert action._why(c) == (
        "`java/a` 2 commits, 3 reviews · **history in every touched module**"
        " · on both sides of `java/a↔java/c` and `java/a↔java/d` · 1 review pending")   # two seams at most
    c = Candidate(name="bob", score=2.0)
    assert action._why(c) == "-"                  # (root) only: nothing to show


def test_comment_for_a_root_only_pull_request():
    """`(root)` is left out of the evidence count, so a PR outside every module
    is always low-confidence. The warning must not talk of 'only 0 commits'."""
    top = Candidate(name="alice", score=3.0)
    top.module_detail = {"(root)": (30, 15.0, 0, 0.0)}     # the only kind of evidence here
    assert top.evidence_count == 0
    body = action._render([top], [UNASSIGNED], CFG, _outcome(requested=["alice"]))
    assert body.splitlines()[2] == ("This PR touches no module: its files are outside "
                                    "every module found in the repository.")
    assert "Low confidence" in body and "touches no module, so there is no module history" in body
    assert "only 0" not in body


def test_comment_lists_the_modules_with_a_comma_and_a_final_and():
    line = action._modules_line   # (root) is filtered out before the line is built
    assert line(["java/a"]) == "This PR touches `java/a`."
    assert line(["java/a", "java/b", "java/c"]) == "This PR touches `java/a`, `java/b` and `java/c`."
    assert action._join(["x"]) == "x"


def test_readme_shows_what_the_action_renders():
    """The sample comment in the README is what the code writes for two made-up
    candidates, not something typed by hand and later out of date."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("### What the comment looks like", 1)[1]
    sample = section.split("```markdown\n", 1)[1].split("```", 1)[0].rstrip("\n")
    top = Candidate(name="alice", score=15.8, coupling=0.5)
    top.module_detail = {"java/tsfile": (12, 6.0, 4, 2.0), "java/common": (6, 3.0, 0, 0.0)}
    second = Candidate(name="bob", score=7.4, coupling=0.5)
    second.module_detail = {"java/tsfile": (16, 8.0, 0, 0.0), "java/common": (1, 0.5, 0, 0.0)}
    assert sample == action._render([top, second], ["java/common", "java/tsfile"], CFG,
                                    _outcome(enabled=False), run="12345678901.1")
