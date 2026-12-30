# Dispatch — running a plan's `Dispatch: YES` tasks

For the tasks `stage-execution.md` § Step 3.2 chose to hand to an agent. `stack-routing.md` says which agent
and stack skill each one gets.

## Before dispatching

- The task says `Dispatch: YES` (older plans: `Parallel:`), and everything in its `Depends on` is
  green and committed.
- No two tasks sent together change the same file, or the same shared thing: a schema migration, a CI
  section, a feature flag. On overlap, send the one with more `Blocks` and run the other after it.
- The stage gate has not run yet.

Then dispatch without asking, every ready task together before waiting on any of them.

## Brief each agent

A sub-agent sees only its prompt. Build one per task from this template:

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

## Stack skill — invoke first (omit if the routing table names none)
<The installed stack skill, by name — load it before editing.>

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
- On Antigravity, leave changes uncommitted in the shared worktree and report the files you changed; the parent alone integrates, ticks, commits and hands off

## Return
- STATUS: GREEN | ESCALATE
- If GREEN: changed files, how the test failed first, test output summary, bugs seen elsewhere
- If ESCALATE: last error, diagnosis, what was tried, what you need
- Return only after your own background work has finished or been stopped, and say which
```

A constraint that is not in the prompt is one the agent cannot honor. A security-sourced decision
never brings its report body into a prompt.

## Collect

For each GREEN task: check the commit exists and read the diff, run the task's test in this session,
flip its Status, and see what its `Blocks` list opens. An agent that did the work but could not
commit it: this session runs the test and commits.

For each ESCALATE task: hold its dependents, treat the diagnosis as evidence and not as a fix, and
bring the user the last error, your reading of it and the option you recommend.

After a round, run the round's own tests together in one invocation. Not the full suite: the stage
gate runs the stage-scope command once. Then back to `stage-execution.md` § Step 3.4.

## On Antigravity

- **Dispatch with `invoke_subagent`.** Give the role's bare installed name (the plugin's
  `agents/*.md` roles: `code-reviewer`, `architecture-researcher`,
  `design-handoff-reproducer`, `goal-evaluator`, `general-worker`) and a clean brief built
  by `python3 <planning-plugin>/scripts/dispatch.py brief --role <role> --task ...`; the
  brief carries only the task, frozen fields and any parent-prepared read-only diff, never
  the parent transcript or a canary. A fresh worker with no plugin role uses
  `general-worker`. Capture each child's id; the child returns with `send_message` or its
  final reply.
- **Reviewer isolation.** `code-reviewer` declares only `read_file` and `send_message`:
  it cannot write, edit or run a command, so it cannot change the target tree or execute
  project code. The parent prepares the diff read-only with
  `python3 <planning-plugin>/scripts/dispatch.py diff --repo <repo> --base <base> --head
  <head>` and puts it in the brief. A diff over 60000 bytes is refused, never cut: add
  `--path <path>` (repeatable) and send one review per part, so that every part is
  reviewed. Before dispatch run
  `python3 <planning-plugin>/scripts/dispatch.py check-review` and copy the
  `Plugin folder:` line it prints into the review prompt: the reviewer cannot search for
  its checklists. If it exits non-zero the shipped reviewer or its checklist file is
  missing, or the reviewer has a write/command tool, so the required review is
  blocked and reported — never replaced by self-review.
- **Fresh and independent.** Each required review gets a new `invoke_subagent` call with
  no prior review history, including after a failed gate or a fix round.
- **Parallel writes only for disjoint scopes.** Check with
  `python3 <planning-plugin>/scripts/dispatch.py scopes <scope>...`; on overlap run the
  task with more `Blocks` first. The parent alone integrates, ticks, commits and hands off;
  workers leave their slice's edits uncommitted and report the changed files and test result.
- **Brief fields.** `dispatch.py brief` accepts `--role`, `--task`, `--diff`,
  `--scopes` and `--parent-json`; for `stage_goal`, `decisions`, `files` and
  `stack_skill`, import `make_brief` in a short parent command (or pass the JSON fields
  through a small script) so the frozen plan context reaches the worker. A task over
  20000 characters, or a `stage_goal` or `decisions` over 4000, is refused, never cut.
- **Cancellation and cleanup.** Stop live children with `manage_subagents` using their
  captured ids (or `scripts/dispatch.py`'s `WorkerPool` for local bounded runs); stop every
  child started before a handoff or close-out and report what exited.
