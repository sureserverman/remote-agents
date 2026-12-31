#!/usr/bin/env python3
"""Does the built Codex plugin's plan view show in Codex's sidebar, and follow the run?

  python3 scripts/probes/codex-sidebar-probe.py [--marketplace <dir>] [--keep]

Installs the built plugin from this repo's marketplace into a throwaway CODEX_HOME and runs
the real Codex in tmux at 170 columns, with Plan progress as the status line. HOME is a
throwaway too, there is no sign-in, and the model is a closed local port, so no model is
called: the message holding the link is sent, and its turn fails.

  the footer        shows the run's bar, and the plan view file is in the cache folder
  Ctrl+X then t     lists the file the message links; picked, it opens beside the chat
                    with the stage heading and both task marks
  a tick            shows in the sidebar within 6 s

It stops the app-server daemon of its own CODEX_HOME and no other.

Exit: 0 all of it held, 1 something did not, 2 the bed could not be made, 3 NOT CHECKED
(codex is not installed, or is older than 0.178.0).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
import pane_bed as bed

MIN_VERSION = (0, 178, 0)
STAGE = "Stage 1 — Draw the pane"
BAR = "1/2 (50%)"


def codex_version():
    r = subprocess.run(["codex", "--version"], capture_output=True, text=True)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", r.stdout)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def install(home, env, marketplace, ws):
    """The plugin in the throwaway CODEX_HOME, Plan progress picked, and a model nobody answers for."""
    for args in (["marketplace", "add", str(marketplace)], ["add", "planning@staged-planning"]):
        r = subprocess.run(["codex", "plugin", *args], env=env, capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise bed.BedError(f"codex plugin {args[0]} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    config = home / "config.toml"
    # The keys at the top come first: what `codex plugin` wrote is all tables.
    config.write_text('model = "probe"\nmodel_provider = "closed"\n' + config.read_text() + f"""
[model_providers.closed]
name = "closed"
base_url = "http://127.0.0.1:9/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[features]
hooks = false

[tui]
status_line_provider = {{ server = "planning", tool = "plan_progress" }}

[projects.{json.dumps(str(ws))}]
trust_level = "trusted"
""")


def stop_daemon(codex_home):
    """Ends the app-server daemon Codex started under this CODEX_HOME, a folder only this run has.

    `codex app-server daemon stop` waits for the turn in progress, which here is still
    retrying a closed port, so its processes are ended by their path."""
    ours = re.escape(f"{codex_home}/packages/app-server-daemon/")
    for signal in ("-TERM", "-KILL"):
        subprocess.run(["pkill", signal, "-f", ours])
        for _ in range(12):
            if subprocess.run(["pgrep", "-f", ours], capture_output=True).returncode:
                return
            time.sleep(0.25)


def run(root, marketplace, check):
    ws = bed.repo(root / "ws")
    home, codex_home = root / "home", root / "codex-home"
    home.mkdir()
    codex_home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "CODEX_HOME": str(codex_home),
           "TERM": "xterm-256color", "LANG": "C.UTF-8"}
    install(codex_home, env, marketplace, ws)
    s = bed.Screen("codex-sidebar", [shutil.which("codex")], ws, env)
    try:
        if not check(s.until(BAR, 40), "the footer shows the run's bar", s.text()):
            return
        views = list(home.glob(".cache/staged-planning/plan-view/*/plan-view.md"))
        if not check(len(views) == 1, "the status line's reads wrote the plan view file", str(views)):
            return
        s.type(f"[{views[0].name}]({views[0]})")
        s.keys("Enter")
        # The message is in the chat once the turn it started is running.
        s.until(lambda t: "Reconnecting" in t or "Working" in t, 10)
        s.keys("C-x", "t")
        got = s.until(lambda t: "Markdown files" in t and "· plan-view.md" in t, 8)
        if not check(got, "Ctrl+X then t lists the linked file under Markdown files", s.text()):
            return
        # The first choice is a new side chat; the file is the one below it.
        s.keys("Down")
        check(s.until("› plan-view.md", 3), "one step down is the file", s.text())
        s.keys("Enter")
        got = s.until(STAGE, 8)
        if not check(got, "picked, it draws the stage heading", s.text()):
            return
        check(bed.column(got, STAGE) > 60, "the plan is beside the chat, not over it", got)
        check((bed.mark(got, "First thing"), bed.mark(got, "Second thing")) == ("✔", "○"),
              "both task marks are drawn", got)
        bed.tick(ws)
        check(s.until(lambda t: bed.mark(t, "Second thing") == "✔", 6), "the tick shows within 6 s", s.text())
    finally:
        s.close()
        stop_daemon(codex_home)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--marketplace", type=Path, default=bed.REPO.parent, help="the folder holding .agents/plugins/marketplace.json")
    ap.add_argument("--keep", action="store_true", help="leave the scratch folder")
    a = ap.parse_args()
    if not shutil.which("codex"):
        print("NOT CHECKED: codex is not installed")
        return 3
    if codex_version() < MIN_VERSION:
        print("NOT CHECKED: codex is older than " + ".".join(map(str, MIN_VERSION)))
        return 3
    if not shutil.which("tmux"):
        print("codex-sidebar-probe: tmux is required", file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="codex-sidebar."))
    check = bed.Checks()
    try:
        run(root, a.marketplace.resolve(), check)
    except (bed.BedError, subprocess.TimeoutExpired) as e:
        print(f"codex-sidebar-probe: {e}", file=sys.stderr)
        return 2
    finally:
        if a.keep:
            print(f"kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)
    print("codex-sidebar-probe: " + (f"{check.failed} failed" if check.failed else "every check held"))
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
