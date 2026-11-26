# SPDX-License-Identifier: Apache-2.0
"""The two workflows for repositories that do not allow pull_request_target,
and what makes them safe to run with a write token.

Plain text checks on purpose: no YAML package, and each property guarded here
comes down to individual lines staying as they are. The lookup step is the one
piece of shell in the files, so it is run as well, under the shell GitHub gives
a `run:` block, with stubs for `gh` and `sleep`.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNAL = "workflow-example-signal.yml"
PRIVILEGED = "workflow-example-workflow-run.yml"
BASH = shutil.which("bash")
SHA = "0123456789abcdef0123456789abcdef01234567"

# Stands in for `gh pr list`. Answers come from the comma-separated plan in
# GH_PLAN, one per call: "-" an empty result, "!" a failed query, anything else
# is printed.
STUB_GH = """#!/bin/sh
n=$(cat "$GH_CALLS" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$GH_CALLS"
answer=$(printf '%s\\n' "$GH_PLAN" | cut -d, -f"$n")
[ "$answer" = "!" ] && { echo "gh: the search failed (stub)" >&2; exit 1; }
[ "$answer" = "-" ] && answer=""
echo "$answer"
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
    return out


# ---------- the signal workflow ----------

def test_signal_workflow_has_nothing_a_pull_request_could_take():
    """It is defined by the PR that triggers it, so anything it holds is held
    by whoever opens a PR."""
    lines = _active(SIGNAL)
    text = "\n".join(lines)
    assert _top(lines) == ["name: reviewer-signal", "on:", "permissions: {}", "jobs:"]
    assert _children(_block(lines, "on:")) == ["pull_request:"]
    assert "uses:" not in text                         # nothing is checked out, no action runs
    assert "secrets." not in text and "github.token" not in text
    assert [line.strip() for line in lines if line.strip().startswith("- ")] == \
        ['- run: echo "reviewer-recommend runs when this workflow completes"']


# ---------- the workflow with the write token ----------

def test_privileged_workflow_runs_from_the_signal_only_and_only_for_a_pull_request():
    lines = _active(PRIVILEGED)
    assert _top(lines) == ["name: reviewer-recommend", "on:", "permissions: {}", "jobs:"]
    assert "permissions: {}" in lines                  # nothing at the top level

    trigger = _block(lines, "on:")
    assert _children(trigger) == ["workflow_run:"]
    signal_name = next(line for line in _active(SIGNAL) if line.startswith("name:")).split(":", 1)[1].strip()
    written = [line.strip() for line in trigger]
    assert f'workflows: ["{signal_name}"]' in written   # listed by name, not by a pattern
    assert "types: [completed]" in written

    job = _block(lines, "  recommend:")
    condition = "\n".join(job[1:4])                    # the `if:` right under the job
    assert "github.event.workflow_run.event == 'pull_request'" in condition
    assert "github.event.workflow_run.conclusion == 'success'" in condition


def test_privileged_job_gets_two_scopes_and_the_event_contributes_three_fields():
    lines = _active(PRIVILEGED)
    job = _block(lines, "  recommend:")
    assert _block(job, "    permissions:")[1:] == ["      contents: read", "      pull-requests: write"]
    # The job, not the step: whatever the lookup step may read, the token is the same.
    assert set(re.findall(r"github\.event\.[\w.]+", "\n".join(lines))) == {
        "github.event.workflow_run.event",
        "github.event.workflow_run.conclusion",
        "github.event.workflow_run.head_sha",          # set by GitHub; a PR cannot forge it
    }


def test_head_commit_reaches_the_shell_through_env_and_is_checked_before_use():
    job = _block(_active(PRIVILEGED), "  recommend:")
    lookup = _block(job, "      - name: Find the pull request")
    assert "          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}" in lookup
    assert "          GH_TOKEN: ${{ github.token }}" in lookup
    scripts = _run_scripts(lookup)
    assert scripts[0] == ('[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || '
                          '{ echo "::error::head sha is not a commit SHA"; exit 1; }')
    lookup_line = next(line for line in scripts if line.startswith("PR=$(gh pr list"))
    assert '--state open --search "$HEAD_SHA"' in lookup_line
    script = "\n".join(scripts)
    assert 'select(.headRefOid == \\"$HEAD_SHA\\")' in script   # the head, exactly
    assert script.count("PR=$(gh pr list") == 1 and "sleep 10" in script   # asked again, the same way
    # No pipe after gh: under the default shell a failed query would then end
    # as "no pull request" and skip the recommendation with a green run.
    assert "| head" not in script and '--jq "[.[] | select' in script


def test_no_expression_is_interpolated_into_a_shell_script():
    """Values from the event reach the shell through env: or not at all."""
    job = _block(_active(PRIVILEGED), "  recommend:")
    assert "${{" not in "\n".join(_run_scripts(job))


def _run_lookup(tmp_path: Path, plan: str, head_sha: str):
    """Run the lookup step's script the way GitHub runs a `run:` block that names
    no shell — `bash -e` — with the stubs ahead in PATH. Returns the process and
    what was written to GITHUB_OUTPUT."""
    job = _block(_active(PRIVILEGED), "  recommend:")
    script = tmp_path / "lookup.sh"
    script.write_text("\n".join(_run_scripts(_block(job, "      - name: Find the pull request"))) + "\n",
                      encoding="utf-8")
    for name, body in (("gh", STUB_GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (tmp_path / name).write_text(body, encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    output = tmp_path / "output"
    proc = subprocess.run(
        [BASH, "-e", str(script)],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "GH_PLAN": plan, "GH_CALLS": str(tmp_path / "calls"),
             "GH_TOKEN": "t", "REPO": "o/r", "HEAD_SHA": head_sha, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True,
    )
    return proc, output.read_text(encoding="utf-8") if output.exists() else ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
@pytest.mark.parametrize("plan, written", [("42", "number=42\n"), ("-,7", "number=7\n"), ("-,-,-", "number=\n")])
def test_lookup_asks_again_and_reports_when_there_is_no_pull_request(tmp_path, plan, written):
    """GitHub's search can take a moment to list a pull request that was just
    opened: an empty first answer is not yet "the author pushed again"."""
    proc, output = _run_lookup(tmp_path, plan, SHA)
    assert (proc.returncode, output) == (0, written)
    assert ("nothing to recommend" in proc.stdout) == (plan == "-,-,-")
    assert proc.stderr == ""


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_fails_when_the_search_fails(tmp_path):
    """A failed query must not read as "no pull request": that would skip the
    recommendation and leave a green run."""
    proc, output = _run_lookup(tmp_path, "!", SHA)
    assert proc.returncode != 0 and output == ""
    assert "the search failed" in proc.stderr


@pytest.mark.skipif(BASH is None, reason="needs bash")
def test_lookup_stops_at_a_head_that_is_not_a_commit_sha(tmp_path):
    proc, output = _run_lookup(tmp_path, "42", "abc; echo pwned")
    assert proc.returncode != 0 and output == ""
    assert "::error::" in proc.stdout and "pwned" not in proc.stdout + proc.stderr


def test_nothing_runs_before_a_pull_request_was_found():
    job = _block(_active(PRIVILEGED), "  recommend:")
    steps = [line for line in job if re.match(r"      - ", line)]
    assert steps[0] == "      - name: Find the pull request"
    assert steps[1:] and all(step == "      - if: steps.pr.outputs.number != ''" for step in steps[1:])


def test_the_action_is_pinned_and_gets_the_number_it_was_given():
    lines = _body(PRIVILEGED)                          # commented-out lines included
    for ref in re.findall(r"uses:\s*(\S+)", "\n".join(lines)):
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}|OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA|"
                            r"\./[\w./-]+", ref), ref
    job = _block(_active(PRIVILEGED), "  recommend:")
    step = _block(job, "      - if: steps.pr.outputs.number != ''")
    assert "          github-token: ${{ secrets.GITHUB_TOKEN }}" in step
    assert "          pull-request-number: ${{ steps.pr.outputs.number }}" in step


def test_readme_shows_the_two_workflows_as_they_are():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    shown = re.findall(r"```yaml\n(.*?)\n```", readme, flags=re.S)
    for name in (SIGNAL, PRIVILEGED):
        assert "\n".join(_body(name)) in shown, f"README.md does not show {name} as it is"
