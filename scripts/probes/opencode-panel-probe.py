#!/usr/bin/env python3
"""Does /plan-view open the plan beside the chat in OpenCode's TUI, and follow the run?

  python3 scripts/probes/opencode-panel-probe.py [--package <dir>] [--keep]

Runs the built packages/opencode in the real OpenCode, in tmux at 170 columns, under a
throwaway HOME with no sign-in and no model call. A helper plugin made here adds
/probe-session, which opens an empty session, and another one the second time: the panel
exists in a session only.

  in a project with a run   /plan-view on the home screen shows a toast; in a session it
                            opens the panel beside the chat with the stage and both task
                            marks; typed text lands in the prompt while it is open; a tick
                            in the plan shows within 6 s; a second /plan-view closes it;
                            left open in one session, /plan-view opens it in the next
                            a click on the bar's [ Plan ] opens the panel and leaves the
                            keyboard in the prompt, a second click closes it, and either
                            closes what the other opened
  in a project with none    the panel reads "No plan in flight"
  at 100 columns            the panel, opened from the command palette, fills the screen,
                            scrolls to the plan's end, and q returns to the chat
  at 90, with a row longer  the row is cut and [ Plan ] is still on the screen; a click opens
  than the bar              the panel

Exit: 0 all of it held, 1 something did not, 2 the bed could not be made, 3 NOT CHECKED
(opencode is not installed).
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
import pane_bed as bed

HELPER = """\
import { Plugin } from "@opencode/plugin/tui"

export default Plugin.define({
  id: "probe.session",
  setup(context) {
    const made = []
    let next = 0
    context.keymap.layer(() => ({
      mode: "global",
      commands: [{
        id: "probe.session.open", title: "Open an empty session (probe)", group: "Probe",
        palette: true, slash: { name: "probe-session" },
        run: async () => {
          // Two at once: OpenCode 2.6.7 refuses a second create after the first session opened.
          if (made.length === 0) {
            const location = context.location ?? context.data.location.default()
            made.push(context.data.session.create({ location }), context.data.session.create({ location }))
            await Promise.all(made.map((m) => m.request))
          }
          context.ui.router.navigate({ type: "session", sessionID: made[next++ % 2].id })
        },
      }],
    }))
  },
})
"""
BUTTON = "[ Plan ]"
LONG_NAME = "docs/plans/2026-12-28-a-plan-whose-name-goes-on-for-longer-than-any-bar-has-room-for-plan.md"
STAGE = "Stage 1 · gate 0/1 — Draw the pane"
TOAST = "Open a session to see the plan view"


def start(root, name, package, ws, cols=170):
    home = root / f"home-{name}"
    conf = home / ".config/opencode"
    helper = home / "helper"
    for d in (conf, helper):
        d.mkdir(parents=True)
    (helper / "package.json").write_text(json.dumps(
        {"name": "probe-session", "version": "0.0.1", "type": "module", "exports": {"./tui": "./tui.tsx"}}))
    (helper / "tui.tsx").write_text(HELPER)
    (conf / "opencode.json").write_text(json.dumps({"plugins": [str(package)]}))
    (conf / "cli.json").write_text(json.dumps({"plugins": [str(helper)]}))
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "TERM": "xterm-256color", "LANG": "C.UTF-8",
           "OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_FREE_MODELS": "1",
           "OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1"}
    return bed.Screen(f"oc-{name}", [shutil.which("opencode"), "--standalone"], ws, env, cols)


def session(s):
    """From the home screen into an empty session; the helper's command is the sign it is ready."""
    s.slash("probe-session")


def ready(s, check):
    # The prompt takes keys a little before the plugins are in: wait for the command list.
    for _ in range(12):
        s.type("/plan-v")
        found = s.until("Plan view", 1)
        s.erase(7)
        if found:
            return True
    return check(False, "/plan-view is offered on the home screen", s.text())


def with_run(root, package, check):
    ws = bed.repo(root / "run")
    s = start(root, "run", package, ws)
    try:
        if not ready(s, check):
            return
        s.slash("plan-view")
        got = s.until(TOAST, 5)
        check(got, "on the home screen /plan-view shows the toast", s.text())
        s.until(lambda t: TOAST not in t, 12)
        session(s)
        if not check(s.until("Second thing", 15), "an empty session opened, with the bar above its prompt", s.text()):
            return
        s.slash("plan-view")
        got = s.until(STAGE, 8)
        if not check(got, "/plan-view in a session draws the stage heading", s.text()):
            return
        check(bed.column(got, STAGE) > 60, "the panel is beside the chat, not over it", got)
        check((bed.mark(got, "First thing"), bed.mark(got, "Second thing")) == ("✔", "○"),
              "both task marks are drawn", got)
        s.type("typed while open")
        got = s.text()
        at = bed.column(got, "typed while open")
        check(0 <= at < 60 and STAGE in got, "typed text lands in the prompt while the panel is open", got)
        s.erase(len("typed while open"))
        bed.tick(ws)
        check(s.until(lambda t: bed.mark(t, "Second thing") == "✔", 6), "the tick shows within 6 s", s.text())
        s.slash("plan-view")
        check(s.until(lambda t: STAGE not in t, 5), "a second /plan-view closes the panel", s.text())
        s.slash("plan-view")
        s.until(STAGE, 5)
        session(s)
        s.until(lambda t: STAGE not in t, 8)
        s.slash("plan-view")
        check(s.until(STAGE, 5), "with the panel left open in another session, /plan-view opens it here", s.text())
    finally:
        s.close()


def clicks(root, package, check):
    """The bar's own button, beside the chat."""
    s = start(root, "clicks", package, bed.repo(root / "clicks"))
    try:
        if not ready(s, check):
            return
        session(s)
        got = s.until(lambda t: "Second thing" in t and BUTTON in t, 15)
        if not check(got, "in a session the bar's first row ends in [ Plan ]", s.text()):
            return
        row = next(l for l in got.splitlines() if BUTTON in l)
        # OpenCode's own side column may share the screen row, so what follows is blank first.
        check("⚙ " in row and "Second thing " + BUTTON + "  " in row + "  ", "the button ends the plan's own row", got)
        s.click(BUTTON)
        got = s.until(STAGE, 5)
        if not check(got and bed.column(got, STAGE) > 60, "a click on [ Plan ] draws the stage beside the chat", s.text()):
            return
        s.type("typed after a click")
        got = s.text()
        check(0 <= bed.column(got, "typed after a click") < 60 and STAGE in got,
              "text typed after the click lands in the prompt", got)
        s.erase(len("typed after a click"))
        s.click(BUTTON)
        check(s.until(lambda t: STAGE not in t, 5), "a second click closes the panel", s.text())
        s.click(BUTTON)
        s.until(STAGE, 5)
        s.slash("plan-view")
        check(s.until(lambda t: STAGE not in t, 5), "/plan-view closes a panel the button opened", s.text())
        s.slash("plan-view")
        s.until(STAGE, 5)
        s.click(BUTTON)
        check(s.until(lambda t: STAGE not in t, 5), "a click closes a panel /plan-view opened", s.text())
        for what, act in (("a click on the rest of the row", lambda: s.click("Second thing")),
                          ("text selected from the row onto the button", lambda: s.drag("1/2 (50%)", BUTTON)),
                          ("a right click on the button", lambda: s.click(BUTTON, 2)),
                          ("a middle click on the button", lambda: s.click(BUTTON, 1))):
            act()
            time.sleep(1)
            if not check(STAGE not in s.text(), what + " opens nothing", s.text()):
                s.click(BUTTON)
                time.sleep(1)
        s.click(BUTTON)
        check(s.until(STAGE, 5), "after all that a click still opens it", s.text())
    finally:
        s.close()


def long_row(root, package, check):
    """A row longer than the bar never pushes the button off the screen."""
    s = start(root, "long", package, bed.repo(root / "long", name=LONG_NAME), cols=90)
    try:
        if not ready(s, check):
            return
        session(s)
        got = s.until(lambda t: "⚙ " in t and BUTTON in t, 15)
        row = next((l for l in (got or "").splitlines() if BUTTON in l), "")
        if not check("⚙ " in row and "… " + BUTTON in row, "a row longer than the bar is cut and keeps its button",
                     s.text()):
            return
        s.click(BUTTON)
        check(s.until(STAGE, 5), "a click on that button opens the panel", s.text())
    finally:
        s.close()


def beside(root, package, check):
    """A plan longer than the screen, beside the chat: the keyboard goes to the panel on demand."""
    s = start(root, "beside", package, bed.repo(root / "beside", more=bed.LONG))
    try:
        if not ready(s, check):
            return
        session(s)
        s.until("Second thing", 15)
        s.slash("plan-view")
        if not check(s.until(STAGE, 8), "a long plan opens beside the chat", s.text()):
            return
        s.keys("C-x", "Right")
        s.until("q close", 5)
        s.keys("End")
        check(s.until("Far thing 60", 3), "beside the chat, <leader>right then End scrolls the panel", s.text())
        s.keys("Home")
        check(s.until(STAGE, 3), "Home scrolls it back", s.text())
        s.keys("Down", "Down", "Down", "Down")
        check(s.until(lambda t: STAGE not in t, 3), "Down scrolls it a line at a time", s.text())
        s.keys("Up", "Up", "Up", "Up")
        check(s.until(STAGE, 3), "Up scrolls it back", s.text())
        s.keys("PageDown")
        check(s.until(lambda t: STAGE not in t and "Far thing 60" not in t, 3), "PageDown scrolls it part of the way", s.text())
        s.keys("C-x", "Left")
        s.type("typed after scrolling")
        got = s.text()
        check(0 <= bed.column(got, "typed after scrolling") < 60, "<leader>left gives the prompt the keyboard back", got)
    finally:
        s.close()


def without_plan(root, package, check):
    s = start(root, "none", package, bed.repo(root / "none", plan=False))
    try:
        if not ready(s, check):
            return
        session(s)
        s.until("nothing to wait for", 3)
        s.slash("plan-view")
        check(s.until("No plan in flight", 10), "with no plan in flight the panel says so", s.text())
    finally:
        s.close()


def narrow(root, package, check):
    s = start(root, "narrow", package, bed.repo(root / "narrow", more=bed.LONG), cols=100)
    try:
        if not ready(s, check):
            return
        session(s)
        s.until("Second thing", 15)
        s.keys("C-p")
        s.type("Plan view")
        s.until("Planning", 3)
        s.keys("Enter")
        got = s.until(STAGE, 8)
        if not check(got and bed.column(got, STAGE) < 20, "at 100 columns the panel fills the screen", s.text()):
            return
        s.keys("End")
        got = s.until("Far thing 60", 3)
        time.sleep(5)  # two redraws, one of them with a changed plan
        bed.tick(root / "narrow")
        time.sleep(3)
        check(got and "Far thing 60" in s.text(), "the panel scrolls to the plan's last task, and a redraw leaves it there",
              s.text())
        s.keys("q")
        check(s.until(lambda t: "Far thing 60" not in t, 5), "q in the panel returns to the chat", s.text())
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--package", type=Path, default=bed.REPO / "packages/opencode")
    ap.add_argument("--keep", action="store_true", help="leave the scratch folder")
    a = ap.parse_args()
    if not shutil.which("opencode"):
        print("NOT CHECKED: opencode is not installed")
        return 3
    if not shutil.which("tmux"):
        print("opencode-panel-probe: tmux is required", file=sys.stderr)
        return 2
    root = Path(tempfile.mkdtemp(prefix="opencode-panel."))
    check = bed.Checks()
    try:
        with ThreadPoolExecutor(6) as pool:
            for f in [pool.submit(case, root, a.package.resolve(), check) for case in (with_run, clicks, long_row, beside, without_plan, narrow)]:
                f.result()
    except bed.BedError as e:
        print(f"opencode-panel-probe: {e}", file=sys.stderr)
        return 2
    finally:
        if a.keep:
            print(f"kept: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)
    print("opencode-panel-probe: " + (f"{check.failed} failed" if check.failed else "every check held"))
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
