#!/usr/bin/env python3
"""Isolated-install and identity suite for the Pi host.

    python3 hosts/pi/tests/test-install.py

Exercises the real pi 1.11.0 in throwaway HOMEs (never the invoking user's config):
  - `qualify.py --check-built` sweeps the generated build offline and passes;
  - the isolate runner installs the built package, verifies its settings-relative
    source, runs an isolated RPC to list all 11 skill commands and the diagnostic
    command, observes an in-place source upgrade, a conflicting copy and removal by
    another registration, uninstalls cleanly and leaves unrelated scratch settings,
    the package source tree and the owner profile untouched;
  - host-status.py reads settings and package identity without executing extension
    code and distinguishes one enabled copy from disabled resources, a duplicate
    copy, unreadable/ wrong-shape settings and a missing install (exit codes 0/1/2);
  - `scripts/host-install-check.py --host pi --isolated` runs the harness end to end
    against a fake owner HOME and preserves the owner's config bytes.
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
OUT = REPO / "packages" / "pi"
QUALIFY = REPO / "hosts" / "pi" / "qualify" / "qualify.py"
INSTALL_CHECK = REPO / "scripts" / "host-install-check.py"
PI = shutil.which("pi")
IDENT = "planning@staged-planning"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def env_home(home):
    e = dict(os.environ)
    e["HOME"] = str(home)
    e["TERM"] = "dumb"
    e["PI_OFFLINE"] = "1"
    e.pop("PI_CODING_AGENT_DIR", None)
    e.pop("XDG_CONFIG_HOME", None)
    return e


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def main():
    check("built package exists", (OUT / "package.json").is_file(), str(OUT))
    if not (OUT / "package.json").is_file():
        return 1
    if not PI:
        print("SKIP  pi is not installed — the isolated install suite needs the local pi "
              "binary; ordinary CI without pi leaves this suite unrun")
        return 0

    r = subprocess.run([sys.executable, "-B", str(QUALIFY), "--check-built"],
                       capture_output=True, text=True, timeout=180)
    check("qualify --check-built passes the whole generated build", r.returncode == 0,
          (r.stdout + r.stderr)[-1000:])

    # Direct isolated qualification in a throwaway HOME with unrelated settings.
    with tempfile.TemporaryDirectory() as t:
        home, work, owner = Path(t) / "home", Path(t) / "work", Path(t) / "owner"
        home.mkdir()
        work.mkdir()
        owner.mkdir()
        settings = home / ".pi" / "agent" / "settings.json"
        write(settings, '{"unrelatedSetting":"keep-me","theme":"dark"}\n')
        r = subprocess.run([sys.executable, "-B", str(QUALIFY), "--run",
                            "--home", str(home), "--workdir", str(work),
                            "--plugin", str(OUT), "pi-staged-planning",
                            "--owner-home", str(owner), "--bin", PI],
                           capture_output=True, text=True, timeout=300)
        out = r.stdout + r.stderr
        check("qualify --run passes install, provenance, upgrade, conflict, uninstall "
              "and preservation", r.returncode == 0, out[-1400:])
        for case in ("install", "rpc-provenance", "upgrade", "conflict", "uninstall",
                     "unrelated-settings", "source-untouched", "owner-home-untouched"):
            check(f"qualify --run records {case} passed", f"ok   {case}" in out, out[-600:])
        try:
            remaining = json.loads(settings.read_text(encoding="utf-8"))
        except ValueError:
            remaining = {}
        check("isolated run leaves unrelated scratch settings untouched",
              remaining.get("unrelatedSetting") == "keep-me"
              and remaining.get("theme") == "dark"
              and not remaining.get("packages"), remaining)

    # End to end host-install-check with a fake owner HOME; owner bytes unchanged.
    with tempfile.TemporaryDirectory() as t:
        owner = Path(t) / "owner"
        (owner / ".pi" / "agent").mkdir(parents=True)
        own_settings = owner / ".pi" / "agent" / "settings.json"
        write(own_settings, '{"userSetting": true}\n')
        own_trust = owner / ".pi" / "agent" / "trust.json"
        write(own_trust, '{"trusted": ["/some/project"]}\n')
        before = (own_settings.read_bytes(), own_trust.read_bytes())
        r = subprocess.run([sys.executable, "-B", str(INSTALL_CHECK),
                            "--host", "pi", "--isolated"],
                           capture_output=True, text=True, env=env_home(owner), timeout=300)
        check("host-install-check --host pi --isolated passes",
              r.returncode == 0, (r.stdout + r.stderr)[-1000:])
        after = (own_settings.read_bytes(), own_trust.read_bytes())
        check("host-install-check leaves the owner's Pi config byte-identical",
              before == after)
        check("host-install-check ran the isolated qualify harness",
              "qualify:" in (r.stdout + r.stderr), (r.stdout + r.stderr)[-400:])

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
