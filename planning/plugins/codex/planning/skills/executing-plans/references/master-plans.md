# Master plans

How `executing-plans` runs a `*-master-plan.md`. Format: `../../planning-projects/references/master-plan-format.md`.

A master plan links 2–7 **sub-plans** — each a standard planning-projects plan in the
same directory — through a `## Sub-plans` register carrying per-entry `Status`, `Plan`
link, `Goal`, `Depends on` / `Blocks`, `Parallel`, and a `**Gate:**` block of cross-plan
integration checks.

**Critique (master-level Phase 1).** Before executing anything: every register `Plan:`
link resolves to an existing file; register `Depends on` / `Blocks` fields are symmetric
and acyclic; every entry ends with a `**Gate:**` block; every sub-plan carries the
`Master:` backlink and is itself a valid planning-projects plan (critique each one on
load, as usual). Surface concerns before starting.

**Step 4a applies here too** — run `validate-gate-checks.py` on the master itself, not only
on each sub-plan as it loads: its cross-plan checks live under `**Gate:**` markers.

**Execution model:**

1. **Order by the register graph.** A sub-plan is dispatchable when every entry in its
   `Depends on` is `[x]`. Execute it via the normal single-plan flow — its own
   Preflight, stages, Red-Green loops, gates, and close-out. On an unchanged tree hash, or only code-free commits since, its
   Preflight cites the previous sub-plan's plan-scope pass and runs no baseline
   (`preflight-checks.md` § Baseline: once, and never on a proven tree). `Parallel: YES`
   sub-plans with no repo/file overlap may run concurrently (separate sessions or worktrees), but
   the file-conflict rule applies at this level too: overlapping sub-plans run
   sequentially regardless of the graph. A sub-plan's reviewer and demo are also briefed with its master register Goal.
2. **A sub-plan boundary hands off unless context is under 25% or no sub-plan is left, and
   always when the next one runs in another repository under a version-2 reader.** Each sub-plan is a
   natural context-reset boundary (the trunk's Context resets at stage boundaries, scaled
   up): after the `"Sub-plan N green"` commit (item 3), run `../scripts/context-usage.py
   --sub-plan-boundary --plan <the sub-plan that closed>` in the next shell call. `handoff` → run session-handoff.md § On `handoff`
   (its id, `RESUME HERE` block and envelope) and stop, naming the plan the block is in for the
   fresh session. At a sub-plan boundary in this same root, the block goes in the next
   sub-plan, the plan the run is then held on; in another root it goes in the closing
   sub-plan, with the boundary flags. `checkpoint` writes it and refuses the closing
   sub-plan or the master in this root (`session-handoff.md` § On `handoff`, step 1);
   `continue` →
   open the next sub-plan now (`session-handoff.md`), or, when its reason says `master
   close-out owed`, go on to step 5 now: no sub-plan is left. The master
   file — register `Status` flips plus its handoff notes — is the cross-session handoff
   artifact; a fresh session needs the master, the next sub-plan, and nothing else.
   The closing sub-plan's close-out has already run `plan-state.py finish`, and a finished
   run cannot be held, so a handoff here holds a fresh run (`close-out.md` § Last step,
   every close-out), and the checkout stays on the sub-plan's branch.
3. **On a sub-plan's close-out** — once the sub-plan file carries a terminal marker — flip the
   master register entry's `- **Status:** [ ]` to `[x]`, run that entry's `**Gate:**`
   checks (they prove integration with previously completed sub-plans; a failure here is
   handled like any stage-gate failure, with the same one fix round), append
   a short `**Sub-plan N handoff:**` note under the entry, and commit
   `"Sub-plan N green"`.

   **What flips the entry is a terminal marker in the sub-plan file, and the set has exactly
   three members:** `**Completed:**` alone; `**Completed:**` **together with**
   `**Blocked-accepted:** <date> — <why>` when one of that sub-plan's gate checks is `[~]`; or
   `**Abandoned:**`. All are written into the sub-plan **before** the entry flips. **An
   intention to close out later is not a member of that set.**

   `[x]` beside an abandoned sub-plan says the entry is resolved, never that the work was done:
   if its goal still matters, re-scope the master.
4. **Version bumps are deferred to the master close-out.** One feature landing across five
   sub-plans is one release event, not five. Every other close-out step runs as usual, except
   the last sub-plan's full pass, which step 5 runs once after the bumps.
5. **Master close-out.** When every register entry is `[x]` and every gate passed: run
   the deferred version bumps once across everything the sub-plans touched (all mirrors),
   run the full suite after the bumps (the one full pass of the master, which the last
   sub-plan deferred, `close-out.md` step 3; cited, not re-run, when a recorded pass names
   the tree), then append to the master:
   `**Completed:** YYYY-MM-DD — sub-plans: <list>`.
   A sub-plan closed by `**Abandoned:**` is named in that line as abandoned — `Sub-plan N
   was abandoned` (or `Sub-plan N abandoned`) — so the list cannot read as though its work was
   done; `check-master-register.py` reports `MASTER-CLOSED-OVER-ABANDONED` for one it does not
   name that way.
   The master close-out deletes the sub-plan branches its owner decisions name, each only
   where `owner-decision.py match --at closeout --command '<it>' --require-command` lists it,
   and only once every boundary handoff has been accepted: a sub-plan close-out leaves its
   branch, because the successor's run is held there (`close-out.md` step 10).

   **Check the register against the sub-plan files before that line goes in**:
   `python3 <planning-plugin>/skills/executing-plans/scripts/check-master-register.py --project <repo>`
   reports every `[x]` entry whose sub-plan carries none of step 3's markers, or has a `[~]`
   gate check with no acceptance, and exits non-zero on any.

**Stop conditions are unchanged** and apply inside whichever sub-plan is executing; a
stopped sub-plan blocks its register dependents exactly as a failed task blocks its
`Blocks` list.


## Explicit execution destinations at boundaries

A completed sub-plan can hand off through its parent master's checkpoint while
continuing in a different execution repository. Resolve the next entry through the
explicit root/branch metadata in `master-plan-format.md` and the v2 protocol;
master-origin selection must name its completed current sub-plan. Do not skip the
current entry's integration gate or infer a root from the master plan's location.
Use `session-handoff.md`'s version-2 sequence, retaining the source channel and
creating/resuming the destination's own state. Without a capable reader, report
manual continuation and preserve the predecessor. This does not change the
master's dependency ordering, close-out requirements or owner constraints.
