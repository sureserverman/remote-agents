#!/usr/bin/env python3
"""Each host's fork of context-usage.py holds core's rule for a master's owed close-out, word for word.

    python3 scripts/tests/test-context-usage-forks.py

Core's own suite (test-context-usage.py, group 14c) runs that rule over every case. A fork runs
two of them, so a part of the rule lost in a fork (the plan taken from the run state, its place
before the owner's rollover request) would not show there. It shows here.
"""
import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLACE = "skills/executing-plans/scripts/context-usage.py"


def rule(path):
    """(closeout_owed(), the first branch of verdict()), as source."""
    text = path.read_text(encoding="utf-8")
    found = {n.name: n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef)}
    first = next(n for n in found["verdict"].body if isinstance(n, ast.If))
    return ast.get_source_segment(text, found["closeout_owed"]), ast.get_source_segment(text, first)


core = rule(REPO / "core" / PLACE)
forks = sorted((REPO / "hosts").glob(f"*/overrides/{PLACE}"))
wrong = [str(f.relative_to(REPO)) for f in forks if rule(f) != core]
if "_closeout_owed" not in core[1]:
    wrong.append("core: the owed close-out is not the first rule of verdict()")
if len(forks) < 3:
    wrong.append(f"{len(forks)} forks found, 3 expected")
print("\n".join(["FAIL:"] + wrong) if wrong else f"OK: {len(forks)} forks hold core's rule")
sys.exit(1 if wrong else 0)
