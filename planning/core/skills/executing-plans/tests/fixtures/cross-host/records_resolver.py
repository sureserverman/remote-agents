#!/usr/bin/env python3
"""Test-only records-resolver adapter for the cross-host fixture.

Prints the directory passed as its first argument, so a test can point the
records home at a scratch directory outside the repository without a real
resolver. Usage (by records_home.py): `python3 this.py HOME --project REPO
[--for-write]`.
"""
import sys
from pathlib import Path


def main(argv):
    if len(argv) < 2:
        print("records_resolver fixture: expected HOME --project REPO", file=sys.stderr)
        return 2
    home = Path(argv[1])
    if not home.is_dir():
        print(f"records_resolver fixture: missing records home {home}", file=sys.stderr)
        return 2
    print(home.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
