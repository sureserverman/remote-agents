#!/usr/bin/env python3
"""Suite for the Antigravity loader probe — run directly:
    python3 hosts/antigravity/tests/test-loader.py

The probe runs the real `agy` binary (1.6.4) in a throwaway HOME and measures:
  - native layout: plugin.json at the root, skills/<name>/SKILL.md, agents/<name>.md
    and a root hooks.json with named Stop and PreInvocation handlers all install and
    are listed by `agy plugin list --json`;
  - strict validation: a tool array, excludeDefaultComponents and grouped hooks pass,
    a scalar `tools:` field is an error naming the skipped agent, and a skill body over
    24000 bytes warns that only its first 24000 bytes load;
  - the final instruction: a body whose closing sentinel sits inside 24000 bytes is
    reported loaded, one whose sentinel sits past it is reported not loaded;
  - enabled list: `agy plugin disable` / `enable` move a plugin's `enabled` flag;
  - shadowing: a second installed plugin carrying a skill of the same name is reported
    (the probe names both origins) and a malformed resource is listed as skipped;
  - refusals: an empty stdout, a broken binary and a timeout each exit non-zero without
    a traceback, and no output carries the scratch HOME path.

No login is used and no model runs.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
PROBE = REPO / "scripts" / "probes" / "antigravity-probe.py"
BIN = shutil.which("agy")
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def run(args, timeout=120, env=None):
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
        print("SKIP  agy is not installed — loader probe needs the local agy binary; "
              "the fake-binary refusals below still run")
        return fake_binary_cases()

    r = run(["--case", "loader", "--json"])
    check("real agy loader probe exits 0", r.returncode == 0,
          f"exit {r.returncode}: {(r.stderr or r.stdout)[-800:]}")
    try:
        out = json.loads(r.stdout)
    except ValueError as e:
        check("probe prints JSON", False, f"{e}: {r.stdout[-400:]}")
        return 1
    check("probe prints JSON", True)
    import re as _re
    check("version read from the real binary is a semver triple",
          isinstance(out.get("version"), str)
          and bool(_re.fullmatch(r"\d+\.\d+\.\d+", out.get("version"))),
          repr(out.get("version")))
    check("layout installs every component (skills, agent, hooks)",
          out.get("components", {}).get("skills") == 2
          and out.get("components", {}).get("agents") == 1
          and out.get("components", {}).get("hooks") == 1,
          repr(out.get("components")))
    check("strict fixture with a tool array, excludeDefaultComponents and grouped hooks passes",
          out.get("strict_valid") is True, repr(out.get("strict_findings")))
    bad = out.get("broken_tools_fixture", {})
    check("a scalar tools field fails strict validation naming the skipped agent",
          bad.get("valid") is False
          and any("agents/" in f.get("file", "") for f in bad.get("findings", [])),
          repr(bad))
    lim = out.get("limits", {})
    check("body byte limit measured as 24000", lim.get("body_bytes") == 24000, repr(lim))
    final = out.get("final_instruction", {})
    check("a closing sentinel within the limit is loaded", final.get("within_limit_loaded") is True,
          repr(final))
    check("a closing sentinel past the limit is not loaded",
          final.get("past_limit_loaded") is False, repr(final))
    check("oversize skill is reported in validation findings",
          out.get("oversize_warning") is True, repr(out.get("validation_findings")))
    check("enabled list follows disable and enable",
          out.get("enabled_after_disable") is False
          and out.get("enabled_after_enable") is True, repr(out))
    check("a same-named skill in a second plugin is reported as shadowed",
          out.get("shadow", {}).get("detected") is True
          and out.get("shadow", {}).get("skill") == "one", repr(out.get("shadow")))
    check("a malformed resource is reported as skipped",
          out.get("skipped", {}).get("detected") is True, repr(out.get("skipped")))
    check("the scratch home path is redacted from the report",
          "/tmp/" not in r.stdout and out.get("redacted") is True, "a /tmp path leaked")
    hr = out.get("hook_review", {})
    check("hook review is reported separately and never answered automatically",
          hr.get("listed") == ["guard"] and hr.get("pending_review") is True
          and hr.get("answered_by_probe") is False, repr(hr))
    check("the probe names what it could not measure",
          "workspace_vs_global_shadowing" in out.get("unmeasured", {})
          and "summary_eviction" in out.get("unmeasured", {}), repr(out.get("unmeasured")))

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
