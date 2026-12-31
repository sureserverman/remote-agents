#!/usr/bin/env python3
"""plan-migrate.py — read, snapshot and verify a plan written for an earlier version of
the planning plugin. The migrating-plans skill does the rewriting; this script decides
nothing by judgment and writes nothing but snapshots.

    plan-migrate.py inspect [--json] [--repo R] <plan>
    plan-migrate.py gaps
    plan-migrate.py snapshot <plan>
    plan-migrate.py verify <plan> --before <snapshot>
    plan-migrate.py verify <plan> --regenerated

inspect reads one plan, or a master and every sub-plan its register links, and reports
per file: its kind, how far it got, the action it needs, each task's done-state with the
evidence for it, and the gap IDs it carries against the current format.

  State     completed | abandoned | done-no-closeout | partial | not-started | unknown
  Action    skip | in-place | regenerate | ask | refuse

A task's done-state comes from, in order: its `- **Status:**` field (evidence `status`);
its own checkbox bullets, all ticked `done`, some `partial`, none `open` (evidence
`checkbox`); with --repo, a commit dated on or after the plan's date whose subject names
`Task N.M` (evidence `commit <sha>`). Nothing else: a task with none of them is `unknown`,
and its plan's action is `ask`, because ticking work nothing shows was done would let a
migrated plan claim it.

Gaps are read only from the plan's open part: its header sections, a Preflight that has
not run, and every stage not finished (a stage is finished when all its tasks are done and
every gate box is ticked). A finished stage is history: its old gate checks ran and passed,
and a migration keeps them as they are. Each gap ID names one format change since before
1.0 (`gaps` lists them; references/format-generations.md says which version made each).
The validators' failures over the open part pass through as `V-<CLASS>`:
validate-gate-checks.py and
validate-dispatch.py --cutover 0000-01-01, so an old plan is held to today's rules.

snapshot copies a plan to .pre-migrate/<name>.orig before any write; verify checks a
rewritten plan against that copy (done work kept, nothing claimed without the owner's
quoted answer) and against today's format. See EXIT_CODES for the exit statuses.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_LIB = Path(__file__).resolve().parents[3] / "lib"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, _LIB / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pp = _load("staged_planning_plan_parser", "plan_parser.py")
co = _load("closeout_state", "../skills/executing-plans/scripts/closeout_state.py")

# The sibling skills whose checks the open part is held to. They ship beside this skill
# in every build, as lib/ does.
_SKILLS = Path(__file__).resolve().parents[2]
VALIDATE_GATES = _SKILLS / "planning-projects" / "scripts" / "validate-gate-checks.py"
VALIDATE_DISPATCH = _SKILLS / "planning-projects" / "scripts" / "validate-dispatch.py"
OWNER_DECISION = _SKILLS / "executing-plans" / "scripts" / "owner-decision.py"
PLAN_STATE = _SKILLS / "executing-plans" / "scripts" / "plan-state.py"
CHECK_REGISTER = _SKILLS / "executing-plans" / "scripts" / "check-master-register.py"

# The gap catalog, in the order a report lists it. references/format-generations.md
# carries the same IDs with the version that made each rule; a test keeps them in step.
GAPS = {
    "G-STATUS": "an open task has no `- **Status:** [ ]` field (before 1.0)",
    "G-PARALLEL": "an open task says `Parallel:`, renamed `Dispatch:` (before 1.0)",
    "G-OUTCOMES": "no open stage carries `**Outcomes:**` (before 1.0)",
    "G-OWNER-MISSING": "no `## Owner decisions` section (1.1.0)",
    "G-OWNER-FORM": "`owner-decision.py check` refuses the section (1.1.1)",
    "G-RULES": "fewer than the three `Rule <kind>` entries (wrong-check, unshown-outcome, person-check)",
    "G-GATE-HEADING": "an open stage's gate is not a `### Stage N Gate` heading (1.2.0)",
    "G-GOAL": "the final gate has no `(goal)` check, or every gate has one (2.3.0)",
    "G-ROUTING": "the open part cites the retired `dispatching-parallel-agents` path (2.0.0)",
    "G-PROBE": "a Preflight dispatch probe line, removed in 3.0.0",
    "G-REGISTER-SUITE": "an open register `**Gate:**` runs the full suite (2.5.0)",
    "G-REVIEW-SCOPE": "a Preflight still to run declares no review scope (before 1.0)",
    "G-DRY-RUN": "a plan to regenerate has no `**Dry run**` record (2.4.0)",
}
OWNER_HEADING = re.compile(r"^##\s+Owner decisions\b", re.M)
FIELD = re.compile(r"^\s*-\s*\*\*([A-Za-z][\w -]*?):\*\*")
GATE_LABEL = re.compile(r"^\*\*Gate:\*\*")
PROBE = re.compile(r"dispatch probe", re.I)
BOX = re.compile(r"^\s*- \[[ xX~]\] ")
REVIEW_SCOPE = re.compile(r"review[- ]scope", re.I)
ROUTING = "dispatching-parallel-agents"
# A register gate check that runs the whole suite: named in words, or a runner with no
# target. A heuristic, and the reference says so: a check this misses is left for the
# owner's reading of the rewritten register.
FULL_SUITE = re.compile(
    r"full (?:test )?suite|full test pass|plan-scope|scripts/run-tests\.sh"
    r"|\bnpm test\b|\bcargo test\b(?!\s+-p)|\bgradlew\s+(?:clean\s+)?test\b"
    r"|`pytest`|`make test`", re.I)

DATE_LINE = re.compile(r"^Date:\s*(\d{4}-\d{2}-\d{2})", re.M)
HEADING = re.compile(r"^#{2,3}\s")
# Task headings of older dialects that TASK_RE does not read (`#### Task 0.1:`,
# `### Task 1:`, `### Task 1.1 —`). Only named in the refusal, never parsed.
OTHER_TASK = re.compile(r"^#{2,4}\s+Task\s+\S.*$", re.M)
# Inside a task block only a gate-worded marker opens the stage's gate (`**Stage gate:**`
# after the last task, as old plans wrote it); a task's own `**Acceptance criteria:**` or
# `**Verification:**` boxes stay the task's.
TASK_GATE_BOLD = re.compile(r"^\s*\*\*\s*(?:stage\s+(?:\d+\s+)?)?gate\b", re.I)
# A commit subject that does not record the task as done: a revert, work in progress, or
# the red half of a red-green pair.
NOT_DONE_SUBJECT = re.compile(r"\b(?:revert|wip|red)\b", re.I)
# A line citing the retired path to say it is gone is history, not a route to rewrite.
RETIRED_WORDS = re.compile(r"retir|remov|delet|drop|fold|replac|no longer|gone", re.I)


def die(msg):
    """Exit 2 with `msg`: the documented status for a plan or repo that cannot be read."""
    print(msg, file=sys.stderr)
    sys.exit(2)


class NotAPlan(Exception):
    def __init__(self, path, why=""):
        super().__init__(f"{path}{why}")


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        die(f"plan-migrate: cannot read {path}: {e.strerror}")


def plan_date(text, path):
    m = DATE_LINE.search(text)
    if m:
        return m.group(1)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", Path(path).name)
    return m.group(1) if m else None


def structure(text):
    """The plan's stages, tasks and gates, by line (0-based), outside code fences.

    A task's block runs from its heading to the next `##`/`###` heading. Inside it, a
    bold gate marker (`**Stage gate:**`) opens the stage's gate, as old plans wrote it.
    """
    lines = text.splitlines()
    stages, tasks, preflight, register = [], [], [], []
    stage = task = entry = None
    pf_range = None
    region = None          # None | "task" | "gate" | "preflight" | "entry" | "other"
    live = pp.live_lines(text, comments=False)

    def close_stage(i):
        if stage is not None and stage["end"] is None:
            stage["end"] = i

    last_task = None
    for i, line in enumerate(lines):
        if task is not last_task:           # the previous line ended a task's block
            if last_task is not None and last_task.get("end") is None:
                last_task["end"] = i - 1
            last_task = task
        if line.strip() and not live[i]:    # in a code fence
            continue
        sh = pp.STAGEHDR_RE.match(line)
        gh = pp.GATEHDR_RE.match(line)
        th = pp.TASK_RE.match(line)
        eh = pp.SUBPLAN_RE.match(line)
        if pf_range is not None and pf_range[1] is None and line.startswith("## "):
            pf_range[1] = i
        if eh:
            if entry is not None:
                entry["end"] = i
            entry = {"n": int(eh.group(1)), "line": i, "status": None, "plan": None,
                     "gate": [], "end": None}
            register.append(entry)
            region, task = "entry", None
            continue
        if entry is not None and HEADING.match(line):
            entry["end"] = i
            entry = None
        # An h2 `## Stage N Gate …` (a gate, or a report written after it) or a repeated
        # stage number is not a new stage.
        h2_gate = bool(sh) and line[sh.end():].strip().lower().startswith("gate")
        if sh and (h2_gate or any(x["n"] == int(sh.group(1)) for x in stages)):
            target = next((x for x in stages if x["n"] == int(sh.group(1))), None)
            task = None
            if target is not None and target is stage:
                if h2_gate and stage["gate_form"] is None:
                    stage["gate_form"], region = "h2", "gate"
                else:
                    region = "other"        # a report under the stage: part of its range
            else:
                close_stage(i)              # a report placed elsewhere belongs to no stage
                stage, region = None, "other"
            continue
        if sh:
            close_stage(i)
            stage = {"n": int(sh.group(1)), "line": i, "end": None, "tasks": [], "gate": [],
                     "gate_form": None, "outcomes": False}
            stages.append(stage)
            region, task = "stage", None
            continue
        if gh:
            n = int(gh.group(1))
            if stage is None or stage["n"] != n:
                stage = next((s for s in stages if s["n"] == n), stage)
            if stage is not None:
                stage["gate_form"] = "heading"
            region, task = "gate", None
            continue
        if th:
            task = {"id": th.group(1), "title": th.group(2).strip(), "line": i,
                    "stage": stage["n"] if stage else None, "status": None, "bullets": [],
                    "fields": []}
            tasks.append(task)
            if stage is not None:
                stage["tasks"].append(task)
            region = "task"
            continue
        if HEADING.match(line) and region == "preflight" and not line.startswith("## "):
            continue                        # a `### Dry run` subsection is still Preflight
        if HEADING.match(line):
            if pp.PREFLIGHT_RE.match(line):
                region = "preflight"
                pf_range = [i, None]
            elif line.startswith("## "):
                close_stage(i)
                stage, region = None, "other"
            else:
                region = "other"
            task = None
            continue
        if region == "entry" and entry is not None:
            sm = pp.STATUS_RE.match(line)
            if sm and entry["status"] is None:
                entry["status"] = pp.status_state(sm.group(1))
            lm = pp.SUBPLAN_LINK_RE.match(line)
            if lm and entry["plan"] is None:
                entry["plan"] = pp.link_target(lm.group(1))
            if GATE_LABEL.match(line):
                entry["in_gate"] = True
            gm = pp.GATE_ITEM_RE.match(line)
            if gm and entry.get("in_gate"):
                entry["gate"].append({"line": i, "state": pp.gate_item_state(gm.group(1)),
                                      "text": line.strip()})
            continue
        if stage is not None and pp.GATE_BOLD.match(line) and (
                region != "task" or TASK_GATE_BOLD.match(line)):
            stage["gate_form"] = stage["gate_form"] or "bold"
            region, task = "gate", None
            continue
        if stage is not None and line.startswith("**Outcomes:**"):
            stage["outcomes"] = True
        if region == "task" and task is not None:
            fm = FIELD.match(line)
            if fm:
                task["fields"].append(fm.group(1))
            sm = pp.STATUS_RE.match(line)
            if sm and task["status"] is None:
                task["status"] = sm.group(1)
                continue
            if pp.CHECKED.match(line):
                task["bullets"].append(True)
            elif pp.UNCHECKED.match(line):
                task["bullets"].append(False)
        elif region == "gate" and stage is not None:
            gm = pp.GATE_ITEM_RE.match(line)
            if gm:
                stage["gate"].append({"line": i, "state": pp.gate_item_state(gm.group(1)),
                                      "text": line.strip()})
        elif region == "preflight":
            gm = pp.GATE_ITEM_RE.match(line)
            if gm:
                preflight.append({"line": i, "state": pp.gate_item_state(gm.group(1)),
                                  "text": line.strip()})
    if last_task is not None and last_task.get("end") is None:
        last_task["end"] = len(lines) - 1 if task is not last_task else len(lines)
    if task is not None and task.get("end") is None:
        task["end"] = len(lines)            # the file ends on a task heading
    close_stage(len(lines))
    if entry is not None:
        entry["end"] = len(lines)
    if pf_range is not None and pf_range[1] is None:
        pf_range[1] = stages[0]["line"] if stages else len(lines)
    return {"lines": lines, "stages": stages, "tasks": tasks, "preflight": preflight,
            "preflight_range": tuple(pf_range) if pf_range else None, "register": register}


def commits_since(repo, date):
    """(short sha, subject) of every commit dated on or after `date`, newest first."""
    if not repo or not date:
        return []
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD"],
                          capture_output=True, text=True)
    if head.returncode != 0:
        inside = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-dir"],
                                capture_output=True, text=True)
        if inside.returncode == 0:
            return []                   # a repository with no commit yet: no evidence
        die(f"plan-migrate: --repo {repo}: not a git repository")
    r = subprocess.run(["git", "-C", str(repo), "log", f"--since={date}T00:00:00",
                        "--format=%h%x09%s"], capture_output=True, text=True)
    if r.returncode != 0:
        die(f"plan-migrate: --repo {repo}: {r.stderr.strip() or 'git log failed'}")
    return [tuple(l.split("\t", 1)) for l in r.stdout.splitlines() if "\t" in l]


def task_state(task, commits):
    """(state, evidence) for one task — see the module docstring for the order."""
    if task["status"] is not None:
        return pp.status_state(task["status"]), "status"
    if task["bullets"] and any(task["bullets"]):
        return ("done" if all(task["bullets"]) else "partial"), "checkbox"
    named = re.compile(r"\bTask\s+" + re.escape(task["id"]) + r"(?![\d.]*\d)")
    for sha, subject in reversed(commits):       # the first commit naming it
        if named.search(subject) and not NOT_DONE_SUBJECT.search(subject):
            return "done", f"commit {sha}"
    if task["bullets"]:
        return "open", "checkbox"
    return "unknown", "none"


def stage_done(stage, task_states):
    """Finished: every task done and every gate box ticked, with at least one of either."""
    if not stage["tasks"] and not stage["gate"]:
        return False
    return (all(task_states.get(t["id"]) == "done" for t in stage["tasks"])
            and all(g["state"] == "done" for g in stage["gate"]))


def preflight_in_scope(s, state):
    """A Preflight still to run: some box unticked, or none written in a plan not started."""
    if s["preflight_range"] is None:
        return state not in ("partial", "done-no-closeout")
    return not s["preflight"] or any(p["state"] != "done" for p in s["preflight"])


def open_part(s, task_states, keep_preflight):
    """(text, open stages): the header sections and every unfinished stage, in order."""
    lines = s["lines"]
    first = s["stages"][0]["line"] if s["stages"] else len(lines)
    head = list(range(first))
    if not keep_preflight and s["preflight_range"]:
        a, b = s["preflight_range"]
        head = [i for i in head                         # its boxes go, the rest stays
                if not (a < i < b and pp.GATE_ITEM_RE.match(lines[i]))]
    opened = [st for st in s["stages"] if not stage_done(st, task_states)]
    # A done task inside an open stage is history too: the migration may not edit it
    # (verify's DONE-EDITED), so only its heading and Status line are read for gaps.
    history = set()
    for st in opened:
        for t in st["tasks"]:
            if task_states.get(t["id"]) == "done":
                history.update(i for i in range(t["line"] + 1, t["end"])
                               if not pp.STATUS_RE.match(lines[i]))
    for st in opened:              # a passed gate check is history as well
        history.update(g["line"] for g in st["gate"] if g["state"] == "done")
    keep = head + [i for st in opened for i in range(st["line"], st["end"]) if i not in history]
    return "\n".join(lines[i] for i in keep) + "\n", opened


def _run(*cmd):
    r = subprocess.run([sys.executable, *map(str, cmd)], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


CRASH = "Traceback (most recent call last)"


def unmatched_checks(out):
    """The gate-check texts (cut at 96 characters) validate-gate-checks.py lists as
    selector-unmatched."""
    m = re.search(r"selector-unmatched check\(s\)[^\n]*\n((?:  [^\n]*\n(?:      [^\n]*\n)?)*)", out)
    if not m:
        return []
    return [l.split(": ", 1)[1] for l in m.group(1).splitlines()
            if l.startswith("  ") and not l.startswith("      ") and ": " in l]


def validator_gaps(text, path, s, open_entries):
    """(V- classes, dry-run missing) over a copy of the open part, in a scratch folder.

    The copy keeps the plan's file name (both validators read the kind and date from it);
    a master's sub-plans are linked in beside it, so its register still resolves, and only
    the failures validate-dispatch.py names against the master itself are kept (each
    sub-plan has its own row). A selector is matched against the whole plan: the task
    that builds it may sit in a finished stage, which the copy leaves out.
    """
    out = set()
    with tempfile.TemporaryDirectory(prefix="plan-migrate-") as tmp:
        copy = Path(tmp) / Path(path).name
        copy.write_text(text, encoding="utf-8")
        for e in open_entries:
            target = (Path(path).parent / e["plan"]) if e["plan"] else None
            if target and target.is_file() and "/" not in e["plan"].lstrip("./"):
                link = Path(tmp) / Path(e["plan"]).name
                if not link.exists():
                    os.symlink(target.resolve(), link)
        rc, gate_out = _run(VALIDATE_GATES, "--authoring", copy)
        if CRASH in gate_out:
            out.add("V-VALIDATOR-ERROR")
        if "instance-shaped check(s)" in gate_out:
            out.add("V-INSTANCE-SHAPED")
        if "selector-unmatched check(s)" in gate_out:
            _, whole = _run(VALIDATE_GATES, path)
            if any(c in text for c in unmatched_checks(whole)):
                out.add("V-SELECTOR-UNMATCHED")
        if "task-test-unscoped field(s)" in gate_out:
            out.add("V-TASK-TEST-UNSCOPED")
        if "found 0 gate checks" in gate_out:
            out.add("V-NO-GATE-CHECKS")
        _, disp_out = _run(VALIDATE_DISPATCH, "--cutover", "0000-01-01", copy)
        if CRASH in disp_out:
            out.add("V-VALIDATOR-ERROR")
        own = re.escape(copy.name)
        for m in re.finditer(rf"^FAIL: {own}: ([A-Z][A-Z-]*[A-Z]):", disp_out, re.M):
            out.add("V-" + m.group(1))
    return out, "DRY-RUN-MISSING" in gate_out


def owner_gaps(path):
    """Gap IDs from `owner-decision.py check` on the plan itself (it reads a master's
    section for its sub-plans, so it runs where the plan sits; it only reads)."""
    _, text = _run(OWNER_DECISION, "check", path)
    if CRASH in text:
        return {"V-VALIDATOR-ERROR"}
    name = re.escape(Path(path).name)
    problems = re.findall(rf"^{name}:\d+: (.*)$", text, re.M)
    if any("no `## Owner decisions` section" in p for p in problems):
        return {"G-OWNER-MISSING"}
    if problems:
        return {"G-OWNER-FORM"}
    if re.search(r"^note: no entry for Rule ", text, re.M):
        return {"G-RULES"}
    return set()


def has_goal(items):
    return any("(goal)" in g["text"] for g in items)


def gap_ids(path, text, s, kind, state, action, task_states):
    """The gap IDs of the plan's open part, catalog order first, then V- classes."""
    pf_scope = preflight_in_scope(s, state)
    scope_text, opened = open_part(s, task_states, pf_scope)
    open_entries = [e for e in s["register"] if e["status"] != "done"]
    found = set(owner_gaps(path))
    if kind == "master":
        for e in open_entries:
            if e["gate"] and not has_goal(e["gate"]):
                found.add("G-GOAL")
            if any(FULL_SUITE.search(g["text"]) for g in e["gate"]):
                found.add("G-REGISTER-SUITE")
    else:
        open_ids = {t["id"] for st in opened for t in st["tasks"]}
        open_tasks = [t for t in s["tasks"] if t["id"] in open_ids]
        if any(t["status"] is None for t in open_tasks):
            found.add("G-STATUS")
        if any("Parallel" in t["fields"] for t in open_tasks if task_states.get(t["id"]) != "done"):
            found.add("G-PARALLEL")
        if opened and not any(st["outcomes"] for st in opened):
            found.add("G-OUTCOMES")
        if any(st["gate_form"] != "heading" for st in opened):
            found.add("G-GATE-HEADING")
        gated = [st for st in s["stages"] if st["gate"]]
        last = s["stages"][-1] if s["stages"] else None
        if last is not None and last in opened and (
                not has_goal(last["gate"]) or (len(gated) >= 2 and all(has_goal(st["gate"]) for st in gated))):
            found.add("G-GOAL")
        if kind != "light" and pf_scope:
            pf_lines = s["lines"][slice(*s["preflight_range"])] if s["preflight_range"] else []
            if any(BOX.match(l) and PROBE.search(l) for l in pf_lines):
                found.add("G-PROBE")
            if not any(REVIEW_SCOPE.search(l) for l in pf_lines):
                found.add("G-REVIEW-SCOPE")
    if kind == "master":
        scope_text = _master_open_text(s, open_entries)
    if any(ROUTING in l and not RETIRED_WORDS.search(l) for l in scope_text.splitlines()):
        found.add("G-ROUTING")
    v, dry_missing = validator_gaps(scope_text, path, s, open_entries)
    if dry_missing and action == "regenerate":
        found.add("G-DRY-RUN")
    if "G-GATE-HEADING" in found or any(st["gate"] for st in opened):
        v.discard("V-NO-GATE-CHECKS")
    v |= {g for g in found if g.startswith("V-")}
    return [g for g in GAPS if g in found] + sorted(v)


def _master_open_text(s, open_entries):
    """A master with only its open register entries: a finished entry's gate is history."""
    lines = s["lines"]
    drop = set()
    for e in s["register"]:
        if e not in open_entries:
            drop.update(range(e["line"], e["end"]))
    return "\n".join(l for i, l in enumerate(lines) if i not in drop) + "\n"


def kind_of(text, path):
    if pp.is_master_plan(text, path):
        return "master"
    if pp.is_light_plan(text, path):
        return "light"
    if pp.MASTER_BACKLINK_RE.search(text):
        return "sub-plan"
    return "standard"


def run_of(repo, paths):
    """The run in `repo`'s .claude/plan-progress.json, when it names one of `paths`.

    {} when there is none, it names another plan, or it is finished. A state without
    `schema_version` is the legacy file, which plan-state.py migrate turns into an owned
    run (execution-state-contract.md); a current one still running refuses migration,
    since the plan is being worked from.
    """
    if not repo:
        return {}
    f = Path(repo) / ".claude" / "plan-progress.json"
    if not f.is_file():
        return {}
    try:
        state = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "unreadable", "file": str(f)}
    if not isinstance(state, dict):
        return {"state": "unreadable", "file": str(f)}
    named = Path(str(state.get("plan") or "")).name
    if not named or named not in {Path(p).name for p in paths}:
        return {}
    if "schema_version" not in state:
        return {"state": "legacy", "plan": named, "command": legacy_command(state, repo)}
    if state.get("disposition") == "complete" or state.get("terminal"):
        return {}
    blocker = state.get("blocker")
    if isinstance(blocker, dict) and blocker.get("cancelled") is True:
        # The owner stopped it (plan-state.py set-blocker, cancelled): it resumes only on a
        # fresh `authorize`, so it no longer works from the plan.
        return {"state": "stopped", "plan": named, "run_id": state.get("run_id")}
    return {"state": "in-flight", "plan": named, "run_id": state.get("run_id"),
            "disposition": state.get("disposition")}


def legacy_command(state, repo):
    """The plan-state.py migrate call for a legacy run state, with the fields its contract
    asks of this file (execution-state-contract.md, `migrate`). Every `<...>` comes from the
    legacy file or the owner; none is invented. A positive legacy fix round needs its gate
    and verification evidence, which only the owner's records can give."""
    payload = {"source": "<the owner request, quoted>", "scope": "plan"}
    if "remediation_round" not in state:
        payload["legacy_evidence"] = {"source": "<the owner's words: no fix round ran>",
                                      "completed": 0, "disposition": "completed"}
    elif state.get("remediation_round"):
        payload["legacy_evidence"] = {"source": "<the owner's words>",
                                      "disposition": "<active or completed>",
                                      "gate": "<the round's gate>",
                                      "verification": "<its original verification, when completed>"}
    if state.get("phase") in ("blocked", "handoff"):
        payload["legacy_blocker"] = {
            "disposition": "handoff" if state["phase"] == "handoff"
            else "<waiting_external or awaiting_owner_decision>",
            "prevented_operation": "<from the legacy file>", "evidence": "<from the legacy file>",
            "dependency": "<from the legacy file>", "remaining_work": ["<from the legacy file>"]}
        if state["phase"] == "handoff":
            payload["legacy_blocker"]["reason"] = "<the original handoff reason>"
    return (f"echo '{json.dumps(payload)}' | python3 {PLAN_STATE} migrate --repo {repo} "
            "--expected-revision 0 --operation-id <a new id>")


def inspect_master(path, text, s, repo):
    """The master's own row, with one row per register entry."""
    subs, files = [], [path]
    for e in s["register"]:
        target = (path.parent / e["plan"]) if e["plan"] else None
        if target is None or not target.is_file():
            subs.append({"entry": e["n"], "missing": e["plan"] or "(no **Plan:** link)",
                         "state": None, "action": "refuse"})
            continue
        files.append(target)
        try:
            row = inspect_plan(target, repo, _sub=True)
        except NotAPlan:
            row = {"path": str(target), "state": None, "action": "refuse",
                   "missing": f"{e['plan']} (not a plan structure)"}
        row["entry"] = e["n"]
        subs.append(row)
    acts = {r["action"] for r in subs}
    sts = {r["state"] for r in subs}
    abandoned = co.stands("abandoned", text)
    if co.stands("completed", text):
        state, action = "completed", "skip"
    elif abandoned:
        state, action = "abandoned", "skip"
    elif "refuse" in acts:
        state, action = "unknown" if "unknown" in sts else "partial", "refuse"
    elif "ask" in acts:
        state, action = "unknown", "ask"
    elif subs and acts == {"skip"}:
        state, action = "done-no-closeout", "skip"
    elif sts & {"partial", "completed", "done-no-closeout"}:
        state, action = "partial", "in-place"
    else:
        state, action = "not-started", "regenerate"
    return state, action, subs, files


def inspect_plan(path, repo=None, _sub=False):
    path = Path(path)
    if pp.is_not_a_plan(path):
        raise NotAPlan(path)
    text = read(path)
    s = structure(text)
    if not s["tasks"] and not any(pp.SUBPLAN_RE.match(l) for l in s["lines"]):
        other = OTHER_TASK.search(text)
        raise NotAPlan(path, f" — its task headings are in a form this reader does not parse "
                             f"(\"{other.group(0).strip()}\"); rewrite it through planning-projects"
                       if other else "")
    date = plan_date(text, path)
    commits = commits_since(repo, date)
    tasks = []
    for t in s["tasks"]:
        st, ev = task_state(t, commits)
        tasks.append({"id": t["id"], "title": t["title"], "stage": t["stage"],
                      "state": st, "evidence": ev})
    gates_open = any(g["state"] != "done" for st in s["stages"] for g in st["gate"])
    abandoned = co.stands("abandoned", text)
    states = {t["state"] for t in tasks}
    kind = kind_of(text, path)
    subs, files = None, [path]
    if kind == "master" and not _sub:
        state, action, subs, files = inspect_master(path, text, s, repo)
    elif co.stands("completed", text):
        state, action = "completed", "skip"
    elif abandoned:
        state, action = "abandoned", "skip"
    elif tasks and states == {"done"} and not gates_open:
        state, action = "done-no-closeout", "skip"
    elif "unknown" in states:
        state, action = "unknown", "ask"
    elif any(t["evidence"].startswith("commit ") for t in tasks):
        # A commit subject names a task number, not a plan: the owner confirms before
        # a migration ticks work on that evidence alone.
        state = ("done-no-closeout" if states == {"done"} and not gates_open
                 else "partial" if states & {"done", "partial"} else "not-started")
        action = "ask"
    elif states & {"done", "partial"}:
        state, action = "partial", "in-place"
    else:
        state, action = "not-started", "regenerate"
    task_states = {t["id"]: t["state"] for t in tasks}
    run = {} if _sub else run_of(repo, files) if repo else {"state": "not-checked"}
    if run.get("state") in ("in-flight", "unreadable", "legacy") and action != "skip":
        action = "refuse"
    gaps = [] if action == "skip" else gap_ids(path, text, s, kind, state, action, task_states)
    doc = {
        "path": str(path),
        "kind": kind,
        "format": "status" if any(t["status"] is not None for t in s["tasks"]) else "legacy",
        "date": date,
        "state": state,
        "action": action,
        "tasks": tasks,
        "unknown_stages": sorted({t["stage"] for t in tasks
                                  if t["state"] == "unknown" and t["stage"] is not None}),
        "confirm_stages": sorted({t["stage"] for t in tasks
                                  if t["evidence"].startswith("commit ") and t["stage"] is not None}),
        "gaps": gaps,
    }
    if kind == "master":
        doc["format"] = "status" if any(e["status"] for e in s["register"]) else "legacy"
    if subs is not None:
        doc["subplans"] = subs
        named = run.get("plan") if run.get("state") in ("in-flight", "legacy") else None
        for row in subs:
            if named and row.get("path") and Path(row["path"]).name == named:
                row["action"] = "refuse"
    if run:
        doc["run"] = run
    elif repo and not _sub:
        doc["run_checked"] = str(repo)
    return doc


def render(doc, out):
    if doc.get("missing"):
        out.write(f"Sub-plan {doc.get('entry')}: missing: {doc['missing']} → action refuse\n")
        return
    out.write(f"{doc['path']}\n")
    out.write(f"  {doc['kind']}, {doc['format']} format, state {doc['state']} → action {doc['action']}\n")
    for t in doc["tasks"]:
        out.write(f"  Task {t['id']}: {t['state']} ({t['evidence']}) — {t['title']}\n")
    if doc["gaps"]:
        out.write("  gaps: " + ", ".join(doc["gaps"]) + "\n")
    if doc.get("confirm_stages"):
        out.write("  confirm with the owner the commit evidence of stage(s): "
                  + ", ".join(str(n) for n in doc["confirm_stages"]) + "\n")
    if doc["unknown_stages"]:
        out.write("  ask the owner about stage(s): "
                  + ", ".join(str(n) for n in doc["unknown_stages"]) + "\n")
    run = doc.get("run")
    if run and run["state"] == "legacy":
        out.write(f"  a legacy run state names {run['plan']}: bring it under today's tools with "
                  f"{run['command']}, then finish or stop that run before migrating\n")
    elif run and run["state"] == "not-checked":
        out.write("  run state not checked: pass --repo <the project's repository> to check for a run in flight\n")
    elif run and run["state"] == "in-flight":
        out.write(f"  a run is in flight for {run['plan']} (run {run['run_id']}, "
                  f"{run['disposition']}): finish or stop it before migrating\n")
    elif run and run["state"] == "stopped":
        out.write(f"  run {run['run_id']} for {run['plan']} is stopped (cancelled by the owner); "
                  f"it resumes only on a fresh authorize\n")
    elif run:
        out.write(f"  the run state {run['file']} cannot be read: fix it before migrating\n")
    elif doc.get("run_checked"):
        out.write(f"  run state: no run in flight for these plans in {doc['run_checked']}\n")
    for sub in doc.get("subplans", []):
        out.write("\n")
        render(sub, out)


def cmd_inspect(a):
    try:
        doc = inspect_plan(a.plan, a.repo)
    except NotAPlan as e:
        print(f"not a plan structure: {e}", file=sys.stderr)
        return 3
    if a.json:
        print(json.dumps(doc, indent=1))
    else:
        render(doc, sys.stdout)
    return 0


EXIT_CODES = """exit codes:
  0  done: inspect printed its report, snapshot wrote the copy, verify passed
  1  verify found a finding, or snapshot refused (a snapshot or fingerprint exists)
  2  usage, a file that cannot be read or written, or verify refused its inputs
     (not this plan's snapshot, no plan in it, plan unchanged, snapshot stale)
  3  inspect: not a plan structure (no ### Task or ### Sub-plan heading)"""

SNAPSHOT_DIR = ".pre-migrate"


def snapshot_path(plan):
    """<plans dir>/.pre-migrate/<name>.orig — a name no `*.md` walk collects."""
    plan = Path(plan)
    return plan.parent / SNAPSHOT_DIR / (plan.name + ".orig")


def verified_path(plan):
    """<plans dir>/.pre-migrate/<name>.verified: the sha256 of the plan `verify` passed."""
    plan = Path(plan)
    return plan.parent / SNAPSHOT_DIR / (plan.name + ".verified")


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_not_stale(plan, after):
    """Refuse a snapshot an earlier, verified migration already used. Once `verify` has
    passed, the plan runs on and changes; its snapshot then predates that work, so a
    second migration measured against it could drop the work unseen."""
    mark = verified_path(plan)
    if mark.is_file() and mark.read_text(encoding="utf-8").strip() != _sha(after):
        die(f"plan-migrate: {Path(plan).name} changed since verify passed against "
            f"{snapshot_path(plan)} (an edit after verify, or work run since): that snapshot "
            f"no longer shows the plan as a migration would start from it. The owner sets "
            f"{SNAPSHOT_DIR}/{Path(plan).name}.orig and .verified aside; then snapshot again")


def record_verified(plan, after):
    mark = verified_path(plan)
    fd, part = tempfile.mkstemp(dir=mark.parent, prefix=f".{Path(plan).name}.", suffix=".part")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(_sha(after) + "\n")
    os.replace(part, mark)


def cmd_snapshot(a):
    """Copy the plan's bytes before any write. Refuses to replace an earlier copy: the
    first snapshot is the plan's only history once a rewrite lands (a records home outside
    git keeps none), so a second migration keeps it rather than saving the rewrite over it.

    The bytes go to a temporary file beside the copy, are synced, and are then linked to
    the copy's name: a link is exclusive and all-or-nothing, so a failed or killed write
    leaves no `.orig` to be mistaken for a whole one."""
    plan = Path(a.plan)
    dest = snapshot_path(plan)
    try:
        data = plan.read_bytes()
    except OSError as e:
        die(f"plan-migrate: cannot read {plan}: {e.strerror}")
    if dest.exists():
        same = dest.read_bytes() == data if dest.is_file() else False
        note = (" (identical to the plan)" if same else
                f" (an earlier migration was verified; the owner sets {dest.name} and "
                f"{verified_path(plan).name} aside to migrate again)"
                if verified_path(plan).is_file() else "")
        print(f"snapshot exists: {dest}{note}", file=sys.stderr)
        return 1
    if verified_path(plan).exists():
        print(f"snapshot refused: {verified_path(plan)} is left from an earlier migration whose "
              f"snapshot was set aside; set it aside too", file=sys.stderr)
        return 1
    try:
        dest.parent.mkdir(exist_ok=True)
    except OSError as e:
        die(f"plan-migrate: cannot make {dest.parent}: {e.strerror or e}")
    try:
        fd, part = tempfile.mkstemp(dir=dest.parent, prefix=f".{plan.name}.", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.link(part, dest)
        finally:
            os.unlink(part)
    except FileExistsError:
        print(f"snapshot exists: {dest}", file=sys.stderr)
        return 1
    except OSError as e:
        die(f"plan-migrate: cannot write {dest}: {e.strerror or e}")
    print(dest)
    return 0


# --- verify: the done work survived ---------------------------------------------------

MIGRATED = re.compile(r"^\*\*Migrated:\*\*\s*(.*)$", re.M)
OWNER_QUOTE = re.compile(r'owner,\s*\d{4}-\d{2}-\d{2}:\s*"[^"]+"')
TICK = re.compile(r"^(\s*-\s*)\[[xX]\]")
EVIDENCE_LABEL = re.compile(r"\b(?:(Stage|Sub-plan)\s+(\d+)|(Preflight)):")


def _norm_status(line):
    """A Status line with its box read as `[?]`: its text is history, its box may move."""
    return re.sub(r"\[.\]", "[?]", line.rstrip(), count=1)


def _body(lines, t, legacy):
    """A task's heading and body for comparison, trailing blank lines dropped. Status
    lines keep their text with the box normalised. `legacy`: the task had no Status line
    before, so the one bare `- **Status:** [x]` the migration adds is not compared."""
    body = [lines[t["line"]].rstrip()]
    for l in lines[t["line"] + 1:t["end"]]:
        body.append(_norm_status(l) if pp.STATUS_RE.match(l) else l.rstrip())
    while body and not body[-1].strip():
        body.pop()
    if legacy:
        added = [i for i, l in enumerate(body) if pp.STATUS_RE.match(l.replace("[?]", "[x]"))]
        if len(added) == 1 and body[added[0]].endswith("[?]"):      # bare: nothing after the box
            del body[added[0]]
    return body


def _prose(lines, stage, s):
    """A stage's own lines: not in a task block, not a gate box, not blank."""
    in_task = set()
    for t in stage["tasks"]:
        in_task.update(range(t["line"], t["end"]))
    return [l.rstrip() for i, l in enumerate(lines[stage["line"]:stage["end"]], stage["line"])
            if i not in in_task and l.strip() and not pp.GATE_ITEM_RE.match(l)]


def _ticked(s):
    """{(owner, text): [line, ...]} of every ticked box the plan keeps as history. The
    owner is `preflight`, (`stage`, N) or (`entry`, N): a box is matched where it stands,
    so a twin box elsewhere cannot stand in for one removed."""
    out = {}

    def add(owner, boxes):
        for b in boxes:
            if b["state"] == "done":
                out.setdefault((owner, TICK.sub(r"\1[x]", b["text"])), []).append(b["line"])
    add("preflight", s["preflight"])
    for st in s["stages"]:
        add(("stage", st["n"]), st["gate"])
    for e in s["register"]:
        add(("entry", e["n"]), e["gate"])
    return out


def evidence_by_owner(text, before=""):
    """{owner: its evidence text} from the `**Migrated:**` line this migration added
    (one already in the snapshot is the last migration's), or None when it added none.
    Owners: (`stage`, N), (`entry`, N) and `preflight`, labelled `Stage N:`,
    `Sub-plan N:` and `Preflight:`."""
    old = set(MIGRATED.findall(before))
    new = [m for m in MIGRATED.findall(text) if m not in old]
    if not new:
        return None
    out = {}
    for line in new:
        marks = list(EVIDENCE_LABEL.finditer(line))
        for k, m in enumerate(marks):
            seg = line[m.end():marks[k + 1].start() if k + 1 < len(marks) else len(line)]
            owner = "preflight" if m.group(3) else (
                ("stage" if m.group(1) == "Stage" else "entry"), int(m.group(2)))
            out[owner] = out.get(owner, "") + seg
    return out


def _owner_name(owner):
    return "Preflight" if owner == "preflight" else (
        f"Stage {owner[1]}" if owner[0] == "stage" else f"Sub-plan {owner[1]}")


def _closed(text):
    return co.closeout_state(text) != "open"


def kept_findings(before, after):
    """(class, line, detail) for each way `after` lost, moved, changed or newly claimed
    done work against `before`. Lines are 1-based: in `after`, or in `before` for what
    `after` no longer has."""
    b, a = structure(before), structure(after)
    bl, al = b["lines"], a["lines"]
    out = []
    ev = evidence_by_owner(after, before)

    def needs_evidence(owner, line, what):
        if not OWNER_QUOTE.search((ev or {}).get(owner, "")):
            out.append(("EVIDENCE-MISSING", line + 1, f"{what} with no owner answer quoted for "
                        f"{_owner_name(owner)} in this migration's **Migrated:** line"))

    a_tasks, a_count, b_count = {}, {}, {}
    for t in a["tasks"]:
        a_tasks.setdefault(t["id"], t)
        a_count[t["id"]] = a_count.get(t["id"], 0) + 1
    for t in b["tasks"]:
        b_count[t["id"]] = b_count.get(t["id"], 0) + 1
    for tid, n in a_count.items():
        if n > b_count.get(tid, 0) and n > 1:
            out.append(("DUPLICATE-ID", a_tasks[tid]["line"] + 1, f"Task {tid} appears {n} times"))
    b_states = {t["id"]: task_state(t, [])[0] for t in b["tasks"]}
    b_done = {tid for tid, st in b_states.items() if st == "done"}
    for t in b["tasks"]:           # progress recorded as [~] may not be reset, dropped or moved
        if b_states[t["id"]] != "partial":
            continue
        at = a_tasks.get(t["id"])
        if at is None:
            out.append(("DROPPED-HEADING", t["line"] + 1, f"partly done Task {t['id']} ({t['title']}) is gone"))
        elif task_state(at, [])[0] not in ("partial", "done"):
            out.append(("PARTIAL-UNTICKED", at["line"] + 1, f"partly done Task {t['id']} lost its progress"))
        elif at["stage"] != t["stage"]:
            out.append(("DONE-MOVED", at["line"] + 1,
                        f"partly done Task {t['id']} moved from Stage {t['stage']} to Stage {at['stage']}"))
    touched = set()                # stages whose own findings explain their text change
    for t in b["tasks"]:
        if t["id"] not in b_done:
            continue
        at = a_tasks.get(t["id"])
        if at is None:
            out.append(("DROPPED-HEADING", t["line"] + 1, f"done Task {t['id']} ({t['title']}) is gone"))
            touched.add(t["stage"])
            continue
        if at["stage"] != t["stage"]:
            out.append(("DONE-MOVED", at["line"] + 1,
                        f"done Task {t['id']} moved from Stage {t['stage']} to Stage {at['stage']}"))
            touched.update((t["stage"], at["stage"]))
        if task_state(at, [])[0] != "done":
            out.append(("DONE-UNTICKED", at["line"] + 1, f"done Task {t['id']} is no longer [x]"))
            touched.add(t["stage"])
        if _body(bl, t, False) != _body(al, at, t["status"] is None):
            out.append(("DONE-EDITED", at["line"] + 1, f"done Task {t['id']}'s text changed"))
            touched.add(t["stage"])
    dropped = set()                # owners whose boxes are reported by their drop alone
    for e in b["register"]:
        if e["status"] == "partial":
            ae = next((x for x in a["register"] if x["n"] == e["n"]), None)
            if ae is None:
                out.append(("DROPPED-HEADING", e["line"] + 1, f"partly done Sub-plan {e['n']} is gone"))
            elif ae["status"] not in ("partial", "done"):
                out.append(("PARTIAL-UNTICKED", ae["line"] + 1, f"partly done Sub-plan {e['n']} lost its progress"))
        if e["status"] != "done":
            continue
        ae = next((x for x in a["register"] if x["n"] == e["n"]), None)
        if ae is None:
            out.append(("DROPPED-HEADING", e["line"] + 1, f"done Sub-plan {e['n']} is gone"))
            dropped.add(("entry", e["n"]))
            continue
        if ae["status"] != "done":
            out.append(("DONE-UNTICKED", ae["line"] + 1, f"done Sub-plan {e['n']} is no longer [x]"))

        def entry_body(lines, x):
            body = [_norm_status(l) if pp.STATUS_RE.match(l) else l.rstrip()
                    for l in lines[x["line"]:x["end"]] if not pp.GATE_ITEM_RE.match(l)]
            while body and not body[-1].strip():
                body.pop()
            return body
        if entry_body(bl, e) != entry_body(al, ae):
            out.append(("DONE-EDITED", ae["line"] + 1, f"done Sub-plan {e['n']}'s text changed"))
    for st in b["stages"]:
        if not stage_done(st, b_states):
            continue
        ast = next((x for x in a["stages"] if x["n"] == st["n"]), None)
        if ast is None:
            out.append(("DROPPED-HEADING", st["line"] + 1, f"finished Stage {st['n']} is gone"))
            dropped.add(("stage", st["n"]))
        elif st["n"] not in touched and _prose(bl, st, b) != _prose(al, ast, a):
            out.append(("DONE-EDITED", ast["line"] + 1, f"finished Stage {st['n']}'s text changed"))
    # Ticked boxes, matched per owner and counted. A Preflight still to run may lose a
    # ticked dispatch-probe line: G-PROBE requires its removal.
    bt, at_ = _ticked(b), _ticked(a)
    pf_open = any(p["state"] != "done" for p in b["preflight"])
    for (owner, txt), lines in bt.items():
        if owner in dropped or (owner == "preflight" and pf_open and PROBE.search(txt)):
            continue
        for line in lines[len(at_.get((owner, txt), [])):]:
            out.append(("GATE-UNTICKED", line + 1,
                        f"{_owner_name(owner)}: ticked box un-ticked, moved or reworded: {txt[:80]}"))
    for (owner, txt), lines in at_.items():
        for line in lines[len(bt.get((owner, txt), [])):]:
            needs_evidence(owner, line, f"newly ticked box `{txt[:60]}`")
    b_entries = {e["n"]: e["status"] for e in b["register"]}
    for t in a["tasks"]:
        if task_state(t, [])[0] == "done" and b_states.get(t["id"]) != "done" and t is a_tasks[t["id"]]:
            needs_evidence(("stage", t["stage"]), t["line"], f"Task {t['id']} is [x]")
    if ev is None:
        out.append(("MIGRATED-MISSING", 1, "no new `**Migrated:**` line under `Date:`"))
    if _closed(after) and not _closed(before):
        out.append(("CLOSED-BY-MIGRATION", 1, "a `**Completed:**` or `**Abandoned:**` marker the plan did not have"))
    out += new_contract_warnings(before, after)
    return out


def new_contract_warnings(before, after):
    """Contract warnings `after` has beyond those `before` had: one inside a done task
    or a finished stage is history the migration may not edit."""
    seen = {}
    for code, _, excerpt in pp.contract_warnings(before):
        seen[(code, excerpt)] = seen.get((code, excerpt), 0) + 1
    out = []
    for code, line, excerpt in pp.contract_warnings(after):
        if seen.get((code, excerpt), 0):
            seen[(code, excerpt)] -= 1
        else:
            out.append((f"CONTRACT-{code}", line, excerpt[:80]))
    return out


SUPERSEDES = re.compile(r"^\**Supersedes:\**\s*(.+)$", re.M)


def format_findings(plan, text):
    """(class, line, detail) for each current-format rule the plan's open part misses:
    the gap IDs and validator classes `inspect` reads, and on a master the register check.
    A regenerated plan is all open, so the same reading covers all of it."""
    try:
        doc = inspect_plan(plan, None, _sub=True)
    except NotAPlan:
        return [("NOT-A-PLAN", 1, "no `### Task` or `### Sub-plan` structure")]
    out = [(g, 0, "remains in the open part") for g in doc["gaps"]]
    if doc["kind"] == "master":
        out += register_findings(plan)
    return out


def register_findings(plan):
    """check-master-register.py over the plan's own folder (it only reads), keeping the
    findings about this master: a register [x] must match its sub-plan's closure. The
    real folder keeps every relative `**Plan:**` link resolving as written."""
    plan = Path(plan).resolve()
    r = subprocess.run([sys.executable, str(CHECK_REGISTER), "--json", str(plan.parent)],
                       capture_output=True, text=True)
    try:
        found = json.loads(r.stdout)["findings"] if r.returncode in (0, 1) else None
    except (ValueError, KeyError, TypeError):
        found = None
    if not isinstance(found, list):
        return [("REGISTER-ERROR", 0, f"check-master-register.py exit {r.returncode}: "
                 f"{(r.stderr or r.stdout).strip()[:120]}")]
    out = []
    for f in found:
        if not isinstance(f, dict) or Path(str(f.get("master", ""))).resolve() != plan:
            continue
        out.append((f"REGISTER-{str(f.get('kind', 'unknown')).upper()}", 0,
                    f"{Path(str(f.get('path', '?'))).name}: {str(f.get('detail', ''))[:100]}"))
    return out


def supersedes_findings(plan, text):
    """A regenerated plan names its own snapshot, and the snapshot is there."""
    m = SUPERSEDES.search(text)
    want = snapshot_path(plan)
    if not m:
        return [("SUPERSEDES-MISSING", 1, f"no `Supersedes: {SNAPSHOT_DIR}/{want.name}` line")]
    target = pp.link_target(m.group(1))
    line = text[:m.start()].count("\n") + 1
    if not target or not want.is_file() or (Path(plan).parent / target).resolve() != want.resolve():
        return [("SUPERSEDES-MISSING", line,
                 f"`{m.group(1).strip()[:80]}` is not this plan's snapshot {SNAPSHOT_DIR}/{want.name}")]
    return []


def regenerated_findings(plan, after):
    """A plan written new may replace only an old plan with no done work. The snapshot it
    names is read: any done or partial task, ticked gate box or done register entry means
    the plan had to be migrated in place, and a stage whose done-state was unknown needs
    the owner's answer quoted, as an in-place migration does."""
    out = supersedes_findings(plan, after)
    if out:
        return out
    before = read(snapshot_path(plan))
    if before == after:
        die(f"plan-migrate: {plan} is unchanged from its snapshot: nothing was regenerated")
    s = structure(before)
    if not s["tasks"] and not s["register"]:
        return [("SNAPSHOT-NOT-A-PLAN", 1, "the snapshot has no plan structure to replace")]
    states = [(t, task_state(t, [])[0]) for t in s["tasks"]]
    work = [f"Task {t['id']} ({st})" for t, st in states if st in ("done", "partial")]
    work += [f"Stage {st['n']} gate box" for st in s["stages"] for g in st["gate"] if g["state"] == "done"]
    work += [f"Sub-plan {e['n']}" for e in s["register"] if e["status"] in ("done", "partial")]
    if work:
        out.append(("REGENERATED-DONE-WORK", 1, "the snapshot has done work, so the plan is migrated "
                    "in place: " + ", ".join(work[:5])))
    # A plan written new replaces a plan nobody started, so it claims no work at all:
    # work the owner says was done makes the plan one to migrate in place.
    a = structure(after)
    claims = [f"Task {t['id']}" for t in a["tasks"]
              if task_state(t, [])[0] in ("done", "partial") or any(t["bullets"])]
    claims += [f"{_owner_name(o)} box" for (o, _), ls in _ticked(a).items() for _ in ls]
    claims += [f"Sub-plan {e['n']}" for e in a["register"] if e["status"] in ("done", "partial")]
    if claims:
        out.append(("REGENERATED-CLAIMS-WORK", 1, "a regenerated plan starts with nothing done: "
                    + ", ".join(claims[:5])))
    ev = evidence_by_owner(after, before) or {}
    for n in sorted({t["stage"] for t, st in states if st == "unknown" and t["stage"] is not None}):
        if not OWNER_QUOTE.search(ev.get(("stage", n), "")):
            out.append(("EVIDENCE-MISSING", 1, f"Stage {n}'s done-state was unknown; quote the owner's "
                        f"answer in a **Migrated:** line"))
    if _closed(after):
        out.append(("CLOSED-BY-MIGRATION", 1, "a regenerated plan carries a close-out marker"))
    return out


def cmd_verify(a):
    plan = Path(a.plan)
    after = read(plan)
    if (a.before is None) == (not a.regenerated):
        die("plan-migrate: verify takes exactly one of --before <snapshot> or --regenerated")
    check_not_stale(plan, after)
    if a.regenerated:
        findings = regenerated_findings(plan, after)
        if not findings:
            findings = format_findings(plan, after) + new_contract_warnings("", after)
    else:
        if Path(a.before).resolve() != snapshot_path(plan).resolve():
            die(f"plan-migrate: --before must be this plan's snapshot, {snapshot_path(plan)}")
        before = read(a.before)
        s = structure(before)
        if not s["tasks"] and not s["register"]:
            die(f"plan-migrate: the snapshot {a.before} has no plan structure to compare against")
        if before == after:
            die(f"plan-migrate: {plan} is unchanged from its snapshot: nothing was migrated")
        # The snapshot must be the plan as this migration found it. One taken before an
        # earlier migration misses whatever ran since, so done work could vanish unseen.
        new_lines = [m for m in MIGRATED.findall(after) if m not in set(MIGRATED.findall(before))]
        if len(new_lines) > 1:
            die(f"plan-migrate: {a.before} predates an earlier migration of {plan.name} "
                f"({len(new_lines)} **Migrated:** lines it lacks): it is not the plan this "
                f"migration started from; set it aside and snapshot again")
        # The format is read once the done part is intact: un-ticking a finished stage's
        # box reopens that stage, and its old form would then read as gaps of its own.
        findings = kept_findings(before, after) or format_findings(plan, after)
    for cls, line, detail in sorted(findings, key=lambda f: (f[1], f[0])):
        print(f"{cls} line {line}: {detail}" if line else f"{cls} {detail}")
    if findings:
        return 1
    record_verified(plan, after)
    print(f"verified: {plan}")
    return 0


def cmd_gaps(a):
    for gid, what in GAPS.items():
        print(f"{gid}  {what}")
    print("V-<CLASS>  a failure validate-gate-checks.py or validate-dispatch.py reports over the open part")
    return 0


# The staleness probe lives in the plugin's lib/, loaded by path as plan_parser is: a bare
# `import staleness` would resolve against this script's own directory.
_STALE = _LIB / "staleness.py"


def _warn_if_stale():
    try:
        spec = importlib.util.spec_from_file_location("staleness_probe", _STALE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.warn_if_stale(__file__)
    except Exception:
        pass          # a probe that cannot load must never stop the command it advises on


def main(argv=None):
    _warn_if_stale()
    ap = argparse.ArgumentParser(prog="plan-migrate.py",
                                 description="Read, snapshot and verify a plan from an earlier plugin version.",
                                 epilog=EXIT_CODES, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="op", required=True)
    i = sub.add_parser("inspect", help="report a plan's (or a master's) state, action and gaps")
    i.add_argument("plan")
    i.add_argument("--json", action="store_true", help="one JSON object instead of text")
    i.add_argument("--repo", help="the repository the plan ran in, for commit evidence")
    sub.add_parser("gaps", help="list the gap IDs inspect can report")
    sp = sub.add_parser("snapshot", help="copy the plan to .pre-migrate/<name>.orig before any write")
    sp.add_argument("plan")
    vp = sub.add_parser("verify", help="check a migrated plan kept its done work and meets the format")
    vp.add_argument("plan")
    vp.add_argument("--before", help="the snapshot an in-place migration started from")
    vp.add_argument("--regenerated", action="store_true",
                    help="the plan was written new; it names its snapshot in a Supersedes: line")
    a = ap.parse_args(argv)
    if getattr(a, "plan", None) is not None and not Path(a.plan).is_file():
        print(f"plan-migrate: not a file: {a.plan}", file=sys.stderr)
        return 2
    return {"inspect": cmd_inspect, "gaps": cmd_gaps, "snapshot": cmd_snapshot,
            "verify": cmd_verify}[a.op](a)


if __name__ == "__main__":
    sys.exit(main())
