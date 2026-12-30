# Format generations: what an old plan lacks

`plan-migrate.py inspect` reports a plan's gaps against today's format. Each gap ID in this file's table
names one change to the plan format, with the version that made it. A gap is read only
from the plan's **open part**: its header sections, a Preflight that has not run, and every
stage not finished. A finished stage keeps its old form, because its gate already ran and
passed under the rules of its day. A Preflight that has run loses only its boxes from the
open part; its other lines (a `**Dry run**` record) stay. An h2 `## Stage N Gate …` heading
(an old gate, or a report written after one) and a repeated stage number belong to the
stage already open, never to a new one.

| Gap | Since | Today's rule | The migration's fix |
|---|---|---|---|
| `G-STATUS` | before 1.0 | Every task carries `- **Status:** [ ]` as its first field | Add it: `[x]` for a task the report reads `done`, `[~]` for `partial`, `[ ]` otherwise |
| `G-PARALLEL` | before 1.0 | A task's hand-off field is `Dispatch: YES/NO` (`Parallel:` stays only in a master's register) | Rename the field in open tasks |
| `G-OUTCOMES` | before 1.0 | A stage delivering to a person or another program says who meets it and what they get, under `**Outcomes:**` | Write Outcomes for the open stages a user meets, from the Goal and Research Summary |
| `G-OWNER-MISSING` | 1.1.0 | The plan has `## Owner decisions`, or its `none` line | Ask the owner the catalog's questions (planning-projects' owner-decisions.md) and record the answers |
| `G-OWNER-FORM` | 1.1.1 | One strict line per entry; `owner-decision.py check` exits 0 | Rewrite each entry in the strict form, keeping the owner's quoted words and date; an entry that cannot keep them is asked again |
| `G-RULES` | 2.4.0, 5.6.0 | Three `Rule <kind>` entries: wrong-check, unshown-outcome and person-check. Older `outside-defect` and `spent-rounds` entries stay in the file and no longer count | Ask the missing ones in the same owner round |
| `G-GATE-HEADING` | 1.2.0 | Each stage's gate is a `### Stage N Gate` heading over its `- [ ]` checks | Move the open stage's gate under the heading; drop "Stage gate" pseudo-tasks that only restate it |
| `G-GOAL` | 2.3.0 | One `(goal)` check, in the final gate, sweeping the plan's goal; in a master, one per register `**Gate:**` | Write it for the final gate (or each open register entry) |
| `G-ROUTING` | 2.0.0 | Dispatch routes through `../../executing-plans/references/stack-routing.md` | Replace the retired `dispatching-parallel-agents` path |
| `G-PROBE` | 3.0.0 | No Preflight dispatch probe | Delete the probe box from a Preflight that has not run (a Dry-run line naming the probe is prose, not the gap) |
| `G-REGISTER-SUITE` | 2.5.0 | A register `**Gate:**` names the suites the sub-plans share, never the full suite | Replace the full-suite check with the shared modules' suites |
| `G-REVIEW-SCOPE` | before 1.0 | Preflight declares `review-scope: <tier> — <reason>` | Declare it in a Preflight still to run |
| `G-DRY-RUN` | 2.4.0 | A new plan records a `**Dry run**` block in Preflight | Regenerate through planning-projects, which runs and records it |

From 3.1.0 to 5.2.0 the plan format did not change.

**`V-<CLASS>`** is a failure that `validate-gate-checks.py` or `validate-dispatch.py --cutover 0000-01-01` reports over
the open part, for example `V-INSTANCE-SHAPED` or `V-YES-SAME-STAGE-DEP`. The cutover is set
to the start of time so an old plan is held to today's dispatch rules. The fix is the one
the validator's message names. A gate selector counts as unmatched only when the whole plan
declares no task building it, since that task may sit in a finished stage. On a master,
only the failures named against the master itself are kept; each sub-plan has its own row.
`V-NO-GATE-CHECKS` means the open part has no gate check the validator can read (dropped
when `G-GATE-HEADING` already names the cause). `V-VALIDATOR-ERROR` means a validator or
`owner-decision.py` crashed on the plan: the report cannot vouch for it, so fix the plan's
encoding or report the crash before migrating.

`G-REGISTER-SUITE` is found by a word list (`full suite`, `run-tests.sh`, a runner with no
target). A check it misses is left for the owner's reading of the rewritten register.

## Task done-state evidence

`inspect` takes a task's done-state from, in order:

1. its `- **Status:**` field (`status`);
2. its own checkbox bullets, `**Acceptance criteria:**` boxes included: all ticked `done`,
   some `partial` (`checkbox`);
3. with `--repo`, a commit dated on or after the plan's date whose subject names
   `Task N.M` (`commit <sha>`). A subject saying `revert`, `WIP` or `red` is not evidence;
4. bullets none of which is ticked, with no such commit: `open` (`checkbox`).

Ticked Preflight or gate boxes are not task progress. A task with none of the three is
`unknown`, and the plan's action is `ask`. The owner answers per stage, and the migration
quotes the answer in the plan's `**Migrated:**` line. A commit names a task number, not
a plan, so a repo that ran two plans can lend one plan's `Task 1.1` to the other. So any
`commit` evidence also makes the action `ask`: the report names those stages under
`confirm_stages`, and the owner confirms them in the same round.

`inspect` checks for a run in flight only with `--repo` (the project's repository, where
`.claude/plan-progress.json` lives); without it the report says `run state not checked`.
