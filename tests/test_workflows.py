# SPDX-License-Identifier: Apache-2.0
"""The workflows for repositories that do not allow pull_request_target,
and what makes them safe to run with a write token.

Plain text checks on purpose: no YAML package, and each property guarded here
comes down to individual lines staying as they are. Where a block is short it is
compared as a whole, so that nothing can be added to it: no permission, no
second expression, no step. The lookup step is the one piece of shell in the
files, so it is run as well, under the shell GitHub gives a `run:` block, with a
stand-in for `gh` that answers as the API would and notes down how it was
called. Where jq is installed, the stand-in hands the workflow's own jq filters
the JSON the API answers. (The listing itself, through the real `gh`, is run in
test_gh_integration.py against the stand-in for the API.)
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNAL = "workflow-example-signal.yml"
PRIVILEGED = "workflow-example-workflow-run.yml"
LEGACY = "workflow-example.yml"
BASH = shutil.which("bash")
JQ = shutil.which("jq")
SHA = "0123456789abcdef0123456789abcdef01234567"

# Stands in for `gh api repos/<repository>/actions/runs/<id>` and for the
# listing of the pull requests, and for nothing else: any other call fails.
# What it prints comes from the comma-separated plan in GH_PLAN, one entry per
# call: "!" a failed query, "run" the line GH_RUN holds, "prs" the lines
# GH_PRS holds, "json" the JSON in GH_RUN_JSON or GH_PRS_JSON through the jq
# filter the workflow passes. The arguments of every call go to GH_ARGS, calls
# separated by \036 and words by \037.
STUB_GH = """#!/bin/sh
n=$(cat "$GH_CALLS" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$GH_CALLS"
[ -s "$GH_ARGS" ] && printf '\\036' >> "$GH_ARGS"
for a in "$@"; do printf '%s\\037' "$a" >> "$GH_ARGS"; done
answer=$(printf '%s\\n' "$GH_PLAN" | cut -d, -f"$n")
[ "$answer" = "!" ] && { echo "gh: the query failed (stub)" >&2; exit 1; }
case "$1 $2" in
  "api repos/"*) text=$GH_RUN; json=$GH_RUN_JSON ;;
  "api -X") text=$GH_PRS; json=$GH_PRS_JSON ;;
  *) echo "stub gh: expected 'gh api repos/...' or 'gh api -X GET repos/...', got: $*" >&2; exit 99 ;;
esac
if [ "$answer" = json ]; then
  while [ $# -ge 2 ]; do
    [ "$1" = --jq ] && break
    shift
  done
  printf '%s' "$json" | jq -r "${2:-.}"   # gh prints an answer that is a string raw
else
  printf '%s\\n' "$text"
fi
"""


def _body(name: str) -> list[str]:
    """The workflow minus the "Usage" comment block at its top: what README shows."""
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    while lines and lines[0].startswith("#"):
        lines.pop(0)
    return lines


def _active(name: str) -> list[str]:
    return [line for line in _body(name) if not line.lstrip().startswith("#")]


def _block(lines: list[str], head: str) -> list[str]:
    """`head` and the lines indented deeper than it."""
    depth = len(head) - len(head.lstrip())
    out = [head]
    for line in lines[lines.index(head) + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= depth:
            break
        out.append(line)
    return out


def _top(lines: list[str]) -> list[str]:
    """The keys at column 0."""
    return [line for line in lines if line and not line.startswith(" ")]


def _children(block: list[str]) -> list[str]:
    """Keys one level below the block's head."""
    depth = len(block[0]) - len(block[0].lstrip())
    return [line.strip() for line in block[1:]
            if line.strip() and len(line) - len(line.lstrip()) == depth + 2]


def _run_scripts(block: list[str]) -> list[str]:
    """The lines of every `run: |` in the block."""
    out, depth = [], None
    for line in block:
        if depth is not None:
            if line.strip() and len(line) - len(line.lstrip()) <= depth:
                depth = None
            else:
                out.append(line.strip())
                continue
        if re.search(r"\brun: \|", line):
            depth = len(line) - len(line.lstrip())
    while out and not out[-1]:
        out.pop()
    return out


def _job(name: str, job_id: str) -> list[str]:
    return _block(_active(name), f"  {job_id}:")


def _expressions(lines: list[str]) -> list[str]:
    """What every `${{ … }}` of these lines asks for."""
    text = "\n".join(lines)
    assert text.count("${{") == text.count("}}"), "an expression is broken over lines or not closed"
    return [e.strip() for e in re.findall(r"\$\{\{(.*?)\}\}", text, flags=re.S)]


# ---------- the signal workflow ----------

def test_signal_workflow_has_nothing_a_pull_request_could_take():
    """It is defined by the PR that triggers it, so anything it holds is held
    by whoever opens a PR. Compared as a whole: there is nothing to add — not
    a token, not a permission, not a checkout, not an expression.

    synchronize is one of the types on purpose: the pull request is found again
    by its head commit, so without it a push that lands before the first lookup
    would leave it without a recommendation. So is reopened: one closed and
    opened again is a common way to ask for a run, and nothing else would."""
    assert _active(SIGNAL) == [
        "name: reviewer-signal",
        "",
        "on:",
        "  pull_request:",
        "    types: [opened, ready_for_review, synchronize, reopened]",
        "",
        "permissions: {}",
        "",
        "jobs:",
        "  signal:",
        "    runs-on: ubuntu-latest",
        "    steps:",
        '      - run: echo "reviewer-recommend runs when this workflow completes"',
    ]


# ---------- the workflow with the write token ----------

def test_privileged_workflow_runs_from_the_signal_only_and_only_for_a_pull_request():
    lines = _active(PRIVILEGED)
    assert _top(lines) == ["name: reviewer-recommend", "on:", "permissions: {}", "jobs:"]
    assert "permissions: {}" in lines                  # nothing at the top level
    assert [line for line in lines[lines.index("jobs:") + 1:] if re.fullmatch(r"  \w+:", line)] == \
        ["  find:", "  recommend:"]

    trigger = _block(lines, "on:")
    signal_name = next(line for line in _active(SIGNAL) if line.startswith("name:")).split(":", 1)[1].strip()
    assert [line for line in trigger if line] == ["on:", "  workflow_run:",
                                                 f'    workflows: ["{signal_name}"]', "    types: [completed]"]

    # The `if:` of the first job, as a whole: nothing can be added to it —
    # not a clause that makes it true for any other run, nor a second
    # condition that hides the first. (The second job's is one line, listed
    # among its keys further down.)
    assert _block(_job(PRIVILEGED, "find"), "    if: >-") == [
        "    if: >-",
        "      github.event.workflow_run.event == 'pull_request' &&",
        "      github.event.workflow_run.conclusion == 'success'",
    ]
    assert _children(_job(PRIVILEGED, "find")) == [
        "if: >-", "runs-on: ubuntu-latest", "timeout-minutes: 5", "permissions:", "outputs:", "steps:"]
    assert _children(_job(PRIVILEGED, "recommend")) == [
        "needs: find", "if: needs.find.outputs.number != ''", "runs-on: ubuntu-latest",
        "timeout-minutes: 15", "concurrency:", "permissions:", "steps:"]


def test_each_job_gets_only_what_it_needs_and_the_event_contributes_four_fields():
    find, recommend = _job(PRIVILEGED, "find"), _job(PRIVILEGED, "recommend")
    assert _block(find, "    permissions:")[1:] == ["      actions: read", "      pull-requests: read"]
    assert _block(recommend, "    permissions:")[1:] == ["      contents: read", "      pull-requests: write"]
    assert "uses:" not in "\n".join(find)              # the job that looks the PR up runs nothing else
    assert "run:" not in "\n".join(recommend)          # the job that holds the token runs only the action
    # Everything the two jobs ask for in an expression, each counted. The other
    # two fields of the event are read in the `if:` of the find job, which needs
    # no `${{ }}` and is compared line by line in the test above.
    assert sorted(_expressions(find + recommend)) == sorted([
        "github.event.workflow_run.id",                # set by GitHub; an ID, as the head commit is
        "github.event.workflow_run.head_sha",          # set by GitHub; a PR cannot forge it
        "github.token", "github.repository",
        "steps.pr.outputs.number",
        "needs.find.outputs.number", "needs.find.outputs.number",
        "secrets.GITHUB_TOKEN",
    ])
    assert len(re.findall(r"github\.event", "\n".join(find + recommend))) == 4   # and of the event, nothing else


# The lookup step's script, as the workflow spells it. Compared as a whole:
# nothing can be added to it — not a value read from the event, not a call
# that writes.
LOOKUP_SCRIPT = [
    "[[ \"$HEAD_SHA\" =~ ^[0-9a-f]{40}$ ]] || { echo \"::error::head sha is not a commit SHA\"; exit 1; }",
    "[[ \"$RUN_ID\" =~ ^[1-9][0-9]*$ ]] || { echo \"::error::the run id is not a number\"; exit 1; }",
    "# What the run was: the branch it ran on, the repository its head is",
    "# in, and when it was created. Checked against the event's head commit.",
    "# Fields are separated by a character that is not a blank and that",
    "# none of them can hold: `read` keeps an empty field where it is. Two",
    "# tabs in a row would count as one, and what follows an empty field",
    "# would shift into its place — a pull request whose fork is gone",
    "# names neither the owner nor the repository of its head.",
    "sep=$'\\x1f'",
    "run=$(gh api \"repos/$REPO/actions/runs/$RUN_ID\" \\",
    "--jq '[.head_sha, .head_branch, (.head_repository.full_name // \"\"), .created_at] | map(tostring) | join(\"\\u001f\")') \\",
    "|| { echo \"::error::could not read what run $RUN_ID was\"; exit 1; }",
    "IFS=$sep read -r run_sha branch head_repo created <<< \"$run\" || true",
    "if [[ \"$run_sha\" != \"$HEAD_SHA\" || -z \"$branch\" ]] \\",
    "|| [[ ! \"$head_repo\" =~ ^[^/]+/[^/]+$ ]] \\",
    "|| [[ ! \"$created\" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then",
    "# The repository of the head has to be an owner and a name, and",
    "# nothing more: the listing below is asked for by that owner.",
    "# Said with blanks where the separators were, which the log would not show.",
    "echo \"::error::run $RUN_ID does not say what it ran on; the API answered: ${run//$sep/ }\"",
    "exit 1",
    "fi",
    "stamp() { local d=${1//[^0-9]/}; echo \"${d:0:14}\"; }",
    "lower() { printf '%s' \"$1\" | tr '[:upper:]' '[:lower:]'; }",
    "# Says which pull request started the run, from what the listing",
    "# lists. A candidate has the head commit of the run on the branch the",
    "# run was on, in the repository the run's head is in — the same",
    "# commit on another branch, or in another repository, is another",
    "# pull request's — and was open when the run was created: one opened",
    "# after it, to the second, did not exist to start it. Of the",
    "# candidates, the open ones and the ones closed since the run was",
    "# created may have started it; one closed before it was created was",
    "# not open to. One open and none closed since: that is the one.",
    "# More than one: nothing tells which. None open but one closed",
    "# since: that one, closed or merged in the meantime.",
    "classify() {",
    "local number state oid ref owner name closed opened listed=0",
    "local open=() since=() all=()",
    "while IFS=$sep read -r number state oid ref owner name closed opened; do",
    "[ -n \"$number\" ] || continue",
    "if [[ ! \"$number\" =~ ^[1-9][0-9]*$ || ! \"$state\" =~ ^(OPEN|CLOSED|MERGED)$ ]] \\",
    "|| [[ ! \"$oid\" =~ ^[0-9a-f]{40}$ ]] \\",
    "|| [[ ! \"$opened\" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \\",
    "|| [[ \"$state\" != OPEN && ! \"$closed\" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then",
    "echo \"::error::a line of the listing's answer is not as expected: $number $state $oid $closed $opened\"",
    "return 1",
    "fi",
    "listed=$((listed + 1))",
    "# Opened after the run was created: not the one that started it.",
    "[[ \"$(stamp \"$opened\")\" > \"$(stamp \"$created\")\" ]] && continue",
    "[ \"$oid\" = \"$HEAD_SHA\" ] && [ \"$ref\" = \"$branch\" ] \\",
    "&& [ \"$(lower \"$owner\")/$(lower \"$name\")\" = \"$(lower \"$head_repo\")\" ] || continue",
    "if [ \"$state\" = OPEN ]; then",
    "open+=(\"$number\")",
    "elif [[ \"$(stamp \"$closed\")\" > \"$(stamp \"$created\")\" || \"$(stamp \"$closed\")\" == \"$(stamp \"$created\")\" ]]; then",
    "since+=(\"$number\")",
    "fi",
    "done <<< \"$rows\"",
    "if [ \"${#open[@]}\" = 1 ] && [ \"${#since[@]}\" = 0 ]; then",
    "found=\"number:${open[0]}\"",
    "elif [ \"$((${#open[@]} + ${#since[@]}))\" -gt 1 ]; then",
    "all=(\"${open[@]}\" \"${since[@]}\")",
    "found=\"several:$(printf '%s\\n' \"${all[@]}\" | sort -n | paste -sd, -)\"",
    "elif [ \"${#since[@]}\" = 1 ]; then",
    "found=\"closed:${since[0]}\"",
    "else",
    "found=\"none:$listed\"",
    "fi",
    "}",
    "# Lists the pull requests whose head is the branch the run was on,",
    "# in the repository the run's head is in: open, closed and merged",
    "# alike, from a fork or from a branch of this repository, and from",
    "# a branch that is gone since. Nothing else says which pull",
    "# requests from a fork carry this head. A run names the pull",
    "# request that started it only for one from a branch of this",
    "# repository. The search leaves a pull request from a fork out now",
    "# and then — of twelve closed ones looked at on 2026-11-26, one;",
    "# of twelve in each of two repositories a day later, none — and a",
    "# closed one is just what tells a run made for a pull request",
    "# closed since from another with the same head: left out, that",
    "# other is taken for the one that started the run, and written to.",
    "# Asked once: none found is the normal answer once the author",
    "# pushed again — the head has moved on, and that push starts a run",
    "# of its own — and a listing that failed fails this step, for it",
    "# must not read as \"no pull request\".",
    "rows=$(gh api -X GET \"repos/$REPO/pulls\" -f \"head=${head_repo%%/*}:$branch\" -f state=all -f per_page=100 \\",
    "--paginate \\",
    "--jq '.[] | [.number, (if .state == \"open\" then \"OPEN\" elif .merged_at != null then \"MERGED\" else \"CLOSED\" end), .head.sha, .head.ref, (.head.repo.owner.login // \"\"), (.head.repo.name // \"\"), (.closed_at // \"\"), (.created_at // \"\")] | map(tostring) | join(\"\\u001f\")') \\",
    "|| { echo \"::error::could not list the pull requests whose head is the branch the run was on\"; exit 1; }",
    "classify",
    "PR=",
    "case \"$found\" in",
    "number:*) PR=${found#number:} ;;",
    "several:*) list=${found#several:}; echo \"several pull requests have the head commit of the run on the branch the run was on: #${list//,/, #}. Open, or closed since the run was created: nothing tells which one started it, nothing to recommend\" ;;",
    "closed:*) echo \"the pull request with the head commit of the run on the branch the run was on (#${found#closed:}) was closed after the run was created: nothing to recommend\" ;;",
    "none:*) echo \"no open pull request that was open when the run was created has the head commit of the run on the branch the run was on, among the ${found#none:} the listing listed: nothing to recommend\" ;;",
    "*) echo \"::error::unexpected answer: $found\"; exit 1 ;;",
    "esac",
    "echo \"number=$PR\" >> \"$GITHUB_OUTPUT\"",
]

# What the lookup hands `gh`: the run first, then the listing. Fields are joined
# by \x1f, written as jq writes it: a tab would not do, as `read` counts two in
# a row as one and drops the empty field between them (run the lookup, below).
RUN_ID = "123"
RUN_ARGV = ["api", f"repos/o/r/actions/runs/{RUN_ID}", "--jq",
            '[.head_sha, .head_branch, (.head_repository.full_name // ""), .created_at] | map(tostring) | join("\\u001f")']
LIST_JQ = ('.[] | [.number, (if .state == "open" then "OPEN" elif .merged_at != null then "MERGED" else "CLOSED" end), '
           '.head.sha, .head.ref, (.head.repo.owner.login // ""), (.head.repo.name // ""), (.closed_at // ""), '
           '(.created_at // "")] | map(tostring) | join("\\u001f")')


def _list_argv(owner="someone", branch="feature/x"):
    """The listing as the lookup asks for it: this repository's pull requests,
    in every state, whose head is `owner:branch`, all of them, eight fields."""
    return ["api", "-X", "GET", "repos/o/r/pulls", "-f", f"head={owner}:{branch}", "-f", "state=all",
            "-f", "per_page=100", "--paginate", "--jq", LIST_JQ]


LIST_ARGV = _list_argv()


def _lookup_step() -> list[str]:
    """The find job's step that looks the pull request up, from the file as it
    is: the comments of its script are part of the script, and are compared
    with the rest."""
    return _block(_body(PRIVILEGED), "      - name: Find the pull request")


def test_head_commit_and_run_id_reach_the_shell_through_env_and_are_checked_before_use():
    lookup = _lookup_step()
    assert _children(lookup) == ["id: pr", "env:", "run: |"]   # no permissions, no `continue-on-error`, …
    assert _block(lookup, "        env:")[1:] == [
        "          GH_TOKEN: ${{ github.token }}",
        "          REPO: ${{ github.repository }}",
        "          RUN_ID: ${{ github.event.workflow_run.id }}",
        "          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}",
    ]
    assert _run_scripts(lookup) == LOOKUP_SCRIPT
    script = "\n".join(LOOKUP_SCRIPT)
    # gh is piped nowhere and is only ever asked inside `$(...)`: under the
    # default shell (no pipefail) a failed query that were piped would end as
    # "no pull request" and skip the recommendation with a green run.
    assert "| head" not in script and "| tail" not in script
    code = "\n".join(line for line in LOOKUP_SCRIPT if not line.startswith("#"))
    assert re.findall(r"\bgh\b", code) == ["gh", "gh"]     # the run, then the listing: nothing else is asked
    assert code.count("$(gh api") == 2                     # each inside `$(...)`, where its failing is seen
    assert "sleep" not in code and "pr list" not in code and "--search" not in code


def test_no_expression_is_interpolated_into_a_shell_script():
    """Values from the event reach the shell through env: or not at all."""
    for job_id in ("find", "recommend"):
        assert "${{" not in "\n".join(_run_scripts(_job(PRIVILEGED, job_id)))


def test_the_job_that_writes_waits_for_the_number_and_runs_the_action_only():
    find, recommend = _job(PRIVILEGED, "find"), _job(PRIVILEGED, "recommend")
    assert _block(find, "    steps:")[1] == "      - name: Find the pull request"
    assert len([line for line in find if line.strip().startswith("- ")]) == 1      # the only step
    assert _block(find, "    outputs:")[1:] == ["      number: ${{ steps.pr.outputs.number }}"]
    step = _block(recommend, "      - uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA")
    assert [line for line in recommend if line.strip().startswith("- ")] == [step[0]]   # the only step
    assert [line for line in step[1:] if line] == [
        "        with:",
        "          github-token: ${{ secrets.GITHUB_TOKEN }}",
        "          pull-request-number: ${{ needs.find.outputs.number }}",
    ]


def test_runs_of_one_pull_request_take_turns():
    """Two runs that overlap could both find no comment yet and each post one."""
    for name, job_id, key in ((PRIVILEGED, "recommend", "${{ needs.find.outputs.number }}"),
                              (LEGACY, "recommend", "${{ github.event.pull_request.number }}")):
        block = _block(_job(name, job_id), "    concurrency:")
        assert block[1:] == [f"      group: reviewer-recommend-{key}", "      cancel-in-progress: false"]


# ---------- the pull_request_target example ----------

def test_pull_request_target_example_waits_for_a_ready_pull_request_and_runs_the_action_only():
    lines = _active(LEGACY)
    assert _top(lines) == ["name: reviewer-recommend", "on:", "permissions:", "jobs:"]
    assert [line for line in _block(lines, "on:") if line] == [
        "on:", "  pull_request_target:", "    types: [opened, ready_for_review, reopened]"]
    assert [line for line in _block(lines, "permissions:") if line] == [
        "permissions:", "  contents: read", "  pull-requests: write"]
    job = _block(lines, "  recommend:")
    assert _children(job) == ["if: github.event.pull_request.draft == false", "runs-on: ubuntu-latest",
                              "timeout-minutes: 15", "concurrency:", "steps:"]
    # The vendored form is in the file as comments only. Checked out without
    # `ref:`, it would read the action from the PR's merge commit, in the job
    # that holds the token.
    assert "checkout" not in "\n".join(job) and "run:" not in "\n".join(job)
    step = _block(job, "      - uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA")
    assert [line.strip() for line in job if line.strip().startswith("- ")] == [step[0].strip()]
    assert [line for line in step[1:] if line] == ["        with:", "          github-token: ${{ secrets.GITHUB_TOKEN }}"]
    # Of the event, the draft flag in the `if:` and the number in the name of
    # the concurrency group, and nothing else.
    assert sorted(_expressions(lines)) == ["github.event.pull_request.number", "secrets.GITHUB_TOKEN"]
    assert len(re.findall(r"github\.event", "\n".join(lines))) == 2


# ---------- the lookup step, run ----------

NOT_FOUND = "number=\n"
CREATED = "2026-11-26T12:00:00Z"        # when the signal run was created
BEFORE = "2026-11-26T11:59:59Z"         # closed before that: not open when the run started
AFTER = "2026-11-26T12:00:01Z"          # closed after that: may have started it
OPENED = "2026-11-25T12:00:00Z"         # opened the day before: existed when the run was created
LATER = "2026-11-26T12:00:01Z"          # opened after that: did not exist to start the run
OTHER = "f" * 40                        # another head commit


SEP = "\x1f"      # between the fields of a line, as the lookup reads them


def _row(number, state, head, branch="feature/x", repo="someone/fork", closed="", opened=OPENED):
    """A line of what the listing prints for a pull request: its number, state
    (OPEN, CLOSED or MERGED, as the filter writes it), head commit, branch,
    the owner and the name of the head repository (neither for one whose fork
    is gone), when it was closed (nothing while it is open), and when it was
    opened."""
    owner, name = repo.split("/")
    return SEP.join([str(number), state, head, branch, owner, name, closed, opened])


def _run_row(sha=SHA, branch="feature/x", repo="someone/fork", created=CREATED):
    """A line of what the API prints for the run: its head commit, its branch,
    the repository of its head, and when it was created."""
    return SEP.join([sha, branch, repo, created])


RUN = _run_row()

NONE = ("no open pull request that was open when the run was created has the head commit of the run on the branch the run was on, "
        "among the {listed} the listing listed: nothing to recommend")
SEVERAL = ("several pull requests have the head commit of the run on the branch the run was on: #8, #42. "
           "Open, or closed since the run was created: nothing tells which one started it, nothing to recommend")
CLOSED = ("the pull request with the head commit of the run on the branch the run was on (#8) "
          "was closed after the run was created: nothing to recommend")


def _run_lookup(tmp_path, plan, head_sha=SHA, run_id=RUN_ID, run=RUN, prs="", run_json="", prs_json=""):
    """Run the lookup step's script the way GitHub runs a `run:` block that names
    no shell — `bash -e` — with the stand-in for `gh` ahead in PATH, and with
    no other command it could call. Returns the process, what was written to
    GITHUB_OUTPUT, and the arguments of every `gh` call. `plan` says what each
    call is answered with, one entry per call (STUB_GH); `run` is what the API
    prints for the run, `prs` what the listing prints."""
    script = tmp_path / "lookup.sh"
    script.write_text("\n".join(_run_scripts(_lookup_step())) + "\n",
                      encoding="utf-8")
    calls, argv = tmp_path / "calls", tmp_path / "argv"
    (tmp_path / "gh").write_text(STUB_GH, encoding="utf-8")
    (tmp_path / "gh").chmod(0o755)
    output = tmp_path / "output"
    proc = subprocess.run(
        [BASH, "-e", str(script)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GH_PLAN": plan, "GH_CALLS": str(calls), "GH_ARGS": str(argv),
             "GH_RUN": run, "GH_PRS": prs, "GH_RUN_JSON": run_json, "GH_PRS_JSON": prs_json,
             "GH_TOKEN": "t", "REPO": "o/r", "RUN_ID": run_id, "HEAD_SHA": head_sha, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True,
    )
    noted = argv.read_text(encoding="utf-8") if argv.exists() else ""
    return proc, output.read_text(encoding="utf-8") if output.exists() else "", \
        [call.split("\x1f")[:-1] for call in noted.split("\x1e")] if noted else []


def _said(proc) -> list[str]:
    """What the step printed, line by line."""
    return proc.stdout.rstrip("\n").split("\n") if proc.stdout else []


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("prs, listed", [
    ("", 0),                                    # nothing has that head any more
    (_row(42, "OPEN", OTHER), 1),               # pushed to again: listed, with the head it has now
])
def test_lookup_asks_once_and_says_when_no_pull_request_is_found(tmp_path, prs, listed):
    """The listing is the API's own, not an index of it, and is asked once.
    None found is the normal answer once the author pushed again: the head of
    the pull request has moved on, and that push starts a run of its own. What
    is said is how many were listed, so that a listing that came back short
    would show, and not read as "the author pushed again"."""
    proc, output, argv = _run_lookup(tmp_path, "run,prs", prs=prs)
    assert (proc.returncode, output) == (0, NOT_FOUND)
    assert _said(proc) == [NONE.format(listed=listed)] and proc.stderr == ""
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_reads_the_run_first_and_then_lists_by_its_head(tmp_path):
    proc, output, argv = _run_lookup(tmp_path, "run,prs", prs=_row(42, "OPEN", SHA))
    assert (proc.returncode, output, proc.stdout, proc.stderr) == (0, "number=42\n", "", "")
    # The run by its number; then this repository's pull requests in every
    # state whose head is the branch the run was on, in the repository of that
    # head: all of them, eight fields.
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("branch, repo", [
    ("feature/x", "someone/fork"),
    ("feature/x#1?*&=(1)", "someone/fork"),         # passed as it is, as one argument, whatever it holds
    ("feature/x y", "someone/fork"),
    ("dependabot/npm_and_yarn/dir/pkg-1.2.3", "an-org/fork"),
    ("x", "acme/widgets"),                          # from a branch of this repository
])
def test_lookup_asks_for_the_head_the_run_names(tmp_path, branch, repo):
    """The head asked for is the owner of the repository the run's head is in,
    and the branch the run was on — both as the run names them."""
    proc, output, argv = _run_lookup(tmp_path, "run,prs", run=_run_row(branch=branch, repo=repo),
                                     prs=_row(42, "OPEN", SHA, branch=branch, repo=repo))
    assert (proc.returncode, output) == (0, "number=42\n")
    assert argv == [RUN_ARGV, _list_argv(owner=repo.split("/")[0], branch=branch)]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("rows, written, said", [
    (_row(42, "OPEN", SHA), "number=42\n", []),
    # The head commit alone is not enough: it has to be on the branch the run
    # was on, in the repository the run's head is in. Each line is checked for
    # it, whatever the listing was asked for.
    (_row(42, "OPEN", SHA, branch="feature/y"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "OPEN", SHA, repo="someone/other-fork"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "OPEN", SHA, repo="other/fork"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "OPEN", SHA, repo="SomeOne/Fork"), "number=42\n", []),          # GitHub does not mind the case
    # … and it has to have been open when the run was created. Another pull
    # request can carry the same head commit: on another branch of the same fork,
    # or from the fork into another repository. One opened after the run did not
    # exist to start it, and is left out whatever its state.
    (_row(42, "OPEN", SHA, opened=LATER), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "OPEN", SHA, opened=CREATED), "number=42\n", []),                # opened in the second the run
    (_row(42, "CLOSED", SHA, closed=AFTER, opened=LATER), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(8, "CLOSED", SHA, closed=AFTER, opened=CREATED), NOT_FOUND, [CLOSED]),
    # The one that started the run was closed in the meantime, and another pull
    # request carries the same head, opened after the run. Both are listed. The
    # closed one is the one found — nothing to recommend — and the other is not
    # taken for it, in whatever order they come.
    (_row(8, "CLOSED", SHA, closed=AFTER) + "\n" + _row(42, "OPEN", SHA, opened=LATER), NOT_FOUND, [CLOSED]),
    (_row(42, "OPEN", SHA, opened=LATER) + "\n" + _row(8, "CLOSED", SHA, closed=AFTER), NOT_FOUND, [CLOSED]),
    # One opened after the run is left out whatever its state. Open, it must
    # not make two out of the one that started the run: it is left out for when
    # it was opened, not for another head commit.
    (_row(7, "OPEN", SHA, opened=LATER) + "\n" + _row(42, "OPEN", SHA), "number=42\n", []),
    (_row(42, "OPEN", SHA) + "\n" + _row(7, "OPEN", SHA, opened=LATER), "number=42\n", []),
    # Listed, and not this pull request: another head commit on the branch.
    # Blank lines are skipped.
    ("\n" + _row(7, "OPEN", OTHER) + "\n" + _row(8, "OPEN", SHA, branch="feature/y")
     + "\n" + _row(42, "OPEN", SHA) + "\n\n", "number=42\n", []),
    # A pull request whose fork is gone names neither the owner nor the repository
    # of its head: two empty fields in the middle of the line, which stay where
    # they are. Closed before the run was created, it is no candidate — and, of
    # another head, it must not fail the lookup of the one that is.
    (_row(7, "CLOSED", OTHER, repo="/", closed=BEFORE) + "\n" + _row(42, "OPEN", SHA), "number=42\n", []),
    (_row(7, "MERGED", OTHER, repo="/", closed=BEFORE) + "\n" + _row(42, "OPEN", SHA), "number=42\n", []),
    (_row(7, "CLOSED", SHA, repo="/", closed=AFTER) + "\n" + _row(42, "OPEN", SHA), "number=42\n", []),
    (_row(7, "CLOSED", SHA, repo="/", closed=AFTER), NOT_FOUND, [NONE.format(listed=1)]),
    # Several may have started the run: two that are open —
    (_row(8, "OPEN", SHA) + "\n" + _row(42, "OPEN", SHA), NOT_FOUND, [SEVERAL]),
    # — or one open and one closed since the run was created, as when the pull
    # request that started the run was closed before the lookup came round and
    # another has the same head. Neither is written to.
    (_row(42, "OPEN", SHA) + "\n" + _row(8, "CLOSED", SHA, closed=AFTER), NOT_FOUND, [SEVERAL]),
    (_row(42, "OPEN", SHA) + "\n" + _row(8, "MERGED", SHA, closed=CREATED), NOT_FOUND, [SEVERAL]),
    # One closed before the run was created was not open to start it.
    (_row(42, "OPEN", SHA) + "\n" + _row(8, "CLOSED", SHA, closed=BEFORE), "number=42\n", []),
    (_row(42, "OPEN", SHA) + "\n" + _row(8, "MERGED", SHA, closed="2026-11-25T12:00:01Z"), "number=42\n", []),
    # None open and one closed since: that is the one, closed or merged in the
    # meantime. Nothing to recommend.
    (_row(8, "CLOSED", SHA, closed=AFTER), NOT_FOUND, [CLOSED]),
    (_row(8, "MERGED", SHA, closed=AFTER), NOT_FOUND, [CLOSED]),
    # None open, none closed since: not found.
    (_row(8, "CLOSED", SHA, closed=BEFORE), NOT_FOUND, [NONE.format(listed=1)]),
])
def test_lookup_takes_a_pull_request_only_when_it_is_the_one_that_started_the_run(tmp_path, rows, written, said):
    proc, output, argv = _run_lookup(tmp_path, "run,prs", prs=rows)
    assert (proc.returncode, output) == (0, written)
    assert argv == [RUN_ARGV, LIST_ARGV]                 # the run and the listing, each once
    assert _said(proc) == said and proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("run", [
    _run_row(OTHER),                                     # not the commit the event named
    _run_row(repo=""),                                   # the repository of the head is not named
    _run_row(repo="fork"),                               # by its name only: not by its owner, from whom the head is asked for
    _run_row(repo="someone/"),                           # … nor without a name
    _run_row(repo="/fork"),
    _run_row(repo="someone/fork/extra"),                 # … nor as more than an owner and a name
    _run_row(branch=""),                                 # the branch is not named
    _run_row(created=""),                                # no creation time: closed ones could not be told apart
    _run_row(created="2026-11-26 12:00:00 GMT"),
    "",
    "only one field",
])
def test_lookup_fails_when_the_run_does_not_say_what_it_ran_on(tmp_path, run):
    """The branch, the repository and the creation time are what tell the pull
    request that started the run from another with the same head commit.
    Without them none is taken: a blank there must not read as "matches
    everything", nor as "no pull request"."""
    proc, output, argv = _run_lookup(tmp_path, "run", run=run)
    assert proc.returncode != 0 and output == ""
    # What was answered, with a blank where each separator was: that character
    # itself would not show in a log.
    assert _said(proc) == [f"::error::run {RUN_ID} does not say what it ran on; the API answered: {run.replace(SEP, ' ')}"]
    assert "\x1f" not in proc.stdout + proc.stderr
    assert argv == [RUN_ARGV]                           # the listing was not even made


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_run_cannot_be_read(tmp_path):
    proc, output, argv = _run_lookup(tmp_path, "!")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [f"::error::could not read what run {RUN_ID} was"]
    assert "the query failed" in proc.stderr and argv == [RUN_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("run_id", ["abc", "", "0", "0123", "-5", "1 2", "12; echo pwned"])
def test_lookup_stops_at_a_run_id_that_is_not_a_number(tmp_path, run_id):
    proc, output, argv = _run_lookup(tmp_path, "run", run_id=run_id)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::the run id is not a number"]
    assert argv == [] and "pwned" not in proc.stdout + proc.stderr   # it was passed to nothing


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_stops_at_a_head_that_is_not_a_commit_sha(tmp_path):
    proc, output, argv = _run_lookup(tmp_path, "run", head_sha="abc; echo pwned")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::head sha is not a commit SHA"]
    assert argv == [] and "pwned" not in proc.stdout + proc.stderr   # it was passed to nothing


def _not_as_expected(row: str) -> str:
    """What the step says about a line of the listing it cannot read."""
    fields = row.split(SEP) + [""] * 8
    return "::error::a line of the listing's answer is not as expected: " + " ".join(
        [fields[0], fields[1], fields[2], fields[6], fields[7]])


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("row", [
    _row("x", "OPEN", SHA),                             # not a number
    _row("042", "OPEN", SHA),
    _row(0, "OPEN", SHA),
    _row(42, "open", SHA),                              # not one of the three the filter writes
    _row(42, "LOCKED", SHA),
    _row(42, "OPEN", "abc"),                            # not a commit SHA
    _row(42, "OPEN", SHA[:-1]),
    _row(42, "CLOSED", SHA),                            # closed, and no time given
    _row(42, "MERGED", SHA, closed="yesterday"),
    # When it was opened tells the pull request that started the run from one
    # opened after it. Asked of open and closed pull requests alike.
    _row(42, "OPEN", SHA, opened=""),                   # no creation time
    _row(42, "CLOSED", SHA, closed=AFTER, opened=""),
    _row(42, "OPEN", SHA, opened="2026-11-26 12:00:00 GMT"),
    _row(42, "CLOSED", SHA, closed=AFTER, opened="yesterday"),
    "42" + SEP + "OPEN",                                # fields missing altogether
])
def test_lookup_fails_when_a_line_of_the_listing_is_not_as_expected(tmp_path, row):
    """Each line is checked before it is counted. A shape the step does not
    know is neither "a pull request that does not match" nor "none found":
    either would skip a recommendation and leave a green run. A line that
    would match is not taken because of it."""
    proc, output, argv = _run_lookup(tmp_path, "run,prs", prs=row + "\n" + _row(8, "OPEN", SHA))
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [_not_as_expected(row)]
    assert argv == [RUN_ARGV, LIST_ARGV]                # asked once


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_listing_fails(tmp_path):
    """A failed listing must not read as "no pull request": that would skip the
    recommendation and leave a green run. It is not asked again: the run fails
    where all can see, and can be run again."""
    proc, output, argv = _run_lookup(tmp_path, "run,!")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::could not list the pull requests whose head is the branch the run was on"]
    assert "the query failed" in proc.stderr and argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
def test_lookup_reads_through_the_jq_filters_it_passes_to_gh(tmp_path):
    """The two jq filters as the workflow writes them, run by jq on the JSON the
    API answers. The listing's filter turns what the API says of a pull request
    into the line the step reads: a merged one says MERGED, a closed one CLOSED;
    fields the API leaves out come back as empty strings, each in its place.
    A pull request whose head repository is not named is no candidate, open or
    closed, and does not fail the lookup either. Nor is one opened after the
    run was created."""
    of_the_head = {"owner": {"login": "someone"}, "name": "fork"}
    run_json = json.dumps({"id": int(RUN_ID), "head_sha": SHA, "head_branch": "feature/x", "event": "pull_request",
                           "head_repository": {"full_name": "someone/fork", "owner": {"login": "someone"}},
                           "created_at": CREATED})

    def listed(number, state, sha, repo, closed_at=None, created_at=OPENED, merged_at=None):
        """A pull request as the listing gives it."""
        return {"number": number, "state": state, "merged_at": merged_at, "closed_at": closed_at,
                "created_at": created_at, "head": {"sha": sha, "ref": "feature/x", "repo": repo}}

    prs = [
        listed(7, "closed", OTHER, of_the_head, closed_at=AFTER),
        listed(8, "open", SHA, None),
        listed(9, "closed", OTHER, None, closed_at=AFTER),
        listed(10, "closed", SHA, None, closed_at=AFTER, merged_at=AFTER),
        listed(11, "open", SHA, of_the_head, created_at=LATER),
        listed(42, "open", SHA, of_the_head),
    ]
    prs_json = json.dumps(prs)
    lines = subprocess.run([JQ, "-r", LIST_JQ], input=prs_json, capture_output=True, text=True, check=True).stdout
    assert lines.split("\n")[:-1] == [
        _row(7, "CLOSED", OTHER, closed=AFTER),
        _row(8, "OPEN", SHA, repo="/"),
        _row(9, "CLOSED", OTHER, repo="/", closed=AFTER),
        _row(10, "MERGED", SHA, repo="/", closed=AFTER),
        _row(11, "OPEN", SHA, opened=LATER),
        _row(42, "OPEN", SHA),
    ]
    proc, output, argv = _run_lookup(tmp_path, "json,json", run_json=run_json, prs_json=prs_json)
    assert (proc.returncode, output) == (0, "number=42\n") and argv == [RUN_ARGV, LIST_ARGV]
    assert proc.stdout == ""


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
def test_lookup_fails_when_the_run_does_not_name_the_repository_of_its_head(tmp_path):
    """The one empty field that is not allowed: with the repository of the
    head unknown, every pull request with the head commit would pass for a
    candidate. Read as a tab-separated line, the creation time shifted into
    its place and the run failed for that instead; it fails for this."""
    run_json = json.dumps({"id": int(RUN_ID), "head_sha": SHA, "head_branch": "feature/x", "event": "pull_request",
                           "head_repository": None, "created_at": CREATED})
    proc, output, argv = _run_lookup(tmp_path, "json", run_json=run_json)
    assert proc.returncode != 0 and output == "" and argv == [RUN_ARGV]
    assert _said(proc) == [f"::error::run {RUN_ID} does not say what it ran on; "
                           f"the API answered: {_run_row(repo='').replace(SEP, ' ')}"]


def test_the_action_is_pinned_and_gets_the_number_it_was_given():
    """Every `uses:` of the two examples, in the lines that run and in the
    commented-out vendored form alike, is a commit or a path into the repository."""
    pinned = r"[\w.-]+/[\w.-]+@[0-9a-f]{40}|OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA|\./[\w./-]+"
    for name in (PRIVILEGED, LEGACY):
        for ref in re.findall(r"uses:\s*(\S+)", "\n".join(_body(name))):
            assert re.fullmatch(pinned, ref), f"{name}: {ref}"


def _vendored_steps(name: str) -> list[list[str]]:
    """The steps an example shows commented out, each as it would read without
    its `#`: the step, and what is indented under it."""
    out: list[list[str]] = []
    for line in _body(name):
        m = re.match(r"^\s*# (- .*)$", line)
        if m:
            out.append([m.group(1)])
        elif out and re.match(r"^\s*#\s{3,}\S", line):   # under a commented step, past its level
            out[-1].append(re.sub(r"^\s*#\s*", "", line))
    return out


def test_the_vendored_form_is_comments_only_and_gets_what_the_remote_step_gets():
    """For whoever copies the vendored form. Under pull_request_target the local
    action is read from the commit the job checks out, so the form there names
    `ref:`: the PR's base commit. Under workflow_run the job runs from the
    default branch and a checkout without `ref:` takes the commit of the run; a
    branch name there would follow the tip the branch has when the job starts.
    Both pass the action what the remote step next to them passes."""
    own = re.search(r"uses:\s*(actions/checkout@[0-9a-f]{40})",
                    (ROOT / "action.yml").read_text(encoding="utf-8")).group(1)
    for name, ref, inputs in (
        (LEGACY, ["ref: ${{ github.event.pull_request.base.sha }}"],
         ["github-token: ${{ secrets.GITHUB_TOKEN }}"]),
        (PRIVILEGED, [],
         ["github-token: ${{ secrets.GITHUB_TOKEN }}", "pull-request-number: ${{ needs.find.outputs.number }}"]),
    ):
        job = _job(name, "recommend")                 # the lines that run
        assert "checkout" not in "\n".join(job)      # nothing of the vendored form is among them
        steps = _vendored_steps(name)
        assert [step[0] for step in steps] == [f"- uses: {own}  # v4", "- uses: ./.github/actions/reviewer-recommender"]
        assert steps[0][1:] == ["with:", *ref, "fetch-depth: 0", "persist-credentials: false"]
        assert steps[1][1:] == ["with:", *inputs]
        remote = _block(job, "      - uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA")
        assert [line.strip() for line in remote[1:] if line.strip() and not line.strip().startswith("#")] == \
            ["with:", *inputs]


def test_every_checkout_shown_for_the_vendored_form_is_pinned_to_the_commit_action_yml_pins():
    """Its checkout runs in the job that holds the token, so it is held to the
    commit `action.yml` holds itself to — in the examples, and on the page."""
    own = re.search(r"uses:\s*(actions/checkout@[0-9a-f]{40})",
                    (ROOT / "action.yml").read_text(encoding="utf-8")).group(1)
    shown = [(name, line) for name in (PRIVILEGED, LEGACY) for line in _body(name) if "uses: actions/checkout@" in line]
    shown += [("README.md", line) for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
              if "uses: actions/checkout@" in line]
    # Once per form shown: the vendored step of each example, and on the page the
    # two pull_request_target blocks, the listener with that step in comments,
    # and the block of the vendored step itself.
    assert [name for name, _ in shown] == [PRIVILEGED, LEGACY, "README.md", "README.md", "README.md"]
    for _, line in shown:
        assert re.search(rf"uses:\s*{own}(\s|$)", line), line


def _plain(block: str) -> list[str]:
    """A workflow block without what does not run: comment lines, a comment at
    the end of a line, blank lines, indentation."""
    out = []
    for line in block.splitlines():
        line = (re.split(r"\s+#", line, maxsplit=1)[0] if "#" in line else line).strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def _readme_blocks() -> list[str]:
    return re.findall(r"```yaml\n(.*?)\n```", (ROOT / "README.md").read_text(encoding="utf-8"), flags=re.S)


def test_readme_shows_the_two_workflows_as_they_are():
    shown = _readme_blocks()
    for name in (SIGNAL, PRIVILEGED):
        assert shown.count("\n".join(_body(name))) == 1, f"README.md does not show {name} as it is, once"


def test_readme_shows_the_pull_request_target_example_as_it_is():
    """That one is shown shortened, with remarks at the ends of its lines: what
    runs is the same, line for line."""
    remote, vendored, *_ = _readme_blocks()
    assert _plain(remote) == _plain("\n".join(_body(LEGACY)))
    assert _plain(vendored)[1:] == _plain("\n".join(line for step in _vendored_steps(LEGACY) for line in step))
    assert _plain(vendored)[:1] == ["steps:"]


def test_readme_shows_the_vendored_form_for_workflow_run_as_the_example_does():
    *_, listener_vendored = _readme_blocks()
    assert _plain(listener_vendored)[1:] == _plain("\n".join(line for step in _vendored_steps(PRIVILEGED) for line in step))
    assert _plain(listener_vendored)[:1] == ["steps:"] and "ref:" not in _plain(listener_vendored)
