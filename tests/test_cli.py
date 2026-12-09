# SPDX-License-Identifier: Apache-2.0
"""The command-line tool: its `--before` takes a date in UTC and one in a zone."""
from __future__ import annotations

import json
import os
import subprocess

from reviewer_recommender import cli


def _clone(tmp_path) -> None:
    """A repository with the module `src`: one commit by alice, on 2026-11-01 in
    UTC, and one by bob, on 2026-11-15 in UTC."""
    repo = tmp_path / "r"
    (repo / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for name, email, when in (("alice", "a@x", "2026-11-01T00:00:00+00:00"),
                              ("bob", "b@x", "2026-11-15T00:00:00+00:00")):
        (repo / "src" / f"{name}.py").write_text("x=1\n")
        git = ["git", "-C", str(repo), "-c", f"user.name={name}", "-c", f"user.email={email}",
               "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "add", "."], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-q", "-m", name], check=True, capture_output=True,
                       env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def test_before_takes_a_date_in_utc_and_one_in_a_zone(tmp_path, capsys):
    """git prints a date in UTC as ending in 'Z'. On Python 3.10 `fromisoformat`
    reads no such ending."""
    _clone(tmp_path)

    def names(*before):
        argv = ["--repo", str(tmp_path / "r"), "--files", "src/alice.py,src/bob.py", "--json", *before]
        assert cli.main(argv) == 0
        return sorted(c["name"] for c in json.loads(capsys.readouterr().out)["candidates"])

    both, alice = ["alice", "bob"], ["alice"]       # a candidate is named by its git author
    assert names("--before", "2026-12-01T00:00:00Z") == both
    assert names("--before", "2026-12-01T00:00:00+00:00") == both
    assert names("--before", "2026-11-08T00:00:00Z") == alice
    assert names("--before", "2026-11-08T08:00:00+08:00") == alice     # the same moment
