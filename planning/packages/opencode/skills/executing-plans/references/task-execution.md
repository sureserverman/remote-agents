# Task execution

`../SKILL.md` § Step 3.2 and § Step 3.3 carry the rules. This file carries what fires on a branch.

## Test first

A test's first run, before the code exists, tells you whether the test works: one that passes
already tests nothing, and one that fails for the wrong reason is wrong now, when that is cheap to
see. Fixing it does not use the task's cycles, which bound failed fixes of the product. If the test
cannot be made to fail for the named reason, the task's `Test:` is wrong: that is a plan defect.

Name the tests to match the selector the plan gives (`pytest <file> -k <expr>`) as you write them.

Between the start of the loop and the commit, run the task's own `Test:` and nothing wider. The
stage gate runs the stage-scope command once
(`../../planning-projects/references/test-scope-tiers.md`).

## After a task commits, the next one starts in the same turn

"Next is Task 2.2", "starting now with Task 2.1" and "say the word and I'll start Task 2.4" all end
the turn with nothing started. Report the finished task in the turn that opens the next one, or not
at all; a handoff note is owed at a stage boundary, not after every task.

## Waiting on background work

Wait on a background job by its own completion: the host's notification, `wait <pid>` for a job this
shell started, or a sentinel file the job writes last. A loop on `pgrep -f run-tests.sh` never
returns, because the shell running the loop matches the pattern; if a name search is unavoidable,
write `pgrep -f '[r]un-tests.sh'`.

**What this run started, this run stops.** Note the id each launch returned. At close-out and before
a handoff, stop every shell, monitor and agent the run started, whether or not its result was used. At
a handoff, list them in the `running:` line of the `RESUME HERE` block, each marked stopped: a new
session cannot look them up. An agent's own commands can outlive the agent.

## A task test has a time budget

On a plan that declares test-scope commands, a task's `Test:` may take 300 seconds, or the plan's
`task-test budget: N s`. A test over it is a Stop condition: record it with `set-blocker` and ask. Do
not narrow the test to fit; the task needs re-planning.

## Committing a task whose plan lives outside the repo

The records home may be outside the repo, often in no git repository at all. Edit the plan at its
absolute path, and run `git add` and `git commit` from the repo root. Never change into the plan's
directory in the same command: the edit lands, git fails there, and the plan says `[x]` for work that
was never committed. Such a plan's `Status:` flip rides no commit, so do not report that it did.
