---
name: executing-plans
description: "Execute a staged, master or light plan: Red-Green loops, stage gates, parallel dispatch, honest close-out."
---

> **This file is long.** If the output you got was cut ("truncated"), read the file again before you act on it: `sed -n '1,300p'`, then the next 300 lines, to the last line.
>
> On Codex, `<planning-plugin>` is this plugin's installed folder: the folder that holds `skills/` and `.codex-plugin/`, which is `../..` from this SKILL.md. In a shell command use its absolute path, quoted.

# Executing Plans

Execute a plan produced by `planning-projects`. Honor the stage-gate model: tasks run through Red-Green loops, a stage's gate must pass before the next stage starts, and independent tasks are dispatched in parallel when the plan's dependency graph allows it.

**Announce at start:** "Using the executing-plans skill to implement `<plan-path>`."

## What this skill expects

The plan file was produced by `planning-projects`. It contains:

- A **Research Summary** (background, not executed)
- A **Preflight** checklist (verified before Stage 1)
- One or more **Stages**, each with:
  - Goal, Depends on, Blocks, Risk, Rollback
  - Ordered **Tasks**, each with `Depends on`, `Blocks`, `Dispatch: YES|NO`, `Test:` (a concrete runnable check), `Red-Green max cycles: N`
  - A **Stage gate** checklist

If the plan doesn't have these fields, stop — it wasn't produced by `planning-projects` and must be either rewritten through that skill or executed manually.

**Exceptions.** A `*-master-plan.md` (`# Master Plan:`) or a `*-light-plan.md` (`# Light
Plan:`). It deliberately has no Preflight, Stages or Tasks (master), or no Research Summary,
Preflight, Risk / Rollback / Blocks / Dispatch fields (light). Do NOT reject either — execute
them per **Master plans** and **Light plans** below.

---

## Reference map

The trunk carries what fires on every run; these load when their condition is met — read
the one you need rather than working from memory.

| Read this | When |
|---|---|
| `references/master-plans.md` | the plan file is a `*-master-plan.md` |
| `references/light-plans.md` | the plan file is a `*-light-plan.md` |
| `references/preflight-checks.md` | running Preflight — the procedure for each check |
| `references/review-scope.md` | declaring the review scope, or skipping a review |
| `references/stack-routing.md`, `references/dispatch.md` | handing a `Dispatch: YES` task to an agent |
| `references/task-execution.md` | writing a task's test, waiting on background work |
| `references/stage-gate.md` | running a stage gate |
| `references/gate-failure-procedure.md` | a stage gate has failed |
| `references/close-out.md` | every stage is green |
| `references/progress-state-file.md` | writing `.claude/plan-progress.json`, or wiring the statusline |
| `references/session-handoff.md` | a gate has passed — continue or hand off; or `--adopt-handoff <id>` |
| `../planning-projects/references/owner-decisions.md` | an owner decision's scope is in doubt |

Paths are relative to this skill's directory; from a dispatch use
`references/<file>`.

---

## On Codex

- **Dispatching** is `spawn_agent` with the role's name and `fork_turns: "none"`, always: left
  out, the child starts as a copy of this conversation and cannot review it. Spawn the whole batch,
  then collect with `wait_agent`, giving it several minutes. No more at once than Codex has free
  slots; "agent thread limit reached" means wait for one. A spawned agent spawns none. Name the
  resolved `<planning-plugin>` path in every brief.
- **The roles are installed, not shipped.** `python3 <planning-plugin>/scripts/install-agents.py --install`
  writes them under `$CODEX_HOME/agents` (`~/.codex/agents` when unset). The code review is
  `planning:code-reviewer`, the demo is `planning:goal-evaluator`. A missing role for one of those two
  stops the run until it is installed; any other task then runs here. Stack work always runs here:
  Codex has no stack agent.
- **Waiting happens inside the turn.** Codex does not wake a session when an agent or a background job
  finishes: use `wait_agent`, `wait <pid>`, or a file the job writes last. A shell call keeps neither its
  folder nor its jobs for the next one, so write the pid down. Stop a job with `kill <pid>`, an agent with
  `interrupt_agent`; `list_agents` shows them.
- **Stopping on purpose is a state change first.** Once trusted in `/hooks`, and in a session started
  with `CODEX_PLAN_CONTINUE=1`, the Stop hook sends a run that is still `working` back to work. So run
  `plan-state.py set-blocker` or `finish` before the report that asks or ends
  (`references/plan-continue-hook.md`).
- **Asking** has no structured prompt: number the options in the `ACTION NEEDED:` block.
- **Preflight also runs** `python3 <planning-plugin>/scripts/host-check.py --project <repo>`, in the sandbox and
  without asking for approval. Repeat its three lines in the report; none of them stops the run.
- **Progress**: mirror the plan in `update_plan` when this session lists it. The footer bar is opt-in
  (`references/progress-state-file.md`).

---

## Master plans


A `*-master-plan.md` (or `# Master Plan:` heading) links 2–7 sub-plans through a
`## Sub-plans` register. It has no Preflight, Stages or Tasks — do not reject
it. Execute sub-plans in register dependency order; on each sub-plan's close-out flip its
register `Status`, run that entry's `**Gate:**` checks, append a handoff note, commit
`"Sub-plan N green"`, hand off unless `context-usage.py --sub-plan-boundary --plan <sub-plan>` says
`continue`. **Version bumps defer to the master
close-out** — one feature landing across five sub-plans is one release event, not five.

Run `validate-gate-checks.py` and `validate-dispatch.py` on the master itself, not only on each sub-plan: a master's
cross-plan checks are exactly the ones that prove integration *between* sub-plans, so an
instance-shaped one there survives every sub-plan gate.

Full execution model, critique checklist and close-out: `references/master-plans.md`.

---

## Light plans

A `*-light-plan.md` (or `# Light Plan:` heading) is a single stage of 2–5 tasks with one
gate. It deliberately has **no Research Summary, no Preflight section, and no Risk /
Rollback / Blocks / Dispatch fields** — do not reject it for those. Execute it through the
normal flow with four deltas: Preflight is git-bootstrap plus a green baseline only; every
task runs **inline**; the one code review reads the **whole plan diff**, once, before the
gate; and close-out applies a single stated version bump.

Everything else is unchanged.

Full deltas: `references/light-plans.md`.

---

## Checklist

Create a task for each, work them in order:

1. **Load and critique the plan** — raise concerns before starting
2. **Run Preflight** — verify every check; stop on failure
3. **For each stage, in order:**
   a. Run each ready task: a `Dispatch: YES` task inline or per `references/dispatch.md`, as Step 3.2 decides; a `Dispatch: NO` task in the main session
   b. Drive each task through its Red-Green loop
   c. Run the stage gate; stop if it fails
   d. After the gate commit, run `context-usage.py`; hand off only on its `handoff` verdict
4. **After all stages green:** hand off for review and merge (Phase Close-out)

---

## Run to completion — don't stop until you have to

Once Preflight passes, **drive the plan straight through to close-out.** Stage boundaries
are checkpoints, not approval gates: commit a passed gate and start the next stage without
asking "should I continue?" — the plan is the approval. Keep going through a
green task, a passed gate, a failed cycle that still has budget, and any surprise you can
resolve from the plan plus evidence.

**Only the documented Stop conditions halt execution.** Everything else is work to push
through. When you do stop, it is because continuing would be guessing or unsafe — say which,
with evidence, and what you need to resume. A context handoff is **not** a licence to stop
early: it happens at a gate, on `context-usage.py`'s `handoff` verdict, never on an
impression that the session is degraded (§ Context resets at stage boundaries).

**Never end a turn on an announcement.** *"Starting Stage 3."* as last words has started
nothing: the tool call opening the announced work goes in the **same turn** as the sentence,
or instead of it — never in place of it (`references/stage-gate.md` § If the gate passes).

---

## The plan is the authorization — dispatch without a confirmation turn

A plan that names dispatch points has already asked for them: **approving the plan WAS the
request**, so a session's standing caution against using agents unless asked does not apply
here. Dispatch the code review and the last gate's demo without asking, and any
`Dispatch: YES` task you choose to hand off (Step 3.2). With no plan in play, the caution
stands and you ask.

If the review or the demo cannot be dispatched, stop and ask (§ Stop conditions); do not
review your own work in its place. A task dispatch that fails runs inline.

**Every brief says**: wait on a background job by its own completion
(`references/task-execution.md` § Waiting on background work), and return only after your own
background work has finished or been stopped, and say which.

---

## Fixing

These bind every fix in a run: a red test, a review finding, a failed gate, something you noticed.

1. **Only a problem in the project counts.** Something fails when the project is built, run or
   used, and you can name what someone does and what goes wrong. Anything else a reader
   raises — wording, style, a case nobody can reach, the plan's own records — is noted in one
   line and not worked on.
2. **Fix the bug in front of you, and nothing wider.** The same mistake elsewhere in code this
   stage wrote is the same bug. Anywhere else it goes to the `backlog`, one entry, and the run
   goes on.
3. **A fix that breaks something that worked comes out whole.** Do not patch it. Go back to the
   last working version (`git revert`, or restore the files), then try one different, smaller
   fix. If that breaks something too, take it out as well, stop, and say what does not work.
4. **Your own test, check or script being wrong is not a bug in the project.** When the
   project does the right thing and the check says otherwise, correct the check once. Still
   wrong → drop it: a gate box becomes a plain bullet, `- dropped: <check> — <why>`, and the
   report names it. A check that fails because the project is wrong is never dropped, and
   never build a check of a check.
5. **One fix round per gate.** After it, cut the work back to what works and say what is no
   longer covered. Never cut an Outcome, and never leave anything Critical, without the owner:
   ask. No recorded answer adds a round: `Rule spent-rounds` and `Rule outside-defect` entries
   in older plans no longer count.

---

## Phase 1 — Load and critique

1. Read the plan file in full — with `--adopt-handoff <id>`, after
   `references/session-handoff.md` § Adopting a handoff verifies it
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

When this session has a task-list tool (`TodoWrite` or the like), mirror the plan in it: one task per stage, sub-items per task, the current stage `in_progress` only when Preflight passes. The plan's `Status:` fields and the execution state are the record either way.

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
`references/preflight-checks.md`.

### Decisions re-check (the plan's snapshot can be stale)

The register **accretes between planning and execution**, so re-run the `decisions` skill's
`relevant` operation and diff it against the plan's `## Decisions in force`: a new entry in
scope, or a superseded one the plan honors, is surfaced before Stage 1; unchanged → one line;
no section → the scan result is the working set. A report, not a stop — unless it
invalidates a task, which returns the plan to `planning-projects`.

### Calibration re-check (the plan's ceremony can be stale)

Recompute the review scope and the test-scope commands from today's rules
(`references/review-scope.md`, `../planning-projects/references/test-scope-tiers.md`) and use
those. **Time the stage-scope command at the baseline run**; over ~5 minutes, narrow it to
what the stages touch. Say in one line what changed. **What is never recomputed: the plan's
facts** — tasks, `Test:` fields, gate checks' substance, `Scope:` sets.

A changed gate check keeps its old text and says why. A check that fails because the project is
wrong is never changed; one that is wrong itself is § Fixing, rule 4.

### Gate-selector probe (a gate that cannot pass is a plan defect, not a gate failure)

For every gate check invoking pytest whose target file exists now, run
`pytest --collect-only -q <the check's selector>`. **Collects ≥1** → proceed. **Collects 0 and
no task creates that test** (or the target file does not exist and no task creates it) →
**plan defect**: stop and return it to `planning-projects` (§ When to revisit earlier steps).
**Collects 0 but a task's `Test:` builds toward it** → expected; record which task satisfies
it.

### Git bootstrap (hard prerequisite for commit-per-task)

Every task commits its own work (the Red-Green loop's rule 7), so a working
repo must exist before Stage 1. Not a repo → `git init`, a sane `.gitignore`, an initial
commit so the first task has a parent, then *offer* a remote — never push a repo public
without consent. On `main`/`master` → do NOT execute here; branch or worktree first (Safety
rails). Dirty with unrelated changes → surface them; don't sweep them into the first task's
commit. A missing remote is **not** a stop condition; only an un-initializable repo blocks.
Decision tree: `references/preflight-checks.md`.

### Review scope

Declare it once, from the plan's cumulative diff (`review-scope: light — prose edits to 3
skill files`); undeclared is `standard`:

- **none** — docs, config, version bumps: no review, no demo.
- **light** — under ~200 changed lines in ≤5 files, or no new behavior: one code review of the
  whole plan diff, before close-out.
- **standard** — everything else: one code review per stage, at its gate, and one demo at the
  plan's last gate. An older plan's `high` runs as `standard`.

No diff is reviewed twice on schedule. Opting out: `references/review-scope.md`.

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
4. **If one is false, stop** (§ Stop conditions, "The plan's premise is false"). Do not build
   around it: changing the plan is the owner's decision.
5. **If one cannot be checked here**, say so and carry on; tell the demo about it.

### Step 3.1 — Identify what can run now

Scan the stage's tasks. A task is **dispatchable** when every task in its `Depends on` list is green. At stage start, this is every task whose `Depends on` is either empty or lists only tasks from already-green prior stages.

### Step 3.2 — Split by parallelism

- Tasks with `Dispatch: NO` → work in the main session, always
- Tasks with `Dispatch: YES` → your call, made as they become ready:
  - two or more ready together → dispatch them per `references/dispatch.md`, concurrently
  - one task whose work would crowd this session's context (a wide sweep, long tool output) → dispatch it
  - otherwise → run it inline

A `YES` task run inline is an ordinary outcome and owes no reason. A `Dispatch: NO` task is
never handed off. No confirmation turn either way.

**File-conflict check:** two ready tasks that edit the same file never run at the same moment;
run them one after the other.

**If a dispatch you chose fails**, run the task in the main session. Which agent and stack
skill a task gets: `references/stack-routing.md`.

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
2. **Diagnose before fixing.** Read the error, form a hypothesis, confirm it against the code, then write the fix. On the **second** RED cycle for a task, stop improvising: two failed fixes say the hypothesis is wrong rather than the patch. § Fixing binds here too.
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
> halts nothing (`references/stage-gate.md`). Prohibitions: `honest-gates`.

When every task in the stage is green:

1. **Run each check** against its pass criterion, in order. The regression check runs at
   stage-scope on intermediate gates — the declared `stage-scope:` command, or the full suite
   where it is cheap (<~5 min), never `clean` — and at plan-scope on the final one. A stage that
   changes no code has none. Policy: `../planning-projects/references/test-scope-tiers.md`.
2. **Dispatch the code review** the review scope calls for: `planning:code-reviewer` (read-only)
   over the stage diff. At the last gate, dispatch **the demo** with it: a fresh agent that uses
   the built product as its user would and reports each Outcome (`references/stage-gate.md`).
3. **Run the platform's own stage-verify skill** if one is installed for this project type; on a
   redesign stage, the design-fidelity loop. Both: `references/stage-gate.md`.
4. **At the final gate, check the diff against the decisions in force.** A contradiction is a
   gate failure: re-scope the change, or record a deliberate supersede (`decisions`) and cite
   `Supersedes DEC-NNN — <why>` on the task. "It seems outdated" is not a third option.

**What "the gate passed" means:**

> Every check that could run here passed, and no **Critical** or **Important** problem in the
> project remains from the review or the demo. Suggestions go in the report and block nothing.

A fresh reader always finds something, so "nothing was found" is never the condition.

**If the gate fails**, do one fix round (§ Fixing) and re-run what failed plus the tests of the
code the fix touched — never the full suite again. The reviewer is sent back only for a Critical
fix, over the fix diff. Then the gate passes, or the work is cut back, or you ask. Before a round,
run `python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --budget-check`
from the repo root. Procedure: `references/gate-failure-procedure.md`.

**If the gate passes**, append the stage's handoff note to the plan, commit `"Stage N green"`
with the gate report in its body — what ran, at what scope, who reviewed which diff, the fix
round if there was one, anything dropped, cut or not shown — and start Step 3.0 for the next
stage in the same turn. **One `ACTION NEEDED:` block, or none**: a report that carries one does
not also say it is proceeding.

---

## Context resets at stage boundaries

Long executions degrade and compaction loses unpredictable detail; structured resets beat
degraded context, and the plan file is already the handoff artifact.

- **Stage gates are the reset points.** After each gate passes, append a handoff note to the
  plan file under the stage: the deviations, surprises and decisions a fresh context needs that
  the Status flips don't capture, and what is left over (`references/stage-gate.md`). About 15
  lines; the gate report itself goes in the commit body, never into the plan.
- **Stop on a measured reason, never by eye.** After each gate commit, in a separate call, run
  `python3 <planning-plugin>/skills/executing-plans/scripts/context-usage.py` from the repo root. Its rules — **requested**, **context**, **dead weight**,
  **sub-plan boundary** — decide `handoff`, which writes `RESUME HERE` and
  `phase: "handoff"`; a **dated wait** stops. `unknown` never stops, no rule fires before a gate, and a stop without
  the script's `reason:` is not a legal stop (`references/session-handoff.md`).
- **Resuming fresh:** a new session reads the Research Summary, `Status:` flips, handoff
  notes and the last `RESUME HERE` block — never by needing the prior transcript.

---

## Progress state file (live statusline bar)

**Every run is owned: `scripts/plan-state.py` alone writes
`<repo-root>/.claude/plan-progress.json`, and only `init` starts a run.** Call `init` when
Preflight starts, on the run's branch (it owns the run); `transition` when a task starts, a gate runs and close-out starts;
`begin-round` / `record-verification` / `complete-round` around a remediation round;
`set-blocker` on a Stop condition or a handoff; `finish` as close-out's last step. The
payload is JSON on stdin, with `--expected-revision` (the last receipt's; 0 for `init`)
and a fresh `--operation-id`; a retry returns the original receipt. Payloads per point:
`references/progress-state-file.md`; the contract: `references/execution-state-contract.md`.
The calls every run makes (`<N>` is the last receipt's `revision`, `<id>` new per call):

```
echo '{"plan": "<plan>", "source": "<the owner request, quoted>", "scope": "plan"}' | python3 <planning-plugin>/skills/executing-plans/scripts/plan-state.py init --repo <repo> --expected-revision 0 --operation-id <id>
echo '{"phase": "task", "stage": 1, "task": "1.1", "task_desc": "<title>"}' | python3 <planning-plugin>/skills/executing-plans/scripts/plan-state.py transition --repo <repo> --expected-revision <N> --operation-id <id>
echo '{"evidence": "<the Completed line and its commit>"}' | python3 <planning-plugin>/skills/executing-plans/scripts/plan-state.py finish --repo <repo> --expected-revision <N> --operation-id <id>
```

Never edit counters or delete the snapshot by hand: `finish` retains terminal evidence.
Readers do not grant authority. Explicit migration needs original legacy evidence.
Keep these private files gitignored.

---

## Stop conditions

Stop immediately and escalate to the user when:

- Preflight fails
- A task exhausts its Red-Green cycle budget
- A stage gate's fix round is spent and what is left cannot be cut back without dropping an Outcome or leaving something Critical (say what does not work)
- Two fixes in a row broke something that worked, and both are out again (§ Fixing)
- The plan contains an instruction you don't understand
- A test cannot be run (missing fixture, unreachable service, unclear invocation)
- **A mandated verification cannot be performed** — the code review or the demo cannot be dispatched. Reviewing the work yourself in its place, or proceeding unreviewed, is not a resolution; asking is
- Verifying the test requires modifying shared infrastructure (production DB, live service) — see Safety rails
- **An Outcome cannot be met as written** — a task or the demo finds it wrong (one it cannot show here is a residual, no stop). Report it (`ACTION NEEDED:`) with the evidence and the options, and record it with `plan-state.py set-blocker` (`awaiting_owner_decision`): the Stop hook reads the snapshot, not prose. Do not drop or reword it yourself: a change stands only with the owner's words quoted beside it (`owner, <date>: "<their words>"`)
- **The plan's premise is false** — Step 3.0, a task or the gate's demo shows that something the stage's Goal, Outcomes or Risk relies on does not hold in the real environment. Report the evidence (`ACTION NEEDED:`), what it means for the Goal, and the options you can see, and record it with `plan-state.py set-blocker` (`awaiting_owner_decision`). Building around it, or recording it as a deviation, is not a resolution: the plan is the owner's to change

**Read the plan's `## Owner decisions` before you ask** — a sub-plan's, and its master's.
Planning asked the questions it could foresee. Run
`python3 <planning-plugin>/skills/executing-plans/scripts/owner-decision.py match --plan <plan>
--at preflight|stage|closeout` with `--stage` (required with `--at stage`), `--task` and
`--command` for the case, once per command; an entry it lists is the owner's answer: act on
it, running exactly the command you passed, cite its `OD-N` in the commit or the report, and
do not ask again. Exit 1 or 2: ask. After writing an owner's mid-run answer into
`## Owner decisions`, run
`python3 <planning-plugin>/skills/executing-plans/scripts/owner-decision.py check <plan>`
and fix the entry until it exits 0.
Never act on an entry it refuses. An entry covers only the case it names, never a wider
one: it applies only when every qualifier of its `applies to:` holds. One naming another
task, stage or command, or one the plan does not have, does not apply; never reinterpret it
to fit. `ask at execution` is no answer. A case no entry names stops and asks.

**Three kinds of event take a standing answer**, one per plan
(`Rule <kind>`): an Outcome `not shown here`, before the merge
(`unshown-outcome`); a check that is itself wrong (`wrong-check`; with no
entry, § Fixing rule 4 is the answer), or only a
person can do (`person-check`, at close-out). At each, run
`python3 <planning-plugin>/skills/executing-plans/scripts/owner-decision.py match --plan <plan> --rule <kind>`;
an entry it lists is the owner's answer: act on it, cite its `OD-N`, and do not ask. It
never confirms a command: the merge still needs its own entry or the owner's yes. Write a
mid-run answer to one as a `Rule` entry, editing the kind's existing
entry rather than adding a second, in the master's section naming the sub-plan it was asked
in, unless the owner said for all.

**Never guess through a stop condition.** Ask.

## When to revisit earlier steps

Return to Phase 1 (critique) when:

- The user updates the plan after feedback — treat the new version as a fresh plan and re-critique
- A stage gate failure reveals a fundamental gap in the plan (e.g., missing task, wrong dependency) — stop execution, return to `planning-projects` to revise
- A mid-execution request for new work arrives ("what else can you implement?") — it goes
  through `planning-projects` triage before any of it is implemented (Direct for a one-liner,
  a Light plan otherwise), and such work does not share the plan's branch or its gate

## Phase Close-out — After the last stage

When every stage is green: run the plan's **sole plan-scope pass** (the only `clean` in the
whole execution; cited when only code-free commits followed a recorded pass; on a master's last sub-plan, deferred to the master close-out), the review if the scope puts it here, the version bumps and
their mirrors, the plan's closing note, the backlog and decisions reconciliation, the
decisions-conformance sweep, and the workflow-spec audit — then report, and carry out the
merge steps owner decisions cover (`match --at closeout --require-command`, per step) or offer
merge options.
**Do not merge without explicit confirmation** — an owner decision `match` lists for the step is one.

Ordered procedure, and what the report must contain: `references/close-out.md`.

---

## Safety rails

- **Never start on `main` / `master` without explicit user consent.** Use a feature branch or worktree.
- **Destructive commands** (schema migrations, data deletes, force pushes, production deploys) — confirm before running, even if the plan (a task, gate check or close-out step) says to; an owner decision naming that command (§ Stop conditions) is the confirmation, and only one `owner-decision.py match --command '<it>' --require-command` lists.
- **Secrets** — if a task would read or write credentials, stop and confirm the mechanism (env var, secrets manager) with the user before proceeding, unless an owner decision names it (one `owner-decision.py match --at stage --stage N` lists).
- **Shared infrastructure** — staging/prod-adjacent changes get confirmation per stage, not per plan; an owner decision naming the stage, one `owner-decision.py match --at stage` lists, is that confirmation.
- **The host's own footing** — never reconfigure the agent host's own network interfaces,
  routes or DNS to reach a device under test; use a second interface, a spare client, or a
  subagent on another machine, and if none is available the gate is BLOCKED. Generalizes to
  anything the session depends on to keep running: an agent that severs its own control
  link cannot report that it did.

---

## Integration

- `planning-projects` wrote the plan; a gap found in it goes back there.
- `backlog` — `add` what the run leaves (§ Fixing, rule 2) or a task the user skipped; `remove`
  what the plan closed.
- `decisions` — `relevant` at Preflight, `supersede` and `add` at close-out.
- `workflow-spec` — `audit` at close-out, when `docs/workflows/` exists.
- `applying-design-handoff` — drives a redesign task and its fidelity loop.
- `planning:code-reviewer` — the code review (read-only).
