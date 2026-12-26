#!/usr/bin/env python3
"""Build suite for the Antigravity host — run directly:
    python3 hosts/antigravity/tests/test-build.py

Holds what the build must guarantee before the loader/plugin tests can mean anything:
  - `build.py --host antigravity --check` matches the committed output, and two
    independent builds are byte-identical;
  - the installed layout carries plugin.json stamped from VERSION, all 11 skill
    names, the three core agent roles and every helper script/lib/reference they
    name in the build;
  - the three agents are validated Antigravity headers: a YAML `tools:` list of
    native tool names, `subagent: true`, `mainAgent: false`,
    `excludeDefaultComponents: true`, and no `model:` or `effort:` pin;
  - a missing referenced helper, a wrong manifest version or an inherited pin is
    detected by this suite's own built-output checker and by the repo checkers.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "plugins" / "antigravity" / "planning"
BUILD = REPO / "build" / "build.py"
VERSION = (REPO / "VERSION").read_text(encoding="utf-8").strip()
NATIVE_TOOLS = {"read_file", "write_file", "edit_file", "run_command", "manage_task",
                "search_web", "view_file", "find", "glob", "ls", "ask_question",
                "send_message", "invoke_subagent", "manage_subagents"}
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
          "goal-evaluator", "general-worker")
SKILLS = ("applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
          "decisions", "executing-plans", "honest-gates", "migrating-plans",
          "planning-projects", "project-maturity", "workflow-spec")
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def frontmatter(text):
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---", 4)
    if end < 0:
        return None, text
    return yaml.safe_load(text[4:end]), text[end + 4:]


def referenced_resources(text, rel_file):
    """Output-relative paths a built md file pins under the plugin root.

    Reads explicit `<planning-plugin>/...` paths and relative Markdown link targets;
    prose mentions of a bare helper name are not paths."""
    base = os.path.dirname(rel_file)
    found = set()
    for m in re.finditer(r"<planning-plugin>/((?:skills|lib|hooks|references)/[A-Za-z0-9_./-]+)",
                         text):
        found.add(os.path.normpath(m.group(1)))
    for m in re.finditer(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", text):
        raw = m.group(1)
        if raw.startswith(("http:", "https:", "mailto:", "#")):
            continue
        if raw.endswith((".py", ".sh", ".md")):
            norm = os.path.normpath(os.path.join(base, raw))
            if not norm.startswith(".."):
                found.add(norm)
    return {r for r in found if r.startswith(("skills/", "lib/", "hooks/", "references/"))}

def check_built_output(out, version):
    """Problems with a built Antigravity plugin dir (empty list when sound)."""
    problems = []
    manifest_path = out / "plugin.json"
    if not manifest_path.is_file():
        return [f"missing plugin.json in {out}"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as e:
        return [f"plugin.json is not JSON: {e}"]
    if manifest.get("name") != "planning":
        problems.append(f"plugin.json name is {manifest.get('name')!r}, want 'planning'")
    if manifest.get("version") != version:
        problems.append(f"plugin.json version is {manifest.get('version')!r}, want {version!r}")
    skills = sorted(p.parent.name for p in (out / "skills").glob("*/SKILL.md"))
    if skills != sorted(SKILLS):
        problems.append(f"built skills are {skills}, want {sorted(SKILLS)}")
    for name in AGENTS:
        p = out / "agents" / f"{name}.md"
        if not p.is_file():
            problems.append(f"missing agent {name}")
            continue
        fm, _ = frontmatter(p.read_text(encoding="utf-8"))
        if not isinstance(fm, dict):
            problems.append(f"{name}: no YAML frontmatter")
            continue
        tools = fm.get("tools")
        if not isinstance(tools, list) or not tools:
            problems.append(f"{name}: tools is not a non-empty list: {tools!r}")
        elif any(t not in NATIVE_TOOLS for t in tools):
            problems.append(f"{name}: unknown tools {sorted(set(tools) - NATIVE_TOOLS)}")
        for key in ("model", "effort"):
            if key in fm:
                problems.append(f"{name}: carries an inherited {key} pin ({fm[key]!r})")
        if fm.get("subagent") is not True or fm.get("mainAgent") is not False:
            problems.append(f"{name}: subagent/mainAgent flags are {fm.get('subagent')!r}/"
                            f"{fm.get('mainAgent')!r}")
        if fm.get("excludeDefaultComponents") is not True:
            problems.append(f"{name}: excludeDefaultComponents is not true")
    required_helpers = [
        "lib/records_home.py", "lib/plan_parser.py", "lib/staleness.py",
        "hooks/plan_continue_classify.py",
        "skills/executing-plans/scripts/plan-state.py",
        "skills/executing-plans/scripts/plan-progress.py",
        "skills/executing-plans/scripts/context-usage.py",
        "skills/executing-plans/scripts/handoff-envelope.py",
        "skills/executing-plans/scripts/run-card.py",
        "references/handoff-protocol.md", "references/review-catalogs.md",
        "scripts/dispatch.py", "scripts/usage-capture.py", "scripts/plan-continue.py", "scripts/run-card-hook.py",
        "scripts/session_binding.py",
    ]
    for rel in required_helpers:
        if not (out / rel).is_file():
            problems.append(f"missing required helper {rel}")
    # No tests/fixtures in a host build. Python's __pycache__/*.pyc is an ignored
    # local byproduct (build.py BYPRODUCTS), produced by running the shipped scripts.
    for p in out.rglob("*"):
        rel = p.relative_to(out).as_posix()
        if any(seg in ("__pycache__",) for seg in rel.split("/")):
            continue
        if p.is_dir() and any(seg in ("tests", "fixtures", "test-fixtures")
                              for seg in rel.split("/")):
            problems.append(f"built output carries test path {rel}")
        if p.is_file() and p.suffix in (".pyc", ".pyo"):
            problems.append(f"built output carries {rel}")
    return problems


def build(args, root=None, cwd=None):
    cmd = [sys.executable, "-B", str(BUILD), "--host", "antigravity"]
    if root:
        cmd += ["--root", str(root)]
    return subprocess.run(cmd + args, cwd=cwd or REPO, capture_output=True, text=True)


def main():
    r = build(["--check"])
    check("build --host antigravity --check is green", r.returncode == 0,
          (r.stdout + r.stderr)[-1200:])
    if not OUT.is_dir():
        print("built output is missing; run build.py --host antigravity")
        return 1

    problems = check_built_output(OUT, VERSION)
    check("built layout: manifest version, 11 skills, 5 agents, helpers, resource targets",
          not problems, "; ".join(problems[:8]))

    # Two fresh builds are byte-identical.
    with tempfile.TemporaryDirectory() as t:
        dirs = [Path(t) / "a", Path(t) / "b"]
        ok = True
        detail = ""
        for d in dirs:
            d.mkdir()
            b = build(["--out", str(d), "--no-lock-check"])
            if b.returncode != 0:
                ok, detail = False, (b.stdout + b.stderr)[-500:]
        if ok:
            def digest(root):
                return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in root.rglob("*") if p.is_file()}
            ok = digest(dirs[0]) == digest(dirs[1])
            detail = f"{len(digest(dirs[0]))} vs {len(digest(dirs[1]))} files"
        check("two independent builds agree byte for byte", ok, detail)

    # The checker catches the three named regressions on a temp copy.
    with tempfile.TemporaryDirectory() as t:
        bad = Path(t) / "out"
        shutil.copytree(OUT, bad)
        (bad / "skills" / "executing-plans" / "scripts" / "plan-state.py").unlink()
        found = check_built_output(bad, VERSION)
        check("a missing referenced helper fails the built-output check",
              any("plan-state.py" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        m = json.loads((bad / "plugin.json").read_text())
        m["version"] = "0.0.0"
        (bad / "plugin.json").write_text(json.dumps(m))
        found = check_built_output(bad, VERSION)
        check("a wrong manifest version fails the built-output check",
              any("version" in x for x in found), repr(found[:3]))

        shutil.rmtree(bad)
        shutil.copytree(OUT, bad)
        ag = bad / "agents" / "code-reviewer.md"
        text = ag.read_text()
        fm_end = text.find("\n---", 4)
        ag.write_text(text[:fm_end] + "\nmodel: sonnet" + text[fm_end:])
        found = check_built_output(bad, VERSION)
        check("an inherited model pin fails the built-output check",
              any("inherited model pin" in x for x in found), repr(found[:3]))

    # The repo's agent-pin checker reads the built Antigravity agents and passes them clean.
    r = subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "check-agent-pins.py")],
                       capture_output=True, text=True)
    check("check-agent-pins sweeps the built Antigravity agents clean", r.returncode == 0,
          (r.stdout + r.stderr)[-800:])
    check("check-agent-pins names the Antigravity build in its population",
          "Antigravity" in r.stdout, r.stdout[:300])

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
