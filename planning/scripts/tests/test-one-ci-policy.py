#!/usr/bin/env python3
"""Core and every host's build give one rule for when CI runs and when a release waits for it.

The rule: the full suite runs in CI on a pull request and on a manual run, a release waits for one
run on the commit it tags, and a tree with a passing run is cited, never run again. Each reference
that says a part of it is read in core and in the build of each `hosts/<host>/host.yaml`, so a host
whose copy keeps the older rule fails here by name.
"""
import importlib.util
import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[2]
SAYS = {
    "skills/planning-projects/references/test-scope-tiers.md": (
        "The full suite belongs to CI, which runs it on pull requests and on a manual run",
        "Before a release tag is offered, start that run on the commit to be tagged, wait for it "
        "once, and cite it.",
        "A release procedure a plan writes follows the same rule",
    ),
    "skills/executing-plans/references/close-out.md": (
        "A merge, push or tag whose tree already has a passing CI run cites that run and does not "
        "wait for another",
        "Only a merge that makes a new tree waits",
        "A release procedure a plan writes follows the same rule",
    ),
    "skills/project-maturity/references/maturity-axes.md": (
        "that CI runs on pull requests, or by hand before a release, is sufficient",
        "a run on the branch or pull request it came from counts when the tree is the same",
    ),
}
# Written in two parts, so that a search of the tree for the old sentence finds no copy of it here.
OLD = ("on pushes to the default branch" " and on pull requests",
       "when CI is currently passing on the default branch")
FAILURES = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)


def trees():
    """{name: folder} for core and the build of every host."""
    spec = importlib.util.spec_from_file_location("ci_policy_schema",
                                                  REPO / "build" / "host_schema.py")
    schema = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(schema)
    found = {"core": REPO / "core"}
    for path in sorted((REPO / "hosts").glob("*/host.yaml")):
        host = path.parent.name
        found[host] = REPO / schema.load_host(path, host)["out"]
    return found


def main():
    found = trees()
    check(len(found) == 7, f"core and six hosts are read: {sorted(found)}")
    for name, folder in found.items():
        for rel, sentences in SAYS.items():
            path = folder / rel
            text = " ".join(path.read_text(encoding="utf-8").split()) if path.is_file() else ""
            for sentence in sentences:
                check(sentence in text, f"{name}: {rel} says {sentence!r}")
            for sentence in OLD:
                check(sentence not in text, f"{name}: {rel} no longer says {sentence!r}")
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)", file=sys.stderr)
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
