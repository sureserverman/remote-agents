#!/usr/bin/env python3
"""Every host's build writes and reads every host's run, checked against a fixture oracle.

Builds are derived from each `hosts/<host>/host.yaml` through the build's validated
schema (`build/host_schema.py`) and its validated `out:` path. The six required host
names are asserted independently: a missing host or a missing build output fails the
suite rather than silently shrinking the matrix.

Stage 1 of this suite drives each build's own `plan-state.py` writer in its own scratch
repository and renders that run with every build's `plan-progress.py`, in both Claude
and Grok statusline stdin shapes. All 36 ordered writer-reader pairs (self included)
must render the writer's own run (its distinct plan name and path in both the text bar
and `--json`), so a missing build, a substituted foreign run or any failing ordered
pair fails. Each `--json` document is compared field-for-field with the fixture oracle
built from that repository's fixture plan: group fields, tail spans, the pinned
detail breakdown and palette.

Then the same built writers and renderers cover the fixture scenarios:
linked worktrees, multiple fresh runs elsewhere (ambiguous display pin), local versus
resolved records homes (through a test-only resolver adapter under the fixtures), a
blocked run, a pinned plan outside the records plans directory, a master plan with a
pinned sub-plan, a stale legacy state file, and multiple live plans in one project.

Finally, visibility alone must not activate a card or continuation. With visible
in-flight plans (in-tree and resolved records) and with a fresh run in another linked
worktree, every build's run card with the hook's empty `--session-transcript` prints
nothing and every build's `plan_continue_classify.py --inputs` reports no state and
allows a promise message, while a plain run-card call still shows a visible run.
"""
import atexit
import datetime
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = Path(__file__).resolve()
REPO = next((d for d in HERE.parents if (d / "core").is_dir() and (d / "hosts").is_dir()
             and (d / "build" / "build.py").is_file()), None)
REQUIRED_HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
CODES = {"claude": "c", "codex": "x", "grok": "g", "opencode": "o",
         "antigravity": "a", "pi": "p"}
SCRIPTS = "skills/executing-plans/scripts"
CLASSIFIER = "hooks/plan_continue_classify.py"
RESOLVER_FIXTURE = HERE.parent / "fixtures" / "cross-host" / "records_resolver.py"
PYTHON = sys.executable
ANSI = re.compile(r"\x1b\[[0-9;]*m")
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null"]
GIT_ENV = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")}
OPS = itertools.count(1)
TMP = Path(tempfile.mkdtemp(prefix="cross-host-"))
EMPTY_XDG = TMP / "xdg-empty"
EMPTY_XDG.mkdir()

STD_TAIL = "· S1/1 ▶ T1.2 Second"
BASE_TAIL_SPANS = [
    {"text": "·", "color": None, "dim": True},
    {"text": " S1/1 ", "color": None, "dim": False},
    {"text": "▶ T1.2 ", "color": "#008c2f", "dim": False},
    {"text": "Second", "color": None, "dim": False},
]
PALETTE = {"green": "#008c2f", "red": "#db3630", "yellow": "#947006",
           "cyan": "#168191", "purple": "#a23efa"}
# Each host's own bar fill; every other colour is the same on every host.
FILLS = {"claude": "#008c2f", "codex": "#168191", "opencode": "#c8590f",
         "pi": "#8b5bd6", "grok": "#767676", "antigravity": "#1a73e8"}
GROUP_KEYS = {"name", "plan", "id", "done", "total", "role", "depth", "gate_blocked",
              "stage", "stage_count", "task", "phase", "stale_hours",
              "remediation_round", "remediation_budget", "blocked_note",
              "status_lag", "task_not_in_plan", "stage_order", "gate_id",
              "recovered", "tail", "tail_spans", "line_spans"}

RAN, FAILURES = [], []


def check(name, ok, why=""):
    RAN.append(name)
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILURES.append(f"{name}: {why}")
        if why:
            print(f"        | {which(why)}")


def which(text, limit=1200):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


# --- environment and fixtures -------------------------------------------------


def base_env(extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("STAGED_PLANNING_CONFIG", "XDG_CONFIG_HOME")}
    env["XDG_CONFIG_HOME"] = str(EMPTY_XDG)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if extra:
        env.update(extra)
    return env


BASE_ENV = base_env()


def next_op(tag):
    return f"{tag}-{next(OPS)}"


def git(*args, cwd):
    return subprocess.run(GIT + list(args), cwd=str(cwd), env=GIT_ENV,
                          capture_output=True, text=True, check=True)


def new_repo(root):
    root = Path(root)
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", "-b", "main", str(root)],
                   env=GIT_ENV, check=True, capture_output=True)
    return root


def commit_all(repo, message="fixture"):
    git("add", "-A", cwd=repo)
    git("commit", "-qm", message, cwd=repo)


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def std_plan(title, master=None):
    link = f"Master: ./{master}\n\n" if master else ""
    return f"""# Project Plan: {title}

{link}## Stage 1: Bar

**Goal:** draw the bar.

### Task 1.1: First
- **Status:** [x]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** NO
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""


def master_plan(title, subfile):
    return f"""# Master Plan: {title}

## Sub-plans

### Sub-plan 1: Sub plan
- **Status:** [ ]
- **Plan:** ./{subfile}
- **Goal:** g
- **Depends on:** none
- **Blocks:** none

**Gate:**
- [ ] `true`
"""


# --- builds and validated output paths ---------------------------------------


def host_schema():
    path = REPO / "build" / "host_schema.py"
    spec = importlib.util.spec_from_file_location("cross_host_progress_schema", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def derive_builds():
    """({host: build dir}, problems) from validated hosts/<host>/host.yaml outputs."""
    schema = host_schema()
    builds, problems = {}, []
    top = REPO.resolve()
    for path in sorted((REPO / "hosts").glob("*/host.yaml")):
        host = path.parent.name
        try:
            cfg = schema.load_host(path, host)
        except Exception as exc:
            problems.append(f"hosts/{host}/host.yaml is not a valid host: {exc}")
            continue
        out = cfg["out"]
        rel = Path(out)
        if not out or rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
            problems.append(f"hosts/{host}/host.yaml: out {out!r} is not a safe relative path")
            continue
        full = REPO / rel
        lexical = os.path.normpath(os.path.join(str(REPO), out))
        if not os.path.lexists(lexical):
            problems.append(f"host {host}: output {out!r} does not exist (missing build)")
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
        builds[host] = full
    for i, a in enumerate(sorted(builds)):
        for b in sorted(builds)[i + 1:]:
            pa, pb = str(builds[a]), str(builds[b])
            if pa == pb or pa.startswith(pb + os.sep) or pb.startswith(pa + os.sep):
                problems.append(f"hosts {a} and {b} outputs overlap: {pa!r}, {pb!r}")
    names, required = set(builds), set(REQUIRED_HOSTS)
    for missing in sorted(required - names):
        problems.append(f"required host {missing!r} has no build under hosts/{missing}/host.yaml")
    for extra in sorted(names - required):
        problems.append(f"host {extra!r} is not one of the six required names {list(REQUIRED_HOSTS)}")
    return builds, problems


BUILDS = {}


def script_path(build, rel):
    return BUILDS[build] / SCRIPTS / rel


def run_cmd(args_or_script, *args, stdin=None, env=None, timeout=60):
    cmd = [PYTHON, str(args_or_script), *map(str, args)]
    return subprocess.run(cmd, input=stdin, text=True, capture_output=True,
                          env=env or BASE_ENV, timeout=timeout)


def run_plan_state(build, repo, operation, revision, payload, env=None):
    return run_cmd(script_path(build, "plan-state.py"), operation,
                   "--repo", str(repo), "--expected-revision", str(revision),
                   "--operation-id", next_op(f"{build}-{operation}"),
                   stdin=json.dumps(payload), env=env)


def start_run(build, repo, plan_arg, env=None):
    """init + transition to Task 1.2 with this build's own built state writer."""
    repo = Path(repo)
    r1 = run_plan_state(build, repo, "init", 0,
                        {"plan": plan_arg, "source": "cross-host test", "scope": "plan"}, env=env)
    if r1.returncode != 0:
        return None, f"init exit {r1.returncode}: {r1.stdout[:200]} {r1.stderr[:200]}"
    rec = json.loads(r1.stdout)
    if rec.get("status") != "ok":
        return None, f"init status {rec.get('status')}: {rec}"
    rev = rec["revision"]
    r2 = run_plan_state(build, repo, "transition", rev,
                        {"phase": "task", "stage": 1, "task": "1.2",
                         "task_desc": "Second"}, env=env)
    if r2.returncode != 0:
        return None, f"transition exit {r2.returncode}: {r2.stdout[:200]} {r2.stderr[:200]}"
    rec2 = json.loads(r2.stdout)
    if rec2.get("status") != "ok":
        return None, f"transition status {rec2.get('status')}: {rec2}"
    return rec2["revision"], None


def statusline_stdin(shape, folder):
    if shape == "claude":
        return {"cwd": str(folder), "workspace": {"current_dir": str(folder)},
                "session_id": "t"}
    return {"cwd": str(folder), "session_id": "t", "schema_version": 1, "version": "t",
            "workspace": {"current_dir": str(folder), "repo_root": str(folder)}}


def render_text(build, cwd, shape="claude", env=None):
    r = run_cmd(script_path(build, "plan-progress.py"),
                stdin=json.dumps(statusline_stdin(shape, cwd)), env=env)
    return r.returncode, ANSI.sub("", r.stdout), r.stderr


def render_json(build, cwd, env=None):
    r = run_cmd(script_path(build, "plan-progress.py"), "--json",
                stdin=json.dumps({"cwd": str(cwd)}), env=env)
    if r.returncode != 0:
        return r.returncode, None, r.stderr
    try:
        return 0, json.loads(r.stdout), r.stderr
    except ValueError as exc:
        return 1, None, f"not JSON ({exc}): {r.stdout[:200]} {r.stderr[:200]}"


def plan_id(path):
    try:
        key = str(Path(path).resolve())
    except OSError:
        key = str(path)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


def plan_name_of(path):
    name = Path(path).name
    for suffix in ("-light-plan.md", "-plan.md", ".md"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


# --- fixture oracle ----------------------------------------------------------


def group_oracle(name, plan, *, role="pinned", depth=0, done=1, total=2, stage=1,
                 stage_count=1, task="1.2", phase="task", tail=STD_TAIL, **over):
    g = {
        "name": name, "plan": str(Path(plan).resolve()), "id": plan_id(plan),
        "done": done, "total": total, "role": role, "depth": depth,
        "gate_blocked": False, "stage": stage, "stage_count": stage_count,
        "task": task, "phase": phase, "stale_hours": None,
        "remediation_round": None, "remediation_budget": None, "blocked_note": None,
        "status_lag": None,
        "task_not_in_plan": False if role == "pinned" else None,
        "stage_order": False if role == "pinned" else None,
        "gate_id": None, "recovered": False, "tail": tail,
        "tail_spans": None, "line_spans": None,
    }
    g.update(over)
    return g


def detail_oracle(plan, name=None, *, tasks=None, stages=None):
    name = name or plan_name_of(plan)
    if stages is not None:
        return {"plan": str(Path(plan).resolve()), "name": name, "stages": stages}
    tasks = tasks or [{"id": "1.1", "title": "First", "status": "done"},
                      {"id": "1.2", "title": "Second", "status": "open"}]
    return {"plan": str(Path(plan).resolve()), "name": name,
            "stages": [{"number": 1, "name": "Bar", "gate_checked": 0,
                        "gate_total": 1, "tasks": tasks}]}


def normalise(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "plan" and isinstance(item, str):
                try:
                    out[key] = str(Path(item).resolve())
                except OSError:
                    out[key] = item
            else:
                out[key] = normalise(item)
        return out
    if isinstance(value, list):
        return [normalise(item) for item in value]
    return value


def compare_group(got, expected, where):
    problems = []
    if not isinstance(got, dict):
        return [f"{where}: not an object"]
    if set(got) != GROUP_KEYS:
        problems.append(f"{where}: key set differs: {sorted(set(got) ^ GROUP_KEYS)}")
    for key, want in expected.items():
        if key in ("tail_spans", "line_spans"):
            continue
        if key == "plan":
            try:
                same = Path(got.get("plan")).resolve() == Path(want).resolve()
            except (OSError, TypeError):
                same = got.get("plan") == want
            if not same:
                problems.append(f"{where}.plan {got.get('plan')!r} != {want!r}")
            continue
        if got.get(key) != want:
            problems.append(f"{where}.{key} {got.get(key)!r} != {want!r}")
    spans = got.get("tail_spans")
    if expected.get("tail_spans") is not None:
        if spans != expected["tail_spans"]:
            problems.append(f"{where}.tail_spans {spans!r} != oracle {expected['tail_spans']!r}")
    else:
        if not isinstance(spans, list) or \
                "".join(s.get("text", "") for s in spans if isinstance(s, dict)) != expected["tail"]:
            problems.append(f"{where}.tail_spans do not spell {expected['tail']!r}: {spans!r}")
        for span in spans if isinstance(spans, list) else []:
            if not isinstance(span, dict) or set(span) != {"text", "color", "dim"} \
                    or span.get("color") not in (None, *PALETTE.values()) \
                    or not isinstance(span.get("dim"), bool):
                problems.append(f"{where}.tail_spans bad span {span!r}")
    line_spans = got.get("line_spans")
    if not isinstance(line_spans, list) or not line_spans:
        problems.append(f"{where}.line_spans missing")
    else:
        joined = "".join(s.get("text", "") for s in line_spans if isinstance(s, dict))
        frac = f"{expected['done']}/{expected['total']} "
        if frac not in joined:
            problems.append(f"{where}.line_spans lacks {frac!r}: {joined!r}")
        if expected["name"] not in joined:
            problems.append(f"{where}.line_spans lacks name {expected['name']!r}: {joined!r}")
    return problems


def compare_doc(doc, expected_groups, expected_detail, expected_details=None):
    problems = []
    if set(doc) != {"groups", "detail", "details", "palette"}:
        problems.append(f"document keys {sorted(doc)}")
    if doc.get("palette") != PALETTE:
        problems.append(f"palette {doc.get('palette')!r} != {PALETTE!r}")
    got = doc.get("groups")
    if not isinstance(got, list):
        return problems + [f"groups is {type(got).__name__}"]
    got_names = [g.get("name") for g in got if isinstance(g, dict)]
    if len(got) != len(expected_groups):
        problems.append(f"groups {len(got)} != {len(expected_groups)} "
                        f"(got names {got_names}, want {[g['name'] for g in expected_groups]})")
    else:
        for i, (g, exp) in enumerate(zip(got, expected_groups)):
            problems += compare_group(g, exp, f"group[{i}]({exp['name']})")
    if expected_detail is None:
        if doc.get("detail") is not None:
            problems.append(f"detail is not null: {doc.get('detail')!r}")
    elif normalise(doc.get("detail")) != normalise(expected_detail):
        problems.append(f"detail {which(json.dumps(doc.get('detail')), 300)} != "
                        f"oracle {which(json.dumps(normalise(expected_detail)), 300)}")
    ids = {g.get("id") for g in got if isinstance(g, dict)}
    details = doc.get("details")
    if not isinstance(details, dict) or set(details) != ids:
        problems.append(f"details keys {sorted(details) if isinstance(details, dict) else details} "
                        f"!= group ids {sorted(x for x in ids if isinstance(x, str))}")
    elif expected_details is not None and normalise(details) != normalise(expected_details):
        problems.append("details differ from oracle")
    return problems


def render_scenario(tag, cwd, expected_groups, expected_detail, *, env=None,
                    expected_details=None, text_contains=(), text_missing=()):
    for build in REQUIRED_HOSTS:
        if build not in BUILDS:
            check(f"{tag}: {build} renders the oracle", False, "build missing")
            continue
        problems = []
        code, doc, err = render_json(build, cwd, env=env)
        if code != 0 or doc is None:
            problems.append(f"--json exit {code}: {err[:200]}")
        else:
            problems += compare_doc(doc, expected_groups, expected_detail, expected_details)
        code, out, err = render_text(build, cwd, env=env)
        if code != 0:
            problems.append(f"text exit {code}: {err[:200]}")
        for needle in text_contains:
            if needle not in out:
                problems.append(f"text lacks {needle!r}: {which(repr(out), 200)}")
        for needle in text_missing:
            if needle in out:
                problems.append(f"text unexpectedly has {needle!r}: {which(repr(out), 200)}")
        check(f"{tag}: {build} renders the oracle", not problems, "; ".join(problems[:6]))


# --- checks ------------------------------------------------------------------


def matrix_check():
    """Each built writer's run rendered by each built reader, all 36 ordered pairs."""
    matrix_repos = {}
    for writer in REQUIRED_HOSTS:
        if writer not in BUILDS:
            continue
        repo = new_repo(TMP / "matrix" / writer)
        name = f"2026-12-11-x-{CODES[writer]}"
        plans = repo / "docs" / "plans"
        plans.mkdir(parents=True)
        plan = write(plans / f"{name}-plan.md", std_plan(name))
        commit_all(repo)
        rev, err = start_run(writer, repo, f"docs/plans/{plan.name}")
        if err:
            check(f"built state writer {writer} starts a run", False, err)
            continue
        matrix_repos[writer] = (repo, plan, name)
        check(f"built state writer {writer} starts a run", True)

    pairs, renders = set(), 0
    for writer in REQUIRED_HOSTS:
        for reader in REQUIRED_HOSTS:
            label = f"ordered pair {writer} -> {reader}" + (" (self)" if writer == reader else "")
            if writer not in matrix_repos or reader not in BUILDS:
                check(label, False, "writer or reader build missing")
                continue
            repo, plan, name = matrix_repos[writer]
            problems = []
            for shape in ("claude", "grok"):
                code, out, err = render_text(reader, repo, shape=shape)
                renders += 1
                if code != 0:
                    problems.append(f"{shape} stdin exit {code}: {err[:160]}")
                    continue
                if "1/2 (50%)" not in out or "T1.2" not in out:
                    problems.append(f"{shape} stdin missing bar/T1.2: {which(repr(out), 200)}")
                if name not in out:
                    problems.append(f"{shape} stdin shows a foreign run, not {name!r}: "
                                    f"{which(repr(out), 200)}")
            code, doc, err = render_json(reader, repo)
            if code != 0 or doc is None:
                problems.append(f"--json exit {code}: {err[:200]}")
            else:
                expected_groups = [group_oracle(name, plan, tail_spans=BASE_TAIL_SPANS)]
                problems += compare_doc(doc, expected_groups, detail_oracle(plan, name))
            pairs.add((writer, reader))
            check(label, not problems, "; ".join(problems[:6]))

    expected = {(w, r) for w in REQUIRED_HOSTS for r in REQUIRED_HOSTS}
    check("all 36 ordered writer-reader pairs including self were exercised",
          pairs == expected and len(pairs) == 36 and renders == 72,
          f"pairs={len(pairs)} renders={renders} missing={sorted(expected - pairs)}")
    check("the six required host names are declared builds",
          set(BUILDS) == set(REQUIRED_HOSTS) and len(BUILDS) == 6,
          f"builds={sorted(BUILDS)}")


def contrast(hexed):
    """(contrast on white, contrast on black), WCAG 2."""
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(int(hexed[i:i + 2], 16)) for i in (1, 3, 5))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return 1.05 / (lum + 0.05), (lum + 0.05) / 0.05


def host_colours_check():
    """Each build draws its own fill, in the text line and in `--json`, and only the fill."""
    repo = new_repo(TMP / "colours")
    name = "2026-12-29-colours"
    plan = write(repo / "docs" / "plans" / f"{name}-plan.md", std_plan(name))
    commit_all(repo)
    _rev, err = start_run("claude", repo, f"docs/plans/{plan.name}")
    if err:
        check("a run to colour starts", False, err)
        return
    drawn = {}
    for host in sorted(BUILDS):
        r = run_cmd(script_path(host, "plan-progress.py"),
                    stdin=json.dumps(statusline_stdin("claude", repo)))
        sgr = {"█": set(), "▶": set(), "⚙": set()}
        for code, text in re.findall(r"\x1b\[38;2;(\d+;\d+;\d+)m([^\x1b]+)", r.stdout):
            for glyph in sgr:
                if glyph in text:
                    sgr[glyph].add("#" + "".join(f"{int(v):02x}" for v in code.split(";")))
        _code, doc, _err = render_json(host, repo)
        spans = {g: {s["color"] for grp in (doc or {}).get("groups", [])
                     for s in grp["line_spans"] if g in s["text"]} for g in sgr}
        want = {"█": {FILLS.get(host)}, "▶": {PALETTE["green"]}, "⚙": {PALETTE["cyan"]}}
        check(f"{host}'s bar is {FILLS.get(host)}, its task marker and plan name as everywhere",
              sgr == want and spans == want, f"text {sgr}, --json {spans}")
        drawn[host] = next(iter(spans["█"]), None)
    check("the six fills are pairwise different",
          len(drawn) == 6 and len(set(drawn.values())) == 6, f"{drawn}")
    low = {h: contrast(c) for h, c in drawn.items() if not c or min(contrast(c)) < 3.0}
    check("every fill clears 3:1 on white and on black", not low, f"{low}")


def linked_worktree_check():
    main = new_repo(TMP / "linked" / "main")
    plans = main / "docs" / "plans"
    plans.mkdir(parents=True)
    name = "2026-12-11-y-linked"
    plan = write(plans / f"{name}-plan.md", std_plan(name))
    commit_all(main)
    linked = TMP / "linked" / "wt"
    git("worktree", "add", "-q", "-b", "side", str(linked), cwd=main)
    linked_plan = linked / "docs" / "plans" / plan.name
    rev, err = start_run("opencode", linked, f"docs/plans/{plan.name}")
    check("linked worktree: built writer starts a run", err is None, err or "")
    expected = [group_oracle(name, linked_plan, tail_spans=BASE_TAIL_SPANS)]
    detail = detail_oracle(linked_plan, name)
    render_scenario("linked worktree read from main", main, expected, detail,
                    text_contains=("1/2 (50%)", "T1.2"))
    render_scenario("linked worktree read from itself", linked, expected, detail,
                    text_contains=("1/2 (50%)", "T1.2"))
    return main, linked


def multiple_fresh_runs_check():
    main = new_repo(TMP / "multi-wt" / "main")
    write(main / "README.md", "fixture\n")
    commit_all(main)
    worktrees = []
    for tag, writer in (("a", "codex"), ("b", "pi")):
        wt = TMP / "multi-wt" / f"wt-{tag}"
        git("worktree", "add", "-q", "-b", f"side-{tag}", str(wt), cwd=main)
        plans = wt / "docs" / "plans"
        plans.mkdir(parents=True)
        name = f"2026-12-11-z-{tag}"
        plan = write(plans / f"{name}-plan.md", std_plan(name))
        rev, err = start_run(writer, wt, f"docs/plans/{plan.name}")
        check(f"multiple runs: {writer} starts a run in linked worktree {tag}", err is None, err or "")
        worktrees.append((wt, name, plan))
    render_scenario("multiple fresh runs elsewhere mark none current", main, [], None,
                    text_missing=("1/2 (50%)",))
    wt, name, plan = worktrees[0]
    render_scenario("multiple runs: a worktree's own fresh run still pins", wt,
                    [group_oracle(name, plan, tail_spans=BASE_TAIL_SPANS)],
                    detail_oracle(plan, name), text_contains=("1/2 (50%)", "T1.2"))


def records_check():
    # Local in-tree records (no resolver configured).
    local = new_repo(TMP / "records" / "local-repo")
    lplans = local / "docs" / "plans"
    lplans.mkdir(parents=True)
    lname = "2026-12-11-local"
    lplan = write(lplans / f"{lname}-plan.md", std_plan(lname))
    commit_all(local)
    rev, err = start_run("grok", local, f"docs/plans/{lplan.name}")
    check("local records: built writer starts a run", err is None, err or "")
    render_scenario("local in-tree records home", local,
                    [group_oracle(lname, lplan, tail_spans=BASE_TAIL_SPANS)],
                    detail_oracle(lplan, lname),
                    expected_details={plan_id(lplan): detail_oracle(lplan, lname)},
                    text_contains=("1/2 (50%)", "T1.2"))

    # Resolved external records home through a test-only resolver adapter.
    resolved = new_repo(TMP / "records" / "resolved-repo")
    decoy_dir = resolved / "docs" / "plans"
    decoy_dir.mkdir(parents=True)
    decoy_name = "2026-12-11-decoy"
    decoy_plan = write(decoy_dir / f"{decoy_name}-plan.md", std_plan(decoy_name))
    commit_all(resolved)
    ext = TMP / "records" / "external-home"
    eplans = ext / "plans"
    eplans.mkdir(parents=True)
    ename = "2026-12-12-resolved"
    eplan = write(eplans / f"{ename}-plan.md", std_plan(ename))
    xname = "2026-12-10-external"
    xplan = write(eplans / f"{xname}-plan.md", std_plan(xname))
    config = TMP / "records" / "config.yaml"
    config.write_text(
        "records_resolver: "
        + json.dumps([PYTHON, str(RESOLVER_FIXTURE), str(ext)]) + "\n",
        encoding="utf-8")
    renv = base_env({"STAGED_PLANNING_CONFIG": str(config)})
    rev, err = start_run("pi", resolved, str(eplan), env=renv)
    check("resolved records: built writer starts a run", err is None, err or "")
    render_scenario("resolved external records home", resolved,
                    [group_oracle(ename, eplan, tail_spans=BASE_TAIL_SPANS),
                     group_oracle(xname, xplan, role="other", done=1, total=2,
                                  stage=None, stage_count=None, task=None,
                                  phase=None, tail="")],
                    detail_oracle(eplan, ename),
                    env=renv,
                    expected_details={plan_id(eplan): detail_oracle(eplan, ename),
                                      plan_id(xplan): detail_oracle(xplan, xname)},
                    text_contains=("1/2 (50%)", "T1.2", xname),
                    text_missing=(decoy_name,))


def state_scenarios_check():
    # Blocked run.
    blocked_repo = new_repo(TMP / "blocked" / "repo")
    bplans = blocked_repo / "docs" / "plans"
    bplans.mkdir(parents=True)
    bname = "2026-12-11-blocked"
    bplan = write(bplans / f"{bname}-plan.md", std_plan(bname))
    commit_all(blocked_repo)
    rev, err = start_run("codex", blocked_repo, f"docs/plans/{bplan.name}")
    if err is None:
        r = run_plan_state("codex", blocked_repo, "set-blocker", rev,
                           {"disposition": "waiting_external",
                            "prevented_operation": "Task 1.2",
                            "evidence": "upstream fixture pending",
                            "dependency": "upstream fixture",
                            "remaining_work": ["Task 1.2"]})
        if r.returncode != 0 or json.loads(r.stdout).get("status") != "ok":
            err = f"set-blocker failed: {r.stdout[:200]} {r.stderr[:200]}"
    check("blocked run: built writer records the blocker", err is None, err or "")
    render_scenario("blocked run", blocked_repo,
                    [group_oracle(bname, bplan, phase="blocked",
                                  tail="· S1/1 ✘ blocked Task 1.2; dependency: upstream fixture",
                                  blocked_note="Task 1.2; dependency: upstream fixture")],
                    detail_oracle(bplan, bname),
                    expected_details={plan_id(bplan): detail_oracle(bplan, bname)},
                    text_contains=("✘ blocked", "Task 1.2; dependency: upstream fixture"),
                    text_missing=("▶ T1.2",))

    # Pinned plan outside the records plans directory.
    pinned_repo = new_repo(TMP / "pinned" / "repo")
    cdir = pinned_repo / "custom"
    cdir.mkdir()
    pname = "2026-12-11-pinned"
    pplan = write(cdir / f"{pname}-plan.md", std_plan(pname))
    commit_all(pinned_repo)
    rev, err = start_run("antigravity", pinned_repo, f"custom/{pplan.name}")
    check("pinned plan: built writer starts a run outside the plans dir", err is None, err or "")
    render_scenario("pinned plan outside records plans dir", pinned_repo,
                    [group_oracle(pname, pplan, tail_spans=BASE_TAIL_SPANS)],
                    detail_oracle(pplan, pname),
                    expected_details={plan_id(pplan): detail_oracle(pplan, pname)},
                    text_contains=("1/2 (50%)", "T1.2"))

    # Master plan with a pinned sub-plan.
    master_repo = new_repo(TMP / "master" / "repo")
    mplans = master_repo / "docs" / "plans"
    mplans.mkdir(parents=True)
    mname = "2026-12-11-cross-master"
    sname = "2026-12-11-cross-sub"
    master_file = write(mplans / f"{mname}-plan.md",
                        master_plan("Cross-host", f"{sname}-plan.md"))
    sub_file = write(mplans / f"{sname}-plan.md",
                     std_plan("Sub", master=f"{mname}-plan.md"))
    commit_all(master_repo)
    rev, err = start_run("claude", master_repo, f"docs/plans/{sub_file.name}")
    check("master plan: built writer starts a run on its sub-plan", err is None, err or "")
    master_detail = {
        "plan": str(master_file.resolve()), "name": mname, "stages": [],
        "subplans": [{"number": 1, "title": "Sub plan", "status": "open",
                      "plan": str(sub_file.resolve()), "name": "sub",
                      "id": plan_id(sub_file), "done": 1, "total": 2}],
    }
    sub_detail = detail_oracle(sub_file, sname)
    render_scenario("master plan with pinned sub-plan", master_repo,
                    [group_oracle(mname, master_file, role="master", depth=0,
                                  done=0, total=1, stage=None, stage_count=None,
                                  task=None, phase=None, tail=""),
                     group_oracle("sub", sub_file, role="pinned", depth=1)],
                    sub_detail,
                    expected_details={plan_id(master_file): master_detail,
                                      plan_id(sub_file): sub_detail},
                    text_contains=(mname, "0/1 (0%)", "└─", "1/2 (50%)", "T1.2"))

    # Stale legacy display state (fixture state file older than the staleness window).
    stale_repo = new_repo(TMP / "stale" / "repo")
    splans = stale_repo / "docs" / "plans"
    splans.mkdir(parents=True)
    stname = "2026-12-11-stale"
    stplan = write(splans / f"{stname}-plan.md", std_plan(stname))
    commit_all(stale_repo)
    updated = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    write(stale_repo / ".claude" / "plan-progress.json",
          json.dumps({"plan": f"docs/plans/{stplan.name}", "phase": "task",
                      "stage": 1, "task": "1.2", "task_desc": "Second",
                      "updated": updated}))
    render_scenario("stale state file", stale_repo,
                    [group_oracle(stname, stplan, stale_hours=48,
                                  tail=f"{STD_TAIL} (stale 48h)")],
                    detail_oracle(stplan, stname),
                    text_contains=("(stale 48h)", "1/2 (50%)"))

    # Multiple live plans in one project: pinned plus the newest others up to the cap.
    multi_repo = new_repo(TMP / "multiple" / "repo")
    plplans = multi_repo / "docs" / "plans"
    plplans.mkdir(parents=True)
    entries = []
    for date, letter in (("2026-12-10", "a"), ("2026-12-11", "b"),
                         ("2026-12-12", "c"), ("2026-12-13", "d")):
        nm = f"{date}-{letter}"
        p = write(plplans / f"{nm}-plan.md", std_plan(nm))
        entries.append((nm, p))
    commit_all(multi_repo)
    pinned_name, pinned_plan = entries[2]
    rev, err = start_run("grok", multi_repo, f"docs/plans/{pinned_plan.name}")
    check("multiple live plans: built writer starts the pinned run", err is None, err or "")
    expected_groups = [
        group_oracle(pinned_name, pinned_plan, tail_spans=BASE_TAIL_SPANS),
        group_oracle(entries[3][0], entries[3][1], role="other", done=1, total=2,
                     stage=None, stage_count=None, task=None, phase=None, tail=""),
        group_oracle(entries[1][0], entries[1][1], role="other", done=1, total=2,
                     stage=None, stage_count=None, task=None, phase=None, tail=""),
    ]
    expected_details = {plan_id(p): detail_oracle(p, nm)
                        for nm, p in (entries[2], entries[3], entries[1])}
    render_scenario("multiple live plans in one project", multi_repo, expected_groups,
                    detail_oracle(pinned_plan, pinned_name),
                    expected_details=expected_details,
                    text_contains=(pinned_name, "1/2 (50%)", "T1.2"))


def classifier(build, *args, stdin=None, env=None):
    return run_cmd(BUILDS[build] / CLASSIFIER, *args, stdin=stdin, env=env)


def run_card(build, cwd, transcript="", env=None):
    return run_cmd(script_path(build, "run-card.py"), "--root", str(cwd),
                   "--session-transcript", transcript, env=env)


def visibility_check(linked_main):
    # A visible in-flight plan in local records, with no state file at all.
    vis_local = new_repo(TMP / "visibility" / "local")
    vplans = vis_local / "docs" / "plans"
    vplans.mkdir(parents=True)
    write(vplans / "2026-12-11-visible-plan.md", std_plan("visible"))
    commit_all(vis_local)

    # A visible in-flight plan in a resolved external records home, no state file.
    vis_resolved = new_repo(TMP / "visibility" / "resolved")
    vd = vis_resolved / "docs" / "plans"
    vd.mkdir(parents=True)
    write(vd / "2026-12-11-visible-in-tree-plan.md", std_plan("visible-in-tree"))
    commit_all(vis_resolved)
    ext = TMP / "visibility" / "ext-home"
    (ext / "plans").mkdir(parents=True)
    write(ext / "plans" / "2026-12-12-visible-event-plan.md", std_plan("visible-event"))
    config = TMP / "visibility" / "config.yaml"
    config.write_text(
        "records_resolver: "
        + json.dumps([PYTHON, str(RESOLVER_FIXTURE), str(ext)]) + "\n",
        encoding="utf-8")
    vis_env = base_env({"STAGED_PLANNING_CONFIG": str(config)})

    cases = [
        ("visible local records plan", vis_local, BASE_ENV, "2026-12-11-visible", "other"),
        ("visible resolved records plan", vis_resolved, vis_env,
         "2026-12-12-visible-event", "other"),
        ("fresh run in another linked worktree", linked_main, BASE_ENV,
         "2026-12-11-y-linked", "pinned"),
    ]
    for build in REQUIRED_HOSTS:
        if build not in BUILDS:
            check(f"{build}: visibility alone cannot activate a card or continuation", False,
                  "build missing")
            continue
        problems = []
        for label, repo, env, expected_name, expected_role in cases:
            # The plan/run must actually be visible to the renderer first.
            code, doc, err = render_json(build, repo, env=env)
            if code != 0 or doc is None:
                problems.append(f"{label}: renderer --json exit {code}: {err[:120]}")
            else:
                seen = [(g.get("name"), g.get("role")) for g in doc.get("groups", [])]
                if seen != [(expected_name, expected_role)]:
                    problems.append(f"{label}: visible plan not rendered as "
                                    f"{expected_name}/{expected_role}: {seen}")
            code2, out2, err2 = render_text(build, repo, env=env)
            if code2 != 0 or "1/2 (50%)" not in out2:
                problems.append(f"{label}: text renderer missed the visible plan "
                                f"(exit {code2}: {which(repr(out2), 100)})")
            card = run_card(build, repo, transcript="", env=env)
            if card.returncode != 0 or card.stdout != "":
                problems.append(f"{label}: hook run-card printed {which(repr(card.stdout), 120)} "
                                f"(exit {card.returncode})")
            inp = classifier(build, "--inputs", stdin=json.dumps({"cwd": str(repo)}), env=env)
            try:
                gathered = json.loads(inp.stdout)
            except ValueError:
                problems.append(f"{label}: --inputs gave non-JSON {inp.stdout[:120]!r}")
                continue
            if gathered.get("state") is not None or gathered.get("key") is not None:
                problems.append(f"{label}: --inputs reports state/key "
                                f"{gathered.get('state')!r}/{gathered.get('key')!r}")
            decision = classifier(build,
                                  stdin=json.dumps({"state": gathered.get("state"),
                                                    "last_text": "Next is Task 1.2."}),
                                  env=env)
            try:
                answer = json.loads(decision.stdout)
            except ValueError:
                problems.append(f"{label}: classify gave non-JSON {decision.stdout[:120]!r}")
                continue
            if answer.get("decision") != "allow":
                problems.append(f"{label}: classifier would continue: {answer!r}")
        # The plain card (no hook transcript) still sees the other worktree's visible run.
        plain = run_cmd(script_path(build, "run-card.py"), "--root", str(linked_main))
        if "PLAN RUN IN FLIGHT" not in plain.stdout:
            problems.append("plain run-card did not show the visible linked-worktree run")
        hook = run_card(build, linked_main, transcript="")
        if hook.stdout != "":
            problems.append(f"hook run-card showed the unowned run: {which(repr(hook.stdout), 120)}")
        check(f"{build}: visibility alone cannot activate a card or continuation",
              not problems, "; ".join(problems[:6]))


def main():
    global BUILDS
    if REPO is None:
        print("FAIL: not in the source repo; core, hosts and build/build.py are required")
        return 1
    builds, problems = derive_builds()
    BUILDS = builds
    check("builds derive from validated host.yaml output paths, all six present",
          not problems, "; ".join(problems))
    for host in sorted(builds):
        missing = [rel for rel in ("plan-state.py", "plan-progress.py", "run-card.py")
                   if not (builds[host] / SCRIPTS / rel).is_file()]
        if not (builds[host] / CLASSIFIER).is_file():
            missing.append(CLASSIFIER)
        check(f"{host} build ships its state/progress/card/classifier scripts",
              not missing, f"missing {missing}")
    check("records resolver fixture exists",
          RESOLVER_FIXTURE.is_file(), f"missing {RESOLVER_FIXTURE}")

    matrix_check()
    host_colours_check()
    linked_main, _linked_wt = linked_worktree_check()
    multiple_fresh_runs_check()
    records_check()
    state_scenarios_check()
    visibility_check(linked_main)

    print(f"\nassertions run ({len(RAN)})")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for failure in FAILURES:
            print(f"  ✗ {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
