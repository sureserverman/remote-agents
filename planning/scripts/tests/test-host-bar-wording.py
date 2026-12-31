#!/usr/bin/env python3
"""A host that draws the plan bar never says, anywhere it ships, that it cannot.

For every hosts/<host>/host.yaml whose `statusline` feature is not `absent`, the host's
own sources (hosts/<host>/) and its built tree (the host.yaml's `out`) are searched,
every text file, for the sentences a host used to carry while it had no bar. One left
behind tells an executor on that host that no glyph will catch a `[~]`, or tells a user
there is nothing to turn on. A host whose `statusline` is `absent` is skipped: there
those sentences are true.
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# "a manifest has no status-line contribution point" is true on every host, and the
# renderer's own comments say a slow redraw "draws no bar": neither is a host claim.
RETIRED = re.compile(
    r"has no status[- ]line(?![- ]contribution)|no status-line (progress )?bar"
    r"|\b(codex|opencode|grok) draws no\b|nothing draws it|takes only predefined items"
    r"|takes no command or plugin contribution|no progress bar",
    re.I)
TEXT = {".md", ".yaml", ".yml", ".json", ".py", ".sh", ".ts", ".tsx", ".mjs", ".toml", ".tmpl"}
FAILS, RAN = [], []


def statusline(host_yaml):
    """(status, out) for the statusline feature, read from the host.yaml text."""
    text = host_yaml.read_text(encoding="utf-8")
    m = re.search(r"^  - id: statusline\n    status: (\S+)", text, re.M)
    out = re.search(r"^out: (\S+)", text, re.M)
    return (m.group(1) if m else None), (out.group(1) if out else None)


def main():
    for hy in sorted(REPO.glob("hosts/*/host.yaml")):
        host = hy.parent.name
        status, out = statusline(hy)
        if status is None:
            FAILS.append(f"{host}: host.yaml has no statusline feature")
            continue
        if status == "absent":
            print(f"  skip {host}: statusline is absent")
            continue
        trees = [hy.parent] + ([REPO / out] if out and (REPO / out).is_dir() else [])
        hits = []
        for tree in trees:
            for f in tree.rglob("*"):
                if f.suffix not in TEXT or not f.is_file() or "node_modules" in f.parts:
                    continue
                for n, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if RETIRED.search(line):
                        hits.append(f"{f.relative_to(REPO)}:{n}: {line.strip()[:120]}")
        name = f"{host} ({status}) ships no sentence saying it cannot draw the bar"
        RAN.append(name)
        if hits:
            FAILS.append(name + "\n      " + "\n      ".join(hits))
    print(f"assertions run ({len(RAN)})")
    for n in RAN:
        print(f"  - {n}")
    if FAILS:
        print("\nFAILURES:", file=sys.stderr)
        for f in FAILS:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
