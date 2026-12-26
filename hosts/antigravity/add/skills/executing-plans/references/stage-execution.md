# Stage execution

> Read by `../SKILL.md` § Phase 1 through § Phase 3. Paths in this file are relative to this
> references folder.

## Phase 1 — Load and critique

1. Read the plan file in full — with `--adopt-handoff <id>`, after
   `session-handoff.md` § Adopting a handoff verifies it
2. Verify the structure: Research Summary, Preflight, Stages with the expected fields. **For
   a light plan those first two and the Risk / Rollback / Blocks / Dispatch fields are
   correctly absent — do not flag it**; verify instead a single stage of 2–5 tasks, each with
   a `Status` and a runnable `Test:`, plus one gate. A light plan with a second stage or a
   6th task should have been Standard — flag that.
3. Critique: is any task's test vague ("should work")? Is any stage oversized (>7 tasks)? Is any dependency cycle present? Does any task modify a file that a parallel sibling also modifies? (The parallel-conflict and stage-oversize checks are moot for a light plan — one stage, inline execution.)
4. **If concerns exist, surface them to the user before starting.** A plan with an unrunnable test or a dependency cycle will waste an entire Red-Green budget before the problem is found

4a. **Classify the plan's gate checks** — run
   `python3 <planning-plugin>/skills/planning-projects/scripts/validate-gate-checks.py <plan>`
   and surface the result with the other concerns. An **INSTANCE-SHAPED** check names one
   artifact where the goal is a property of many.

   **Advisory on an existing plan, mandatory on a new one** — say which case you are in.
   `(judgment)` is the sanctioned escape hatch for a check that genuinely needs a reader.
   Beside it run `validate-dispatch.py <plan>`: a FAIL is a wrong `Dispatch:` field, surfaced
   the same way — advisory on an existing plan too.

5. **Read the plan's `## Decisions in force`** — the constraints it was written under,
   carried into the file so a session that never reads the register still implements under
   them. Note which tasks carry `Honors DEC-NNN` and which carry `Supersedes …` (a deliberate
   override you record at close-out). **A plan with no such section is not a plan with no
   decisions** — treat its absence as *"not recorded"*, never *"none apply"*, and run the
   Preflight scan.

When this session has a task-list tool, mirror the plan in it: one task per stage, sub-items per task, the current stage `in_progress` only when Preflight passes. The plan's `Status:` fields and the execution state are the record either way.

## Phase 2 — Preflight

Run every check in the Preflight section and report pass/fail:

- Tools installed and at compatible versions
- Dependencies resolvable
- APIs reachable, keys valid
- Access / permissions verified — a hardware or remote target is proven by an executed probe, never by an environment variable; see below
- Baseline test suite passes — run once, or cited unrun when a recorded pass names this tree hash
- **Version control is live** — see below
- **Decisions in force are current** — see below
- **Every gate selector collects something** — probed with `--collect-only`, not assumed; see below
- **Test-scope and review-scope are today's** — recomputed rather than trusted from the plan file; see below

**If any check fails, stop and report which check failed and how it failed.** Do not
proceed to Stage 1.

The procedure for each — the steps, the worked examples, the reasons behind them:
`preflight-checks.md`.

### Decisions re-check (the plan's snapshot can be stale)

The register **accretes between planning and execution**, so re-run the `decisions` skill's
`relevant` operation and diff it against the plan's `## Decisions in force`: a new entry in
scope, or a superseded one the plan honors, is surfaced before Stage 1; unchanged → one line;
no section → the scan result is the working set. A report, not a stop — unless it
invalidates a task, which returns the plan to `planning-projects`.

### Calibration re-check (the plan's ceremony can be stale)

Recompute the review scope and the test-scope commands from today's rules
(`review-scope.md`, `../../planning-projects/references/test-scope-tiers.md`) and use
those. **Time the stage-scope command at the baseline run**; over ~5 minutes, narrow it to
what the stages touch. Say in one line what changed. **What is never recomputed: the plan's
facts** — tasks, `Test:` fields, gate checks' substance, `Scope:` sets.

A changed gate check keeps its old text and says why. A check that fails because the project is
wrong is never changed; one that is wrong itself is `../SKILL.md` § Fixing, rule 4.

### Gate-selector probe (a gate that cannot pass is a plan defect, not a gate failure)

For every gate check invoking pytest whose target file exists now, run
`pytest --collect-only -q <the check's selector>`. **Collects ≥1** → proceed. **Collects 0 and
no task creates that test** (or the target file does not exist and no task creates it) →
**plan defect**: stop and return it to `planning-projects` (`../SKILL.md` § When to revisit earlier steps).
**Collects 0 but a task's `Test:` builds toward it** → expected; record which task satisfies
it.

### Git bootstrap (hard prerequisite for commit-per-task)

Every task commits its own work (the Red-Green loop's rule 7), so a working
repo must exist before Stage 1. Not a repo → `git init`, a sane `.gitignore`, an initial
commit so the first task has a parent, then *offer* a remote — never push a repo public
without consent. On `main`/`master` → do NOT execute here; branch or worktree first (Safety
rails). Dirty with unrelated changes → surface them; don't sweep them into the first task's
commit. A missing remote is **not** a stop condition; only an un-initializable repo blocks.
Decision tree: `preflight-checks.md`.

### Review scope

Declare it once, from the plan's cumulative diff (`review-scope: light — prose edits to 3
skill files`); undeclared is `standard`:

- **none** — docs, config, version bumps: no review, no demo.
- **light** — under ~200 changed lines in ≤5 files, or no new behavior: one code review of the
  whole plan diff, before close-out.
- **standard** — everything else: one code review per stage, at its gate, and one demo at the
  plan's last gate. An older plan's `high` runs as `standard`.

No diff is reviewed twice on schedule. Opting out: `review-scope.md`.

## Phase 3 — Stage execution

For each stage in order:

### Step 3.0 — Test the stage's premise first, in the real environment

A stage opens only when every stage in its `**Depends on:**` has a passed gate: run `python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --stage-order-check --stage <N>` from the repo root first; exit 2 is a Stop condition.

Tests and reviews compare the code with the plan. None of them can tell you the plan is wrong
about the world. So before the first task, find out whether it is.

1. **Outcomes.** A stage that delivers something to a person or another program but has no
   `**Outcomes:**` gets them now, from the Goal and the Research Summary, under its
   `**Goal:**`, marked `*(added at execution, <date>)*`.
2. **List what the stage assumes about things you do not control** — the platform routes a
   request to this app, another app sends a certain input, a permission exists, a service or
   device behaves a certain way. A HIGH Risk line is an assumption by definition.
3. **Check each one on the real environment, with what exists right now** — the attached
   device, the running service, the real CLI. Not the docs and not the code: one or two
   commands each. Say what came back in the stage's first commit message.
4. **If one is false, stop** (`../SKILL.md` § Stop conditions, "The plan's premise is false"). Do not build
   around it: changing the plan is the owner's decision.
5. **If one cannot be checked here**, say so and carry on; tell the demo about it.

### Step 3.1 — Identify what can run now

Scan the stage's tasks. A task is **dispatchable** when every task in its `Depends on` list is green. At stage start, this is every task whose `Depends on` is either empty or lists only tasks from already-green prior stages.

### Step 3.2 — Split by parallelism

- Tasks with `Dispatch: NO` → work in the main session, always
- Tasks with `Dispatch: YES` → your call, made as they become ready:
  - two or more ready together → dispatch them per `dispatch.md`, concurrently
  - one task whose work would crowd this session's context (a wide sweep, long tool output) → dispatch it
  - otherwise → run it inline

A `YES` task run inline is an ordinary outcome and owes no reason. A `Dispatch: NO` task is
never handed off. No confirmation turn either way.

**File-conflict check:** two ready tasks that edit the same file never run at the same moment;
run them one after the other.

**If a dispatch you chose fails**, run the task in the main session. Which agent and stack
skill a task gets: `stack-routing.md`.

### Step 3.3 — Red-Green loop (per task)

Every task follows this loop. **The test is written first and must go RED for the right
reason before any implementation is attempted.** No task is "done" until its test is green.

```
 Write the test → Run it → RED for the named reason?
                              │              │
                              no            yes
                              ↓              ↓
              the TEST is wrong,        Implement → Test → Pass? ──yes──► Next task
              not the code —                        │
              repair and re-run                     no
              (not an implementation                ↓
               cycle)                            Diagnose → Fix → Retest
                                                    (max `Red-Green max cycles` per task)
```

**Repairing a wrong RED is not an implementation cycle.** Never weaken an assertion to reach
green (`honest-gates`). **When the plan names a `pytest <file> -k <expr>` selector, name the
tests to match it as you write them.**

**Loop rules:**

1. **One fix per cycle.** Don't shotgun. Isolate, fix that one thing, retest.
2. **Diagnose before fixing.** Read the error, form a hypothesis, confirm it against the code, then write the fix. On the **second** RED cycle for a task, stop improvising: two failed fixes say the hypothesis is wrong rather than the patch. The rules in `../SKILL.md` § Fixing. They apply here too.
3. **Respect the cycle budget** (plan-set, default 3). On exhaustion stop and escalate — three failed targeted fixes means the approach is wrong, not the implementation. If the user skips rather than re-plans, `backlog add` the task; don't silently drop it.
4. **Never skip the test — and never widen it into a regression sweep.** The task's Test field is the gate; "it looks right" is not green. **Do not run the plan's `stage-scope:` command inside a task**: the stage gate runs it once. The whole test file instead of one filter is fine.
5. **One test per promised behavior.** The task's `Test:` is the evidence it needs. Extra `Proof:`, `Cases:` or `Decides:` fields in an older plan add nothing to do beyond the test the task names.
6. **Flip the task's Status to `[x]` the moment its test is green.** Downstream tools read it rather than guessing from gates or git.
7. **Commit after each green task** (`"Stage 2 Task 2.3: parse config entries"`), with the flipped `Status: [x]` where this repo contains the plan. A passed gate adds its own `"Stage N green"` commit: keep both.

   **The plan file may sit outside the repo it plans**: edit it at its absolute path and run
   every git command from the repo root, never `cd` to the plan's directory first. Its
   `Status: [x]` flip then rides no commit.

### Step 3.4 — Propagate unblock

When a task finishes green, scan its `Blocks` field. For each blocked task, check whether ALL of its `Depends on` items are now green. If yes, it becomes dispatchable — return to Step 3.1.

### Step 3.5 — Stage gate

> **A gate is green only when its real command ran in the current environment and actually
> passed.** One that cannot run here is **BLOCKED**, one that ran and failed is **RED**; neither
> is ever reported green. **Commit first, then run it**: a gate run over uncommitted edits proves
> nothing about the branch. Write a blocked check as `- [~]`, never `- [x]` with a note
> explaining it away; name the blocker, try to unblock it, and escalate. A `person-check` one
> halts nothing (`stage-gate.md`). Prohibitions: `honest-gates`.

When every task in the stage is green:

1. **Run each check** against its pass criterion, in order. The regression check runs at
   stage-scope on intermediate gates — the declared `stage-scope:` command, or the full suite
   where it is cheap (<~5 min), never `clean` — and at plan-scope on the final one. A stage that
   changes no code has none. Policy: `../../planning-projects/references/test-scope-tiers.md`.
2. **Dispatch the code review** the review scope calls for: `code-reviewer` (read-only)
   over the stage diff. At the last gate, dispatch **the demo** with it: a fresh agent that uses
   the built product as its user would and reports each Outcome (`stage-gate.md`).
3. **Run the platform's own stage-verify skill** if one is installed for this project type; on a
   redesign stage, the design-fidelity loop. Both: `stage-gate.md`.
4. **At the final gate, check the diff against the decisions in force.** A contradiction is a
   gate failure: re-scope the change, or record a deliberate supersede (`decisions`) and cite
   `Supersedes DEC-NNN — <why>` on the task. "It seems outdated" is not a third option.

**What "the gate passed" means:**

> Every check that could run here passed, and no **Critical** or **Important** problem in the
> project remains from the review or the demo. Suggestions go in the report and block nothing.

A fresh reader always finds something, so "nothing was found" is never the condition.

**If the gate fails**, do one fix round (`../SKILL.md` § Fixing) and re-run what failed plus the tests of the
code the fix touched — never the full suite again. The reviewer is sent back only for a Critical
fix, over the fix diff. Then the gate passes, or the work is cut back, or you ask. Before a round,
run `python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --budget-check`
from the repo root. Procedure: `gate-failure-procedure.md`.

**If the gate passes**, append the stage's handoff note to the plan, commit `"Stage N green"`
with the gate report in its body — what ran, at what scope, who reviewed which diff, the fix
round if there was one, anything dropped, cut or not shown — and start Step 3.0 for the next
stage in the same turn. **One `ACTION NEEDED:` block, or none**: a report that carries one does
not also say it is proceeding.

---

