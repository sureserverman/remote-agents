#!/usr/bin/env python3
"""Every host that ships the handoff ships core's handoff code, byte for byte.

A host fork of the handoff writer would let one host write a RESUME HERE block or an
envelope the others' readers refuse. So the built handoff-envelope.py, handoff_v2.py and
handoff_destination.py of codex, grok and opencode must equal core's, and each build must
carry references/handoff-protocol.md, the contract its session-handoff.md links to.
"""
import filecmp
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join("skills", "executing-plans", "scripts")
CODE = ("handoff-envelope.py", "handoff_v2.py", "handoff_destination.py", "handoff_finished.py")
BUILDS = {
    "codex": os.path.join(REPO, "plugins", "codex", "planning"),
    "grok": os.path.join(REPO, "plugins", "grok", "planning"),
    "opencode": os.path.join(REPO, "packages", "opencode"),
    "antigravity": os.path.join(REPO, "plugins", "antigravity", "planning"),
    "pi": os.path.join(REPO, "packages", "pi"),
}
FAILURES = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)


for host, build in BUILDS.items():
    print(host)
    for name in CODE:
        core = os.path.join(REPO, "core", SCRIPTS, name)
        built = os.path.join(build, SCRIPTS, name)
        check(os.path.isfile(built) and filecmp.cmp(core, built, shallow=False),
              f"{host} ships core's {name} unchanged")
    check(os.path.isfile(os.path.join(build, "references", "handoff-protocol.md")),
          f"{host} ships references/handoff-protocol.md")

if FAILURES:
    print(f"\n{len(FAILURES)} failure(s)")
    sys.exit(1)
print("\nall checks passed")
