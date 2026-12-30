#!/usr/bin/env python3
"""Isolated-install and identity suite for the Antigravity host.

    python3 hosts/antigravity/tests/test-install.py

Exercises the real agy 1.6.4 in throwaway HOMEs (never the invoking user's config):
  - `qualify.py --check-built` sweeps the generated build offline and passes;
  - the isolate runner installs the built plugin, compares the installed copy byte
    for byte, lists all 11 skills and 3 agents, moves disable/enable, installs a
    bumped upgrade, lets a conflicting copy replace visibly, uninstalls cleanly and
    leaves unrelated scratch settings and the owner home untouched;
  - host-status.py reads `agy plugin list --json` plus the package's declared
    identity and distinguishes one enabled copy from a disabled copy, a duplicate
    copy, an unreadable host response and a missing install (exit codes 0/1/2);
  - `scripts/host-install-check.py --host antigravity --isolated` runs the harness
    end to end against a fake owner HOME and preserves the owner's config bytes.
"""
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
OUT = REPO / "plugins" / "antigravity" / "planning"
QUALIFY = REPO / "hosts" / "antigravity" / "qualify" / "qualify.py"
STATUS = REPO / "scripts" / "host-status.py"
INSTALL_CHECK = REPO / "scripts" / "host-install-check.py"
AGY = shutil.which("agy")
IDENT = "planning@staged-planning"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def env_home(home, extra_path=None):
    e = dict(os.environ)
    e["HOME"] = str(home)
    e["TERM"] = "dumb"
    e.pop("XDG_CONFIG_HOME", None)
    if extra_path:
        e["PATH"] = str(extra_path) + os.pathsep + e.get("PATH", "")
    return e


def agy(home, *args):
    return subprocess.run([AGY, *args], capture_output=True, text=True,
                          env=env_home(home), cwd=home, timeout=120,
                          stdin=subprocess.DEVNULL)


def main():
    check("built plugin exists", (OUT / "plugin.json").is_file(), str(OUT))
    if not (OUT / "plugin.json").is_file():
        return 1
    if not AGY:
        print("SKIP  agy is not installed — the isolated install suite needs the local agy "
              "binary; ordinary CI without agy leaves this suite unrun")
        return 0

    r = subprocess.run([sys.executable, "-B", str(QUALIFY), "--check-built"],
                       capture_output=True, text=True, timeout=180)
    check("qualify --check-built passes the whole generated build", r.returncode == 0,
          (r.stdout + r.stderr)[-1000:])

    # Direct isolated qualification in a throwaway HOME with unrelated settings.
    with tempfile.TemporaryDirectory() as t:
        home, work = Path(t) / "home", Path(t) / "work"
        home.mkdir()
        work.mkdir()
        settings = home / ".gemini" / "antigravity-cli" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"keep": "me"}\n')
        r = subprocess.run([sys.executable, "-B", str(QUALIFY), "--run",
                            "--home", str(home), "--workdir", str(work),
                            "--plugin", str(OUT), "planning",
                            "--owner-home", str(Path(t) / "owner"), "--bin", AGY],
                           capture_output=True, text=True, timeout=300)
        check("qualify --run passes install, listings, hooks report, disable/enable, "
              "upgrade, conflict, uninstall and preservation", r.returncode == 0,
              (r.stdout + r.stderr)[-1200:])
        check("isolated run leaves unrelated scratch settings untouched",
              settings.read_text() == '{"keep": "me"}\n')
        check("isolated run does not leave the plugin installed after uninstall",
              not (home / ".gemini" / "config" / "plugins" / "planning").exists())

    # host-status: one enabled copy, disabled, duplicate, unreadable and missing.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        home = t / "home"
        home.mkdir()
        r = agy(home, "plugin", "install", str(OUT))
        check("fixture install succeeds", r.returncode == 0, r.stderr[-400:])

        def status(*args, path=None):
            return subprocess.run([sys.executable, "-B", str(STATUS), "--host", "antigravity",
                                   *args], capture_output=True, text=True,
                                  env=env_home(home, path), timeout=60)

        r = status("--expect", IDENT)
        check("host-status reports one enabled copy and passes --expect",
              r.returncode == 0 and IDENT in r.stdout, r.stdout + r.stderr)
        r = status("--expect", IDENT, "--forbid", "planning@local")
        check("host-status --forbid of an absent id passes", r.returncode == 0,
              r.stdout + r.stderr)

        agy(home, "plugin", "disable", "planning")
        r = status("--expect", IDENT)
        check("a disabled copy is not a loaded install (exit 1, missing)",
              r.returncode == 1 and "missing" in r.stdout + r.stderr, r.stdout + r.stderr)
        agy(home, "plugin", "enable", "planning")

        # A duplicate copy beside the enabled one declares the same identity.
        copy = home / ".gemini" / "config" / "plugins" / "planning-copy"
        shutil.copytree(home / ".gemini" / "config" / "plugins" / "planning", copy)
        r = status("--expect", IDENT)
        out = r.stdout + r.stderr
        check("a duplicate copy is detected as a second loaded identity with both paths",
              r.returncode == 1 and "loads 2 copies" in out
              and str(home / ".gemini" / "config" / "plugins" / "planning") in out
              and str(copy) in out, out)
        shutil.rmtree(copy)

        # Unreadable host response: a broken agy is exit 2, never a pass.
        fake = t / "fakebin"
        fake.mkdir()
        broken = fake / "agy"
        broken.write_text("#!/bin/sh\necho not-json\nexit 0\n")
        broken.chmod(0o755)
        r = status("--expect", IDENT, path=fake)
        check("an unreadable plugin list is exit 2, never a pass",
              r.returncode == 2 and "Traceback" not in r.stderr, r.stderr[-400:])
        broken.write_text("#!/bin/sh\nexit 7\n")
        r = status("--forbid", IDENT, path=fake)
        check("a broken agy is exit 2, not a green forbid", r.returncode == 2,
              r.stdout + r.stderr)

        # Missing install: an empty profile reads as no plugin loaded.
        with tempfile.TemporaryDirectory() as empty:
            e = env_home(empty)
            r = subprocess.run([sys.executable, "-B", str(STATUS), "--host", "antigravity",
                                "--expect", IDENT], capture_output=True, text=True, env=e,
                               timeout=60)
            check("a missing install is reported missing (exit 1)",
                  r.returncode == 1 and "missing" in (r.stdout + r.stderr),
                  r.stdout + r.stderr)

    # End to end host-install-check with a fake owner HOME; owner bytes unchanged.
    with tempfile.TemporaryDirectory() as t:
        owner = Path(t) / "owner"
        (owner / ".gemini" / "config").mkdir(parents=True)
        (owner / ".gemini" / "antigravity-cli").mkdir(parents=True)
        cfg = owner / ".gemini" / "config" / "config.json"
        cfg.write_text('{"userSetting": true}\n')
        own_settings = owner / ".gemini" / "antigravity-cli" / "settings.json"
        own_settings.write_text('{"statusLine": {"type": "command", "command": "keep"}}\n')
        before = (cfg.read_bytes(), own_settings.read_bytes())
        r = subprocess.run([sys.executable, "-B", str(INSTALL_CHECK),
                            "--host", "antigravity", "--isolated"],
                           capture_output=True, text=True, env=env_home(owner), timeout=300)
        check("host-install-check --host antigravity --isolated passes",
              r.returncode == 0, (r.stdout + r.stderr)[-1000:])
        after = (cfg.read_bytes(), own_settings.read_bytes())
        check("host-install-check leaves the owner's Antigravity config byte-identical",
              before == after)
        check("host-install-check ran the isolated qualify harness",
              "qualify:" in (r.stdout + r.stderr), (r.stdout + r.stderr)[-400:])

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
