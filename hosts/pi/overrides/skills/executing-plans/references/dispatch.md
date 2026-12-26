# Dispatch — running a plan's `Dispatch: YES` tasks

For the tasks `../SKILL.md` § Step 3.2 chose to hand to an agent. `stack-routing.md` says
which role and stack skill each one gets.

## Before dispatching

- The task says `Dispatch: YES` (older plans: `Parallel:`), and everything in its `Depends on` is
  green and committed.
- No two tasks sent together change the same file, or the same shared thing: a schema migration, a CI
  section, a feature flag. On overlap, send the one with more `Blocks` and run the other after it.
- The stage gate has not run yet.

Then dispatch without asking, every ready task together before waiting on any of them.

## Brief each agent

A child sees only its role brief. Build one per task from this template:

```
You are a sub-agent executing Task <N.M> from plan <plan-path>.

## What this is for
Stage goal: <the stage's **Goal:** line, verbatim>
<The Research Summary lines that promise something this task delivers, verbatim.>
Who uses this task's result: <the user, another app, a later task> — and what they see when it
works and when it cannot.

## Task
<Task description from plan, verbatim>

## Files
<Files from plan, verbatim — Create / Modify / Test paths>

## Context (only what this task needs)
<The 2-4 Research Summary bullets that bear on this task.>

## Decisions in force
<Only the entries bearing on this task, each in its own words: "DEC-NNN (accepted) — <constraint>".
Include any the task Honors or Supersedes. Omit the heading when none does.>

## Stack skill — read first (omit if the routing table names none)
<Filled from the request's `stack_skill`: the installed skill's SKILL.md, read before editing.>

## How to work
1. Write the test first. If the Test command names a `-k` expression or a test id, name your test
   so it is collected.
2. Run it and see it fail for the reason this task names. Any other failure means the test is wrong:
   fix the test.
3. Implement what "What this is for" describes: the success path and every way it can fail that a
   user can meet. The Test is the minimum evidence, not the spec.
4. Run the Test again: <Test command, verbatim>. Expected: <pass criterion>
5. If it fails: find the cause, make ONE fix, retest. At most <Red-Green max cycles> times, then stop
   and report.
6. If a fix breaks something that worked, take the whole fix out before trying another.
7. Run nothing wider than the Test. The main session does that at the gate.

## Constraints
- Do NOT modify files outside the Files list, refactor unrelated code, or add dependencies
- A bug you find outside this task: report it, do not fix it
- Dispatch no agents of your own
- Wait on a background job you start by its own completion — its notification, `wait <pid>`, or a
  file it writes last
- Leave changes uncommitted in the shared worktree; the parent alone integrates, ticks, commits
  and hands off

## Return
- STATUS: GREEN | ESCALATE
- If GREEN: changed files, how the test failed first, test output summary, bugs seen elsewhere
- If ESCALATE: last error, diagnosis, what was tried, what you need
- Return only after your own background work has finished or been stopped, and say which
```

A constraint that is not in the prompt is one the agent cannot honor. A security-sourced decision
never brings its report body into a prompt.

## Collect

For each GREEN task: check the changed files and diff, run the task's test in this session, flip
its Status, and see what its `Blocks` list opens. A worker that did the work but could not report
it: this session runs the test and commits.

For each ESCALATE task: hold its dependents, treat the diagnosis as evidence and not as a fix, and
bring the user the last error, your reading of it and the option you recommend.

After a round, run the round's own tests together in one invocation. Not the full suite: the stage
gate runs the stage-scope command once. Then back to `../SKILL.md` § Step 3.4.

## On Pi

- **Dispatch with `planning_dispatch`.** The extension registers the typed
  `planning_dispatch` tool. Pass a `requests` array of `{role, task, scopes, files, diff,
  stage_goal, decisions, stack_skill}` objects. The role is one of the shipped role names:
  `architecture-researcher`, `code-reviewer`, `design-handoff-reproducer`, `goal-evaluator`
  or `general-worker`. Each request starts a fresh installed Pi child in an isolated process;
  optional `concurrency` defaults to two. `timeout_ms` stops a hung child, after 30 minutes
  when omitted; files it already wrote stay, so check `git status` before a retry. A task
  over 20000 characters, or a `stage_goal` or `decisions` over 4000, is refused, never cut.
- **Stack skill.** Put the installed skill's name in `stack_skill`. The child runs without
  skills, so the tool gives it the path of that skill's SKILL.md to read first; a name that
  is not installed is refused.
- **Child isolation.** The spawned child gets `--mode json --print --no-session
  --no-extensions --no-context-files --no-skills --no-prompt-templates --no-mcp
  --no-approve` and a positive `--tools` allowlist from its role file. Its prompt comes on
  stdin with only the role brief fields; the parent transcript or a canary never enters.
  Project prompt files, skills, extensions and recursive dispatch are unavailable. The
  parent's current provider and model are passed on; no role pins a model or effort. A
  provider that only an extension registers is not available to a child, and its dispatch
  fails with Pi's error.
- **Reviewer isolation.** `code-reviewer` declares only `read`, `grep`, `find` and `ls`.
  It cannot write, edit or run a command, so it cannot change the target tree or execute
  project code. The parent prepares a read-only diff (for example with `git diff --no-ext-diff
  --no-color --unified=3 <base> <head> --`) and passes it in the request's `diff` field. A diff
  over 80000 characters is refused, never cut: split it by path (`-- <path>...`) and send one
  review request per part, so that every part is reviewed. If the shipped reviewer is missing or declares any write, edit or shell tool, required review
  is blocked and reported — never replaced by self-review.
- **Fresh and independent.** Every review is a new child process and a fresh brief; no
  prior review, failed attempt or sibling result is reused. Keep required reviews fresh and
  independent even after a failed gate or fix round.
- **Parallel writes only for disjoint scopes.** Requests that can write must declare
  explicit scopes and every pair must be disjoint; the tool refuses overlapping or
  unspecified scopes before spawning. Read-only reviews and research may run together.
- **Cancellation and cleanup.** A cancelled tool call or abort kills the process group
  of every child. Stop all running children and report what exited before a handoff or
  close-out; the worker pool also accepts a handoff marker file. Children never commit;
  the parent alone integrates, ticks, commits and hands off.
