# SPDX-License-Identifier: Apache-2.0
"""GitHub Action entrypoint: recommend reviewers for one pull request.

Environment (set by the composite action, see action.yml):
  GITHUB_REPOSITORY   owner/name of the base repository
  PR_NUMBER           number of the pull request
  EVENT_PR_NUMBER     the pull request of the event, where the event has one: has to be PR_NUMBER
  GITHUB_TOKEN        token with pull-requests: write
  BASE_REF            the branch whose commit is on disk
  TOP_N, WINDOW_DAYS  optional overrides
  REQUEST_REVIEWERS   "false" -> comment only (default: also request reviewers)
  DRY_RUN             "true"  -> print everything, write nothing

The pull request is looked up through the API by its number, so the action
fits any trigger whose workflow can pass one (`pull_request_target` takes it
from the event, `workflow_run` finds it first). Only the base side is read from
disk (the PR's base commit on `pull_request_target`, the default branch on
`workflow_run`) and pull request data is treated as data, so code from the PR
is never run. Drafts are left alone: they get their recommendation when they
are marked ready for review.

When the branch on disk is not the one the PR targets — a PR against a release
branch, under `workflow_run` — the comment says so: the modules and the history
are then those of the branch on disk. Not so under `pull_request` and
`pull_request_target`, where that commit is the base commit as the event had
it: a PR that targets another branch by the time the action runs was made to
since — while the run waited, or before a re-run — and the reviewers are
chosen for a diff it no longer has. The comment is posted all the same and
says which branch was read, but no review is requested on such a run: a
request cannot be taken back, and it holds a place.

The pull request is read as it is when the action runs, not as it was when the
run started: one whose job waited behind another finds it closed, and leaves
it alone. Each reading is one request, which answers for the pull request and
for where the branch it targets is at: asked in two requests, the pull request
would have the time between them to change behind a reading that is none the
wiser. (That much one request saves; GitHub does not say that the fields of
one answer are of one moment.) It is read again after each reading of its
files — and after it is known who has submitted a review on it — and that is
the last reading before the first write. Closed or a draft again by then, it
is left alone. Its files are read again when it got a new head, was made to
target another branch, or the tip of the branch it targets moved on — the
files GitHub lists are those of its diff against that branch — and the files
read last are the ones scored. The same where GitHub's list of the files falls
short of its count of them, as of either reading — empty, or not: one made
while GitHub was still working the diff out may count 0 —, short of the most
GitHub lists (FILES_LISTED): an empty list taken for a pull request without
files would end the run with nothing recommended, and a short one would
recommend for some of the files. The same when nothing came of a reading: a
pull request with no changed files, or with nobody to recommend, is left alone
only once it is known to be open still. Its files are read at most five times
over. Changed after the fifth reading, or with the list empty at the fifth,
nothing is written and the run fails: no run is sure to come for the last
change, and an empty list is no list of the files. With
a list short of the count at the fifth, the files listed are scored, and the
comment says how many of how many they are — as it does of a pull request
with more files than GitHub lists. All else that a recommendation is made of —
the commit history, the merged pull requests, the reviews waiting, and the
comments this action left on the pull request — is read once, when the pull
request is first found to have files.

Modes:
  dry-run                  print the comment and who would be requested
  request-reviewers=false  post (or update in place) the comment only
  default                  comment + one review request per recommended reviewer

Reviewers are requested *before* the comment is rendered, and the comment
reports what actually happened; it never claims a request that failed, nor
one that is not known to have landed. Each reviewer is asked once per pull
request, and no more than `top-n` are asked in all: who is on the list of the
pull request already, who has reviewed it, and who this action asked before
are passed over. Who is on the list goes by every reading of the pull
request in the run, from the one before its files were read to the last
before a request: GitHub takes a reviewer off the list when they submit a
review, so one who did in between is on the last no longer, and not among
the reviews listed before they did. Whom it asked before is read from the
action's own comment (RECORD). A request that could not be confirmed holds a place all the same,
on the RECORD as unconfirmed: it may have reached the person. So does one
asked for on a run whose answer did not confirm it, of someone who has
reviewed since: the review says they saw the pull request, not that the
request did not reach them. A later run finds them on the list of requested
reviewers or among the reviewers — and the place stays theirs — or finds
neither, and nothing is held for them; its RECORD keeps the request as
unconfirmed all the same, for a later run to settle by what it sees: a review
given after the last reading of that run would show only then.

A request takes time, and gh waits before it sends a failed one again. So
once a request was sent, before each reviewer that follows, who has submitted
a review is read again and then the pull request, the last reading before the
request; before one sent again after a wait, the pull request is read once
more; and once more before the comment, which reports on the requests. Closed,
a draft, at another head or on another branch by then, no more is requested
and the recommendation is not posted: a request cannot be taken back. A
comment that says the run stopped is posted in its place where a request of
the run holds a place: it keeps the record, without which the next run would
ask that many more. Before a request is sent again, the places seen taken by
then are counted: all taken, it is not sent again, and holds its place as one
that may have landed. The comment is not sent again either, nor written to
another comment of this action's after the one to be edited was found gone,
without the pull request read once more. Not to be read, no more is written,
and the run fails.

The comment is the action's own or it is not touched. With GITHUB_TOKEN every
workflow of a repository writes as the same account, and that account may
edit and delete anybody's comment; so a comment counts as this action's when
GitHub says the token wrote it, it starts with our title and it ends with
RECORD — and nothing else is ever edited or deleted.

A comment that cannot be posted is an error (exit 1) rather than a warning: a
run that silently posts nothing looks like a run that worked. Nor does one
job leave two: an edit that may or may not have landed is not followed by a
new comment, and a POST whose answer was lost is looked for before it is
repeated. A review request is not repeated blind either: after a failure that
leaves it open whether it landed, the list of requested reviewers is read
first; should that list not be readable — or the pull request, before the
request is sent again — the run fails before anything is claimed. A refusal
is the API's answer, and is raised at once where no try before it may have
landed. After one that may have, it settles nothing about that try: the list
is read then too, and where the request is not on it, it is one not known to
have landed, and the refusal is said in a note. When a
run fails after it asked for reviewers, the log names them and those whose
request it could not confirm, and says whether the comment that keeps the
record is known not to be up: where it is not up, the next run has only the
pull request's list of requested reviewers to go by.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, UNASSIGNED
from .deps import build_dep_graph
from .history import AuthorHistory, collect_history, head_commit, parse_time
from .modules import ModuleMap, build_module_map
from .reviewlog import (
    GhError,
    IdentityIndex,
    build_identity_index,
    fetch_merged_prs,
    fetch_pending_reviews,
    gh_api,
    gh_json,
    graphql_json,
    is_bot_account,
    is_transient,
    merge_identities,
    pr_files,
    review_signals,
    submitted_reviewers,
    unresolved_authors,
)
from .score import Candidate, recommend

MARKER = "## 🤖 Suggested reviewers"
# The title the comment carried before 2026-11-26, when it was written in
# Chinese. Such a comment carries no record (RECORD_HEAD), so it is not known
# to be this action's and is left alone.
OLD_MARKERS = ("## 🤖 Reviewer 推荐",)
HISTORY_PRS = 100   # most recent merged PRs used as the review corpus
READS = 5           # how often the files of a pull request are read at most: it can get a new head while they are read
FILES_LISTED = 3000  # the most files GitHub lists of a pull request ("a maximum of 3000 files", REST docs, 2026-11)
# The events on which a workflow checks out the base commit of the pull request as
# the event had it (action.yml and both example workflows), and on a re-run as on
# the first run: what is on disk is a commit of that branch, maybe an old one.
PR_EVENTS = ("pull_request", "pull_request_target")
# The blanks git allows in no branch name (git check-ref-format: no space, no
# control character), and all that is stripped of one. Any other is kept: git
# allows a name to end in U+00A0, say, and stripped, two branches would pass
# for one.
_BLANKS = " \t\n\r\x0b\x0c"

# The last line of the comment. GitHub does not show it. It is what tells the
# comment of this action from any other, and it keeps what no API keeps: whom
# the action requested on the pull request. A review request leaves the pull
# request when the review is submitted, and the request would be made again.
# A request that could not be confirmed is set apart after `; unconfirmed:`:
# it holds a place, and is not claimed as made. A later run that finds the
# person on the pull request's list of requested reviewers, or among its
# reviewers, counts the place as taken; one that finds neither holds nothing
# for them.
RECORD_HEAD = "<!-- pr-reviewer-recommender requested:"
RECORD_UNCONFIRMED = "; unconfirmed:"
RECORD_TAIL = " -->"
_LOGINS = r" [A-Za-z0-9_-]+(?:,[A-Za-z0-9_-]+)*"
RECORD_LINE = re.compile(re.escape(RECORD_HEAD) + f"(?:{_LOGINS})?"
                        + f"(?:{re.escape(RECORD_UNCONFIRMED)}{_LOGINS})?" + re.escape(RECORD_TAIL))
# The line before it, on a comment that a job of GitHub Actions wrote: the
# run and the attempt of that job (`GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT`, set
# in every job), which GitHub does not show either. The text of one run's
# comment can differ from one try to the next — a reading between them may
# show more of the requests — and two runs can write the same text: the run
# it names tells a try of an earlier run's comment that shows late from a
# comment that another run wrote since (`_post_stopped`).
RUN_HEAD = "<!-- pr-reviewer-recommender run: "
RUN_TAIL = " -->"
RUN_LINE = re.compile(re.escape(RUN_HEAD) + r"([0-9]+\.[0-9]+)" + re.escape(RUN_TAIL))


@dataclass
class Requests:
    """What was (or, in dry-run, would be) done about review requests."""
    enabled: bool
    dry_run: bool
    requested: list[str] = field(default_factory=list)     # asked on this run, and GitHub said so
    already: list[str] = field(default_factory=list)       # were on the PR already
    reviewed: list[str] = field(default_factory=list)      # reviewed this PR already
    asked_before: list[str] = field(default_factory=list)  # among the top of this run, and asked on an earlier run
    capped: list[str] = field(default_factory=list)        # left out: top-n places are taken in all
    failed: list[tuple[str, str]] = field(default_factory=list)   # (login, reason): the API refused
    unconfirmed: list[tuple[str, str]] = field(default_factory=list)   # (login, reason): not known whether it landed
    reviewed_unsure: list[str] = field(default_factory=list)  # among the reviewed, of a request not known to have landed
    budget: int = 0        # how many reviewers this action asks on the pull request in all
    record: list[str] = field(default_factory=list)        # whose places these are, this run done
    unresolved: list[str] = field(default_factory=list)    # those of `record` whose request is not known to have landed
    held: str = ""        # said in place of all the above: no review was requested, and why
    # (the line said of it, the exit code, what became of the pull request in
    # a few words): it changed while a review was being requested, and the run
    # stopped
    stopped: tuple[str, int, str] | None = None
    # Of the requests an earlier run could not confirm: those no reading of
    # this run has shown so far (`waiting`), and those a reading has — the
    # place is theirs, confirmed on the record of this run (`seen`). None of
    # `waiting` is in `record`: the record line has them as not confirmed
    # (`_closing`).
    waiting: list[str] = field(default_factory=list)
    seen: list[str] = field(default_factory=list)
    # Takes in what a later reading shows — who is on the list of requested
    # reviewers, who has submitted a review — as the readings of
    # `_request_reviewers` are (`_run`: before the comment is written again).
    observe: Callable[..., None] = field(default=lambda listed=(), reviewers=(): None, repr=False, compare=False)
    # Settles `waiting` once more against what this run's readings showed,
    # for requests of earlier runs that come in after them (`_carry_over`):
    # one seen on the list or among the reviewers goes on the record as made.
    recheck: Callable[[], None] = field(default=lambda: None, repr=False, compare=False)


@dataclass
class Signals:
    """What a recommendation is made of, besides the files of the pull request
    (`_read_signals`)."""
    mmap: ModuleMap
    history: dict[str, AuthorHistory]     # by login: the commits, by module, decayed
    ident: IdentityIndex
    rsig: dict[tuple[str, str], tuple[int, float]]   # (reviewer, module) -> (count, decayed weight)
    pending: dict[str, int]               # by login: the reviews waiting on them elsewhere
    dep_adj: dict[str, set[str]]          # module -> the modules joined to it by a dependency, either way round
    earlier: list[Comment]                # the comments of this action on the pull request, oldest first
    asked_before: list[str]               # whom an earlier run asked for, as far as GitHub said so
    unresolved: list[str]                 # whom an earlier run asked for, and could not confirm


def main() -> int:
    slug = os.environ.get("GITHUB_REPOSITORY", "").strip()
    raw_number = os.environ.get("PR_NUMBER", "")
    pr_number = raw_number.strip()
    # ASCII digits and no leading zero: what a pull request number looks like.
    # Not isdecimal(), which also takes other scripts' digits — the Arabic-Indic
    # zero passes a check for "0" and int() turns it into pull request 0. The
    # length also keeps int() from raising further on (it has a limit on the
    # digits it converts).
    if "/" not in slug:
        print("error: GITHUB_REPOSITORY (owner/name) must be set", file=sys.stderr)
        return 2
    if raw_number == "":
        print("error: PR_NUMBER must be set: the number of the pull request", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[1-9][0-9]{0,11}", pr_number):
        # Said here, before anything is read: a 404 further on would point at the token.
        print(f"error: PR_NUMBER must be the number of a pull request, not {raw_number!r}", file=sys.stderr)
        return 2
    # Under pull_request and pull_request_target the history on disk is that of
    # the base of the pull request of the event, whatever number is given
    # here. Another one would be scored against another's branch, and the run
    # would end as if that one had been made to target another branch since.
    of_the_event = os.environ.get("EVENT_PR_NUMBER", "").strip()
    if of_the_event and of_the_event != pr_number:
        print(f"error: PR_NUMBER is {pr_number}, and this run is of pull request {of_the_event}: the history on "
              "disk is that of the latter's base. Leave pull-request-number out, or give the event's own",
              file=sys.stderr)
        return 2
    owner, name = slug.split("/", 1)
    try:
        cfg = Config(top_n=_env_int("TOP_N", 3), window_days=_env_int("WINDOW_DAYS", 365))
        if cfg.window_days <= 0:
            raise ValueError("WINDOW_DAYS must be positive")
        dry_run = _env_flag("DRY_RUN")
        request = _env_flag("REQUEST_REVIEWERS", default=True)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    try:
        return _run(owner, name, int(pr_number), cfg, dry_run, request)
    except GhError as e:
        print(f"error: {e}", file=sys.stderr)
        if hint := _hint(e):
            print(f"hint: {hint}", file=sys.stderr)
        return 1


def _run(owner: str, name: str, pr_number: int, cfg: Config, dry_run: bool, request: bool) -> int:
    workspace = Path(os.environ.get("GITHUB_WORKSPACE") or os.getcwd()).resolve()
    pr = _pr_info(owner, name, pr_number)
    if why := _why_not(pr, owner, name, pr_number):
        print(why)
        return 0
    author = pr["author"]
    if author and is_bot_account({"login": author, "type": pr["authorType"]}, cfg):
        print(f"PR #{pr_number}: opened by a bot (@{author}), nothing to recommend")
        return 0
    ref = parse_time(pr["createdAt"])
    run = _this_run()     # named in every comment this run writes (`RUN_LINE`)

    # What the recommendation is made of, besides the files of the pull request
    # (`_read_signals`), is read once the pull request is known to have files:
    # a good many requests, and a while, spent for nothing on one that has
    # none. And once in all: a new head, another branch or another tip of it
    # has the files read again, not these.
    signals: Signals | None = None
    # Who is on the list of requested reviewers, as of every reading of the
    # pull request. GitHub takes a reviewer off that list when they submit a
    # review. One who submitted between the listing of the reviews and the last
    # reading is on neither: not among the reviewers read before they
    # submitted, and no longer on the list read after. An earlier reading has
    # them. Kept over the readings, not only the one before the last: a request
    # seen on the list at one reading and gone by the next was made — it may
    # have been taken off by hand, or the reviewer may have submitted — and
    # gone by every reading kept, its place would be given away.
    listed = set(pr["reviewers"])
    empties = 0           # readings at which GitHub's list of the files came back empty
    changes = shorts = 0  # readings the pull request changed after; at which its list of files fell short of its count
    given = 0             # GitHub's count of the files of the diff as it is, as of the readings before the last two
    for attempt in range(READS):
        files = pr_files(owner, name, pr_number)
        empties += not files
        if files and signals is None:
            signals = _read_signals(owner, name, pr_number, workspace, cfg, pr, ref)
        modules = cfg.touched_modules(signals.mmap.of(f) for f in files) if files else []
        if files:
            print(f"PR #{pr_number} by @{author or '?'}: {len(files)} files -> {', '.join(modules)}")
        cands = (recommend(modules, signals.history, signals.rsig, cfg, ref, pr_author=author or None,
                           dep_adj=signals.dep_adj, pending=signals.pending) if files else [])
        # Who has submitted a review is read here — after the files were read
        # and scored, and before the pull request is read again — and once more
        # with the next reading, should there be one. Read before the files, a
        # review submitted while they were read was missed: GitHub takes a
        # reviewer off the list of requested reviewers when they submit one, so
        # that list no longer says they were asked, and they would be asked once
        # more. Read after the pull request was read again, it could be closed,
        # or get another head, while the reviews were being listed. Not read
        # when nobody is to be asked, unless an earlier run left a request of
        # this action's unconfirmed: whether that landed is read off the
        # reviews as well.
        reviewed = (submitted_reviewers(owner, name, pr_number) if cands and (request or signals.unresolved)
                    else set())
        # The pull request as it is now, after its files were read and scored:
        # one answer, for it and for the tip of its branch.
        # The head is what was scored: a push in the meantime means reviewers
        # would be asked for files that are no longer the pull request's, and a
        # notification cannot be taken back. The run of the new head recommends.
        # It is read again when the reading came to nothing as well: the pull
        # request may have been closed in the meantime, and the new head may
        # have files that recommend somebody.
        now = _pr_info(owner, name, pr_number, known_base=pr["baseRef"])
        listed |= now["reviewers"]
        if why := _why_not(now, owner, name, pr_number):
            print(why)
            if signals is None or not signals.unresolved:
                return 0
            # A request of an earlier run that could not be confirmed, which
            # the readings so far show on the list or among the reviewers: it
            # landed. Its place stays held should it be taken off before the
            # pull request is open again — so the comment that says the run
            # stopped keeps it, as after a request (`_post_stopped`). Nobody
            # is asked; where nothing was seen, nothing is written. Where
            # this pass found nobody to recommend, who has submitted a review
            # was not read on it: it is now, for that request — read on an
            # earlier pass only, a review would be lost with the reading.
            if not cands:
                reviewed = submitted_reviewers(owner, name, pr_number)
            seen = _request_reviewers(owner, name, pr_number, [], reviewed, signals.asked_before, signals.unresolved,
                                      False, dry_run, budget=cfg.effective_top_n(), listed=listed, reading=pr)
            what = f"was {now['state']}" if now["state"] != "open" else "was made a draft again"
            return _post_stopped(owner, name, pr_number, seen, signals.ident, what, signals.earlier, 0, run=run)
        pushed = now["head"] != pr["head"]           # other files may be the pull request's now
        retargeted = now["baseRef"] != pr["baseRef"]  # against another branch: another diff
        advanced = now["baseTip"] != pr["baseTip"]    # the base branch moved: so may the merge base have
        changed = pushed or retargeted or advanced
        # GitHub's count of the changed files, as of either reading: one made
        # while GitHub was still working the diff out may say 0. Where both say
        # 0, and an earlier reading of the diff as it is — the same head, and
        # the same tip of the same branch — gave a count, that count stands: 0
        # does not undo it. A list that falls short of it — empty, or not — is
        # not the list of the pull request's files: taken for it, the run would
        # end with nothing recommended and nothing said, or recommend for some
        # of the files. It is read again, as it is after a change. A list of
        # FILES_LISTED is as long as GitHub makes one.
        counted = max(pr["changedFiles"], now["changedFiles"]) or given
        short = len(files) < min(counted, FILES_LISTED)
        changes += changed
        shorts += short
        if not changed and not short:
            break
        if attempt == READS - 1:
            if changed:
                # Not passed over with a green run: no run is sure to come for
                # the last change. The pull_request_target example does not run
                # on a push, and neither example runs when the base branch is
                # changed.
                print(f"error: PR #{pr_number}: its head or its base changed while its files were being read, at "
                      f"{changes} of {READS} readings, the last one included"
                      + (f"; at {shorts}, the list of its files fell short of GitHub's count" if shorts else "")
                      + ". Nothing was written, and no run is sure to come for the last change", file=sys.stderr)
                return 1
            if not files:
                print(f"error: PR #{pr_number}: GitHub counts {counted} changed files, and its list of them came "
                      f"back empty on {empties} of {READS} readings; nothing was written", file=sys.stderr)
                return 1
            # Some of the files, and as many as GitHub would list at the last
            # reading: the recommendation is made on those, and says so.
            break
        if pushed:
            print(f"note: PR #{pr_number} got a new head while it was being read ({pr['head'][:12]} -> "
                  f"{now['head'][:12]}): reading that one instead")
        elif retargeted:
            print(f"note: PR #{pr_number} was made to target {now['baseRef']} instead of {pr['baseRef']} "
                  "while it was being read: reading it again")
        elif advanced:
            print(f"note: PR #{pr_number}: the tip of its base branch moved while it was being read "
                  f"({pr['baseTip'][:12]} -> {now['baseTip'][:12]}): the diff may be another one now, "
                  "reading it again")
        elif files:
            print(f"note: PR #{pr_number}: GitHub counts {counted} changed files, and its list of them came back "
                  f"with {len(files)}: reading it again")
        else:
            print(f"note: PR #{pr_number}: GitHub counts {counted} changed files, and its list of them came back "
                  "empty: reading it again")
        given = 0 if changed else counted
        pr = now

    if not files:
        print(f"PR #{pr_number}: no changed files, nothing to recommend")
        return 0
    if not cands:
        print("no candidate survived filtering; nothing to post")
        return 0
    # `signals` was read at the first reading of the files that found any, and
    # there was one.
    top = cands[: cfg.effective_top_n()]
    # Fewer files than GitHub counts: as many as it lists (FILES_LISTED at
    # most), or what it listed at the last of the readings. The comment says
    # what the recommendation is made on.
    listed_of = (len(files), counted) if len(files) < counted else None
    if listed_of:
        print(f"note: PR #{pr_number}: GitHub counts {counted} changed files, and lists {len(files)}: the "
              "recommendation is made on those")

    # The branch whose commit is on disk, and the one the PR targets. They differ
    # for a PR against another branch under `workflow_run`, where the default
    # branch is the only one the workflow may check out: the modules are then
    # found in a tree that may be laid out differently.
    read = os.environ.get("BASE_REF", "").strip(_BLANKS)
    other = now["baseRef"] if read and now["baseRef"] != read else ""
    if other:
        print(f"note: the pull request targets {other} and {read} is what is on disk: "
              "the modules and the history are those of the latter")
    # Under pull_request and pull_request_target the commit on disk is that of
    # the base branch as the event had it. So where the branch on disk is not
    # the one the pull request targets now, it was made to target another
    # branch since — while the run waited, or before a re-run. It is then scored
    # against a branch it no longer targets: the people chosen are not those a
    # run on the new one would choose, a request cannot be taken back, and it
    # holds a place. So on such a run no review is requested; the comment is
    # posted, and says which branch was read. It goes by the branch the workflow
    # says is on disk (BASE_REF). Under workflow_run the other branch is the
    # usual case — only the default branch may be checked out there — and the
    # comment says so and requests all the same.
    held = ""
    if request and other and os.environ.get("GITHUB_EVENT_NAME", "").strip() in PR_EVENTS:
        held = (f"No review was requested on this run: the reviewers above were chosen for `{read}`, and the pull "
                f"request targets `{other}` (see the note above). Add them in the Reviewers box if they fit the "
                "change.")
    outcome = _request_reviewers(owner, name, pr_number, top, reviewed, signals.asked_before, signals.unresolved,
                                 request and not held, dry_run, budget=cfg.effective_top_n(), held=held,
                                 listed=listed, reading=pr)
    if outcome.stopped:
        # The pull request changed while a review was being requested. The
        # recommendation is not posted: it was made for the pull request as it
        # was. The record is, in a comment of its own (`_post_stopped`):
        # without it, the places taken on this run would be given away on the
        # next.
        why, code, what = outcome.stopped
        print(why, file=sys.stderr if code else sys.stdout)
        return _post_stopped(owner, name, pr_number, outcome, signals.ident, what, signals.earlier, code, run=run)

    def render() -> str:
        return _render(top, modules, cfg, outcome, signals.ident, read_from=(read, other) if other else None,
                       listed_of=listed_of, run=run)

    body = render()
    print(f"--- comment ---\n{body}\n---------------")
    if dry_run:
        print("dry-run: nothing was posted and no reviewer was requested")
        return 0
    texts = [body]       # the texts this run's comment was sent with, the latest last

    def check(doing: str) -> str:
        # The pull request is read again before the comment is sent again,
        # and before it is written another way after the one it was to edit
        # was found gone: each time after a while, in which it may have
        # changed. Who has submitted a review is read first while a request of
        # an earlier run is not seen, or one of this run's is not confirmed, as
        # before the comment. What the reading shows of the requests is taken
        # in — the record has what the readings of the run showed — and the
        # comment is written as it shows them from then on.
        reviewers = (submitted_reviewers(owner, name, pr_number) if outcome.waiting or outcome.unconfirmed
                     else set())
        try:
            now = _unchanged(owner, name, pr_number, pr, doing, after="the recommendation was not written")
        except _Changed as changed:
            outcome.observe(changed.listed, reviewers)      # for the record of the comment of a stopped run
            raise
        outcome.observe(now, reviewers)
        if (text := render()) != texts[-1]:
            texts.append(text)
            print(f"note: the reading of PR #{pr_number} {doing} shows more of the review requests than the "
                  f"comment did: it is written as that reading shows them\n--- comment ---\n{text}\n---------------")
        return texts[-1]

    try:
        _post_comment(owner, name, pr_number, body, signals.earlier, check=check)
    except _Changed as changed:
        print(changed.why, file=sys.stderr if changed.code else sys.stdout)
        if changed.up:
            print("note: the comment of this run is up all the same: a try before the last landed, with the text "
                  "of that try", file=sys.stderr)
        elif changed.unsure is not None:
            print("note: the comment of this run may be up all the same: the answer to the try before did not "
                  f"confirm it ({_reason(changed.unsure)})", file=sys.stderr)
        # Where it may be up, it is advice for the pull request as it was; and
        # where a request of this run holds a place, the record is to be kept.
        # So the comment that says the run stopped takes its place — over the
        # comment of this run, where it is up by then. Where no request holds a
        # place, nothing more is written.
        return _post_stopped(owner, name, pr_number, outcome, signals.ident, changed.what, signals.earlier,
                             changed.code, ours=texts, may_be_up=changed.up or changed.unsure is not None, run=run)
    except _Unsure as e:
        # The answer to a try did not confirm it, and the pull request could
        # not be read before it was to be sent again: not sent again, and the
        # comment may be up.
        print(f"error: PR #{pr_number}: the comment: {e}", file=sys.stderr)
        _name_the_asked(outcome, _MAYBE_ON_RECORD)
        return 1
    except GhError as e:
        # A comment known not to be up puts nobody on the record; one that may
        # be up may have.
        _name_the_asked(outcome, _ON_NO_RECORD if isinstance(e, _Unposted) else _MAYBE_ON_RECORD)
        raise
    return 0


def _post_stopped(owner: str, name: str, pr_number: int, outcome: Requests, ident, what: str,
                  earlier: list[Comment], code: int, ours: list[str] | tuple[str, ...] = (),
                  may_be_up: bool = False, run: str | None = None) -> int:
    """Post the comment of a run that stopped once it had requested a review
    — or, before it asked anybody, had seen a request an earlier run could
    not confirm (`_run`): no recommendation, what became of the requests,
    and the record. Without the record, the next run would not know whom
    this one asked, and would ask `budget` more. Returns `code`. Where no
    request of this run holds a place — none was sent, or each was refused
    — nothing is posted, and the earlier comments keep the record as it
    was; unless a request an earlier run could not confirm was seen on this
    run (`seen`): the record then has it as landed, and its place stays
    held should the request be taken off later.

    `earlier` are this action's comments as listed before anything was
    written; `ours` the texts of this run's recommendation, where it was sent
    and `may_be_up` — its answer did not confirm it; `run` this run
    (`_this_run`), named in the comment. The comments are listed again first.
    One listed before whose text is not what it was then, nor one of this
    run's, was written to since by another run: the run of a new head, which
    starts when the head moves, edits it in place. Written over, the
    recommendation for that head would give way to this stale one, so nothing
    is written, and the log names those asked. So for a comment new since,
    but for two kinds: one with the text of one listed before is a copy of it
    that shows late — the answer to the try that wrote it went astray, and
    the try after wrote the same — and so is one that names the run of one
    listed before (`RUN_LINE`), whatever its text: the readings between that
    run's tries may have shown more, and the text with them. Those are
    written over, as this run's own is where it is up; what their records
    hold that this run's does not is carried over first (`_carry_over`).
    """
    if outcome.dry_run or not (outcome.requested or outcome.unconfirmed or outcome.reviewed_unsure or outcome.seen):
        return code
    body = _render_stopped(outcome, ident, what, run)
    print(f"--- comment ---\n{body}\n---------------")
    # Of the record, before anything is written by this: where this run's
    # recommendation may be up, it may be there; else it is not.
    record = _MAYBE_ON_RECORD if may_be_up else _ON_NO_RECORD
    try:
        now = _our_comments(owner, name, pr_number)
    except GhError:
        _name_the_asked(outcome, record)
        raise
    before = {c.id: c.body for c in earlier}       # each comment listed before, with its text then
    runs = {c.run for c in earlier if c.run}      # the runs that wrote those listed before

    def another_run(c: Comment) -> bool:
        if c.body in ours:
            return False
        if c.id in before:
            return c.body != before[c.id]          # written to since it was listed
        return c.body not in before.values() and c.run not in runs

    if any(another_run(c) for c in now):
        print("note: a comment of this action was written by another run since this run listed them: the comment "
              "that says this run stopped is not written over it", file=sys.stderr)
        _name_the_asked(outcome, record)
        return code
    if _carry_over(outcome, [c for c in now if c.id not in before and c.body not in ours]):
        body = _render_stopped(outcome, ident, what, run)
        print("note: a comment of an earlier run that shows only now has on its record what this run's does not: "
              f"the comment that says this run stopped has it too\n--- comment ---\n{body}\n---------------")
    try:
        _post_comment(owner, name, pr_number, body, now)
    except GhError as e:
        _name_the_asked(outcome, record if isinstance(e, _Unposted) else _MAYBE_ON_RECORD)
        raise
    return code


def _carry_over(outcome: Requests, late: list[Comment]) -> bool:
    """Into the record of a run that stopped, before its comment is written
    over `late` — comments of an earlier run that show only by then, a copy
    or a try of one listed before (`_post_stopped`) — what their records hold
    that this run's does not. A request one of them has as made holds its
    place as made, though this run had it as not confirmed, or could not
    settle it: that run saw it land. One it has as not confirmed, and this
    run has nothing of, goes on the record as such, with the requests of
    earlier runs this run could not settle (`waiting`, `_closing`): a later
    run holds its place only where it sees the request or a review. Where a
    reading of this run showed it so — they were on the list, or had
    reviewed — it is made (`recheck`): this run saw it land. Whether
    anything was carried over."""
    carried = False
    for c in late:
        for login in c.record.requested:
            if login not in outcome.record:
                outcome.record.append(login)
                carried = True
            for unsettled in (outcome.unresolved, outcome.waiting):
                if login in unsettled:
                    unsettled.remove(login)
                    carried = True
        for login in c.record.unconfirmed:
            if login not in outcome.record and login not in outcome.waiting:
                outcome.waiting.append(login)
                carried = True
    outcome.recheck()
    return carried


# How a run that ends without its comment leaves those it asked — or may have
# asked — on the record, which is the last line of that comment.
_ON_NO_RECORD = "they are on no record"
_MAYBE_ON_RECORD = ("whether the comment that keeps the record was posted is not known: where it was "
                    "not, they are on no record")


def _name_the_asked(outcome: Requests, record: str) -> None:
    """For a run that fails after it asked for reviewers: the log names them,
    and names those whose request it could not confirm, and says what became of
    the record of whom this action asked — `record` is one of the two sentences
    above it."""
    at = lambda logins: _join("@" + login for login in logins)  # noqa: E731
    if outcome.requested:
        print("note: reviews were requested on this run from "
              f"{at(outcome.requested)}; {record}, and the next "
              "run finds them on the pull request's list of requested reviewers", file=sys.stderr)
    for logins, reason in _by_reason(outcome.unconfirmed):
        print(f"note: it is not known whether the review request for {at(logins)} reached GitHub ({reason}); "
              f"{record}, and the next run goes by the pull request's list of requested reviewers for them",
              file=sys.stderr)
    if outcome.reviewed_unsure:
        print(f"note: it is not known whether the review request for {at(outcome.reviewed_unsure)} reached GitHub "
              f"before they reviewed; {record}, and the next run finds them among the reviewers", file=sys.stderr)


# ---------- what a recommendation is made of ----------

def _read_signals(
    owner: str, name: str, pr_number: int, workspace: Path, cfg: Config, pr: dict, ref: dt.datetime,
) -> Signals:
    """What a recommendation is made of, besides the files of the pull request
    (`Signals`). Read once in a run, by the first reading of its files that
    finds any.

    The modules, the commit history and the dependency graph are read from the
    tree at `workspace`, the commit the workflow put on disk; the rest through
    the API: the commits of the branch on disk, the merged pull requests, the
    reviews waiting, and the comments of this action on the pull request. A
    new head of the pull request, or another branch made its target, changes
    its files, and not these.
    """
    mmap = build_module_map(workspace)
    since = (ref - dt.timedelta(days=cfg.window_days)).isoformat()
    base = head_commit(workspace)
    raw = collect_history(workspace, mmap, cfg, ref, before=pr["createdAt"])
    # Identities come from the commits reachable from `base`. Asked without a
    # ref, the API lists the default branch: another history when the PR
    # targets another branch, and its authors then count as unlinked.
    ident = build_identity_index(owner, name, since, until=pr["createdAt"], ref=base)
    history = merge_identities(raw, ident)
    kept = sum(h.total_commits for h in history.values())
    dropped = unresolved_authors(raw, ident, cfg)
    print(
        f"history: {kept} commits by {len(history)} accounts in the last {cfg.window_days} days; "
        f"{len(dropped)} git author(s) without a linked GitHub account dropped"
        + (f" ({', '.join(dropped[:8])}{'…' if len(dropped) > 8 else ''})" if dropped else "")
        + f"; identity scan: {ident.commits_scanned} commits"
        + (" (scan limit reached)" if ident.truncated else "")
        + (f", {ident.ambiguous} ambiguous" if ident.ambiguous else "")
    )

    rsig = review_signals(fetch_merged_prs(owner, name, max_prs=HISTORY_PRS), mmap, cfg, ref)
    # What this PR is waiting on does not count against the people requested on
    # it, or a re-run would demote them and request other people on top.
    pending = fetch_pending_reviews(owner, name, skip=pr_number)
    dep_adj = build_dep_graph(workspace, mmap).adj
    # What a new head of the pull request does not change: what this action
    # asked on it before. Read before anything is written — should the comments
    # not be readable, nothing is.
    earlier = _our_comments(owner, name, pr_number)
    asked_before: list[str] = []       # whom an earlier run asked for, as far as GitHub said so
    unresolved: list[str] = []         # whom an earlier run asked for, and could not confirm
    for c in earlier:
        asked_before += [login for login in c.record.requested if login not in asked_before]
        unresolved += [login for login in c.record.unconfirmed if login not in unresolved]
    # Asked for again on a run later than the one that could not confirm it: asked.
    unresolved = [login for login in unresolved if login not in asked_before]
    return Signals(mmap=mmap, history=history, ident=ident, rsig=rsig, pending=pending, dep_adj=dep_adj,
                   earlier=earlier, asked_before=asked_before, unresolved=unresolved)


# ---------- inputs ----------

def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name}={raw!r} is not an integer") from None


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in ("true", "1", "yes"):
        return True
    if raw in ("false", "0", "no"):
        return False
    raise ValueError(f"{name}={raw!r}: expected true or false")


def _hint(err: GhError) -> str:
    low = err.stderr.lower()
    if err.status == 403 and "rate limit" in low:
        return "GitHub rate limit reached; re-run the job later."
    if err.status in (403, 404) and not isinstance(err, _NoTip):
        # No way is pointed at a token from a secret: on `pull_request` a PR
        # from a fork has no right to see one, and giving it one would hand
        # the write token to a workflow the PR can change. Of a branch not to
        # be read, the error says what there is to say of the token.
        return (
            "the token was not allowed to do this. On PRs opened from a fork, GITHUB_TOKEN is "
            "read-only while the workflow runs on `pull_request`: run the action on "
            "`pull_request_target` instead, or on `workflow_run` where the owner of the "
            "repository does not allow that (README, \"Usage as a GitHub Action\"). "
            "Otherwise check the token has pull-requests: write."
        )
    return ""


# ---------- pull request ----------

# GraphQL, and in one request: what the pull request is, and where the branch
# it targets is at. REST has the tip of a branch in an answer of its own only,
# and the `base.sha` of a pull request is not it (on GitHub, 2026-11, it was
# the merge base for most of the open pull requests looked at). Two requests
# would give the pull request the time between them to change, behind a
# reading that is none the wiser. One request takes that time out; it is not
# said by GitHub that the fields of one answer are of one moment.
_PULL_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      state
      isDraft
      createdAt
      changedFiles
      author { login __typename }
      baseRef { name target { ... on Commit { oid } } }
      headRefOid
      reviewRequests(first: 100) { pageInfo { hasNextPage } nodes { requestedReviewer { ... on User { login } } } }
    }
  }
}
"""
_SHA = re.compile(r"[0-9a-f]{40}")
_STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}


def _pr_info(owner: str, name: str, pr_number: int, known_base: str = "") -> dict:
    """One reading of the pull request: state, author, createdAt, draft,
    changedFiles, the branch targeted (`baseRef`), the commit that branch is
    at (`baseTip`), the head commit and the reviewers requested — all from one
    answer (`_PULL_QUERY`).

    `known_base` is the branch an earlier reading of this run found the pull
    request to target: named where the branch is gone since, for the pull
    request then says nothing of it.

    An answer with errors (`graphql_json`), or a field in another shape than
    the API's (`_pr_fields`), is no answer to go on: raised, not read as
    something it is not. The tip is read for an open pull request only: the
    branch of a closed one may be gone, and nothing is written for it. The
    files GitHub lists are those of the pull request's merge into that commit,
    so they change when it moves — a pull request whose parent was merged is
    another diff — while its head and the branch's name stay as they were.
    """
    args = ["api", "graphql", "-f", f"query={_PULL_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}",
            "-F", f"number={pr_number}"]
    answer = graphql_json(args)
    data = answer["data"]
    if data.get("repository") is None:
        # Not an error of the token here: that comes as an error, read above.
        raise GhError(args, f"there is no repository {owner}/{name}, or none this token may read (GitHub says "
                            "nothing of it)", 404)
    if not isinstance(data["repository"], dict):
        raise GhError(args, "the answer on the repository is not an object, as GraphQL gives one")
    node = data["repository"].get("pullRequest")
    if node is None:
        raise GhError(args, f"there is no pull request {pr_number} in {owner}/{name}, or none this token may "
                            "read (GitHub says nothing of it)", 404)
    if not isinstance(node, dict):
        raise GhError(args, f"the answer on pull request {pr_number} is not an object, as GraphQL gives one")
    return _pr_fields(node, args, owner, name, pr_number, known_base)


def _pr_fields(node: dict, args: list[str], owner: str, name: str, pr_number: int, known_base: str) -> dict:
    """The pull request as its node in a GraphQL answer has it (`_pr_info`).

    Every field is checked for its shape, and one in another is raised. Read
    as something it is not, the run would end without a word — a state as
    closed, a count as 0 — or write for another state of things: a missing
    draft mark as false, a list not read as a list of nobody.
    """

    def of(obj, key):
        """A field of an object that may be null: of no object, nothing."""
        return obj.get(key) if isinstance(obj, dict) else None

    def object_or_null(value, what: str):
        """A field that is an object, or null: as it is, either way. Anything
        else is raised: taken for null, it would pass for an account that is
        gone, or for a reviewer who is nobody."""
        if value is not None and not isinstance(value, dict):
            raise GhError(args, f"{what} came back as {value!r}, not an object")
        return value

    def text(obj, key, what: str) -> str:
        """A field that is a string, or null: as it is, either way."""
        value = of(obj, key)
        if value is not None and not isinstance(value, str):
            raise GhError(args, f"{what} came back as {value!r}, not a string")
        return value

    def given(obj, key, what: str) -> str:
        """As `text`, with a null read as '' — of the branch and of its tip,
        that a pull request gone from says nothing of."""
        return text(obj, key, what) or ""

    said = node.get("state")
    state = _STATES.get(said) if isinstance(said, str) else None
    if state is None:
        # Not an answer to go on. Taken for closed it would skip the
        # recommendation without a word; taken for open it would write.
        raise GhError(args, f"the state of pull request {pr_number} came back as {said!r}, not OPEN, CLOSED "
                            "or MERGED")
    draft = node.get("isDraft")
    if not isinstance(draft, bool):
        raise GhError(args, f"the draft mark of pull request {pr_number} came back as {draft!r}, not true or false")
    created = text(node, "createdAt", f"the time pull request {pr_number} was created at")
    try:
        parse_time(created or "")
    except ValueError:
        raise GhError(args, f"the time pull request {pr_number} was created at came back as {created!r}, "
                            "not a time") from None
    count = node.get("changedFiles")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        # Not 0 for one not read: an empty list of files would then end the
        # run as "no changed files".
        raise GhError(args, f"the number of changed files of pull request {pr_number} came back as {count!r}, "
                            "not a whole number")
    # Null where the account is gone. An account has a login and a type: without
    # them the author could not be told from a reviewer, nor a bot from a person.
    author = object_or_null(node.get("author"), f"the author of pull request {pr_number}")
    login = text(author, "login", f"the author of pull request {pr_number}")
    kind = text(author, "__typename", f"the type of the account that opened pull request {pr_number}")
    if author is not None and not ((login or "").strip() and kind):
        raise GhError(args, f"the author of pull request {pr_number} came back as {author!r}, without a login and "
                            "a type")
    head = node.get("headRefOid")
    shown = "" if head is None else head.strip().lower() if isinstance(head, str) else head
    if not isinstance(shown, str) or not _SHA.fullmatch(shown):
        # Without the head commit, the pull request as it was scored could not
        # be told from the one it is when written to.
        raise GhError(args, f"the head commit of pull request {pr_number} came back as {shown!r}, not a commit SHA")
    branch = f"the branch pull request {pr_number} targets"
    base = object_or_null(node.get("baseRef"), branch)
    if state != "open":
        # Of the branch of a closed one nothing is needed: its tip is not compared.
        # Its branch may be gone since — a pull request made into a branch that
        # was deleted afterwards — and GitHub then says nothing of it, not even
        # its name. Where the branch is there still, the name is read and unused.
        base_ref, tip = given(base, "name", branch).strip(_BLANKS), ""
    elif base is None:
        # GitHub answers nothing of a branch that is not to be read with this
        # token, as of one gone since. Usually it is gone.
        raise _NoTip(args, (
            f"the branch {known_base!r} of {owner}/{name}, which the pull request targeted, is gone since: GitHub "
            "says nothing of it" if known_base else
            f"pull request {pr_number} does not say which branch it targets: it is gone since, or is not to be read "
            "with this token"), 404)
    else:
        # Of the blanks, only those git allows in no name are stripped
        # (`_BLANKS`): with all of them, a pull request made to target the
        # other of two branches told apart by U+00A0 would pass for unchanged.
        base_ref = given(base, "name", branch).strip(_BLANKS)
        if not base_ref:
            # Without the name of the branch, a change of it would not be seen.
            raise GhError(args, f"{branch} came back as {of(base, 'name')!r}, not the name of a branch")
        target = object_or_null(of(base, "target"), f"the tip of branch {base_ref!r} of {owner}/{name}")
        if target is None:
            raise _NoTip(args, f"the branch {base_ref!r} of {owner}/{name}, which the pull request targets, is gone "
                               "since: GitHub says nothing of where it is at", 200)
        tip = given(target, "oid", f"the tip of branch {base_ref!r} of {owner}/{name}").strip().lower()
        if not _SHA.fullmatch(tip):
            # Not gone by: without it a move of the branch would not be seen.
            raise _NoTip(args, f"the tip of branch {base_ref!r} of {owner}/{name} came back as {tip!r}, "
                               "not a commit SHA", 200)
    requested = of(node, "reviewRequests")
    nodes, more = of(requested, "nodes"), of(of(requested, "pageInfo"), "hasNextPage")
    if not isinstance(more, bool) or not isinstance(nodes, list):
        raise GhError(args, f"the list of requested reviewers of pull request {pr_number} came back in another "
                            "shape than the API's")
    if more:
        # The first hundred were asked for. Of the rest it is not said whether
        # a candidate is among them.
        raise GhError(args, f"more than 100 reviewers are requested on pull request {pr_number}: it is not read "
                            "whether a candidate is among them, and nothing is written")
    reviewers = set()
    for one in nodes:
        if not isinstance(one, dict):
            raise GhError(args, f"a requested reviewer of pull request {pr_number} came back as {one!r}, not an object")
        # Null where the account is gone; an object without a login for a team
        # (only a person's login is asked for), and nothing is asked of one.
        who = object_or_null(one.get("requestedReviewer"), f"a requested reviewer of pull request {pr_number}")
        if who is None or "login" not in who:
            continue
        asked = who["login"]
        if not isinstance(asked, str):
            raise GhError(args, f"a requested reviewer of pull request {pr_number} came back as {asked!r}, "
                                "not a string")
        if not asked.strip():
            raise GhError(args, f"a requested reviewer of pull request {pr_number} came back as {asked!r}, "
                                "not a login")
        reviewers.add(asked.strip().lower())
    return {
        "state": state,
        "author": (login or "").strip().lower(),
        "authorType": kind,
        "createdAt": created,
        "draft": draft,
        "changedFiles": count,
        "baseRef": base_ref,
        "head": shown,
        "reviewers": reviewers,
        "baseTip": tip,
    }


class _NoTip(GhError):
    """GitHub's answer to a reading of the pull request (`_pr_fields`): the
    branch it targets is not to be read, is gone since, or what came back as
    its tip is no commit SHA. Asked again, the answer would be the same, so it
    is not a failure gh would have retried; it is raised with a status — 404
    for the one not to be read, 200 for the others — by which `is_transient`
    tells it from a failure gh would have retried. The hint that goes with a
    404 is not given for it (`_hint`): of the token, the message says all
    there is to say."""


def _why_not(pr: dict, owner: str, name: str, pr_number: int) -> str:
    """Why nothing is done for the pull request as it is, if anything: the line
    to print. Empty when it is to be recommended for."""
    if pr["state"] not in ("open", "closed", "merged"):
        # Not an answer to go on. Taken for closed it would skip the
        # recommendation without a word; taken for open it would write.
        raise GhError(["api", "graphql"],
                      f"the state of pull request {pr_number} came back as {pr['state']!r}, not open, closed "
                      "or merged")
    if pr["state"] != "open":
        # Read as it is now, not as it was when the run started: under
        # workflow_run the job of a run can wait a long time for its turn.
        return f"PR #{pr_number}: not open any more (GitHub says {pr['state']}), nothing to recommend"
    if pr["draft"]:
        return f"PR #{pr_number}: a draft, nothing to recommend until it is marked ready for review"
    return ""


class _NotAgain(RuntimeError):
    """A write is not to be sent again (`_write_once`): the reading before it
    says so. `why` is the line to print. `unsure` is the failure of the try
    before, which may have landed all the same, where there was one."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why
        self.unsure: GhError | None = None


class _Changed(_NotAgain):
    """The pull request is no longer as it was read for the run, at a moment
    at which something was about to be written on the strength of that
    reading (`_unchanged`). `code` is what the run ends with, `what` what
    became of the pull request, in a few words, and `listed` who is on its
    list of requested reviewers by the reading that found it changed: what
    became of the requests is to be seen there all the same, for the record
    of a run that stops (`_request_reviewers`). `up`: a comment of this run is
    up — a try before the last, found by a look, with the text of that try
    (`_post_comment`)."""

    def __init__(self, why: str, code: int, what: str, listed: set[str]) -> None:
        super().__init__(why)
        self.code = code
        self.what = what
        self.listed = listed
        self.up = False


def _unchanged(owner: str, name: str, pr_number: int, reading: dict,
               while_doing: str = "while reviews were being requested",
               after: str = "no more was requested and the recommendation was not posted") -> set[str]:
    """The pull request read once more before another review request is sent
    for the run (`_request_reviewers`), once more before its comment, and
    before the comment is sent again (`_post_comment`): who is on its list of
    requested reviewers now, or `_Changed`. What is said of the moment is
    `while_doing`, and of what was not done, `after`.

    `reading` is the reading the recommendation was made on — the last before
    the first request. A request takes time, and gh waits before it sends one
    again: the pull request has that time to change behind the reading the run
    goes by. Closed, a draft, at another head, or made to target another
    branch since, no more is requested: a request cannot be taken back, and
    the people chosen were chosen for another state of it.

    The tip of its branch is not compared. Its moving on may change the pull
    request's files, as it does while they are read (`_run`); but on a busy
    branch it moves every few minutes, and stopped for every move in the
    seconds a request takes, a run would fail as a rule, with no run to come
    in its place. The files were scored against the tip as it was moments
    before, and that is the most a run can say.
    """
    now = _pr_info(owner, name, pr_number, known_base=reading["baseRef"])
    if now["state"] != "open":
        raise _Changed(f"PR #{pr_number}: not open any more (GitHub says {now['state']}) {while_doing}: "
                       "nothing more on this run", 0, f"was {now['state']}", now["reviewers"])
    if now["draft"]:
        raise _Changed(f"PR #{pr_number}: a draft again {while_doing}: nothing more on this run", 0,
                       "was made a draft again", now["reviewers"])
    if now["head"] != reading["head"]:
        raise _Changed(f"error: PR #{pr_number} got a new head {while_doing} "
                       f"({reading['head'][:12]} -> {now['head'][:12]}): {after}. "
                       "The run of that head recommends; where none comes, re-run this job", 1, "got a new head",
                       now["reviewers"])
    if now["baseRef"] != reading["baseRef"]:
        raise _Changed(f"error: PR #{pr_number} was made to target {now['baseRef']!r} instead of "
                       f"{reading['baseRef']!r} {while_doing}: {after}. No run comes for that: re-run this job",
                       1, "was made to target another branch", now["reviewers"])
    return now["reviewers"]


def _request_reviewers(
    owner: str, name: str, pr_number: int, top: list[Candidate], reviewed: set[str], asked_before: list[str],
    unresolved: list[str], enabled: bool, dry_run: bool, budget: int, held: str = "",
    listed: tuple[str, ...] | set[str] = (), *, reading: dict,
) -> Requests:
    """Ask each of `top` in turn, passing over whoever:

    * has submitted a review on it — GitHub takes a reviewer off the list of
      requested reviewers when they do, so the list alone would have them asked
      again on the next push;
    * is on the list of the pull request already, whoever put them there;
    * this action asked on an earlier run, even if the request has since been
      removed;
    * would take the places this action holds on the pull request past
      `budget`: one notification each, and so many in all.

    Who holds a place is kept in one place, `record`: those asked before and
    those asked now count alike towards `budget`. `held`, when not empty, is
    why nobody is asked on this run, and all that the comment says of it.

    `unresolved` are those an earlier run asked for and could not confirm.
    What became of the request is read off the pull request, on a run that
    asks nobody as on one that asks. Still on the list, or among the
    reviewers: it landed, and the place stays theirs. Neither: nothing came of
    it that is to be seen, the place is free again, and they are asked for like
    any other candidate — the request may have landed and been taken off since
    without a review; nothing tells. Seen at a reading later in the run, before
    a request or before the comment, the place is theirs from then on.

    `listed` is who was on that list at the readings of the pull request in
    this run, the last among them; the reviews were listed after the first of
    them. GitHub takes a reviewer off the list when they submit a review, so
    one who did in that time is on the list no more and not among the reviews
    read before they did. Gone by the list as read last, the place of a request
    this action could not confirm would be given away, though it landed and the
    review was what came of it; and one whose request was taken off in that
    time, by hand, would be asked for again. So "on the list" goes by every
    reading: seen there at one is on it for this run.

    A request this run cannot confirm holds a place as well (`unconfirmed`),
    though it is not claimed as made: GitHub may have made it and only the
    answer gone astray, and one more asked in that place would be past
    `budget`. A refusal is an answer: it holds none — unless a try before it
    was left open whether it landed, and then the request is one not known to
    have landed, like any other. One who has submitted a review since the
    reviews were listed is among the reviewed, and is not asked. Asked on this
    run all the same — the answer did not confirm it, and they are off the
    list for having reviewed — their place is held (`reviewed_unsure`): a
    review says they saw the pull request, not that the request did not reach
    them. One whose request this run could not confirm and whom a later
    reading shows on the list is taken as asked: it landed.

    Before a request is sent again after a wait, the pull request is read
    once more (`_ask`) — and before it who has submitted a review, while a
    request of an earlier run is not seen —; where the requests seen since
    take the places up to `budget`, it is not sent again, and holds its place
    unconfirmed: the try before may have landed, and one more would be past
    `budget`.

    `reading` is the reading of the pull request the people were chosen for.
    A request takes time, and gh waits before it sends one again: so once a
    request was sent, before each reviewer that follows — asked or not, for
    who is on the list and who has reviewed is known only as of a reading —
    who has submitted a review is read again, and then the pull request
    (`_unchanged`), the last reading before the request. Before one that is
    sent again after a wait, the pull request is read once more (`_ask`).
    Changed in a way that matters to a request, nothing more is asked, and
    `stopped` says why and how the run ends; the try before one sent again
    may have landed, and its place is held. Not to be read, nothing more is
    asked either, no comment is posted, and the run fails. So it is before
    the comment, which reports on the requests: where any was sent, the pull
    request is read once more first, and changed as above, `stopped`: the
    recommendation is not posted, and `_run` posts the record in its place
    (`_post_stopped`). Where an earlier request is still not seen then, or a
    request of this run is not confirmed, who has submitted a review is read
    first: a review takes the reviewer off the list. The record of a run that
    stops has what the readings showed up to the stop — the reviews read
    before the reading that found the change, and the list as that reading
    has it: an earlier run's request seen there holds its place. A dry run
    sends none, and reads nothing more.
    """
    on_list = set(listed)
    out = Requests(enabled=enabled, dry_run=dry_run, budget=budget, record=list(asked_before), held=held)
    waiting = out.waiting      # of `unresolved`, those no reading has shown the request of so far
    for login in unresolved:
        if login in on_list or login in reviewed:
            out.record.append(login)   # it landed after all
            out.seen.append(login)
        else:
            waiting.append(login)
            print(f"note: an earlier run could not confirm a review request for @{login}; they are neither on the "
                  "pull request's list of requested reviewers nor among its reviewers, so nothing is held for them "
                  "(the record keeps the request as not confirmed)")

    def seen_since():
        """Of `waiting`, those a later reading shows on the list or among the
        reviewers: the request landed after all — it may have been slow to
        show — and the place is theirs, before another is counted against
        `budget`. None of `waiting` is on the record before: one asked on
        this run is taken out of it first (what became of that request is
        this run's to say) and put back only where GitHub refused it, which
        holds no place; and a record names each login once (`_logins`). A
        refusal on this run settled this run's request only: what the
        comment says of it is `refused_since`'s."""
        for login in [login for login in waiting if login in on_list or login in reviewed]:
            waiting.remove(login)
            out.record.append(login)
            out.seen.append(login)
            print(f"note: the review request an earlier run could not confirm for @{login} is to be seen on the "
                  "pull request now: their place is held")

    def confirmed_since():
        """Of the requests this run could not confirm, those a later reading
        shows on the list: they landed. Those it shows among the reviewers
        instead have reviewed since, which took them off the list had the
        request landed: not to be added by hand — added, they would be told
        once more of a pull request they have reviewed — and their place held
        as one not known to have reached them before they reviewed, as where
        `_ask` finds a review (`reviewed_unsure`)."""
        for login, reason in [(login, reason) for login, reason in out.unconfirmed if login in on_list]:
            out.unconfirmed.remove((login, reason))
            out.requested.append(login)
            print(f"note: the review request for @{login} that this run could not confirm is to be seen on the pull "
                  "request now: it landed")
        for login, reason in [(login, reason) for login, reason in out.unconfirmed if login in reviewed]:
            out.unconfirmed.remove((login, reason))
            out.reviewed.append(login)
            out.reviewed_unsure.append(login)
            print(f"note: @{login}, whose review request this run could not confirm ({reason}), has submitted a "
                  "review since: their place is held")

    def refused_since():
        """Of the requests GitHub refused on this run, those a later reading
        shows on the list or among the reviewers: added by hand, or reviewed
        all the same. The comment says what is to be seen of them, not to add
        them by hand — added, a reviewer would be told once more of a pull
        request they have reviewed — and the log keeps the refusal. One whose
        earlier request shows so is `seen_since`'s first: its place is held."""
        for login, reason in [(login, reason) for login, reason in out.failed
                              if login in on_list or login in reviewed]:
            out.failed.remove((login, reason))
            (out.reviewed if login in reviewed else out.already).append(login)
            print(f"note: the review request for @{login} was refused on this run ({reason}); they are to be "
                  "seen on the pull request now: not to be added by hand")

    def reconcile():
        seen_since()
        confirmed_since()
        refused_since()

    def shown(listed=(), reviewers=()):
        """Takes in what a reading showed — who is on the list of requested
        reviewers, who has submitted a review — for the next reconciliation.
        The readings `_ask` makes to tell whether a request landed are readings
        like the others: a request seen at one is seen."""
        on_list.update(listed)
        reviewed.update(reviewers)

    def settle():
        """Who of the record is not known to have been reached, for the
        record line: worked out again after every reconciliation that comes
        once the requests are done."""
        out.unresolved = [login for login, _ in out.unconfirmed] + out.reviewed_unsure

    def observe(listed=(), reviewers=()):
        """`shown`, and reconciled at once: for a reading made once the
        requests are done (`_run`, before the comment is written again)."""
        shown(listed, reviewers)
        reconcile()
        settle()

    out.observe = observe
    out.recheck = seen_since
    if not enabled:
        return out

    def stop(changed: _Changed) -> None:
        """The run stops: the pull request changed. What the readings showed
        up to then is reconciled first — the reviews read before the reading
        that found the change, and the list as it has it — for the record the
        comment of a stopped run keeps (`_post_stopped`): left out of it, an
        earlier run's request seen by then would have its place given away on
        the next run."""
        on_list.update(changed.listed)
        reconcile()
        out.stopped = (changed.why, changed.code, changed.what)

    def before_again(login: str):
        """The last reading before the request for `login` is sent again
        (`_ask`): "listed" where they are on the list by then, "reviewed"
        where the reviews read then have theirs, `_NotAgain` where the
        requests seen since take the places up to `budget`. While a request of
        an earlier run is not seen, who has submitted a review is read first:
        a review takes the reviewer off the list."""
        if waiting:
            reviewed.update(submitted_reviewers(owner, name, pr_number))
        now = _unchanged(owner, name, pr_number, reading)
        on_list.update(now)
        if login in now:
            return "listed"
        if login in reviewed:
            # Read just now, for the requests of an earlier run: they reviewed
            # in the wait, which took them off the list had the request landed.
            # Not asked again, and their place held, as by `find` (`_ask`).
            return "reviewed"
        reconcile()
        if len(out.record) >= budget:
            raise _NotAgain(f"note: the review request for @{login} was not sent again after an answer that did not "
                            f"confirm it: the requests seen on the pull request since take the {budget} places this "
                            "action holds on it, and it holds one too, as it may have landed")
        return None

    # Whether a request was sent on this run, whatever GitHub answered: the
    # readings the run goes by are from before it, and it took time.
    asked = False
    for c in top:
        login = c.key.lower()
        if asked:
            # Who has submitted a review first, and then the pull request: that
            # is the last reading before the request. The other way round, it
            # could be closed, or get another head, while the reviews were
            # being listed, and the request would go out all the same.
            try:
                reviewed |= submitted_reviewers(owner, name, pr_number)
                on_list |= _unchanged(owner, name, pr_number, reading)
            except _Changed as changed:
                stop(changed)
                break
            except GhError:
                # Not known whether the pull request is still as it was read
                # for the run: no more is asked. No request is in the air, the
                # one before being settled, and no comment was posted.
                _name_the_asked(out, _ON_NO_RECORD)
                raise
            reconcile()
        if login in reviewed:
            out.reviewed.append(login)
        elif login in on_list:
            out.already.append(login)
        elif login in out.record:
            out.asked_before.append(login)
        elif len(out.record) >= budget:
            out.capped.append(login)
        elif dry_run:
            out.requested.append(login)
            out.record.append(login)
        else:
            # Asked on this run: what became of an earlier run's request for
            # them is this run's to say — but for a refusal, which settles this
            # request only (below).
            was_waiting = login in waiting
            if was_waiting:
                waiting.remove(login)
            try:
                how = _ask(owner, name, pr_number, login, before_again=lambda login=login: before_again(login),
                           shown=shown)
            except _Unsure as e:
                # May or may not have been carried out: said to be neither. A
                # comment that called it a failure would be wrong when it
                # landed, and one that listed it as asked would be wrong the
                # other way. So the run fails, before anything is claimed.
                _name_the_asked(out, _ON_NO_RECORD)
                raise GhError(["api", f"repos/{owner}/{name}/pulls/{pr_number}/requested_reviewers"],
                              f"review request for @{login}: {e}") from None
            except _Changed as changed:
                # Not sent again. The try before may have landed all the same:
                # not claimed, and its place is held.
                if changed.unsure is not None:
                    out.unconfirmed.append((login, _reason(changed.unsure)))
                    out.record.append(login)
                stop(changed)
                break
            except _NotAgain as held:
                print(held.why)
                out.unconfirmed.append((login, _reason(held.unsure)))
                out.record.append(login)
                asked = True
                continue
            except GhError as e:
                if is_transient(e):
                    # Not known whether it landed: not claimed, and it holds a place.
                    out.unconfirmed.append((login, _reason(e)))
                    out.record.append(login)
                else:
                    out.failed.append((login, _reason(e)))
                    if was_waiting:
                        # The earlier run's request is not settled by this
                        # refusal: it may show yet, and holds its place then.
                        waiting.append(login)
                asked = True
                continue
            asked = True
            if how == "reviewed":
                # Not asked again: they submitted a review since the reviews
                # were listed (`_ask`). The request may have reached them all
                # the same — it is off the list for their having reviewed, not
                # for not having been made — and their place is held, as one
                # not known to be free.
                out.reviewed.append(login)
                out.reviewed_unsure.append(login)
                out.record.append(login)
                continue
            out.requested.append(login)
            out.record.append(login)
    if asked and out.stopped is None:
        # The comment reports on these requests, made for the pull request as
        # it was read before the first of them, and they took time. Read once
        # more before it is written: closed, a draft, at another head or on
        # another branch by then, the recommendation is not posted either — as
        # it is not where a request that follows is stopped. Where a request of
        # an earlier run is still not seen, or one of this run's is not
        # confirmed, who has submitted a review is read first: a review takes
        # the reviewer off the list — and one whose request is not confirmed
        # and who has reviewed since is not to be added by hand.
        try:
            if waiting or out.unconfirmed:
                reviewed |= submitted_reviewers(owner, name, pr_number)
            on_list |= _unchanged(owner, name, pr_number, reading, "before its comment was posted")
        except _Changed as changed:
            stop(changed)
        except GhError:
            # Not known whether the pull request is still as it was read for
            # the run: no comment is posted. No request is in the air, the
            # one before being settled.
            _name_the_asked(out, _ON_NO_RECORD)
            raise
        else:
            reconcile()      # for the record the comment keeps
    settle()
    return out


class _Unsure(RuntimeError):
    """Whether a review request landed is not known: no try was confirmed, and
    what would tell — the list of requested reviewers, the reviews — could not
    all be read; or the pull request could not be read before it was to be
    sent again (`_write_once`)."""


class _Unposted(GhError):
    """The API refused the comment of this run, so it is known not to be up.
    Kept apart from a failure that leaves it open whether it is up — for what
    the log then says of the record, which only the comment keeps."""

    def __init__(self, args: list[str], refused: GhError) -> None:
        super().__init__(args, refused.stderr, refused.status)


def _write_once(
    send, find, what: str, attempts: int = 3, after_the_wait=None, before_again=None,
) -> tuple[bool, object]:
    """Carry out one write, and not twice over a lost answer. Returns whether
    GitHub confirmed it, and what `send()` returned then or `find()` otherwise.

    GitHub may carry a write out and only the answer get lost; carried out
    again, it may be one too many — a person told twice, a second comment. So
    after every failure that leaves it open whether it landed — the answer
    never arrived, or GitHub said "later", on the last attempt as well —
    `find()` is asked whether it is up, and raises when that cannot be told.
    Up, the write is taken as done. Not up, it is sent again, and after the
    last attempt the failure is raised all the same: the caller keeps a place
    for what may have landed. Should `find()` fail with a `GhError` — it cannot
    be told — the failure of the write is raised instead, not that of
    `find()`: it says what may have landed, and the caller says what is to be
    done about it.

    A refusal is an answer: it is raised at once when no try before it may
    have landed. After one that may have, it settles nothing about that try —
    the request may have been carried out, and a second one refused for want
    of a right that was there a moment ago, or gone since. So `find()` is
    asked then too, and where the write is not up, the failure that left it
    open is the one raised, and the refusal is said in a note.

    `find()` is asked once more after the wait before the next try. A write
    GitHub carried out can take a moment to show, and the first asking may
    have come too early to see it; sent again from there, it would be twice.
    Still not to be found after the wait, it is sent again all the same: that
    is what is left open. Found by the asking after the wait and not by the one
    before it, it is said in a note: "taken as done", or what
    `after_the_wait(found)` says — and nothing where that says nothing, for a
    caller that says of it itself (`_ask`, of a review).

    `before_again` is called after that wait and that asking, right before the
    try that follows — where there is one (`_ask` passes one): the last
    reading before it. The wait is time in which what the write was decided on
    may have changed; should it have, or should the write be not to be sent
    again for another reason, `before_again()` raises `_NotAgain` (`_Changed`)
    and nothing more is sent. What it raises carries the failure of the try
    that may have landed, for the caller to hold a place. Where it says
    the write is up — it returns what `find()` would — the write is taken as
    done, as by `find()`. Where it fails with a `GhError`, it is not known
    whether what the write was decided on still holds, and whether the try
    before landed: `_Unsure` is raised, with both failures, and nothing more
    is written in the run.
    """
    unsure = None      # the failure of a try that may have landed all the same

    def tell():
        try:
            return find()
        except GhError:
            # Whether it is up cannot be told. What is raised is the failure of
            # the write itself, which left that open — not this one: taken for
            # the write's, a refusal to tell would pass for a refusal to carry
            # it out, and what may be up would be said to be known not to be.
            raise unsure from None

    for attempt in range(attempts):
        try:
            return True, send()
        except GhError as e:
            refused = not is_transient(e)
            if refused and unsure is None:
                raise
            if refused:
                print(f"note: {what} was sent again after an answer that did not confirm the try before, "
                      f"and was refused this time ({_reason(e)})")
            else:
                unsure = e
        if found := tell():
            return False, found
        if refused or attempt == attempts - 1:
            raise unsure
        time.sleep(2 * (attempt + 1))
        if found := tell():
            said = after_the_wait(found) if after_the_wait else "taken as done"
            if said:
                print(f"note: {what} was not to be found as soon as its answer went astray, and is after a while: "
                      f"{said}")
            return False, found
        if before_again is not None:
            try:
                found = before_again()
            except _NotAgain as held:
                held.unsure = unsure
                raise
            except GhError as reading:
                raise _Unsure(f"it is not known whether it landed ({_reason(unsure)}), and the pull request could "
                              f"not be read before it was to be sent again ({_reason(reading)})") from None
            if found:
                said = after_the_wait(found) if after_the_wait else "taken as done"
                if said:
                    print(f"note: {what} was not to be found as soon as its answer went astray, and is by the "
                          f"reading before it was to be sent again: {said}")
                return False, found
    raise AssertionError("unreachable")   # the loop returns or raises on its last attempt


def _ask(owner: str, name: str, pr_number: int, login: str, attempts: int = 3, before_again=None,
         shown=None) -> str:
    """Request a review from one reviewer, once. Says how it went: "made",
    where GitHub confirmed it; "listed", where the answer did not and GitHub
    lists them as requested; "reviewed", where the answer did not, they are
    not on that list, and they have submitted a review since.

    `before_again` reads the pull request once more (`_request_reviewers`),
    before the request is sent again after a wait (`_write_once`), as the
    last reading before it: "listed" where they are on its list of requested
    reviewers by then — the request landed, and is not sent again — and
    `_NotAgain` (`_Changed`) where it is not to be sent again, carrying the
    failure of the try before, which may have landed. Not to be read,
    `_Unsure`.

    One request per reviewer, and `reviewers[]` so that gh sends an array:
    `-f reviewers=a,b` sends the string "a,b", which the API rejects with 422
    "... is not an array". Asking one at a time keeps a single non-requestable
    reviewer from voiding the rest.

    The request is not repeated blind, no more than a comment is
    (`_write_once`): the list of requested reviewers is read to tell whether
    it landed. On it, the request is taken as made, and the note that says so
    covers an answer that never came, one that said "later", and the refusal
    of a try sent after either, which has a note of its own. Off it, the
    reviews are read before the request is sent again: GitHub takes a reviewer
    off the list as soon as they submit one, so one who reviewed in the
    meantime is not on it though the request reached them — asked again, they
    would be told once more of a pull request they have reviewed. They are
    taken for reviewed, and not asked again; whether the request reached them
    is not known, and the place is held (`_request_reviewers`). Neither list
    can be read at such a moment, `_Unsure` is raised and nothing further is
    written in this run. What each of these readings shows — the whole list,
    all who have reviewed — is passed to `shown`, where given: they are
    readings of the run like the others (`_request_reviewers`).
    """
    endpoint = f"repos/{owner}/{name}/pulls/{pr_number}/requested_reviewers"

    def find():
        try:
            listed = _requested(owner, name, pr_number)
        except GhError as listing:
            raise _Unsure("it is not known whether the request landed, and the list of requested "
                          f"reviewers could not be read to tell ({_reason(listing)})") from None
        if shown:
            shown(listed=listed)
        if login in listed:
            return "listed"
        try:
            reviewers = submitted_reviewers(owner, name, pr_number)
        except GhError as listing:
            raise _Unsure("it is not known whether the request landed: they are not on the list of requested "
                          "reviewers, and the reviews could not be read to tell whether they submitted one "
                          f"({_reason(listing)})") from None
        if shown:
            shown(reviewers=reviewers)
        return "reviewed" if login in reviewers else None

    confirmed, how = _write_once(
        lambda: gh_api(["api", "-X", "POST", endpoint, "-f", f"reviewers[]={login}"], retries=1),
        find, f"the review request for @{login}", attempts,
        # A review found after the wait is not a request "taken as done": said
        # below, with the others.
        after_the_wait=lambda how: "" if how == "reviewed" else "taken as done",
        before_again=before_again)
    if confirmed:
        return "made"
    if how == "reviewed":
        print(f"note: the answer to the review request for @{login} did not confirm it; they are not on the list "
              "of requested reviewers, but have submitted a review since: it is not sent again, and their place is "
              "kept, as whether it reached them is not known")
    else:
        print(f"note: the answer to the review request for @{login} did not confirm it; "
              "GitHub lists them as requested")
    return how


def _requested(owner: str, name: str, pr_number: int) -> set[str]:
    """Lowercase logins of the reviewers requested on the pull request now."""
    args = ["api", f"repos/{owner}/{name}/pulls/{pr_number}",
            "--jq", 'if (.requested_reviewers | type) != "array" then error("no list of requested reviewers") '
                    'else [.requested_reviewers[] | .login] end']
    data = gh_json(args)
    # A list that is not one is not a list of nobody: the request would be
    # taken as not landed, and sent again. GitHub's REST description does not
    # mark the field as always there; where it is not, whether the request
    # landed is not known (`_ask`), and the run fails rather than ask twice.
    if not isinstance(data, list) or not all(isinstance(r, str) and r.strip() for r in data):
        raise GhError(args, f"the requested reviewers of pull request {pr_number} came back as {data!r}, not "
                            "a list of logins")
    return {r.strip().lower() for r in data}


_STATUS_AT_END = re.compile(r"\s*\(HTTP (\d{3})\)\s*$")


def _reason(err: GhError) -> str:
    """The API's own first sentence with its status, e.g. 'Reviews may only be
    requested from collaborators. (HTTP 422)'."""
    lines = err.stderr.splitlines()
    line = lines[0].strip() if lines else ""
    if line.lower().startswith("gh: "):
        line = line[4:]
    status = ""
    if m := _STATUS_AT_END.search(line):
        status, line = f" (HTTP {m.group(1)})", line[: m.start()]
    line = " ".join(line.split())
    if ". " in line:  # GitHub appends an explanation; the first sentence says it
        line = line.split(". ", 1)[0] + "."
    elif len(line) > 120:
        line = line[:120].rstrip() + "…"
    return f"{line}{status}".strip() or (f"HTTP {err.status}" if err.status else "gh failed")


# ---------- comment ----------

# GraphQL and not REST: only GraphQL says for each comment whether the token's
# own account wrote it (`viewerDidAuthor`).
_COMMENTS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      comments(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes { databaseId body viewerDidAuthor }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Record:
    """What the comment says of whom this action asked on the pull request,
    logins lowercase."""
    requested: tuple[str, ...] = ()     # asked, as far as GitHub said so
    unconfirmed: tuple[str, ...] = ()   # asked for, and not known whether it landed


@dataclass(frozen=True)
class Comment:
    """A comment of this action on the pull request."""
    id: int
    body: str
    record: Record   # whom the action had asked for when it wrote it
    run: str | None = None   # the run that wrote it, as `RUN_LINE` names it; None where it names none


def _this_run() -> str | None:
    """The run of GitHub Actions this job is of, and its attempt, as the line
    before the record names them (`RUN_LINE`). None where either is not set,
    or is not a number — the action run outside GitHub Actions, say: its
    comments then name no run, and are told apart by their text alone, as
    those of the action before it named one."""
    run, attempt = (os.environ.get(var, "").strip() for var in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"))
    return f"{run}.{attempt}" if re.fullmatch(r"[0-9]+", run) and re.fullmatch(r"[0-9]+", attempt) else None


def _run_of(body: str) -> str | None:
    """The run that the line before the record of a comment of this action
    names — the title and the record are two lines at least — or None where
    that line is not such a line."""
    named = RUN_LINE.fullmatch(body.rstrip("\r\n").split("\n")[-2].rstrip("\r"))
    return named.group(1) if named else None


def _recorded(body: str) -> Record | None:
    """The record at the end of a comment. None for a comment that has no such
    record: it is not known to be this action's."""
    last = (body or "").rstrip("\r\n").rsplit("\n", 1)[-1].rstrip("\r")
    if not RECORD_LINE.fullmatch(last):
        return None
    asked, _, unconfirmed = last[len(RECORD_HEAD): -len(RECORD_TAIL)].partition(RECORD_UNCONFIRMED)
    return Record(_logins(asked), _logins(unconfirmed))


def _logins(listed: str) -> tuple[str, ...]:
    """The logins in one part of the record, lowercase, each once: a record
    that names one twice — edited by hand, say — is not to count two places
    for one person."""
    listed = listed.strip()
    return tuple(dict.fromkeys(listed.lower().split(","))) if listed else ()


def _record_line(requested, unconfirmed=()) -> str:
    """The last line of the comment: whom this action asked, and — set apart
    after `; unconfirmed:` — for whom that is not known to have landed."""
    line = RECORD_HEAD
    if listed := ",".join(requested):
        line += f" {listed}"
    if listed := ",".join(unconfirmed):
        line += f"{RECORD_UNCONFIRMED} {listed}"
    return line + RECORD_TAIL


def _our_comments(owner: str, name: str, pr_number: int) -> list[Comment]:
    """The comments of this action on the pull request, oldest first.

    Ours is a comment that GitHub says the account behind the token wrote
    (`viewerDidAuthor`), that starts with our title, and that ends with the
    record line. Who wrote it is not enough: with GITHUB_TOKEN every workflow
    of the repository writes as one account, and it is allowed to edit and
    delete the comments of everybody else. So a comment that falls short of
    that is left alone, and said so: one under our title without the record
    where this action puts it — of an earlier version of this action, or of
    another workflow that writes under the same title — and one under the
    title an earlier version used, whatever is at its end.
    """
    out, cursor = [], None
    while True:
        args = ["api", "graphql", "-f", f"query={_COMMENTS_QUERY}",
                "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={pr_number}"]
        if cursor:
            args += ["-f", f"after={cursor}"]
        comments = graphql_json(args)["data"]["repository"]["pullRequest"]["comments"]
        for node in comments["nodes"]:
            if not isinstance(node.get("viewerDidAuthor"), bool):
                # Without that answer every comment would pass for somebody
                # else's, and each run would post one more.
                raise GhError(args, f"the answer on the comments of pull request {pr_number} "
                                    "has no viewerDidAuthor")
            body = node.get("body") or ""
            if not node["viewerDidAuthor"] or not body.startswith((MARKER, *OLD_MARKERS)):
                continue
            recorded = _recorded(body)
            if recorded is not None and body.startswith(MARKER):
                out.append(Comment(int(node["databaseId"]), body, recorded, _run_of(body)))
            else:
                print(f"note: comment {node['databaseId']} is under a title of this action but is not "
                      "known to be this action's: left alone")
        page = comments["pageInfo"]
        if not page["hasNextPage"]:
            return out
        if not page["endCursor"]:
            # Asked again from nowhere, the API would answer this same page.
            raise GhError(args, f"the comments of pull request {pr_number} do not say where the next page is")
        cursor = page["endCursor"]


def _post_comment(owner: str, name: str, pr_number: int, body: str, earlier: list[Comment], check=None) -> None:
    """Create the recommendation comment, or edit ours in place (re-runs and
    force-pushes do not pile up comments). `earlier` are the comments of this
    action on the pull request as listed before anything was written, oldest
    first. Should there be more than one — two runs that overlapped can each
    have posted one — the newest is edited and the others are taken out. One
    that is gone since they were listed is passed over for the next, and a new
    comment is posted only when none of them is left. No other comment is
    edited or deleted.

    `check(doing)`, where given, reads the pull request (`_unchanged`) and
    raises `_Changed` where it is no longer as the comment was written for —
    `doing` says at which moment: it is called before a write is sent again
    after a wait (`_write_once`), and before the next comment is written to,
    or a new one posted, after the one to be edited was found gone. It
    returns the text to write from then on: the reading may show more of the
    review requests the comment reports on. What is looked for, to tell
    whether an edit landed, is the text sent last; to tell whether a new
    comment did, the text of any of its tries (`_create_comment`). A new
    comment that is up with the text of a try before the last is edited to
    the text sent last."""
    text = body

    def checked(doing: str) -> None:
        nonlocal text
        if (new := check(doing)) != text:
            text = new
            Path(path).write_text(text, encoding="utf-8")

    def again():
        checked("before its comment was sent again")
        return None

    before_again = again if check else None
    with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as f:
        f.write(body)
        path = f.name

    def edit(comment_id: int, posted: bool = False) -> bool:
        """Edit comment `comment_id` to the text: whether it was there to be
        edited — False where it is gone since it was listed. `posted`: it is
        the comment this run posted, up with the text of a try before the
        last; a failure of the edit leaves a comment of this run up, and is
        raised as it is."""
        args = ["api", "-X", "PATCH", f"repos/{owner}/{name}/issues/comments/{comment_id}", "-F", f"body=@{path}"]

        def landed():                     # the comment as it stands now, where it is this run's text
            try:
                ours = _our_comments(owner, name, pr_number)
            except GhError:
                print(f"error: could not list the comments to tell whether the edit of recommendation comment "
                      f"{comment_id} landed", file=sys.stderr)
                raise                     # `_write_once` raises the failure of the edit instead
            found = [c.id for c in ours if c.id == comment_id and c.body == text]
            return found[0] if found else None

        try:
            confirmed, _ = _write_once(lambda: gh_api(args, retries=1), landed,
                                       f"the edit of recommendation comment {comment_id}", before_again=before_again)
        except GhError as e:
            if posted and e.status == 404:
                # Taken down since it was found up. Raised as a 404, the run
                # would point at the token, which is not what is the matter.
                raise GhError(args, f"recommendation comment {comment_id}, posted on this run, is gone since it was "
                                    f"found up ({_reason(e)})") from None
            if posted:
                raise
            if e.status == 404:
                print(f"note: recommendation comment {comment_id} is gone since it was listed")
                return False
            if is_transient(e):
                # Whether the edit landed is not known. A new comment, or an
                # edit of one of the others, would make it two if it did; the
                # next run edits this one instead.
                raise
            # Refused, and no try before it may have landed: this run has
            # no comment up.
            raise _Unposted(args, e) from None
        print(f"updated recommendation comment {comment_id} in place"
              + ("" if confirmed else " (the answer to the request did not confirm it)"))
        return True

    gone = False      # whether a comment to be edited was found gone: a while went by since the reading
    try:
        for i in range(len(earlier) - 1, -1, -1):
            if gone and check:
                checked("before its comment was written in place of one gone")
            if edit(earlier[i].id):
                for old in earlier[:i]:
                    _take_out(owner, name, old.id)
                return
            gone = True
        if gone and check:
            checked("before its comment was written in place of one gone")
        if earlier:
            print("note: no comment of this action is left on the pull request; posting a new one")
        comment_id, shown = _create_comment(owner, name, pr_number, path, lambda: text, before_again=before_again)
        if shown != text:
            # A try before the last landed, and showed only to a look after the
            # last: it is up with the text of that try, which has less of the
            # review requests than the readings since showed. Edited to the
            # text sent last; posted once more, the comment would be up twice.
            # The pull request is read before that edit, as before any write
            # after a while: changed by then, the recommendation is not
            # written, and the comment of this run that is up is where the
            # comment that says the run stopped goes (`_run`). The text can
            # only have changed where `check` is given.
            print(f"note: recommendation comment {comment_id} is up with the text of a try before the last: it is "
                  "edited to the text sent last")
            try:
                checked("before its comment was edited to the text sent last")
            except _Changed as changed:
                changed.up = True
                raise
            edit(comment_id, posted=True)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _create_comment(owner: str, name: str, pr_number: int, path: str, text: Callable[[], str], attempts: int = 3,
                    before_again=None) -> tuple[int, str]:
    """POST the comment from the file at `path`: its id, and the text it is up
    with. `text()` is what the file holds: `before_again` may change it
    (`_post_comment`).

    A POST is not repeated blind (`_write_once`): after every failure that
    leaves it open whether it landed, the comments are listed again, and one
    of this action's with the text of a try of this run is taken as the
    comment of this run, the newest where there are more: a try before the
    last may be the one that landed, and show only by then, and sent once
    more, the comment would be up twice. A refusal is an answer: it raises
    `_Unposted` — known not to be up — where no try before it may have
    landed; and where one may have, the run fails on that try's failure
    instead, which claims nothing either way. `before_again` is called before
    the comment is sent again (`_write_once`).
    """
    post = ["api", "-X", "POST", f"repos/{owner}/{name}/issues/{pr_number}/comments", "-F", f"body=@{path}"]
    sent: list[str] = []      # the text of each try, in order

    def send() -> int:
        sent.append(text())
        return int(gh_json(post, retries=1)["id"])

    def landed():
        try:
            ours = [c for c in _our_comments(owner, name, pr_number) if c.body in sent]
        except GhError as listing:
            # Not known whether it landed: sent again, it might be two.
            print(f"error: could not list the comments to tell whether the last try landed "
                  f"({_reason(listing)})", file=sys.stderr)
            raise                     # `_write_once` raises the failure of the try instead
        return ours[-1] if ours else None

    try:
        confirmed, got = _write_once(send, landed, "the comment", attempts, before_again=before_again)
    except GhError as e:
        if not is_transient(e):
            raise _Unposted(post, e) from None     # refused, and no try before it may have landed
        raise
    comment_id, shown = (got, sent[-1]) if confirmed else (got.id, got.body)
    print(f"posted recommendation comment {comment_id}"
          + ("" if confirmed else " (the answer to the request did not confirm it)"))
    return comment_id, shown


def _take_out(owner: str, name: str, comment_id: int) -> None:
    """Delete a recommendation comment an overlapping run left behind. A
    failure to is reported, not fatal: the comment of this run is already up."""
    try:
        gh_api(["api", "-X", "DELETE", f"repos/{owner}/{name}/issues/comments/{comment_id}"])
    except GhError as e:
        if e.status == 404:
            # Gone by the second of two tries, or taken out by a run that overlapped.
            print(f"recommendation comment {comment_id} was gone already")
        else:
            print(f"warning: could not take out recommendation comment {comment_id}: {_reason(e)}")
        return
    print(f"took out recommendation comment {comment_id}, left behind by an earlier run")


# ---------- rendering ----------

def _render(
    cands: list[Candidate], modules: list[str], cfg: Config, outcome: Requests, ident=None,
    read_from: tuple[str, str] | None = None, listed_of: tuple[int, int] | None = None, run: str | None = None,
) -> str:
    """`read_from`: (the branch whose commit was on disk, the branch the PR
    targets) when they differ. `listed_of`: (how many files GitHub listed, how
    many it counts) when it listed fewer. `run`: the run that writes it
    (`_this_run`), where it is known."""
    show = ident.display if ident else (lambda login: login)
    named = [m for m in modules if m != UNASSIGNED]
    lines = [MARKER, "", _modules_line(named), ""]
    if read_from:
        # What is on disk is the tree the modules are found in and the history
        # the reviewers are read from. The merged PRs the review records come
        # from, and the reviews waiting everywhere, are read through the API
        # and belong to the repository, whatever branch they went into.
        lines += [f"> ℹ️ Based on `{read_from[0]}`, not on `{read_from[1]}`, the branch this PR targets: "
                  f"the modules and the commit history are those of `{read_from[0]}`. "
                  "The review records are those of the whole repository.", ""]
    if listed_of:
        shown, counted = listed_of
        lines += [f"> ℹ️ Made on {shown} of the {counted} files this PR changes: GitHub listed no more"
                  + (f" (it lists {FILES_LISTED} at most)." if shown >= FILES_LISTED else "."), ""]
    if cfg.is_low_confidence(cands[0].evidence_count):
        # `(root)` is not counted as evidence, so for a PR outside every module
        # the count is 0 by construction: say what is actually the matter.
        why = (f"the top candidate has only {cands[0].evidence_count} commits and reviews in "
               "the modules this PR touches" if named else
               "this PR touches no module, so there is no module history to go by")
        lines += [f"> ⚠️ **Low confidence**: {why}. Treat the list as a starting point.", ""]
    lines += ["| Reviewer | Score | Why |", "|---|---|---|"]
    for c in cands:
        lines.append(f"| @{show(c.key)} | {c.score:.1f} | {_why(c)} |")
    # What became of the review requests stays out of the fold: it is the part
    # the reader may have to act on.
    lines += ["", *_footer(outcome, show)]
    if lines[-1] == "":
        lines.pop()
    lines += [
        "",
        "<details><summary>How the score is computed</summary>",
        "",
        "Commits and reviews in the modules this PR touches, each weighted by a "
        f"{cfg.halflife_days:.0f}-day half-life. A PR that touches several modules adds a "
        "bonus for people with history in every one of them, and for people with history "
        "on both sides of a dependency between a touched module and its neighbours. "
        "People with several reviews waiting rank lower.",
        "</details>",
        # Not shown by GitHub: the run that wrote it, and what tells the next
        # run whom this action asked, and for whom that is not known to have
        # landed.
        "",
        *_closing(outcome, run),
    ]
    return "\n".join(lines)


def _closing(outcome: Requests, run: str | None) -> list[str]:
    """The last lines of a comment: the run that writes it, where it is known,
    and the record. The record has the requests of earlier runs that could not
    be confirmed and that no reading of this run has shown (`waiting`) as not
    confirmed as well: they hold no place on this run, and a later run holds
    one only where it sees the request or a review. Left off, the one written
    over would take them with it, and a review given after this run's last
    reading would count for nothing."""
    return [*([RUN_HEAD + run + RUN_TAIL] if run else []),
            _record_line([login for login in outcome.record if login not in outcome.unresolved],
                         [*outcome.unresolved, *outcome.waiting])]


def _render_stopped(outcome: Requests, ident, what: str, run: str | None = None) -> str:
    """The comment of a run that stopped once it had requested a review, or
    seen an earlier one (`_post_stopped`): no recommendation — it was made
    for the pull request as it was — what became of the requests, and the
    record; `run` as for `_render`."""
    show = ident.display if ident else (lambda login: login)
    # Named without an @: they were told of the request, and a mention would
    # tell them once more.
    at = lambda logins: _join(f"`{show(x)}`" for x in logins)  # noqa: E731
    parts = [f"No recommendation is made on this run: the pull request {what} while the run was at work on it."]
    if outcome.requested:
        parts.append(f"Reviews were requested on it from {at(outcome.requested)}.")
    for logins, reason in _by_reason(outcome.unconfirmed):
        parts.append(f"It is not known whether the review request for {at(logins)} reached GitHub ({reason}).")
    if outcome.reviewed_unsure:
        parts.append(f"It is not known whether the review request for {at(outcome.reviewed_unsure)} reached GitHub "
                     "before they reviewed.")
    return "\n".join([MARKER, "", " ".join(parts), "", *_closing(outcome, run)])


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _join(items) -> str:
    """'a', 'a and b', 'a, b and c'."""
    items = list(items)
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else items[0]


def _modules_line(named: list[str]) -> str:
    """`named`: the modules the PR touches, without `(root)`."""
    if not named:
        return "This PR touches no module: its files are outside every module found in the repository."
    return f"This PR touches {_join(f'`{m}`' for m in named)}."


def _why(c: Candidate) -> str:
    bits = []
    for m, (nc, _cw, nr, _rw) in sorted(
        c.module_detail.items(), key=lambda kv: -(kv[1][1] + kv[1][3])
    ):
        parts = [_count(n, noun) for n, noun in ((nc, "commit"), (nr, "review")) if n]
        if parts:
            bits.append(f"`{m}` " + ", ".join(parts))
    why = " · ".join(bits) or "-"
    if c.coupling > 0:
        why += " · **history in every touched module**"
    if c.seams:
        why += " · on both sides of " + _join(f"`{s}`" for s in c.seams[:2])
    if c.pending:
        why += f" · {_count(c.pending, 'review')} pending"
    return why


def _footer(outcome: Requests, show) -> list[str]:
    at = lambda logins: _join(f"@{show(x)}" for x in logins)  # noqa: E731
    if not outcome.enabled:
        # With a reason of the run's own (see `held`), nothing of who was passed
        # over: nobody was up to be asked.
        return [outcome.held or "No review was requested (`request-reviewers: false`)."]
    parts = []
    if outcome.requested:
        parts.append(("Would request reviews from" if outcome.dry_run else "Reviews requested from")
                     + f" {at(outcome.requested)}.")
    if outcome.already:
        parts.append(f"Already requested: {at(outcome.already)}.")
    if outcome.reviewed:
        parts.append(f"Already reviewed: {at(outcome.reviewed)}.")
    if outcome.asked_before:
        parts.append(f"Asked before on this pull request, and not asked again: {at(outcome.asked_before)}.")
    if outcome.capped:
        parts.append(f"Not asked, as this action asks at most {outcome.budget} reviewers per pull request: "
                     f"{at(outcome.capped)}.")
    for logins, reason in _by_reason(outcome.failed):   # a dry run makes no requests, so none can fail in it
        parts.append(f"Could not request a review from {at(logins)} ({reason}); add {at(logins)} in the Reviewers box.")
    for logins, reason in _by_reason(outcome.unconfirmed):
        parts.append(f"It is not known whether the review request for {at(logins)} reached GitHub ({reason}); "
                     f"add {at(logins)} in the Reviewers box.")
    return [" ".join(parts)] if parts else []


def _by_reason(entries: list[tuple[str, str]]) -> list[tuple[list[str], str]]:
    """(logins, reason) of `entries` for each distinct reason, one sentence
    each, in the order the reasons are first met."""
    by_reason: dict[str, list[str]] = {}
    for login, reason in entries:
        by_reason.setdefault(reason, []).append(login)
    return [(logins, reason) for reason, logins in by_reason.items()]


if __name__ == "__main__":
    raise SystemExit(main())
