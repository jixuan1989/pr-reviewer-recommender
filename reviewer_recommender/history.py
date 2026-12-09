# SPDX-License-Identifier: Apache-2.0
"""git-log based authorship signals per module.

Identity here is the git author, "Name <email>"; mapping it to a GitHub login
needs the API (see reviewlog.IdentityIndex).

Time semantics: the window (`--since`/`--before`) filters on the committer date,
as the commits API does; decay and "last active" use the author date.
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .modules import ModuleMap

SEP = "\x1f"

# The end of a time in UTC: the digits of the time, and before them the
# character that stands between the date and the time. It is neither a digit,
# nor the minus before the day of a date, nor the W before a week: of
# '2026-12-09Z' there is none.
_TIME_IN_UTC = re.compile(r"[^0-9-W][0-9]+Z$")


def parse_time(stamp: str) -> dt.datetime:
    """ISO-8601 timestamp, as GitHub or git gives it ('2026-11-03T07:04:59Z',
    '2026-11-03T15:04:59+08:00') -> aware datetime (UTC if it has no zone).

    Every timestamp the package reads goes through here, a commit's among them.
    Which forms are read is Python's to say: before 3.11 the zone has a colon
    ('+08:00') and a fraction of a second three or six digits.
    """
    if stamp.endswith("Z") and _TIME_IN_UTC.search(stamp):
        # A 'Z' after a time is UTC and stands for the offset '+00:00', which
        # Python 3.10 reads as well; the time may be the hour alone. Any other
        # 'Z' goes to the parser as it is. Between the day and the time it is
        # the separator there, after a day alone it is no date, and alone it is
        # nothing, on every version.
        stamp = stamp[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(stamp)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


@dataclass
class ModuleSignal:
    commits: int = 0
    weight: float = 0.0
    last: dt.datetime | None = None

    def add(self, when: dt.datetime, cfg: Config, ref: dt.datetime) -> None:
        self.commits += 1
        self.weight += cfg.decay(when, ref)
        if self.last is None or when > self.last:
            self.last = when


@dataclass
class AuthorHistory:
    modules: dict[str, ModuleSignal] = field(default_factory=dict)
    last_active: dt.datetime | None = None
    total_commits: int = 0


def head_commit(repo: Path) -> str:
    """Full SHA of the checked-out commit, the one whose history `git_log` reads."""
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, check=True, encoding="utf-8")
    return proc.stdout.strip()


def git_log(repo: Path, since: str, before: str | None = None) -> list[tuple[str, dt.datetime, list[str]]]:
    """[(author, date, [files])] in chronological reach of git log."""
    args = [
        "git", "-C", str(repo), "log", f"--since={since}",
        "--no-merges", "--name-only", f"--format=%an{SEP}%ae{SEP}%aI",
    ]
    if before:
        args.append(f"--before={before}")
    proc = subprocess.run(args, capture_output=True, check=True, encoding="utf-8")
    out: list[tuple[str, dt.datetime, list[str]]] = []
    author: str | None = None
    when: dt.datetime | None = None
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if SEP in line:
            if author and when:
                out.append((author, when, files))
            name, email, iso = (p.strip() for p in line.split(SEP))
            author, files = f"{name} <{email}>", []
            try:
                when = parse_time(iso)
            except ValueError:
                when = None
        elif line.strip() and author:
            files.append(line.strip())
    if author and when:
        out.append((author, when, files))
    return out


def collect_events(
    repo: Path, mmap: ModuleMap, since: str, before: str | None = None
) -> list[tuple[str, dt.datetime, set[str]]]:
    """Raw (author, when, modules) events — parameter-independent, for tuning reuse."""
    return [
        (author, when, {mmap.of(f) for f in files})
        for author, when, files in git_log(repo, since, before)
    ]


def materialize(
    events: list[tuple[str, dt.datetime, set[str]]], cfg: Config, ref: dt.datetime
) -> dict[str, AuthorHistory]:
    history: dict[str, AuthorHistory] = {}
    for author, when, mods in events:
        h = history.setdefault(author, AuthorHistory())
        h.total_commits += 1
        if h.last_active is None or when > h.last_active:
            h.last_active = when
        for m in mods:
            h.modules.setdefault(m, ModuleSignal()).add(when, cfg, ref)
    return history


def collect_history(
    repo: Path,
    mmap: ModuleMap,
    cfg: Config,
    ref: dt.datetime,
    since_days: int | None = None,
    before: str | None = None,
) -> dict[str, AuthorHistory]:
    """git log -> per-author per-module decayed commit signals."""
    days = since_days or cfg.window_days
    since = (ref - dt.timedelta(days=days)).isoformat()
    return materialize(collect_events(repo, mmap, since, before), cfg, ref)
