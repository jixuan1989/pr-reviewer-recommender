# SPDX-License-Identifier: Apache-2.0
"""The command-line tool: the dates its `--before` takes, the one it refuses, and
what git is given of them."""
from __future__ import annotations

import json
import os
import subprocess
from functools import partial

import pytest

from reviewer_recommender import cli, history

BOTH, ALICE, NOBODY = ["alice", "bob"], ["alice"], []     # a candidate is named by its git author


def _commit(repo, name: str, email: str, when: str) -> None:
    """One commit by `name`, with the new file `src/<name>.py`, made at `when`."""
    (repo / "src" / f"{name}.py").write_text("x=1\n")
    git = ["git", "-C", str(repo), "-c", f"user.name={name}", "-c", f"user.email={email}",
           "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "."], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", name], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def _clone(tmp_path) -> None:
    """A repository with the module `src`: one commit by alice, on 2026-11-01
    at 04:00 UTC, and one by bob, on 2026-11-15 in UTC."""
    repo = tmp_path / "r"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _commit(repo, "alice", "a@x", "2026-11-01T04:00:00+00:00")
    _commit(repo, "bob", "b@x", "2026-11-15T00:00:00+00:00")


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
    # Both commits are a week from these dates, so the four above do not tell
    # how the tool itself read the date, nor does which commit git leaves out:
    # it is given the date as the tool read it
    # (`test_git_is_given_the_date_as_the_tool_read_it`). The window tells: it
    # is counted back from the date as the tool read it. Each cutoff
    # below puts the start of a seven-day window half an hour from alice's
    # commit, the first two after it and the last two before it. A tool that
    # read the date an hour off, early for the first pair or late for the
    # second, would give what the other pair gives.
    assert names("--before", "2026-11-08T04:30:00Z", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T12:30:00+08:00", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T03:30:00Z", "--window-days", "7") == ALICE
    assert names("--before", "2026-11-08T11:30:00+08:00", "--window-days", "7") == ALICE


def test_before_refuses_a_day_followed_by_z(tmp_path):
    """'2026-12-09Z' is no date, and Python's parser refuses it on every version.
    With the Z replaced it would be read, on every version, as the midnight of
    that day."""
    _clone(tmp_path)
    argv = ["--repo", str(tmp_path / "r"), "--files", "src/alice.py,src/bob.py", "--json",
            "--before", "2026-12-09Z"]
    with pytest.raises(ValueError):
        cli.main(argv)


def test_before_takes_z_between_the_day_and_the_time_as_any_other_separator(tmp_path, capsys):
    """Only a 'Z' that ends a time is the zone. Between the day and the time
    Python takes any one character: the form reads as the one with T."""
    _clone(tmp_path)
    names = partial(_names, tmp_path, capsys)
    assert names("--before", "2026-11-08Z12:30:00+08:00", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08Z11:30:00+08:00", "--window-days", "7") == ALICE


def test_git_is_given_the_date_as_the_tool_read_it(tmp_path, capsys, monkeypatch):
    """git does not read every date the tool reads. A day alone, or with a time
    it does not read, is that day at the time of the run; a time without a zone
    is by the clock of the machine. Given the text, git would bound the history
    elsewhere than where the tool counts the window from. It is given the date
    as the tool read it instead, in UTC and at both ends of the window."""
    _clone(tmp_path)
    given = []
    git_log = history.git_log

    def recording(repo, since, before=None):
        given.append((since, before))
        return git_log(repo, since, before)

    monkeypatch.setattr(history, "git_log", recording)
    names = partial(_names, tmp_path, capsys)

    assert names("--before", "2026-11-08") == ALICE
    assert names("--before", "2026-11-08 12:30", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08:12Z", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T12:30:00+08:00", "--window-days", "7") == NOBODY
    assert names("--before", "2026-11-08T20:30:00+08:00:30", "--window-days", "7") == NOBODY
    assert given == [("2025-11-08T00:00:00+00:00", "2026-11-08T00:00:00+00:00"),
                     ("2026-11-01T12:30:00+00:00", "2026-11-08T12:30:00+00:00"),
                     ("2026-11-01T12:00:00+00:00", "2026-11-08T12:00:00+00:00"),
                     ("2026-11-01T04:30:00+00:00", "2026-11-08T04:30:00+00:00"),
                     ("2026-11-01T12:29:30+00:00", "2026-11-08T12:29:30+00:00")]


def test_an_offset_git_does_not_read_as_written_bounds_the_history_where_the_tool_reads_it(
        tmp_path, capsys):
    """git does not read an offset with seconds, or with a fraction of a second,
    as Python does, and isoformat() writes an offset as Python read it.
    '2026-11-08T20:30:00+08:00:30' is 12:29:30 UTC: git takes the hours and the
    minutes of an offset only, so it would start the window, of seven days, at
    12:30:00, without erin's commit of 15 seconds after the start, and stop the
    history at 12:30:00, with dave's, of 15 seconds after the date. The date is
    read into UTC first."""
    _clone(tmp_path)
    _commit(tmp_path / "r", "erin", "e@x", "2026-11-01T12:29:45+00:00")
    _commit(tmp_path / "r", "dave", "d@x", "2026-11-08T12:29:45+00:00")
    names = partial(_names, tmp_path, capsys)
    seven = ("--window-days", "7")

    assert names("--before", "2026-11-08T20:30:00+08:00:30", *seven) == ["erin"]
    # An offset with a fraction of a second, which Python 3.11 and later read:
    # the date is 11:57 UTC, and git read the text as written as 11:57:00. As
    # isoformat() writes it, git read 12:49:00; which moment it takes from such
    # an offset depends on the digits of the fraction.
    fractional = "2026-11-08T11:58:00.125+00:01:00.125"
    try:
        history.parse_time(fractional)
    except ValueError:                           # the parser of Python 3.10
        with pytest.raises(ValueError):
            names("--before", fractional, *seven)
    else:
        assert names("--before", fractional, *seven) == ["erin"]


def test_a_time_without_a_zone_bounds_the_history_where_the_tool_reads_it(
        tmp_path, capsys, monkeypatch):
    """git takes a time without a zone by the clock of the machine, the tool as
    UTC. On a machine five hours east of UTC, git would stop the history at
    07:30 UTC for '2026-11-08 12:30' and leave out carol's commit of that
    morning, which is before the date as the tool read it. bob's, after it,
    stays out."""
    _clone(tmp_path)
    _commit(tmp_path / "r", "carol", "c@x", "2026-11-08T10:00:00+00:00")
    monkeypatch.setenv("TZ", "<+05>-5")       # by POSIX: five hours east of UTC
    zone = subprocess.run(["git", "-C", str(tmp_path / "r"), "log", "-1", "--date=format-local:%z",
                           "--format=%ad"], check=True, capture_output=True, text=True).stdout
    assert zone == "+0500\n"                   # in effect for git, or the test proves nothing
    names = partial(_names, tmp_path, capsys)
    assert names("--before", "2026-11-08 12:30") == ["alice", "carol"]
