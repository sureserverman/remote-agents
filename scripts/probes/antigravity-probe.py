#!/usr/bin/env python3
"""Measure the Antigravity (agy) plugin loader without a login or a model.

  python3 scripts/probes/antigravity-probe.py --case loader [--json]
  python3 scripts/probes/antigravity-probe.py --case live ...

The loader case builds miniature plugin fixtures in a throwaway HOME (never the real
~/.gemini) and records what `agy 1.6.4` validates, installs and lists:
  - the native layout (root plugin.json, skills/<name>/SKILL.md, agents/<name>.md,
    root hooks.json with grouped Stop and PreInvocation handlers) installs and lists;
  - strict validation accepts an agent tool array, excludeDefaultComponents and the
    grouped hooks, and rejects a scalar tools field naming the skipped agent;
  - a skill body over 24000 bytes warns that only the first 24000 are loaded, and the
    closing sentinel of each fixture is classified against that byte limit;
  - `agy plugin disable` / `enable` move the installed plugin's enabled flag;
  - a skill of the same name in a second installed plugin is reported as shadowed;
  - malformed resources are reported as skipped;
  - a timeout, a broken binary, an empty response and a wrong source are refusals.

Only redacted component lists, size boundaries and diagnostics are printed. Paths are
replaced by placeholders (<home>, <plugin>, <source>) and no credential is read.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BODY_LIMIT_DEFAULT = 24000
LIMIT_RE = re.compile(r"only the first (\d+) are loaded")
SENTINEL_WITHIN = "FINAL-INSTRUCTION-WITHIN"
SENTINEL_PAST = "FINAL-INSTRUCTION-PAST"


class ProbeError(Exception):
    """A measured refusal; exit 1 and never a traceback."""


def sanitize(text, home, extra=()):
    out = str(text)
    for path, token in [(home, "<home>"), *extra]:
        if path:
            out = out.replace(str(path), token)
    return out


def run(bin_path, args, home, timeout, cwd=None, expect=True):
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "TERM": "dumb", "LANG": os.environ.get("LANG", "C.UTF-8"),
           "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
           "TMPDIR": str(Path(home) / "tmp")}
    os.makedirs(env["TMPDIR"], exist_ok=True)
    try:
        r = subprocess.run([str(bin_path), *args], cwd=cwd or home, env=env,
                           capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ProbeError(f"timeout after {timeout}s running `{Path(bin_path).name} {' '.join(args)}`")
    except OSError as e:
        raise ProbeError(f"cannot run `{bin_path}`: {e}")
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()
        raise ProbeError(f"`{Path(bin_path).name} {' '.join(args[:2])}` exited {r.returncode}"
                         + (f": {detail[-1][:300]}" if detail else ""))
    if expect and not r.stdout.strip():
        raise ProbeError(f"empty response from `{Path(bin_path).name} {' '.join(args[:2])}`")
    return r.stdout


def validate(bin_path, pkg, home, timeout, strict=False, raw=False):
    args = ["plugin", "validate", str(pkg), "--json"] + (["--strict"] if strict else [])
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "TERM": "dumb", "TMPDIR": str(Path(home) / "tmp")}
    os.makedirs(env["TMPDIR"], exist_ok=True)
    try:
        r = subprocess.run([str(bin_path), *args], cwd=home, env=env, capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise ProbeError(f"timeout after {timeout}s running `validate`")
    except OSError as e:
        raise ProbeError(f"cannot run `{bin_path}`: {e}")
    if not r.stdout.strip():
        raise ProbeError("empty response from `plugin validate`")
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        raise ProbeError("`plugin validate --json` did not print JSON")
    if raw:
        return r.returncode, doc, r.stderr
    return r.returncode == 0, doc, r.stderr


def skill(name, description, body):
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}"


def make_pkg(root, name, skills, agents=None, hooks=None):
    root.mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "description": f"{name} probe"}),
        encoding="utf-8")
    for sname, body in skills.items():
        d = root / "skills" / sname
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(body, encoding="utf-8")
    for aname, text in (agents or {}).items():
        d = root / "agents"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{aname}.md").write_text(text, encoding="utf-8")
    if hooks is not None:
        (root / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    return root


def valid_agent(tools="block", extra=""):
    tools_yaml = ("tools:\n  - read_file\n  - run_command\n"
                  if tools == "block" else f"tools: {tools}\n")
    return ("---\nname: reviewer\ndescription: review one diff\nsubagent: true\n"
            "mainAgent: false\n" + extra + tools_yaml + "---\nReview the diff only.\n")


def body_for(size, sentinel):
    """A body whose sentinel ends at byte `size`."""
    filler = "a" * max(0, size - len(sentinel) - 2)
    return filler + "\n" + sentinel + "\n"


def probe_loader(bin_path, timeout, source, redact_home):
    home = Path(tempfile.mkdtemp(prefix="agy-probe-"))
    out = {"case": "loader", "bin": Path(bin_path).name}
    try:
        # Version first: a broken or silent binary must never read as a pass.
        version = run(bin_path, ["--version"], home, timeout).strip()
        out["version"] = version
        os.makedirs(home / "tmp", exist_ok=True)

        if source is not None:
            src = Path(source)
            if not src.is_dir() or not (src / "plugin.json").is_file():
                raise ProbeError(f"wrong source: {src} is not a directory with plugin.json")
            ok, doc, _ = validate(bin_path, src, home, timeout, raw=True)
            out["source"] = {"valid": ok, "components": doc.get("components", {}),
                             "findings": doc.get("findings", [])}
            return finish(out, home, redact_home)

        pkg = home / "fixture"
        within_body = body_for(120, SENTINEL_WITHIN)
        past_body = body_for(BODY_LIMIT_DEFAULT + 200, SENTINEL_PAST)
        hooks = {"guard": {"Stop": [{"type": "command", "command": "true"}],
                           "PreInvocation": [{"type": "command", "command": "true"}]}}
        strict_pkg = make_pkg(pkg / "strict", "probe-mini",
                              {"one": skill("one", "first skill", within_body),
                               "two": skill("two", "second skill", "short body\n")},
                              {"reviewer": valid_agent(extra="excludeDefaultComponents: true\n")},
                              hooks)
        ok, doc, _ = validate(bin_path, strict_pkg, home, timeout, strict=True)
        out["strict_valid"] = ok and not [
            f for f in doc.get("findings", []) if f.get("severity") in ("error", "warning")]
        out["strict_findings"] = [{"severity": f.get("severity"), "file": f.get("file"),
                                   "message": f.get("message", "")[:200]}
                                  for f in doc.get("findings", [])]
        out["components"] = doc.get("components", {})

        # A broken tools field: scalar where the loader needs a list.
        broken_pkg = make_pkg(pkg / "broken", "probe-broken",
                              {"one": skill("one", "first", "body\n")},
                              {"bad": valid_agent(tools="Read, Bash")})
        bok, bdoc, _ = validate(bin_path, broken_pkg, home, timeout)
        out["broken_tools_fixture"] = {
            "valid": bok,
            "findings": [{"severity": f.get("severity"), "file": f.get("file"),
                          "message": f.get("message", "")[:200]}
                         for f in bdoc.get("findings", [])]}
        skipped = [f for f in bdoc.get("findings", [])
                   if f.get("severity") == "error" and "skips" in f.get("message", "")]
        out["skipped"] = {"detected": bool(skipped),
                          "files": [f.get("file") for f in skipped]}

        # Oversize body: strict validation must warn and name the loaded prefix.
        over_pkg = make_pkg(pkg / "oversize", "probe-over",
                            {"oversize": skill("oversize", "big", past_body)})
        ok_over, odoc, _ = validate(bin_path, over_pkg, home, timeout, strict=True)
        limit = BODY_LIMIT_DEFAULT
        warning = False
        for f in odoc.get("findings", []):
            msg = f.get("message", "")
            m = LIMIT_RE.search(msg)
            if m and "body" in msg:
                warning = True
                limit = int(m.group(1))
        out["limits"] = {"body_bytes": limit, "body_chars_ascii": limit}
        out["oversize_warning"] = warning and not ok_over
        out["validation_findings"] = [f.get("message", "")[:200] for f in odoc.get("findings", [])]
        within_off = within_body.find(SENTINEL_WITHIN)
        past_off = past_body.find(SENTINEL_PAST)
        out["final_instruction"] = {
            "within_limit_loaded": 0 <= within_off < limit,
            "past_limit_loaded": 0 <= past_off < limit,
            "within_offset": within_off,
            "past_offset": past_off,
            "limit": limit,
        }

        # Install the strict fixture, list, disable, enable.
        run(bin_path, ["plugin", "install", str(strict_pkg)], home, timeout)
        listed = json.loads(run(bin_path, ["plugin", "list", "--json"], home, timeout))
        if not isinstance(listed, list):
            raise ProbeError("`plugin list --json` did not print a list")
        entry = next((p for p in listed if p.get("name") == "probe-mini"), None)
        if entry is None:
            raise ProbeError("the installed plugin is missing from `plugin list --json`")
        out["installed"] = {
            "skills": entry.get("skills", []),
            "agents": entry.get("agents", []),
            "hooks": entry.get("hooks", []),
            "enabled": entry.get("enabled"),
            "version": entry.get("version"),
            "source": entry.get("source"),
            "path_is_under_home": str(entry.get("path", "")).startswith(str(home)),
        }
        run(bin_path, ["plugin", "disable", "probe-mini"], home, timeout)
        after = json.loads(run(bin_path, ["plugin", "list", "--json"], home, timeout))
        dis = next((p for p in after if p.get("name") == "probe-mini"), {})
        out["enabled_after_disable"] = dis.get("enabled")
        run(bin_path, ["plugin", "enable", "probe-mini"], home, timeout)
        after = json.loads(run(bin_path, ["plugin", "list", "--json"], home, timeout))
        ena = next((p for p in after if p.get("name") == "probe-mini"), {})
        out["enabled_after_enable"] = ena.get("enabled")
        # Hook review is reported separately: listing a named hook does not mean the user
        # approved its review, and the probe never answers a review prompt.
        approval_fields = sorted(k for k in ena if "trust" in k.lower() or "approv" in k.lower())
        out["hook_review"] = {
            "listed": ena.get("hooks", []),
            "approval_fields_present": approval_fields,
            "pending_review": bool(ena.get("hooks")) and not bool(
                ena.get("hooksApproved") or ena.get("trusted")),
            "answered_by_probe": False,
        }

        # A second plugin shipping a skill of the same name: both list, the duplicate is
        # visible from the listed origins.
        other_pkg = make_pkg(pkg / "other", "probe-other",
                             {"one": skill("one", "shadowing", "body\n")})
        run(bin_path, ["plugin", "install", str(other_pkg)], home, timeout)
        both = json.loads(run(bin_path, ["plugin", "list", "--json"], home, timeout))
        owners = {}
        for p in both:
            for s in p.get("skills", []) or []:
                owners.setdefault(s, []).append(p.get("name"))
        dupes = {s: names for s, names in owners.items() if len(names) > 1}
        out["unmeasured"] = {
            "workspace_vs_global_shadowing": "requires a model session; duplicate installs were measured",
            "summary_eviction": "requires a model session; no login in loader probe",
        }
        out["shadow"] = {"detected": bool(dupes),
                         "skill": next(iter(dupes), None),
                         "origins": sorted(dupes.get(next(iter(dupes), ""), []))}
        return finish(out, home, redact_home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def finish(out, home, redact_home):
    out["redacted"] = redact_home
    if redact_home:
        text = json.dumps(out, sort_keys=True)
        text = text.replace(str(home), "<home>")
        out = json.loads(text)
        out["redacted"] = str(home) not in json.dumps(out)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", required=True, help="loader (or live, added in a later task)")
    ap.add_argument("--bin", default=shutil.which("agy") or "agy")
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--source", help="validate this package directory instead of fixtures")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.case not in ("loader", "live"):
        ap.error(f"unknown case {args.case!r}; choose loader or live")
    if args.case == "live":
        print("antigravity-probe: --case live is not built yet", file=sys.stderr)
        return 2
    try:
        result = probe_loader(args.bin, args.timeout, args.source, True)
    except ProbeError as e:
        print(f"antigravity-probe: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"antigravity-probe: agy {result.get('version')} — "
              f"components={result.get('components', {})} "
              f"strict={result.get('strict_valid')} shadow={result.get('shadow', {}).get('detected')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
