# SPDX-License-Identifier: Apache-2.0
"""The command-line tool: the dates its `--before` takes, and the one it refuses."""
from __future__ import annotations

import json
import os
import subprocess
from functools import partial

import pytest

from reviewer_recommender import cli

BOTH, ALICE, NOBODY = ["alice", "bob"], ["alice"], []     # a candidate is named by its git author


def _clone(tmp_path) -> None:
    """A repository with the module `src`: one commit by alice, on 2026-11-01
    at 04:00 UTC, and one by bob, on 2026-11-15 in UTC."""
    repo = tmp_path / "r"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for name, email, when in (("alice", "a@x", "2026-11-01T04:00:00+00:00"),
                              ("bob", "b@x", "2026-11-15T00:00:00+00:00")):
        (repo / "src" / f"{name}.py").write_text("x=1\n")
        git = ["git", "-C", str(repo), "-c", f"user.name={name}", "-c", f"user.email={email}",
               "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "add", "."], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-q", "-m", name], check=True, capture_output=True,
                       env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def _names(tmp_path, capsys, *argv) -> list[str]:
    """The candidates the tool names for the clone, by author, sorted."""
    base = ["--repo", str(tmp_path / "r"), "--files", "src/alice.py,src/bob.py", "--json"]
    assert cli.main([*base, *argv]) == 0
    return sorted(c["name"] for c in json.loads(capsys.readouterr().out)["candidates"])


def test_before_takes_a_date_in_utc_and_one_in_a_zone(tmp_path, capsys):
    """git prints a date in UTC as ending in 'Z'. On Python 3.10 `fromisoformat`
    reads no such ending."""
    _clone(tmp_path)
    names = partial(_names, tmp_path, capsys)

    assert names("--before", "2026-12-01T00:00:00Z") == BOTH
    assert names("--before", "2026-12-01T00:00:00+00:00") == BOTH
    assert names("--before", "2026-11-08T00:00:00Z") == ALICE
    assert names("--before", "2026-11-08T08:00:00+08:00") == ALICE      # the same moment
    # git is given the same text and by it decides which commits stay, so the
    # four above do not tell how the tool itself read the date. The window
    # does: it is counted back from the date as the tool read it. Each cutoff
    # below puts the start of a seven-day window half an hour from alice's
    # commit, the first two after it and the last two before it. A tool that
    # read the date an hour off, early for the first pair or late for the
    # second, would give what the other pair gives.
    assert names("--before", "2026-11-08T04:30:00Z", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T12:30:00+08:00", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T03:30:00Z", "--window-days", "7") == ALICE
    assert names("--before", "2026-11-08T11:30:00+08:00", "--window-days", "7") == ALICE


def test_before_refuses_a_day_followed_by_z(tmp_path):
    """'2026-12-09Z' is no date. Taken as the midnight of that day in UTC, the
    tool would count from there, while git, given the same text, counts up to
    that day at the hour of the run: a commit of that day would come in."""
    _clone(tmp_path)
    argv = ["--repo", str(tmp_path / "r"), "--files", "src/alice.py,src/bob.py", "--json",
            "--before", "2026-12-09Z"]
    with pytest.raises(ValueError):
        cli.main(argv)


def test_before_takes_z_between_the_day_and_the_time_as_any_other_separator(tmp_path, capsys):
    """Only a 'Z' that ends a time is the zone. Between the day and the time
    Python takes any one character, and so does git."""
    _clone(tmp_path)
    names = partial(_names, tmp_path, capsys)
    assert names("--before", "2026-11-08Z12:30:00+08:00", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08Z11:30:00+08:00", "--window-days", "7") == ALICE
