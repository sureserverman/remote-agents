#!/usr/bin/env python3
"""Suite for the Pi loader probe — run directly:
    python3 hosts/pi/tests/test-loader.py

The probe runs the real `pi` binary (1.11.0) in a throwaway HOME and measures:
  - a local package's explicit `pi` manifest: skills as `skill:<name>`, extension
    commands with source paths, extension-registered tools from `getAllTools()`,
    and RPC responses correlated by request ID;
  - project trust: `.pi/settings.json` packages load with `--approve` and not with
    `--no-approve`;
  - disabled resources: a package skill filter removes one skill and keeps the rest;
  - collision order: the first package wins in RPC `get_commands`, while the
    interactive startup screen shows the collision warning naming winner and loser;
  - reload: `/reload` reruns the extension factory once, emits session_start reason
    "reload", discovers a skill added while running, and keeps one command registration;
  - extension error: `pi list` exits 0, still shows the package, and warns on stderr;
    RPC startup exits non-zero and names the extension failure;
  - read truncation: the installed read tool truncates at 51200 bytes or 2000 lines,
    with the sentinel past either limit dropped;
  - explicit `/skill:<name>` expansion carries a body over 51200 bytes in full, with its
    argument, before any provider request (the probe aborts in before_agent_start);
  - refusals: empty stdout, a broken binary, a timeout, a wrong source and an unknown
    case all exit non-zero without a traceback, and the scratch path is redacted.

No login is used and no model is called.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
PROBE = REPO / "scripts" / "probes" / "pi-probe.py"
BIN = shutil.which("pi")
SKILL_CMD = "skill" + ":"
SKILL_ONE = SKILL_CMD + "one"
SKILL_TWO = SKILL_CMD + "two"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def run(args, timeout=180, env=None):
    e = dict(os.environ)
    if env:
        e.update(env)
    return subprocess.run([sys.executable, str(PROBE), *args], capture_output=True,
                          text=True, timeout=timeout, env=e)


def main():
    check("the probe exists", PROBE.is_file(), str(PROBE))
    if not PROBE.is_file():
        return 1
    if not BIN:
        print("SKIP  pi is not installed — loader probe needs the local pi binary; "
              "the fake-binary refusals below still run")
        return fake_binary_cases()

    r = run(["--case", "loader", "--json"])
    check("real pi loader probe exits 0", r.returncode == 0,
          f"exit {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
    try:
        out = json.loads(r.stdout)
    except ValueError as e:
        check("probe prints JSON", False, f"{e}: {r.stdout[-400:]}")
        return 1
    check("probe prints JSON", True)
    check("version read from the real binary is a semver triple",
          isinstance(out.get("version"), str)
          and bool(re.fullmatch(r"\d+\.\d+\.\d+", out.get("version"))),
          repr(out.get("version")))
    comp = out.get("components", {})
    lp = out.get("local_package", {})
    check("local package lists its skill and extension command with tool registration",
          comp.get("skills") == [SKILL_ONE]
          and comp.get("extension_commands") == ["probe-hello"]
          and "probe_tool" in comp.get("tools_at_session_start", [])
          and comp.get("session_start_reason") == "startup",
          repr(comp))
    check("local package paths resolve to the scratch package",
          lp.get("source_matches_local_path") is True
          and lp.get("skill_listed") is True
          and lp.get("extension_command_listed") is True
          and lp.get("extension_tool_visible") is True,
          repr(lp))
    check("RPC responses correlate by request ID",
          lp.get("uses_request_ids") is True
          and lp.get("stdout_records_by_id") == ["c1", "c2"], repr(lp))
    trust = out.get("trust", {})
    check("project package is gated behind --approve",
          trust.get("no_approve_skills") == []
          and trust.get("approve_skills") == [SKILL_ONE]
          and trust.get("gated") is True, repr(trust))
    dis = out.get("disabled", {})
    check("a package skill filter disables one skill and keeps the rest",
          dis.get("skills") == [SKILL_TWO]
          and dis.get("extension_commands") == ["probe-filter"]
          and dis.get("disabled_absent") is True
          and dis.get("other_kept") is True, repr(dis))
    col = out.get("collision", {})
    check("collision order picks the first package",
          col.get("winner") == "A" and col.get("loser") == "B"
          and col.get("skill_commands") == [SKILL_ONE]
          and col.get("rpc_rc") == 0, repr(col))
    check("interactive startup shows the collision warning naming winner and loser",
          col.get("interactive_warning") is True
          and col.get("warning_visible") is True, repr(col))
    rel = out.get("reload", {})
    check("interactive /reload reruns the factory once and adds a skill on disk",
          rel.get("interactive") is True
          and rel.get("factory_loads") == 2
          and rel.get("session_reasons") == ["startup", "reload"]
          and rel.get("skill_added_after_reload_seen") is True
          and rel.get("reload_text_seen") is True, repr(rel))
    check("reload keeps one registration of the extension command",
          rel.get("single_registration_after_reload") is True,
          repr(rel.get("commands_per_session")))
    err = out.get("extension_error", {})
    check("a broken extension is warned by pi list while the package still shows",
          err.get("pi_list_rc") == 0
          and err.get("pi_list_shows_package") is True
          and err.get("pi_list_warns") is True, repr(err))
    check("RPC detects the extension error instead of silently skipping it",
          err.get("rpc_rc") == 1
          and err.get("rpc_detected") is True
          and err.get("rpc_loaded_skill") is False
          and err.get("error_names_failure") is True, repr(err))
    lim = out.get("read_limits", {})
    check("read tool truncation is measured as 51200 bytes and 2000 lines",
          lim.get("max_bytes") == 51200 and lim.get("max_lines") == 2000,
          repr(lim))
    check("a sentinel within either read limit loads and one past it does not",
          lim.get("bytes_within", {}).get("loaded") is True
          and lim.get("bytes_past", {}).get("loaded") is False
          and lim.get("lines_within", {}).get("loaded") is True
          and lim.get("lines_past", {}).get("loaded") is False,
          repr(lim))
    exp = out.get("expansion", {})
    check("explicit /skill:<name> expansion carries a body past the read limit in full",
          exp.get("hook_ran") is True
          and exp.get("rpc_rc") == 0
          and exp.get("message_type") == "user"
          and exp.get("carries_tail_past_read_limit") is True
          and exp.get("extra_arg_present") is True
          and exp.get("skill_tag_present") is True
          and exp.get("expanded_length", 0) > 51200, repr(exp))
    surf = out.get("surfaces", {})
    check("interactive and RPC surfaces are recorded separately",
          surf.get("interactive_reload_supported") is True
          and surf.get("interactive_collision_warning_visible") is True
          and surf.get("rpc_collision_warning_visible") is False
          and surf.get("rpc_reload_listed") is False
          and surf.get("rpc_lists_skill_and_extension_commands") is True,
          repr(surf))
    check("the scratch path is redacted from the report",
          "/tmp/" not in r.stdout and out.get("redacted") is True,
          "a /tmp path leaked")
    check("the probe names what it could not measure",
          "model_behavior" in out.get("unmeasured", {}),
          repr(out.get("unmeasured")))

    # A valid --source package is measured through the same RPC path.
    with tempfile.TemporaryDirectory() as t:
        src = Path(t) / "pkg"
        (src / "skills" / "one").mkdir(parents=True)
        (src / "package.json").write_text(json.dumps({
            "name": "source-probe", "version": "1.0.0", "keywords": ["pi-package"],
            "pi": {"skills": ["./skills"]}}), encoding="utf-8")
        (src / "skills" / "one" / "SKILL.md").write_text(
            "---\nname: one\ndescription: source skill\n---\nbody\n", encoding="utf-8")
        sr = run(["--case", "loader", "--source", str(src), "--json"])
        try:
            sout = json.loads(sr.stdout)
        except ValueError:
            sout = {}
        check("a valid --source package reports its skills",
              sr.returncode == 0
              and sout.get("source", {}).get("skills") == [SKILL_ONE],
              f"exit {sr.returncode}: {(sr.stderr or sr.stdout)[-400:]}")
    return fake_binary_cases()


def fake_binary_cases():
    with tempfile.TemporaryDirectory() as t:
        empty = Path(t) / "empty-bin"
        empty.write_text("#!/bin/sh\nexit 0\n")
        empty.chmod(0o755)
        r = run(["--case", "loader", "--bin", str(empty), "--timeout", "1"])
        check("an empty stdout is refused, never a pass",
              r.returncode != 0 and "Traceback" not in r.stderr, r.stderr[-500:])

        broken = Path(t) / "broken-bin"
        broken.write_text("#!/bin/sh\nexit 7\n")
        broken.chmod(0o755)
        r = run(["--case", "loader", "--bin", str(broken), "--timeout", "1"])
        check("a broken binary is refused with its exit status",
              r.returncode != 0 and "Traceback" not in r.stderr
              and ("7" in r.stderr or "exited" in r.stderr), r.stderr[-500:])

        slow = Path(t) / "slow-bin"
        slow.write_text("#!/bin/sh\nsleep 5\n")
        slow.chmod(0o755)
        r = run(["--case", "loader", "--bin", str(slow), "--timeout", "1"], timeout=30)
        check("a timeout is reported, never treated as consent",
              r.returncode != 0 and "Traceback" not in r.stderr
              and "timeout" in (r.stderr + r.stdout).lower(),
              (r.stderr + r.stdout)[-500:])

        missing = Path(t) / "missing-pkg"
        r = run(["--case", "loader", "--source", str(missing)])
        check("a wrong source fixture is refused", r.returncode != 0
              and "Traceback" not in r.stderr, r.stderr[-500:])
        r = run(["--case", "nonesuch"])
        check("an unknown case is a usage error", r.returncode == 2, r.stderr[-300:])

    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
