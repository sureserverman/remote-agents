#!/usr/bin/env python3
"""Cross-host handoff adoption through the real built programs of all six hosts.

Every crossing runs the built `handoff-envelope.py` and `plan-state.py` of the
source build (predecessor) and of the destination build (successor), with a
synthetic supervisor supplying each session id through
`$PLANNING_SUPERVISOR_ID_CMD` (the fixture under
`scripts/tests/fixtures/host-interchange/supervisor.py`).  The builds are derived
from the validated `hosts/<host>/host.yaml` outputs and the six required names are
asserted independently.

Crossing matrix:
  * every directed edge between two different hosts that involves either new
    host - antigravity or pi - (18 edges), plus both new hosts' self paths;
  * the exact edge set is asserted (20 directed edges);
  * boundary kinds rotate: same-root v2 adoption at a stage boundary, cross-root
    destination-aware v2 adoption at a stage boundary, and cross-root v2 adoption
    at a master (sub-plan) boundary;
  * antigravity -> pi and pi -> antigravity are each exercised with same-root
    adoption and with destination-aware v2 adoption.

Each successful crossing asserts: the held source run, a checkpoint the
destination verifies, one accepted envelope only, the exact destination locator
and destination run state, one-shot replay/fail refusal, source ownership not
transferred on a cross-root crossing (source snapshot unchanged, destination own
run), and no copied state.

Refusal paths, separately: failed verification, wrong branch, wrong destination
root, missing supervisor, non-runnable destination (same-root held run and
cross-root without a run), interruption between claim and publication (a killed
writer's claim is published by the next writer, who cannot take over), and
version-1 behavior.

Finally the suite confirms the protocol code is shared (built handoff scripts
byte-identical to core) and no synthetic-supervisor worker is left running.
"""
import atexit
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = Path(__file__).resolve()
REPO = next((d for d in HERE.parents if (d / "core").is_dir() and (d / "hosts").is_dir()
             and (d / "build" / "build.py").is_file()), None)
REQUIRED_HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
NEW_HOSTS = ("antigravity", "pi")
SCRIPTS = "skills/executing-plans/scripts"
HANDOFF_FILES = ("handoff-envelope.py", "handoff_v2.py", "handoff_destination.py",
                 "handoff_finished.py")
SUPERVISOR_FIXTURE = HERE.parent / "fixtures" / "host-interchange" / "supervisor.py"
PYTHON = sys.executable
HID_RE = re.compile(r"h-[0-9a-f]{20}")
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null"]
OPS = itertools.count(1)
TMP = Path(tempfile.mkdtemp(prefix="host-interchange-"))
EMPTY_XDG = TMP / "xdg-empty"
EMPTY_XDG.mkdir()
SUPERVISOR_LOG = TMP / "supervisor-pids.log"

BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("STAGED_PLANNING_CONFIG", "XDG_CONFIG_HOME",
                         "PLANNING_SUPERVISOR_ID_CMD", "PLANNING_HANDOFF_VERSIONS")}
BASE_ENV["XDG_CONFIG_HOME"] = str(EMPTY_XDG)
BASE_ENV["PYTHONDONTWRITEBYTECODE"] = "1"
GIT_ENV = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")}
GIT_ENV["GIT_CONFIG_NOSYSTEM"] = "1"

RAN, FAILURES, EVIDENCE = [], [], []
BUILDS = {}


def check(name, ok, why=""):
    RAN.append(name)
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILURES.append(f"{name}: {why}")
        if why:
            print(f"        | {why[:1200]}")


class FlowError(Exception):
    pass


def expect(cond, message):
    if not cond:
        raise FlowError(message)


def next_op(tag):
    return f"{tag}-{next(OPS)}"


def real(path):
    return os.path.realpath(str(path))


def base_env(extra=None):
    env = dict(BASE_ENV)
    if extra:
        env.update(extra)
    return env


def sup_env(session_id, versions="1,2"):
    """Supervisor env: the id command plus advertised handoff versions."""
    env = base_env({
        "PLANNING_SUPERVISOR_ID_CMD": shlex.join([PYTHON, str(SUPERVISOR_FIXTURE), session_id]),
        "SYNTH_SUPERVISOR_PIDLOG": str(SUPERVISOR_LOG),
    })
    if versions is not None:
        env["PLANNING_HANDOFF_VERSIONS"] = versions
    return env


# --- builds derived from validated host.yaml outputs ------------------------


def host_schema():
    path = REPO / "build" / "host_schema.py"
    spec = importlib.util.spec_from_file_location("host_interchange_schema", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def derive_builds():
    schema = host_schema()
    builds, problems = {}, []
    top = REPO.resolve()
    for path in sorted((REPO / "hosts").glob("*/host.yaml")):
        host = path.parent.name
        try:
            cfg = schema.load_host(path, host)
        except Exception as exc:
            problems.append(f"hosts/{host}/host.yaml invalid: {exc}")
            continue
        out = cfg["out"]
        rel = Path(out)
        if not out or rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
            problems.append(f"hosts/{host}/host.yaml: unsafe out {out!r}")
            continue
        lexical = os.path.normpath(os.path.join(str(REPO), out))
        if not os.path.lexists(lexical):
            problems.append(f"host {host}: output {out!r} missing")
            continue
        resolved = os.path.realpath(lexical)
        if resolved != lexical:
            problems.append(f"host {host}: output {out!r} goes through a symlink")
            continue
        if not os.path.isdir(resolved):
            problems.append(f"host {host}: output {out!r} is not a directory")
            continue
        if top not in Path(resolved).parents:
            problems.append(f"host {host}: output {out!r} is outside the repository toplevel")
            continue
        builds[host] = Path(resolved)
    for i, a in enumerate(sorted(builds)):
        for b in sorted(builds)[i + 1:]:
            pa, pb = str(builds[a]), str(builds[b])
            if pa == pb or pa.startswith(pb + os.sep) or pb.startswith(pa + os.sep):
                problems.append(f"hosts {a} and {b} outputs overlap: {pa!r}, {pb!r}")
    required = set(REQUIRED_HOSTS)
    for name in sorted(required - set(builds)):
        problems.append(f"required host {name!r} is not declared")
    for name in sorted(set(builds) - required):
        problems.append(f"unexpected host {name!r} in {list(REQUIRED_HOSTS)}")
    return builds, problems


# --- subprocess helpers ------------------------------------------------------


def git(*args, cwd):
    r = subprocess.run(GIT + list(args), cwd=str(cwd), env=GIT_ENV,
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise FlowError(f"git {' '.join(args)}: {r.stdout[:120]} {r.stderr[:200]}")
    return r


def new_repo(path, branch):
    path = Path(path)
    path.mkdir(parents=True)
    r = subprocess.run(["git", "init", "-q", "--template=", "-b", branch, str(path)],
                       env=GIT_ENV, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise FlowError(f"git init: {r.stderr[:200]}")
    return path


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit_all(repo):
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "fixture", cwd=repo)


def plan_state(build, repo, operation, revision, payload, env=None):
    script = BUILDS[build] / SCRIPTS / "plan-state.py"
    r = subprocess.run(
        [PYTHON, str(script), operation, "--repo", str(repo),
         "--expected-revision", str(revision),
         "--operation-id", next_op(f"{build}-{operation}")],
        input=json.dumps(payload), text=True, capture_output=True,
        env=env or base_env(), timeout=60)
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    if r.returncode != 0 or not isinstance(out, dict) or out.get("status") != "ok":
        raise FlowError(f"{build} plan-state.py {operation} failed: exit {r.returncode} "
                        f"out={r.stdout[:200]!r} err={r.stderr[:200]!r}")
    return out


def ps_ok(build, repo, operation, revision, payload):
    return plan_state(build, repo, operation, revision, payload)


def handoff(build, args, *, cwd, env=None, stdin=None):
    script = BUILDS[build] / SCRIPTS / "handoff-envelope.py"
    return subprocess.run([PYTHON, str(script), *map(str, args)], input=stdin,
                          cwd=str(cwd), env=env or base_env(), text=True,
                          capture_output=True, timeout=60)


def hs_ok(build, args, *, cwd, env=None, stdin=None):
    r = handoff(build, args, cwd=cwd, env=env, stdin=stdin)
    if r.returncode != 0:
        raise FlowError(f"{build} handoff-envelope {args[0]} exit {r.returncode}: "
                        f"out={r.stdout.strip()[:160]!r} err={r.stderr.strip()[:240]!r}")
    return r.stdout.strip()


# --- fixture plans and state readers ----------------------------------------


def std_plan(title, *, extra="", task11_done=True, task12_open=True):
    status11 = "[x]" if task11_done else "[ ]"
    status12 = "[ ]" if task12_open else "[x]"
    return f"""# Project Plan: {title}

{extra}## Stage 1: Bar

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** {status11}
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** {status12}
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""


def completed_plan(title, master, root, branch):
    return f"""# Project Plan: {title}
Master: ./{master}
Execution root: `{root}`
Execution branch: `{branch}`

## Stage 1: Work

**Goal:** g

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [x] `true`

**Completed:** 2026-12-11 — fixture
"""


def master_text(sub1_name, sub2_name):
    return f"""# Master Plan: journey

## Sub-plans

### Sub-plan 1: One
- **Status:** [x]
- **Plan:** ./{sub1_name}
- **Goal:** g
- **Depends on:** none
- **Blocks:** Sub-plan 2

**Gate:**
- [x] integration

### Sub-plan 2: Two
- **Status:** [ ]
- **Plan:** ./{sub2_name}
- **Goal:** g
- **Depends on:** Sub-plan 1
- **Blocks:** none

**Gate:**
- [ ] integration
"""


def read_snapshot(repo):
    path = Path(repo) / ".claude" / "plan-progress.json"
    expect(path.is_file(), f"no owned state at {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def block_fields(plan):
    lines = Path(plan).read_text(encoding="utf-8").splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("**RESUME HERE (")]
    expect(starts, f"{plan} has no RESUME HERE block")
    fields = {}
    for line in lines[starts[-1] + 1:]:
        if line.startswith(("#", "**RESUME HERE", "```")):
            break
        if ": " in line and not line.startswith(("-", "*", "+", " ")):
            key, value = line.split(": ", 1)
            fields.setdefault(key, value)
    return fields


def replay_build_for(dest):
    return "claude" if dest != "claude" else "codex"


def ready_digest(envelope):
    canonical = json.dumps(envelope, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


# --- crossing flows ----------------------------------------------------------


def setup_same_root_ready(source, dest, tag):
    root = new_repo(TMP / "flows" / f"same-{tag}", "feature")
    plans = root / "docs" / "plans"
    plans.mkdir(parents=True)
    name = f"2026-12-11-{tag}"
    plan = write(plans / f"{name}-plan.md", std_plan(name))
    commit_all(root)
    rec = ps_ok(source, root, "init", 0,
                {"plan": str(plan), "source": "fixture", "scope": "plan"})
    rec = ps_ok(source, root, "transition", rec["revision"],
                {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
    hid = hs_ok(source, ["new-id", "--root", str(root)], cwd=root)
    expect(HID_RE.fullmatch(hid) is not None, f"minted id {hid!r} does not match")
    rec = ps_ok(source, root, "set-blocker", rec["revision"],
                {"disposition": "handoff", "prevented_operation": "Task 1.2",
                 "evidence": "measured stage gate", "dependency": "fresh session",
                 "remaining_work": ["Task 1.2"],
                 "reason": "rule context: measured same-root handoff",
                 "handoff_id": hid})
    return {"root": root, "plan": plan, "hid": hid, "rev": rec["revision"],
            "source": source, "dest": dest, "tag": tag}


def activate_same_root_ready(ctx, pred_sid):
    root, plan, hid = ctx["root"], ctx["plan"], ctx["hid"]
    hs_ok(ctx["source"],
          ["checkpoint", "--root", str(root), "--handoff-id", hid,
           "--plan", str(plan), "--next", "Task 1.2",
           "--reason", "rule context: measured same-root handoff", "--notes", "-"],
          cwd=root, stdin="Decisions in force: none\n")
    fields = block_fields(plan)
    expect(fields.get("handoff_id") == hid, f"block id {fields.get('handoff_id')!r} != {hid}")
    expect(fields.get("cwd") == real(root), f"block cwd {fields.get('cwd')!r} != {real(root)}")
    expect(fields.get("branch") == "feature", f"block branch {fields.get('branch')!r}")
    expect(Path(fields.get("plan", "")).resolve() == plan.resolve(),
           f"block plan {fields.get('plan')!r}")
    expect(fields.get("next", "").startswith("Task 1.2"),
           f"block next {fields.get('next')!r}")
    ready_path = hs_ok(ctx["source"],
                       ["ready", "--root", str(root), "--handoff-id", hid,
                        "--plan", str(plan), "--next", "Task 1.2"],
                       cwd=root, env=sup_env(pred_sid, "1,2"))
    ready = json.loads(Path(ready_path).read_text(encoding="utf-8"))
    expect(ready.get("version") == 2 and ready.get("event") == "HANDOFF_READY",
           f"ready envelope {ready.get('version')!r}/{ready.get('event')!r}")
    expect(ready.get("managed_session_id") == pred_sid
           and ready.get("predecessor_session_id") == pred_sid,
           f"ready session ids {ready.get('managed_session_id')!r}/{ready.get('predecessor_session_id')!r}")
    d = ready.get("destination", {})
    expect(d.get("root") == real(root) and d.get("branch") == "feature"
           and Path(d.get("plan", "")).resolve() == plan.resolve()
           and d.get("locator") == "Task 1.2" and d.get("master_plan") is None,
           f"ready destination {d!r}")
    expect(ready.get("selection") == {"boundary": False, "subplan": None,
                                      "current_subplan": None},
           f"ready selection {ready.get('selection')!r}")
    return ready


def run_same_root_flow(source, dest, tag):
    ctx = setup_same_root_ready(source, dest, tag)
    root, plan, hid, rev = ctx["root"], ctx["plan"], ctx["hid"], ctx["rev"]
    pred_sid, succ_sid = f"pred-{tag}", f"succ-{tag}"
    ready = activate_same_root_ready(ctx, pred_sid)
    run_before = read_snapshot(root)["run_id"]

    printed = hs_ok(dest, ["plan", "--root", str(root), "--handoff-id", hid], cwd=root)
    expect(Path(printed).resolve() == plan.resolve(), f"plan printed {printed!r}")
    hs_ok(dest, ["verify", "--root", str(root), "--handoff-id", hid,
                 "--plan", str(plan)], cwd=root)

    rec = ps_ok(dest, root, "set-blocker", rev,
                {"disposition": "working", "prevented_operation": "none",
                 "evidence": "successor adopts the checkpoint", "dependency": "none",
                 "remaining_work": []})
    rec = ps_ok(dest, root, "transition", rec["revision"],
                {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"})
    state = read_snapshot(root)
    expect(state["run_id"] == run_before, "same-root adoption changed the run id")
    expect(state.get("task") == "1.2", f"resumed task {state.get('task')!r} != 1.2")

    accepted_path = Path(hs_ok(
        dest, ["accept", "--root", str(root), "--handoff-id", hid, "--plan", str(plan)],
        cwd=root, env=sup_env(succ_sid, "1,2")))
    accepted = json.loads(accepted_path.read_text(encoding="utf-8"))
    expect(accepted.get("version") == 2 and accepted.get("event") == "HANDOFF_ACCEPTED",
           f"accepted envelope {accepted.get('version')!r}/{accepted.get('event')!r}")
    expect(accepted.get("handoff_id") == hid, "accepted id mismatch")
    expect(accepted.get("managed_session_id") == succ_sid, "accepted session mismatch")
    expect(accepted.get("predecessor_session_id") == pred_sid, "accepted predecessor mismatch")
    expect(accepted.get("destination", {}).get("locator") == "Task 1.2",
           f"accepted locator {accepted.get('destination')!r}")
    expect(accepted.get("destination", {}).get("root") == real(root),
           f"accepted root {accepted.get('destination')!r}")
    expect(accepted.get("ready_sha256") == ready_digest(ready),
           f"accepted ready_sha256 {accepted.get('ready_sha256')!r} does not bind the ready envelope")

    state_after = read_snapshot(root)
    expect(state_after["run_id"] == run_before and state_after["disposition"] == "working",
           f"state after accept run={state_after.get('run_id')} disposition={state_after.get('disposition')}")
    state_files = list(root.rglob("plan-progress.json"))
    expect(len(state_files) == 1, f"expected one state file, found {state_files}")

    # Exactly one outcome: another writer/session is refused, accepted bytes stay.
    before = accepted_path.read_bytes()
    other = replay_build_for(dest)
    r = handoff(other, ["accept", "--root", str(root), "--handoff-id", hid,
                        "--plan", str(plan)], cwd=root, env=sup_env(f"other-{tag}", "1,2"))
    expect(r.returncode == 1 and "already accepted or failed" in r.stderr,
           f"replay accept rc={r.returncode} stdout={r.stdout[:120]!r} stderr={r.stderr[:160]!r}")
    expect(accepted_path.read_bytes() == before, "replay changed accepted envelope")
    r = handoff(other, ["fail", "--root", str(root), "--handoff-id", hid,
                        "--plan", str(plan), "--code", "no-ready"],
                cwd=root, env=sup_env(f"other2-{tag}", "1,2"))
    expect(r.returncode == 1
           and not (root / ".claude" / "handoffs" / f"{hid}.failed.json").exists(),
           f"fail after accept rc={r.returncode} stderr={r.stderr[:160]!r}")
    EVIDENCE.append({"mode": "same-root-stage", "source": source, "dest": dest,
                     "run_kept": state_after["run_id"] == run_before,
                     "one_state": len(state_files) == 1,
                     "no_transfer": state_after["disposition"] == "working",
                     "replay_refused": True})
    return hid


def cross_metadata(root_b):
    return f"Execution root: `{root_b}`\nExecution branch: `destb`\n\n"


def setup_cross_stage_ready(source, dest, tag):
    base = TMP / "flows" / f"cross-stage-{tag}"
    a = new_repo(base / "src", "srca")
    b = new_repo(base / "dst", "destb")
    records = base / "records"
    records.mkdir(parents=True)
    name = f"2026-12-11-{tag}"
    plan = write(records / f"{name}-plan.md", std_plan(name, extra=cross_metadata(b)))
    rec = ps_ok(source, a, "init", 0,
                {"plan": str(plan), "source": "fixture", "scope": "plan",
                 "stage": 1, "task": "1.1", "task_desc": "First"})
    hid = hs_ok(source, ["new-id", "--root", str(a)], cwd=a)
    expect(HID_RE.fullmatch(hid) is not None, f"minted id {hid!r} does not match")
    ps_ok(source, a, "set-blocker", rec["revision"],
          {"disposition": "handoff", "prevented_operation": "Task 1.2",
           "evidence": "measured stage gate", "dependency": "fresh session",
           "remaining_work": ["Task 1.2"],
           "reason": "rule context: measured cross-root handoff", "handoff_id": hid})
    return {"A": a, "B": b, "plan": plan, "hid": hid, "records": records,
            "source": source, "dest": dest, "tag": tag}


def activate_cross_stage_ready(ctx):
    a, b, plan, hid = ctx["A"], ctx["B"], ctx["plan"], ctx["hid"]
    src_bytes = (a / ".claude" / "plan-progress.json").read_bytes()
    src_run = read_snapshot(a)["run_id"]
    hs_ok(ctx["source"],
          ["checkpoint", "--root", str(a), "--handoff-id", hid, "--plan", str(plan),
           "--next", "Task 1.2", "--reason", "rule context: measured cross-root handoff",
           "--notes", "-"],
          cwd=a, stdin="Decisions in force: none\n")
    fields = block_fields(plan)
    expect(fields.get("handoff_id") == hid, f"block id {fields.get('handoff_id')!r}")
    expect(fields.get("cwd") == real(b), f"block cwd {fields.get('cwd')!r} != {real(b)}")
    expect(fields.get("branch") == "destb", f"block branch {fields.get('branch')!r}")
    expect(Path(fields.get("plan", "")).resolve() == plan.resolve(),
           f"block plan {fields.get('plan')!r}")
    expect(fields.get("next", "").startswith("Task 1.2"),
           f"block next {fields.get('next')!r}")
    ready_path = hs_ok(ctx["source"],
                       ["ready", "--root", str(a), "--handoff-id", hid,
                        "--plan", str(plan), "--next", "Task 1.2"],
                       cwd=a, env=sup_env(f"pred-{ctx['tag']}", "1,2"))
    ready = json.loads(Path(ready_path).read_text(encoding="utf-8"))
    d = ready.get("destination", {})
    expect(ready.get("version") == 2 and ready.get("event") == "HANDOFF_READY"
           and d.get("root") == real(b) and d.get("branch") == "destb"
           and Path(d.get("plan", "")).resolve() == plan.resolve()
           and d.get("locator") == "Task 1.2" and d.get("master_plan") is None,
           f"ready envelope destination {d!r}")
    expect(ready.get("selection") == {"boundary": False, "subplan": None,
                                      "current_subplan": None},
           f"ready selection {ready.get('selection')!r}")
    expect(ready.get("source_root") == real(a), f"source root {ready.get('source_root')!r}")
    ctx.update({"src_bytes": src_bytes, "src_run": src_run, "ready": ready})
    return ready


def run_cross_stage_flow(source, dest, tag):
    ctx = setup_cross_stage_ready(source, dest, tag)
    a, b, plan, hid = ctx["A"], ctx["B"], ctx["plan"], ctx["hid"]
    pred_sid, succ_sid = f"pred-{tag}", f"succ-{tag}"
    ready = activate_cross_stage_ready(ctx)

    printed = hs_ok(dest, ["plan", "--root", str(b), "--handoff-root", str(a),
                           "--handoff-id", hid], cwd=b)
    expect(Path(printed).resolve() == plan.resolve(), f"plan printed {printed!r}")
    hs_ok(dest, ["verify", "--root", str(b), "--handoff-root", str(a),
                 "--handoff-id", hid, "--plan", str(plan)], cwd=b)

    ps_ok(dest, b, "init", 0, {"plan": str(plan), "source": "successor",
                               "scope": "plan", "stage": 1, "task": "1.2",
                               "task_desc": "Second"})
    dst = read_snapshot(b)
    expect(dst["run_id"] != ctx["src_run"], "destination copied source run id")
    expect(dst["owner"]["root"] == real(b), f"destination owner root {dst['owner']!r}")
    expect(Path(dst["plan"]).resolve() == plan.resolve(), "destination plan mismatch")
    expect(dst.get("task") == "1.2", f"destination task {dst.get('task')!r}")

    accepted_path = Path(hs_ok(
        dest, ["accept", "--root", str(b), "--handoff-root", str(a),
               "--handoff-id", hid, "--plan", str(plan)],
        cwd=b, env=sup_env(succ_sid, "1,2")))
    expect(accepted_path.resolve().parent == (a / ".claude" / "handoffs").resolve(),
           f"accepted envelope not in source channel: {accepted_path}")
    accepted = json.loads(accepted_path.read_text(encoding="utf-8"))
    expect(accepted.get("version") == 2 and accepted.get("event") == "HANDOFF_ACCEPTED",
           f"accepted {accepted.get('version')}/{accepted.get('event')}")
    expect(accepted.get("managed_session_id") == succ_sid
           and accepted.get("predecessor_session_id") == pred_sid,
           f"accepted sessions {accepted.get('managed_session_id')}/{accepted.get('predecessor_session_id')}")
    d = accepted.get("destination", {})
    expect(d.get("root") == real(b) and d.get("branch") == "destb"
           and Path(d.get("plan", "")).resolve() == plan.resolve()
           and d.get("locator") == "Task 1.2",
           f"accepted destination {d!r}")
    expect(accepted.get("ready_sha256") == ready_digest(ready),
           f"accepted ready_sha256 {accepted.get('ready_sha256')!r} does not bind the ready envelope")

    # Source ownership is not transferred.
    expect((a / ".claude" / "plan-progress.json").read_bytes() == ctx["src_bytes"],
           "source snapshot changed on cross-root acceptance")
    src = read_snapshot(a)
    expect(src["run_id"] == ctx["src_run"] and src["disposition"] == "handoff",
           f"source disposition/run changed: {src.get('disposition')}/{src.get('run_id')}")
    expect((b / ".claude" / "plan-progress.json").read_bytes()
           != (a / ".claude" / "plan-progress.json").read_bytes(),
           "destination snapshot equals source snapshot")
    expect(not (b / ".claude" / "handoffs" / f"{hid}.accepted.json").exists(),
           "accepted envelope duplicated in destination root")

    before = accepted_path.read_bytes()
    other = replay_build_for(dest)
    r = handoff(other, ["accept", "--root", str(b), "--handoff-root", str(a),
                        "--handoff-id", hid, "--plan", str(plan)],
                cwd=b, env=sup_env(f"other-{tag}", "1,2"))
    expect(r.returncode == 1 and "already accepted or failed" in r.stderr,
           f"replay accept rc={r.returncode} out={r.stdout[:120]!r} err={r.stderr[:160]!r}")
    expect(accepted_path.read_bytes() == before, "replay changed accepted envelope")
    r = handoff(other, ["fail", "--root", str(b), "--handoff-root", str(a),
                        "--handoff-id", hid, "--plan", str(plan), "--code", "no-ready"],
                cwd=b, env=sup_env(f"other2-{tag}", "1,2"))
    expect(r.returncode == 1
           and not (a / ".claude" / "handoffs" / f"{hid}.failed.json").exists(),
           f"fail after accept rc={r.returncode} err={r.stderr[:160]!r}")
    EVIDENCE.append({"mode": "cross-root-stage", "source": source, "dest": dest,
                     "run_kept": False, "distinct_run": dst["run_id"] != ctx["src_run"],
                     "source_unchanged": True,
                     "no_transfer": src["disposition"] == "handoff",
                     "replay_refused": True})
    return hid


def setup_cross_master_ready(source, dest, tag):
    base = TMP / "flows" / f"cross-master-{tag}"
    a = new_repo(base / "src", "srca")
    b = new_repo(base / "dst", "destb")
    records = base / "records"
    records.mkdir(parents=True)
    master_name = "journey-master-plan.md"
    master = records / master_name
    p1 = records / f"2026-12-11-{tag}-sub-1-plan.md"
    p2 = records / f"2026-12-11-{tag}-sub-2-plan.md"
    write(p1, completed_plan("sub1", master_name, a, "srca"))
    write(p2, std_plan("sub2", extra=f"Master: ./{master_name}\n{cross_metadata(b)}",
                       task11_done=False, task12_open=True))
    write(master, master_text(p1.name, p2.name))

    rec = ps_ok(source, a, "init", 0,
                {"plan": str(p1), "source": "fixture", "scope": "plan",
                 "stage": 1, "task": "1.1", "task_desc": "First"})
    hid = hs_ok(source, ["new-id", "--root", str(a)], cwd=a)
    expect(HID_RE.fullmatch(hid) is not None, f"minted id {hid!r} does not match")
    ps_ok(source, a, "set-blocker", rec["revision"],
          {"disposition": "handoff", "prevented_operation": "Sub-plan 2",
           "evidence": "measured sub-plan boundary", "dependency": "fresh session",
           "remaining_work": ["Sub-plan 2"],
           "reason": "rule context: measured master-boundary handoff", "handoff_id": hid})
    return {"A": a, "B": b, "p1": p1, "p2": p2, "master": master, "hid": hid,
            "records": records, "source": source, "dest": dest, "tag": tag}


def activate_cross_master_ready(ctx):
    a, b, p1, p2, master, hid = (ctx["A"], ctx["B"], ctx["p1"], ctx["p2"],
                                 ctx["master"], ctx["hid"])
    src_bytes = (a / ".claude" / "plan-progress.json").read_bytes()
    src_run = read_snapshot(a)["run_id"]
    hs_ok(ctx["source"],
          ["checkpoint", "--root", str(a), "--handoff-id", hid, "--plan", str(p1),
           "--next", "Task 1.1", "--reason",
           "rule context: measured master-boundary handoff",
           "--sub-plan-boundary", "--notes", "-"],
          cwd=a, stdin="Decisions in force: none\n")
    fields = block_fields(p1)
    expect(fields.get("handoff_id") == hid, f"block id {fields.get('handoff_id')!r}")
    expect(fields.get("cwd") == real(b), f"block cwd {fields.get('cwd')!r} != {real(b)}")
    expect(fields.get("branch") == "destb", f"block branch {fields.get('branch')!r}")
    expect(Path(fields.get("plan", "")).resolve() == p2.resolve(),
           f"block plan {fields.get('plan')!r}")
    expect(fields.get("next", "").startswith("Task 1.1"),
           f"block next {fields.get('next')!r}")
    ready_path = hs_ok(ctx["source"],
                       ["ready", "--root", str(a), "--handoff-id", hid,
                        "--plan", str(p1), "--next", "Task 1.1",
                        "--sub-plan-boundary"],
                       cwd=a, env=sup_env(f"pred-{ctx['tag']}", "1,2"))
    ready = json.loads(Path(ready_path).read_text(encoding="utf-8"))
    d = ready.get("destination", {})
    expect(ready.get("version") == 2 and ready.get("event") == "HANDOFF_READY"
           and d.get("root") == real(b) and d.get("branch") == "destb"
           and Path(d.get("plan", "")).resolve() == p2.resolve()
           and d.get("locator") == "Task 1.1"
           and Path(d.get("master_plan", "")).resolve() == master.resolve(),
           f"ready destination {d!r}")
    expect(ready.get("selection") == {"boundary": True, "subplan": 2,
                                      "current_subplan": 1},
           f"ready selection {ready.get('selection')!r}")
    expect(ready.get("source_root") == real(a)
           and Path(ready.get("source_plan", "")).resolve() == p1.resolve(),
           f"ready source {ready.get('source_root')!r}/{ready.get('source_plan')!r}")
    ctx.update({"src_bytes": src_bytes, "src_run": src_run, "ready": ready})
    return ready


def run_cross_master_flow(source, dest, tag):
    ctx = setup_cross_master_ready(source, dest, tag)
    a, b, p2, master, hid = (ctx["A"], ctx["B"], ctx["p2"], ctx["master"], ctx["hid"])
    pred_sid, succ_sid = f"pred-{tag}", f"succ-{tag}"
    ready = activate_cross_master_ready(ctx)

    printed = hs_ok(dest, ["plan", "--root", str(b), "--handoff-root", str(a),
                           "--handoff-id", hid], cwd=b)
    expect(Path(printed).resolve() == p2.resolve(), f"plan printed {printed!r}")
    hs_ok(dest, ["verify", "--root", str(b), "--handoff-root", str(a),
                 "--handoff-id", hid, "--plan", str(p2)], cwd=b)

    ps_ok(dest, b, "init", 0, {"plan": str(p2), "source": "successor",
                               "scope": "plan", "stage": 1, "task": "1.1",
                               "task_desc": "First"})
    dst = read_snapshot(b)
    expect(dst["run_id"] != ctx["src_run"], "destination copied source run id")
    expect(dst["owner"]["root"] == real(b), f"destination owner root {dst['owner']!r}")
    expect(Path(dst["plan"]).resolve() == p2.resolve(), "destination plan mismatch")
    expect(dst.get("task") == "1.1", f"destination task {dst.get('task')!r}")

    accepted_path = Path(hs_ok(
        dest, ["accept", "--root", str(b), "--handoff-root", str(a),
               "--handoff-id", hid, "--plan", str(p2)],
        cwd=b, env=sup_env(succ_sid, "1,2")))
    expect(accepted_path.resolve().parent == (a / ".claude" / "handoffs").resolve(),
           f"accepted envelope not in source channel: {accepted_path}")
    accepted = json.loads(accepted_path.read_text(encoding="utf-8"))
    d = accepted.get("destination", {})
    expect(accepted.get("version") == 2 and accepted.get("event") == "HANDOFF_ACCEPTED"
           and d.get("root") == real(b) and d.get("branch") == "destb"
           and Path(d.get("plan", "")).resolve() == p2.resolve()
           and d.get("locator") == "Task 1.1"
           and Path(d.get("master_plan", "")).resolve() == master.resolve(),
           f"accepted destination {d!r}")
    expect(accepted.get("selection") == {"boundary": True, "subplan": 2,
                                         "current_subplan": 1},
           f"accepted selection {accepted.get('selection')!r}")
    expect(accepted.get("managed_session_id") == succ_sid
           and accepted.get("predecessor_session_id") == pred_sid,
           "accepted session mismatch")
    expect(accepted.get("ready_sha256") == ready_digest(ready),
           f"accepted ready_sha256 {accepted.get('ready_sha256')!r} does not bind the ready envelope")

    expect((a / ".claude" / "plan-progress.json").read_bytes() == ctx["src_bytes"],
           "source snapshot changed on master-boundary acceptance")
    src = read_snapshot(a)
    expect(src["run_id"] == ctx["src_run"] and src["disposition"] == "handoff",
           f"source disposition/run changed: {src.get('disposition')}/{src.get('run_id')}")
    expect((b / ".claude" / "plan-progress.json").read_bytes()
           != (a / ".claude" / "plan-progress.json").read_bytes(),
           "destination snapshot equals source snapshot")
    expect(not (b / ".claude" / "handoffs" / f"{hid}.accepted.json").exists(),
           "accepted envelope duplicated in destination root")

    before = accepted_path.read_bytes()
    other = replay_build_for(dest)
    r = handoff(other, ["accept", "--root", str(b), "--handoff-root", str(a),
                        "--handoff-id", hid, "--plan", str(p2)],
                cwd=b, env=sup_env(f"other-{tag}", "1,2"))
    expect(r.returncode == 1 and "already accepted or failed" in r.stderr,
           f"replay accept rc={r.returncode} out={r.stdout[:120]!r} err={r.stderr[:160]!r}")
    expect(accepted_path.read_bytes() == before, "replay changed accepted envelope")
    r = handoff(other, ["fail", "--root", str(b), "--handoff-root", str(a),
                        "--handoff-id", hid, "--plan", str(p2), "--code", "no-ready"],
                cwd=b, env=sup_env(f"other2-{tag}", "1,2"))
    expect(r.returncode == 1
           and not (a / ".claude" / "handoffs" / f"{hid}.failed.json").exists(),
           f"fail after accept rc={r.returncode} err={r.stderr[:160]!r}")
    EVIDENCE.append({"mode": "cross-root-master", "source": source, "dest": dest,
                     "run_kept": False, "distinct_run": dst["run_id"] != ctx["src_run"],
                     "source_unchanged": True,
                     "no_transfer": src["disposition"] == "handoff",
                     "replay_refused": True})
    return hid


# --- refusal and separate behavior scenarios --------------------------------


def scenario(name, fn):
    try:
        fn()
        check(name, True)
    except FlowError as exc:
        check(name, False, str(exc))
    except Exception as exc:  # a crash is a failed check, not a lost report
        check(name, False, f"unexpected {type(exc).__name__}: {exc}")


def failed_verification_scenario():
    ctx = setup_cross_stage_ready("antigravity", "pi", "fv")
    a, b, plan, hid = ctx["A"], ctx["B"], ctx["plan"], ctx["hid"]
    activate_cross_stage_ready(ctx)
    wrong = write(TMP / "flows" / "cross-stage-fv" / "wrong-plan.md", std_plan("wrong"))

    r = handoff("pi", ["verify", "--root", str(b), "--handoff-root", str(a),
                       "--handoff-id", hid, "--plan", str(wrong)], cwd=b)
    expect(r.returncode == 3 and r.stdout.strip() == "plan-mismatch",
           f"verify wrong plan rc={r.returncode} out={r.stdout.strip()!r}")
    r = handoff("pi", ["accept", "--root", str(b), "--handoff-root", str(a),
                       "--handoff-id", hid, "--plan", str(wrong)],
                cwd=b, env=sup_env("succ-fv", "1,2"))
    expect(r.returncode == 3 and r.stdout.strip() == "plan-mismatch",
           f"accept wrong plan rc={r.returncode} out={r.stdout.strip()!r} err={r.stderr[:160]!r}")
    failed = a / ".claude" / "handoffs" / f"{hid}.failed.json"
    expect(failed.is_file(), "refused accept did not publish failed envelope")
    fdoc = json.loads(failed.read_text(encoding="utf-8"))
    expect(fdoc.get("event") == "HANDOFF_FAILED"
           and fdoc.get("failure_code") == "plan-mismatch",
           f"failed envelope {fdoc.get('event')}/{fdoc.get('failure_code')}")
    expect(not (a / ".claude" / "handoffs" / f"{hid}.accepted.json").exists(),
           "accepted envelope exists after failed verification")
    ps_ok("pi", b, "init", 0, {"plan": str(plan), "source": "late", "scope": "plan",
                               "stage": 1, "task": "1.2", "task_desc": "Second"})
    r = handoff("pi", ["accept", "--root", str(b), "--handoff-root", str(a),
                       "--handoff-id", hid, "--plan", str(plan)],
                cwd=b, env=sup_env("succ-fv2", "1,2"))
    expect(r.returncode == 1 and "already accepted or failed" in r.stderr,
           f"accept after failed outcome rc={r.returncode} err={r.stderr[:160]!r}")


def wrong_branch_scenario():
    ctx = setup_cross_stage_ready("pi", "antigravity", "wb")
    a, b, plan, hid = ctx["A"], ctx["B"], ctx["plan"], ctx["hid"]
    activate_cross_stage_ready(ctx)
    write(b / "README.md", "fixture\n")
    commit_all(b)
    git("checkout", "-q", "-b", "other", cwd=b)
    src_before = (a / ".claude" / "plan-progress.json").read_bytes()

    r = handoff("antigravity", ["verify", "--root", str(b), "--handoff-root", str(a),
                                "--handoff-id", hid, "--plan", str(plan)], cwd=b)
    expect(r.returncode == 3 and r.stdout.strip() == "branch-mismatch",
           f"verify wrong branch rc={r.returncode} out={r.stdout.strip()!r}")
    r = handoff("antigravity", ["accept", "--root", str(b), "--handoff-root", str(a),
                                "--handoff-id", hid, "--plan", str(plan)],
                cwd=b, env=sup_env("succ-wb", "1,2"))
    expect(r.returncode == 3 and r.stdout.strip() == "branch-mismatch",
           f"accept wrong branch rc={r.returncode} out={r.stdout.strip()!r}")
    failed = a / ".claude" / "handoffs" / f"{hid}.failed.json"
    expect(failed.is_file(), "wrong-branch refusal did not publish failed envelope")
    fdoc = json.loads(failed.read_text(encoding="utf-8"))
    expect(fdoc.get("failure_code") == "branch-mismatch",
           f"failed code {fdoc.get('failure_code')!r}")
    expect(not (a / ".claude" / "handoffs" / f"{hid}.accepted.json").exists(),
           "accepted envelope exists after branch refusal")
    expect(not (b / ".claude" / "plan-progress.json").exists(),
           "destination created a run on a wrong branch")
    expect((a / ".claude" / "plan-progress.json").read_bytes() == src_before,
           "source snapshot changed on branch refusal")


def non_runnable_scenario():
    # Same-root destination whose run is still held (not resumed) cannot accept.
    ctx = setup_same_root_ready("pi", "antigravity", "nrsame")
    root, plan, hid = ctx["root"], ctx["plan"], ctx["hid"]
    activate_same_root_ready(ctx, "pred-nrsame")
    before = (root / ".claude" / "plan-progress.json").read_bytes()
    r = handoff("antigravity", ["accept", "--root", str(root), "--handoff-id", hid,
                                "--plan", str(plan)], cwd=root,
                env=sup_env("succ-nrsame", "1,2"))
    expect(r.returncode == 3 and r.stdout.strip() == "run-not-runnable",
           f"held same-root accept rc={r.returncode} out={r.stdout.strip()!r}")
    failed = root / ".claude" / "handoffs" / f"{hid}.failed.json"
    expect(failed.is_file(), "same-root refusal did not publish failed envelope")
    fdoc = json.loads(failed.read_text(encoding="utf-8"))
    expect(fdoc.get("failure_code") == "run-not-runnable",
           f"failed code {fdoc.get('failure_code')!r}")
    expect(not (root / ".claude" / "handoffs" / f"{hid}.accepted.json").exists(),
           "accepted envelope exists for non-runnable same-root destination")
    expect((root / ".claude" / "plan-progress.json").read_bytes() == before,
           "non-runnable refusal changed source snapshot")

    # Cross-root destination with no run of its own is refused state-ownership.
    ctx2 = setup_cross_stage_ready("antigravity", "pi", "nrcross")
    a, b, plan2, hid2 = ctx2["A"], ctx2["B"], ctx2["plan"], ctx2["hid"]
    activate_cross_stage_ready(ctx2)
    src_before = (a / ".claude" / "plan-progress.json").read_bytes()
    r = handoff("pi", ["accept", "--root", str(b), "--handoff-root", str(a),
                       "--handoff-id", hid2, "--plan", str(plan2)], cwd=b,
                env=sup_env("succ-nrcross", "1,2"))
    expect(r.returncode == 3 and r.stdout.strip() == "state-ownership",
           f"no-destination accept rc={r.returncode} out={r.stdout.strip()!r}")
    failed2 = a / ".claude" / "handoffs" / f"{hid2}.failed.json"
    expect(failed2.is_file(), "cross-root refusal did not publish failed envelope")
    fdoc2 = json.loads(failed2.read_text(encoding="utf-8"))
    expect(fdoc2.get("failure_code") == "state-ownership",
           f"failed code {fdoc2.get('failure_code')!r}")
    expect(not (b / ".claude" / "plan-progress.json").exists(),
           "non-runnable destination state was created")
    expect(not (a / ".claude" / "handoffs" / f"{hid2}.accepted.json").exists(),
           "accepted envelope exists for non-runnable cross-root destination")
    expect((a / ".claude" / "plan-progress.json").read_bytes() == src_before,
           "cross-root refusal changed source snapshot")


def wrong_destination_scenario():
    ctx = setup_cross_stage_ready("antigravity", "pi", "wd")
    a, b, plan, hid = ctx["A"], ctx["B"], ctx["plan"], ctx["hid"]
    activate_cross_stage_ready(ctx)
    src_before = (a / ".claude" / "plan-progress.json").read_bytes()
    third = new_repo(TMP / "flows" / "cross-stage-wd" / "third", "destb")
    write(third / "README.md", "fixture\n")
    commit_all(third)

    r = handoff("pi", ["verify", "--root", str(third), "--handoff-root", str(a),
                       "--handoff-id", hid, "--plan", str(plan)], cwd=third)
    expect(r.returncode == 3 and r.stdout.strip() == "cwd-mismatch",
           f"verify at wrong destination rc={r.returncode} out={r.stdout.strip()!r}")
    r = handoff("pi", ["accept", "--root", str(third), "--handoff-root", str(a),
                       "--handoff-id", hid, "--plan", str(plan)], cwd=third,
                env=sup_env("succ-wd", "1,2"))
    expect(r.returncode == 3 and r.stdout.strip() == "cwd-mismatch",
           f"accept at wrong destination rc={r.returncode} out={r.stdout.strip()!r}")
    hdir = a / ".claude" / "handoffs"
    expect(not (hdir / f"{hid}.accepted.json").exists(),
           "accepted envelope exists after wrong-destination attempt")
    expect(not (hdir / f"{hid}.failed.json").exists(),
           "wrong-destination attempt published an outcome")
    expect((a / ".claude" / "plan-progress.json").read_bytes() == src_before,
           "wrong-destination attempt changed the source snapshot")
    expect(not (b / ".claude" / "plan-progress.json").exists(),
           "wrong-destination attempt created destination state")
    expect(not (third / ".claude" / "plan-progress.json").exists(),
           "wrong-destination attempt created state at the wrong root")


def missing_supervisor_scenario():
    for build in REQUIRED_HOSTS:
        base = TMP / "flows" / f"nosup-{build}"
        root = new_repo(base / "repo", "feature")
        plans = root / "docs" / "plans"
        plans.mkdir(parents=True)
        name = f"2026-12-11-nosup-{build}"
        plan = write(plans / f"{name}-plan.md", std_plan(name))
        commit_all(root)
        rec = ps_ok(build, root, "init", 0,
                    {"plan": str(plan), "source": "fixture", "scope": "plan"})
        rec = ps_ok(build, root, "transition", rec["revision"],
                    {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
        hid = hs_ok(build, ["new-id", "--root", str(root)], cwd=root)
        ps_ok(build, root, "set-blocker", rec["revision"],
              {"disposition": "handoff", "prevented_operation": "Task 1.2",
               "evidence": "measured", "dependency": "fresh session",
               "remaining_work": ["Task 1.2"],
               "reason": "rule context: missing supervisor fixture", "handoff_id": hid})
        before = (root / ".claude" / "plan-progress.json").read_bytes()
        problems = []
        no_sup = {k: v for k, v in base_env().items() if k != "PLANNING_SUPERVISOR_ID_CMD"}
        r = handoff(build, ["ready", "--root", str(root), "--handoff-id", hid,
                            "--plan", str(plan), "--next", "Task 1.2"],
                    cwd=root, env=no_sup)
        if r.returncode != 0 or r.stdout.strip() != "unsupervised":
            problems.append(f"unset ready rc={r.returncode} out={r.stdout.strip()!r}")
        if (root / ".claude" / "handoffs" / f"{hid}.ready.json").exists():
            problems.append("unset supervisor wrote a ready envelope")
        broken = base_env({"PLANNING_SUPERVISOR_ID_CMD": shlex.join(
            [PYTHON, "-c", "import sys; sys.exit(3)"])})
        r = handoff(build, ["ready", "--root", str(root), "--handoff-id", hid,
                            "--plan", str(plan), "--next", "Task 1.2"],
                    cwd=root, env=broken)
        if r.returncode != 0 or r.stdout.strip() != "unsupervised":
            problems.append(f"broken ready rc={r.returncode} out={r.stdout.strip()!r}")
        if "gave no session id" not in r.stderr or "exit 3" not in r.stderr:
            problems.append(f"broken stderr {r.stderr.strip()!r}")
        if (root / ".claude" / "handoffs" / f"{hid}.ready.json").exists():
            problems.append("broken supervisor wrote a ready envelope")
        r = handoff(build, ["accept", "--root", str(root), "--handoff-id", hid,
                            "--plan", str(plan)], cwd=root, env=no_sup)
        if r.returncode != 0 or r.stdout.strip() != "unsupervised":
            problems.append(f"unset accept rc={r.returncode} out={r.stdout.strip()!r}")
        r = handoff(build, ["fail", "--root", str(root), "--handoff-id", hid,
                            "--plan", str(plan), "--code", "no-ready"],
                    cwd=root, env=no_sup)
        if r.returncode != 0 or r.stdout.strip() != "unsupervised":
            problems.append(f"unset fail rc={r.returncode} out={r.stdout.strip()!r}")
        hdir = root / ".claude" / "handoffs"
        leftovers = [n for n in ("ready", "accepted", "failed")
                     if (hdir / f"{hid}.{n}.json").exists()]
        if leftovers:
            problems.append(f"unsupervised attempts wrote {leftovers}")
        if (root / ".claude" / "plan-progress.json").read_bytes() != before:
            problems.append("unsupervised attempts changed the state")
        check(f"missing supervisor: {build} built writer stays unsupervised and writes nothing",
              not problems, "; ".join(problems))


def interruption_scenario():
    ctx = setup_same_root_ready("antigravity", "pi", "intr")
    root, plan, hid, rev = ctx["root"], ctx["plan"], ctx["hid"], ctx["rev"]
    pred_sid, killed_sid = "pred-intr", "succ-killed"
    activate_same_root_ready(ctx, pred_sid)
    rec = ps_ok("pi", root, "set-blocker", rev,
                {"disposition": "working", "prevented_operation": "none",
                 "evidence": "adopt for interruption fixture", "dependency": "none",
                 "remaining_work": []})
    ps_ok("pi", root, "transition", rec["revision"],
          {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"})

    envelope_script = BUILDS["pi"] / SCRIPTS / "handoff-envelope.py"
    code = (
        "import importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('w', {str(envelope_script)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['w'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "real = mod._replace_at\n"
        "def patched(hfd, name, body, exclusive=False):\n"
        "    if name.endswith('.accepted.json'):\n"
        "        os._exit(9)\n"
        "    return real(hfd, name, body, exclusive)\n"
        "mod._replace_at = patched\n"
        f"sys.path.insert(0, os.path.dirname({str(envelope_script)!r}))\n"
        "sys.argv = ['handoff-envelope.py'] + sys.argv[1:]\n"
        "sys.exit(mod.main())\n"
    )
    killed = subprocess.run(
        [PYTHON, "-c", code, "accept", "--root", str(root), "--handoff-id", hid,
         "--plan", str(plan)],
        cwd=str(root), env=sup_env(killed_sid, "1,2"), text=True,
        capture_output=True, timeout=60)
    expect(killed.returncode == 9,
           f"killed writer exited {killed.returncode}: {killed.stderr[:160]!r}")
    hdir = root / ".claude" / "handoffs"
    claim = hdir / f".{hid}.claim"
    accepted = hdir / f"{hid}.accepted.json"
    expect(claim.is_file(), "killed writer left no claim")
    expect(not accepted.exists(), "killed writer published accepted.json before the interruption")
    claim_bytes = claim.read_bytes()
    claim_doc = json.loads(claim_bytes.decode("utf-8"))
    expect(claim_doc.get("event") == "HANDOFF_ACCEPTED"
           and claim_doc.get("managed_session_id") == killed_sid,
           f"claim content {claim_doc.get('event')}/{claim_doc.get('managed_session_id')}")

    # The next writer publishes the claim's outcome but cannot take it over.
    other = handoff("claude", ["accept", "--root", str(root), "--handoff-id", hid,
                               "--plan", str(plan)], cwd=root,
                    env=sup_env("other-intr", "1,2"))
    expect(other.returncode == 1
           and ("already accepted or failed" in other.stderr or "already exists" in other.stderr),
           f"next writer rc={other.returncode} out={other.stdout[:120]!r} err={other.stderr[:160]!r}")
    expect(accepted.is_file(), "claim outcome was not published by the next writer")
    expect(accepted.read_bytes() == claim_bytes, "published outcome differs from the claim")
    published = json.loads(accepted.read_text(encoding="utf-8"))
    expect(published.get("managed_session_id") == killed_sid,
           f"accepted owner {published.get('managed_session_id')!r} is not the killed writer")
    expect("other-intr" not in accepted.read_text(encoding="utf-8"),
           "the next writer took over the accepted outcome")
    expect(not (hdir / f"{hid}.failed.json").exists(), "a second outcome appeared")

    # The killed writer's own retry still succeeds and leaves the same bytes.
    same = handoff("pi", ["accept", "--root", str(root), "--handoff-id", hid,
                          "--plan", str(plan)], cwd=root, env=sup_env(killed_sid, "1,2"))
    expect(same.returncode == 0 and accepted.read_bytes() == claim_bytes,
           f"same-owner retry rc={same.returncode} err={same.stderr[:160]!r}")


def v1_same_root_flow(source, dest, tag):
    root = new_repo(TMP / "flows" / f"v1-{tag}", "feature")
    plans = root / "docs" / "plans"
    plans.mkdir(parents=True)
    name = f"2026-12-11-v1-{tag}"
    plan = write(plans / f"{name}-plan.md", std_plan(name))
    commit_all(root)
    pred_sid, succ_sid = f"v1pred-{tag}", f"v1succ-{tag}"
    rec = ps_ok(source, root, "init", 0,
                {"plan": str(plan), "source": "fixture", "scope": "plan"})
    rec = ps_ok(source, root, "transition", rec["revision"],
                {"phase": "task", "stage": 1, "task": "1.1", "task_desc": "First"})
    run_before = read_snapshot(root)["run_id"]
    hid = hs_ok(source, ["new-id", "--root", str(root)], cwd=root)
    expect(HID_RE.fullmatch(hid) is not None, f"minted id {hid!r}")
    rec = ps_ok(source, root, "set-blocker", rec["revision"],
                {"disposition": "handoff", "prevented_operation": "Task 1.2",
                 "evidence": "measured", "dependency": "fresh session",
                 "remaining_work": ["Task 1.2"],
                 "reason": "rule context: v1 same-root handoff", "handoff_id": hid})
    hs_ok(source, ["checkpoint", "--root", str(root), "--handoff-id", hid,
                   "--plan", str(plan), "--next", "Task 1.2",
                   "--reason", "rule context: v1 same-root handoff", "--notes", "-"],
          cwd=root, stdin="Decisions in force: none\n")
    ready_path = hs_ok(source, ["ready", "--root", str(root), "--handoff-id", hid,
                                "--plan", str(plan)],
                       cwd=root, env=sup_env(pred_sid, None))
    ready = json.loads(Path(ready_path).read_text(encoding="utf-8"))
    expect(set(ready) == {"protocol", "version", "event", "handoff_id",
                          "managed_session_id", "timestamp", "plan"}
           and ready.get("version") == 1 and ready.get("event") == "HANDOFF_READY"
           and ready.get("managed_session_id") == pred_sid,
           f"v1 ready envelope {sorted(ready)} version={ready.get('version')!r}")
    printed = hs_ok(dest, ["plan", "--root", str(root), "--handoff-id", hid], cwd=root)
    expect(Path(printed).resolve() == plan.resolve(), f"v1 plan printed {printed!r}")
    hs_ok(dest, ["verify", "--root", str(root), "--handoff-id", hid,
                 "--plan", str(plan)], cwd=root)
    accepted_path = Path(hs_ok(
        dest, ["accept", "--root", str(root), "--handoff-id", hid, "--plan", str(plan)],
        cwd=root, env=sup_env(succ_sid, None)))
    accepted = json.loads(accepted_path.read_text(encoding="utf-8"))
    expect(set(accepted) == {"protocol", "version", "event", "handoff_id",
                             "managed_session_id", "timestamp", "plan"}
           and accepted.get("version") == 1 and accepted.get("event") == "HANDOFF_ACCEPTED"
           and accepted.get("managed_session_id") == succ_sid,
           f"v1 accepted envelope {sorted(accepted)} version={accepted.get('version')!r}")
    # v1 accept does not read the held run (DEC-SP-049): it is still held afterwards.
    held = read_snapshot(root)
    expect(held["disposition"] == "handoff" and held["run_id"] == run_before,
           f"v1 accept changed held run: {held.get('disposition')}/{held.get('run_id')}")
    rec = ps_ok(dest, root, "set-blocker", rec["revision"],
                {"disposition": "working", "prevented_operation": "none",
                 "evidence": "v1 successor resumes", "dependency": "none",
                 "remaining_work": []})
    ps_ok(dest, root, "transition", rec["revision"],
          {"phase": "task", "stage": 1, "task": "1.2", "task_desc": "Second"})
    resumed = read_snapshot(root)
    expect(resumed["run_id"] == run_before and resumed.get("task") == "1.2",
           f"v1 resume state {resumed.get('run_id')}/{resumed.get('task')}")
    before = accepted_path.read_bytes()
    r = handoff(replay_build_for(dest),
                ["accept", "--root", str(root), "--handoff-id", hid, "--plan", str(plan)],
                cwd=root, env=sup_env(f"v1other-{tag}", None))
    expect(r.returncode == 1 and "already accepted or failed" in r.stderr
           and accepted_path.read_bytes() == before,
           f"v1 replay rc={r.returncode} err={r.stderr[:160]!r}")


def v1_cross_root_refusal():
    ctx = setup_same_root_ready("antigravity", "pi", "v1x")
    root, plan, hid = ctx["root"], ctx["plan"], ctx["hid"]
    hs_ok("antigravity", ["checkpoint", "--root", str(root), "--handoff-id", hid,
                          "--plan", str(plan), "--next", "Task 1.2",
                          "--reason", "rule context: v1 cross-root refusal", "--notes", "-"],
          cwd=root, stdin="Decisions in force: none\n")
    ready_path = hs_ok("antigravity", ["ready", "--root", str(root), "--handoff-id", hid,
                                       "--plan", str(plan)],
                       cwd=root, env=sup_env("v1pred-x", None))
    ready = json.loads(Path(ready_path).read_text(encoding="utf-8"))
    expect(ready.get("version") == 1, f"v1 envelope version {ready.get('version')!r}")
    other = new_repo(TMP / "flows" / "v1x" / "other-root", "feature")
    r = handoff("antigravity", ["verify", "--root", str(other), "--handoff-root", str(root),
                                "--handoff-id", hid, "--plan", str(plan)], cwd=other)
    expect(r.returncode == 3 and r.stdout.strip() == "no-ready",
           f"v1 cross-root verify rc={r.returncode} out={r.stdout.strip()!r}")
    r = handoff("antigravity", ["accept", "--root", str(other), "--handoff-root", str(root),
                                "--handoff-id", hid, "--plan", str(plan)], cwd=other,
                env=sup_env("v1succ-x", None))
    expect(r.returncode == 3 and r.stdout.strip() == "no-ready",
           f"v1 cross-root accept rc={r.returncode} out={r.stdout.strip()!r}")
    failed = root / ".claude" / "handoffs" / f"{hid}.failed.json"
    expect(failed.is_file(), "v1 cross-root refusal published no failed envelope")
    fdoc = json.loads(failed.read_text(encoding="utf-8"))
    expect(fdoc.get("version") == 1 and fdoc.get("failure_code") == "no-ready",
           f"v1 failed envelope version={fdoc.get('version')!r} code={fdoc.get('failure_code')!r}")


# --- main --------------------------------------------------------------------


def required_edge_set():
    edges = set()
    for source in REQUIRED_HOSTS:
        for dest in REQUIRED_HOSTS:
            if source == dest:
                if source in NEW_HOSTS:
                    edges.add((source, dest))
            elif source in NEW_HOSTS or dest in NEW_HOSTS:
                edges.add((source, dest))
    return edges


def flows():
    global BUILDS
    builds, problems = derive_builds()
    BUILDS = builds
    check("builds derive from validated host.yaml output paths, all six present",
          not problems, "; ".join(problems))
    missing_scripts = []
    for host in sorted(builds):
        for rel in ("plan-state.py", "plan_state.py", *HANDOFF_FILES):
            if not (builds[host] / SCRIPTS / rel).is_file():
                missing_scripts.append(f"{host}:{rel}")
    check("every build ships its state and handoff scripts",
          not missing_scripts, f"missing {missing_scripts}")
    check("synthetic supervisor fixture exists",
          SUPERVISOR_FIXTURE.is_file(), f"missing {SUPERVISOR_FIXTURE}")
    shared = []
    for host in REQUIRED_HOSTS:
        if host not in builds:
            shared.append(f"{host}: build missing")
            continue
        for name in HANDOFF_FILES:
            core = REPO / "core" / SCRIPTS / name
            built = builds[host] / SCRIPTS / name
            if not built.is_file() or core.read_bytes() != built.read_bytes():
                shared.append(f"{host}:{name}")
    check("protocol code is shared: every build's handoff scripts are byte-identical to core",
          not shared, f"differences: {shared}")

    required = required_edge_set()
    check("required crossing edge set is 20 directed edges (18 with a new host + 2 new self paths)",
          len(required) == 20, f"required={len(required)}")

    special = {("antigravity", "pi"), ("pi", "antigravity")}
    exercised = set()
    counts = {}
    mode_edges = set()
    cycle = ["same-root-stage", "cross-root-stage", "cross-root-master"]
    idx = 0

    def run_flow(mode, source, dest, tag):
        try:
            if mode == "same-root-stage":
                run_same_root_flow(source, dest, tag)
            elif mode == "cross-root-stage":
                run_cross_stage_flow(source, dest, tag)
            elif mode == "cross-root-master":
                run_cross_master_flow(source, dest, tag)
            else:
                raise FlowError(f"unknown mode {mode}")
            check(f"crossing {source} -> {dest} [{mode}]", True)
            exercised.add((source, dest))
            counts[mode] = counts.get(mode, 0) + 1
            mode_edges.add((mode, source, dest))
        except FlowError as exc:
            check(f"crossing {source} -> {dest} [{mode}]", False, str(exc))
        except Exception as exc:
            check(f"crossing {source} -> {dest} [{mode}]", False,
                  f"unexpected {type(exc).__name__}: {exc}")

    sequence = []
    for source in REQUIRED_HOSTS:
        for dest in REQUIRED_HOSTS:
            if (source, dest) not in required or (source, dest) in special:
                continue
            if source == dest:
                sequence.append(("same-root-stage", source, dest))
            else:
                sequence.append((cycle[idx % 3], source, dest))
                idx += 1
    # Both directions between the new ports: same-root AND destination-aware v2.
    sequence += [
        ("same-root-stage", "antigravity", "pi"),
        ("cross-root-stage", "antigravity", "pi"),
        ("same-root-stage", "pi", "antigravity"),
        ("cross-root-master", "pi", "antigravity"),
    ]
    for n, (mode, source, dest) in enumerate(sequence):
        tag = f"{source[:2]}{dest[:2]}{n}"
        run_flow(mode, source, dest, tag)

    check("the exact crossing edge set was exercised",
          exercised == required and len(exercised) == 20,
          f"exercised={len(exercised)} missing={sorted(required - exercised)} "
          f"extra={sorted(exercised - required)}")
    check("boundaries rotated across stage and master (same-root and v2 destination)",
          counts.get("same-root-stage", 0) >= 1
          and counts.get("cross-root-stage", 0) >= 1
          and counts.get("cross-root-master", 0) >= 1,
          f"counts={counts}")
    check("same-root and v2 destination adoption both directions between the new ports",
          {("same-root-stage", "antigravity", "pi"),
           ("same-root-stage", "pi", "antigravity"),
           ("cross-root-stage", "antigravity", "pi"),
           ("cross-root-master", "pi", "antigravity")} <= mode_edges,
          f"have={sorted(mode_edges & {('same-root-stage', 'antigravity', 'pi'), ('same-root-stage', 'pi', 'antigravity'), ('cross-root-stage', 'antigravity', 'pi'), ('cross-root-master', 'pi', 'antigravity')})}")

    scenario("failed verification refuses and consumes one outcome", failed_verification_scenario)
    scenario("wrong branch is refused without a destination run", wrong_branch_scenario)
    scenario("wrong destination root is refused cwd-mismatch", wrong_destination_scenario)
    scenario("non-runnable destination is refused", non_runnable_scenario)
    missing_supervisor_scenario()
    scenario("interruption between claim and publication keeps the killed writer's outcome",
             interruption_scenario)
    scenario("v1 same-root handoff antigravity -> pi behaves as legacy v1",
             lambda: v1_same_root_flow("antigravity", "pi", "ap"))
    scenario("v1 same-root handoff pi -> antigravity behaves as legacy v1",
             lambda: v1_same_root_flow("pi", "antigravity", "pa"))
    scenario("v1 cross-root adoption is refused no-ready", v1_cross_root_refusal)

    source_transfers = [e for e in EVIDENCE
                        if e["mode"].startswith("cross-root") and not (
                            e.get("source_unchanged") and e.get("distinct_run")
                            and e.get("no_transfer"))]
    same_root = [e for e in EVIDENCE if e["mode"] == "same-root-stage"]
    check("no source ownership was transferred on any cross-root crossing",
          source_transfers == [] and any(e["mode"].startswith("cross-root") for e in EVIDENCE),
          f"bad={source_transfers[:3]}")
    check("no copied state: cross-root destinations have distinct own runs and same-root keeps one",
          all(e.get("distinct_run") for e in EVIDENCE if e["mode"].startswith("cross-root"))
          and all(e.get("run_kept") and e.get("one_state") for e in same_root)
          and bool(same_root),
          f"same_root_bad={[e for e in same_root if not (e.get('run_kept') and e.get('one_state'))][:3]}")
    check("no second writer took over: every accepted crossing refused replay and fail",
          len(EVIDENCE) >= 20 and all(e.get("replay_refused") for e in EVIDENCE),
          f"evidence={len(EVIDENCE)}")

    # No orphan workers: every synthetic supervisor id command has exited.
    try:
        lines = [line.split() for line in SUPERVISOR_LOG.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        pids = [int(parts[0]) for parts in lines]
    except OSError:
        pids = []
    alive = []
    for pid in sorted(set(pids)):
        try:
            os.kill(pid, 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            alive.append(pid)
    check("no orphan workers: every synthetic supervisor process has exited",
          bool(pids) and not alive,
          f"logged={len(pids)} alive={alive[:8]}")


def main():
    if REPO is None:
        print("FAIL: not in the source repository", file=sys.stderr)
        return 1
    try:
        flows()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nassertions run ({len(RAN)})")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for failure in FAILURES:
            print(f"  ✗ {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
