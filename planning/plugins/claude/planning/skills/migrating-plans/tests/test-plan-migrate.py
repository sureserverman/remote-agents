#!/usr/bin/env python3
"""Fixture tests for scripts/plan-migrate.py — reading, snapshotting and verifying a plan
written for an earlier version of the planning plugin.

    test-plan-migrate.py [prefix]

Runs every case, or only the cases whose name starts with `prefix` (inspect-state,
inspect-gaps, inspect-master, snapshot, verify-kept, verify-current, roundtrip,
skill-contract). Every fixture is synthetic and built at run time.

Stdlib only.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
SCRIPT = SKILL / "scripts" / "plan-migrate.py"


def _load_parser():
    import importlib.util
    lib = SKILL.parents[1] / "lib" / "plan_parser.py"
    spec = importlib.util.spec_from_file_location("test_plan_migrate_plan_parser", lib)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pp = _load_parser()
LIB = SKILL.parents[1] / "lib"
FAILURES = []
CASES = []


def case(name):
    def register(fn):
        CASES.append((name, fn))
        return fn
    return register


def check(ok, msg):
    print(f"  {'ok' if ok else 'FAIL'}: {msg}")
    if not ok:
        FAILURES.append(msg)


def run(*args, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True, cwd=cwd)


def inspect(path, *extra):
    r = run("inspect", "--json", *extra, path)
    try:
        return r.returncode, json.loads(r.stdout), r
    except json.JSONDecodeError:
        return r.returncode, None, r


def write(folder, name, text):
    p = Path(folder) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def states(doc):
    return {t["id"]: (t["state"], t["evidence"]) for t in doc["tasks"]}


# --- fixtures ---------------------------------------------------------------------------

STATUS_PLAN = """# Project Plan: status demo
Date: 2026-10-01

## Stage 1: work

### Task 1.1: first
- **Status:** [x]
- **Test:** `true`

### Task 1.2: second
- **Status:** [~]
- **Test:** `true`

### Task 1.3: third
- **Status:** [ ]
- **Test:** `true`

### Stage 1 Gate
- [ ] `true`
"""

LEGACY_PARTIAL = """# Project Plan: legacy demo
Date: 2026-03-01

## Preflight
- [x] Tools present

## Stage 1: work

**Goal:** do it.

### Task 1.1: all ticked
- **Parallel:** NO
- [x] write the parser
- [x] its test

### Task 1.2: half ticked
- [x] write the printer
- [ ] its test

### Task 1.3: nothing ticked
- [ ] write the exporter

### Stage 1 Gate
- [ ] `make test`
"""

LEGACY_PREFLIGHT_ONLY = """# Project Plan: preflight only
Date: 2026-03-01

## Preflight
- [x] Tools present
- [x] Baseline green

## Stage 1: work

### Task 1.1: first
- [ ] write it

### Task 1.2: second
- [ ] write that

### Stage 1 Gate
- [ ] `make test`
"""

LEGACY_NO_BULLETS = """# Project Plan: no bullets
Date: 2026-05-12

## Stage 1: domain

### Task 1.1: add the policy
- **Depends on:** none
- **Parallel:** NO
- **Test:** `./gradlew :domain:test`

**Stage gate:**
- [ ] `:domain:test` green

## Stage 2: wiring

### Task 2.1: wire it
- **Depends on:** Task 1.1
- **Parallel:** NO
- **Test:** `./gradlew test`

**Stage gate:**
- [ ] full suite green
"""

DESIGN_NOTE = """# Design: something
Date: 2026-10-01

## Problem
Words.

## Approach
- [ ] not a task, a design bullet
"""


# --- Task 1.1: inspect-state ------------------------------------------------------------

@case("inspect-state: a Status plan reads each task's Status field")
def _(tmp):
    rc, d, r = inspect(write(tmp, "plans/2026-10-01-status-plan.md", STATUS_PLAN))
    check(rc == 0 and d is not None, f"exit 0 with JSON (got {rc}: {r.stderr.strip()[:200]})")
    if not d:
        return
    check(states(d) == {"1.1": ("done", "status"), "1.2": ("partial", "status"),
                        "1.3": ("open", "status")}, f"task states from Status: {states(d)}")
    check((d["state"], d["action"]) == ("partial", "in-place"), f"plan partial/in-place: {d['state']}/{d['action']}")
    check(d["format"] == "status", f"format status: {d['format']}")


@case("inspect-state: a legacy plan reads each task's checkbox bullets")
def _(tmp):
    rc, d, r = inspect(write(tmp, "plans/2026-03-01-legacy-plan.md", LEGACY_PARTIAL))
    check(rc == 0 and d is not None, f"exit 0 with JSON (got {rc}: {r.stderr.strip()[:200]})")
    if not d:
        return
    check(states(d) == {"1.1": ("done", "checkbox"), "1.2": ("partial", "checkbox"),
                        "1.3": ("open", "checkbox")}, f"task states from bullets: {states(d)}")
    check((d["state"], d["action"]) == ("partial", "in-place"), f"plan partial/in-place: {d['state']}/{d['action']}")
    check(d["format"] == "legacy", f"format legacy: {d['format']}")


@case("inspect-state: ticked Preflight boxes alone are not progress")
def _(tmp):
    rc, d, r = inspect(write(tmp, "plans/2026-03-01-pre-plan.md", LEGACY_PREFLIGHT_ONLY))
    check(rc == 0 and d is not None, f"exit 0 with JSON (got {rc})")
    if d:
        check((d["state"], d["action"]) == ("not-started", "regenerate"),
              f"not-started/regenerate: {d['state']}/{d['action']}")


def git(repo, *args, date=None):
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", HOME=str(repo))
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@invalid",
                           "-c", "core.hooksPath=/dev/null", *args],
                          capture_output=True, text=True, env=env, check=True).stdout.strip()


@case("inspect-state: a task with no bullets is unknown, unless a commit after the plan names it")
def _(tmp):
    plan = write(tmp, "plans/2026-05-12-nobullets-plan.md", LEGACY_NO_BULLETS)
    rc, d, r = inspect(plan)
    check(rc == 0 and d is not None, f"exit 0 with JSON (got {rc})")
    if not d:
        return
    check(states(d) == {"1.1": ("unknown", "none"), "2.1": ("unknown", "none")}, f"unknown: {states(d)}")
    check((d["state"], d["action"]) == ("unknown", "ask"), f"unknown/ask: {d['state']}/{d['action']}")
    check(d.get("unknown_stages") == [1, 2], f"the stages to ask about: {d.get('unknown_stages')}")
    repo = Path(tmp) / "repo"
    subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
    git(repo, "commit", "-q", "--allow-empty", "-m", "Stage 2 Task 2.1: wire it", date="2026-05-01T10:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Stage 1 Task 1.1: add the policy", date="2026-05-13T10:00:00")
    sha = git(repo, "rev-parse", "--short", "HEAD")
    rc, d, r = inspect(plan, "--repo", repo)
    check(rc == 0 and d is not None, f"--repo: exit 0 with JSON (got {rc}: {r.stderr.strip()[:200]})")
    if not d:
        return
    got = states(d)
    check(got.get("1.1") == ("done", f"commit {sha}"), f"Task 1.1 done by the commit after the plan: {got.get('1.1')}")
    check(got.get("2.1") == ("unknown", "none"),
          f"Task 2.1's commit predates the plan, so it stays unknown: {got.get('2.1')}")
    check(d.get("unknown_stages") == [2], f"only Stage 2 left to ask about: {d.get('unknown_stages')}")


@case("inspect-state: a closed plan is skipped")
def _(tmp):
    done = STATUS_PLAN.replace("[~]", "[x]").replace("- **Status:** [ ]", "- **Status:** [x]") \
        + "\n**Completed:** 2026-10-03 — commits: abc1234\n"
    rc, d, _ = inspect(write(tmp, "plans/2026-10-01-done-plan.md", done))
    check(d is not None and (d["state"], d["action"]) == ("completed", "skip"),
          f"completed/skip: {d and (d['state'], d['action'])}")
    rc, d, _ = inspect(write(tmp, "plans/2026-10-01-shown-plan.md", done.replace("\n**Completed:**", "\n```\n**Completed:**") + "```\n"))
    check(d is not None and d["state"] != "completed", f"a closing line in a code block closes nothing: {d and d['state']}")
    gone = STATUS_PLAN.replace("Date: 2026-10-01", "Date: 2026-10-01\n**Abandoned:** 2026-10-02 — superseded")
    rc, d, _ = inspect(write(tmp, "plans/2026-10-01-gone-plan.md", gone))
    check(d is not None and (d["state"], d["action"]) == ("abandoned", "skip"),
          f"abandoned/skip: {d and (d['state'], d['action'])}")


@case("inspect-state: a design note is not a plan structure")
def _(tmp):
    p = write(tmp, "plans/2026-10-01-note.md", DESIGN_NOTE)
    r = run("inspect", p)
    check(r.returncode == 3, f"exit 3 (got {r.returncode})")
    check(f"not a plan structure: {p}" in r.stderr, f"says so: {r.stderr.strip()[:200]}")


@case("inspect-state: task headings in a form the reader does not parse are named, not called a note")
def _(tmp):
    for heading in ("#### Task 0.1: confirm", "### Task 1: bootstrap", "### Task 1.1 — default", "## Task 0: init"):
        p = write(tmp, f"plans/{abs(hash(heading))}/2026-05-08-old-plan.md",
                  f"# Project Plan: old\nDate: 2026-05-08\n\n## Stage 1: x\n\n{heading}\n- [ ] do it\n")
        r = run("inspect", p)
        check(r.returncode == 3 and f"not a plan structure: {p}" in r.stderr and heading in r.stderr,
              f"{heading!r}: exit 3 naming the heading ({r.returncode}: {r.stderr.strip()[:160]})")


@case("inspect-state: every plan regex comes from lib/plan_parser.py")
def _(tmp):
    src = SCRIPT.read_text(encoding="utf-8")
    sys.path.insert(0, str(LIB))
    import plan_parser as pp
    for name in ("STATUS_RE", "TASK_RE", "GATE_RE"):
        pat = getattr(pp, name).pattern
        check(pat not in src, f"{name}'s pattern is not restated in the script")
    own = re.findall(r"re\.compile\((r?[\"'].*?[\"'])", src)
    restated = [p for p in own if re.search(r"Status:|###\\s\+Task|Stage\\s\+\\d\+\\s\+Gate", p)]
    check(not restated, f"no re.compile of its own for Status, Task or Gate headings: {restated}")
    check("plan_parser.py" in src and "parents[3]" in src, "loads lib/plan_parser.py by file path")


# --- Task 1.2: inspect-gaps -------------------------------------------------------------

# A current-format plan with no gap: every variant below changes one thing and must raise
# exactly that gap.
CURRENT = """# Project Plan: gap base
Date: 2026-12-01

## Research Summary
- The tool reads a config file and prints a report.

## Decisions in force
- None binds this scope — project register consulted 2026-12-01.

## Owner decisions

- **OD-1** — a defect found outside this plan's tasks is fixed in this run — owner, 2026-12-01: "fix it" — applies to: Rule outside-defect
- **OD-2** — a gate out of fix rounds stops the run — owner, 2026-12-01: "stop" — applies to: Rule spent-rounds
- **OD-3** — a check that cannot run as written is amended and the run goes on — owner, 2026-12-01: "amend it" — applies to: Rule wrong-check
- **OD-4** — an Outcome the session cannot show is listed in the close-out report — owner, 2026-12-01: "list it" — applies to: Rule unshown-outcome
- **OD-5** — a check only a person can do is listed and the plan closes over it — owner, 2026-12-01: "list it" — applies to: Rule person-check

## Preflight
- [ ] Baseline: `make test` passes
- [ ] Review scope declared — `review-scope: light — one small module`
- [ ] Dispatch roster — `0 of 2 tasks`

**Dry run** (2026-12-01):
- Preflight: 1 of 3 checks run now; `make --version` passes.
- Commands: `make test` resolves.
- Premises: none is HIGH risk.

## Stage 1: Parser

**Goal:** For the person running the tool, the config file is read.
**Outcomes:** a person running the tool
- Works: `tool report cfg.ini` reads every section of the file
- A missing file → `no such file: cfg.ini`, exit 2
**Depends on:** none
**Blocks:** Stage 2
**Risk:** LOW — one parser
**Rollback:** revert the parser

### Task 1.1: Parse sections
- **Status:** [ ]
- **Depends on:** none
- **Blocks:** Task 2.1
- **Dispatch:** NO
- **Test:** `make test-parse`
- **Red-Green max cycles:** 3

### Stage 1 Gate
- [ ] `make test-parse` passes over every fixture in `tests/fixtures/`

## Stage 2: Report

**Goal:** For the person running the tool, the report prints.
**Outcomes:** a person running the tool
- Works: `tool report cfg.ini` prints one line per section
**Depends on:** Stage 1
**Blocks:** none
**Risk:** LOW — one printer
**Rollback:** revert the printer

### Task 2.1: Print the report
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `make test-report`
- **Red-Green max cycles:** 3

### Stage 2 Gate
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool report "$f" > /dev/null || exit 1; done` — every fixture config prints a report
- [ ] `make test` passes
"""

MASTER = """# Master Plan: gap master
Date: 2026-12-01

## Research Summary
- Two parts.

## Decisions in force
- None binds this scope — project register consulted 2026-12-01.

## Owner decisions

- **OD-1** — a defect found outside the plan's tasks is fixed in this run — owner, 2026-12-01: "fix it" — applies to: Rule outside-defect
- **OD-2** — a gate out of fix rounds stops the run — owner, 2026-12-01: "stop" — applies to: Rule spent-rounds
- **OD-3** — a check that cannot run as written is amended and the run goes on — owner, 2026-12-01: "amend it" — applies to: Rule wrong-check
- **OD-4** — an Outcome the session cannot show is listed in the close-out report — owner, 2026-12-01: "list it" — applies to: Rule unshown-outcome
- **OD-5** — a check only a person can do is listed and the plan closes over it — owner, 2026-12-01: "list it" — applies to: Rule person-check

## Sub-plans

### Sub-plan 1: Parser
- **Status:** [ ]
- **Plan:** ./2026-12-01-gm-sub-01-parser-plan.md
- **Goal:** the config is read.
- **Depends on:** none
- **Blocks:** Sub-plan 2
- **Parallel:** NO (blocks Sub-plan 2)

**Gate:**
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool parse "$f" > /dev/null || exit 1; done` — every fixture parses
- [ ] `make test-parse` passes

### Sub-plan 2: Report
- **Status:** [ ]
- **Plan:** ./2026-12-01-gm-sub-02-report-plan.md
- **Goal:** the report prints.
- **Depends on:** Sub-plan 1
- **Blocks:** none
- **Parallel:** NO (blocked by Sub-plan 1)

**Gate:**
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool report "$f" > /dev/null || exit 1; done` — every fixture prints a report
- [ ] `make test-parse test-report` passes
"""


def sub_plan(n, slug, done=False):
    text = CURRENT.replace("Date: 2026-12-01", "Date: 2026-12-01\nMaster: ./2026-12-01-gm-master-plan.md", 1)
    if done:
        text = text.replace("- **Status:** [ ]", "- **Status:** [x]").replace("- [ ] ", "- [x] ")
        text += "\n**Completed:** 2026-12-02 — commits: abc1234\n"
    return f"2026-12-01-gm-sub-0{n}-{slug}-plan.md", text


def master_folder(tmp, master=MASTER, subs=((1, "parser", False), (2, "report", False))):
    for n, slug, done in subs:
        name, text = sub_plan(n, slug, done)
        write(tmp, f"plans/{name}", text)
    return write(tmp, "plans/2026-12-01-gm-master-plan.md", master)


def variant(text, old, new):
    assert old in text, f"fixture drift: {old!r} not in the fixture"
    return text.replace(old, new)


GAP_VARIANTS = {
    "G-STATUS": lambda t: variant(t, "### Task 2.1: Print the report\n- **Status:** [ ]\n", "### Task 2.1: Print the report\n"),
    "G-PARALLEL": lambda t: variant(t, "- **Blocks:** none\n- **Dispatch:** NO", "- **Blocks:** none\n- **Parallel:** NO"),
    "G-OUTCOMES": lambda t: re.sub(r"\*\*Outcomes:\*\*.*?(?=\*\*Depends on)", "", t, flags=re.S),
    "G-OWNER-MISSING": lambda t: re.sub(r"## Owner decisions\n.*?(?=## Preflight)", "", t, flags=re.S),
    "G-OWNER-FORM": lambda t: variant(t, "applies to: Rule wrong-check\n", "applies to: Rule wrong-check\n  - a note under an entry\n"),
    "G-RULES": lambda t: re.sub(r"- \*\*OD-4\*\*.*\n", "", t),
    "G-GATE-HEADING": lambda t: variant(t, "### Stage 2 Gate\n", "**Stage gate:**\n"),
    "G-GOAL": lambda t: variant(t, "- [ ] **(goal)** ", "- [ ] "),
    "G-ROUTING": lambda t: variant(t, "- [ ] Dispatch roster — `0 of 2 tasks`", "- [ ] Dispatch roster — `0 of 2 tasks`, routed per `dispatching-parallel-agents/references/routing.md`"),
    "G-PROBE": lambda t: variant(t, "- [ ] Dispatch roster", "- [ ] Dispatch probe: a throwaway subagent returns a fixed string\n- [ ] Dispatch roster"),
    "G-REVIEW-SCOPE": lambda t: variant(t, "- [ ] Review scope declared — `review-scope: light — one small module`\n", ""),
    "G-DRY-RUN": lambda t: re.sub(r"\*\*Dry run\*\*.*?(?=## Stage 1)", "", t, flags=re.S),
}


@case("inspect-gaps: the current-format fixture carries no gap")
def _(tmp):
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-base-plan.md", CURRENT))
    check(rc == 0 and d is not None and d.get("gaps") == [], f"no gaps: {d and d.get('gaps')} {r.stderr.strip()[:200]}")


@case("inspect-gaps: each gap ID is raised by its one change and nothing else")
def _(tmp):
    for gid, change in GAP_VARIANTS.items():
        text = change(CURRENT)
        check(text != CURRENT, f"{gid}: the variant changes the fixture")
        rc, d, r = inspect(write(tmp, f"plans/{gid.lower()}/2026-12-01-base-plan.md", text))
        check(rc == 0 and d is not None and d.get("gaps") == [gid],
              f"{gid}: exactly [{gid}] (got {d and d.get('gaps')} {r.stderr.strip()[:160]})")


@case("inspect-gaps: a register gate running the full suite is G-REGISTER-SUITE")
def _(tmp):
    rc, d, r = inspect(master_folder(tmp))
    check(rc == 0 and d is not None and d.get("gaps") == [], f"the clean master: no gaps ({d and d.get('gaps')} {r.stderr.strip()[:160]})")
    # A finished first entry is history; the open second one still gets its gaps.
    done = variant(MASTER, "### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [x]")
    done = variant(done, "- [ ] `make test-parse` passes", "- [x] `make test-parse` passes\n- [x] the full test suite passes: `make test`")
    rc, d, r = inspect(master_folder(Path(tmp) / "done1", done, ((1, "parser", True), (2, "report", False))))
    check(rc == 0 and d is not None and d.get("gaps") == [], f"a finished entry's full-suite check is not a gap ({rc} {d and d.get('gaps')} {r.stderr.strip()[-200:]})")
    bad = variant(MASTER, "- [ ] `make test-parse test-report` passes", "- [ ] the full test suite passes: `make test`")
    rc, d, r = inspect(master_folder(Path(tmp) / "bad", bad))
    check(d is not None and d.get("gaps") == ["G-REGISTER-SUITE"], f"exactly [G-REGISTER-SUITE]: {d and d.get('gaps')}")


INSTANCE = 'README.md no longer says "beta"'


@case("inspect-gaps: a validator's class passes through as V-<CLASS>, from the open stages only")
def _(tmp):
    open2 = variant(CURRENT, "- [ ] `make test` passes", f"- [ ] {INSTANCE}")
    rc, d, r = inspect(write(tmp, "plans/a/2026-12-01-base-plan.md", open2))
    check(d is not None and d.get("gaps") == ["V-INSTANCE-SHAPED"], f"open stage: [V-INSTANCE-SHAPED] ({d and d.get('gaps')})")
    # The same check in a finished stage is history: it ran, it passed, it stays.
    done1 = variant(CURRENT, "- [ ] `make test-parse` passes over every fixture in `tests/fixtures/`",
                    f"- [x] `make test-parse` passes over every fixture in `tests/fixtures/`\n- [x] {INSTANCE}")
    done1 = variant(done1, "### Task 1.1: Parse sections\n- **Status:** [ ]", "### Task 1.1: Parse sections\n- **Status:** [x]")
    done1 = variant(done1, "- [ ] Baseline", "- [x] Baseline").replace("- [ ] Review", "- [x] Review").replace("- [ ] Dispatch", "- [x] Dispatch")
    rc, d, r = inspect(write(tmp, "plans/b/2026-12-01-base-plan.md", done1))
    check(d is not None and d.get("state") == "partial" and d.get("gaps") == [],
          f"done stage: partial, no gaps ({d and (d.get('state'), d.get('gaps'))} {r.stderr.strip()[:160]})")
    yes = variant(CURRENT, "### Task 2.1: Print the report\n- **Status:** [ ]\n- **Depends on:** Task 1.1\n- **Blocks:** none\n- **Dispatch:** NO",
                  "### Task 2.1: Print the report\n- **Status:** [ ]\n- **Depends on:** Task 1.1\n- **Blocks:** none\n- **Dispatch:** YES")
    rc, d, r = inspect(write(tmp, "plans/d/2026-12-01-base-plan.md", yes))
    check(d is not None and d.get("gaps") == ["V-YES-NO-SCOPE"], f"[V-YES-NO-SCOPE]: {d and d.get('gaps')}")


@case("inspect-gaps: the catalog and references/format-generations.md name the same gap IDs")
def _(tmp):
    r = run("gaps")
    ids = set(re.findall(r"^(G-[A-Z-]+)\b", r.stdout, re.M))
    check(r.returncode == 0 and len(ids) >= 13, f"`gaps` lists the catalog ({sorted(ids)})")
    ref = (SKILL / "references" / "format-generations.md").read_text(encoding="utf-8")
    table = set(re.findall(r"^\|\s*`?(G-[A-Z-]+)`?\s*\|", ref, re.M))
    check(ids == table, f"script only: {sorted(ids - table)}; table only: {sorted(table - ids)}")


# --- Task 1.3: inspect-master -----------------------------------------------------------

MASTER3 = variant(MASTER, "- **Blocks:** none\n- **Parallel:** NO (blocked by Sub-plan 1)",
                  "- **Blocks:** Sub-plan 3\n- **Parallel:** NO (blocked by Sub-plan 1)") + """
### Sub-plan 3: Export
- **Status:** [ ]
- **Plan:** ./2026-12-01-gm-sub-03-export-plan.md
- **Goal:** the report exports.
- **Depends on:** Sub-plan 2
- **Blocks:** none
- **Parallel:** NO (blocked by Sub-plan 2)

**Gate:**
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool export "$f" > /dev/null || exit 1; done` — every fixture exports
- [ ] `make test-export` passes
"""
MASTER3 = variant(MASTER3, "### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [x]")


def three_subs(tmp):
    folder = Path(tmp)
    master = master_folder(folder, MASTER3, ((1, "parser", True), (2, "report", False), (3, "export", False)))
    name, text = sub_plan(2, "report")
    write(folder, f"plans/{name}", variant(text, "### Task 1.1: Parse sections\n- **Status:** [ ]",
                                           "### Task 1.1: Parse sections\n- **Status:** [x]"))
    return master


def rows(d):
    return {r.get("entry"): (r.get("state"), r.get("action")) for r in d.get("subplans", [])}


@case("inspect-master: a master reads every sub-plan its register links")
def _(tmp):
    rc, d, r = inspect(three_subs(tmp))
    check(rc == 0 and d is not None, f"exit 0 with JSON ({rc} {r.stderr.strip()[-300:]})")
    if not d:
        return
    check(rows(d) == {1: ("completed", "skip"), 2: ("partial", "in-place"), 3: ("not-started", "regenerate")},
          f"rows skip / in-place / regenerate: {rows(d)}")
    check((d["kind"], d["state"], d["action"]) == ("master", "partial", "in-place"),
          f"the master itself in-place: {(d['kind'], d['state'], d['action'])}")
    text = run("inspect", Path(tmp) / "plans/2026-12-01-gm-master-plan.md").stdout
    check("2026-12-01-gm-sub-03-export-plan.md" in text and "regenerate" in text, "the text report lists the sub-plans")


@case("inspect-master: a register link to a missing file refuses the master")
def _(tmp):
    master = three_subs(tmp)
    (Path(tmp) / "plans/2026-12-01-gm-sub-03-export-plan.md").unlink()
    rc, d, r = inspect(master)
    check(d is not None and d["action"] == "refuse", f"master refuses: {d and d['action']}")
    miss = [x for x in (d or {}).get("subplans", []) if x.get("missing")]
    check(len(miss) == 1 and miss[0]["missing"] == "./2026-12-01-gm-sub-03-export-plan.md",
          f"the row says missing: <link>: {miss}")
    check("missing: ./2026-12-01-gm-sub-03-export-plan.md" in run("inspect", master).stdout, "the text report says so")


def run_state(repo, body):
    if not (Path(repo) / ".git").exists():
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
    (Path(repo) / ".claude").mkdir(parents=True, exist_ok=True)
    (Path(repo) / ".claude" / "plan-progress.json").write_text(json.dumps(body), encoding="utf-8")


@case("inspect-master: the run state of the plan decides legacy migration or a refusal")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    repo = Path(tmp) / "repo"
    run_state(repo, {"plan": "docs/plans/2026-12-01-base-plan.md", "phase": "task", "stage": 1, "task": "1.1"})
    rc, d, r = inspect(plan, "--repo", repo)
    run_info = (d or {}).get("run") or {}
    check(run_info.get("state") == "legacy" and "plan-state.py migrate" in run_info.get("command", ""),
          f"legacy run state: migrate command given ({run_info})")
    check(d is not None and d["action"] == "refuse", f"a legacy run state stops the migration too: {d and d['action']}")
    cmd = run_info.get("command", "")
    check('"legacy_evidence"' in cmd and '"completed": 0' in cmd and '"legacy_blocker"' not in cmd,
          f"no remediation_round: the command carries legacy_evidence, no blocker ({cmd})")
    run_state(repo, {"plan": "docs/plans/2026-12-01-base-plan.md", "phase": "handoff", "stage": 1,
                     "remediation_round": 0})
    rc, d, r = inspect(plan, "--repo", repo)
    cmd = ((d or {}).get("run") or {}).get("command", "")
    check('"legacy_blocker"' in cmd and '"handoff"' in cmd and '"legacy_evidence"' not in cmd,
          f"a legacy handoff: the command carries legacy_blocker ({cmd})")
    check(d is not None and d["action"] == "refuse", f"a legacy handoff refuses: {d and d['action']}")
    run_state(repo, {"schema_version": 2, "run_id": "11111111-2222-3333-4444-555555555555",
                     "plan": str(plan), "disposition": "working"})
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and d["action"] == "refuse" and "11111111-2222-3333-4444-555555555555" in json.dumps(d),
          f"a working run refuses, naming its id: {d and (d['action'], d.get('run'))}")
    run_state(repo, {"schema_version": 2, "run_id": "11111111-2222-3333-4444-555555555555",
                     "plan": "/elsewhere/2026-12-01-other-plan.md", "disposition": "working"})
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and d["action"] == "regenerate" and not d.get("run"),
          f"another plan's run changes nothing: {d and (d['action'], d.get('run'))}")
    run_state(repo, {"schema_version": 2, "run_id": "1", "plan": str(plan), "disposition": "complete"})
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and d["action"] == "regenerate", f"a finished run changes nothing: {d and d['action']}")


# --- Stage 1 gate, review round 1: each case pins one fix ------------------------------

STAGE1_DONE = (CURRENT.replace("### Task 1.1: Parse sections\n- **Status:** [ ]", "### Task 1.1: Parse sections\n- **Status:** [x]")
               .replace("- [ ] `make test-parse` passes over", "- [x] `make test-parse` passes over"))


@case("inspect-review: a `## Stage N Gate Report` heading is not a new, open stage")
def _(tmp):
    text = variant(STAGE1_DONE, "\n## Stage 2: Report", "\n## Stage 1 Gate Report\nAll green; no goal check here.\n\n## Stage 2: Report")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-report-plan.md", text))
    check(d is not None and d["gaps"] == [], f"no gap from the finished stage's report: {d and d['gaps']}")


@case("inspect-review: a task's acceptance boxes stay the task's")
def _(tmp):
    text = variant(LEGACY_PARTIAL, "- [x] ", "- [x] ") if False else """# Project Plan: acceptance
Date: 2026-03-01

## Stage 1: work

### Task 1.1: helper
- [x] write helper

**Acceptance criteria:**
- [ ] helper handles empty input

### Stage 1 Gate
- [ ] `make test`
"""
    rc, d, r = inspect(write(tmp, "plans/2026-03-01-acc-plan.md", text))
    check(d is not None and states(d).get("1.1") == ("partial", "checkbox"),
          f"Task 1.1 partial, not done: {d and states(d)}")


@case("inspect-review: commit evidence is put to the owner, and a red, WIP or revert subject is not evidence")
def _(tmp):
    plan = write(tmp, "plans/2026-05-12-nobullets-plan.md", LEGACY_NO_BULLETS)
    repo = Path(tmp) / "repo"
    subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
    git(repo, "commit", "-q", "--allow-empty", "-m", "Task 2.1: failing test (red)", date="2026-05-13T09:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "WIP Task 2.1", date="2026-05-13T09:30:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Revert \"Task 2.1: wire it\"", date="2026-05-13T09:40:00")
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and states(d).get("2.1") == ("unknown", "none"), f"no evidence from those subjects: {d and states(d)}")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Task 1.1: add the policy", date="2026-05-13T10:00:00")
    git(repo, "commit", "-q", "--allow-empty", "-m", "Task 2.1: wire it", date="2026-05-13T11:00:00")
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and {k: v[0] for k, v in states(d).items()} == {"1.1": "done", "2.1": "done"},
          f"both done by commit: {d and states(d)}")
    check(d is not None and d["action"] == "ask" and d.get("confirm_stages") == [1, 2],
          f"ask the owner to confirm stages 1 and 2: {d and (d['action'], d.get('confirm_stages'))}")
    check("confirm with the owner" in run("inspect", "--repo", repo, plan).stdout, "the text report says so")


@case("inspect-review: a commit counts for a task whose bullets were never ticked")
def _(tmp):
    plan = write(tmp, "plans/2026-03-01-pre-plan.md", LEGACY_PREFLIGHT_ONLY)
    repo = Path(tmp) / "repo"
    subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
    git(repo, "commit", "-q", "--allow-empty", "-m", "Task 1.1: first", date="2026-03-02T10:00:00")
    sha = git(repo, "rev-parse", "--short", "HEAD")
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and states(d).get("1.1") == ("done", f"commit {sha}") and states(d).get("1.2") == ("open", "checkbox"),
          f"1.1 done by its commit, 1.2 open: {d and states(d)}")


@case("inspect-review: the retired routing path in a finished entry or in history prose is not a gap")
def _(tmp):
    done = variant(MASTER, "### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [x]\n- **Note:** dispatched through dispatching-parallel-agents")
    done = variant(done, "- [ ] `make test-parse` passes", "- [x] `make test-parse` passes")
    rc, d, r = inspect(master_folder(Path(tmp) / "m", done, ((1, "parser", True), (2, "report", False))))
    check(d is not None and "G-ROUTING" not in d["gaps"], f"finished entry: {d and d['gaps']}")
    text = variant(CURRENT, "- The tool reads a config file", "- 2.0.0 removed dispatching-parallel-agents.\n- The tool reads a config file")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-hist-plan.md", text))
    check(d is not None and "G-ROUTING" not in d["gaps"], f"history prose: {d and d['gaps']}")
    text = variant(CURRENT, "- **Test:** `make test-report`", "- **Test:** `make test-report`; fan out via dispatching-parallel-agents")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-route-plan.md", text))
    check(d is not None and "G-ROUTING" in d["gaps"], f"a live route is still a gap: {d and d['gaps']}")


@case("inspect-review: a gate selector built by a finished stage's task is matched")
def _(tmp):
    text = (STAGE1_DONE.replace("- **Test:** `make test-parse`", "- **Test:** `python3 -m pytest tests/test_parse.py -k sections`")
            .replace("- [x] `make test-parse` passes over every fixture in `tests/fixtures/`",
                     "- [x] `python3 -m pytest tests/test_parse.py -k sections` passes")
            .replace("- [ ] `make test` passes", "- [ ] `python3 -m pytest tests/test_parse.py -k sections` still passes"))
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-sel-plan.md", text))
    check(d is not None and "V-SELECTOR-UNMATCHED" not in d["gaps"], f"matched in the whole plan: {d and d['gaps']}")


@case("inspect-review: a master row carries no finding from inside its sub-plans")
def _(tmp):
    folder = Path(tmp)
    master = master_folder(folder)
    name, text = sub_plan(2, "report")
    text = variant(text, "### Task 1.1: Parse sections\n- **Status:** [ ]\n- **Depends on:** none\n- **Blocks:** Task 2.1\n- **Dispatch:** NO",
                   "### Task 1.1: Parse sections\n- **Status:** [x]\n- **Depends on:** none\n- **Blocks:** Task 2.1\n- **Dispatch:** YES")
    text = variant(text, "- [ ] `make test-parse` passes over", "- [x] `make test-parse` passes over")
    write(folder, f"plans/{name}", text)
    rc, d, r = inspect(master)
    check(d is not None and not [g for g in d["gaps"] if g.startswith("V-")], f"master row: {d and d['gaps']}")
    sub = [x for x in (d or {}).get("subplans", []) if x.get("entry") == 2]
    check(sub and not [g for g in sub[0]["gaps"] if g.startswith("V-")], f"sub-plan row (finished stage): {sub and sub[0]['gaps']}")


@case("inspect-review: a run Preflight keeps its Dry run block; boxes after a ### subsection are read")
def _(tmp):
    ran = CURRENT.replace("- [ ] Baseline", "- [x] Baseline").replace("- [ ] Review scope", "- [x] Review scope").replace("- [ ] Dispatch roster", "- [x] Dispatch roster")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-ran-plan.md", ran))
    check(d is not None and d["action"] == "regenerate" and "G-DRY-RUN" not in d["gaps"], f"no G-DRY-RUN: {d and (d['action'], d['gaps'])}")
    later = variant(ran, "- Premises: none is HIGH risk.\n", "- Premises: none is HIGH risk.\n\n### Later checks\n- [ ] Dispatch probe: dispatch one agent\n")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-later-plan.md", later))
    check(d is not None and "G-PROBE" in d["gaps"], f"the unticked box after the subsection is read: {d and d['gaps']}")


@case("inspect-review: without --repo the report says the run state was not checked")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    rc, d, r = inspect(plan)
    check(d is not None and (d.get("run") or {}).get("state") == "not-checked", f"run not-checked: {d and d.get('run')}")
    check("run state not checked" in run("inspect", plan).stdout, "the text report says so")


@case("inspect-review: an unreadable plan exits 2")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    plan.chmod(0)
    r = run("inspect", plan)
    plan.chmod(0o644)
    check(r.returncode == 2 and "cannot read" in r.stderr, f"exit 2, cannot read ({r.returncode}: {r.stderr.strip()[:120]})")


# --- Task 2.1: snapshot -----------------------------------------------------------------

@case("snapshot: the copy is the plan's bytes, under .pre-migrate/, and printed")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT + "trailing bytes \u00e9\n")
    r = run("snapshot", plan)
    dest = plan.parent / ".pre-migrate" / (plan.name + ".orig")
    check(r.returncode == 0 and r.stdout.strip() == str(dest), f"exit 0 printing {dest} ({r.returncode}: {r.stdout.strip()} {r.stderr.strip()})")
    check(dest.is_file() and dest.read_bytes() == plan.read_bytes(), "byte-identical copy")


@case("snapshot: a second snapshot refuses and leaves the first copy alone")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    run("snapshot", plan)
    dest = plan.parent / ".pre-migrate" / (plan.name + ".orig")
    first = dest.read_bytes()
    plan.write_text(CURRENT + "changed\n", encoding="utf-8")
    r = run("snapshot", plan)
    check(r.returncode == 1 and f"snapshot exists: {dest}" in r.stderr, f"exit 1, snapshot exists ({r.returncode}: {r.stderr.strip()})")
    check(dest.read_bytes() == first, "the first copy's bytes are unchanged")


@case("snapshot: the plan walkers never read the copy as a plan")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    run("snapshot", plan)
    plans = plan.parent
    walked = sorted(str(p) for p in plans.rglob("*.md")) + sorted(str(p) for p in plans.glob("*.md"))
    check(walked == [str(plan), str(plan)], f"rglob/glob of *.md return only the plan: {walked}")


def guarded_writes(argvs):
    """Every path the script writes while running `argvs` in-process, ignoring reads."""
    import builtins, importlib.util, io, runpy
    writes = []
    real_open, real_replace, real_remove = builtins.open, os.replace, os.remove
    real_wt, real_wb, real_unlink, real_mkdir = Path.write_text, Path.write_bytes, Path.unlink, Path.mkdir
    real_symlink, real_os_open = os.symlink, os.open

    def note(p):
        writes.append(os.path.abspath(os.fspath(p)))

    def g_open(f, mode="r", *a, **k):
        if isinstance(f, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+"):
            note(f)
        return real_open(f, mode, *a, **k)

    def g_os_open(f, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            note(f)
        return real_os_open(f, flags, *a, **k)

    patches = [(builtins, "open", g_open), (os, "open", g_os_open),
               (os, "replace", lambda s, d, *a, **k: (note(d), real_replace(s, d, *a, **k))[1]),
               (os, "remove", lambda p, *a, **k: (note(p), real_remove(p, *a, **k))[1]),
               (os, "symlink", lambda s, d, *a, **k: (note(d), real_symlink(s, d, *a, **k))[1]),
               (Path, "write_text", lambda self, *a, **k: (note(self), real_wt(self, *a, **k))[1]),
               (Path, "write_bytes", lambda self, *a, **k: (note(self), real_wb(self, *a, **k))[1]),
               (Path, "unlink", lambda self, *a, **k: (note(self), real_unlink(self, *a, **k))[1]),
               (Path, "mkdir", lambda self, *a, **k: (note(self), real_mkdir(self, *a, **k))[1])]
    saved = [(o, n, getattr(o, n)) for o, n, _ in patches]
    old_argv, old_out, old_err = sys.argv, sys.stdout, sys.stderr
    try:
        for o, n, f in patches:
            setattr(o, n, f)
        for argv in argvs:
            sys.argv = [str(SCRIPT), *map(str, argv)]
            sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
            try:
                runpy.run_path(str(SCRIPT), run_name="__main__")
            except SystemExit:
                pass
    finally:
        for o, n, f in saved:
            setattr(o, n, f)
        sys.argv, sys.stdout, sys.stderr = old_argv, old_out, old_err
    return writes


# Every subcommand run over every fixture by the write guard; later tasks add theirs.
GUARD_RUNS = [
    lambda plan, repo: ("inspect", "--json", "--repo", repo, plan),
    lambda plan, repo: ("inspect", plan),
    lambda plan, repo: ("snapshot", plan),
    lambda plan, repo: ("snapshot", plan),
    lambda plan, repo: ("verify", plan, "--before", plan.parent / ".pre-migrate" / (plan.name + ".orig")),
    lambda plan, repo: ("verify", plan, "--regenerated"),
]


@case("snapshot: the script writes nothing but snapshots (and its own scratch copies)")
def _(tmp):
    import tempfile as _tf
    scratch = os.path.abspath(_tf.gettempdir())
    folder = Path(tmp) / "home"
    fixtures = [write(folder, f"plans/2026-12-01-f{i}-plan.md", text) for i, text in
                enumerate((CURRENT, LEGACY_PARTIAL, LEGACY_PREFLIGHT_ONLY, LEGACY_NO_BULLETS, STATUS_PLAN))]
    fixtures.append(master_folder(Path(tmp) / "m"))
    repo = Path(tmp) / "repo"
    subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
    git(repo, "commit", "-q", "--allow-empty", "-m", "Task 1.1: x", date="2026-12-02T10:00:00")
    writes = guarded_writes([g(plan, repo) for plan in fixtures for g in GUARD_RUNS])
    mine = os.path.abspath(tmp) + os.sep        # the fixtures' folder is never scratch
    outside = sorted({w for w in writes if "/.pre-migrate" not in w
                      and (w.startswith(mine) or not w.startswith(scratch + os.sep))})
    check(writes and not outside, f"writes outside .pre-migrate/ and the script's scratch folders: {outside[:5]} (of {len(writes)})")


# --- Task 2.2: verify-kept --------------------------------------------------------------

LEGACY_TWO = """# Project Plan: two stages
Date: 2026-03-01

## Preflight
- [x] Tools present

## Stage 1: parser

**Goal:** the config is read.

### Task 1.1: parse
- **Parallel:** NO
- [x] write the parser
- [x] its test

**Stage gate:**
- [x] `make test-parse`

## Stage 2: report

**Goal:** the report prints.

### Task 2.1: printer
- [x] write the printer
- [x] its test

### Task 2.2: exporter
- **Test:** `make test-export`

### Task 2.3: summary
- [ ] write the summary

**Stage gate:**
- [ ] `make test`
"""

OWNER_RULES = """## Owner decisions

- **OD-1** — a defect found outside this plan's tasks is fixed in this run — owner, 2026-12-20: "fix it" — applies to: Rule outside-defect
- **OD-2** — a gate out of fix rounds stops the run — owner, 2026-12-20: "stop" — applies to: Rule spent-rounds
- **OD-3** — a check that cannot run as written is amended and the run goes on — owner, 2026-12-20: "amend it" — applies to: Rule wrong-check
- **OD-4** — an Outcome the session cannot show is listed in the close-out report — owner, 2026-12-20: "list it" — applies to: Rule unshown-outcome
- **OD-5** — a check only a person can do is listed and the plan closes over it — owner, 2026-12-20: "list it" — applies to: Rule person-check

"""

MIGRATED_LINE = ('**Migrated:** 2026-12-20 — from G-STATUS, G-OUTCOMES, G-OWNER-MISSING, G-GATE-HEADING, G-GOAL; '
                 'done-state evidence: Stage 1: checkbox; Stage 2: checkbox (Task 2.1), '
                 'owner, 2026-12-20: "the exporter shipped in 1.4" (Task 2.2)')

FAITHFUL_TWO = """# Project Plan: two stages
Date: 2026-03-01
""" + MIGRATED_LINE + """

""" + OWNER_RULES + """## Preflight
- [x] Tools present

## Stage 1: parser

**Goal:** the config is read.

### Task 1.1: parse
- **Status:** [x]
- **Parallel:** NO
- [x] write the parser
- [x] its test

**Stage gate:**
- [x] `make test-parse`

## Stage 2: report

**Goal:** For the person running the tool, the report prints.
**Outcomes:** a person running the tool
- Works: `tool report cfg.ini` prints one line per section, then a summary line
**Depends on:** Stage 1
**Blocks:** none
**Risk:** LOW — one printer
**Rollback:** revert the summary

### Task 2.1: printer
- **Status:** [x]
- [x] write the printer
- [x] its test

### Task 2.2: exporter
- **Status:** [x]
- **Test:** `make test-export`

### Task 2.3: summary
- **Status:** [ ]
- **Depends on:** none
- **Blocks:** none
- **Dispatch:** NO
- **Test:** `make test-summary`
- **Red-Green max cycles:** 3

### Stage 2 Gate
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool report "$f" | tail -1 | grep -q '^summary:' || exit 1; done` — every fixture's report ends in a summary line
- [ ] `make test` passes
"""

BROKEN_TWO = {
    "DROPPED-HEADING": lambda t: variant(t, "### Task 1.1: parse\n", ""),
    "DONE-UNTICKED": lambda t: variant(t, "### Task 2.1: printer\n- **Status:** [x]", "### Task 2.1: printer\n- **Status:** [ ]"),
    "DONE-EDITED": lambda t: variant(t, "- [x] write the parser", "- [x] write the new parser"),
    "GATE-UNTICKED": lambda t: variant(t, "- [x] `make test-parse`", "- [ ] `make test-parse`"),
    "EVIDENCE-MISSING": lambda t: variant(t, 'owner, 2026-12-20: "the exporter shipped in 1.4" (Task 2.2)', "owner (Task 2.2)"),
}


def migrated_pair(tmp, after_text, before_text=LEGACY_TWO, name="2026-03-01-two-plan.md"):
    plan = write(tmp, f"plans/{name}", before_text)
    snap = run("snapshot", plan).stdout.strip()
    plan.write_text(after_text, encoding="utf-8")
    return plan, snap


def verify_classes(r):
    return sorted({l.split()[0] for l in r.stdout.splitlines() if l and l.split()[0].isupper() and "-" in l.split()[0]})


@case("verify-kept: a faithful in-place migration passes")
def _(tmp):
    plan, snap = migrated_pair(tmp, FAITHFUL_TWO)
    r = run("verify", plan, "--before", snap)
    check(r.returncode == 0, f"exit 0 ({r.returncode}: {r.stdout.strip()[:400]} {r.stderr.strip()[:200]})")
    warnings = pp.contract_warnings(FAITHFUL_TWO, str(plan))
    check(not warnings, f"no plan-parser contract warning: {warnings}")


@case("verify-kept: each broken migration exits 1 with exactly its class")
def _(tmp):
    for cls, mutate in BROKEN_TWO.items():
        plan, snap = migrated_pair(Path(tmp) / cls, mutate(FAITHFUL_TWO))
        r = run("verify", plan, "--before", snap)
        got = verify_classes(r)
        check(r.returncode == 1 and got == [cls], f"{cls}: exit 1 with only it ({r.returncode}, {got}: {r.stdout.strip()[:300]})")
        check(all(re.search(r"\bline \d+", l) for l in r.stdout.splitlines() if l.startswith(cls)),
              f"{cls}: each finding names its line")


# --- Task 2.3: verify-current -----------------------------------------------------------

CURRENT_BROKEN = {
    "G-STATUS": lambda t: variant(t, "### Task 2.3: summary\n- **Status:** [ ]\n", "### Task 2.3: summary\n"),
    "G-OUTCOMES": lambda t: variant(t, "**Outcomes:** a person running the tool\n- Works: `tool report cfg.ini` prints one line per section, then a summary line\n", ""),
    "G-OWNER-MISSING": lambda t: variant(t, OWNER_RULES, ""),
    "G-RULES": lambda t: variant(t, "- **OD-4** — an Outcome the session cannot show is listed in the close-out report — owner, 2026-12-20: \"list it\" — applies to: Rule unshown-outcome\n", ""),
    "G-GATE-HEADING": lambda t: variant(t, "### Stage 2 Gate\n", "**Stage gate:**\n"),
    "G-GOAL": lambda t: variant(t, "- [ ] **(goal)** `for f", "- [ ] `for f"),
}


@case("verify-current: an in-place migration whose open part misses a current rule exits 1 naming it")
def _(tmp):
    for gid, mutate in CURRENT_BROKEN.items():
        plan, snap = migrated_pair(Path(tmp) / gid, mutate(FAITHFUL_TWO))
        r = run("verify", plan, "--before", snap)
        got = verify_classes(r)
        check(r.returncode == 1 and gid in got and not [c for c in got if not c.startswith(("G-", "V-"))],
              f"{gid}: exit 1 naming it, no kept-work class ({r.returncode}, {got}: {r.stdout.strip()[:300]})")


REGENERATED = variant(CURRENT, "Date: 2026-12-01\n", "Date: 2026-12-01\n**Supersedes:** `.pre-migrate/2026-12-01-regen-plan.md.orig`\n")


@case("verify-current: --regenerated needs today's format on the whole plan, a Dry run, and a resolving Supersedes line")
def _(tmp):
    cases = {
        "ok": (REGENERATED, None),
        "SUPERSEDES-MISSING": (variant(REGENERATED, "**Supersedes:** `.pre-migrate/2026-12-01-regen-plan.md.orig`\n", ""), "SUPERSEDES-MISSING"),
        "SUPERSEDES-UNRESOLVED": (variant(REGENERATED, "regen-plan.md.orig", "other-plan.md.orig"), "SUPERSEDES-MISSING"),
        "G-DRY-RUN": (re.sub(r"\*\*Dry run\*\*.*?(?=\n## Stage 1)", "", REGENERATED, flags=re.S), "G-DRY-RUN"),
        "G-OUTCOMES": (re.sub(r"\*\*Outcomes:\*\*.*?(?=\*\*Depends on)", "", REGENERATED, flags=re.S), "G-OUTCOMES"),
    }
    for name, (text, want) in cases.items():
        plan = write(Path(tmp) / name, "plans/2026-12-01-regen-plan.md", LEGACY_PREFLIGHT_ONLY)
        run("snapshot", plan)
        plan.write_text(text, encoding="utf-8")
        r = run("verify", plan, "--regenerated")
        got = verify_classes(r)
        if want is None:
            check(r.returncode == 0, f"{name}: exit 0 ({r.returncode}: {r.stdout.strip()[:300]} {r.stderr.strip()[:200]})")
        else:
            check(r.returncode == 1 and want in got, f"{name}: exit 1 naming {want} ({r.returncode}, {got}: {r.stdout.strip()[:300]})")


MASTER_MIGRATED = variant(MASTER, "Date: 2026-12-01\n", "Date: 2026-12-01\n**Migrated:** 2026-12-20 — from G-GOAL; done-state evidence: none\n")


@case("verify-current: a master is checked against its register and its open gates")
def _(tmp):
    def master_pair(where, after):
        master = master_folder(Path(tmp) / where)
        snap = run("snapshot", master).stdout.strip()
        master.write_text(after, encoding="utf-8")
        return master, snap
    master, snap = master_pair("ok", MASTER_MIGRATED)
    r = run("verify", master, "--before", snap)
    check(r.returncode == 0, f"faithful master: exit 0 ({r.returncode}: {r.stdout.strip()[:300]} {r.stderr.strip()[:200]})")
    master, snap = master_pair("flip", variant(MASTER_MIGRATED, "### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [x]"))
    r = run("verify", master, "--before", snap)
    got = verify_classes(r)
    check(r.returncode == 1 and any(c.startswith("REGISTER-") for c in got),
          f"an entry flipped [x] over an unclosed sub-plan: REGISTER-* ({r.returncode}, {got}: {r.stdout.strip()[:300]})")
    master, snap = master_pair("goal", variant(MASTER_MIGRATED, "- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool report", "- [ ] `for f in tests/fixtures/*.ini; do ./tool report"))
    r = run("verify", master, "--before", snap)
    check(r.returncode == 1 and "G-GOAL" in verify_classes(r), f"an open entry's gate without (goal): G-GOAL ({r.returncode}, {verify_classes(r)})")


# --- Stage 2 gate: roundtrip ------------------------------------------------------------

OPEN_STAGE_HEAD = """**Goal:** For the person running the tool, the work is done.
**Outcomes:** a person running the tool
- Works: `tool run cfg.ini` runs every step over the config
**Depends on:** none
**Blocks:** none
**Risk:** LOW — small steps
**Rollback:** revert the open tasks
"""

OPEN_GATE = """### Stage 1 Gate
- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool run "$f" > /dev/null || exit 1; done` — every fixture config runs
- [ ] `make test` passes
"""


def open_task(tid, title, mark, test):
    return (f"### Task {tid}: {title}\n- **Status:** [{mark}]\n- **Depends on:** none\n- **Blocks:** none\n"
            f"- **Dispatch:** NO\n- **Test:** `{test}`\n- **Red-Green max cycles:** 3\n")


FAITHFUL_PARTIAL = ("# Project Plan: legacy demo\nDate: 2026-03-01\n"
    "**Migrated:** 2026-12-20 — from G-STATUS, G-OUTCOMES, G-OWNER-MISSING, G-GOAL; done-state evidence: Stage 1: checkbox\n\n"
    + OWNER_RULES + "## Preflight\n- [x] Tools present\n\n## Stage 1: work\n\n" + OPEN_STAGE_HEAD + """
### Task 1.1: all ticked
- **Status:** [x]
- **Parallel:** NO
- [x] write the parser
- [x] its test

""" + open_task("1.2", "half ticked", "~", "make test-print") + "\n" + open_task("1.3", "nothing ticked", " ", "make test-export")
    + "\n" + OPEN_GATE)

STATUS_BEFORE = variant(STATUS_PLAN, "Date: 2026-10-01\n", "Date: 2026-10-01\n\n## Preflight\n- [x] Tools present\n")

FAITHFUL_STATUS = ("# Project Plan: status demo\nDate: 2026-10-01\n"
    "**Migrated:** 2026-12-20 — from G-OUTCOMES, G-OWNER-MISSING, G-GOAL; done-state evidence: Stage 1: status\n\n"
    + OWNER_RULES + "## Preflight\n- [x] Tools present\n\n## Stage 1: work\n\n" + OPEN_STAGE_HEAD + """
### Task 1.1: first
- **Status:** [x]
- **Test:** `true`

""" + open_task("1.2", "second", "~", "make test-second") + "\n" + open_task("1.3", "third", " ", "make test-third")
    + "\n" + OPEN_GATE)

MASTER_ONE_DONE = variant(variant(MASTER, "### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [x]"),
                          "- [ ] `make test-parse` passes", "- [x] `make test-parse` passes")
MASTER_ONE_DONE = variant(MASTER_ONE_DONE, "- [ ] **(goal)** `for f in tests/fixtures/*.ini; do ./tool parse", "- [x] **(goal)** `for f in tests/fixtures/*.ini; do ./tool parse")
FAITHFUL_MASTER = variant(MASTER_ONE_DONE, "Date: 2026-12-01\n", "Date: 2026-12-01\n**Migrated:** 2026-12-20 — from none; done-state evidence: none\n")

# (name, plan file name, before, faithful after, {class: (old, new)} for the four breaks)
ROUNDTRIP = [
    ("two-stage legacy", "2026-03-01-two-plan.md", LEGACY_TWO, FAITHFUL_TWO, {
        "DROPPED-HEADING": ("### Task 1.1: parse\n", ""),
        "DONE-UNTICKED": ("### Task 2.1: printer\n- **Status:** [x]", "### Task 2.1: printer\n- **Status:** [ ]"),
        "DONE-EDITED": ("- [x] write the parser", "- [x] write the new parser"),
        "GATE-UNTICKED": ("- [x] `make test-parse`", "- [ ] `make test-parse`")}),
    ("partly ticked legacy", "2026-03-01-legacy-plan.md", LEGACY_PARTIAL, FAITHFUL_PARTIAL, {
        "DROPPED-HEADING": ("### Task 1.1: all ticked\n", ""),
        "DONE-UNTICKED": ("### Task 1.1: all ticked\n- **Status:** [x]", "### Task 1.1: all ticked\n- **Status:** [ ]"),
        "DONE-EDITED": ("- [x] write the parser", "- [x] write the new parser"),
        "GATE-UNTICKED": ("- [x] Tools present", "- [ ] Tools present")}),
    ("status plan", "2026-10-01-status-plan.md", STATUS_BEFORE, FAITHFUL_STATUS, {
        "DROPPED-HEADING": ("### Task 1.1: first\n", ""),
        "DONE-UNTICKED": ("### Task 1.1: first\n- **Status:** [x]", "### Task 1.1: first\n- **Status:** [ ]"),
        "DONE-EDITED": ("### Task 1.1: first\n- **Status:** [x]\n- **Test:** `true`", "### Task 1.1: first\n- **Status:** [x]\n- **Test:** `true; true`"),
        "GATE-UNTICKED": ("- [x] Tools present", "- [ ] Tools present")}),
    ("master", "2026-12-01-gm-master-plan.md", MASTER_ONE_DONE, FAITHFUL_MASTER, {
        "DROPPED-HEADING": ("### Sub-plan 1: Parser\n", ""),
        "DONE-UNTICKED": ("### Sub-plan 1: Parser\n- **Status:** [x]", "### Sub-plan 1: Parser\n- **Status:** [ ]"),
        "DONE-EDITED": ("- **Goal:** the config is read.", "- **Goal:** the config is parsed."),
        "GATE-UNTICKED": ("- [x] `make test-parse` passes", "- [ ] `make test-parse` passes")}),
]


def roundtrip_plan(where, name, before, after):
    if name.endswith("-master-plan.md"):
        plan = master_folder(where, before, ((1, "parser", True), (2, "report", False)))
    else:
        plan = write(where, f"plans/{name}", before)
    snap = run("snapshot", plan)
    plan.write_text(after, encoding="utf-8")
    return plan, snap


@case("roundtrip: snapshot, a faithful migration and verify pass on every fixture; each of its four breaks fails with its class")
def _(tmp):
    for label, name, before, after, breaks in ROUNDTRIP:
        where = Path(tmp) / label.replace(" ", "-")
        plan, snap = roundtrip_plan(where / "ok", name, before, after)
        check(snap.returncode == 0, f"{label}: snapshot exit 0 ({snap.returncode}: {snap.stderr.strip()})")
        r = run("verify", plan, "--before", snap.stdout.strip())
        check(r.returncode == 0, f"{label}: faithful verify exit 0 ({r.returncode}: {r.stdout.strip()[:400]} {r.stderr.strip()[:200]})")
        for cls, (old, new) in breaks.items():
            plan, snap = roundtrip_plan(where / cls, name, before, variant(after, old, new))
            r = run("verify", plan, "--before", snap.stdout.strip())
            check(r.returncode == 1 and verify_classes(r) == [cls],
                  f"{label} / {cls}: exit 1 with only it ({r.returncode}, {verify_classes(r)}: {r.stdout.strip()[:300]})")


@case("inspect-gaps: a done task inside an open stage is history, never a gap")
def _(tmp):
    text = variant(FAITHFUL_PARTIAL, "- **Parallel:** NO\n- [x] write the parser", "- **Parallel:** NO\n- **Test:** the parser — `make test-parse`\n- [x] write the parser")
    rc, d, r = inspect(write(tmp, "plans/2026-03-01-legacy-plan.md", text))
    check(d is not None and d["gaps"] == [], f"no G-PARALLEL or V- class from done Task 1.1: {d and d['gaps']}")
    text = variant(FAITHFUL_PARTIAL, "- **Dispatch:** NO\n- **Test:** `make test-print`", "- **Parallel:** NO\n- **Test:** `make test-print`")
    rc, d, r = inspect(write(Path(tmp) / "open", "plans/2026-03-01-legacy-plan.md", text))
    check(d is not None and "G-PARALLEL" in d["gaps"], f"an open task's Parallel is still a gap: {d and d['gaps']}")


# --- Stage 2 gate, review round 2: each case pins one fix ------------------------------

def verify_pair(where, before, after, name="2026-03-01-two-plan.md"):
    plan, snap = migrated_pair(where, after, before, name)
    return run("verify", plan, "--before", snap)


def regen_text(name):
    return variant(CURRENT, "Date: 2026-12-01\n", f"Date: 2026-12-01\n**Supersedes:** `.pre-migrate/{name}.orig`\n")


@case("verify-review: --regenerated refuses to replace a plan that had done work, and needs the owner for unknown stages")
def _(tmp):
    name = "2026-03-01-two-plan.md"
    plan = write(tmp, f"plans/{name}", LEGACY_TWO)
    run("snapshot", plan)
    plan.write_text(regen_text(name), encoding="utf-8")
    r = run("verify", plan, "--regenerated")
    check(r.returncode == 1 and "REGENERATED-DONE-WORK" in verify_classes(r), f"done work in the snapshot ({r.returncode}, {verify_classes(r)})")
    name = "2026-05-12-nobullets-plan.md"
    plan = write(Path(tmp) / "u", f"plans/{name}", LEGACY_NO_BULLETS)
    run("snapshot", plan)
    plan.write_text(regen_text(name), encoding="utf-8")
    r = run("verify", plan, "--regenerated")
    check(r.returncode == 1 and "EVIDENCE-MISSING" in verify_classes(r), f"unknown stages need the owner ({r.returncode}, {verify_classes(r)})")
    answered = variant(regen_text(name), "Date: 2026-12-01\n", 'Date: 2026-12-01\n**Migrated:** 2026-12-20 — regenerated; done-state evidence: Stage 1: owner, 2026-12-20: "never started"; Stage 2: owner, 2026-12-20: "never started"\n')
    plan.write_text(answered, encoding="utf-8")
    r = run("verify", plan, "--regenerated")
    check(r.returncode == 0, f"with the owner's answers it passes ({r.returncode}: {r.stdout.strip()[:300]})")


@case("verify-review: a ticked box is matched where it stands, not by its text anywhere")
def _(tmp):
    before = LEGACY_TWO.replace("- [x] Tools present", "- [x] `make test-parse`")
    after = (FAITHFUL_TWO.replace("- [x] Tools present", "- [x] `make test-parse`")
             .replace("**Stage gate:**\n- [x] `make test-parse`", "**Stage gate:**"))
    r = verify_pair(Path(tmp) / "a", before, after)
    check(r.returncode == 1 and "GATE-UNTICKED" in verify_classes(r), f"a removed box with a twin in Preflight ({r.returncode}, {verify_classes(r)})")
    after = FAITHFUL_TWO.replace("**Stage gate:**\n- [x] `make test-parse`", "**Stage gate:**\n- [X] `make test-parse`")
    r = verify_pair(Path(tmp) / "b", LEGACY_TWO, after)
    check(r.returncode == 0, f"[X] and [x] are the same tick ({r.returncode}: {r.stdout.strip()[:200]})")


@case("verify-review: --before must be this plan's snapshot, a plan, and differ from the plan")
def _(tmp):
    plan, snap = migrated_pair(tmp, FAITHFUL_TWO)
    for bad, why in ((os.devnull, "/dev/null"), (plan, "the plan itself")):
        r = run("verify", plan, "--before", bad)
        check(r.returncode == 2, f"{why}: exit 2 ({r.returncode}: {r.stdout.strip()[:120]} {r.stderr.strip()[:120]})")
    plan2 = write(Path(tmp) / "same", "plans/2026-03-01-two-plan.md", LEGACY_TWO)
    snap2 = run("snapshot", plan2).stdout.strip()
    r = run("verify", plan2, "--before", snap2)
    check(r.returncode == 2 and "unchanged" in r.stderr, f"an unmigrated plan: exit 2 ({r.returncode}: {r.stderr.strip()[:120]})")
    Path(snap2).write_text("# not a plan\n", encoding="utf-8")
    plan2.write_text(FAITHFUL_TWO, encoding="utf-8")
    r = run("verify", plan2, "--before", snap2)
    check(r.returncode == 2, f"a snapshot with no plan structure: exit 2 ({r.returncode}: {r.stderr.strip()[:120]})")


@case("verify-review: a failed snapshot write leaves no .orig and exits 2")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    (plan.parent / ".pre-migrate").mkdir()
    (plan.parent / ".pre-migrate").chmod(0o500)
    r = run("snapshot", plan)
    (plan.parent / ".pre-migrate").chmod(0o700)
    check(r.returncode == 2 and not list((plan.parent / ".pre-migrate").iterdir()),
          f"exit 2, nothing left behind ({r.returncode}: {r.stderr.strip()[:160]})")
    plan = write(Path(tmp) / "f", "plans/2026-12-01-base-plan.md", CURRENT)
    (plan.parent / ".pre-migrate").write_text("a file, not a folder\n")
    r = run("snapshot", plan)
    check(r.returncode == 2, f"a file named .pre-migrate: exit 2 ({r.returncode}: {r.stderr.strip()[:160]})")


@case("verify-review: a newly ticked gate box needs the owner's answer for its stage")
def _(tmp):
    after = FAITHFUL_PARTIAL.replace("- [ ] `make test` passes", "- [x] `make test` passes")
    r = verify_pair(tmp, LEGACY_PARTIAL, after, "2026-03-01-legacy-plan.md")
    check(r.returncode == 1 and "EVIDENCE-MISSING" in verify_classes(r), f"newly ticked box ({r.returncode}, {verify_classes(r)})")


ALL_DONE = (LEGACY_TWO.replace("### Task 2.2: exporter\n- **Test:** `make test-export`", "### Task 2.2: exporter\n- [x] export it")
            .replace("- [ ] write the summary", "- [x] write the summary").replace("- [ ] `make test`", "- [x] `make test`"))
ALL_DONE_MIGRATED = (ALL_DONE.replace("Date: 2026-03-01\n", "Date: 2026-03-01\n**Migrated:** 2026-12-20 — from G-STATUS; done-state evidence: Stage 1: checkbox; Stage 2: checkbox\n")
                     .replace("### Task 1.1: parse\n", "### Task 1.1: parse\n- **Status:** [x]\n")
                     .replace("### Task 2.1: printer\n", "### Task 2.1: printer\n- **Status:** [x]\n")
                     .replace("### Task 2.2: exporter\n", "### Task 2.2: exporter\n- **Status:** [x]\n")
                     .replace("### Task 2.3: summary\n", "### Task 2.3: summary\n- **Status:** [x]\n"))


@case("verify-review: a finished stage cannot lose its heading, and a done task cannot change stage or be doubled")
def _(tmp):
    r = verify_pair(Path(tmp) / "a", ALL_DONE, variant(ALL_DONE_MIGRATED, "## Stage 2: report\n\n**Goal:** the report prints.\n", ""))
    got = verify_classes(r)
    check(r.returncode == 1 and "DROPPED-HEADING" in got and "DONE-MOVED" in got, f"dropped finished Stage 2 ({r.returncode}, {got})")
    task11 = "### Task 1.1: parse\n- **Status:** [x]\n- **Parallel:** NO\n- [x] write the parser\n- [x] its test\n\n"
    moved = variant(FAITHFUL_TWO, task11, "").replace("### Task 2.1: printer", task11 + "### Task 2.1: printer")
    r = verify_pair(Path(tmp) / "b", LEGACY_TWO, moved)
    check(r.returncode == 1 and "DONE-MOVED" in verify_classes(r), f"done Task 1.1 moved into open Stage 2 ({r.returncode}, {verify_classes(r)})")
    doubled = FAITHFUL_TWO.replace("### Task 2.3: summary", "### Task 2.2: exporter again\n- **Status:** [x]\n\n### Task 2.3: summary")
    r = verify_pair(Path(tmp) / "c", LEGACY_TWO, doubled)
    check(r.returncode == 1 and "DUPLICATE-ID" in verify_classes(r), f"a second Task 2.2 ({r.returncode}, {verify_classes(r)})")


@case("verify-review: --regenerated's Supersedes must name this plan's own snapshot")
def _(tmp):
    name = "2026-12-01-regen-plan.md"
    plan = write(tmp, f"plans/{name}", LEGACY_PREFLIGHT_ONLY)
    run("snapshot", plan)
    other = write(tmp, "plans/2026-12-01-other-plan.md", LEGACY_PREFLIGHT_ONLY)
    run("snapshot", other)
    for target in (f".pre-migrate/../{name}", ".pre-migrate/2026-12-01-other-plan.md.orig", str(plan.parent / ".pre-migrate" / "2026-12-01-other-plan.md.orig")):
        plan.write_text(variant(regen_text(name), f".pre-migrate/{name}.orig", target), encoding="utf-8")
        r = run("verify", plan, "--regenerated")
        check(r.returncode == 1 and "SUPERSEDES-MISSING" in verify_classes(r), f"{target}: refused ({r.returncode}, {verify_classes(r)})")


@case("verify-review: a migration may not close the plan")
def _(tmp):
    after = (LEGACY_PARTIAL.replace("Date: 2026-03-01\n", "Date: 2026-03-01\n**Migrated:** 2026-12-20 — from none; done-state evidence: Stage 1: checkbox\n")
             + "\n**Completed:** 2026-12-20 — commits: none\n")
    r = verify_pair(tmp, LEGACY_PARTIAL, after, "2026-03-01-legacy-plan.md")
    check(r.returncode == 1 and "CLOSED-BY-MIGRATION" in verify_classes(r), f"an added Completed line ({r.returncode}, {verify_classes(r)})")


@case("verify-review: a done task's Status text is history; only its box may change")
def _(tmp):
    before = STATUS_BEFORE.replace("### Task 1.1: first\n- **Status:** [x]", "### Task 1.1: first\n- **Status:** [x] — verified abc123")
    r = verify_pair(tmp, before, FAITHFUL_STATUS, "2026-10-01-status-plan.md")
    check(r.returncode == 1 and "DONE-EDITED" in verify_classes(r), f"the Status line's text was dropped ({r.returncode}, {verify_classes(r)})")


@case("verify-review: verify never demands a change it forbids")
def _(tmp):
    before = LEGACY_PARTIAL.replace("- [x] Tools present", "- [x] Tools present\n- [x] Dispatch probe: one agent answered\n- [ ] Baseline green")
    after = FAITHFUL_PARTIAL.replace("- [x] Tools present", "- [x] Tools present\n- [ ] Baseline green")
    r = verify_pair(Path(tmp) / "probe", before, after, "2026-03-01-legacy-plan.md")
    check("GATE-UNTICKED" not in verify_classes(r), f"removing a ticked probe line G-PROBE asks for ({verify_classes(r)})")
    shape = '- [x] README.md no longer says "beta"'
    before = LEGACY_PARTIAL.replace("- [ ] `make test`", "- [ ] `make test`\n" + shape)
    after = FAITHFUL_PARTIAL.replace("- [ ] `make test` passes", "- [ ] `make test` passes\n" + shape)
    r = verify_pair(Path(tmp) / "shape", before, after, "2026-03-01-legacy-plan.md")
    check(r.returncode == 0, f"a passed, old-shaped gate box in an open stage is history ({r.returncode}: {r.stdout.strip()[:300]})")
    fenced = "### Task 1.1: parse\n- **Parallel:** NO\n```\n- **Status:** [ ]\n```\n"
    before = LEGACY_TWO.replace("### Task 1.1: parse\n- **Parallel:** NO\n", fenced)
    after = FAITHFUL_TWO.replace("### Task 1.1: parse\n- **Status:** [x]\n- **Parallel:** NO\n", "### Task 1.1: parse\n- **Status:** [x]\n- **Parallel:** NO\n```\n- **Status:** [ ]\n```\n")
    r = verify_pair(Path(tmp) / "fence", before, after)
    check(not [c for c in verify_classes(r) if c.startswith("CONTRACT-")], f"a contract warning the snapshot already had is not new ({verify_classes(r)}: {r.stdout.strip()[:200]})")


@case("verify-review: a master's register check follows links into subfolders")
def _(tmp):
    folder = Path(tmp)
    name, text = sub_plan(2, "report")
    write(folder, f"plans/sub/{name}", text.replace("Master: ./", "Master: ../"))
    name1, text1 = sub_plan(1, "parser")
    write(folder, f"plans/{name1}", text1)
    before = MASTER.replace("./2026-12-01-gm-sub-02-report-plan.md", "./sub/2026-12-01-gm-sub-02-report-plan.md")
    master = write(folder, "plans/2026-12-01-gm-master-plan.md", before)
    snap = run("snapshot", master).stdout.strip()
    master.write_text(variant(MASTER_MIGRATED.replace("./2026-12-01-gm-sub-02-report-plan.md", "./sub/2026-12-01-gm-sub-02-report-plan.md"),
                              "### Sub-plan 2: Report\n- **Status:** [ ]", "### Sub-plan 2: Report\n- **Status:** [x]"), encoding="utf-8")
    r = run("verify", master, "--before", snap)
    check(r.returncode == 1 and any(c.startswith("REGISTER-") for c in verify_classes(r)),
          f"entry 2 [x] over an unclosed sub-plan in sub/ ({r.returncode}, {verify_classes(r)}: {r.stdout.strip()[:200]})")


@case("verify-review: a file ending on a task heading reads; an old **Migrated:** line is not this migration's")
def _(tmp):
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-eof-plan.md", CURRENT + "\n### Task 2.2: last"))
    check(rc == 0 and d is not None, f"inspect reads it ({rc}: {r.stderr.strip()[-160:]})")
    before = LEGACY_TWO.replace("Date: 2026-03-01\n", "Date: 2026-03-01\n" + MIGRATED_LINE + "\n")
    r = verify_pair(Path(tmp) / "m", before, FAITHFUL_TWO)
    check(r.returncode == 1 and "MIGRATED-MISSING" in verify_classes(r), f"the snapshot's own Migrated line ({r.returncode}, {verify_classes(r)})")


# --- Stage 2 gate, round 3 (OD-4) -------------------------------------------------------

@case("verify-round3: a regenerated plan claims no done work, and must differ from its snapshot")
def _(tmp):
    name = "2026-12-01-regen-plan.md"
    plan = write(tmp, f"plans/{name}", LEGACY_PREFLIGHT_ONLY)
    run("snapshot", plan)
    claimed = regen_text(name).replace("- **Status:** [ ]", "- **Status:** [x]").replace("- [ ] ", "- [x] ")
    plan.write_text(claimed, encoding="utf-8")
    r = run("verify", plan, "--regenerated")
    check(r.returncode == 1 and "REGENERATED-CLAIMS-WORK" in verify_classes(r), f"all [x] ({r.returncode}, {verify_classes(r)})")
    plan2 = write(Path(tmp) / "same", f"plans/{name}", regen_text(name))
    run("snapshot", plan2)
    r = run("verify", plan2, "--regenerated")
    check(r.returncode == 2 and "unchanged" in r.stderr, f"snapshot taken after the rewrite: exit 2 ({r.returncode}: {r.stderr.strip()[:120]})")


@case("verify-round3: a snapshot an earlier verified migration used is refused once the plan has moved on")
def _(tmp):
    plan, snap = migrated_pair(tmp, FAITHFUL_TWO)
    r = run("verify", plan, "--before", snap)
    check(r.returncode == 0, f"migration 1 verifies ({r.returncode}: {r.stdout.strip()[:200]})")
    r = run("verify", plan, "--before", snap)
    check(r.returncode == 0, f"verifying the same bytes again still passes ({r.returncode}: {r.stderr.strip()[:200]})")
    ran = FAITHFUL_TWO.replace("### Task 2.3: summary\n- **Status:** [ ]", "### Task 2.3: summary\n- **Status:** [x]")
    plan.write_text(ran, encoding="utf-8")
    r = run("snapshot", plan)
    check(r.returncode == 1 and "earlier migration was verified" in r.stderr and ".verified" in r.stderr, f"snapshot says why it refuses, naming both files ({r.returncode}: {r.stderr.strip()[:160]})")
    dropped = ran.replace("### Task 2.3: summary\n- **Status:** [x]\n", "")
    for text, why in ((dropped, "Task 2.3 dropped, no new Migrated line"),
                      (dropped.replace(MIGRATED_LINE, MIGRATED_LINE + "\n**Migrated:** 2026-12-21 — again"), "with a second Migrated line")):
        plan.write_text(text, encoding="utf-8")
        r = run("verify", plan, "--before", snap)
        check(r.returncode == 2 and str(snap).endswith(".orig") and "changed since" in r.stderr,
              f"{why}: exit 2, stale snapshot ({r.returncode}: {r.stdout.strip()[:120]} {r.stderr.strip()[:160]})")


@case("verify-round3: a partly done task or entry may not lose its progress")
def _(tmp):
    after = FAITHFUL_STATUS.replace("### Task 1.2: second\n- **Status:** [~]", "### Task 1.2: second\n- **Status:** [ ]")
    r = verify_pair(tmp, STATUS_BEFORE, after, "2026-10-01-status-plan.md")
    check(r.returncode == 1 and "PARTIAL-UNTICKED" in verify_classes(r), f"[~] to [ ] ({r.returncode}, {verify_classes(r)})")


@case("verify-round3: a partly done task or entry may not be dropped or moved either")
def _(tmp):
    t12 = "### Task 1.2: second\n- **Status:** [~]\n- **Depends on:** none\n- **Blocks:** none\n- **Dispatch:** NO\n- **Test:** `make test-second`\n- **Red-Green max cycles:** 3\n\n"
    r = verify_pair(Path(tmp) / "drop", STATUS_BEFORE, variant(FAITHFUL_STATUS, t12, ""), "2026-10-01-status-plan.md")
    check(r.returncode == 1 and "DROPPED-HEADING" in verify_classes(r), f"[~] Task 1.2 deleted ({r.returncode}, {verify_classes(r)})")
    before = MASTER.replace("### Sub-plan 1: Parser\n- **Status:** [ ]", "### Sub-plan 1: Parser\n- **Status:** [~]")
    master = master_folder(Path(tmp) / "m", before)
    snap = run("snapshot", master).stdout.strip()
    entry1 = before[before.index("### Sub-plan 1: Parser"):before.index("### Sub-plan 2: Report")]
    master.write_text(variant(MASTER_MIGRATED, MASTER_MIGRATED[MASTER_MIGRATED.index("### Sub-plan 1: Parser"):MASTER_MIGRATED.index("### Sub-plan 2: Report")], ""), encoding="utf-8")
    r = run("verify", master, "--before", snap)
    check(r.returncode == 1 and "DROPPED-HEADING" in verify_classes(r), f"[~] Sub-plan 1 deleted ({r.returncode}, {verify_classes(r)})")


@case("verify-round3: a fingerprint left without its snapshot stops the next snapshot; a regenerated plan ticks no step")
def _(tmp):
    plan, snap = migrated_pair(tmp, FAITHFUL_TWO)
    run("verify", plan, "--before", snap)
    Path(snap).rename(Path(tmp) / "set-aside.orig")
    r = run("snapshot", plan)
    check(r.returncode == 1 and ".verified" in r.stderr, f"refused, naming the fingerprint ({r.returncode}: {r.stderr.strip()[:160]})")
    name = "2026-12-01-regen-plan.md"
    plan = write(Path(tmp) / "regen", f"plans/{name}", LEGACY_PREFLIGHT_ONLY)
    run("snapshot", plan)
    plan.write_text(regen_text(name).replace("- **Red-Green max cycles:** 3\n\n### Stage 1 Gate", "- **Red-Green max cycles:** 3\n- [x] write the thing\n\n### Stage 1 Gate"), encoding="utf-8")
    r = run("verify", plan, "--regenerated")
    check(r.returncode == 1 and "REGENERATED-CLAIMS-WORK" in verify_classes(r), f"a ticked step bullet ({r.returncode}, {verify_classes(r)})")


@case("inspect-review: the probe gap is a probe box; a run names its sub-plan's row; a clean check names its repo")
def _(tmp):
    prose = CURRENT.replace("- Commands: `make test` resolves.", "- Commands: `make test` resolves. Not run: the dispatch probe (an execution-time check).")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-prose-plan.md", prose))
    check(d is not None and "G-PROBE" not in d["gaps"], f"prose naming the probe is no probe box: {d and d['gaps']}")
    boxed = CURRENT.replace("- [ ] Dispatch roster", "- [ ] Dispatch probe: a subagent returns a fixed string\n- [ ] Dispatch roster")
    rc, d, r = inspect(write(tmp, "plans/2026-12-01-boxed-plan.md", boxed))
    check(d is not None and "G-PROBE" in d["gaps"], f"a probe box is the gap: {d and d['gaps']}")
    master = master_folder(Path(tmp) / "m")
    repo = Path(tmp) / "repo"
    sub2 = master.parent / sub_plan(2, "report")[0]
    run_state(repo, {"schema_version": 2, "run_id": "11111111-2222-3333-4444-555555555555",
                     "plan": str(sub2), "disposition": "working"})
    rc, d, r = inspect(master, "--repo", repo)
    rows = {s.get("entry"): s["action"] for s in (d or {}).get("subplans", [])}
    check(d is not None and d["action"] == "refuse" and rows.get(2) == "refuse" and rows.get(1) != "refuse",
          f"the run's own sub-plan row refuses, its sibling does not: {d and d['action']} {rows}")
    other = Path(tmp) / "clean"
    run_state(other, {"schema_version": 2, "run_id": "x", "plan": "/elsewhere/2026-01-01-z-plan.md",
                      "disposition": "working"})
    r = run("inspect", "--repo", other, master)
    check(r.returncode == 0 and f"no run in flight for these plans in {other}" in r.stdout,
          f"a clean check names its repo: {r.stdout[-300:]}")


@case("inspect-master: a run the owner cancelled is stopped, not in flight")
def _(tmp):
    plan = write(tmp, "plans/2026-12-01-base-plan.md", CURRENT)
    repo = Path(tmp) / "repo"
    run_state(repo, {"schema_version": 2, "run_id": "11111111-2222-3333-4444-555555555555",
                     "plan": str(plan), "disposition": "awaiting_owner_decision", "phase": "blocked",
                     "blocker": {"disposition": "awaiting_owner_decision", "cancelled": True,
                                 "owner_source": "stop it", "cancel_authorization_id": "a"}})
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and d["action"] == "regenerate", f"a cancelled run does not refuse: {d and d['action']}")
    check((d or {}).get("run", {}).get("state") == "stopped"
          and "11111111-2222-3333-4444-555555555555" in json.dumps(d), f"the report names the stopped run: {d and d.get('run')}")
    r = run("inspect", "--repo", repo, plan)
    check("stopped" in r.stdout and "cancelled" in r.stdout, f"the text report says the run is stopped: {r.stdout[-200:]}")
    run_state(repo, {"schema_version": 2, "run_id": "11111111-2222-3333-4444-555555555555",
                     "plan": str(plan), "disposition": "awaiting_owner_decision", "phase": "blocked",
                     "blocker": {"disposition": "awaiting_owner_decision", "cancelled": False}})
    rc, d, r = inspect(plan, "--repo", repo)
    check(d is not None and d["action"] == "refuse", f"a run only waiting on the owner still refuses: {d and d['action']}")


# --- Task 3.1: skill-contract -----------------------------------------------------------

SKILL_MD = SKILL / "SKILL.md"


@case("skill-contract: SKILL.md names every subcommand, exit code and action, and the order of writes")
def _(tmp):
    check(SKILL_MD.is_file(), f"{SKILL_MD} exists")
    if not SKILL_MD.is_file():
        return
    doc = SKILL_MD.read_text(encoding="utf-8")
    helptext = run("--help").stdout
    subs = re.search(r"\{([a-z,]+)\}", helptext).group(1).split(",")
    check(set(subs) == {"inspect", "gaps", "snapshot", "verify"}, f"--help lists the subcommands: {subs}")
    for s in subs:
        check(f"plan-migrate.py {s}" in doc or f"`{s}`" in doc, f"SKILL.md names subcommand {s}")
    codes = re.findall(r"^\s*(\d)\s{2,}(\S.*)$", helptext.split("exit codes:", 1)[-1], re.M) if "exit codes:" in helptext else []
    check(len(codes) >= 4, f"--help lists the exit codes: {codes}")
    for code, meaning in codes:
        check(re.search(rf"\bexit {code}\b|\bExit {code}\b|`{code}`", doc), f"SKILL.md names exit {code} ({meaning})")
    for action in ("skip", "in-place", "regenerate", "ask", "refuse"):
        check(re.search(rf"\*\*`?{action}`?\*\*", doc), f"SKILL.md says what the skill does for action {action}")
    low = doc.lower()
    check(re.search(r"snapshot[^.]*before (any|every|it) (write|rewrite|edit)", low), "SKILL.md: the snapshot comes before any write")
    check(re.search(r"verify[^.]*(must )?(pass|exit 0)[^.]*before[^.]*(report|call)[^.]*migrated", low)
          or re.search(r"never report[^.]*migrated[^.]*verify", low), "SKILL.md: verify passes before a plan is reported migrated")
    check("planning-projects" in doc and "plan-document-template.md" in doc and "owner-decisions.md" in doc,
          "SKILL.md routes regeneration through planning-projects' template and owner-decision round")
    check("- **Red-Green max cycles:**" not in doc and "### Stage 1 Gate" not in doc,
          "SKILL.md carries no copy of the plan template")
    check("plan-state.py migrate" in doc, "SKILL.md cites plan-state.py migrate for a legacy run state")


def main(argv):
    prefix = argv[1] if len(argv) > 1 else ""
    chosen = [(n, f) for n, f in CASES if n.startswith(prefix)]
    if not chosen:
        print(f"no case starts with {prefix!r}", file=sys.stderr)
        return 2
    for name, fn in chosen:
        print(name)
        with tempfile.TemporaryDirectory(prefix="plan-migrate-test-") as tmp:
            try:
                fn(tmp)
            except Exception as e:      # a crash in a case is a failure, never a skip
                check(False, f"{name} raised {type(e).__name__}: {e}")
    if FAILURES:
        print(f"\nFAIL — {len(FAILURES)} check(s) failed")
        return 1
    print(f"\nOK — {len(chosen)} case(s) passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
