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
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
PLAN_PROGRESS = PLUGIN / "skills" / "executing-plans" / "scripts" / "plan-progress.py"
MISSING_UI = ("Antigravity 1.6.4 has no documented plugin panel/band contribution; "
              "this static view loses interactive navigation and live worker focus.")


ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def safe_text(value, limit=200):
    if not isinstance(value, str):
        return ""
    text = ANSI.sub("", value)
    text = CONTROL.sub(" ", text)
    return " ".join(text.split())[:limit]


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
    return {"schema": "antigravity-plan-view.v1", "cwd": cwd, "model": model,
            "lines": lines, "interactive": False, "missing": MISSING_UI}


def text_view(doc):
    model = doc.get("model") or {}
    groups = model.get("groups") if isinstance(model.get("groups"), list) else []
    lines = list(doc.get("lines") or [])
    if not lines or not groups:
        return "no plan in flight"
    pinned = next((g for g in groups if isinstance(g, dict) and g.get("role") == "pinned"),
                  groups[0] if isinstance(groups[0], dict) else {})
    detail = model.get("detail") if isinstance(model.get("detail"), dict) else {}
    lines.append("")
    lines.append(f"stage: {safe_text(str(pinned.get('stage', '?')))} "
                 f"phase: {safe_text(str(pinned.get('phase', '?')))}")
    task = safe_text(str(pinned.get("task", "?")))
    title = ""
    for stage in detail.get("stages") if isinstance(detail.get("stages"), list) else []:
        if isinstance(stage, dict):
            for row in stage.get("tasks") if isinstance(stage.get("tasks"), list) else []:
                if isinstance(row, dict) and str(row.get("id")) == task:
                    title = safe_text(str(row.get("title", "")))
    lines.append(f"task: {task} {title}".rstrip())
    lines.append("agent: not recorded in plan-state; Antigravity subagents live in its "
                 "separate subagent list (use manage_subagents)")
    for stage in detail.get("stages") if isinstance(detail.get("stages"), list) else []:
        if not isinstance(stage, dict):
            continue
        lines.append(f"  stage {safe_text(str(stage.get('number', '?')))}: "
                     f"{safe_text(str(stage.get('name', '')))}")
        for row in stage.get("tasks") if isinstance(stage.get("tasks"), list) else []:
            if isinstance(row, dict):
                lines.append(f"    task {safe_text(str(row.get('id', '?')))} "
                             f"[{safe_text(str(row.get('status', '?')))}] "
                             f"{safe_text(str(row.get('title', '')))}".rstrip())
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
