#!/usr/bin/env python3
"""Fixture test for scripts/codex-shipped-roles.py: which tags are releases, and where each one
keeps the Codex role templates.

Up to 6.2.0 the plugin was its own repo, released as `planning--vX.Y.Z` with the templates at
plugins/codex/planning/agents. From 7.0.0 it is a folder of remote-agents, released by that
repo's `vX.Y.Z`, one folder down. That repo's own v0.x tags hold no plugin.
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "codex-shipped-roles.py"
NAME = "planning-code-reviewer.toml"
OLD, NEW = "plugins/codex/planning/agents", "planning/plugins/codex/planning/agents"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


with tempfile.TemporaryDirectory() as tmp:
    repo = Path(tmp) / "repo"
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "core.hooksPath=/dev/null", *args], check=True, env=env, capture_output=True)

    def release(tag, where, text):
        for folder in (OLD, NEW):
            (repo / folder / NAME).unlink(missing_ok=True)
        if where:
            (repo / where).mkdir(parents=True, exist_ok=True)
            (repo / where / NAME).write_text(f'name = "r"\nmodel = "m"\ntext = "{text}"\n')
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", tag)
        git("tag", tag)

    def ship(*args):
        r = subprocess.run([sys.executable, str(SCRIPT), "--root", str(repo / "planning"), *args],
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr

    repo.mkdir()
    git("init", "-q", "--template=", "-b", "main")
    listing = repo / "planning/hosts/codex/add/agents/shipped.sha256"
    listing.parent.mkdir(parents=True)
    release("v0.112.1", None, "")
    release("planning--v6.2.0", OLD, "old repo")
    rc, out = ship("--write")
    check("the service's own v0.x tags are not releases of the plugin", rc == 0 and "from 1 release(s)" in out, (rc, out))
    release("v7.0.0", NEW, "in the new folder")
    rc, out = ship("--check")
    check("a v7.0.0 template that is not listed is named, read one folder down",
          rc == 1 and f"UNLISTED {NAME} as v7.0.0 has it" in out, (rc, out))
    rc, out = ship("--write")
    rows = [ln for ln in listing.read_text().splitlines() if not ln.startswith("#")]
    check("--write lists the old release's template and the new one's", rc == 0 and len(rows) == 2, (rc, out, rows))
    release("v10.0.0", NEW, "a later major")
    rc, out = ship("--check")
    check("a later major version is read too", rc == 1 and "as v10.0.0 has it" in out, (rc, out))
    ship("--write")
    release("v10.0.1", OLD, "back at the top")
    rc, out = ship("--check")
    check("a release with no template where one belongs is an error, not an empty one",
          rc == 1 and "v10.0.1" in out and NEW in out, (rc, out))

print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
sys.exit(1 if FAILS else 0)
