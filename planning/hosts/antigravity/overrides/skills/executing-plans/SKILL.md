---
name: executing-plans
description: Use when you have a planning-projects plan — Standard (staged), master (sub-plans), or light (single-stage) — and need to execute it, driving Red-Green loops and stage gates. Triggers on "execute this plan", "run the plan", "execute the master plan".
---

> On Antigravity, `<planning-plugin>` is this plugin's installed folder: the folder
> that holds `skills/` and `plugin.json` (by default `~/.gemini/config/plugins/planning`,
> or wherever `agy plugin install` placed it). In a shell command use its absolute path,
> quoted. Ask the owner with `ask_question` and wait for the answer; in print mode
> persist the pending question and stop safely. A timeout or cancellation is never
> consent.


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
| `references/stage-execution.md` | Phase 1 to Phase 3 — opening a stage, preflight, the Red-Green loop and its steps |
| `references/stage-gate.md` | running a stage gate |
| `references/gate-failure-procedure.md` | a stage gate has failed |
| `references/close-out.md` | every stage is green |
| `references/progress-state-file.md` | writing `.claude/plan-progress.json`, or wiring the statusline |
| `references/session-handoff.md` | a gate has passed — continue or hand off; or `--adopt-handoff <id>` |
| `../planning-projects/references/owner-decisions.md` | an owner decision's scope is in doubt |

Paths are relative to this skill's directory; from a dispatch use
`references/<file>`.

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

Read `references/stage-execution.md` § Phase 1 — Load and critique before loading the plan.

## Phase 2 — Preflight

Read `references/stage-execution.md` § Phase 2 — Preflight before running Preflight.

## Phase 3 — Stage execution

Read `references/stage-execution.md` § Phase 3 — Stage execution before opening Stage 1;
it carries Steps 3.0 to 3.5.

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
- `code-reviewer` — the code review (read-only).
