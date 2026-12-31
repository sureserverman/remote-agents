# Stage gate

`../SKILL.md` § Step 3.5 carries the gate's order and what "passed" means. This file carries the
parts that fire on a branch: the review, the demo, the two verify hooks, the ways a check can be
other than green, and what is written down afterwards.

## The code review

Whether it runs comes from `review-scope.md`. Dispatch `planning:code-reviewer` (read-only) over
the stage diff, or the whole plan diff where the scope says so. The reviewer is always a fresh
agent: the session that wrote the code grades its own work too generously.

Brief it with the diff range, the plan goal, the stage goal and the tasks. Say what you want back:
**problems in the project**, each with what someone does and what goes wrong. Critical means the
goal is not met, data is lost, or a door is open; Important means a real defect someone will meet;
everything else is a Suggestion. Say too that it returns only after its own background work has
finished or been stopped, and says which.

**Environment checklist.** When the diff reads or writes system files, runs as another user, or
talks to a peer over a protocol, add these lines; the reviewer answers each or marks it not
applicable:

- the caller's uid and groups: root, a member, a non-member, a session that lacks the group;
- each target platform;
- a file that is missing, unreadable, root-only, a symlink or a FIFO;
- an older peer on the other end of a protocol;
- a lost or partial answer.

Reviews and the demo of one gate go out together; their findings are triaged as one list and fixed
in one pass. A finding that names no way for the project to go wrong is noted in one line, whatever
severity it came with (`../SKILL.md` § Fixing).

## The demo

At the plan's last gate, at scope `standard`, a fresh agent uses the built product the way the
goal's user does, by the route they take, and reports what happened. It does not read the code or
the diff. Its brief is, word for word from the plan: the plan goal, a sub-plan's Goal in the master
register, every stage's Outcomes, and any gate check marked `(judgment)` except the ones on decisions
and architecture, which this session reads itself; then what Step 3.0 could
not check, the devices it may use, and how a user acts on this platform. Never add the transcript,
your own summary, or a test command to re-run.

For each Outcome it answers one of:

- **holds**, with what it did and saw;
- **does not hold** — Critical;
- **not shown here** — no device, account or second machine. It names what a person would need. This
  blocks nothing: the gate report carries it, and close-out asks about it once
  (`Rule unshown-outcome`). It is never replaced by reading the code.

After a fix, demo again only the Outcomes that did not hold, once.

**Skip the demo when a command already decided it**: the gate's `(goal)` check is a command that ran
green, and gate commands that ran green cover every Outcome. Say so in one line:
``demo: skipped — goal command `<cmd>` at <sha>``. A `(judgment)` check at an earlier gate goes to a
fresh reader briefed the same way.

## Platform stage-verify hook

After the stage's own checks pass, if an installed skill's description matches the project type (for
Android, `settings.gradle{,.kts}`: build, install, smoke-launch, instrumented tests), run it as the
last gate step. A failure there is a gate failure. Tell it the scope: the touched modules at an
intermediate gate, the full device suite at the final one — and that run is the plan-scope pass's
device part, not an extra one. On a master's last sub-plan it stays at stage-scope, because the
master close-out runs the full suite. No matching skill → note it; that is not a failure.

## Design-fidelity verify hook (redesign stages)

A stage that reproduces a design handoff pack runs the `applying-design-handoff` skill's fidelity
loop (capture, grade by a separate agent, iterate at most 3 times) as its last step. A verdict that
does not reach the threshold is a gate failure. The grader is a dispatch, so it runs at `standard`
when the fidelity check is marked `(judgment)`; otherwise the loop does not run and the report says
`design-fidelity: not run`. Never score your own reproduction.

## A check that is not green

- **It ran and failed**: `- [ ]`. Fix round (`gate-failure-procedure.md`).
- **It could not run here**, in whole or in part: `- [~]`, with the blocker on the box's line. Split a
  half-run check and tick only the half that ran. Stop and ask.
- **Only a person can do it**: `- [~]`, with `*(person-check: <who looks at what>)*` at the end of the
  box's own line. With that note, and only with it, the run goes on and the gate passes over it. Never
  tick it yourself. Close-out asks about it (`close-out.md`). A check you could run on this machine
  with more work is not one of these.
- **The check itself is wrong** while the project does the right thing: `../SKILL.md` § Fixing, rule 4.

## A review fix does not re-earn the full pass

After a fix, re-run the checks that failed, the tests of the code the fix touched, the originating
task's `Test:`, and the repo's cheap validators. Never the full suite and never the stage-scope
command again: the gate stands on this run plus the stage-scope result already recorded. The report
names both commits. Order the work so the expensive pass happens once, after the review's fixes.

## Decisions-conformance check

At the final gate and at close-out, read the plan's whole diff against the decisions in force. State
which IDs were checked against which parts of the diff. A stage that knowingly contradicts a
decision earlier says so when it sees it. The two legal ways out are in `../SKILL.md` § Step 3.5.

## ACTION NEEDED — the one place a report asks the user for something

Read the plan's `## Owner decisions` first: what an entry settles is acted on and cited by its
`OD-N`, never asked again (`../SKILL.md` § Stop conditions). What is left goes in **one** block,
**last** in the report, with numbered options:

```
ACTION NEEDED: <one line naming the decision>
  1. <option — what it would change>
  2. <option — what it would change>
```

A report with this block does not also say it is proceeding. Either the decision blocks the next
stage, so record it with `plan-state.py set-blocker` (`awaiting_owner_decision`), write the block and
stop; or it does not, and it goes to the `backlog`.

## If the gate passes

**Commit it and open the next stage in the same turn.** Write the handoff note, commit
`"Stage N green"`, run `../scripts/context-usage.py` in the next shell call, and on `continue` or
`unknown` issue the next stage's first tool call. No "should I continue?", no "ready to start Stage
3". Only the script's `handoff` verdict ends the turn (`session-handoff.md`).

If you name the next piece of work, the call starting it is in the same turn. Waiting for a reviewer
or a suite is not stopping: say what you are waiting for (`task-execution.md` § Waiting on background
work). To stop on purpose, use the `ACTION NEEDED:` block or a documented Stop condition, recorded
with `set-blocker`. `plan-continue-hook.md` is the backstop where a host has one.

## The handoff note's contents

```
**Stage N handoff:** <deviations, surprises, decisions — what a fresh session needs that the
Status flips don't say>
**Left over:** <what was cut, dropped, not shown or filed; "none" when nothing was>
**Decisions in force:** <the DEC IDs still binding, and any Supersedes raised in this stage>
`context: <context-usage.py's verdict line>`
```

The `context:` line is measured after the green commit, so it is appended then and rides the next one.

## The plan file is read whole

Every session that resumes a plan reads all of it, so every line in it is paid for again and again.
It gets the handoff note only, about 15 lines per gate. The gate report goes in the
`"Stage N green"` commit body, the Preflight report in the branch's first commit.
