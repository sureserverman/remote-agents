---
name: planning-projects
description: Use when the user wants a plan for a project of any size. Triggers on "roadmap", "break this down", "create a plan", "plan this", "how should I build".
---

> On Antigravity, `<planning-plugin>` is this plugin's installed folder: the folder
> that holds `skills/` and `plugin.json` (by default `~/.gemini/config/plugins/planning`,
> or wherever `agy plugin install` placed it). In a shell command use its absolute path,
> quoted. Ask the owner with `ask_question` and wait for the answer; in print mode
> persist the pending question and stop safely. A timeout or cancellation is never
> consent.


# Project Planner

Create detailed, staged project plans grounded in real technical research. Every task gets a test. Every test gets a Red-Green loop. Nothing moves forward until the current task is green.

This skill produces plans where every task has a concrete test and the execution model prevents half-built states. For the default **Standard** plan, every claim also traces back to researched documentation and every stage carries stage gates and rollback notes; the lighter formats (see Phase -0.5) keep the test-and-gate backbone and scale the rest to the size of the job.

---

## Reference map

The trunk carries the authoring decisions. These load when their condition is met:

| Read this | When |
|---|---|
| `references/plan-document-template.md` | writing the plan file — the literal template |
| `references/task-fields.md` | the exact semantics of any task or stage field |
| `references/set-valued-checks.md` | writing a gate check whose goal quantifies over a set |
| `references/format-triage.md` | triaging a request, or defending a format call |
| `references/light-plan-format.md` | Phase -0.5 selected **Light** |
| `references/master-plan-format.md` | Phase 2.5 selected **Master** |
| `references/research-scans.md` | running a Phase 0 scan and the trunk's rule leaves a case open |
| `references/gate-authoring.md` | authoring a stage gate, or adding a verification mandate |
| `references/authoring-checklist.md` | running the pre-presentation checklist — the full item list, Standard and Light |
| `references/test-scope-tiers.md` | declaring the plan's test-scope commands |
| `references/owner-decisions.md` | the draft exists — the questions execution would stop for, and how answers are recorded |
| `references/dry-run.md` | the draft exists, before it is presented — what the planner runs now and records as `**Dry run**` |
| `references/planning-phases.md` | Phase -1 through Phase 0 — clarification, format triage, Light guidance, research and its scans |
| `references/gate-and-dispatch.md` | Phase 4 and Phase 5 — what a stage gate checks and how dispatch is marked |

---

## Phase -1 — Clarification

Read `references/planning-phases.md` § Phase -1 — Clarification, and ask execution's
questions from `references/planning-phases.md` § Ask execution's questions now before
the draft exists.

## Phase -0.5 — Format triage

Read `references/planning-phases.md` § Phase -0.5 — Format triage before sizing the request.

## Light plans

Read `references/planning-phases.md` § Light plans when Phase -0.5 selects Light.

## Phase 0 — Research

Read `references/planning-phases.md` § Phase 0 — Research before writing a task; it carries
online sources, linked notes, the decisions, backlog, workflow-spec and architecture scans,
decision citations, project context and the Research Summary.

## Phase 1 — Preflight

Before Stage 1 begins, verify that everything needed to execute the plan is in place. Discovering a missing tool or expired API key mid-build wastes time and breaks flow.

### Preflight checklist

Verify each of these and report the result:

- [ ] **Tools**: All CLI tools required by the plan are installed and at compatible versions — checked where the **build** looks for them (its own config, e.g. `local.properties`), not at a path assumed while planning
- [ ] **Dependencies**: All libraries/packages are available and version-compatible with each other
- [ ] **APIs**: Required endpoints are reachable, keys are valid, auth works
- [ ] **Access**: Required permissions exist (repo write, service accounts, deploy targets)
- [ ] **Environment**: The dev environment can build the project and run the test suite
- [ ] **Baseline**: Existing tests pass before any changes begin (don't build on a broken foundation)
- [ ] **Review scope**: `none` / `light` / `standard`, with its reason, from the plan's **cumulative** diff. Undeclared means `standard` (`../executing-plans/references/review-scope.md`)
- [ ] **Test-scope commands**: for a project whose full test suite is expensive (`references/test-scope-tiers.md`), the plan's stage-scope and plan-scope commands are declared here in Preflight, so executors run known-good invocations instead of improvising scope mid-execution

If any preflight check fails, stop. Fix it or flag it to the user before proceeding.

Do not plan what execution's Preflight already does: it bootstraps a missing git repo itself
(`../executing-plans/references/stage-execution.md` § Git bootstrap (hard prerequisite for commit-per-task)), so no task runs `git init`.

---

## Phase 2 — Stage Breakdown

Divide the project into sequential stages. Each stage is a coherent unit of work that produces a testable milestone — something you can point to and say "this works end-to-end."

**Write each stage's Outcomes before its tasks.** Outcomes name the person or program that
uses the product. Write what they get when it works. Write a failure line only for a failure
that user can cause through the product's own interface as this plan changes it, with what
they see. "Nothing — it closes" is a bug written down, not an outcome. A stage whose result
only a later stage or the project's own tests consume omits Outcomes. An Outcome the session
cannot show by its user's route, with what exists today, ends with
`*(needs: <what a person would need to show it>)*`. Use the Research
Summary: a promise there ("until X, the app shows a clear 'file too large' result") belongs
in the Outcomes of the stage that meets it. The executor builds every Outcomes line, not
only what the `Test:` lines reach, and the gate's evaluator grades the stage against them
as that user. A promise in the Scope that no stage gives an owner is the one nobody builds:
the code drops that case silently and every test still passes.

### Stage structure

```
Stage N: [Name]
  Goal:       What this stage achieves, naming who it is for (one sentence)
  Outcomes:   Who uses the product (a person or another program), then one line for
              what they get when it works and one per failure that user can cause
              through the product, each with what they see. Omit when only a later
              stage or the project's own tests consume the result
  Depends on: Stage(s) that must be green first
  Blocks:     Stage(s) that cannot start until this stage's gate passes
  Risk:       LOW | MEDIUM | HIGH — why
  Rollback:   What to undo if this stage fails irreparably

  Tasks (dependency-ordered):
    Task N.1: [description]
      Depends on: [prior task(s) or "none"]
      Blocks:     [task(s) that wait on this one, or "none"]
      Dispatch:   YES | NO  (YES marks a task the executor may hand to a subagent; NO
                  keeps it in the main session)
      Scope:      [the SET this task changes — omit when it changes exactly one thing,
                  unless Dispatch is YES]
      Test:       [concrete pass/fail criterion]
      Review:     skip   (OPTIONAL, and only on the user's say-so — see below)

    Task N.2: [description]
      Depends on: Task N.1
      Blocks:     Task N.3, Task N.4
      Dispatch:   NO  (blocked by N.1)
      Test:       [concrete pass/fail criterion]

  Stage gate:
    - [ ] Integration check 1
    - [ ] Class predicate: the command that sweeps the set the claim is over
    - [ ] No regressions in existing tests
    - [ ] (judgment) [only where a reader decides what no command can — most gates: none]
```

### Status marking (per-task done-state)

Every task carries a **Status** checkbox as its first field: `- **Status:** [ ]` when planned, flipped to `- **Status:** [x]` by `executing-plans` the moment the task's test goes green (and committed in the same commit). This is the **single source of truth for task completion**, read by downstream tools (e.g. backlog unify) rather than inferred from stage gates or git archaeology.

At the end `executing-plans` appends `**Completed:** YYYY-MM-DD — commits: <list>`; that line plus all `Status: [x]` is unambiguously done.

### Task and stage fields

Each task carries `Status`, `Depends on`, `Blocks`, `Dispatch`, `Test:` and
`Red-Green max cycles:`; a task sweeping a set also carries `Scope:`, and each stage carries
`Risk:` and `Rollback:`. These rules are load-bearing enough to state here rather than defer:

- **`Dispatch: YES` says a task is safe to hand off**; the executor decides whether it is.
- **`Scope:` is only as good as the sweep behind it** — a truncated authoring command is a
  documented way for one to arrive short, and a gate failure then repairs an instance while
  its siblings survive.
- **`Depends on` and `Blocks` are both required on every task, and they are symmetric** — if
  A lists B under `Blocks`, B lists A under `Depends on`. An asymmetric pair is how a task
  becomes dispatchable before the work it needs exists.
- **Tasks are in dependency order within their stage, and no task depends on a later
  stage's** — a backward-pointing dependency across a stage gate cannot be satisfied without
  reordering the plan.
- **Every task carries `Dispatch` (YES/NO), consistent with its dependencies** — a task with
  an unsatisfied `Depends on` is not `Dispatch: YES` however independent it looks.
- **A name a later task, gate or rollback relies on is fixed by the task that creates it** —
  a path, directory or API used downstream is written into the creating task, so execution
  cannot pick another (`references/task-fields.md` § Names other tasks rely on).

Exact semantics for every field — `Review: skip`, risk flags and rollback
notes: `references/task-fields.md`. (Stage sizing is § Stage sizing, in this trunk.)
### Stage sizing

If a stage has more than 7 tasks, it's too large. Split it. Large stages hide integration problems behind a wall of individual task tests that all pass but don't work together. Aim for 3-5 tasks per stage.

---

### A plan that adds an obligation names what it removes

This applies to plans that change a **process** — a skill, a gate, a checklist, a
convention every future run must honor. It does not apply to ordinary feature work.

So a plan that adds a mandatory step states, in its Research Summary, one of:

- **Removes:** the obligation it retires, or the one it subsumes; or
- **Replaces:** the step it supersedes rather than sits beside; or
- **Adds, net:** the new obligation with its **cost** (what it makes every future run do)
  and **what it catches that nothing else does** — a step that duplicates an existing
  check's coverage is not new protection, it is new cost.

The third option is legitimate and expected; the point is that it must be *argued*, not
assumed.

**The honest test for an existing obligation: has it ever caught a real defect?** Not
"could it in principle" — has it, in this repo's history. An obligation that has produced
only false alarms, or only findings about itself, is a candidate for the `Removes:` line of
the next plan that touches its area.

**A new verification mandate names the tier or scope rule that gates it** — and a
mandate that names none does not enter. So a plan adding a mandate says which of these
governs it: a **review-scope tier** (for anything dispatching an agent), a **test-scope
tier** — task / fix / stage / plan — for a test command, or a **position** (once per gate
entry, final gate only, close-out only). "It runs every time" is an answer, but it is the one
that must be argued hardest.

Why a process only ever grows, and the measured accretion behind this rule:
`references/gate-authoring.md`.

## Phase 2.5 — Decomposition decision (master plan + sub-plans)

When the *plan itself* is too large, don't write one monolith — decompose it into several
independently executable **sub-plans** linked by one **master plan**. The canonical format
(naming, master document structure, register fields, parser-safety rules) is
`references/master-plan-format.md`; this section is only the decision rule.

**Decompose when ANY of these hold:**

- The single plan would exceed **~6 stages or ~25 tasks**
- The work spans **two or more independently shippable workstreams** (separate
  deliverables, repos, or subsystems)
- Execution will clearly span **multiple sessions or stacks**, each wanting its own
  context window

**How to split:**

- **2–7 sub-plans.** One sub-plan means no master was needed; more than seven means the
  scope is several projects, not one.
- **Each sub-plan is a complete, independently executable plan** — its own Research
  Summary (scoped), Preflight, Stages, gates, and close-out. If a candidate sub-plan
  can't run alone, it's a stage of another sub-plan; fold it back in.
- **The master plan holds what's shared:** the cross-cutting Research Summary, the
  sub-plan register, and a `**Gate:**` block per entry with integration checks across
  sub-plans. It carries **no tasks and no Preflight**, and no raw `- [ ]` bullets outside
  `**Gate:**` blocks.
- **Sub-plan register dependencies are symmetric**, exactly like task fields — and if you
  can't name a master gate check between two sub-plans, question the split.
- **Each sub-plan backlinks to the master** (`Master: ./<master-file>` under `Date:`).

Research once, at master level, then scope each sub-plan's Research Summary down. The backlog
and workflow-spec scans run once for the whole decomposition; fold-ins (`Closes BL-NNN`) and
WF declarations land on tasks inside the relevant sub-plan. Hand the master to
`executing-plans`, which drives sub-plans in register dependency order and defers version
bumps to the master close-out.

---

## Output location

Plans live in the project's **records home**. Resolve it before writing — do not resolve
it in prose:

1. Run `python3 <planning-plugin>/lib/records_home.py --project <repo> --for-write`.
   Its exit code is the instruction:
   - **0 or 3** — stdout is the records home. Use it. On **3** the records home is the
     repo's `docs/` (nothing is configured); warn once that the plan goes into the repo.
   - **2** — a records resolver is configured but cannot reach its storage. **Stop and show
     the message.** Do not fall back to the repo and do not create anything: a missing
     store is not an empty one, and creating folders there builds a phantom tree.
   - **2 whose stderr does not start with `records_home:`** is not that answer: Python's
     own can't-open-file also exits 2, so it is a broken invocation. Fix the path and
     rerun; decide by the message, never by the bare status.
   The exit-code contract is `../../references/records-resolver.md`; it is not restated here, because
   two definitions of "reachable" drift.
2. Save the plan to `<records home>/plans/YYYY-MM-DD-<topic>-plan.md`, creating `plans/`
   if needed. (The design doc from `brainstorming` lands beside it via the same
   resolution.) Recording the project anywhere else is the resolver's job when it is
   called with `--for-write`, never this skill's.

**Decomposed projects** (Phase 2.5) save all files flat in the same `plans/` dir: the master
plan as `YYYY-MM-DD-<topic>-master-plan.md` and each sub-plan as
`YYYY-MM-DD-<topic>-sub-NN-<slug>-plan.md`, numbered in dependency order.

## Plan Document Format

Save to `<records home>/plans/YYYY-MM-DD-<topic>-plan.md`. The literal template — Research
Summary, Decisions in force, Preflight, per-stage tasks with their fields, and the gate
shape — is `references/plan-document-template.md`. Copy it there rather than reconstructing it from
memory; the parser-safety rules (a non-checkbox bullet in Decisions in force, the exact
`- **Status:** [ ]` form) are why it is a fixture rather than a sketch.
## Phase 3 — The Red-Green Loop

Every task carries a `Test:` and a `Red-Green max cycles:` because execution drives them
through a diagnose → fix → retest loop with a bounded budget. The loop itself is
`executing-plans` Step 3.3 and is not restated here. What the plan owes it: a test that is a
**runnable command or a checkable criterion**, never "should work", and a cycle budget
(default 3). The test asserts the **outcome** the task promises, not a side effect of it, and
each claim in it would go red if that claim were false; a task that prepares something for
later tasks tests that it did (`references/task-fields.md` § `Test:`).
## Phase 4 — Stage Gates

Read `references/gate-and-dispatch.md` § Phase 4 — Stage Gates before running a stage gate;
it carries what a gate checks, one fact per owner, set-valued sweeps and gate failure.

## Phase 5 — Dispatch

Read `references/gate-and-dispatch.md` § Phase 5 — Dispatch before marking a task
`Dispatch: YES`.

## Checklist — Before Presenting the Plan

**Light plans use § Checklist — Light plans instead of this one.** This full checklist
applies to Standard plans (and, with the decomposition addendum, Master plans).

Before showing the plan to the user, verify **every** item in
`references/authoring-checklist.md` — that file is the full list, and most items name the
section that owns the rule they enforce. **It is a mandatory read on the Standard path.**
Six command-decided items are restated here:

- [ ] `python3 scripts/validate-gate-checks.py <plan>` reports **zero INSTANCE-SHAPED** and **zero GOAL-CHECK-MISSING** — no check names one artifact where the goal spans many items or widens past its set; a `(goal)` check sweeps the goal (`references/set-valued-checks.md`, `gate-authoring.md`)
- [ ] **Every gate check can pass as authored**: the same validator reports **zero SELECTOR-UNMATCHED** — every `pytest <file> -k <expr>` selector in a gate is one some task's `Test:` builds toward, so no gate names a filter that collects nothing (`executing-plans` re-checks it at Preflight with `--collect-only`)
- [ ] **No task's own `Test:` runs the whole suite**: on a plan declaring expensive-suite tiering, the same validator reports **zero TASK-TEST-UNSCOPED** — every task `Test:` is path- or suite-scoped, or its task carries an explicit `full-suite: accepted` (`references/test-scope-tiers.md`)
- [ ] `python3 scripts/validate-gate-checks.py --authoring <plan>` reports **zero DRY-RUN-MISSING** — the planner ran what the plan's checks can run today and recorded it in `## Preflight` (`references/dry-run.md`)
- [ ] `python3 scripts/validate-dispatch.py <plan>` exits 0 (§ Phase 5 — Dispatch)
- [ ] The plan is saved to the project's `<records home>/plans/`, resolved through `lib/records_home.py --for-write` (exit 2 stopped the save and created nothing)

**Additionally, for a decomposed project (master plan + sub-plans):**

- [ ] The decomposition trigger actually held (Phase 2.5) — 2–7 sub-plans, each independently executable
- [ ] Register `Depends on` / `Blocks` fields are symmetric across sub-plan entries
- [ ] Every register entry ends with a `**Gate:**` block containing at least one cross-plan integration check
- [ ] Every sub-plan carries the `Master: ./<master-file>` backlink; every register `Plan:` link resolves
- [ ] The master plan is parser-safe: no raw `- [ ]` bullets outside `**Gate:**` blocks, no tasks, no Preflight (see `references/master-plan-format.md`)

---

## Checklist — Light plans

For a **Light** plan (Phase -0.5), verify only the twelve Light items; the full checklist
does not apply. See `references/authoring-checklist.md` § Checklist — Light plans.
