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

    synchronize is one of the types on purpose: only an event starts a signal
    run, and only a signal run a recommendation. Without it, a pull request
    pushed to after it was opened would have one run — for the head it was
    opened with — and a later push would bring no recommendation at all. So is
    reopened: one closed and opened again is a common way to ask for a run, and
    nothing else would."""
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
    "time_re='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'",
    "stamp() { local d=${1//[^0-9]/}; echo \"${d:0:14}\"; }",
    "lower() { printf '%s' \"$1\" | tr '[:upper:]' '[:lower:]'; }",
    "# Times are told apart digit by digit, as numbers are, and that puts two",
    "# in order only where both are times there are. So each is asked to be in",
    "# the calendar as well: the month, the day — February's by the year —, and",
    "# the hour, the minute and the second each within its range. Left to its",
    "# shape alone, `2026-13-45T25:61:61Z` would pass for a time later than",
    "# every other, and a pull request opened at it for one opened after every",
    "# run. Asked in a condition, where its failing is seen and ends nothing.",
    "in_calendar() {",
    "local t=${1//[^0-9]/}",
    "local y=$((10#${t:0:4})) m=$((10#${t:4:2})) d=$((10#${t:6:2})) days",
    "[ \"$m\" -ge 1 ] && [ \"$m\" -le 12 ] && [ \"$d\" -ge 1 ] || return 1",
    "[ \"${t:8:2}\" -le 23 ] && [ \"${t:10:2}\" -le 59 ] && [ \"${t:12:2}\" -le 59 ] || return 1",
    "case $m in",
    "2) if [ $((y % 4)) -eq 0 ] && { [ $((y % 100)) -ne 0 ] || [ $((y % 400)) -eq 0 ]; }; then days=29; else days=28; fi ;;",
    "4|6|9|11) days=30 ;;",
    "*) days=31 ;;",
    "esac",
    "[ \"$d\" -le \"$days\" ]",
    "}",
    "# A branch name as git allows one (git check-ref-format): no blank,",
    "# none of ~ ^ : ? * [ \\, no \"..\", no \"@{\", no part that starts with a",
    "# dot or ends in \".lock\", no slash at either end nor two in a row, and",
    "# not ending in a dot (\"@\" alone is one: refs/heads/@ is a name git",
    "# allows). Nor a control character, which the jq",
    "# filters below refuse in every field before this is asked. (The",
    "# blank is spelled out: a class such as [:space:] takes in other",
    "# characters as well in some locales, which git allows.) A name that",
    "# is not one is no branch the run was on, nor one to tell from it:",
    "# told from the run's by the letter, a name with a blank at its end",
    "# would leave the pull request out as one of another branch.",
    "ref_ok() {",
    "case $1 in",
    "''|*' '*|*[~^:?*\\\\[]*|*..*|*'@{'*|/*|*/|*//*|*.|*.lock|*.lock/*|.*|*/.*) return 1 ;;",
    "esac",
    "}",
    "owner_re='^[A-Za-z0-9_-]+$'      # what an account's login is made of (_ in those of managed users)",
    "name_re='^[A-Za-z0-9._-]+$'      # what the name of a repository is made of",
    "# Each field comes as the API gives it or not at all: a string as it",
    "# is, a missing one as empty, anything else makes jq fail. Written",
    "# out as text instead, a number or an object would pass for a name: a",
    "# branch called \"null\" would be looked for, and found. A string with",
    "# a control character in it makes jq fail as well: a line break",
    "# would end the record there, and what follows it would not be read",
    "# — nor would the separator, in a field, be told from one.",
    "run=$(gh api \"repos/$REPO/actions/runs/$RUN_ID\" \\",
    "--jq 'def text: if type == \"string\" then (if any(explode[]; . < 32 or . == 127) then error(\"a control character\")",
    "else . end) elif . == null then \"\" else error(\"not a string\") end;",
    "[(.head_sha | text), (.head_branch | text), (.head_repository.full_name | text), (.created_at | text)] | join(\"\\u001f\")') \\",
    "|| { echo \"::error::could not read what run $RUN_ID was\"; exit 1; }",
    "IFS=$sep read -r run_sha branch head_repo created <<< \"$run\" || true",
    "if [[ \"$run_sha\" != \"$HEAD_SHA\" ]] || ! ref_ok \"$branch\" \\",
    "|| [[ ! \"$head_repo\" =~ ^[A-Za-z0-9_-]+/[A-Za-z0-9._-]+$ ]] \\",
    "|| [[ ! \"$created\" =~ $time_re ]] || ! in_calendar \"$created\"; then",
    "# The repository of the head has to be an owner and a name, and",
    "# nothing more: the listing below is asked for by that owner.",
    "# Said with blanks where the separators were, which the log would not show.",
    "echo \"::error::run $RUN_ID does not say what it ran on; the API answered: ${run//$sep/ }\"",
    "exit 1",
    "fi",
    "# Says which pull request started the run, from what the listing",
    "# lists. It was started by a pull request that was open, on the branch",
    "# the run was on, when the run was created. Of the pull requests on",
    "# that branch, one opened after the run was created did not exist to",
    "# start it, and one closed before was not open to; every other is",
    "# kept as a candidate, whatever head it has now: the listing gives",
    "# the head as it is now, and the one that started the run may have",
    "# been pushed to, or closed, since. Gone by its head, a later pull",
    "# request with the run's head commit on the same branch would pass",
    "# for it, and be written to. A head in another repository than the",
    "# run's is another pull request's, and is left out. One whose head",
    "# repository is not named — its fork may be gone since — may be the",
    "# one's: it is counted, and not taken for it. One candidate, with the head",
    "# commit of the run and its repository named: that is the one. More",
    "# than one: nothing tells which. None with the head commit of the run:",
    "# nothing to recommend, as the one that started it was pushed to since.",
    "# The times are not trusted altogether, though. They come from",
    "# another place than the run's own, each to the second, and the pull",
    "# request that started the run may be put on the wrong side of the",
    "# run's creation by them: opened a moment before the run was created,",
    "# it is put after; closed a moment after, it is put before. Left out",
    "# then, the one candidate left may be another, which is written to.",
    "# So one left out by its times is kept as a rival. One put after the",
    "# run by its opening time is one whatever its state and its head now:",
    "# closed since, it may well be the one. One put before the run by",
    "# its closing time is one only with the head commit of the run now:",
    "# were it the one, either the times are off by a moment — it was",
    "# open when the run was created and closed right after — or the run",
    "# was made late, created only after it was closed; nothing was",
    "# pushed in either case. Were every one closed on a branch before a",
    "# run a rival, nothing would be written to on a branch used before.",
    "# Where there are two candidates or more, or the one candidate that",
    "# would be written to, a rival makes it that there may be two, and",
    "# nothing is written. Alone, a rival is no candidate: as like a",
    "# later pull request on a branch brought back to the run's commit,",
    "# with the one that started the run pushed over, as the one itself",
    "# with the times off; nothing is written either way.",
    "# Every line is checked for its shape first — a branch name as git",
    "# allows one, an owner and a repository name of what they are made",
    "# of, times in the calendar, a closing time not before the opening —,",
    "# and a pull request met",
    "# twice counts once: the pages of the listing are asked for one after",
    "# the other, and one opened in the meantime moves them on by one, so",
    "# that the last of a page is the first of the next. Met twice and said",
    "# two ways — pushed to, or closed, between the two pages —, the step",
    "# fails: either line may be the one that keeps a pull request from",
    "# being written to. A line not understood is neither \"another pull",
    "# request\" nor \"none found\": taken for either, it would leave a green",
    "# run that wrote to the wrong pull request, or to none.",
    "classify() {",
    "local number state merged oid ref owner name closed opened listed=0 place shaped seen=\"\" line met same one",
    "local numbers=() states=() with_head=() unnamed=() rivals=() rival_heads=() earlier=()",
    "while IFS=$sep read -r number state merged oid ref owner name closed opened; do",
    "[ -n \"$number\" ] || continue",
    "shaped=yes",
    "[[ \"$number\" =~ ^[1-9][0-9]*$ ]] || shaped=no",
    "[[ \"$state\" =~ ^(open|closed)$ ]] || shaped=no",
    "[[ \"$merged\" =~ ^(yes|no)$ ]] || shaped=no",
    "[[ \"$oid\" =~ ^[0-9a-f]{40}$ ]] || shaped=no",
    "ref_ok \"$ref\" || shaped=no",
    "[[ \"$opened\" =~ $time_re ]] && in_calendar \"$opened\" || shaped=no",
    "if [ -n \"$owner\" ] && [ -n \"$name\" ]; then",
    "place=named",
    "[[ \"$owner\" =~ $owner_re && \"$name\" =~ $name_re ]] || shaped=no",
    "elif [ -z \"$owner\" ] && [ -z \"$name\" ]; then place=none",
    "else shaped=no; place=none",
    "fi",
    "if [ \"$state\" = open ]; then",
    "if [ \"$merged\" != no ] || [ -n \"$closed\" ]; then shaped=no; fi",
    "else",
    "[[ \"$closed\" =~ $time_re ]] && in_calendar \"$closed\" || shaped=no",
    "# Closed before it was opened, by the times: one of the two is wrong,",
    "# and either may be the one that leaves it out.",
    "if [ \"$shaped\" = yes ] && [[ \"$(stamp \"$closed\")\" < \"$(stamp \"$opened\")\" ]]; then shaped=no; fi",
    "fi",
    "if [ \"$shaped\" = no ]; then",
    "echo \"::error::a line of the listing's answer is not as expected: $number $state $merged $oid $closed $opened\" \\",
    "\"(its branch and the repository of its head are checked too, and not shown)\"",
    "return 1",
    "fi",
    "line=\"$number$sep$state$sep$merged$sep$oid$sep$ref$sep$owner$sep$name$sep$closed$sep$opened\"",
    "case \" $seen\" in *\" $number \"*)",
    "met=\"\"; same=no",
    "for one in \"${earlier[@]}\"; do",
    "case \"$one\" in",
    "\"$number\"$sep*) met=$one; if [ \"$one\" = \"$line\" ]; then same=yes; fi; break ;;",
    "esac",
    "done",
    "if [ \"$same\" != yes ]; then",
    "echo \"::error::the listing answers two ways of one pull request: ${met//$sep/ } — and: ${line//$sep/ }\"",
    "return 1",
    "fi",
    "continue ;;",
    "esac",
    "seen=\"$seen$number \"",
    "earlier+=(\"$line\")",
    "listed=$((listed + 1))",
    "[ \"$ref\" = \"$branch\" ] || continue",
    "if [ \"$place\" = named ] && [ \"$(lower \"$owner\")/$(lower \"$name\")\" != \"$(lower \"$head_repo\")\" ]; then continue; fi",
    "if [[ \"$(stamp \"$opened\")\" > \"$(stamp \"$created\")\" ]]; then",
    "rivals+=(\"$number\")",
    "if [ \"$oid\" = \"$HEAD_SHA\" ]; then rival_heads+=(\"$number\"); fi",
    "continue",
    "fi",
    "if [ \"$state\" != open ] && [[ \"$(stamp \"$closed\")\" < \"$(stamp \"$created\")\" ]]; then",
    "if [ \"$oid\" = \"$HEAD_SHA\" ]; then rivals+=(\"$number\"); rival_heads+=(\"$number\"); fi",
    "continue",
    "fi",
    "numbers+=(\"$number\")",
    "states+=(\"$state\")",
    "if [ \"$oid\" = \"$HEAD_SHA\" ]; then with_head+=(\"$number\"); fi",
    "if [ \"$place\" = none ]; then unnamed+=(\"$number\"); fi",
    "done <<< \"$rows\"",
    "# Rivals are counted where two or more are found anyway, and with the one",
    "# candidate that would be written to: two may be the one then.",
    "if [ \"${#numbers[@]}\" -gt 1 ] \\",
    "|| { [ \"${states[0]}\" = open ] && [ \"${#with_head[@]}\" = 1 ] && [ \"${#unnamed[@]}\" = 0 ]; }; then",
    "numbers+=(\"${rivals[@]}\")",
    "with_head+=(\"${rival_heads[@]}\")",
    "fi",
    "if [ \"${#numbers[@]}\" -gt 1 ]; then",
    "all=$(printf '%s\\n' \"${numbers[@]}\" | sort -n | paste -sd, -)",
    "heads=$(printf '%s\\n' \"${with_head[@]}\" | sort -n | paste -sd, -)",
    "found=\"several:$all:$heads\"",
    "elif [ \"${#numbers[@]}\" = 0 ] || [ \"${#with_head[@]}\" = 0 ]; then",
    "found=\"none:$listed\"",
    "elif [ \"${#unnamed[@]}\" = 1 ]; then",
    "found=\"unknown:${numbers[0]}\"",
    "elif [ \"${states[0]}\" = open ]; then",
    "found=\"number:${numbers[0]}\"",
    "else",
    "found=\"closed:${numbers[0]}\"",
    "fi",
    "}",
    "# Lists the pull requests whose head is the branch the run was on,",
    "# in the repository the run's head is in: open, closed and merged",
    "# alike, from a fork or from a branch of this repository, and from a",
    "# branch that is gone since. Nothing else says which pull",
    "# requests from a fork are on that branch. Nor does the run say which",
    "# one started it: it lists those that are open with its head commit",
    "# or its branch, and GitHub's own description of the field says they",
    "# are \"not necessarily\" the one that started it — for a pull request",
    "# from a fork, as far as seen, it lists none. Not the search for the",
    "# head commit: it left a pull request from a fork out now and then,",
    "# and what that costs is not known of the one left out: one that",
    "# would have kept another on that branch from being handed on — a",
    "# candidate, or a rival — or one that changes nothing. The listing by",
    "# head leaves out, as far as seen, one whose fork is gone since. So",
    "# may the one that started the run be gone from the list: handed on",
    "# by the rules above, another on that branch may be taken for it",
    "# instead; what is written to it is for the action to say, as for any",
    "# PR. Asked once: none found is the usual answer once the author",
    "# pushed again — the head has moved on, and that push starts a run of",
    "# its own — and a listing that failed fails this step, for it must",
    "# not read as \"no pull request\". A page that is not a list fails it",
    "# the same way: read as an empty one, it would end the listing there.",
    "rows=$(gh api -X GET \"repos/$REPO/pulls\" -f \"head=${head_repo%%/*}:$branch\" -f state=all -f per_page=100 \\",
    "--paginate \\",
    "--jq 'def text: if type == \"string\" then (if any(explode[]; . < 32 or . == 127) then error(\"a control character\")",
    "else . end) elif . == null then \"\" else error(\"not a string\") end;",
    "if type != \"array\" then error(\"not an array\") else .[] end",
    "| [(.number | if type == \"number\" and (. == floor) then tostring else error(\"not a whole number\") end),",
    "(.state | text), ((.merged_at | text) as $merged | if $merged == \"\" then \"no\" else \"yes\" end),",
    "(.head.sha | text), (.head.ref | text), (.head.repo.owner.login | text), (.head.repo.name | text),",
    "(.closed_at | text), (.created_at | text)] | join(\"\\u001f\")') \\",
    "|| { echo \"::error::could not list the pull requests whose head is the branch the run was on\"; exit 1; }",
    "classify",
    "PR=",
    "case \"$found\" in",
    "number:*) PR=${found#number:} ;;",
    "several:*) both=${found#several:}; all=${both%%:*}; heads=${both#*:}",
    "if [ -n \"$heads\" ]; then heads=\" #${heads//,/, #}\"; else heads=\" none\"; fi",
    "echo \"several pull requests on the branch the run was on may be the one that started the run: #${all//,/, #} — with the head commit of the run now:$heads. Nothing tells which one did, nothing to recommend\" ;;",
    "closed:*) echo \"the pull request with the head commit of the run on the branch the run was on (#${found#closed:}) was open when the run was created and is closed since: nothing to recommend\" ;;",
    "unknown:*) echo \"the pull request with the head commit of the run on the branch the run was on (#${found#unknown:}) does not say which repository its head is in: nothing to recommend\" ;;",
    "none:*) echo \"no pull request that was open when the run was created has the head commit of the run now, on the branch the run was on, among the ${found#none:} the listing listed: nothing to recommend\" ;;",
    "*) echo \"::error::unexpected answer: $found\"; exit 1 ;;",
    "esac",
    "echo \"number=$PR\" >> \"$GITHUB_OUTPUT\"",
]

# What the lookup hands `gh`: the run first, then the listing. Fields are joined
# by \x1f, written as jq writes it: a tab would not do, as `read` counts two in
# a row as one and drops the empty field between them (run the lookup, below).
# Each field comes as the API gives it — a string, or nothing where the API
# leaves it out or says null — and in no other shape: written out as text, a
# number or an object would pass for a name. The programs are as the shell
# hands them over, a line each.
RUN_ID = "123"
RUN_ARGV = ["api", f"repos/o/r/actions/runs/{RUN_ID}", "--jq", "\n".join([
    'def text: if type == "string" then (if any(explode[]; . < 32 or . == 127) then error("a control character")',
    'else . end) elif . == null then "" else error("not a string") end;',
    '[(.head_sha | text), (.head_branch | text), (.head_repository.full_name | text), (.created_at | text)] '
    '| join("\\u001f")',
])]
LIST_JQ = "\n".join([
    'def text: if type == "string" then (if any(explode[]; . < 32 or . == 127) then error("a control character")',
    'else . end) elif . == null then "" else error("not a string") end;',
    'if type != "array" then error("not an array") else .[] end',
    '| [(.number | if type == "number" and (. == floor) then tostring else error("not a whole number") end),',
    '(.state | text), ((.merged_at | text) as $merged | if $merged == "" then "no" else "yes" end),',
    '(.head.sha | text), (.head.ref | text), (.head.repo.owner.login | text), (.head.repo.name | text),',
    '(.closed_at | text), (.created_at | text)] | join("\\u001f")',
])


def _list_argv(owner="someone", branch="feature/x"):
    """The listing as the lookup asks for it: this repository's pull requests,
    in every state, whose head is `owner:branch`, all of them, nine fields."""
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


def _row(number, state, head, merged="no", branch="feature/x", repo="someone/fork", closed="", opened=OPENED):
    """A line of what the listing prints for a pull request: its number, state
    (open or closed, as the API says it), whether it was merged, head commit,
    branch, the owner and the name of the head repository (neither for one
    whose fork is gone), when it was closed (nothing while it is open), and
    when it was opened."""
    owner, name = repo.split("/")
    return SEP.join([str(number), state, merged, head, branch, owner, name, closed, opened])


def _run_row(sha=SHA, branch="feature/x", repo="someone/fork", created=CREATED):
    """A line of what the API prints for the run: its head commit, its branch,
    the repository of its head, and when it was created."""
    return SEP.join([sha, branch, repo, created])


RUN = _run_row()

NONE = ("no pull request that was open when the run was created has the head commit of the run now, on the branch "
        "the run was on, among the {listed} the listing listed: nothing to recommend")
LISTING_FAILED = "::error::could not list the pull requests whose head is the branch the run was on"
SEVERAL = ("several pull requests on the branch the run was on may be the one that started the run: #{all} — "
           "with the head commit of the run now:{heads}. Nothing tells which one did, nothing to recommend")
CLOSED = ("the pull request with the head commit of the run on the branch the run was on (#{number}) was open when "
          "the run was created and is closed since: nothing to recommend")
UNKNOWN = ("the pull request with the head commit of the run on the branch the run was on (#{number}) does not say "
           "which repository its head is in: nothing to recommend")


@pytest.fixture(scope="session")
def stand_in(tmp_path_factory) -> Path:
    """The stand-in for `gh`, in a directory of its own and written once for
    the run. It keeps nothing of its own: how it was called goes to the files
    the environment of the call names, in the directory of that call. Written
    for each test instead, it would be the same file and the tests would come
    out the same, only slower: on macOS a script takes a third of a second to
    run the first time after it was written, and milliseconds after that, and
    that is most of what these tests wait for there."""
    path = tmp_path_factory.mktemp("stand-in") / "gh"
    path.write_text(STUB_GH, encoding="utf-8")
    path.chmod(0o755)
    return path.parent


def _run_lookup(tmp_path, stand_in, plan, head_sha=SHA, run_id=RUN_ID, run=RUN, prs="", run_json="", prs_json="", replace=None):
    """Run the lookup step's script the way GitHub runs a `run:` block that names
    no shell — `bash -e` — with the stand-in for `gh` that `stand_in` holds
    ahead in PATH, and with no other command it could call. Returns the
    process, what was written to GITHUB_OUTPUT, and the arguments of every
    `gh` call. `plan` says what each call is answered with, one entry per
    call (STUB_GH); `run` is what the API prints for the run, `prs` what the
    listing prints. `replace` is a text of the script and what is to stand in
    its place, where a test needs the step to be given something of its own
    that no answer of the API brings about."""
    text = "\n".join(_run_scripts(_lookup_step())) + "\n"
    if replace:
        assert text.count(replace[0]) == 1, "the text to replace is not in the script exactly once"
        text = text.replace(*replace)
    script = tmp_path / "lookup.sh"
    script.write_text(text, encoding="utf-8")
    calls, argv = tmp_path / "calls", tmp_path / "argv"
    output = tmp_path / "output"
    proc = subprocess.run(
        [BASH, "-e", str(script)],
        env={"PATH": f"{stand_in}:/usr/bin:/bin", "GH_PLAN": plan, "GH_CALLS": str(calls), "GH_ARGS": str(argv),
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
    (_row(42, "open", OTHER), 1),               # pushed to again: listed, with the head it has now
])
def test_lookup_asks_once_and_says_when_no_pull_request_is_found(tmp_path, stand_in, prs, listed):
    """The listing is the API's own, not an index of it, and is asked once.
    None found is the normal answer once the author pushed again: the head of
    the pull request has moved on, and that push starts a run of its own. What
    is said is how many were listed, so that a listing that came back short
    would show, and not read as "the author pushed again"."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=prs)
    assert (proc.returncode, output) == (0, NOT_FOUND)
    assert _said(proc) == [NONE.format(listed=listed)] and proc.stderr == ""
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_reads_the_run_first_and_then_lists_by_its_head(tmp_path, stand_in):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=_row(42, "open", SHA))
    assert (proc.returncode, output, proc.stdout, proc.stderr) == (0, "number=42\n", "", "")
    # The run by its number; then this repository's pull requests in every
    # state whose head is the branch the run was on, in the repository of that
    # head: all of them, nine fields.
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("branch, repo", [
    ("feature/x", "someone/fork"),
    # Passed as it is, as one argument, whatever git allows in a branch name.
    ("feature/x#1&=(1)", "someone/fork"),
    ("feature/$(touch${IFS}pwned);x'\"|y`id`", "someone/fork"),
    ("dependabot/npm_and_yarn/dir/pkg-1.2.3", "an-org/fork"),
    ("x", "acme/widgets"),                          # from a branch of this repository
    ("Feature/X", "Some-One/My.Fork_2"),
    ("x", "some_one_acme/fork"),                    # the login of a managed user has an underscore
    ("@", "someone/fork"),                          # refs/heads/@ is a name git allows
    ("feature/x\u00a0", "someone/fork"),            # a blank that is not a space, at the end: git allows it
])
def test_lookup_asks_for_the_head_the_run_names(tmp_path, stand_in, branch, repo):
    """The head asked for is the owner of the repository the run's head is in,
    and the branch the run was on — both as the run names them."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", run=_run_row(branch=branch, repo=repo),
                                     prs=_row(42, "open", SHA, branch=branch, repo=repo))
    assert (proc.returncode, output) == (0, "number=42\n")
    assert argv == [RUN_ARGV, _list_argv(owner=repo.split("/")[0], branch=branch)]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("rows, written, said", [
    (_row(42, "open", SHA), "number=42\n", []),
    (_row(42, "closed", SHA, closed=AFTER), NOT_FOUND, [CLOSED.format(number=42)]),
    (_row(42, "closed", SHA, merged="yes", closed=AFTER), NOT_FOUND, [CLOSED.format(number=42)]),
    (_row(42, "closed", SHA, closed=CREATED), NOT_FOUND, [CLOSED.format(number=42)]),
    # The head commit alone is not enough: it has to be on the branch the run
    # was on, in the repository the run's head is in. Each line is checked for
    # it, whatever the listing was asked for.
    (_row(42, "open", SHA, branch="feature/y"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "open", SHA, repo="someone/other-fork"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "open", SHA, repo="other/fork"), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "open", SHA, repo="SomeOne/Fork"), "number=42\n", []),          # GitHub does not mind the case
    # … and it has to have been open when the run was created. Another pull
    # request can carry the same head commit: on another branch of the same fork,
    # or from the fork into another repository. One opened after the run did not
    # exist to start it, and is left out whatever its state.
    (_row(42, "open", SHA, opened=LATER), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "open", SHA, opened=CREATED), "number=42\n", []),                # opened in the second the run
    (_row(42, "closed", SHA, closed=AFTER, opened=LATER), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(8, "closed", SHA, closed=AFTER, opened=CREATED), NOT_FOUND, [CLOSED.format(number=8)]),
    # Another pull request carries the same head, opened after the run, in
    # whatever order they come. The one closed since is the one found — nothing
    # to recommend — and the other is not taken for it.
    (_row(8, "closed", SHA, closed=AFTER) + "\n" + _row(42, "open", SHA, opened=LATER),
     NOT_FOUND, [CLOSED.format(number=8)]),
    (_row(42, "open", SHA, opened=LATER) + "\n" + _row(8, "closed", SHA, closed=AFTER),
     NOT_FOUND, [CLOSED.format(number=8)]),
    # One opened after the run is left out whatever its state — and kept as a
    # rival. The times are not trusted altogether: the one that started the run
    # may be put after the run by its opening time — opened in the second the
    # run was made, the two times from two places — and closed since. Left out,
    # the other candidate would be written to. So a rival whatever its state
    # and its head now: with the one candidate that would be written to there
    # are two then, and nothing is written.
    (_row(7, "open", SHA, opened=LATER) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(7, "open", SHA, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(7, "closed", SHA, closed=AFTER, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(7, "closed", SHA, merged="yes", closed=LATER, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(7, "open", OTHER, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #42")]),
    (_row(42, "open", SHA) + "\n" + _row(7, "closed", OTHER, merged="yes", closed=LATER, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #42")]),
    # Not a rival from another branch, nor from another repository.
    (_row(42, "open", SHA) + "\n" + _row(7, "open", SHA, opened=LATER, branch="feature/y"), "number=42\n", []),
    (_row(42, "open", SHA) + "\n" + _row(7, "open", SHA, opened=LATER, repo="other/fork"), "number=42\n", []),
    # A rival whose fork is gone may be the one's, as a candidate may.
    (_row(42, "open", SHA) + "\n" + _row(7, "open", SHA, opened=LATER, repo="/"),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    # Rivals are counted where there are two candidates anyway, and are named
    # with the rest.
    (_row(8, "open", OTHER) + "\n" + _row(42, "open", SHA) + "\n" + _row(7, "open", SHA, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #8, #42", heads=" #7, #42")]),
    (_row(8, "open", OTHER) + "\n" + _row(42, "open", SHA) + "\n" + _row(7, "open", OTHER, opened=LATER),
     NOT_FOUND, [SEVERAL.format(all="7, #8, #42", heads=" #42")]),
    # … and where the one candidate would be written to, and nowhere else: the
    # one closed since, or whose fork is gone, or without the head commit of the
    # run now, is not written to whatever a rival says.
    (_row(42, "closed", SHA, closed=AFTER) + "\n" + _row(7, "open", SHA, opened=LATER),
     NOT_FOUND, [CLOSED.format(number=42)]),
    (_row(7, "closed", SHA, repo="/", closed=AFTER) + "\n" + _row(42, "open", SHA, opened=LATER),
     NOT_FOUND, [UNKNOWN.format(number=7)]),
    (_row(42, "open", OTHER) + "\n" + _row(7, "open", SHA, opened=LATER), NOT_FOUND, [NONE.format(listed=2)]),
    # One closed before the run was created was not open to start it — with
    # one exception, on the same ground. The one that started the run may be
    # put before it by its closing time: closed a moment after the run was
    # made, before anything was pushed, it has the run's head commit still. So
    # one closed before, with that commit now, is a rival. Without it it is
    # not: pushed to and closed since, it is another's. Alone, a rival is no
    # candidate, whatever it is closed with.
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, closed=BEFORE),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, merged="yes", closed="2026-11-25T12:00:01Z"),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", OTHER, closed=BEFORE), "number=42\n", []),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, closed=BEFORE, branch="feature/y"), "number=42\n", []),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, closed=BEFORE, repo="other/fork"), "number=42\n", []),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, repo="/", closed=BEFORE),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    (_row(8, "closed", SHA, closed=BEFORE), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(8, "closed", SHA, merged="yes", closed=BEFORE), NOT_FOUND, [NONE.format(listed=1)]),
    # … and where the one candidate would not be written to, a rival changes
    # nothing.
    (_row(42, "closed", SHA, closed=AFTER) + "\n" + _row(8, "closed", SHA, closed=BEFORE),
     NOT_FOUND, [CLOSED.format(number=42)]),
    (_row(42, "open", OTHER) + "\n" + _row(8, "closed", SHA, closed=BEFORE), NOT_FOUND, [NONE.format(listed=2)]),
    # Another branch altogether: not counted, whatever its head and its state.
    # Blank lines are skipped.
    ("\n" + _row(7, "open", OTHER, branch="feature/y") + "\n" + _row(8, "open", SHA, branch="feature/y")
     + "\n" + _row(42, "open", SHA) + "\n\n", "number=42\n", []),
    (_row(7, "open", OTHER, branch="feature/y") + "\n" + _row(8, "open", OTHER, branch="feature/y"),
     NOT_FOUND, [NONE.format(listed=2)]),
    # Another repository altogether: not counted either.
    (_row(7, "open", OTHER, repo="other/fork") + "\n" + _row(42, "open", SHA), "number=42\n", []),
    (_row(7, "closed", OTHER, repo="other/fork", closed=AFTER) + "\n" + _row(42, "open", SHA), "number=42\n", []),
    # The one that started the run was pushed to since, and nothing else is on
    # the branch: not found. That push starts a run of its own.
    (_row(42, "closed", OTHER, closed=AFTER), NOT_FOUND, [NONE.format(listed=1)]),
    (_row(42, "closed", OTHER, merged="yes", closed=AFTER), NOT_FOUND, [NONE.format(listed=1)]),
    # The one that started the run was pushed to since, and another pull
    # request on the same branch has the run's head commit now. Both were open
    # on that branch when the run was created — the listing gives each head as
    # it is now — and nothing tells which one started it. Gone by its head,
    # the other would be the one left, and be written to.
    (_row(8, "open", OTHER) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #42")]),
    (_row(8, "closed", OTHER, closed=AFTER) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #42")]),
    (_row(8, "closed", OTHER, merged="yes", closed=AFTER) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #42")]),
    (_row(42, "open", SHA) + "\n" + _row(8, "open", OTHER) + "\n" + _row(9, "closed", OTHER, closed=AFTER),
     NOT_FOUND, [SEVERAL.format(all="8, #9, #42", heads=" #42")]),
    (_row(42, "closed", SHA, merged="yes", closed=AFTER) + "\n" + _row(8, "closed", OTHER, closed=AFTER),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #42")]),
    (_row(42, "closed", OTHER, closed=AFTER) + "\n" + _row(8, "closed", OTHER, merged="yes", closed=AFTER),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" none")]),
    # Several with the run's head commit: the same commit on the same branch,
    # in the same repository. Nothing to recommend, whichever is open and
    # whichever is closed since.
    (_row(8, "open", SHA) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, closed=AFTER),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    (_row(42, "open", SHA) + "\n" + _row(8, "closed", SHA, merged="yes", closed=CREATED),
     NOT_FOUND, [SEVERAL.format(all="8, #42", heads=" #8, #42")]),
    # A pull request whose fork is gone names neither the owner nor the repository
    # of its head: two empty fields in the middle of the line, which stay where
    # they are. It may be on the branch the run was on, so it is counted —
    # closed before the run was created, it is no candidate — and it is never
    # taken for the one that started it: alone, the run says so; with another,
    # there are two.
    (_row(7, "closed", OTHER, repo="/", closed=BEFORE) + "\n" + _row(42, "open", SHA), "number=42\n", []),
    (_row(7, "closed", OTHER, merged="yes", repo="/", closed=BEFORE) + "\n" + _row(42, "open", SHA), "number=42\n", []),
    (_row(7, "closed", SHA, repo="/", closed=AFTER) + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #7, #42")]),
    (_row(7, "open", OTHER, repo="/") + "\n" + _row(42, "open", SHA),
     NOT_FOUND, [SEVERAL.format(all="7, #42", heads=" #42")]),
    (_row(7, "closed", SHA, repo="/", closed=AFTER), NOT_FOUND, [UNKNOWN.format(number=7)]),
    (_row(7, "open", SHA, repo="/"), NOT_FOUND, [UNKNOWN.format(number=7)]),
    (_row(42, "open", OTHER, repo="/"), NOT_FOUND, [NONE.format(listed=1)]),
    # A pull request met twice counts once: the pages of the listing are asked
    # for one after the other, and one opened in the meantime moves them on by
    # one, so that the last of a page is the first of the next. Counted twice,
    # the one that started the run would be two, and nothing written.
    (_row(42, "open", SHA) + "\n" + _row(42, "open", SHA), "number=42\n", []),
    (_row(42, "open", OTHER) + "\n" + _row(42, "open", OTHER), NOT_FOUND, [NONE.format(listed=1)]),
    # Nothing at all.
    ("", NOT_FOUND, [NONE.format(listed=0)]),
])
def test_lookup_takes_a_pull_request_only_when_it_is_the_one_that_started_the_run(tmp_path, stand_in, rows, written, said):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=rows)
    assert (proc.returncode, output) == (0, written)
    assert argv == [RUN_ARGV, LIST_ARGV]                 # the run and the listing, each once
    assert _said(proc) == said and proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("order", [(603, 604), (604, 603)])
def test_lookup_writes_to_neither_when_the_times_put_the_one_after_the_run(tmp_path, stand_in, order):
    """Two pull requests as two in a repository were (read on 2026-11-27): on
    one branch, at one head commit, an older one open still, and one opened
    five and a half hours later and closed ten seconds after that. A run is
    made as the later one is opened — and by the times, made a second before
    it was: they come from two places. So the one that started the run is one
    "opened after the run". Closed since, it was left out by the rule there
    was before, and the older one, the one candidate left, was written to. It
    is a rival now, whatever its state: nothing is written to either."""
    rows = {603: _row(603, "open", SHA, opened="2026-11-25T06:32:20Z"),
            604: _row(604, "closed", SHA, closed="2026-11-26T12:00:11Z", opened="2026-11-26T12:00:01Z")}
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs="\n".join(rows[n] for n in order))
    assert (proc.returncode, output) == (0, NOT_FOUND) and argv == [RUN_ARGV, LIST_ARGV]
    assert _said(proc) == [SEVERAL.format(all="603, #604", heads=" #603, #604")] and proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_writes_to_neither_when_one_closed_before_the_run_has_its_head_commit_still(tmp_path, stand_in):
    """What the rule costs, on the same two. A run made by the older one six
    hours on: it is the one that started it, and nothing is written to it. The
    later one is closed before the run, at the head commit of the run still —
    as the one would be were the times off, closed right after it started the
    run and before anything was pushed. Nothing tells the two apart."""
    rows = (_row(603, "open", SHA, opened="2026-11-25T06:32:20Z") + "\n"
            + _row(604, "closed", SHA, closed="2026-11-26T12:00:11Z", opened="2026-11-26T12:00:01Z"))
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=rows,
                                     run=_run_row(created="2026-11-26T18:00:00Z"))
    assert (proc.returncode, output) == (0, NOT_FOUND) and argv == [RUN_ARGV, LIST_ARGV]
    assert _said(proc) == [SEVERAL.format(all="603, #604", heads=" #603, #604")] and proc.stderr == ""


TWO_WAYS = "::error::the listing answers two ways of one pull request: {met} — and: {again}"


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("met, again", [
    # Closed between two pages — a candidate the first time, left out after —
    # or opened again; pushed to; said since to be on another branch, or in
    # another repository.
    (_row(42, "open", SHA), _row(42, "closed", SHA, closed=AFTER)),
    (_row(42, "closed", SHA, closed=AFTER), _row(42, "open", SHA)),
    (_row(42, "open", OTHER), _row(42, "open", SHA)),
    (_row(42, "open", SHA), _row(42, "open", SHA, branch="feature/y")),
    (_row(42, "open", SHA), _row(42, "open", SHA, repo="someone/other-fork")),
    (_row(42, "open", SHA, repo="/"), _row(42, "open", SHA)),
])
def test_lookup_fails_when_the_listing_says_two_things_of_one_pull_request(tmp_path, stand_in, met, again):
    """The pages of the listing are asked for one after the other, and one
    pull request can come on two. Pushed to, or closed, in between, it says
    two things then. Either line may be the one that keeps a pull request from
    being written to: one taken for it — the first met, or the last —, the
    other is lost, and with it a candidate or a rival. With another pull
    request on the branch, that is a recommendation written to the wrong one,
    or one left out, and the run green either way. So the step fails, and says
    both lines, with a blank where each separator was."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs",
                                     prs=met + "\n" + _row(8, "open", OTHER) + "\n" + again)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [TWO_WAYS.format(met=met.replace(SEP, " "), again=again.replace(SEP, " "))]
    assert proc.stderr == "" and argv == [RUN_ARGV, LIST_ARGV]
    assert "\x1f" not in proc.stdout


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_a_third_page_says_another_thing_of_one_pull_request(tmp_path, stand_in):
    """The same line on two pages is one pull request. A third that says
    another thing of it fails the step all the same, and names the line met
    first — not the one before it, which is the same."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs="\n".join([
        _row(42, "open", SHA), _row(42, "open", SHA), _row(42, "closed", SHA, closed=AFTER)]))
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [TWO_WAYS.format(met=_row(42, "open", SHA).replace(SEP, " "),
                                           again=_row(42, "closed", SHA, closed=AFTER).replace(SEP, " "))]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("created, rows, written, said", [
    # February's last day by the year, the last second of a day, and the day
    # after: read as times there are.
    ("2024-02-29T12:00:00Z", _row(42, "open", SHA, opened="2024-02-29T12:00:00Z"), "number=42\n", []),
    ("2000-02-29T12:00:00Z", _row(42, "closed", SHA, closed="2000-02-29T12:00:01Z", opened="2000-02-28T23:59:59Z"),
     NOT_FOUND, [CLOSED.format(number=42)]),
    ("2026-04-30T23:59:59Z", _row(42, "open", SHA, opened="2026-04-30T23:59:59Z"), "number=42\n", []),
    ("2026-12-31T23:59:59Z", _row(42, "open", SHA, opened="2027-01-01T00:00:00Z"), NOT_FOUND, [NONE.format(listed=1)]),
])
def test_lookup_reads_times_that_are_in_the_calendar(tmp_path, stand_in, created, rows, written, said):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=rows, run=_run_row(created=created))
    assert (proc.returncode, output) == (0, written) and argv == [RUN_ARGV, LIST_ARGV]
    assert _said(proc) == said and proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("run", [
    _run_row(OTHER),                                     # not the commit the event named
    _run_row(repo=""),                                   # the repository of the head is not named
    _run_row(repo="fork"),                               # by its name only: not by its owner, from whom the head is asked for
    _run_row(repo="someone/"),                           # … nor without a name
    _run_row(repo="/fork"),
    _run_row(repo="someone/fork/extra"),                 # … nor as more than an owner and a name
    _run_row(repo="someone"),
    _run_row(repo="some one/fork"),                      # … each of what it is made of
    _run_row(repo="someone/fo:rk"),
    _run_row(branch=""),                                 # the branch is not named
    # … or by a name git does not allow: none is a branch the run was on.
    _run_row(branch=" "),
    _run_row(branch="feature/x "),
    _run_row(branch="feature/x?"),
    _run_row(branch="feature/x*"),
    _run_row(branch="feature..x"),
    _run_row(branch="feature/x.lock"),
    _run_row(branch="/feature"),
    _run_row(branch="feature/"),
    _run_row(branch="feature//x"),
    _run_row(branch=".feature"),
    _run_row(branch="feature@{1}"),
    _run_row(branch="feature~1"),
    _run_row(created=""),                                # no creation time: closed ones could not be told apart
    _run_row(created="2026-11-26 12:00:00 GMT"),
    # Of the shape of a time, and no time there is. Told apart digit by digit,
    # one opened at the first would pass for one opened after every run of
    # that year, and closed at the second for one closed before every one.
    _run_row(created="2026-13-01T12:00:00Z"),
    _run_row(created="2026-00-10T12:00:00Z"),
    _run_row(created="2026-11-00T12:00:00Z"),
    _run_row(created="2026-04-31T12:00:00Z"),
    _run_row(created="2026-02-29T12:00:00Z"),            # a common year
    _run_row(created="1900-02-29T12:00:00Z"),            # divisible by a hundred, and by four hundred not
    _run_row(created="2026-11-26T24:00:00Z"),
    _run_row(created="2026-11-26T12:60:00Z"),
    _run_row(created="2026-11-26T12:00:60Z"),
    "",
    "only one field",
])
def test_lookup_fails_when_the_run_does_not_say_what_it_ran_on(tmp_path, stand_in, run):
    """The branch, the repository and the creation time are what tell the pull
    request that started the run from another with the same head commit.
    Without them none is taken: a blank there must not read as "matches
    everything", nor as "no pull request"."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run", run=run)
    assert proc.returncode != 0 and output == ""
    # What was answered, with a blank where each separator was: that character
    # itself would not show in a log.
    assert _said(proc) == [f"::error::run {RUN_ID} does not say what it ran on; the API answered: {run.replace(SEP, ' ')}"]
    assert "\x1f" not in proc.stdout + proc.stderr
    assert argv == [RUN_ARGV]                           # the listing was not even made


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_run_cannot_be_read(tmp_path, stand_in):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "!")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [f"::error::could not read what run {RUN_ID} was"]
    assert "the query failed" in proc.stderr and argv == [RUN_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("run_id", ["abc", "", "0", "0123", "-5", "1 2", "12; echo pwned"])
def test_lookup_stops_at_a_run_id_that_is_not_a_number(tmp_path, stand_in, run_id):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run", run_id=run_id)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::the run id is not a number"]
    assert argv == [] and "pwned" not in proc.stdout + proc.stderr   # it was passed to nothing


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_stops_at_a_head_that_is_not_a_commit_sha(tmp_path, stand_in):
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run", head_sha="abc; echo pwned")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::head sha is not a commit SHA"]
    assert argv == [] and "pwned" not in proc.stdout + proc.stderr   # it was passed to nothing


def _not_as_expected(row: str) -> str:
    """What the step says about a line of the listing it cannot read."""
    fields = row.split(SEP) + [""] * 9
    return "::error::a line of the listing's answer is not as expected: " + " ".join(
        [fields[0], fields[1], fields[2], fields[3], fields[7], fields[8]]) + \
        " (its branch and the repository of its head are checked too, and not shown)"


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("row", [
    _row("x", "open", SHA),                            # not a number
    _row("042", "open", SHA),
    _row(0, "open", SHA),
    _row(42, "OPEN", SHA),                             # not a state the API has
    _row(42, "locked", SHA),
    _row(42, "locked", SHA, closed=AFTER),             # … nor with a time of closing, as a closed one has
    _row(42, "open", SHA, merged="yes"),               # open, and merged
    _row(42, "open", SHA, merged=""),
    _row(42, "closed", SHA, merged="maybe"),
    _row(42, "closed", SHA, merged="maybe", closed=AFTER),   # … a flag that is neither, on a closed one as well
    _row(42, "open", "abc"),                           # not a commit SHA
    _row(42, "open", SHA[:-1]),
    _row(42, "open", SHA, branch=""),                  # the branch is not named
    # … or by a name git does not allow. Told from the run's by the letter, it
    # would leave the pull request out as one of another branch, and the other
    # be written to.
    _row(42, "open", SHA, branch=" "),
    _row(42, "open", SHA, branch="feature/x "),
    _row(42, "open", SHA, branch="feature..x"),
    _row(42, "open", SHA, branch="feature/x?"),
    _row(42, "closed", SHA, closed=AFTER, branch="feature/x.lock"),
    _row(42, "closed", SHA),                           # closed, and no time given
    _row(42, "closed", SHA, merged="yes", closed="yesterday"),
    _row(42, "open", SHA, closed=AFTER),               # open, and a time of closing
    # When it was opened tells the pull request that started the run from one
    # opened after it. Asked of open and closed pull requests alike.
    _row(42, "open", SHA, opened=""),                  # no creation time
    _row(42, "closed", SHA, closed=AFTER, opened=""),
    _row(42, "open", SHA, opened="2026-11-26 12:00:00 GMT"),
    _row(42, "closed", SHA, closed=AFTER, opened="yesterday"),
    # … and a time has to be one there is. Of the shape of a time, a day there
    # is not would pass for one: `2026-02-29`, in a common year, for a time
    # later than every February the run could be made in.
    _row(42, "open", SHA, opened="2026-02-29T12:00:00Z"),
    _row(42, "open", SHA, opened="2026-13-01T12:00:00Z"),
    _row(42, "open", SHA, opened="2026-11-26T12:60:00Z"),
    _row(42, "closed", SHA, closed="2026-04-31T12:00:00Z"),
    _row(42, "closed", SHA, closed="1900-02-29T12:00:00Z"),
    _row(42, "closed", SHA, closed="2026-11-26T24:00:00Z"),
    # Closed before it was opened: one of the two times is wrong, and either
    # may be the one that leaves it out.
    _row(42, "closed", SHA, closed=BEFORE, opened=CREATED),
    _row(42, "closed", SHA, merged="yes", closed="2026-11-24T12:00:00Z"),
    # The owner and the name of the head repository: both, or neither.
    _row(42, "open", SHA, repo="/fork"),
    _row(42, "open", SHA, repo="someone/"),
    _row(42, "open", SHA, repo="some one/fork"),       # … each of what it is made of
    _row(42, "open", SHA, repo="someone/fo:rk"),
    "42" + SEP + "open",                               # fields missing altogether
])
def test_lookup_fails_when_a_line_of_the_listing_is_not_as_expected(tmp_path, stand_in, row):
    """Each line is checked before it is counted. A shape the step does not
    know is neither "a pull request that does not match" nor "none found":
    either would skip a recommendation and leave a green run. A line that
    would match is not taken because of it."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=row + "\n" + _row(8, "open", SHA))
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [_not_as_expected(row)]
    assert argv == [RUN_ARGV, LIST_ARGV]                # asked once


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_on_a_line_it_cannot_read_that_comes_after_the_one_that_would_match(tmp_path, stand_in):
    """Read to the end, the listing. The pull request that would be taken comes
    first and the line not understood after it: the step fails all the same.
    Were that line passed over, the other would be taken for the one that
    started the run, and written to."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=_row(42, "open", SHA) + "\n" + _row(8, "open", "abc"))
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [_not_as_expected(_row(8, "open", "abc"))]
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_listing_fails(tmp_path, stand_in):
    """A failed listing must not read as "no pull request": that would skip the
    recommendation and leave a green run. It is not asked again: the run fails
    where all can see, and can be run again."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,!")
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [LISTING_FAILED]
    assert "the query failed" in proc.stderr and argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_on_an_answer_it_does_not_know(tmp_path, stand_in):
    """The rule is asked what it found, and goes by the label of the answer.
    An answer with a label it has no case for fails the step: passed over, with
    no number and no word, the recommendation would be skipped and the run
    stay green, with nothing to say why. No answer of the API brings such a
    label about — the rule has the five — so one is put in its place here."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "run,prs", prs=_row(42, "open", SHA),
                                     replace=("classify\nPR=\n", 'classify; found="bogus:1"\nPR=\n'))
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == ["::error::unexpected answer: bogus:1"] and proc.stderr == ""
    assert argv == [RUN_ARGV, LIST_ARGV]                # the run and the listing, each once


def _as_the_api_lists(number, state, sha, repo, closed_at=None, created_at=OPENED, merged_at=None,
                      branch="feature/x"):
    """A pull request as the listing gives it."""
    return {"number": number, "state": state, "merged_at": merged_at, "closed_at": closed_at,
            "created_at": created_at, "head": {"sha": sha, "ref": branch, "repo": repo}}


OF_THE_HEAD = {"owner": {"login": "someone"}, "name": "fork"}


def _as_the_api_says_of_a_run(**change) -> dict:
    """A workflow run as the API gives it, with `change` put over it."""
    run = {"id": int(RUN_ID), "head_sha": SHA, "head_branch": "feature/x", "event": "pull_request",
           "head_repository": {"full_name": "someone/fork", "owner": {"login": "someone"}},
           "created_at": CREATED}
    run.update(change)
    return run


RUN_JSON = json.dumps(_as_the_api_says_of_a_run())
RUN_WITHOUT_A_BRANCH = (f"::error::run {RUN_ID} does not say what it ran on; "
                        f"the API answered: {_run_row(branch='').replace(SEP, ' ')}")
COULD_NOT_READ_THE_RUN = f"::error::could not read what run {RUN_ID} was"


def _lines(prs) -> list[str]:
    """What the listing's filter, run by jq, prints for a page the API answers."""
    out = subprocess.run([JQ, "-r", LIST_JQ], input=json.dumps(prs), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.split("\n")[:-1]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
def test_lookup_reads_through_the_jq_filters_it_passes_to_gh(tmp_path, stand_in):
    """The two jq filters as the workflow writes them, run by jq on the JSON the
    API answers. The listing's filter turns what the API says of a pull request
    into the line the step reads — its state as the API gives it, and whether
    it was merged — and a field the API leaves out comes back as an empty
    string, in its place. Here: one merged before the run was created, one
    closed before it, one on another branch, and the one that started it,
    which is taken."""
    prs = [
        _as_the_api_lists(5, "closed", OTHER, None, closed_at=BEFORE),                       # its fork is gone
        _as_the_api_lists(6, "closed", OTHER, OF_THE_HEAD, closed_at=BEFORE, merged_at=BEFORE),
        _as_the_api_lists(7, "open", OTHER, OF_THE_HEAD, branch="feature/y"),
        _as_the_api_lists(42, "open", SHA, OF_THE_HEAD),
    ]
    prs_json = json.dumps(prs)
    assert _lines(prs) == [
        _row(5, "closed", OTHER, repo="/", closed=BEFORE),
        _row(6, "closed", OTHER, merged="yes", closed=BEFORE),
        _row(7, "open", OTHER, branch="feature/y"),
        _row(42, "open", SHA),
    ]
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=prs_json)
    assert (proc.returncode, output) == (0, "number=42\n") and argv == [RUN_ARGV, LIST_ARGV]
    assert proc.stdout == ""


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
def test_lookup_counts_what_the_api_says_of_the_pull_requests_that_were_open_when_the_run_was_created(tmp_path, stand_in):
    """As above, where each of the others was open on that branch when the run
    was created: one merged since, one closed since, one whose fork is gone
    and which was pushed to since. Nothing tells which one started the run:
    none is taken, and the one with the run's head commit is not written to."""
    prs = [
        _as_the_api_lists(8, "closed", SHA, OF_THE_HEAD, closed_at=AFTER, merged_at=AFTER),
        _as_the_api_lists(9, "open", OTHER, None),
        _as_the_api_lists(10, "closed", OTHER, None, closed_at=AFTER),
        _as_the_api_lists(42, "open", SHA, OF_THE_HEAD),
    ]
    assert _lines(prs) == [
        _row(8, "closed", SHA, merged="yes", closed=AFTER),
        _row(9, "open", OTHER, repo="/"),
        _row(10, "closed", OTHER, repo="/", closed=AFTER),
        _row(42, "open", SHA),
    ]
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=json.dumps(prs))
    assert (proc.returncode, output) == (0, NOT_FOUND) and argv == [RUN_ARGV, LIST_ARGV]
    assert _said(proc) == [SEVERAL.format(all="8, #9, #10, #42", heads=" #8, #42")]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("other, heads", [
    (_as_the_api_lists(7, "open", SHA, OF_THE_HEAD, created_at=LATER), " #7, #42"),
    (_as_the_api_lists(7, "open", OTHER, OF_THE_HEAD, created_at=LATER), " #42"),
    (_as_the_api_lists(7, "closed", SHA, OF_THE_HEAD, created_at=LATER, closed_at=LATER), " #7, #42"),
    (_as_the_api_lists(7, "closed", OTHER, OF_THE_HEAD, created_at=LATER, closed_at=LATER), " #42"),
], ids=["open_with_the_head", "open_another_head", "closed_with_the_head", "closed_another_head"])
def test_lookup_writes_to_neither_when_one_on_the_branch_was_opened_after_the_run(tmp_path, stand_in, other, heads):
    """As above, with one other on the branch: opened after the run, and a rival
    whatever its state and its head now. The times may be off, and it the one
    that started the run, with the other the one left by them: nothing tells.
    Nothing is written to either, and the one with the head commit of the run
    now is named."""
    prs = [other, _as_the_api_lists(42, "open", SHA, OF_THE_HEAD)]
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=json.dumps(prs))
    assert (proc.returncode, output) == (0, NOT_FOUND) and argv == [RUN_ARGV, LIST_ARGV]
    assert _said(proc) == [SEVERAL.format(all="7, #42", heads=heads)] and proc.stderr == ""


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("run", [
    _as_the_api_says_of_a_run(head_branch=None),                                   # said null of
    {k: v for k, v in _as_the_api_says_of_a_run().items() if k != "head_branch"},  # left out
])
def test_lookup_fails_when_the_api_names_no_branch_of_the_run(tmp_path, stand_in, run):
    """A field the API says null of, or leaves out, comes back empty and in its
    place, and the step fails on the empty branch, before the listing is asked
    for. Written out as text — as `tostring` would — null would be a name: a
    branch called "null" would be looked for, and found were there one."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json", run_json=json.dumps(run))
    assert proc.returncode != 0 and output == "" and argv == [RUN_ARGV]
    assert _said(proc) == [RUN_WITHOUT_A_BRANCH] and proc.stderr == ""


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("change", [
    {"head_sha": 123},
    {"head_branch": 5},
    {"head_branch": ["feature/x"]},
    {"head_repository": {"full_name": {"name": "fork"}}},
    {"created_at": 1764158400},
    # A string with a control character in it. Read as it comes, a line break
    # would end the record there, and what follows it would not be read.
    {"created_at": CREATED + "\nextra"},
    {"head_branch": "feature/x\u001fother"},
    {"head_branch": "feature/x\u007f"},
])
def test_lookup_fails_when_the_api_says_a_field_of_the_run_in_another_shape_than_a_string(tmp_path, stand_in, change):
    """jq fails on it, which fails gh, which fails the step: before the listing
    is asked for. Written out as text, each would go by — a number for a time,
    a list for a branch — or be left out as another's, and the step would go on
    to name a pull request of a branch the run was not on."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json",
                                     run_json=json.dumps(_as_the_api_says_of_a_run(**change)))
    assert proc.returncode != 0 and output == "" and argv == [RUN_ARGV]
    assert _said(proc) == [COULD_NOT_READ_THE_RUN] and "jq: error" in proc.stderr


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("page", ["{}", "null", '{"message": "Not Found"}', '"[]"'])
def test_lookup_fails_when_a_page_of_the_listing_is_not_a_list(tmp_path, stand_in, page):
    """A page that comes back well and is not a list of pull requests: jq fails
    on it, which fails gh, which fails the step. Read as a list with nothing in
    it — as `.[]` reads any object — the listing would end there: what the
    pages before hold would be the listing, and one read there might be named
    with a second candidate on the page passed over. (A page like that after
    one that holds the candidate, through the real gh: test_gh_integration.)"""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=page)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [LISTING_FAILED] and "jq: error" in proc.stderr
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("change, line", [
    ({"state": "locked"}, _row(8, "locked", OTHER)),                             # not a state the API documents
    ({"head": {"sha": OTHER, "ref": None, "repo": OF_THE_HEAD}}, _row(8, "open", OTHER, branch="")),
    ({"head": {"sha": OTHER, "ref": " ", "repo": OF_THE_HEAD}}, _row(8, "open", OTHER, branch=" ")),
    ({"head": {"sha": OTHER, "ref": "feature/x", "repo": {"owner": {"login": "some one"}, "name": "fork"}}},
     _row(8, "open", OTHER, repo="some one/fork")),
    ({"closed_at": BEFORE, "state": "closed", "created_at": CREATED},              # closed before it was opened
     _row(8, "closed", OTHER, closed=BEFORE, opened=CREATED)),
    ({"head": {"sha": OTHER, "ref": "feature/x", "repo": {"owner": {"login": "someone"}}}},
     _row(8, "open", OTHER, repo="someone/")),                                    # the repository by its owner only
    ({"head": {"sha": None, "ref": "feature/x", "repo": OF_THE_HEAD}}, _row(8, "open", "")),   # no head commit
    ({"state": "closed"}, _row(8, "closed", OTHER)),                             # closed, and no time given
    ({"merged_at": AFTER}, _row(8, "open", OTHER, merged="yes")),                 # open, and merged
    ({"closed_at": AFTER}, _row(8, "open", OTHER, closed=AFTER)),                 # open, and a time of closing
    ({"created_at": None}, _row(8, "open", OTHER, opened="")),                    # no time of opening
])
def test_lookup_fails_on_what_the_listing_says_of_a_pull_request_that_is_not_as_expected(tmp_path, stand_in, change, line):
    """Through the filter the workflow passes to gh: what the API says of a
    pull request that the step does not know fails the step. The pull request
    in question was open on the branch when the run was created — it may be
    the one that started the run. Passed over as one that does not match, the
    other, with the run's head commit, would be the one left, and the write
    job would be sent to it."""
    other = _as_the_api_lists(8, "open", OTHER, OF_THE_HEAD)
    other.update(change)
    assert _lines([other]) == [line]                 # what the filter makes of it, field by field
    prs_json = json.dumps([_as_the_api_lists(42, "open", SHA, OF_THE_HEAD), other])
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=prs_json)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [_not_as_expected(line)]
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("other", [
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "number": "8"},        # the number as a string
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "number": 8.5},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "number": None},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "state": ["open"]},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "merged_at": 1},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "head": {"sha": OTHER, "ref": 7, "repo": OF_THE_HEAD}},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD),
     "head": {"sha": OTHER, "ref": "feature/x", "repo": {"owner": {"login": 5}, "name": "fork"}}},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "head": "feature/x"},
    "not a pull request",
    # A string with a control character in it: a line break would end the line
    # there, and the separator would pass for one between two fields.
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "head": {"sha": OTHER, "ref": "feature/x\n", "repo": OF_THE_HEAD}},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD), "created_at": OPENED + "\n42"},
    {**_as_the_api_lists(8, "open", OTHER, OF_THE_HEAD),
     "head": {"sha": OTHER, "ref": "feature/x", "repo": {"owner": {"login": "someone"}, "name": "fork\u001fx"}}},
])
def test_lookup_fails_when_the_api_says_a_field_of_a_pull_request_in_another_shape_than_a_string(tmp_path, stand_in, other):
    """A field in a shape that is neither a string nor null: jq fails on the
    line, which fails gh, which fails the step. Each here is another pull
    request that was open on the branch when the run was created, so may be
    the one that started the run. Written out as text, each would go by: a
    number that is not one, a state in a list — or a branch that is not a
    string, left out as another branch, with the one that has the head commit
    of the run named in its place."""
    prs_json = json.dumps([_as_the_api_lists(42, "open", SHA, OF_THE_HEAD), other])
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json,json", run_json=RUN_JSON, prs_json=prs_json)
    assert proc.returncode != 0 and output == ""
    assert _said(proc) == [LISTING_FAILED] and "jq: error" in proc.stderr
    assert argv == [RUN_ARGV, LIST_ARGV]


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
def test_lookup_fails_when_the_run_does_not_name_the_repository_of_its_head(tmp_path, stand_in):
    """The one empty field that is not allowed besides the branch: with the
    repository of the head unknown, every pull request with the head commit
    would pass for a candidate. Read as a tab-separated line, the creation time
    shifted into its place and the run failed for that instead; it fails for
    this."""
    proc, output, argv = _run_lookup(tmp_path, stand_in, "json",
                                     run_json=json.dumps(_as_the_api_says_of_a_run(head_repository=None)))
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


def test_the_action_is_told_the_pull_request_of_the_event():
    """Under pull_request and pull_request_target the history on disk is that
    of the base of the pull request of the event. The action is given the
    event's number next to the one the workflow passes, and refuses the two
    where they are not one (test_gh_integration.py)."""
    yml = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert [line.strip() for line in yml.splitlines() if line.strip().startswith(("PR_NUMBER:", "EVENT_PR_NUMBER:"))] == [
        "PR_NUMBER: ${{ inputs.pull-request-number || github.event.pull_request.number }}",
        "EVENT_PR_NUMBER: ${{ github.event.pull_request.number }}"]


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
