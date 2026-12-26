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
STATUS = REPO / "scripts" / "host-status.py"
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


def fixture_package(base, ident=None, name="planning"):
    if ident:
        write(base / "agent-plugin.json", json.dumps({"id": ident}))
    manifest = {"name": name, "version": "1.0.0", "pi": {"skills": ["./skills"]}}
    write(base / "package.json", json.dumps(manifest))
    write(base / "skills" / "executing-plans" / "SKILL.md",
          "---\nname: executing-plans\ndescription: test\n---\nbody\n")
    return base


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

    # host-status: one enabled copy, disabled resources, duplicate, unreadable and missing.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        home = t / "home"
        agent = home / ".pi" / "agent"
        agent.mkdir(parents=True)
        pkg = fixture_package(t / "pkgs" / "planning", IDENT)
        rel = os.path.relpath(pkg, agent)
        write(agent / "settings.json", json.dumps({"packages": [rel]}))

        def status(*args, cwd=None):
            return subprocess.run([sys.executable, "-B", str(STATUS), "--host", "pi",
                                   *args], capture_output=True, text=True,
                                  env=env_home(home), timeout=60, cwd=cwd)

        r = status("--expect", IDENT)
        check("host-status resolves a settings-relative package and passes --expect",
              r.returncode == 0 and IDENT in r.stdout, r.stdout + r.stderr)
        r = status("--expect", IDENT, "--forbid", "planning@local")
        check("host-status --forbid of an absent id passes", r.returncode == 0,
              r.stdout + r.stderr)

        # disabled resources: empty filters and autoload false are not loaded
        write(agent / "settings.json", json.dumps(
            {"packages": [{"source": rel, "skills": [], "extensions": []}]}))
        r = status("--expect", IDENT)
        check("disabled resource filters read as not a loaded install (exit 1, missing)",
              r.returncode == 1 and "missing" in r.stdout + r.stderr, r.stdout + r.stderr)
        write(agent / "settings.json", json.dumps(
            {"packages": [{"source": rel, "autoload": False}]}))
        r = status("--expect", IDENT)
        check("autoload false on its own is still a loaded entry, not a disable switch",
              r.returncode == 0 and IDENT in r.stdout, r.stdout + r.stderr)

        # project settings: trusted loads relative package paths; untrusted ignores them
        project = t / "project"
        proj_pkg = fixture_package(project / "pkgproj", IDENT)
        write(project / ".pi" / "settings.json",
              json.dumps({"packages": ["../pkgproj"]}))
        write(agent / "settings.json", json.dumps({"packages": []}))
        write(agent / "trust.json", json.dumps({str(project.resolve()): True}))
        r = status("--expect", IDENT, cwd=project)
        check("a trusted project settings package resolves relative to .pi and loads",
              r.returncode == 0 and IDENT in r.stdout, r.stdout + r.stderr)
        os.remove(agent / "trust.json")
        write(agent / "settings.json", json.dumps({
            "defaultProjectTrust": "never", "packages": []}))
        r = status("--expect", IDENT, cwd=project)
        check("an untrusted project settings package is not reported loaded (exit 1)",
              r.returncode == 1 and "missing" in r.stdout + r.stderr, r.stdout + r.stderr)
        write(agent / "settings.json", json.dumps({"packages": [rel]}))

        # the same resolved path listed twice is one package, not a duplicate copy
        write(agent / "settings.json", json.dumps({"packages": [rel, rel]}))
        r = status("--expect", IDENT)
        check("the same resolved local path listed twice is one loaded package",
              r.returncode == 0 and "loads 2 copies" not in r.stdout + r.stderr,
              r.stdout + r.stderr)

        # a local extension file is skipped, and a path-traversing npm source is refused
        ext_file = t / "local-extension.ts"
        write(ext_file, "export default function () {}\n")
        write(agent / "settings.json", json.dumps({"packages": [str(ext_file), rel]}))
        r = status("--expect", IDENT)
        check("a local extension file in packages is skipped, not an unreadable package",
              r.returncode == 0 and IDENT in r.stdout, r.stdout + r.stderr)
        write(agent / "settings.json", json.dumps({"packages": ["npm:../evil"]}))
        r = status("--expect", IDENT)
        check("an npm source that escapes the npm package directory is refused (exit 2)",
              r.returncode == 2 and "invalid npm" in r.stdout + r.stderr
              and "Traceback" not in r.stderr, r.stdout + r.stderr)

        # duplicate copy declaring the same id
        write(agent / "settings.json", json.dumps({"packages": [rel]}))
        copy = fixture_package(t / "pkgs" / "planning-copy", IDENT)
        rel2 = os.path.relpath(copy, agent)
        write(agent / "settings.json", json.dumps({"packages": [rel, rel2]}))
        r = status("--expect", IDENT)
        out = r.stdout + r.stderr
        check("a duplicate copy is detected as a second loaded identity with both paths",
              r.returncode == 1 and "loads 2 copies" in out
              and str(pkg.resolve()) in out and str(copy.resolve()) in out, out)

        # passive status never executes extension code
        write(agent / "settings.json", json.dumps({"packages": [rel]}))
        marker = t / "extension-ran"
        write(pkg / "src" / "index.ts",
              "import fs from 'node:fs';\n"
              f"fs.writeFileSync({str(marker)!r}, 'yes');\n")
        manifest = json.loads((pkg / "package.json").read_text(encoding="utf-8"))
        manifest["pi"]["extensions"] = ["./src/index.ts"]
        write(pkg / "package.json", json.dumps(manifest))
        r = status("--expect", IDENT)
        check("host-status reads settings and identity without executing extension code",
              r.returncode == 0 and IDENT in r.stdout and not marker.exists(),
              r.stdout + r.stderr)

        # unreadable / wrong-shape settings and missing path are exit 2, never a pass
        cfg = agent / "settings.json"
        write(cfg, "{not json")
        r = status("--expect", IDENT)
        check("malformed settings JSON is exit 2, never a pass",
              r.returncode == 2 and "Traceback" not in r.stderr, r.stdout + r.stderr)
        write(cfg, json.dumps({"packages": "not-a-list"}))
        r = status("--expect", IDENT)
        check("packages that is not a list is exit 2, never a pass",
              r.returncode == 2 and "Traceback" not in r.stderr, r.stdout + r.stderr)
        write(cfg, json.dumps({"packages": ["../missing-package"]}))
        r = status("--expect", IDENT)
        check("an unreadable package path is exit 2, never a pass",
              r.returncode == 2 and "unreadable" in r.stdout + r.stderr
              and "Traceback" not in r.stderr, r.stdout + r.stderr)

        # missing install in an empty profile
        with tempfile.TemporaryDirectory() as empty:
            e = env_home(empty)
            r = subprocess.run([sys.executable, "-B", str(STATUS), "--host", "pi",
                                "--expect", IDENT], capture_output=True, text=True, env=e,
                               timeout=60)
            check("a missing install is reported missing (exit 1)",
                  r.returncode == 1 and "missing" in (r.stdout + r.stderr),
                  r.stdout + r.stderr)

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
