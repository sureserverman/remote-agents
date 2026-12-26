#!/usr/bin/env python3
"""Static plan-view detail for Antigravity: group rows plus stage/task/agent context.

Antigravity 1.6.4 documents no in-client panel/band contribution for plugin state, so
this is an on-demand static detail view built from the core plan-progress.py --json
model and the run state; it names the missing interactivity rather than claiming a
panel. Exit 0 with an empty view when no plan is in flight.
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
PLAN_PROGRESS = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
MISSING_UI = ("Antigravity 1.6.4 has no documented plugin panel/band contribution; "
              "this static view loses interactive navigation and live worker focus.")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def collect(cwd):
    raw = json.dumps({"cwd": cwd}).encode("utf-8")
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        r = subprocess.run([sys.executable, "-B", str(PLAN_PROGRESS), "--json"], input=raw,
                           capture_output=True, timeout=5, env=env)
        model = json.loads(r.stdout.decode("utf-8", "replace")) if r.returncode == 0 else {}
    except Exception:
        model = {}
    if not isinstance(model, dict):
        model = {}
    try:
        t = subprocess.run([sys.executable, "-B", str(PLAN_PROGRESS)], input=raw,
                           capture_output=True, timeout=5, env=env)
        lines = t.stdout.decode("utf-8", "replace").splitlines() if t.returncode == 0 else []
    except Exception:
        lines = []
    state = read_json(os.path.join(cwd, ".claude", "plan-progress.json"))
    return {"schema": "antigravity-plan-view.v1", "cwd": cwd, "model": model,
            "lines": lines, "state": state, "interactive": False, "missing": MISSING_UI}


def text_view(doc):
    groups = doc.get("model", {}).get("groups")
    lines = list(doc.get("lines") or [])
    if not lines:
        return "no plan in flight"
    state = doc.get("state") or {}
    detail = doc.get("model", {}).get("detail")
    detail = detail if isinstance(detail, dict) else {}
    lines.append("")
    lines.append(f"stage: {state.get('stage', '?')} phase: {state.get('phase', '?')}")
    task = state.get("task", "?")
    desc = state.get("task_desc", "") or ""
    lines.append(f"task: {task} {desc}".rstrip())
    lines.append("agent: not recorded in plan-state; Antigravity subagents live in its "
                 "separate subagent list (use manage_subagents)")
    for stage in detail.get("stages") if isinstance(detail.get("stages"), list) else []:
        if isinstance(stage, dict):
            lines.append(f"  stage {stage.get('number', '?')}: {stage.get('name', '')}")
    lines.append(f"interactivity: {doc.get('missing')}")
    return "\n".join(lines)
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cwd", default=os.getcwd())
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    doc = collect(args.cwd)
    if args.json:
        print(json.dumps(doc, sort_keys=True))
    else:
        print(text_view(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
