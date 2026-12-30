#!/usr/bin/env python3
"""Cheap offline sweep of the six-host release inventory.

The delivery is one repository supporting six hosts. A single host's test suite cannot
see a removed sibling, a stale build, a template that lost its version placeholder, a
dropped skill, an out-of-date matrix, an empty probe reference, a missing evidence note,
or a CI workflow that stopped running the committed check. This sweep checks those
claims together, without a model or a network call:

  * expected hosts (claude, codex, grok, opencode, antigravity, pi) against the
    declarations in hosts/*/host.yaml, and every host's declared output root;
  * every feature row in hosts/<host>/host.yaml against hosts/features.yaml, with a
    probe route (a non-vacuous probe file) or a documented limitation for all 26 new
    antigravity/pi cells;
  * the committed docs/host-matrix.md against a fresh render;
  * the version-bearing files: VERSION, manifests, package templates and README
    lead markers across every host output (scripts/check-version-mirrors.py --root);
  * all built skill and role routes: each host's output ships every core skill and
    its role files;
  * the measured skill budgets (scripts/check-trunk-budget.py --root);
  * the built trees against their sources via build/build.py --check, or HEAD's built
    trees with --committed;
  * both hosts/antigravity and hosts/pi qualify --check-built results when their CLI is
    installed (a missing CLI is reported as NOT CHECKED with the recheck command, never
    as a pass or a crash; ordinary CI needs no host binary);
  * the standard runner discovers scripts/check-*.py, and the job named `planning` in the
    workflow at the git root runs the committed parity check within its job limits.

Read-only. Exit 0 when every check holds, 1 when a check or input fails, 2 on a usage
error.

Usage:
  python3 scripts/check-host-parity.py               local worktree mode
  python3 scripts/check-host-parity.py --committed   check HEAD's built trees too
  python3 scripts/check-host-parity.py --root DIR    check another checkout
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
NEW_HOSTS = ("antigravity", "pi")
EXPECTED_FEATURES = 13
EXPECTED_SKILLS = 11
EXPECTED_JOBS_TIMEOUT = 35
HOST_RUNTIMES = {"antigravity": ("agy", "1.6.4"), "pi": ("pi", "1.11.0")}
# GitHub runs only the workflows at the git root, which may be above the plugin's folder.
CI_FILE = Path(".github/workflows/ci.yml")
CI_JOB = "planning"
RUNNER_FILE = Path("scripts/run-tests.sh")

LOSS_RE = re.compile(r"\b(lost|missing|no |not |unavailable|without|none|blocked|absent)\b",
                     re.I)
QUALIFIER_RE = re.compile(
    r"\b(provisional|unverified|blocked|not exercised|offline|unavailable)\b", re.I)
PROBE_CHECK_RE = re.compile(
    r"\b(?:assert|unittest|pytest|check\s*\(|def\s+test_|test\s*\(|node:test)\b")
BANNED_LIVE = re.compile(
    r"\b(live[- ]?(?:verified|confirmed|proven|certified|validated)"
    r"|(?:verified|confirmed|proven|certified|validated)\s+live"
    r"|works\s+live"
    r"|live\b[^.;]{0,60}\b(?:verified|confirmed|proven|certified|validated|working|works|passed))\b",
    re.I)
ABS_PATH_RE = re.compile(
    r"(?<![\w.~-])(?:/(?:home|Users|mnt|media|Volumes)/[A-Za-z0-9._-]+"
    r"|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+)")
VERSION_CLAIM_RE = re.compile(r"\b(agy|pi)\s+v?(\d+\.\d+\.\d+)\b", re.I)


def env_for_subprocess():
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def load_yaml_module():
    import yaml
    return yaml


def load_host_schema(root):
    path = root / "build" / "host_schema.py"
    if not path.is_file():
        raise RuntimeError(f"missing build/host_schema.py under {root}")
    spec = importlib.util.spec_from_file_location("host_parity_schema", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_features(root):
    path = root / "hosts" / "features.yaml"
    if not path.is_file():
        return [], [f"missing hosts/features.yaml"]
    try:
        doc = load_yaml_module().safe_load(path.read_text(encoding="utf-8"))
    except Exception as e:
        return [], [f"hosts/features.yaml is not valid YAML: {e}"]
    items = doc.get("features") if isinstance(doc, dict) else None
    if not isinstance(items, list) or not items:
        return [], ["hosts/features.yaml has no features list"]
    ids, problems = [], []
    for i, item in enumerate(items):
        if (not isinstance(item, dict)
                or set(item) != {"id", "what"}
                or not all(isinstance(item.get(k), str) and item[k]
                           for k in ("id", "what"))):
            problems.append(f"hosts/features.yaml: features[{i}] must have id and what")
            continue
        ids.append(item["id"])
    if len(ids) != len(set(ids)):
        problems.append("hosts/features.yaml lists a duplicate feature id")
    if len(items) != EXPECTED_FEATURES:
        problems.append(
            f"hosts/features.yaml declares {len(items)} feature(s), expected {EXPECTED_FEATURES}")
    return ids, problems


def load_declarations(root, schema=None):
    """({host: cfg}, problems) from hosts/*/host.yaml."""
    hosts_dir = root / "hosts"
    if not hosts_dir.is_dir():
        return {}, [f"missing hosts/ directory under {root}"]
    declared, problems = {}, []
    for path in sorted(hosts_dir.glob("*/host.yaml")):
        host = path.parent.name
        try:
            if schema is None:
                raise RuntimeError("host schema unavailable")
            declared[host] = schema.load_host(str(path), host)
        except Exception as e:
            problems.append(f"hosts/{host}/host.yaml is not a valid host declaration: {e}")
    for host in EXPECTED_HOSTS:
        if host not in declared:
            problems.append(f"missing host: hosts/{host}/host.yaml is not declared")
    for host in sorted(set(declared) - set(EXPECTED_HOSTS)):
        problems.append(f"unexpected host declaration: hosts/{host}/host.yaml")
    return declared, problems


def check_output_roots(root, declared, problems):
    """Validated {host: out_rel} for every declared expected host."""
    outputs = {}
    root_real = root.resolve()
    for host in EXPECTED_HOSTS:
        cfg = declared.get(host)
        if not cfg:
            continue
        out = cfg.get("out")
        if not isinstance(out, str) or not out:
            problems.append(f"{host}: host.yaml has no output root")
            continue
        rel = Path(out)
        if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
            problems.append(f"{host}: output root {out!r} is not a safe relative path")
            continue
        lexical = os.path.normpath(os.path.join(str(root), out))
        resolved = os.path.realpath(lexical)
        if resolved != lexical:
            problems.append(f"{host}: output root {out!r} goes through a symlink")
            continue
        if not os.path.isdir(resolved):
            problems.append(f"{host}: output root {out!r} does not exist (missing build)")
            continue
        if root_real not in Path(resolved).parents:
            problems.append(f"{host}: output root {out!r} is outside the repository toplevel")
            continue
        outputs[host] = out
    items = sorted(outputs.items())
    for i, (ha, oa) in enumerate(items):
        pa = os.path.realpath(os.path.join(str(root), oa))
        for hb, ob in items[i + 1:]:
            pb = os.path.realpath(os.path.join(str(root), ob))
            if pa == pb or pa.startswith(pb + os.sep) or pb.startswith(pa + os.sep):
                problems.append(f"output roots for {ha} and {hb} overlap: {oa!r}, {ob!r}")
    return outputs


def probe_search_dirs(root, host):
    dirs = [root / "hosts" / host / "tests", root / "scripts" / "tests",
            root / "scripts" / "probes"]
    core_skills = root / "core" / "skills"
    if core_skills.is_dir():
        dirs += sorted(p / "tests" for p in core_skills.iterdir() if (p / "tests").is_dir())
    return dirs


def resolve_probe(root, host, token):
    if "/" in token:
        candidate = root / token
        return candidate if candidate.is_file() else None
    for base in probe_search_dirs(root, host):
        candidate = base / token
        if candidate.is_file():
            return candidate
    return None


def probe_tokens(note):
    if "probe:" not in note:
        return []
    tail = note.split("probe:", 1)[1]
    for sep in (" — ", " - ", ";"):
        if sep in tail:
            tail = tail.split(sep, 1)[0]
    tokens = []
    for part in tail.split(","):
        part = part.strip()
        if not part:
            continue
        tok = part.split()[0].strip("`'\".,;:")
        if tok:
            tokens.append(tok)
    return tokens


def probe_vacuity(path):
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return f"unreadable probe ({e})"
    if not text.strip():
        return "probe file is empty"
    if not PROBE_CHECK_RE.search(text):
        return "probe file contains no checks"
    return None


def check_feature_rows(root, declared, feature_ids, problems):
    """Validate all rows; require probes/limitations and evidence for the 26 new cells."""
    checked_cells = 0
    new_cells = 0
    for host in EXPECTED_HOSTS:
        cfg = declared.get(host)
        if not cfg:
            continue
        rows = cfg.get("features") or []
        fi = [r.get("id") for r in rows]
        if fi != feature_ids:
            problems.append(
                f"{host}: feature rows {fi} do not match hosts/features.yaml order {feature_ids}")
        for row in rows:
            fid, status = row.get("id"), row.get("status")
            note = (row.get("note") or "").strip()
            checked_cells += 1
            if status == "absent" and not note:
                problems.append(f"{host}/{fid}: absent without naming the loss")
            if status == "absent" and note and not LOSS_RE.search(note):
                problems.append(f"{host}/{fid}: absent status without a named loss")
            if host not in NEW_HOSTS:
                continue
            new_cells += 1
            if not note:
                problems.append(f"{host}/{fid}: missing evidence — feature row has no evidence note")
                continue
            if ABS_PATH_RE.search(note):
                problems.append(f"{host}/{fid}: missing evidence sanitized — note carries an absolute path")
            if BANNED_LIVE.search(note):
                problems.append(f"{host}/{fid}: unsupported live claim in note")
            if status != "absent" and not QUALIFIER_RE.search(note):
                problems.append(
                    f"{host}/{fid}: live behavior must stay qualified/provisional")
            runtime, version = HOST_RUNTIMES[host]
            for m in VERSION_CLAIM_RE.finditer(note):
                if m.group(1).lower() == runtime and m.group(2) != version:
                    problems.append(
                        f"{host}/{fid}: installed claim names {m.group(1)} {m.group(2)}, "
                        f"measured {runtime} {version}")
            tokens = probe_tokens(note)
            for tok in tokens:
                path = resolve_probe(root, host, tok)
                if path is None:
                    problems.append(f"{host}/{fid}: missing evidence — dead probe reference {tok!r}")
                    continue
                why = probe_vacuity(path)
                if why:
                    problems.append(f"{host}/{fid}: vacuous probe {tok!r} ({why})")
            if not tokens:
                if not (status == "absent" and LOSS_RE.search(note)):
                    problems.append(
                        f"{host}/{fid}: missing evidence — new cell does not route to a "
                        "probe or a documented limitation")
    return checked_cells, new_cells


def check_claim_summaries(root, declared, outputs, problems):
    """Installed claims in the new hosts' sanitized summaries stay distinct from live claims."""
    checked = 0
    for host in NEW_HOSTS:
        cfg = declared.get(host)
        if not cfg:
            continue
        runtime, version = HOST_RUNTIMES[host]
        out = outputs.get(host)
        readme = root / out / "README.md" if out else None
        if readme is not None and readme.is_file():
            text = readme.read_text(encoding="utf-8")
            checked += 1
            if BANNED_LIVE.search(text):
                problems.append(f"{host}: README carries an unsupported live claim")
            if ABS_PATH_RE.search(text):
                problems.append(f"{host}: README readiness summary carries an absolute path")
            for m in VERSION_CLAIM_RE.finditer(text):
                if m.group(1).lower() == runtime and m.group(2) != version:
                    problems.append(
                        f"{host}: README names {m.group(1)} {m.group(2)}, "
                        f"measured {runtime} {version}")
        for row in cfg.get("features") or []:
            note = (row.get("note") or "").strip()
            if not note:
                continue
            checked += 1
            for m in VERSION_CLAIM_RE.finditer(note):
                if m.group(1).lower() == runtime and m.group(2) != version:
                    problems.append(
                        f"{host}/{row.get('id')}: installed claim names {m.group(1)} {m.group(2)}, "
                        f"measured {runtime} {version}")
    return checked


def check_skill_and_role_routes(root, outputs, problems):
    core_skills = sorted(p.parent.name for p in (root / "core" / "skills").glob("*/SKILL.md"))
    if len(core_skills) != EXPECTED_SKILLS:
        problems.append(
            f"core/skills ships {len(core_skills)} skill(s), expected {EXPECTED_SKILLS}")
    core_roles = sorted(
        p.stem for p in (root / "core" / "agents").glob("*.md")
        if p.name != "README.md" and p.is_file())
    skill_routes = role_routes = 0
    for host in EXPECTED_HOSTS:
        out = outputs.get(host)
        if not out:
            continue
        full = root / out
        built_skills = sorted(
            p.parent.name for p in (full / "skills").glob("*/SKILL.md") if p.is_file())
        for name in sorted(set(core_skills) - set(built_skills)):
            problems.append(f"{host}: missing skill {name!r} in {out}/skills")
        for name in sorted(set(built_skills) - set(core_skills)):
            problems.append(f"{host}: unexpected skill {name!r} in {out}/skills")
        for name in built_skills:
            path = full / "skills" / name / "SKILL.md"
            text = path.read_text(encoding="utf-8", errors="replace")
            front = text[4:text.find("\n---", 4)] if text.startswith("---\n") else ""
            m = re.search(r"^name:\s*['\"]?([^'\"\s]+)", front, re.M)
            if not m or m.group(1) != name:
                problems.append(
                    f"{host}: skill route {name!r} has frontmatter name "
                    f"{m.group(1) if m else None!r} in {out}/skills/{name}/SKILL.md")
            skill_routes += 1
        expected_roles = set()
        for role in core_roles:
            expected_roles.add(f"agents/planning-{role}.toml" if host == "codex"
                               else f"agents/{role}.md")
        for layer in ("add", "overrides"):
            agents_dir = root / "hosts" / host / layer / "agents"
            if not agents_dir.is_dir():
                continue
            for p in sorted(agents_dir.iterdir()):
                if not p.is_file() or p.name == "README.md":
                    continue
                if p.suffix in (".md", ".toml"):
                    expected_roles.add(f"agents/{p.name}")
        for rel in sorted(expected_roles):
            if not (full / rel).is_file():
                problems.append(f"{host}: role route missing {rel} in {out}")
            else:
                role_routes += 1
    return skill_routes, role_routes


def run_tool(root, argv, label, problems, timeout=180):
    try:
        r = subprocess.run(argv, cwd=str(root), env=env_for_subprocess(),
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        problems.append(f"{label} could not run: {e}")
        return None
    if r.returncode != 0:
        text = (r.stdout + r.stderr).strip()
        if len(text) > 2500:
            text = text[:2500] + " …"
        problems.append(f"{label} failed (exit {r.returncode}): {text}")
        return None
    return r.stdout


def check_matrix(root, problems):
    script = root / "scripts" / "host-matrix.py"
    if not script.is_file():
        problems.append("missing scripts/host-matrix.py")
        return False
    return run_tool(root, [sys.executable, "-B", str(script), "--root", str(root),
                           "--check", "--hosts", ",".join(EXPECTED_HOSTS)],
                    "host-matrix --check", problems, timeout=60) is not None


def check_version_mirrors(root, problems):
    script = root / "scripts" / "check-version-mirrors.py"
    if not script.is_file():
        problems.append("missing scripts/check-version-mirrors.py")
        return False
    return run_tool(root, [sys.executable, "-B", str(script), "--root", str(root)],
                    "version-bearing files", problems, timeout=60) is not None


def check_budgets(root, problems):
    script = root / "scripts" / "check-trunk-budget.py"
    if not script.is_file():
        problems.append("missing scripts/check-trunk-budget.py")
        return False
    return run_tool(root, [sys.executable, "-B", str(script), "--root", str(root)],
                    "measured skill budgets", problems, timeout=60) is not None


def check_built_trees(root, outputs, committed, problems):
    checked = 0
    script = root / "build" / "build.py"
    if not script.is_file():
        problems.append("missing build/build.py")
        return checked
    for host in EXPECTED_HOSTS:
        if host not in outputs:
            continue
        cmd = [sys.executable, "-B", str(script), "--root", str(root),
               "--host", host, "--check"]
        if committed:
            cmd.append("--committed")
        label = f"{host}: build --check" + (" --committed" if committed else "")
        if run_tool(root, cmd, label, problems, timeout=180) is not None:
            checked += 1
    return checked


def check_qualify(root, outputs, problems):
    """Both new hosts' --check-built results; a missing CLI is named, not a pass."""
    passed = skipped = 0
    notes = []
    for host in NEW_HOSTS:
        if host not in outputs:
            continue
        qualify = root / "hosts" / host / "qualify" / "qualify.py"
        if not qualify.is_file():
            problems.append(f"missing hosts/{host}/qualify/qualify.py")
            continue
        runtime = HOST_RUNTIMES[host][0]
        if shutil.which(runtime) is None:
            skipped += 1
            notes.append(
                f"NOT CHECKED: {host} --check-built skipped — {runtime} is not installed; "
                f"recheck: python3 hosts/{host}/qualify/qualify.py --check-built")
            continue
        cmd = [sys.executable, "-B", str(qualify), "--check-built",
               "--built", str(root / outputs[host])]
        if run_tool(root, cmd, f"{host}: qualify --check-built", problems,
                    timeout=180) is not None:
            passed += 1
    return passed, skipped, notes


def check_ci_wiring(root, problems):
    top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True)
    if top.returncode != 0:
        problems.append(f"{CI_FILE}: {root} is not in a git checkout, so no workflow is found")
        return
    ci = Path(top.stdout.strip()) / CI_FILE
    if not ci.is_file():
        problems.append(f"{CI_FILE}: missing CI workflow at the git root")
        return
    try:
        doc = load_yaml_module().safe_load(ci.read_text(encoding="utf-8"))
    except Exception as e:
        problems.append(f"{CI_FILE}: not valid YAML: {e}")
        return
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or CI_JOB not in jobs:
        problems.append(f"{CI_FILE}: has no job named {CI_JOB!r}")
        return
    job = jobs[CI_JOB]
    if not isinstance(job, dict):
        problems.append(f"{CI_FILE}: job is not a mapping")
        return
    if job.get("runs-on") != "ubuntu-latest":
        problems.append(
            f"{CI_FILE}: job runs-on {job.get('runs-on')!r}, expected ubuntu-latest")
    timeout = job.get("timeout-minutes")
    if not isinstance(timeout, (int, float)) or timeout > EXPECTED_JOBS_TIMEOUT:
        problems.append(
            f"{CI_FILE}: job timeout-minutes {timeout!r} exceeds the "
            f"{EXPECTED_JOBS_TIMEOUT} minute limit")
    strategy = job.get("strategy")
    if isinstance(strategy, dict) and strategy.get("matrix"):
        problems.append(f"{CI_FILE}: adds a matrix axis to the job")
    runs = []
    steps = job.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                runs.append(step["run"])
    commands = "\n".join(runs)
    if not re.search(r"check-host-parity\.py[^\n]*--committed", commands):
        problems.append(f"{CI_FILE}: no step runs scripts/check-host-parity.py --committed")
    if not re.search(r"scripts/run-tests\.sh\b", commands):
        problems.append(f"{CI_FILE}: no step runs the standard runner scripts/run-tests.sh")
    if (re.search(r"check-host-parity\.py[^\n]*--committed", commands)
            and re.search(r"build/build\.py[^\n]*--committed", commands)):
        problems.append(
            f"{CI_FILE}: duplicates the committed build check that parity --committed owns")
    runner = root / RUNNER_FILE
    if not runner.is_file():
        problems.append(f"missing {RUNNER_FILE}")
    else:
        text = runner.read_text(encoding="utf-8")
        if not re.search(r"-name\s+['\"]?check-\*\.py", text):
            problems.append(
                f"{RUNNER_FILE}: no longer auto-discovers scripts/check-*.py validators")


def check(root, committed):
    problems = []
    try:
        schema = load_host_schema(root)
    except Exception as e:
        return [str(e)], {}, []
    feature_ids, feature_problems = load_features(root)
    problems += feature_problems
    declared, decl_problems = load_declarations(root, schema)
    problems += decl_problems
    outputs = check_output_roots(root, declared, problems)
    cells, new_cells = check_feature_rows(root, declared, feature_ids, problems)
    claims = check_claim_summaries(root, declared, outputs, problems)
    skill_routes, role_routes = check_skill_and_role_routes(root, outputs, problems)
    matrix_ok = check_matrix(root, problems)
    versions_ok = check_version_mirrors(root, problems)
    budgets_ok = check_budgets(root, problems)
    built = check_built_trees(root, outputs, committed, problems)
    qualify_passed, qualify_skipped, notes = check_qualify(root, outputs, problems)
    check_ci_wiring(root, problems)
    stats = {
        "hosts": len(outputs),
        "declared": len(declared),
        "features": len(feature_ids),
        "cells": cells,
        "new_cells": new_cells,
        "claims": claims,
        "skill_routes": skill_routes,
        "role_routes": role_routes,
        "built": built,
        "committed": committed,
        "matrix": matrix_ok,
        "versions": versions_ok,
        "budgets": budgets_ok,
        "qualify_passed": qualify_passed,
        "qualify_skipped": qualify_skipped,
    }
    return problems, stats, notes


def main(argv=None):
    ap = argparse.ArgumentParser(prog="check-host-parity", description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(REPO_ROOT), help="checkout to sweep (default: this repo)")
    ap.add_argument("--committed", action="store_true",
                    help="check all built trees at HEAD with build.py --check --committed")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        problems, stats, notes = check(root, args.committed)
    except Exception as e:
        print(f"host-parity: cannot complete the sweep: {e}", file=sys.stderr)
        return 1
    qualify_note = (f"{stats.get('qualify_passed', 0)}/{len(NEW_HOSTS)} --check-built result(s)")
    if stats.get("qualify_skipped", 0):
        qualify_note += f" ({stats['qualify_skipped']} NOT CHECKED)"
    print(
        f"host-parity: {stats.get('hosts', 0)}/{len(EXPECTED_HOSTS)} host(s), "
        f"{stats.get('cells', 0)} feature cells ({stats.get('new_cells', 0)} new), "
        f"{stats.get('claims', 0)} sanitized claim summary row(s), "
        f"{stats.get('skill_routes', 0)} skill route(s), "
        f"{stats.get('role_routes', 0)} role route(s), "
        f"{stats.get('built', 0)} built tree(s) checked"
        + (" at HEAD" if args.committed else "")
        + f", {qualify_note}")
    for note in notes:
        print(f"  {note}")
    if problems:
        print(f"host-parity: {len(problems)} problem(s):")
        for p in problems:
            print(f"  FAIL {p}")
        return 1
    print(f"host-parity: 0 problem(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
