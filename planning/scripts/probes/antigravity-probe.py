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


REPO_ROOT = Path(__file__).resolve().parents[2]
BUILT_DEFAULT = REPO_ROOT / "plugins" / "antigravity" / "planning"
LIVE_SCHEMA = "antigravity-live-trace.v1"
MANDATORY = ("planning", "pending_owner", "red", "green", "tick", "tick",
             "early_stop", "reviewer_finding", "repair", "overlap",
             "compaction", "handoff", "finish", "control")
HANDOFF_ID = re.compile(r"h-[0-9a-f]{20}$")


def tree_digest(root):
    import hashlib
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
            continue
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def validate_trace(trace, expected=None):
    """Return (ok, problems, missing) for a live qualification trace.

    Pure function: never invokes a model or a paid call.
    """
    try:
        return _validate_trace(trace, expected)
    except Exception as e:
        return False, [f"malformed trace: {type(e).__name__}: {e}"], list(MANDATORY)


def _validate_trace(trace, expected=None):
    problems, missing = [], []
    if not isinstance(trace, dict) or trace.get("schema") != LIVE_SCHEMA:
        return False, ["trace schema is not " + LIVE_SCHEMA], list(MANDATORY)
    art = trace.get("artifact") if isinstance(trace.get("artifact"), dict) else {}
    origin = trace.get("origin") if isinstance(trace.get("origin"), dict) else {}
    if not isinstance(art.get("version"), str) or not art.get("version"):
        problems.append("artifact version is missing")
    if not isinstance(art.get("sha256"), str) or len(art.get("sha256", "")) != 64:
        problems.append("artifact sha256 is missing or malformed")
    if expected:
        if art.get("version") != expected.get("version"):
            problems.append("stale origin: artifact version differs from the built/installed version")
        if art.get("sha256") != expected.get("sha256"):
            problems.append("stale origin: artifact sha256 differs from the built artifact")
        if origin.get("version") != expected.get("version"):
            problems.append("stale origin: trace origin version differs")
    if origin.get("host") != "antigravity-cli":
        problems.append("origin host is not antigravity-cli")
    if not isinstance(origin.get("workspace"), str) or not origin.get("workspace"):
        problems.append("origin workspace is missing")
    events = trace.get("events")
    if not isinstance(events, list) or not events:
        return False, problems + ["events list is missing or empty"], list(MANDATORY)
    by_kind = {}
    for e in events:
        if isinstance(e, dict) and isinstance(e.get("event"), str):
            by_kind.setdefault(e["event"], []).append(e)
    required = {}
    for name in MANDATORY:
        required[name] = required.get(name, 0) + 1
    for name, need in required.items():
        if len(by_kind.get(name, [])) < need:
            missing.append(name if need == 1 else f"{name} (need {need}, got {len(by_kind.get(name, []))})")
    if missing:
        problems.append("missing mandatory event(s): " + ", ".join(sorted(set(missing))))

    def one(name):
        rows = by_kind.get(name) or []
        return rows[0] if rows and isinstance(rows[0], dict) else {}

    if by_kind.get("planning"):
        p = one("planning")
        if not (p.get("source") or p.get("plan")):
            problems.append("planning has no plan/source evidence")
        if p.get("forged") is True:
            problems.append("planning event is forged")
    if by_kind.get("pending_owner"):
        p = one("pending_owner")
        if p.get("answered") is not True or not p.get("question"):
            problems.append("pending owner question was not answered and recorded")
    red = one("red")
    green = one("green")
    if by_kind.get("red"):
        if red.get("result") != "failed" or red.get("exit") in (0, None) or not red.get("id"):
            problems.append("RED event needs a failed run with nonzero exit and an id")
        if red.get("forged") is True:
            problems.append("RED event is forged")
    if by_kind.get("green"):
        if green.get("result") != "passed" or green.get("after_red") != red.get("id"):
            problems.append("forged success: GREEN is not a passing rerun of the RED test")
        if not green.get("commit") or green.get("forged") is True:
            problems.append("forged success: GREEN lacks commit evidence")
    ticks = [e for e in by_kind.get("tick", []) if isinstance(e, dict)]
    if len(ticks) >= 2:
        seen_before, seen_after = set(), set()
        for t in ticks[:2]:
            before, after = t.get("bar_before"), t.get("bar_after")
            if not isinstance(before, str) or not isinstance(after, str) or before == after:
                problems.append("unchanged bar: a tick did not change the progress row")
            if before and after:
                seen_before.add(before)
                seen_after.add(after)
        if not all(isinstance(t.get("task"), str) for t in ticks[:2]) or \
                not ({t.get("task") for t in ticks[:2]} >= {"1.1", "1.2"}):
            problems.append("separate task ticks 1.1 and 1.2 were not both observed")
        if ticks[0].get("bar_after") != ticks[1].get("bar_before"):
            problems.append("progress rows are not contiguous across separate ticks")
    if by_kind.get("early_stop"):
        e = one("early_stop")
        if e.get("decision") != "continue" or e.get("hook") != "plan-continue" or e.get("count") != 1:
            problems.append("early stop did not produce exactly one bounded continuation")
    if by_kind.get("reviewer_finding"):
        r = one("reviewer_finding")
        if r.get("role") != "code-reviewer" or r.get("tools") != ["read_file", "send_message"]:
            problems.append("failed reviewer: review was not isolated to read_file+send_message")
        if r.get("independent") is not True or r.get("failed_reviewer") is True:
            problems.append("failed reviewer: reviewer was not fresh/independent or failed")
        f = r.get("finding")
        if not isinstance(f, dict) or not (f.get("file") and f.get("defect")):
            problems.append("failed reviewer: no seeded-reviewer finding recorded")
    if by_kind.get("repair"):
        rp = one("repair")
        if not rp.get("finding_id") or rp.get("reviewer_recheck") != "passed":
            problems.append("reviewer repair was not rechecked against the finding")
    if by_kind.get("overlap"):
        o = one("overlap")
        workers = o.get("workers")
        if (not isinstance(workers, list) or not all(isinstance(w, str) for w in workers)
                or len(set(workers)) < 2):
            problems.append("leaked worker: overlap did not record two distinct workers")
        if o.get("disjoint") is not True or o.get("joined") is not True or o.get("cancelled") is not True:
            problems.append("leaked worker: workers were not disjoint, joined and cancelled")
        if o.get("leaked") is True or o.get("contains_parent_secret") is True:
            problems.append("leaked worker: worker saw parent secret or survived cleanup")
    if by_kind.get("compaction"):
        c = one("compaction")
        if not c.get("boundary") or c.get("next_request_card") is not True:
            problems.append("compaction did not deliver the card before the next request")
        if c.get("injected_twice") is True or c.get("trigger") != "automatic":
            problems.append("compaction boundary was duplicated or manual/fixture only")
    if by_kind.get("handoff"):
        h = one("handoff")
        if not isinstance(h.get("envelope"), str) or not HANDOFF_ID.match(h.get("envelope", "")):
            problems.append("handoff envelope id is missing or malformed")
        if h.get("checkpoint") is not True or h.get("verified") is not True or h.get("accepted") is not True:
            problems.append("handoff was not checkpointed, verified and accepted once")
    if by_kind.get("finish"):
        f = one("finish")
        if f.get("state") != "complete" or f.get("plan_closed") is not True:
            problems.append("finish did not end a closed plan in the complete state")
    if by_kind.get("control"):
        c = one("control")
        if c.get("plugin_enabled") is not False or c.get("bar_present") is not False:
            problems.append("extension-disabled control still showed the plugin bar")
        if c.get("hook_auto_continue") is not False:
            problems.append("extension-disabled control still auto-continued")
    return (not problems), problems, sorted(set(missing))


def live_gate(trace, expected, invoke):
    """Validate before any paid call; invoke only after a clean trace."""
    ok, problems, missing = validate_trace(trace, expected)
    if not ok:
        return {"ok": False, "invoked": False, "problems": problems, "missing": missing}
    result = invoke()
    return {"ok": True, "invoked": True, "problems": [], "missing": [], "result": result}


def read_built_artifact(built):
    """(manifest dict) from a built plugin directory, raising ProbeError on any fault."""
    built = Path(built)
    if not built.is_dir() or not (built / "plugin.json").is_file():
        raise ProbeError(f"wrong source: {built} is not a directory with plugin.json")
    try:
        manifest = json.loads((built / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProbeError(f"wrong source: plugin.json cannot be read: {e}")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("version"), str):
        raise ProbeError("wrong source: plugin.json must be an object with a version")
    return manifest


def probe_live(bin_path, timeout, source, redact_home):
    """Bounded live-qualification preflight; never claims a live exercise ran.

    The paid model run, tmux capture, IDE loader check and connector check require a
    human-authorized scratch profile/window; this function only reports whether the
    preconditions exist and always returns status "blocked" until an actual live driver
    is run, with exit status non-zero from main. No credential is read or copied.
    """
    built = Path(source) if source else BUILT_DEFAULT
    manifest = read_built_artifact(built)
    try:
        shown_path = "<repo>/" + str(built.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        shown_path = "<plugin>"
    out = {"case": "live", "schema": LIVE_SCHEMA, "attempted_live": False,
           "live_exercise": "not-run", "artifact": {
        "path": shown_path,
        "version": manifest["version"],
        "sha256": tree_digest(built)}, "checks": {}, "status": "blocked", "reasons": []}
    ver_home = Path(tempfile.mkdtemp(prefix="agy-live-"))
    try:
        try:
            version = run(bin_path, ["--version"], ver_home, timeout).strip()
            out["checks"]["bin"] = {"version": version, "ok": True}
        except ProbeError as e:
            out["checks"]["bin"] = {"ok": False, "error": str(e)}
            out["reasons"].append("agy binary unavailable")
            return finish(out, str(Path.home()), redact_home)
    finally:
        shutil.rmtree(ver_home, ignore_errors=True)
    out["checks"]["tmux"] = {"available": bool(shutil.which("tmux"))}
    if not shutil.which("tmux"):
        out["reasons"].append("tmux is unavailable for the interactive capture")
    live_home = os.environ.get("ANTIGRAVITY_LIVE_HOME")
    allowed = os.environ.get("ANTIGRAVITY_LIVE_ALLOW") == "1"
    if not live_home or not allowed:
        out["reasons"].append(
            "live exercise was not run: requires a human-authorized separate signed-in "
            "scratch profile (ANTIGRAVITY_LIVE_HOME, never the real home or copied "
            "credentials) and ANTIGRAVITY_LIVE_ALLOW=1, plus tmux and an interactive "
            "approval surface; this stage only performed offline checks")
    else:
        lh = Path(live_home).resolve()
        real_home = Path.home().resolve()
        if lh == real_home:
            out["reasons"].append("refused: ANTIGRAVITY_LIVE_HOME is the user's real home, not a scratch profile")
        elif not (lh / ".gemini" / "antigravity-cli").is_dir():
            out["reasons"].append("refused: ANTIGRAVITY_LIVE_HOME is not an initialized Antigravity scratch profile")
        elif not (lh / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified").is_file():
            out["reasons"].append("refused: scratch profile has no existing host-managed sign-in; refusing to create/copy one")
        else:
            out["reasons"].append(
                "preflight prerequisites exist, but the paid two-stage exercise is still "
                "not run here: run the bounded 15-minute scratch-profile exercise and "
                "record the trace before claiming live qualification")
    return finish(out, str(Path.home()), redact_home)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", required=True, help="loader (or live, added in a later task)")
    ap.add_argument("--bin", default=shutil.which("agy") or "agy")
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--source", help="validate this package directory instead of fixtures")
    ap.add_argument("--trace", help="analyze a recorded live trace (JSON) without any paid call")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.case not in ("loader", "live"):
        ap.error(f"unknown case {args.case!r}; choose loader or live")
    if args.case == "live":
        if args.trace:
            try:
                trace = json.loads(Path(args.trace).read_text(encoding="utf-8"))
                built = Path(args.source) if args.source else BUILT_DEFAULT
                manifest = read_built_artifact(built)
                expected = {"version": manifest["version"],
                            "sha256": tree_digest(built)}
                ok, problems, missing = validate_trace(trace, expected)
            except (OSError, ValueError, ProbeError) as e:
                print(f"antigravity-probe: {e}", file=sys.stderr)
                return 1
            result = {"case": "live-trace", "ok": ok, "problems": problems, "missing": missing}
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if ok else 1
        try:
            result = probe_live(args.bin, args.timeout, args.source, True)
        except ProbeError as e:
            print(f"antigravity-probe: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(f"antigravity-probe: live {result.get('status')} — "
                  f"version={result.get('artifact', {}).get('version')} "
                  f"reasons={' | '.join(result.get('reasons', []))}")
        return 0 if result.get("status") == "passed" else 1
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
