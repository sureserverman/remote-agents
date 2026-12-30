# Gate authoring — the measurements behind the rules

`../SKILL.md` § Phase 4 — Stage Gates and its subsections carry the rules an author must
follow. This file carries the reasoning and worked examples behind those rules, and the
accretion argument behind `../SKILL.md` § A plan that adds an obligation names what it removes.

## Why a process only ever grows

Every plan arrives with a reason to *add* a step, and none arrives with a reason to *remove*
one. That growth is invisible per plan and obvious in aggregate: each new rule is individually
defensible, and the sum is a workflow where a small change costs more than it is worth. Where
no rule asks what a step removes, the growth continues unchecked — the Removes /
Replaces / Adds-net rule exists to make the question unavoidable rather than to make adding
hard.

The point of the `Adds, net:` option is that it must be *argued*, not assumed. A run cannot be
asked to weigh a cost nobody wrote down.

## Every fact has one owner — a worked example

A check that re-runs a task's own assertion buys nothing: the task cannot be green without it.

**A worked example:** suppose a single fact — the CSV export is removed — is verified **four times**:

1. a task test asserting the router serves no `export_csv` route,
2. a Stage-1 gate grep,
3. the same grep repeated at close-out,
4. a `(judgment)` line asking an evaluator to confirm no surviving claim that a report can
   be exported as CSV.

Three of those are coverage: the task test (this router change is right), the tree-wide
sweep (the vocabulary is gone everywhere), and the close-out repeat, which re-runs that sweep
over a tree two stages of commits larger. The judgment line is cost with no coverage behind it
(`set-valued-checks.md` § Worked example — a sweep is not licence to sweep twice).

The `(judgment)` line is the worst place for this defect because the marker routes to an
an agent, the most expensive check in the plan.

## Where the class-predicate rule fits

The "strictly wider set" exception is the class-predicate rule doing its job: the gate owns the
*class*, the task owns its *instance*. The widening has to be **nameable** — "the task proved
the route is gone from the router; the gate sweeps the whole source tree for the
vocabulary" — because an unnameable widening is indistinguishable from a duplicate.

## The plan's goal is one check, in the final gate

Every Standard plan, Light plan and master register entry carries at least one gate check
marked `(goal)`. It is the plan's goal written as a sweep over the **whole** artifact the goal
is about. The rest of a gate proves what a stage built; the `(goal)` check proves the stage
has not left the plan's goal short.

- **The goal check sweeps the whole artifact.** It is never a subset by category: a sweep
  restricted by a filter (`awk '$4 ~ /public/'`, `git ls-files | grep -v …`) checks the members
  the filter keeps and none of the rest. Where the subset really is the whole set, say so with
  `(scoped)` (`set-valued-checks.md` § The sixth error).
- **A plan carries one `(goal)` check, in its final gate.** An earlier gate repeats it only
  when that stage's own tasks can make it fail, and the line says which tasks. There it makes
  a gap fail at the stage that made it rather than at close-out.
- **It must be cheap.** A sweep, not a suite: it runs at every gate that carries it.
- **`(judgment)` is allowed on it only where no command can decide the goal.** Write
  `**(goal)** **(judgment)** …` and name what the reader decides.
- `(goal)` is orthogonal to shape. The check is still classified, so an instance-shaped goal
  check is still INSTANCE-SHAPED.

`../scripts/validate-gate-checks.py` reports a plan or master entry with no `(goal)` check as
GOAL-CHECK-MISSING, and a filtered sweep as FILTERED-SUBSET. Both are advisory notes.
A **new** plan is presented with zero GOAL-CHECK-MISSING, as it is with zero INSTANCE-SHAPED.
It checks presence, not placement: a plan whose one `(goal)` check sits in its final gate
reports zero, which is the intended shape. Whether an earlier gate needs the repeat is the
author's to check; no reviewer brief asks for it.

**Why repeat it where a stage can fail it.** Suppose a sub-plan whose Goal ends "every endpoint in the
inventory then has a named owner", and whose stage gate sweeps `awk -F'|' '$4 ~ /public/'`, the
`public` rows only, while `internal` rows need owners too. No check sweeps the goal over the
whole inventory, so every gate passes and the gap surfaces only at the plan's demo. A `(goal)` check
at the gate of the stage that builds the inventory fails there.

**Why not in every gate.** The 2026-11-13 execution audit found three plans whose `(goal)`
check was a grep that became true in the first stage and could not fail afterwards, yet ran
at every later gate; across 72 recent plans, 628 gate checks stood for 504 tasks. A check no
later task can change decides nothing after the gate where it first passed.
