# Phase Close-out — after the last stage

Reached when every stage is green, or when a gate check is `[~]` and cannot be run here
(§ Closing a plan whose gate could not be run). Work the steps in order.

1. **At scope `light`, run the plan's one code review now**, over `<plan-base>..HEAD`
   (`stage-gate.md` § The code review). A Critical or Important problem gets the one fix round, as at a gate. Also run any
   integration or e2e tests the plan flagged.
2. **Bump versions for what changed.** Breaking or removed → major; new capability → minor; the rest
   → patch. Bump every place that mirrors it: grep the old version string. Add a `CHANGELOG.md` entry
   if the project keeps one, and commit. When the right bump is unclear, state your call. **On a
   sub-plan, skip this**: bumps wait for the master close-out.
3. **Run the plan's one plan-scope pass, last**, so it proves the tree that merges: the declared
   `plan-scope:` command, with any quarantined slow tests. If the final gate already ran it on this
   tree, or only code-free commits followed
   (`../../planning-projects/references/test-scope-tiers.md` § A stage that changes no code), cite that
   run instead. Record it as a `**Full pass:**` line with the commit, its tree hash
   (`git rev-parse HEAD^{tree}`), the count and the seconds: the next Preflight cites it. **On a
   master's last sub-plan, skip it**: the master close-out runs it after the bumps
   (`master-plans.md` step 5).
4. **Ask about what only a person can settle.** For each Outcome the demo reported `not shown here`,
   run `python3 <planning-plugin>/skills/executing-plans/scripts/owner-decision.py match --plan <plan> --rule unshown-outcome`;
   for each `[~]` marked `*(person-check: …)*`, the same with `--rule person-check`. An entry it lists
   is the owner's answer: act on it and cite its `OD-N`. With none, ask now, in the report's
   `ACTION NEEDED:` block, with who has to do what.
   - *Finish and list it*: a person-check is closed over with a `**Blocked-accepted:**` line quoting the
     answer.
   - *Hold until it is done*: stop here. Record it with `plan-state.py set-blocker`
     (`waiting_external`, the check as its `dependency`) and leave a sub-plan's register entry `[ ]`.
5. **Close the plan file.** Every task `[x]`, or named as not done. Append
   `**Completed:** YYYY-MM-DD — commits: <list>`. With any `[~]` left, first read
   § Closing a plan whose gate could not be run.
6. **Reconcile the backlog**: `backlog` `remove` for each `Closes BL-NNN`, and check that what the run
   filed is there.
7. **Reconcile the decisions.** Check the whole diff against the decisions in force; a contradiction
   without a `Supersedes` blocks the merge. Record each `Supersedes DEC-NNN` (`decisions` `supersede`)
   and each constraint the run discovered (`decisions` `add`: constraint, evidence, rejected
   alternative, cost). If you cannot name an alternative or a cost, it was not a decision.
8. **Audit workflow specs** when `docs/workflows/` exists: `workflow-spec` `audit` over the plan's
   diff. A `Removed` finding the plan did not declare is a regression: stop before the merge. Show the
   user each `Moved` or `Modified` one.
9. **Stop every background shell, monitor and agent this run started, whether or not its result was used** (`task-execution.md` § Waiting on background work),
   then report: stages and commits, version bumps, who reviewed which diff or why nobody did, what was
   cut, dropped or not shown, backlog and decision IDs, where the plan is.
10. **Merge.** Carry out each step — merge, pull request, push, tag, branch deletion — only where
    `owner-decision.py match --at closeout --command '<it>' --require-command` lists an entry, run
    exactly as checked. With none listed, offer the options; do not merge without explicit
    confirmation.
    - A merge, push or tag whose tree already has a passing CI run cites that run and does not wait for
      another, not even for one the push itself starts. Only a merge that makes a new tree waits. A
      tag on a commit with no run yet: start one by hand first. A release procedure a plan writes
      follows the same rule.
    - Run `plan-state.py finish` (this file's last section) before anything switches off or deletes the
      run's branch: the run is owned by its branch.
    - On a sub-plan, branch deletion, worktree removal and any merge that leaves the branch wait for
      the master close-out, because the next session's run is held on that branch.
    - Remove the run's own worktree under `.claude/worktrees/` after `finish` and before deleting its
      branch, from the main checkout: `git -C <main checkout> worktree remove <path>`. Only once the
      branch is merged, pushed, or the owner drops it. It takes ignored files with it. If git refuses,
      leave it and say why.

## The report asks in one place

The form is `stage-gate.md` § ACTION NEEDED — the one place a report asks the user for something. A merge offer is a decision, so it
goes in that block, numbered together with anything else you need. Before a report that asks, record
the choice with `plan-state.py set-blocker` (`awaiting_owner_decision`). With nothing to ask, there is
no block, and the report says what was done.

## Closing a plan whose gate could not be run

A `[~]` check keeps the plan in flight for every reader, because completion was never proven. Write
`**Blocked-accepted:** <date> — <why>` beside the `**Completed:**` line, at column 0 (indented under
the box, no tool reads it), naming the check. It says the owner looked and closed the plan anyway, so
it quotes them; it is not yours to grant.

- Never edit the `[~]` to `[x]`. The one exception: the check has since really run and passed. Then
  write `- [x] <the check> *(ran YYYY-MM-DD — <the evidence>)*`, and no `**Blocked-accepted:**`.
- `**Abandoned:** <date> — <why>` closes a plan by giving up on it, `[~]` or not.
- **On a sub-plan, write the markers now.** The master's register entry flips on them
  (`master-plans.md` step 3), so a postponed close-out leaves the master stuck. The exception is an
  owner's answer to hold a person-check.

## Last step, every close-out

Run `plan-state.py finish` with the close-out evidence. The finished run is immutable, and the next
`init` archives it under `.claude/plan-state-archive/`. Never move or delete a state file by hand
unless a refusal asks for it: a refusal about a leftover run names the command to run
(`plan-state.py release`). Report a damaged file to the owner.

**A sub-plan that hands off at its boundary still runs `finish` here.** A finished run cannot be held,
so the hold goes on a fresh run: `init` one with the run's original owner source and scope — on the
next sub-plan when it runs in this repository, on the closing sub-plan when it runs in another — then
`set-blocker` it with disposition handoff and publish `ready` (without `--sub-plan-boundary` for the
first, with it for the second).

**`finish` ends the run, not the master.** Its receipt's `next` says what is left: the register entry
and its gate, then the next sub-plan, or the master's own close-out (`master-plans.md` step 5). Go on
to it in the same turn.

## Answering a pending request after completion

After `finish`, run `python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py finished --root <repo root> --plan <absolute plan path>`.
It writes a v2 `HANDOFF_FINISHED` only for this session's pending v2 request, and only when the whole
single or master workflow is closed. A sub-plan closing while its master has more work writes nothing:
run it again once the master has its closing line. `no-request` (exit 0) is the usual answer. A refusal
(exit 3) names the unmet condition and changes nothing. A blocked-accepted close-out cannot answer as
finished.
