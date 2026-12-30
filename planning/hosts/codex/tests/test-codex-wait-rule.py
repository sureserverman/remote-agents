#!/usr/bin/env python3
"""Codex's "wait for the answers" rule reaches both skills that ask the owner questions.

hosts/codex/host.yaml inserts `### On Codex: wait for the answers` into brainstorming and
planning-projects with a rewrite whose pattern is anchored on a heading of each skill. The
build refuses a rewrite that changes no file, but not one that lands twice, or one whose
inserted text loses its heading. This test builds the Codex host into a scratch directory
and asserts the heading is in each built skill exactly once, naming the skill when it is
not, so the rule is checked in the output a Codex user gets rather than in the build's
own bookkeeping.

It also sweeps every skill, reference and role file of that build for how an agent is spawned. A file that names
`spawn_agent` must name `fork_turns: "none"` too: left out, the child is a copy of this
conversation, and its review is not independent. And no file may state what Codex's current
agent tools contradict (STALE): a tool the model is not given, a fixed number of agents where
Codex tells each session its own, or that a running agent cannot be stopped or listed.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
HEADING = "### On Codex: wait for the answers"
SKILLS = ("brainstorming", "planning-projects")
CLEAN = 'fork_turns: "none"'
STALE = re.compile(r"close_agent|max_threads|max_depth|cannot stop early|No tool lists them"
                   r"|cannot spawn (?:another|agents)|(?:at most|batch(?:es)? of|limit of|more than) 6\b|\bdefault 6\b")
FAILS = []


def spawn_problems(root):
    """[(file, what is wrong)] for every skill, reference and role file of a build."""
    found = []
    for folder, _, names in os.walk(root):
        for name in sorted(names):
            if not name.endswith((".md", ".toml")):
                continue
            path = os.path.join(folder, name)
            text = " ".join(open(path, encoding="utf-8").read().split())
            rel = os.path.relpath(path, root)
            if "spawn_agent" in text and CLEAN not in text:
                found.append((rel, f"names spawn_agent and not {CLEAN}"))
            found += [(rel, f"says {m!r}") for m in sorted(set(STALE.findall(text)))]
    return found


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


tmp = tempfile.mkdtemp(prefix="codex-wait-rule-")
out = os.path.join(tmp, "out")
try:
    r = subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "codex",
                        "--out", out], cwd=REPO, capture_output=True, text=True)
    check(r.returncode == 0, f"the codex build succeeds ({r.stderr.strip()[-300:]})")
    if r.returncode == 0:
        for name in SKILLS:
            path = os.path.join(out, "skills", name, "SKILL.md")
            text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
            n = text.count(HEADING)
            check(n == 1, f"{name}: the built Codex skill carries {HEADING!r} once (found {n})")
        bad = spawn_problems(out)
        check(not bad, "every file that names a spawn names a clean one, and no text contradicts Codex's agent tools"
              + "".join(f"\n       {rel}: {what}" for rel, what in bad))
        gate = os.path.join(out, "skills", "executing-plans", "SKILL.md")
        text = open(gate, encoding="utf-8").read()
        with open(gate, "w", encoding="utf-8") as fh:
            fh.write(text.replace(CLEAN, "") + "\nRun at most\n6 of them.\n")
        named = [what for rel, what in spawn_problems(out) if rel.endswith("executing-plans/SKILL.md")]
        check(len(named) == 2, f"the sweep names a file that lost the rule or states a stale number ({named})")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

if FAILS:
    print(f"\n{len(FAILS)} failure(s):")
    for f in FAILS:
        print(f"  - {f}")
    sys.exit(1)
print("\nOK")
