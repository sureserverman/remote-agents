#!/usr/bin/env python3
"""test-grok-agent-tools.py — the Grok build's agents name tools Grok can grant.

Measured live on grok 2.0.15 (2026-12-16, evidence/2026-12-grok-agent-tools/ in the records
home): an agent file whose `tools:` lists plain `Bash` gets Grok's shell; one listing
`Shell` or `run_terminal_command` gets none; and the code reviewer, listing Claude Code's
scoped `Bash(git diff:*)` and its siblings, got no shell at all ("Bash is not available as
a tool"), so it rebuilt diffs from .git files and a clean-machine run's review ran out
Grok's 600 s foreground budget twice.

Catches: a scoped `Name(pattern)` entry in any built Grok agent's `tools:` line, and a
reviewer that cannot run git.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
AGENTS = ROOT / "plugins" / "grok" / "planning" / "agents"
SOURCES = ROOT / "hosts" / "grok" / "overrides" / "agents"

fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


def tools(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None
    line = next((l for l in m.group(1).splitlines() if l.startswith("tools:")), None)
    if line is None:
        return None
    body = line.split(":", 1)[1].strip()
    if not body:  # a block-style list this test cannot read is a failure, not a pass
        return ["<unreadable tools: block>"]
    return [t.strip() for t in body.split(",") if t.strip()]


files = sorted(AGENTS.glob("*.md"))
check(len(files) >= 3, f"the Grok build has its agents ({len(files)} found)")
for f in files + sorted(SOURCES.glob("*.md")):
    t = tools(f)
    if t is None:
        continue
    bad = [x for x in t if re.search(r"\w\s*\(", x) or x.startswith("<")]
    check(not bad, f"{f.relative_to(ROOT)}: no scoped Name(pattern) tool, which Grok grants as nothing: {bad}")
rev = tools(AGENTS / "code-reviewer.md") or []
check("Bash" in rev, f"code-reviewer.md lists plain Bash, so it can run git: {rev}")

print(f"{len(fails)} failure(s)" if fails else "all passed")
sys.exit(1 if fails else 0)
