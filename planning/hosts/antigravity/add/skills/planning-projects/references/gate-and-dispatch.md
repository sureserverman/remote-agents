# Stage gates and dispatch

> Read by `../SKILL.md` § Phase 4 and § Phase 5. Paths in this file are relative to this
> references folder.

## Phase 4 — Stage Gates

After all tasks in a stage pass their individual tests, run a stage-level integration check before proceeding to the next stage. Individual tests prove each piece works. Stage gates prove the pieces work together.

### What a stage gate checks

- **Integration**: The tasks in this stage interact correctly (e.g., the API endpoint serves data from the database schema that was just created)
- **Regressions**: Scoped to the gate's position in the plan. Intermediate gates check at **stage-scope** — cheap host-side checks in full, any expensive suite restricted to the modules the stage touched, never `clean`. The final gate (and close-out) runs **plan-scope** — one full clean pass — except on a master's last sub-plan, whose final gate stays at stage-scope: the master close-out runs that pass after the bumps. A cheap full suite (well under ~5 min) skips the tiering. Scope policy: `test-scope-tiers.md`.
- **Goal verification**: The stage's stated goal is actually met end-to-end, not just task-by-task
- **Early integration premise** — at the first driveable stage, author one bounded
  smoke case against the actual available artifact and configured route. Record
  requirement origin, evidence claim and remaining authorized work in that stage's
  fields (template). Label fixture/synthetic scope explicitly; a missing requested
  service blocks its live claim. Continue other runnable authorized work, and use a
  structured wait only when the next actual operation depends on it. This early
  smoke does not replace the whole-artifact `(goal)` check or final live validation.
- **Live artifact over static checks** — **once per plan**, at the final gate of the last stage shipping user-visible behaviour, and only what this session can drive (adb, a probed VM, an endpoint). Unit tests pass on stubbed features; only live interaction catches them. A check needing a person the session cannot reach — a fluent reviewer, an accessibility tester, the owner's phone — is not a gate check but a close-out `ACTION NEEDED:` item; one found in a gate is a `person-check`. Why once: 167 VM calls, one master.

### Every fact has one owner

**A fact a task's `Test:` proves is not re-proved at the gate.** Write each gate check to
verify something no task test already decides — integration between the stage's tasks, the
stage's goal end-to-end, regressions. Two exceptions, and they are the useful cases:

- **A strictly wider set**, provided the widening is *nameable*: "the task proved the route
  is gone from the router; the gate sweeps the whole source tree for the vocabulary". The
  gate owns the *class*, the task owns its *instance*.
- **A different mechanism proving a different claim.** A test asserting the code behaves
  and a sweep asserting no stale prose survives are two facts, not one fact twice.

**A `(judgment)` line may never restate a fact an executable check in the same plan already
decides.** The marker routes to an evaluator dispatch — the most expensive check in the
plan. Reserve it for what genuinely needs a reader.

A worked example of one fact verified four times: `gate-authoring.md`.

### Write a set-valued check as the sweep that proves it

**A gate check over a set is an executable sweep, not a spot check**. A check that
names one artifact where the goal is a property of many cannot fail on the siblings that make
the defect class — they survive the gate.
So a check whose goal quantifies over a set is written as the command that sweeps it:
`! grep -rl '<the stale claim>' <scope>` rather than "file X no longer says Y". A sweep for
a forbidden call matches the bare name, so an import cannot hide the call
(`set-valued-checks.md` § The fifth error).

A check that genuinely needs a reader carries the **(judgment)** marker and routes to the
gate's evaluator — the sanctioned escape hatch, not a loophole. **Most gates carry none:**
each buys an agent. Write one only where a reader decides what no command can.

Verify before presenting: `python3 scripts/validate-gate-checks.py <plan>` (in this skill's
directory). **A newly authored plan may not be presented while it reports INSTANCE-SHAPED.**

Worked examples, the predicate-vs-instance test, and the validator's classification rules:
`set-valued-checks.md`.

### When a stage gate fails

`executing-plans` owns the procedure (`../../executing-plans/references/gate-failure-procedure.md`):
one fix round, then the work is cut back or the owner is asked.

---

## Phase 5 — Dispatch

Mark a task `Dispatch: YES` when its `Depends on` are satisfiable independently and it
shares no file with a sibling: `YES` says the task is safe to hand off, and the executor
decides whether it is. The dispatch procedure belongs to
`../../executing-plans/references/dispatch.md` and `executing-plans` Step 3.2; what the *plan*
owes them is accurate `Depends on` / `Blocks` / `Dispatch` fields and a file-conflict-free set.
`python3 scripts/validate-dispatch.py <plan>` checks exactly that before presenting: it fails a
YES task that depends on a same-stage sibling, two YES siblings sharing a `Scope` path, a YES
task with no `Scope`, a stage-dependency cycle, and a master's YES sub-plan that reads a sibling.
