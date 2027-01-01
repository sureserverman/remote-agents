# Session handoff — a measured stop, never an eyeball call

The executor decides when a plan continues in a fresh session, and it decides by
measurement. Without one, a mid-plan stop waits for the user to notice a full context —
measured over five executions (one owner's plans, undated), the executor proposed a handoff
zero times — and advice to reset on large plans, with nothing to measure against, is never
taken on purpose. Every executing-plans file that mentions a fresh session cites this one,
`session-handoff.md`, as the rule that decides it.

## The measurement

`../scripts/context-usage.py` reads this session's transcript
(`~/.claude/projects/<cwd-slug>/<session>.jsonl`) and reports the exact context in use — the
last main-thread turn's `input + cache_read + cache_creation` tokens, not a guess — against
the limit below, the point where Claude Code compacts, plus the context each `Stage N green`
commit in this session cost:

```
python3 <planning-plugin>/skills/executing-plans/scripts/context-usage.py \
  --plan <plan path> --next-stage <N+1> [--sub-plan-boundary]
```

**The window.** `--window N` wins. Next comes the live window: on Claude Code 2.1.288+ the
planning mod has `.claude/plan-context.json` written beside the state file at the end of each
main-loop turn, and just before a main-loop Bash call that runs this script, while the
pinned plan is in `preflight`, `task` or `gate` and not stale
(`../../../hooks/mod/context.ts`, through `context-usage.py --write-sidecar`, which never
follows a link the repo planted). Gitignore it with the state file.
The script uses it only when its `session_id` equals `CLAUDE_CODE_SESSION_ID`, its `window`
is a positive integer, and its `updated` is under 15 minutes old. Below the state root the
read refuses links and non-regular files. The `reason:` then says `window from live session`. Otherwise the model
table decides, and an unlisted model is `unknown` unless `--limit` is given or a compaction was seen. The sidecar supplies only the
window: the tokens still come from the transcript, and rules 1–4 of § The five stop rules are the
script's alone (rule 5, the dated wait, is the executor's): the band and hooks display, the script decides. The band's `context NN%` on the pinned row is a display of the
same engine figure, never a verdict.

**The limit.** Every percentage below is of `limit`: the tokens at which Claude Code compacts
this session, far under a 1M window. The verdict line prints both, and `limit_source` says
where the limit came from; the first of these that answers wins:

| `limit_source` | The limit |
|---|---|
| `flag` | `--limit N` |
| `window` | the window itself: automatic compaction is off, or the window is under 100,000 |
| `observed` | where this session's latest automatic compaction on this model ran; one that followed an idle gap does not count |
| `env`, `env-minimum` | the window in `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, less 33,000; `env-minimum` is a value below 100,000, which counts as 100,000 |
| `settings` | the window `/autocompact` or `autoCompactWindow` saved, less 33,000 |
| `auto-compact-default` | nothing set: 367,000 on a 1M model, 167,000 on a 200K one or with `CLAUDE_CODE_DISABLE_1M_CONTEXT` on |

`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` can lower the limit; the script's docstring has that rule and
what it cannot see (the `--autocompact` flag, managed settings).

**When.** Once per stage gate and once per sub-plan gate, **after** the
gate commit, **in a separate Bash call**. The turn that is running is not in the transcript
until its tool returns, so a `context-usage.py` chained onto the `Stage N green` commit does
not see that commit and reports the previous stage's cost. At a master plan's sub-plan
close-out, add `--sub-plan-boundary`.

**What it reads for per-stage cost.** A stage boundary is the turn whose Bash call runs a
real `git commit` whose *subject* is `Stage N green`. A compaction (`isCompactSummary` row)
resets the baseline, so no cost spans one. `last_stage_cost` is the most recent stage's cost.

## The five stop rules

Evaluated in this order; the script names the rule that fired and its numbers in `reason:`.

1. **Owner request** (`rule requested`): handoff when the owner's rollover request through
   the supervisor names this session. `context-usage.py` reads it at the gate, through
   `handoff-envelope.py`'s reader, and its `reason:` is `rule requested: owner asked for a
   rollover`. It wins over the first-stage exception and over an `unknown` measurement, but
   it is still evaluated only at a gate: a request that arrives mid-stage waits for the
   stage's gate commit. At the final gate there is no next task to hand off: the run goes
   on to close-out, which writes no `RESUME HERE`, and its report says the request arrived.
   **A request the owner makes in chat counts too**: at the next stage gate take the handoff
   path with this same reason, whatever `context-usage.py` answers, and do not look for a
   request file.
2. **Sub-plan boundary** (master plans, `--sub-plan-boundary`): handoff, unless the context is
   under 25% of the limit. A sub-plan boundary is the natural reset point; below 25% the fresh
   session buys too little to be worth the resume. **The floor does not apply when the next
   sub-plan runs in another repository** and a version-2 reader is advertised: pass the sub-plan
   that just closed as `--plan`, and the verdict is `handoff` at any percentage, so the work is
   listed under the project it belongs to and meets that folder's own trust. With no such reader
   the floor rules as before. Without `--plan`, or with one that cannot be resolved, the floor
   also rules and the `reason:` says the repository was not checked: read it before continuing.
   **With no sub-plan left and no closing line in the master, the verdict is `continue` at any
   percentage**, over an owner's request too: `no sub-plan left; master close-out owed`. No task is
   left to hand off, so go on to the master's own close-out (`master-plans.md` step 5).
3. **Context**: handoff above 80% of the limit, or when now plus `last_stage_cost` would
   pass 90%. Exactly 80%, or exactly 90%, continues. **The first stage of a session
   runs up to 80%** — with no `Stage N green` commit in this session there is no cost history,
   so the verdict is `continue`; above 80% of the limit it is `handoff`
   (`rule first stage ceiling`).
4. **Dead weight**: handoff when the next stage's `Scope:` / `Test:` paths are `disjoint`
   from every stage finished in this session **and** the context is above 25%. Nothing the
   session holds helps the next stage, so it pays for context it does not use. A stage with
   no `Scope:` field makes `disjoint` `unknown`, and `unknown` is never a stop. The plan is
   `--plan`, else the one the run state names, so the bare call after a gate commit checks it.
5. **Dated external wait**: a gate check that cannot run before a named future date (a
   release, a store review, a device delivery) is written `- [~]` with the date, and the run
   stops naming it: `set-blocker` with `waiting_external`, and no envelope, since `checkpoint`
   refuses a plan over such a box and a successor could do no more before that date. This
   rule's `reason:` is the dated check, quoted; paste the
   `context-usage.py` line beside it.

**Post-compaction re-grounding — not a stop.** When the session has compacted (the script's
`compactions` count rose), re-read the plan's `Status:` flips and handoff notes before the
next tool call. A compaction summary is not a source for task state.

## The bounds

Stated with the rules, not after them: every dispatch rule states its bound in the same
breath, because a rule without one gets over-corrected into its inverse. A stop
rule has the same failure shape, so the same discipline applies here.

- **`unknown` never stops.** A missing transcript, an unlisted model with no `--limit` and no compaction seen, a stage without
  `Scope:` — the script says `unknown`, the gate report says so, and execution continues.
  The one exception is the owner's request (rule 1): a missing measurement does not cancel it.
- **No rule applies before a gate.** A handoff happens at a stage or sub-plan gate, after its
  commit — never mid-stage and never mid-task.
- **A stop without the script's `reason:` line is not a legal stop**, but for a request in chat (rule 1). "Context feels large"
  is the eyeball call this rule replaces. The Stop hook (`plan-continue-hook.md`) nudges
  through a `RESUME HERE` block that lacks a `reason:` line.

## After a compaction

A compaction drops the calls and the skill section the run was working from. The run card
puts them back: the plan, the stage and task, the calls that phase uses with this run's
values in them, and the section of `../SKILL.md` to read before the next step. On a host whose
build registers the hook the card arrives by itself; on any host this prints it:

```
python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py
```

- **Claude Code:** the card arrives by itself. Its build registers `hooks/run-card.sh` on
  `SessionStart` with the matcher `compact`, which runs after an automatic and a manual
  compaction. The hook looks through the worktrees of the repo the session is in for the run
  the session drives, else for a run in its own folder. For a run in another repo, run
  `run-card.py --root <repo root>`.

After a sub-plan's `finish` it says what its master is still owed. It prints nothing when no run is in flight and none is owed that, when the run's state has not moved for 12 hours,
which reads as abandoned, or when the state file predates run ownership.

## On `continue`

Paste the verdict line verbatim into the handoff note as its `context:` line, and issue the
next stage's first tool call in the same turn (`stage-gate.md` § If the gate passes). The
gate report is already committed by then — the script runs after that commit — so the line
goes in the plan, not the report, and rides the next commit that carries the plan (a
plan outside the repo rides none).

## On `handoff`

`<repo root>` below is the git top level (`git rev-parse --show-toplevel`) — the one
handoff root (`../../../references/handoff-protocol.md`): where every envelope is written and where `context-usage.py` reads
the owner's request. A supervisor must resolve its project directory to the same root.

0. Mint the handoff id once, before the handoff commit, and keep it for steps 1, 3 and 4:

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py new-id --root <repo root>
   ```

   (`../scripts/handoff-envelope.py`; it prints `h-` and 20 hex characters.)
1. First, stop every background shell, monitor and agent this run started,
   whether or not its result was used, by the id each launch result and completion
   notification carried (`TaskStop`). The notes' `running:` line then reads
   `running: none`. Work that still has to finish is a reason not to hand off yet, never a
   reason to leave it running: a leftover holds the session open at its `/exit`, and the
   supervisor's stop of the predecessor never answers that question.

   Then run `checkpoint`, which writes the `RESUME HERE` block; never write it by hand:

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py checkpoint \
     --root <repo root> --handoff-id <id> --plan <absolute plan path> \
     --next 'Task <N.M>' --title '<title>' --reason "<the verdict line's text after reason:>" \
     --notes - <<'NOTES'
   <the notes>
   NOTES
   ```

   It appends the block as the plan's last, one field per line (`handoff_id:`, `reason:`,
   `cwd:`, `branch:`, `plan:`, `next:`), turns every older block heading into
   `**Earlier RESUME HERE (`, and reads the result back as the successor will before it
   writes: a successor's `handoff-envelope.py verify` reads the plan's last block and checks
   its `handoff_id:`, `cwd:` and `branch:` against the handoff. The notes are the
   stage handoff note's `**Left over:**` line, the `running:` line above, and `**Decisions in force:** <IDs>`; a notes line that is a heading, a fence or one
   of the six fields is refused (exit 2, as is an unreadable notes file or a `--reason` of
   more than one line). At a sub-plan boundary in this same root, the block goes in the next
   sub-plan: the plan the held run is on (`close-out.md` § Last step, every close-out). Run
   on the closing sub-plan, `checkpoint` refuses `locator-mismatch`, since `--next` names no
   open task there; on the master it refuses `plan-metadata`. Given `--sub-plan-boundary
   --current-subplan <N>`, either refusal is `state-ownership` instead, and stderr names the
   plan the block belongs in. In another root the block goes in the closing sub-plan, written
   with those boundary flags (§ Version-2 publication and adoption). Exit 3 prints the code
   the successor would refuse with: fix what it names and run it again. Exit 1 means the plan
   file could not be rewritten; stderr says why.
2. Commit it as its own `"Stage N handoff"` commit, whose body carries the same `reason:`
   line — the gate commit is already made, since the script runs after it. When the plan
   lives outside the repo, `checkpoint` writes the block at the plan's absolute path; make the
   same commit empty (`--allow-empty`), so the repo records why the run stopped.
3. Run `plan-state.py set-blocker` with disposition handoff, the
   prevented next operation, original measurement evidence, fresh-session dependency,
   remaining work, the script's verbatim reason and the minted `handoff_id`. The writer projects
   `phase: "handoff"`. Keep the handoff id in the
   RESUME HERE block and v1 envelope from step 0; that envelope protocol is unchanged.
   Unowned legacy display files retain phase/reason/handoff_id (`progress-state-file.md`).
4. Tell a supervisor the handoff is ready:

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py ready \
     --root <repo root> --handoff-id <id> --plan <absolute plan path>
   ```

   It prints the envelope's path when it published one. Without a session id to publish under
   (no `PLANNING_SUPERVISOR_ID_CMD`, or a command that gives no valid id; `../../../references/handoff-protocol.md`) it writes nothing, prints
   `unsupervised` and exits 0: the id still rides the block and the state file, and the
   manual resume (**Resuming**, below) works as it does without a supervisor. A command that is set but gives no id also
   prints one line on stderr naming why (`PLANNING_SUPERVISOR_ID_CMD is set but gave no
   session id: <reason>`): the supervisor setup is broken and will not act on this
   handoff. The command runs with `PLANNING_HANDOFF_ROOT` set in its environment to the
   resolved `--root`, where the envelope is written or the request read; a supervisor may
   record it as where this session's envelopes appear, one that ignores it loses nothing,
   and a command that takes no arguments still works. That line, a printed code
   (exit 3) and `refused: …` (exit 1) each go into step 5's second line.
5. End the turn with the reason and one closing line, chosen by what `ready` printed:
   - it printed a path: `Handoff <id> is published: <the path ready printed>.`
   - anything else: `Handoff <id> is not published: <what ready printed>. To go on, type in
     a fresh session: execute the plan <absolute plan path>`

   Say nothing about whether another session has started or will: this one cannot see it.
   The line is not an `ACTION NEEDED:` block — nothing is being decided.

**From step 3 on, the session owns nothing.** Its only remaining actions are step 4's
envelope and step 5's last line. It starts no task or gate, flips no `Status:`, and edits no
decision. The
plan now belongs to whoever resumes it; a supervisor may start that session as soon as the
`ready` envelope lands, and two concurrent sessions writing one plan would race.

**Resuming.** The new session reads the plan in full, finds the last `RESUME HERE` block, and
starts at the task it names; the Research Summary, `Status:` flips and handoff notes carry
everything else. In the root that holds the run, `init` refuses while it is held and prints the
`set-blocker` call that resumes it: run that one, not `finish`. A block too thin to resume from is the bug to fix. Close-out writes no
`RESUME HERE` — there is no next task.

## Adopting a handoff (`--adopt-handoff <id>`)

A supervisor starts the next session by typing
`/planning:executing-plans --adopt-handoff <id>` into it. That session proves it resumed the
handoff it was sent **before it runs anything**: no task and no `Status:` flip until step
5's `accept` lands. Its one state write before that is step 5's resume, which `accept`
requires.

**Any exit other than the ones each step names** — 2 for a malformed id, 1 for a refused
write, a missing interpreter — ends the turn with one `ACTION NEEDED:` line naming the
command and its exit, and runs no task. Before step 5 it writes no state file.

1. **Find the plan.**

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py plan \
     --root <repo root> --handoff-id <id>
   ```

   It prints the plan the `ready` envelope names. If it prints `resume-held`, there is
   no envelope and this root's held run names the id: the lines after it are the block's fields, and
   step 2's checks have passed. Take the plan from the `plan:` line and go on at step 3.
   On exit 3 it prints a code (`no-ready` or another): run
   `fail --root <repo root> --handoff-id <id> --code <printed code>` (no `--plan`: none is
   proven) and end the turn as step 2 does.
2. **Verify.**

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py verify \
     --root <repo root> --handoff-id <id> --plan <plan>
   ```

   Exit 0 means the `ready` envelope is there, and the plan's last `RESUME HERE` block names
   this id, this repo root and the branch checked out. On exit 3, record the printed code:

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py fail \
     --root <repo root> --handoff-id <id> --code <printed code> --plan <plan>
   ```

   Then end the turn with one `ACTION NEEDED:` line naming the code. Write no state file and
   run no task: a session that cannot prove which handoff it holds must not touch the plan.
3. **Run Phase 1 in full**: the Research Summary, the `Status:` flips, `## Decisions in
   force`, and the last `RESUME HERE` block. A concern Phase 1 raises about the plan does not
   fail the adoption — the handoff is already proven yours: run step 5's `accept`, then
   surface the concern as Phase 1 step 4 does, before Preflight.
4. **Re-ground the task that block names** — read its fields and the files in its `Scope:`
   as they stand now, not as the block remembers them.
5. **Own, then accept.** Resume the run through the owned state API, with
   dependency-resolution evidence. In the source's own root the held run is still
   `handoff`: resume it with `plan-state.py set-blocker` and disposition `working` before
   `accept`. A version-2 `accept` refuses a run still held as `run-not-runnable`; a
   version-1 `accept` does not read the run, so this order is yours to keep. In another root, `init` the run
   for that plan and task (or migrate an evidenced legacy run). Then accept:

   ```
   python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py accept \
     --root <repo root> --handoff-id <id> --plan <plan>
   ```

   On exit 0, continue normal Preflight. The
   supervisor stops the predecessor only after this envelope lands. `accept` and `fail` are
   one-shot per id. Exit 1 prints `refused: could not write <name> under <dir>: <reason>`,
   and the reason says which of three it is: **an outcome for this id already exists**
   (another session accepted or failed it; this one owns nothing; only this reason adds
   the line `(this handoff was already accepted or failed)`); **a claim for this id cannot
   be read** (empty, partial, foreign or garbage, so no outcome can be published from it;
   the refusal adds a `run: … release-claim` line; that command is the owner's to run,
   never the executor's, and it removes nothing when an outcome exists or the claim holds
   one); or **an OS error**
   with its errno and path (a sandbox or a read-only folder). Each is `ACTION NEEDED:`:
   put the resumed run back on hold first (`plan-state.py set-blocker`,
   `awaiting_owner_decision`) and run no task.

The manual path (**Resuming**, above) needs none of this: a session the user points at the
plan runs no `verify` and writes no envelope.


## Destination-aware contract

At a cross-repository boundary use the explicit execution metadata and version-2
selection rules in `../../../references/handoff-protocol.md`. Before publication,
resolve the next executable entry; its plan storage directory is not its execution
root. Freeze source channel, destination root/branch, absolute resume plan, task
locator and master linkage. Pending master gates and blocked or cancelled execution
cannot be bypassed. A missing v2 advertisement requires manual continuation.
The adopter receives `--handoff-root <source root>` with `--adopt-handoff <id>`;
it stays in the destination cwd, verifies against the frozen source envelope and
obtains destination-owned state through the normal state API, never by copying the
predecessor's authorization or pointer. A finished sub-plan is not a finished master.
The version-2 protocol section governs this path; the v1 sequence above remains
for legacy same-root handoffs. Implementation is qualified through the destination
and existing envelope suites before either built supported host advertises this path.


## Version-2 publication and adoption

This sequence governs negotiated v2 handoffs and replaces the v1 command sequence
above for that path. It does not enable supervisor support on a host lacking a port.

Before relinquishing source ownership, select the next executable work with
`handoff_destination.resolve_destination`, passing the current plan/root, exact next
`Task N.M` and `boundary=True` at a sub-plan boundary. When the current plan is the
master, supply `current_subplan=N` for its completed current entry. An ambiguous
choice needs the owner's explicit selection. Preserve parent master linkage and
re-read its owner constraints. No inference from a records directory is permitted.

Write the source plan's block with `checkpoint`, passing the `--next` and boundary flags
`ready` will get:

```text
python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py checkpoint --root SOURCE --handoff-id ID --plan SOURCE_PLAN --next 'Task N.M' --reason TEXT --notes FILE --sub-plan-boundary --current-subplan N
```

It resolves the destination exactly as `ready` does, so the id, root, branch, plan and
next locator agree with it; paths may contain spaces. Keep the measured handoff commit and source
`plan-state.py set-blocker` sequence, then publish from the original source cwd:

```text
python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py ready --root SOURCE --handoff-id ID --plan SOURCE_PLAN --next 'Task N.M' --sub-plan-boundary --current-subplan N
```

Omit boundary flags within a sub-plan. SOURCE_PLAN is the plan the held run is on: at a
sub-plan boundary into another root, the closing sub-plan (`close-out.md` § Last step). In
another root the block goes in the closing sub-plan. `--current-subplan` is mandatory only
when SOURCE_PLAN is the master; optional `--subplan N` selects among executable entries.
**When the next sub-plan runs in this same root, SOURCE_PLAN is that next sub-plan.**
Finish the closed run, then init and hold one on the next sub-plan
(`close-out.md` § Last step, every close-out). At a sub-plan boundary in this same root, the
block goes in the next sub-plan: run `checkpoint` on it and omit the boundary flags. The successor resumes that one run, and `accept` needs it on the destination
plan. So `ready` refuses `state-ownership` when the held run is on another plan than
the next work in the same root.
The writer resolves the original predecessor identity before freezing the ready
record. Its source state must already have disposition `handoff` with this exact
id. Retrying the same id returns identical bytes or refuses stale metadata.
Without advertised v2, a change of root or resume-plan artifact reports
`manual-continuation`; no automatic fallback is published. A legacy invocation
without `--next` also refuses a checkpoint known to name another root.

The successor starts in DESTINATION. Its invocation carries
`--adopt-handoff ID --handoff-root SOURCE`. For each helper command pass
`--root DESTINATION --handoff-root SOURCE`:

1. `plan --handoff-id ID` reads the frozen resume-plan path from the source channel.
2. `verify --handoff-id ID --plan PLAN` checks the actual destination cwd/branch,
   source checkpoint, id, parent linkage, resolved metadata and locator. A refusal
   is reported with `fail` to the same source channel and ends adoption. A frozen
   branch with no local ref in DESTINATION yet passes here when DESTINATION is another
   root than SOURCE; create it now
   (`git switch -c BRANCH`), before step 3, so the run is owned on it.
3. Read the plan/master and the actual owner's authorized scope. Run `plan-state.py
   show --repo DESTINATION`; initialize with the normal `init` interface when idle,
   supplying that actual owner source/scope, PLAN and task N.M. Resume an evidenced
   matching owned run through its state API, including blocker-resolution evidence.
   A different active run, wrong branch, cancelled run or damaged state is a hold;
   never delete a snapshot/pointer to make it idle. An envelope grants no authority.
4. `accept --handoff-id ID --plan PLAN` verifies again and requires destination-owned
   runnable state for that exact PLAN and task N.M, owned on the frozen branch, before
   claiming the source id.
   It records a new managed-session identity and the frozen predecessor identity.
   Ownership failure instead records `fail --code state-ownership` and ends the turn.

Source snapshots, authorization digests, receipts and pointers are never copied.
Only the correlated acceptance permits the supervisor to stop the predecessor;
a failure or missing outcome keeps it. `fail` must run in the frozen destination
cwd under a distinct successor identity, even when ownership initialization failed.
All arguments are structured paths/values,
not shell fragments. Every nonzero adoption exit means hold and no task execution.


## A request at the final workflow boundary

When there is no next task, finish normal close-out instead of writing a ready
handoff. After the owned run is terminal, use `close-out.md`'s `finished` command
for a pending v2 request. Whole-master completion requires every sub-plan and its
integration gate plus the master's own close-out; a completed sub-plan alone is
insufficient. Legacy v1 requests keep their existing behavior. A refusal preserves
the predecessor and pending request for a visible hold; never invent a successor
or report cancelled/failed work as completed.
