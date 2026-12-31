# Plan document format

The literal template `planning-projects` emits. Consulted once, at write time.

## Plan Document Format

Output the plan as a markdown document following this structure. Save it to `<records home>/plans/YYYY-MM-DD-<topic>-plan.md` (`../SKILL.md` § Output location).

```markdown
# Project Plan: [Name]
Date: [YYYY-MM-DD]

## Research Summary

### Online sources
- [What was found, with links]

### Linked notes / local docs
- [Prior decisions, architecture notes]

### Project context
- [Existing patterns, dependencies, test framework]

## Decisions in force

[One NON-CHECKBOX bullet per binding entry — a raw `- [ ]` here would be read as
deferred work by the plan parser (backlog unify) and become a false backlog candidate.]

- DEC-NNN — [title] (accepted; [domains]) — [the constraint in one line]
- DEC-NNN — [title] (accepted; security; from a resolver-listed register) — [the constraint in one line]

**Registers consulted:** [`<records home>/decisions.md`; any register the records resolver lists …]

[The owner's answers to the questions execution would stop for, asked in one batched round
before the plan is presented (`owner-decisions.md`). NON-CHECKBOX bullets, like the section
above. An entry covers only the case it names; execution still stops on anything else. The section holds only one-line entries (or the `none` line) and blank lines: `owner-decision.py` reads nothing else, so this note stays above it.]

## Owner decisions

- **OD-1** — [the decision, in one line] — owner, YYYY-MM-DD: "[their words]" — applies to: [one place: Preflight, close-out, Stage N or Task N.M] (`[each command it covers]`)
- **OD-2** — [the decision] — ask at execution — applies to: [the case]
- **OD-3** — [the answer] — owner, YYYY-MM-DD: "[their words]" — applies to: Rule wrong-check

## Preflight

- [ ] [Check 1]: [how to verify]
- [ ] [Check 2]: [how to verify]
- [ ] Review scope — `review-scope: <none|light|standard> — [why, in one clause]` (`planning/skills/executing-plans/references/review-scope.md`)

**Test-scope commands** (per test-scope-tiers.md — only when the full suite exceeds ~5 min):
- stage-scope: [cheap checks in full + expensive suites for touched modules; no clean]
- plan-scope:  [the single full clean pass, quarantined tests included]

**Dry run** ([date], at [short sha] on `[branch]` — what the planner ran before presenting, per dry-run.md):
- Preflight: [n of m checks run now, and what came back; not run: which, and why]
- Commands: [what each Test: and gate command's probe returned; a command that could not start, and what changed]
- Premises: [Stage N — the assumption — the command — what came back — holds / false / not checkable here]

---

## Stage 1: [Name]

**Goal:** [one sentence, naming who it is for]
**Outcomes:** [who uses the product — a person or another program]
- Works: [what they get]
- [a failure that user can cause through the product] → [what they see]
<!-- Outcomes name the person or program that uses the product. Write a failure line only
     for a failure that user can cause through the product's own interface as this plan
     changes it. A stage whose result only a later stage or the project's own tests consume
     omits Outcomes.
     An Outcome the session cannot show by its user's route, with what exists today,
     ends with `*(needs: <what a person would need to show it>)*`: the demo reports
     it as `not shown here` and the owner is asked about the merge while the plan is written.
     Keep only Outcomes bullets under the field; indent a wrapped line. -->
**Depends on:** none
**Blocks:** Stage 2
**Risk:** LOW | MEDIUM | HIGH — [reason]
**Rollback:** [what to undo and how]

<!-- At the first driveable stage, include one bounded integration smoke case:
**Requirement origin:** [owner requirement / approved design / explicit assumption]
**Early premise:** [actual artifact/route, concrete smoke invocation, evidence reference]
**Evidence claim:** [synthetic / retrospective / prospective / live_local_protocol; claim limits]
**Remaining authorized work:** [what proceeds if this premise or requested live claim is blocked]
Step 3.0 runs the early premise's smoke with its premise checks. A fixture cannot establish live AI usefulness. -->

### Task 1.1: [description]
- **Status:** [ ]
- **Depends on:** none
- **Blocks:** Task 1.2
- **Dispatch:** YES
- **Scope:** [the set this task sweeps — omit for a single-artifact task]
- **Test:** `[exact command or criterion]`
- **Red-Green max cycles:** 3

### Task 1.2: [description]
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Blocks:** Task 1.3, Task 2.1
- **Dispatch:** NO (blocked by 1.1)
- **Test:** `[exact command or criterion]`
- **Red-Green max cycles:** 3

### Stage 1 Gate

<!-- Gate checkbox states: `[ ]` not yet run · `[x]` ran and passed · `[~]` BLOCKED,
     the check could not be run here. `[~]` is not a softer `[x]`: a plan carrying one
     cannot classify as completed, however its close-out line reads. A gate that ran
     and FAILED is not written down at all — it is repaired (honest-gates).
     To close a plan whose gate genuinely cannot be run here, add a terminal
     `**Blocked-accepted:** <date> — <why>` line beside the close-out line. That is
     the author's answer, and it is the ONLY thing that retires such a plan; do not
     edit the `[~]` to `[x]`, which falsifies the record the marker exists to keep. -->
- [ ] **(goal)** [only where this stage's own tasks can make the plan's goal fail: the final gate's goal sweep, naming those tasks; delete the line otherwise, unless this is the plan's final gate. A plan carries one `(goal)` check, in its final gate; an earlier gate repeats it only when that stage's own tasks can make it fail — gate-authoring.md § The plan's goal is one check, in the final gate]
- [ ] [Integration check]
- [ ] [Class predicate — the sweep that proves a set-wide property, e.g. `! grep -rl '<the stale claim>' <scope>`]
- [ ] [No regressions in touched scope (stage-scope — see references/test-scope-tiers.md); a stage that changes no code names its validators, build check and the tests naming its files instead]
- [ ] [Stage goal verified end-to-end]
<!-- The plan's **Outcomes:** get one demo, at its last gate, at scope `standard`; do not
     restate them here. A `(judgment)` line also buys an agent. Add one only where
     a reader decides something else no command can, and say what:
- [ ] **(judgment)** [what a reader decides here that no command can] -->

---

## Stage 2: [Name]

**Goal:** ...
**Outcomes:** ...
**Depends on:** Stage 1 gate passing
**Blocks:** Stage 3
**Risk:** ...
**Rollback:** ...

[Tasks with Depends on / Blocks / Dispatch fields...]

### Stage 2 Gate
- [ ] **(goal)** [the plan's goal as one cheap sweep over the WHOLE artifact it is about — the final gate carries it]
[Checks...] — if Stage 2 is the plan's final stage, its gate replaces the
regression check above with the plan-scope bullet instead:
- [ ] [Full clean test pass (plan-scope — the plan's single full run); none when no task changes code]
- [ ] **(judgment)** [No change contradicts a decision in force (list the DEC IDs in
      scope, from every register consulted); any Supersedes citation has been recorded via the `decisions` skill's `supersede` operation] — a
      conformance judgment over a diff; no sweep can prove it
```

---
