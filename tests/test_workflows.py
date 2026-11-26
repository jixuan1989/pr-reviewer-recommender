# SPDX-License-Identifier: Apache-2.0
"""The workflows for repositories that do not allow pull_request_target,
and what makes them safe to run with a write token.

Plain text checks on purpose: no YAML package, and each property guarded here
comes down to individual lines staying as they are. Where a block is short it is
compared as a whole, so that nothing can be added to it: no permission, no
second expression, no step. The lookup step is the one piece of shell in the
files, so it is run as well, under the shell GitHub gives a `run:` block, with a
stand-in for `gh` that notes down how it was called and `sleep`. Where jq is
installed, the stand-in answers with pull requests and the workflow's own jq
filter picks one.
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

# Stands in for `gh pr list`, and for nothing else: any other call fails. What it
# prints comes from the comma-separated plan in GH_PLAN, one entry per call: "!"
# a failed query, "-" nothing found, "json" the pull requests in GH_JSON through
# the jq filter the workflow passes, anything else is printed as it is. The
# arguments of every call go to GH_ARGS, calls separated by \036 and words by \031.
STUB_GH = """#!/bin/sh
n=$(cat "$GH_CALLS" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$GH_CALLS"
[ "$#" -ge 2 ] && [ "$1 $2" = "pr list" ] || { echo "stub gh: expected 'gh pr list', got: $*" >&2; exit 99; }
[ -s "$GH_ARGS" ] && printf '\\036' >> "$GH_ARGS"
for a in "$@"; do printf '%s\\037' "$a" >> "$GH_ARGS"; done
answer=$(printf '%s\\n' "$GH_PLAN" | cut -d, -f"$n")
[ "$answer" = "!" ] && { echo "gh: the search failed (stub)" >&2; exit 1; }
if [ "$answer" = json ]; then
  while [ $# -ge 2 ]; do
    [ "$1" = "--jq" ] && break
    shift
  done
  printf '%s' "$GH_JSON" | jq "${2:-.}"
else
  [ "$answer" = "-" ] && answer=""
  echo "$answer"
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
    would leave it without a recommendation."""
    assert _active(SIGNAL) == [
        "name: reviewer-signal",
        "",
        "on:",
        "  pull_request:",
        "    types: [opened, ready_for_review, synchronize]",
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

    # The `if:` right under the first job, as a whole: only a run of the signal
    # workflow that a pull request started, and that finished normally.
    assert _job(PRIVILEGED, "find")[:4] == [
        "  find:",
        "    if: >-",
        "      github.event.workflow_run.event == 'pull_request' &&",
        "      github.event.workflow_run.conclusion == 'success'",
    ]
    assert _children(_job(PRIVILEGED, "find")) == [
        "if: >-", "runs-on: ubuntu-latest", "timeout-minutes: 5", "permissions:", "outputs:", "steps:"]
    assert _children(_job(PRIVILEGED, "recommend")) == [
        "needs: find", "if: needs.find.outputs.number != ''", "runs-on: ubuntu-latest",
        "timeout-minutes: 15", "concurrency:", "permissions:", "steps:"]


def test_each_job_gets_only_what_it_needs_and_the_event_contributes_three_fields():
    find, recommend = _job(PRIVILEGED, "find"), _job(PRIVILEGED, "recommend")
    assert _block(find, "    permissions:")[1:] == ["      pull-requests: read"]
    assert _block(recommend, "    permissions:")[1:] == ["      contents: read", "      pull-requests: write"]
    assert "uses:" not in "\n".join(find)              # the job that looks the PR up runs nothing else
    assert "run:" not in "\n".join(recommend)          # the job that holds the token runs only the action
    # Everything the two jobs ask for in an expression, each counted. The other
    # two fields of the event are read in the `if:` of the find job, which needs
    # no `${{ }}` and is compared line by line in the test above.
    assert sorted(_expressions(find + recommend)) == sorted([
        "github.event.workflow_run.head_sha",          # set by GitHub; a PR cannot forge it
        "github.token", "github.repository",
        "steps.pr.outputs.number",
        "needs.find.outputs.number", "needs.find.outputs.number",
        "secrets.GITHUB_TOKEN",
    ])
    assert len(re.findall(r"github\.event", "\n".join(find + recommend))) == 3   # and of the event, nothing else


LOOKUP_SCRIPT = [
    '[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::head sha is not a commit SHA"; exit 1; }',
    "PR=",
    "for attempt in 1 2 3; do",
    '[ "$attempt" = 1 ] || sleep 10',
    'PR=$(gh pr list -R "$REPO" --state open --search "$HEAD_SHA" \\',
    "--json number,headRefOid --limit 100 \\",
    '--jq "[.[] | select(.headRefOid == \\"$HEAD_SHA\\")] | if length == 1 then .[0].number else empty end")',
    '[ -n "$PR" ] && break',
    "done",
    '[ -n "$PR" ] || echo "no single open pull request with head $HEAD_SHA: nothing to recommend"',
    'echo "number=$PR" >> "$GITHUB_OUTPUT"',
]

# What the lookup hands `gh` once the shell has read LOOKUP_SCRIPT.
LOOKUP_ARGV = [
    "pr", "list", "-R", "o/r", "--state", "open", "--search", SHA,
    "--json", "number,headRefOid", "--limit", "100",
    # the shell has put the head commit into the filter, inside the quotes
    "--jq", f'[.[] | select(.headRefOid == "{SHA}")] | if length == 1 then .[0].number else empty end',
]


def test_head_commit_reaches_the_shell_through_env_and_is_checked_before_use():
    lookup = _block(_job(PRIVILEGED, "find"), "      - name: Find the pull request")
    assert _children(lookup) == ["id: pr", "env:", "run: |"]   # no permissions, no `continue-on-error`, …
    assert _block(lookup, "        env:")[1:] == [
        "          GH_TOKEN: ${{ github.token }}",
        "          REPO: ${{ github.repository }}",
        "          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}",
    ]
    assert _run_scripts(lookup) == LOOKUP_SCRIPT
    script = "\n".join(LOOKUP_SCRIPT)
    # No pipe after gh: under the default shell a failed query would then end
    # as "no pull request" and skip the recommendation with a green run.
    assert "| head" not in script and "| tail" not in script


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
    assert step[1:] == [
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
        "on:", "  pull_request_target:", "    types: [opened, ready_for_review]"]
    assert [line for line in _block(lines, "permissions:") if line] == [
        "permissions:", "  contents: read", "  pull-requests: write"]
    job = _block(lines, "  recommend:")
    assert _children(job) == ["if: github.event.pull_request.draft == false", "runs-on: ubuntu-latest",
                              "concurrency:", "steps:"]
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

def _run_lookup(tmp_path: Path, plan: str, head_sha: str, candidates: str = "[]"):
    """Run the lookup step's script the way GitHub runs a `run:` block that names
    no shell — `bash -e` — with the stubs ahead in PATH. Returns the process,
    what was written to GITHUB_OUTPUT, and the arguments of every `gh` call."""
    script = tmp_path / "lookup.sh"
    script.write_text("\n".join(_run_scripts(_block(_job(PRIVILEGED, "find"), "      - name: Find the pull request"))) + "\n",
                      encoding="utf-8")
    calls, argv = tmp_path / "calls", tmp_path / "argv"
    for name, body in (("gh", STUB_GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (tmp_path / name).write_text(body, encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    output = tmp_path / "output"
    proc = subprocess.run(
        [BASH, "-e", str(script)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GH_PLAN": plan, "GH_CALLS": str(calls), "GH_ARGS": str(argv),
             "GH_JSON": candidates, "GH_TOKEN": "t", "REPO": "o/r", "HEAD_SHA": head_sha,
             "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True,
    )
    noted = argv.read_text(encoding="utf-8") if argv.exists() else ""
    return proc, output.read_text(encoding="utf-8") if output.exists() else "", \
        [call.split("\x1f")[:-1] for call in noted.split("\x1e")] if noted else []


NOT_FOUND = "number=\n"


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("plan, written, asked", [("42", "number=42\n", 1), ("-,7", "number=7\n", 2),
                                                  ("-,-,-", NOT_FOUND, 3)])
def test_lookup_asks_again_and_reports_when_there_is_no_pull_request(tmp_path, plan, written, asked):
    """GitHub's search can take a moment to list a pull request that was just
    opened: an empty first answer is not yet "the author pushed again"."""
    proc, output, argv = _run_lookup(tmp_path, plan, SHA)
    assert (proc.returncode, output) == (0, written)
    assert ("nothing to recommend" in proc.stdout) == (written == NOT_FOUND)
    # The same complete query every time: this repository, open pull requests,
    # the head commit, both fields the filter needs, 100 of them.
    assert argv == [LOOKUP_ARGV] * asked and proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_search_fails(tmp_path):
    """A failed query must not read as "no pull request": that would skip the
    recommendation and leave a green run."""
    proc, output, _ = _run_lookup(tmp_path, "!", SHA)
    assert proc.returncode != 0 and output == ""
    assert "the search failed" in proc.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_stops_at_a_head_that_is_not_a_commit_sha(tmp_path):
    proc, output, argv = _run_lookup(tmp_path, "42", "abc; echo pwned")
    assert proc.returncode != 0 and output == ""
    assert "::error::" in proc.stdout and "pwned" not in proc.stdout + proc.stderr
    assert argv == []                                 # the head was not passed to anything


def _candidates(*pairs):
    """What `gh pr list --json number,headRefOid` prints: (number, head commit)."""
    return json.dumps([{"number": number, "headRefOid": head} for number, head in pairs])


@pytest.mark.skipif(BASH is None or JQ is None, reason="needs bash and jq")
@pytest.mark.parametrize("candidates, written", [
    (_candidates((42, SHA)), "number=42\n"),                                   # one pull request has this head
    (_candidates((7, "f" * 40), (42, SHA), (9, "a" * 40)), "number=42\n"),      # among others found by the search
    (_candidates((42, "f" * 40), (42, SHA[:-1] + "0")), NOT_FOUND),            # the head is compared in full
    (_candidates((7, SHA), (8, SHA)), NOT_FOUND),                              # two pull requests have it: neither
])
def test_lookup_takes_a_pull_request_only_when_the_head_commit_names_one(tmp_path, candidates, written):
    """The jq filter as the workflow writes it, run by jq on what the API answers."""
    proc, output, argv = _run_lookup(tmp_path, "json", SHA, candidates)
    assert (proc.returncode, output) == (0, written)
    assert len(argv) == (1 if written != NOT_FOUND else 3)
    assert ("nothing to recommend" in proc.stdout) == (written == NOT_FOUND)


def test_the_action_is_pinned_and_gets_the_number_it_was_given():
    """Every `uses:` of the two examples, in the lines that run and in the
    commented-out vendored form alike, is a commit or a path into the repository."""
    pinned = r"[\w.-]+/[\w.-]+@[0-9a-f]{40}|OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA|\./[\w./-]+"
    for name in (PRIVILEGED, LEGACY):
        for ref in re.findall(r"uses:\s*(\S+)", "\n".join(_body(name))):
            assert re.fullmatch(pinned, ref), f"{name}: {ref}"


def test_the_vendored_form_pins_its_checkout_to_the_commit_action_yml_pins():
    """The vendored form is in the example as comments, and in README, for
    whoever uses it to copy. Its checkout runs in the job that holds the token,
    so it is held to the commit `action.yml` holds itself to."""
    action = (ROOT / "action.yml").read_text(encoding="utf-8")
    own = re.search(r"uses:\s*(actions/checkout@[0-9a-f]{40})", action)
    assert own, "action.yml does not pin actions/checkout to a commit"
    shown = [line for line in _body(LEGACY) if "uses: actions/checkout@" in line]
    shown += [line for line in (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
              if "uses: actions/checkout@" in line]
    assert len(shown) == 2                             # once in the example, once in README
    for line in shown:
        assert re.search(rf"uses:\s*{own.group(1)}(\s|$)", line), line


def test_readme_shows_the_two_workflows_as_they_are():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    shown = re.findall(r"```yaml\n(.*?)\n```", readme, flags=re.S)
    for name in (SIGNAL, PRIVILEGED):
        assert shown.count("\n".join(_body(name))) == 1, f"README.md does not show {name} as it is, once"
