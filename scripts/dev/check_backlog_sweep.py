#!/usr/bin/env python3
"""Check that a sweep of the backlog left no entry as it was.

    python3 scripts/dev/check_backlog_sweep.py --sweep DATE --entries BL-203,BL-210 FILE
    python3 scripts/dev/check_backlog_sweep.py --sweep DATE --all FILE

An entry passes when it has no heading left in FILE, or holds a `Re-verified:` line that names the
`sweep of DATE`. `--all` asks that of every entry in FILE, except one whose `Source:` line names
the sweep, which the sweep itself opened.

Exit 0: every one passes. Exit 1: the ones left are listed. Exit 2: the question cannot be
answered, because FILE is not a readable register or an id was never allocated. It only reads.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

_ID = re.compile(r"BL-(SP-)?(\d{3,})")
_HEADING = re.compile(rf"^## ({_ID.pattern})\b", re.MULTILINE)
_SECTION = re.compile(r"^## ", re.MULTILINE)
#: The register's own statement, which outlives the entry it names.
_HIGHEST = re.compile(rf"highest\s+heading\s+ever\s+allocated\s+is\s+\*\*({_ID.pattern})\*\*")


class Unanswerable(Exception):
    """The question cannot be answered, which is never a pass."""


def read_entries(text: str) -> dict[str, str]:
    """Each open entry's text, by its id."""
    entries = {}
    for found in _HEADING.finditer(text):
        end = _SECTION.search(text, found.end())
        entries[found[1]] = text[found.start() : end.start() if end else len(text)]
    return entries


def was_allocated(entry: str, text: str, entries: dict[str, str]) -> bool:
    """Whether the id was ever given out. A closed entry leaves no heading, so it is judged by the
    highest id of its series."""
    asked = _ID.fullmatch(entry)
    if asked is None:
        return False
    known = [_ID.fullmatch(name) for name in [*entries, *(m[1] for m in _HIGHEST.finditer(text))]]
    numbers = [int(name[2]) for name in known if name is not None and name[1] == asked[1]]
    return 0 < int(asked[2]) <= max(numbers, default=0)


def _names(entry_text: str, field: str, sweep: str) -> bool:
    return any(
        line.startswith(f"- **{field}:**") and f"sweep of {sweep}" in line
        for line in entry_text.splitlines()
    )


def left_as_they_were(text: str, sweep: str, asked: list[str] | None) -> list[str]:
    """The entries with a heading and no stamp of this sweep. `asked` is None for all of them."""
    entries = read_entries(text)
    if not entries and not _HIGHEST.search(text):
        raise Unanswerable("the file holds no backlog entry and names no highest id")
    if asked is None:
        asked = [name for name, body in entries.items() if not _names(body, "Source", sweep)]
    unknown = [name for name in asked if not was_allocated(name, text, entries)]
    if unknown:
        raise Unanswerable(f"never allocated: {', '.join(name or '(empty)' for name in unknown)}")
    return [
        name
        for name in asked
        if name in entries and not _names(entries[name], "Re-verified", sweep)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--sweep", required=True, type=date.fromisoformat, metavar="DATE")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--entries", metavar="A,B")
    which.add_argument("--all", action="store_true")
    parser.add_argument("file", type=Path)
    given = parser.parse_args()
    asked = None if given.all else [name.strip() for name in given.entries.split(",")]
    try:
        text = given.file.read_text(encoding="utf-8")
        left = left_as_they_were(text, given.sweep.isoformat(), asked)
    except (OSError, UnicodeDecodeError, Unanswerable) as error:
        print(f"cannot check {given.file}: {error}", file=sys.stderr)
        return 2
    for name in left:
        print(f"{name}: still open, with no Re-verified line of the sweep of {given.sweep}")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
