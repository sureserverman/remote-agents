#!/usr/bin/env python3
"""Fixture and live tests for scripts/probes/host-coexistence.py.

    python3 scripts/tests/test-host-coexistence.py

Checks:
  - the joint lifecycle probe runs model-free with both installed CLIs in one
    isolated HOME and git project, verifies seeded collision reporting, progress
    from each installed tree, upgrade/reload, both removal orders, preserved
    preference bytes, missing-CLI/broken-profile controls and cleanup;
  - the harness rejects false success (a CLI that exits 0 saying nothing);
  - duplicate loading, stale callbacks, wrong progress, damaged preferences and
    incomplete cleanup are rejected by the probe's own validators.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
PROBE = REPO / "scripts" / "probes" / "host-coexistence.py"
FIXTURES = REPO / "scripts" / "tests" / "fixtures" / "host-coexistence"
AGY = shutil.which("agy")
PI = shutil.which("pi")
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load_probe():
    spec = importlib.util.spec_from_file_location("host_coexistence_probe", str(PROBE))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    check("host-coexistence probe exists", PROBE.is_file(), str(PROBE))
    for name in ("unrelated-agy-settings.json", "unrelated-pi-settings.json",
                 "unrelated-pi-trust.json", "broken-agy-settings.json",
                 "broken-pi-settings.json", "foreign-agy/plugin.json",
                 "foreign-agy/skills/executing-plans/SKILL.md",
                 "foreign-pi/package.json",
                 "foreign-pi/skills/executing-plans/SKILL.md"):
        check(f"fixture {name} exists", (FIXTURES / name).is_file(), str(FIXTURES / name))
    if FAILS or not PROBE.is_file():
        return 1

    probe = load_probe()

    # Helper-based rejection checks (also used by the probe itself).
    dup_entries = [
        {"name": "foreign", "skills": ["executing-plans"]},
        {"name": "planning", "skills": ["executing-plans", "backlog"]},
    ]
    dupes = probe.detect_duplicate_skills(dup_entries)
    check("duplicate loading is detected across installed plugins",
          "executing-plans" in dupes and sorted(dupes["executing-plans"]) == ["foreign", "planning"],
          dupes)
    check("a clean single plugin has no duplicate loading",
          probe.detect_duplicate_skills([dup_entries[1]]) == {})

    wrong_progress = probe.check_progress(
        "json", json.dumps({"groups": [{"done": 0, "total": 2}]}), 2, 2)
    check("wrong progress from a renderer is rejected", bool(wrong_progress), wrong_progress)
    stale_text = probe.check_progress(
        "agy-statusline", "\x1b[0m plan 0/2 (0%) S1/1 T1.1", 1, 2)
    check("stale status-line progress is rejected", bool(stale_text), stale_text)
    good_json = probe.check_progress(
        "json", json.dumps({"groups": [{"done": 2, "total": 2}]}), 2, 2)
    check("matching progress from a renderer is accepted", not good_json, good_json)

    stale_commands = [
        {"name": "planning-diagnose", "source": "extension",
         "sourceInfo": {"path": "/old/planning/src/index.ts"}},
        {"name": "planning-diagnose", "source": "extension",
         "sourceInfo": {"path": "/current/packages/pi/src/index.ts"}},
        {"name": "skill" + ":executing-plans", "source": "skill",
         "sourceInfo": {"path": "/old/foreign/skills/executing-plans/SKILL.md"}},
    ]
    problems = probe.check_command_registration(
        stale_commands, ["/current/packages/pi"], expect_planning=True)
    check("stale and duplicate callbacks/commands are rejected",
          any("duplicate" in p for p in problems) and any("outside" in p for p in problems),
          problems)
    problems = probe.check_command_registration(
        [{"name": "planning-diagnose", "source": "extension",
          "sourceInfo": {"path": "/current/packages/pi/src/index.ts"}}],
        ["/current/packages/pi"], expect_planning=False)
    check("a surviving callback after removal is rejected",
          any("still registered" in p for p in problems), problems)

    damaged = probe.compare_preferences({"agy": b"a", "pi": b"b"},
                                       {"agy": b"a", "pi": b"c"})
    check("damaged preferences are rejected by byte comparison",
          any("pi" in p for p in damaged), damaged)
    check("unchanged preference bytes pass",
          not probe.compare_preferences({"agy": b"a"}, {"agy": b"a"}))

    with tempfile.TemporaryDirectory() as td:
        left = Path(td) / "leftover"
        left.mkdir()
        cleanup_problems = probe.check_cleanup(str(left), ["host-coexist-abc"])
        check("incomplete cleanup is rejected",
              any("still exists" in p for p in cleanup_problems)
              and any("session" in p for p in cleanup_problems), cleanup_problems)
        shutil.rmtree(left)
        check("cleanup with no root and no session passes",
              not probe.check_cleanup(str(left), []))

    with tempfile.TemporaryDirectory() as td:
        home = Path(td)
        (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (home / ".pi" / "agent").mkdir(parents=True)
        shutil.copy(FIXTURES / "broken-agy-settings.json",
                    home / ".gemini" / "antigravity-cli" / "settings.json")
        shutil.copy(FIXTURES / "broken-pi-settings.json",
                    home / ".pi" / "agent" / "settings.json")
        prof = probe.validate_profile(home)
        check("a malformed profile is rejected before host commands",
              any("antigravity" in p for p in prof) and any("pi" in p for p in prof), prof)

    if not AGY or not PI:
        print("SKIP  agy or pi CLI not installed — live coexistence probe not run")
        if FAILS:
            print(f"\n{len(FAILS)} offline failure(s)")
            return 1
        print("\nOK — offline host-coexistence rejection checks passed")
        return 0

    # Missing CLI must fail loudly, never return a false pass.
    with tempfile.TemporaryDirectory() as td:
        env = {**os.environ, "TMPDIR": td}
        r = subprocess.run(
            [sys.executable, "-B", str(PROBE), "--json",
             "--bin-agy", str(Path(td) / "nonexistent-agy"), "--bin-pi", PI],
            capture_output=True, text=True, env=env, timeout=60)
        out = r.stdout + r.stderr
        check("a missing agy CLI is refused, not a false success",
              r.returncode != 0 and "missing" in out.lower() and "passed" not in out.lower(),
              out[-400:])
        r = subprocess.run(
            [sys.executable, "-B", str(PROBE), "--json",
             "--bin-agy", AGY, "--bin-pi", str(Path(td) / "nonexistent-pi")],
            capture_output=True, text=True, env=env, timeout=60)
        out = r.stdout + r.stderr
        check("a missing pi CLI is refused, not a false success",
              r.returncode != 0 and "missing" in out.lower() and "passed" not in out.lower(),
              out[-400:])

        # A CLI that exits 0 while saying nothing must also fail.
        fake = Path(td) / "bin" / "agy"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o755)
        r = subprocess.run(
            [sys.executable, "-B", str(PROBE), "--json", "--bin-agy", str(fake),
             "--bin-pi", PI],
            capture_output=True, text=True, env=env, timeout=90)
        out = r.stdout + r.stderr
        check("a CLI exiting 0 with empty output is rejected as false success",
              r.returncode != 0 and '"status": "passed"' not in out, out[-600:])

    # Live model-free lifecycle run in an isolated environment.
    with tempfile.TemporaryDirectory(prefix="coexist-test-") as td:
        env = {**os.environ, "TMPDIR": td}
        r = subprocess.run(
            [sys.executable, "-B", str(PROBE), "--json"],
            capture_output=True, text=True, env=env, timeout=360)
        try:
            report = json.loads(r.stdout)
        except ValueError:
            report = {}
        check("the live coexistence probe exits 0 and emits a passing report",
              r.returncode == 0 and report.get("status") == "passed",
              (r.stdout[-1200:], r.stderr[-1200:]))
        if not report:
            return 1
        cases = report.get("cases", [])
        check("every reported case passed",
              bool(cases) and all(c.get("status") == "passed" for c in cases),
              [c for c in cases if c.get("status") != "passed"])
        col = report.get("collision", {})
        check("collision reporting is verified on both hosts",
              col.get("antigravity", {}).get("detected") is True
              and col.get("pi", {}).get("detected") is True,
              col)
        check("Pi collision winner is the first installed foreign package",
              col.get("pi", {}).get("winner") == "foreign-pi"
              or "foreign" in str(col.get("pi", {}).get("winner")), col.get("pi"))
        if shutil.which("tmux"):
            check("Pi interactive startup shows the collision warning",
                  col.get("pi", {}).get("interactive_warning") is True, col.get("pi"))
        lifecycle = report.get("lifecycle", {})
        progress = lifecycle.get("progress", {})
        check("progress is compared at 0/2, 1/2 and 2/2 in both installed trees",
              all(k in progress for k in ("0/2", "1/2", "2/2"))
              and all(v.get("ok") is True for v in progress.values()), progress)
        check("both hosts upgrade and reload to the bumped version",
              lifecycle.get("upgrade", {}).get("antigravity", {}).get("ok") is True
              and lifecycle.get("upgrade", {}).get("pi", {}).get("ok") is True
              and lifecycle.get("reload", {}).get("ok") is True,
              (lifecycle.get("upgrade"), lifecycle.get("reload")))
        orders = lifecycle.get("remove_order", {})
        check("removing Antigravity first leaves Pi as a working survivor",
              orders.get("antigravity_first", {}).get("ok") is True
              and orders.get("antigravity_first", {}).get("survivor") == "pi", orders)
        check("removing Pi first leaves Antigravity as a working survivor",
              orders.get("pi_first", {}).get("ok") is True
              and orders.get("pi_first", {}).get("survivor") == "antigravity", orders)
        check("preference bytes are preserved through the lifecycle",
              lifecycle.get("preferences", {}).get("ok") is True,
              lifecycle.get("preferences"))
        check("stale callbacks are absent after reload and removal",
              lifecycle.get("stale_callbacks_absent") is True,
              lifecycle.get("stale_callbacks"))
        check("the probe reports its own negative controls",
              report.get("negative_controls", {}).get("missing_cli_refused") is True
              and report.get("negative_controls", {}).get("broken_profile_refused") is True,
              report.get("negative_controls"))
        cleanup = report.get("cleanup", {})
        check("cleanup completes and removes the isolated environment",
              cleanup.get("complete") is True and cleanup.get("root_removed") is True,
              cleanup)
        leftovers = list(Path(td).iterdir())
        check("no isolated probe directory is left in TMPDIR", not leftovers, leftovers)
        raw = r.stdout
        check("the report carries no absolute temporary home path",
              str(td) not in raw, "temporary path leaked into report")

    if FAILS:
        print(f"\n{len(FAILS)} failure(s)")
        return 1
    print("\nOK — host coexistence lifecycle and rejection cases passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
