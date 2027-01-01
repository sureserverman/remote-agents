# Session continuation

Draft contracts captured from the implemented source. Human review is still required before
they become canonical. These describe requested launch configuration; native effective-policy
qualification remains an independent final gate.

## WF-CONT-001 — Default and one-session override

- **Entry:** Telegram Settings tab or `/settings` → Launch permissions → the agent → `SettingsScreens._settings_permissions_reply` and
  the agent choice in `adapters/telegram/launch_resume.py`; terminal Settings →
  `SettingsScreen.choose_permissions`. The terminal has no override (DEC-212).
- **Preconditions:** A descriptor declares the provider's permission capability; the persisted
  setting can be read. The four values are `approve_for_me`, `ask`, `full_access` and
  `provider_default`.
- **Steps:**
  1. Read the agent's default on open, refresh or return. An absent key means `approve_for_me` for
     Codex and `provider_default` for any other agent.
  2. Settings presents one row per agent, and that agent's choices. A choice it has no equivalent
     for is not drawn, and the row names it. Saving uses
     `PermissionSettings.set` → `ConfigPermissionSetting` → the atomic config writer,
     serialized with cooperating writers; re-read the result. A refused save reports failure.
  3. A launch on the bot offers an optional picker without a new required confirmation step. A
     launch on the terminal takes the default as it is when the launch starts. A project's
     history offers none: a resume takes the current default (WF-CONT-002).
     Cancel leaves the flow unchanged; an explicit choice overrides only the next new process
     of the agent it was picked for, and never reaches another agent. Each agent keeps its own pick.
  4. Keep a Telegram override in opaque durable callback state. Re-check provider capability
     before acting; stale/unavailable choices receive a named refusal. A claimed mutation cannot
     launch twice on redelivery.
  5. `SessionService` resolves the choice, then saves the session, its launch snapshot and a
     pending `session_permission_state` row in one SQLite transaction before starting a pane
     for every agent that declares live changes (Codex, OpenCode, Claude, Grok). Antigravity
     declares none, so no state row is written for it: nothing would confirm it. For Claude,
     Grok and Antigravity the builder adds the arguments their vertical declares
     (`LaunchPermissions`). For OpenCode the rules are set on its server and read back before
     the pane opens (`ServerPermissions`); a mismatch holds the launch. For Codex it adds
     none: any Codex config override runs the TUI on an embedded app server, off the shared
     daemon and out of Remote Control's reach. The `serve` pass (`PermissionApplyPass`) then
     applies the preset through the agent's live applier (or `thread/settings/update` on the
     daemon for Codex once the thread is bound); `provider_default` sends nothing. For Codex
     the pass addresses the conversation the pane itself said it shows (DEC-207): once the pane has
     proven a `/new` or `/resume` conversation, that one is given the preset once, even when the row
     already says applied for the old thread; until then nothing is set and automatic work waits.
  6. A fresh launch also takes the stored default model and effort (WF-CTRL-004): launch agents
     get their model and effort words after the permission words; Codex and OpenCode are told
     after launch once; `the agent's own` adds nothing.
- **Postconditions:** A new managed process of an agent with presets has one inspectable requested preset.
  Its default is unchanged by an override. Failed validation starts no pane; failed saves are
  visible. Existing sessions retain their launch metadata. Automatic work (rollover template,
  schedule prompt, restart nudge) waits for the apply; a failed apply holds it and both
  surfaces say so once.
- **Side effects:** Settings updates only remote-agents' config. A start writes session,
  idempotency and permission records, then creates its owned terminal pane.
- **Invariants:** Full access is a deliberate named choice. No raw launch arguments,
  model/provider change, installed-profile edit or hook-trust change comes from this control.
  Session inspection reports the stored launch request, not unobserved native in-pane edits, except
  that the Codex pass follows the pane to the conversation it has proven (DEC-207).
- **Last verified:** 2026-12-28 on branch `backlog-sweep` (backlog-sweep Sub-plan 4, Task 5.3):
  the four live agents keep their pending state row at launch while Antigravity has none, by
  `tests/architecture/test_live_permissions_are_declared.py`,
  `tests/unit/application/test_permission_presets.py` and
  `tests/integration/test_composition_lifecycle.py`. Before that: 2026-12-27 (Sub-plan 3,
  Task 1.4): the Codex pass follows the pane to another conversation, by
  `tests/unit/application/test_permission_apply.py` and
  `docs/acceptance-codex-present-conversation.md`. Before that: 2026-10-27 against commit
  `9e86563a`; 163 task tests passed, and disabling override forwarding produced four expected
  failures. Native qualification is not claimed.

## WF-CONT-002 — Continuation inherits its source preset

- **Entry:** `SessionService.resume`, `InterruptedResumePass` and `RolloverPass`, through
  `application/permission_presets.py::SessionPermissions.resolve`.
- **Preconditions:** The source session or provider conversation is attributable to the same
  provider. The normal runtime includes `serve`, which owns reconciliation and restart work.
- **Steps:**
  1. For a new process, resolve explicit override → inherited session's last confirmed mode
     (`session_permission_state.applied`, which a live change may have moved and a failed or
     undone one leaves; when none was ever confirmed, the stricter of its launch snapshot and
     its request) → current persisted default. A pick still in flight is never inherited. A resume with no pick
     takes the current default; the conversation's earlier preset is no longer consulted. An
     inherited legacy row without metadata uses the current default rather than inventing an
     earlier choice.
  2. A default changed later cannot rewrite a session's launch snapshot. The old
     conversation association column stays in place, unread; no migration drops it.
  3. Persist the successor session and its preset atomically before its pane is created.
     Restart and rollover pass the predecessor identity explicitly; they use the same resolver.
     A resume takes no model or effort default: the conversation keeps its own model and
     effort. A rollover successor starts on the current default model and effort (WF-CTRL-004).
  4. Reuse an already running conversation only after verifying a live or preserved pane
     with matching project and profile ownership. Unavailable or unreadable pane evidence
     produces a visible hold with the existing record and preset preserved. A replayed
     command cannot create an unrecorded second launch.
  5. If an operation is interrupted, durable launch state remains available to the runtime's
     recovery path. A dead owned pane is preserved by reconciliation; uncertainty is a visible
     hold/refusal rather than permission inference or a blind second launch.
- **Postconditions:** The next managed process retains its chosen source preset, unless the
  owner explicitly overrides it. Inspection distinguishes unknown legacy metadata. A failed
  continuation preserves existing session data.
- **Side effects:** Additive SQLite permission records (launch snapshot and apply state);
  the existing restart/rollover lifecycle creates or adopts at most one successor.
- **Invariants:** Native permission edits are not inferred. Provider-default adds no policy
  switches. No model/provider or normal profile is selected by continuation.
- **Last verified:** 2026-10-27 against commit `9e86563a`; Stage 1's 74 launch-integration
  checks and independent real CLI/TUI recovery demo passed on its source tree. The TUI-only
  incomplete-fixture failure is retained; the complete offline runtime exposed preserved state.
  Native effective policy remains for the final combined gate.

## WF-CONT-003 — Select and adopt a frozen destination

- **Entry:** `RolloverPass.run_once`, composed by `build_rollover_pass`; an owner's
  **Rollover now** request or a supported writer's ready envelope.
- **Preconditions:** A running managed Claude, Codex, OpenCode, Pi or Antigravity predecessor,
  or a `cursor-agent` one whose pane was read to run Grok Build, an enabled rollover setting,
  and a supported `planning-handoff` envelope, whose writer is built from `planning/` in this
  repo. Which program rolls over is the program's own
  declaration (its adopt command), keyed as the pane's controls are: the records
  `docs/acceptance-pi-plan-rollover.md` and `docs/acceptance-agy-plan-rollover.md` both say
  `Verdict: adopts`, and all six declare the command their successor is typed; a
  `cursor-agent` session whose program was never read is unverified and is never rolled over
  or typed into -- an owner's request on one fails `not-rollable`, naming it. A Codex writer needs an exact
  independently recorded conversation binding; folder/time guesses, hook marks alone,
  reported roots and a shared daemon's inherited starter identity cannot establish it.
  Fresh unbound Codex conversations refuse attribution, including their first cross-repo call.
- **Steps:**
  1. Read v1 or negotiated v2. For v2, validate source identity and explicit destination
     root, branch, plan and task locator. External records directories do not select the
     execution project. Resolve one registered project or its recorded worktree, else a
     git worktree its repository's own `worktree list` names (a plan's worktree that no
     session made); a `.git` file alone never makes a folder a worktree. A v1
     root that one registered project owns this way (its root, a recorded worktree or
     a listed git worktree) is that project's, also when the predecessor belongs to
     another; a root several projects own stays the predecessor's when it is one of
     them, else refuses `ambiguous-destination`; any other v1 root stays the
     predecessor's project.
  2. Freeze source/destination roots and project identities, target branch/plan/locator
     and inherited preset before launch. Keep that request channel and target on retry;
     later registry edits or writer reports cannot redirect the transaction.
  3. Revalidate the frozen target. Removed, changed, unregistered or ambiguous roots and
     branch mismatches receive named refusals while the predecessor remains intact.
     In another root than the source's, a frozen branch with no local ref there yet
     passes when git could create it (a valid name colliding with no `a`/`a/b` ref):
     the successor creates it before it initializes its run, and the frozen branch is
     kept. An existing other branch, a detached HEAD and an absent branch in the
     source's own root still refuse `branch-mismatch`. Revalidation stops once the
     successor's `accepted` is read: from then on the destination is its own, and it
     may switch to a new branch at once.
     A legacy transaction whose ownership cannot be uniquely reconstructed holds.
  4. Persist launch intent, session, folder and permission metadata before starting one
     successor. A successor whose folder is its project's own registered root starts as a
     regular session and binds no outside folder, also when it reuses a predecessor's
     folder or resumes there: another project's sessions may have bound that root, and
     a folder two projects share is neither offered, resumed nor accepted by Fresh. A
     launch or resume refused before any pane leaves no folder binding. A launch whose result was not recorded holds
     as `successor-unknown`; recovery never creates another pane to guess what happened.
  5. Wait on the destination's folder-trust dialog. Send the adoption command declared for
     the program the successor's pane was read to run -- none to one not read as a program
     that declares one -- only after trust and idle checks, with the explicit source-root
     locator. Grok's is Claude Code's spelling, pasted, which opens no command menu. Acceptance
     must match the frozen ready digest and destination-owned state.
     No wait of a rollover runs out behind a usage limit (DEC-172, DEC-223). While the
     account's limit is spent, or the session waited on has an undecided limit stop, the
     rollover holds, noted once with the reset ("waits for the usage limit" when nobody
     knows it) and shown on the session row. Every wait then counts from the end of the hold.
     A hold with a reset ends early only when the limit-lift pass decided the session's stop.
     One with no reset ends when newer activity replaces the stop, and after 5 hours at most:
     nothing says when such a limit lifts, so the rollover goes on and the agent's answer tells.
     A step holds once for such a stop, also for one that comes after a dated hold of that step
     has ended, and again only after its message was typed again.
     Where a sooner reset was noted after a later one that still stands, the later one is noted
     again: the row names the limit that still holds, and the wait counts from it.
     A session stopped while it writes its handoff or note is not typed the request again: the
     limit resume's "carry on" restarts it. With "resume after a limit" off, or for an agent
     whose limit stops are not read, the owner does, or the request ends unanswered.
     A successor that answered the adoption command with a limit has the command typed again
     once per hold, a minute after the reset, whatever the "resume after a limit" switch says:
     only while neither session works, never over a draft or into a dialog, and never by a
     process that finds the typing begun by another. Such an unfinished typing is given up as
     unconfirmed before any new hold is noted, and a typing that may have landed is the step's
     last, whatever holds come after it. Its adoption wait counts from that
     typing. It gets no "carry on" meanwhile, and the predecessor gets none from the moment its
     handoff is taken.
     Every idle check of the predecessor reads the screen first; when it reads busy, the
     predecessor's own Stop hook decides: a `completed` it reported at or after its own
     `ready` (the envelope's own time, from the root that speaks for it) makes it idle,
     unless the composer holds a typed draft or a turn marker started after that end (a
     newer prompt). A dialog or a screen nothing recognises is never idle. Only a hook that
     names its session exactly counts -- not Codex's, filed by folder and time, where a
     subagent's `completed` lands under its parent -- and a note rollover, which has no
     `ready`, is read by its screen. A turn the agent starts by itself leaves no marker, so
     a predecessor that handed off and then began one is stopped: what is left running after
     `ready` is a leftover.
  6. A same-root stage successor resumes that run at the actual target task and proves its
     latest saved handoff receipt. A different root keeps independent owned state; never
     copy or reinitialize the predecessor's run to establish destination ownership.
  7. Stop the predecessor gracefully only after acceptance and another idle check, read
     as in step 5; the Stop hook's end rides the stop, so the stop's own look under its
     key lock judges by the same rule. When `/exit` then asks what to do with background
     work still running (Claude's "Background work is running"), this stop answers "Exit and
     stop tasks", once, under the key lock, onto that exact question with the cursor on that
     answer: work left running past `ready` is a leftover. A note rollover's stop, and every
     owner's Stop or Fresh, leaves the question to the owner. A Grok predecessor is stopped
     by its curated `Ctrl+D Ctrl+D`, the first only onto a composer its screen reads idle
     and the second only onto the quit notice the first drew; its Stop hook is not read there.
     Restart after accepted-state persistence completes that ordering without relaunching.
  An owner's Stop or Force stop on the predecessor, on either surface, first ends an open
  rollover that has not started a successor (requested, or `ready` read) as cancelled, its
  cause "owner stopped the session", and both surfaces say so beside the stop's own result;
  Fresh does the same ("owner pressed Fresh") before it launches or finds its replacement and
  again before it closes the original. From a starting successor on, the pass owns the
  rollover and the cause is only noted: it completes over the stopped predecessor, or, while
  its successor still waits on folder trust, fails `predecessor-gone` naming the owner.
  A failed rollover whose handoff no session answered keeps its `ready` (history "handoff
  kept for a retry"), and a re-published copy of it is left alone. Both surfaces then offer
  **Retry rollover** (switch on, session running, nothing open): the press moves that same
  row back to handoff-ready ("owner retried"), and the pass launches one fresh successor for
  the same handoff id under the launch key `rollover:<id>:retry-<n>`. A failure after which a
  session nobody recorded may run (`launch-failed`, `successor-unknown`) keeps nothing. A
  handoff any session answered, even after the failure, is spent ("handoff spent: <code>"),
  offers no retry, and its envelopes go; a retry pressed before the pass read that answer fails
  before its launch (`successor-unknown`). An earlier attempt's successor is never stopped by a
  retry. A later `ready` of a running predecessor that failure holds waits instead of expiring
  ("a later handoff waits: <id>"), replacing the failed one's; Rollover now starts it at once.
  Rollover now otherwise takes only a `ready` written after it asked: it never runs a kept
  handoff (that is Retry rollover) or an older leftover.
- **Postconditions:** At most one successor belongs to the selected destination project,
  folder and inherited preset. Both session surfaces retain source-to-destination lineage
  and a meaningful hold/failure reason. An unsuccessful adoption preserves the predecessor.
- **Side effects:** Additive routing/session metadata, one owned pane, bounded handoff
  files and accepted-before-stop lifecycle events.
- **Invariants:** No prose-based destination guessing, raw launch arguments, daemon-starter
  fallback, force stop or automatic trust approval. Uncertainty never authorizes a second launch;
  only the owner's Retry rollover relaunches a handoff, and only one no session answered.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 7, Tasks 1.1 to 1.3),
  for the unfinished typing, the hold noted again and the stop with no reset after a dated hold:
  `tests/unit/application/test_rollover_pass.py` and
  `tests/integration/test_rollover_across_a_limit.py`. None of the three was seen live. Was:
  2026-12-30 on branch `rollover-limit`, for the hold behind a usage limit and
  the second typing: `tests/integration/test_rollover_across_a_limit.py`, the replay of the
  2026-12-29 incident in `tests/integration/test_rollover_incidents.py`, and a real tmux pane
  with a stand-in agent in `tests/live/test_rollover_across_a_limit_live.py`. Was: 2026-12-29 on branch `backlog-sweep` (Sub-plan 7, Tasks 1.1, 1.2 and 3.1):
  Pi and Antigravity added to the rollable set; their records
  `docs/acceptance-pi-plan-rollover.md` and `docs/acceptance-agy-plan-rollover.md` both say
  `Verdict: adopts`, their adoption commands are pinned by
  `tests/provider_contract/test_adopt_template_contracts.py` and the live
  `tests/live/test_rollover_live.py -k pi` passed on Pi 1.12.0 with staged-planning 6.1.0.
  Before that, 2026-12-20 on branch `backlog-sweep` (Sub-plan 3
  `2026-12-18-backlog-sweep-sub-03-grok-plan.md`, Tasks 3.2 to 3.4): the Grok predecessor and
  successor, the per-program adoption command and the unverified refusal, by
  `tests/unit/application/test_rollover_pass.py`, `tests/contract/test_session_actions_parity.py`,
  `tests/e2e/test_terminal_rollover.py -k grok` and the live
  `tests/live/test_rollover_live.py -k grok` on Grok Build 2.0.25. Before that, 2026-12-20
  against RA `fbae7032` (branch `rollover-root-causes`, Sub-plan 5
  `2026-12-19-rollover-root-causes-sub-05-opencode-rollover-plan.md`): the OpenCode
  predecessor and its plain-text adoption command (DEC-176), by
  `tests/e2e/test_terminal_rollover.py -k opencode` (accept and `id-mismatch`) and the live
  `tests/live/test_rollover_live.py -k opencode` on OpenCode 2.6.4. Before that, 2026-12-19
  against RA `eaf8f366` (Sub-plan 3
  `2026-12-19-rollover-root-causes-sub-03-predecessor-plan.md`): steps 5 and 7 and the owner-stop
  and retry paragraphs, by `tests/integration/test_rollover_incidents.py` (R8, R9, R10, R11)
  and `tests/contract/test_session_actions_parity.py` (both surfaces). Earlier: 2026-10-29
  against RA `902f2a9a` and writer `0f8af59`, 16 composed source cases and the wrong-project
  mutation. Native five-project/identity/adoption/restart qualification remains open.

## WF-CONT-004 — Resume in the surviving recorded folder

- **Entry:** A project's history on either surface → `ConversationService`/`SessionFolders` and
  `SessionService.resume`; service startup → `InterruptedResumePass`.
- **Preconditions:** A provider-catalogued conversation or attributable interrupted
  session, a surviving unambiguous folder and the relevant provider capability.
- **Steps:**
  1. Catalogue the registered root, live worktrees and appropriate persisted outside-folder
     bindings, including ended sessions. Deduplicate each provider's conversation identifiers
     before pagination. Preserve historical session IDs and their explicit project association.
  2. Resolve the selected conversation to its exact project and folder. Revalidate the
     canonical registered-root snapshot and folder ownership. A removed worktree cannot be
     revived through an outside-folder row; root moves and symlink retargets refuse.
  3. Resolve the preset using WF-CONT-002 (the current default).
     Save the new session, immutable registered
     root, folder and preset atomically before its pane starts. A resume takes no default model
     or effort: the conversation keeps its own model and effort.
  4. If the conversation already has a managed session, verify pane liveness/preservation
     and project/profile ownership. Otherwise remain on a named hold, preserve all existing
     metadata and launch nothing. An owner can inspect the session from Sessions.
  5. Startup uses the same folder authority and recorded preset. Legacy automatic recovery
     without immutable root provenance holds; an explicit current catalogue selection supplies
     its current project context without rewriting historical IDs or inventing past metadata.
     **A turn that survived the lost pane is reattached, not resumed.** A provider whose turns
     run outside the pane answers whether the session's work is still running; when it says
     yes -- or cannot say -- the surviving work is left alone and the session is recorded
     `not nudged:work survived`. A sweep may not stop such a server either: an age-based
     orphan test reads a running session with no pane exactly like an abandoned one, and the
     provider's own answer is the only evidence that separates them. An OpenCode 2 session on the
     shared service resumes there. One whose private server is gone may resume on the shared
     service; one whose private server still runs stays on it. Measured 2026-12-15 on
     OpenCode 2.5.1: after tmux loss the root still reported `running`, the permission request
     was still actionable once after reattachment, and the unsent draft was gone.
  6. Startup recovery resumes a Codex session on the conversation its pane has proven (DEC-207),
     then on the one it was started on, and only then on the folder's mark, which a `codex` started
     by hand may have written last. Where the pane may have moved on without having said so, the
     proven one is resumed, nothing is typed into it, and the notice says "it may have moved to
     another conversation just before; check it".
  7. Startup recovery reopens a profile that can reopen an exact conversation
     (`restart_resumable`), even with no catalogue. A provider that declares
     `confirm_resume` is asked first whether it still holds that conversation for the
     session's folder. `cursor-agent` declares it: the alias must run Grok, and Grok's own
     session record must name that folder and no other. Otherwise the session is skipped as
     `not-held` and nothing launches. An unknown id would open Grok's picker, and
     Grok reopens an id in its own recorded folder (measured on 2.0.13, 2026-12-08).
- **Postconditions:** A continuation stays under its attributable project, surviving
  folder and chosen preset. Missing, ambiguous, unreadable or changed input produces a
  named refusal/hold rather than a fallback folder or replacement launch.
- **Side effects:** Retained content-free folder/conversation associations and additive
  root/preset snapshots; one new pane only when a fresh managed resume is authorized.
- **Invariants:** Existing presets and source records remain unchanged on refusal. Surviving
  work is never typed into, and an unreadable work answer holds rather than types. An unsent
  draft is **not** preserved across a lost tmux server: OpenCode keeps it in the client, and
  no native recovery exists. Restoring it would need prompt or keystroke storage, so the owner
  decided on 2026-12-16 to accept the loss and document it rather than store prompt content:
  a draft is lost with its pane, and nothing this project keeps can bring it back.
- **Last verified:** 2026-12-15 against RA `44c4e42b` (0.83.0) for the surviving-work clauses of
  step 5: the disposable probe reproduced the sweep stopping a running server, the pending ask
  surviving reattachment and being answered once, and the draft being lost; the repairs are
  covered by `test_a_sweep_does_not_stop_a_session_with_work_running`,
  `test_a_sweep_holds_when_it_cannot_learn_whether_work_runs`,
  `test_a_turn_that_survived_in_the_agents_server_is_not_nudged` and
  `test_an_unknown_work_answer_holds_instead_of_nudging`. Step 6's matrix stamp follows.
  Before: 2026-12-09 against RA `7cdb40b8` (v0.80.0): step 6 by the Stage 5 live
  matrix (`proof/2026-12-07-grok-build-migration-plan/stage-5/gate-matrix.log`: a Grok session
  resumed with `--resume <its mark>` and confirmed by Grok's record; a legacy session skipped as
  `no-conversation`) and `test_a_conversation_its_provider_no_longer_holds_is_skipped_and_never_launched`
  (`not-held`, nothing launched). Steps 1-5 unchanged since the stamp below.
  Before: 2026-10-29 against RA `477a83e2`: affected host checks141PASS,
  literal task84PASS with nine expected mutation failures, and the independent public
  TUI/native Codex launch/visible-hold observations retained with their exact source versions.
  That native demonstration does not qualify the complete outside-folder/restart matrix.

## WF-CONT-005 — Finish a matching outstanding workflow request

- **Entry:** A built writer's finished envelope → `RolloverPass._consume_finished`.
- **Preconditions:** An outstanding request naming the same managed session and source
  root -- which only a session that rolls over can hold (WF-CONT-003: Claude, Codex,
  OpenCode, Pi, Antigravity, and `cursor-agent` read as Grok Build); exact request ID/time correlation; supported v2 finished schema; whole-workflow
  tasks, gates and close-out complete with terminal owned execution state.
- **Steps:**
  1. Validate the finished envelope and correlate it to the outstanding request. A stale,
     foreign or mismatched signal is refused; absence of another sub-plan is insufficient.
  2. Persist the distinct nonfailure `workflow_finished` outcome before cleanup.
  3. Withdraw only that correlated request from its frozen source channel. Compare before
     removal so an old cleanup cannot unlink a different newer live request.
  4. Recover cleanup after interruption from the durable terminal outcome.
  A request that no handoff and no finished envelope answers is given up as
  `request-unanswered` after 24 hours, not counting a usage limit that held the session. The
  hours count from the press. One handoff root has one request slot: a request queued behind
  another session's counts them from its own turn, and its row says "waiting for another
  session's request" until then (DEC-119).
- **Postconditions:** The matching completed workflow no longer occupies the request
  slot; both surfaces show the finished outcome. No successor is created and no pane is stopped.
- **Side effects:** One terminal routing outcome and removal of matching bounded request files.
- **Invariants:** Sub-plan completion alone never declares the master finished. No open
  request is silently answered by a stale completion signal.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 7, Task 1.4), for a
  queued request's wait: `tests/unit/application/test_rollover_pass.py`,
  `tests/unit/application/test_rollover_destinations.py` and
  `tests/integration/test_cross_project_rollover.py`. Was: 2026-12-29 (list of rollable agents updated for Pi and Antigravity under
  Sub-plan 7; the steps remain the 2026-10-29 verification against RA `902f2a9a`, including
  source implementation `97ff2bcc`, and the built writer: composed finished-request,
  correlation, cleanup and interrupted-cleanup cases). These are source checks, not native
  workflow completion acceptance.

## WF-CONT-006 — Change a running session's permissions

- **Entry:** Telegram session screen → `⋯ More` → `🛡️ Permissions` →
  `SessionScreens._live_permissions_question` / `_live_permissions_reply`; terminal session
  detail → `Permissions` row → `SessionDetailScreen.show_permissions` → `PermissionsScreen`.
  Both call `Backend.change_session_permissions` → `SessionPermissions.change`.
- **Preconditions:** A RUNNING session of a provider whose descriptor declares `live_permissions`
  and at least one live choice. A provider that declares none offers no action, and its session
  page says to change it in the pane: Antigravity's `/config` and `/permissions` pages save to
  its own settings, which this project never writes (DEC-196), and Pi has no permission modes
  (DEC-193). A session on "Agent's own configuration" is refused by name for thread-addressed
  Codex (OD-12); for a session-addressed agent it has no mode to return to, but its first change
  seeds a row (`seed_requested`) and reads the pane or sets the session's rules. A pre-release
  session with no state row may take its first change for a session-addressed agent.
- **Steps:**
  1. Offer the choices the agent's `live_permissions` declares, in the shared order, with the
     current request marked and the declared note beside each choice. "Agent's own
     configuration" is launch-only. Each agent changes its running session its own way:
     - **Codex:** `thread/settings/update` on its daemon, addressed to the conversation the pane
       itself said it shows (DEC-207).
     - **OpenCode:** `PATCH /api/session/<id>` session rules through its server, read back; safe
       while the pane is attached, during a turn and with a question pending
       (`docs/acceptance-opencode-live-permissions.md`).
     - **Claude:** guarded `Shift+Tab` steps through `press_when`, one key at a time, on an idle
       empty pane only; live choices are Ask and Approve for me, and Full access stays
       launch-only (OD-2, DEC-133). Accept edits and bypass permissions are passed, never
       stopped on; an unknown label is stepped on from and fails (DEC-201, DEC-208,
       `docs/acceptance-claude-mode-steps.md`).
     - **Grok:** the same guarded `Shift+Tab` steps; live choices are Ask and Approve for me,
       and Full access stays launch-only; the note says Grok keeps the change as its default,
       because it writes `[ui] permission_mode` to `$GROK_HOME/config.toml`
       (`docs/acceptance-grok-mode-steps.md`).
     - **Antigravity:** none; its session page says to change it in the pane
       (`docs/acceptance-agy-live-permissions.md`).
  2. On a pick, refuse by name: a target outside the agent's declared live choices; a provider
     without presets or without a live declaration; a session ended or not running; a session on
     "Agent's own configuration" for thread-addressed Codex (OD-12); a session whose earlier
     apply is still pending; a Codex pane that is still to say which conversation it shows (DEC-207); for Claude, Grok and OpenCode, the mode it already has ("it is already <mode>").
     That last answer is read off the session itself, its pane or its server, never off the
     record alone: a session that was changed by hand, or that cannot be read, goes on to
     step 3. Codex is not read: the mode on record is sent again, since it may have been changed by
     hand in the pane, and the answer is "<mode> applied again". A re-pick of a mode whose apply failed retries it. A Telegram pick is a claimed mutation
     and runs once.
  3. Set `requested`; the `serve` pass applies it through the agent's live applier, or through
     the thread applier for Codex. Wait up to 10 s for `applied == requested` or a recorded
     failure. A stepper reads the mode before the first press and after each one, presses only
     when the screen shows the mode it expected next, and presses nothing on a busy pane, a
     dialog or a draft. The session is held from before the first key until the final mode is
     recorded (DEC-208): a file in the service's private `mode-changes` folder names both
     modes, and the terminal's own send refuses to type into a held pane, whichever process
     asks. A message the owner sends waits and goes out when the change ends; a schedule, a
     rollover, a limit resume and a binding line are tried again.
  4. On a failure or no outcome, a thread-addressed (Codex) change restores the earlier request
     with a compare-and-set and forgets the mode the daemon last had, so the pass applies the
     earlier mode afresh. A mode that was sent again and did not take leaves the record as it
     was. A session-addressed change is tried once more before anything
     is said, then told once and kept with its reason on the session's page as held, and the
     pass retries it; a permanent refusal stands until a new pick.
  5. A Claude or Grok change that stopped after a key (a cancel, an error, a second refusal, a
     service restart) is stepped to the stricter of its two modes once the pane is idle. Until
     then the page names the mode the pane is in, or says that it cannot be read, and that
     nothing is typed into it. A mode picked after that notice is a new change and goes ahead.
     A change stepped back before anything was told is told then, with the mode it is on.
- **Postconditions:** The surface says the shared sentence: "now <mode>", "<mode> applied again",
  "not changed: <reason>" or "not applied again: <reason>". Inspection shows "now <mode>" beside the launch snapshot, or the held
  or failed sentence with its reason. A rollover or restart successor inherits the confirmed
  mode.
- **Side effects:** One `session_permission_state` update (and one undo on failure); one
  `thread/settings/update` call, one rules `PATCH`, or one guarded `Shift+Tab` per step. The
  Settings default is unchanged. Grok's saved mode outlives the session in its own
  `config.toml`. An Antigravity session is not changed here.
- **Invariants:** A choice is never offered live just because it is a launch choice. For Claude
  and Grok, Full access stays launch-only and is never a stepper target (DEC-133, OD-2); Codex
  and OpenCode offer their declared Full access live. A stepper sends one key at a time, judged
  on an idle empty composer before and after, never stops on a mode that edits without asking
  (DEC-201), and never goes back to a looser mode than the change was between. A refusal names the
  mode the pane is in when it shows one. Nothing is typed into the pane as a message.
  A late confirmation or failure of
  an abandoned request is never recorded against the current one. A failed change never leaves
  a stored mode the daemon was not asked to hold. No global key is added on the console. For
  Codex only the conversation the pane has proven is changed; while the pane is still to be asked
  nothing is set and the session's page says so (DEC-207).
- **See also:** DEC-099, DEC-103, DEC-133, DEC-196, DEC-199, DEC-201, DEC-204, DEC-207, DEC-208.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 5, Stage 2): a Codex mode
  picked again, by `tests/unit/application/test_permission_presets.py`,
  `tests/integration/test_permission_presets.py` and
  `tests/frontend_contract/test_permission_presets.py`. Before that: 2026-12-29 on branch
  `review-fixes` (review fixes, Stage 3): the hold, the step
  back and the answer read off the pane, by `tests/unit/application/test_mode_change_hold.py`,
  `tests/unit/application/test_mode_change_recovery.py`,
  `tests/unit/application/test_live_mode_reading.py` and
  `tests/frontend_contract/test_permission_presets.py`. Before that: 2026-12-28 on branch `backlog-sweep` (backlog-sweep Sub-plan 4, Task 5.3):
  Codex, OpenCode, Claude and Grok live changes and Antigravity's none, by
  `tests/unit/application/test_permission_presets.py`, `tests/unit/application/test_permission_apply.py`,
  `tests/unit/adapters/agents/opencode/test_permissions.py`,
  `tests/unit/adapters/agents/claude/test_mode_steps.py`,
  `tests/unit/adapters/agents/cursor/test_mode_steps.py`,
  `tests/architecture/test_live_permissions_are_declared.py`, `tests/frontend_contract/test_permission_presets.py`,
  the live drills `tests/live/test_opencode_live_permissions.py`, `tests/live/test_claude_mode_steps.py`
  and `tests/live/test_grok_mode_steps.py`, and the four records `docs/acceptance-opencode-live-permissions.md`,
  `docs/acceptance-claude-mode-steps.md`, `docs/acceptance-grok-mode-steps.md` and
  `docs/acceptance-agy-live-permissions.md`. Before that: 2026-12-27 (Sub-plan 3, Task 1.4):
  Codex following its pane to another conversation, by `tests/unit/application/test_permission_apply.py`
  and `docs/acceptance-codex-present-conversation.md`. Before that: 2026-11-12 on branch
  `codex-permissions-daemon` (Stage 3): unit tests of the use case, the bot and the console action,
  each proven by breaking it.


## WF-CONT-007 — Roll over a session that runs no plan

- **Entry:** Telegram session screen → `⋯ More` → `📝 Rollover with a note`
  (`session.rollover.note`, a claimed mutation); terminal session detail → `Rollover with a note` row. Both call
  `RolloverBook.press(NOTE_ROLLOVER, …)`; the pass in `serve` (`RolloverPass`) does the rest.
- **Preconditions:** A RUNNING session of a profile whose descriptor declares `note_rollover`
  (Claude, Codex, Grok, OpenCode, Pi, Antigravity), with no rollover open. The auto-rollover switch is **not** read: the press
  is the owner's consent for this one rollover (OD-2). The session has a handoff root (a git
  checkout, or a root its writer reported) whose path can be typed safely.
- **Steps:**
  1. The press writes one REQUESTED `rollovers` row of kind `note`, id `n-<20 hex>`. A second
     press, of either rollover, writes none.
  2. Once the session's pane is IDLE, the pass makes the rollover's own folder,
     `<folder>/.remote-agents-note-<id>/`, where `<folder>` is the folder the session works in
     when that lies inside its root (a project registered below its repository's top), else the
     root (DEC-147 as amended 2026-12-20; recorded once as `note folder: <path>` before it is
     made, and read back by every later step), with a `.gitignore` holding `*` (OD-13; never under
     `.claude/`, OD-12), records `note requested` in the store's own conditional statement,
     then types `NOTE_REQUEST` holding the note's path through the guarded send.
  3. When `note.md` in that folder is a regular file of this user's, reached without a link, of
     1 byte to 32 KiB, and the pane is IDLE again, the row moves to HANDOFF_READY.
  4. A successor starts where the session works (same project, profile and folder), through the
     trust hold, the thread binding and the permission wait. It is typed `NOTE_FIRST_MESSAGE`:
     *Read `<path>` and continue the work it describes. Work in `<folder>`.* — holding the
     note's path and then the folder the note was written for (the recorded note folder, never
     the successor's own launch folder), once; `first message typed` is recorded before the
     keys. A successor that answered it with a usage limit has it typed again after the lift,
     by the rule of WF-CONT-003 step 5.
     The successor starts on the current default model and effort (WF-CTRL-004).
  5. A finished turn the successor reports at or after that record is its adoption:
     SUCCESSOR_ACCEPTED, then the graceful, idle-only stop of the old session. For an agent
     whose hooks are filed by payload thread (Codex), only a turn of the successor's own
     thread counts — one whose thread is bound to the session or is its resume source; a turn
     the folder-and-time fallback filed under it is not its own and does not adopt (DEC-147
     as amended 2026-12-26, BL-169). Every other agent counts any reported finished turn.
- **Postconditions:** COMPLETED; the rows show the lineage (`continued as #N`); the note's
  folder is gone. Short of it: `predecessor-not-idle` (not idle within 10 minutes of the press, or a note
  written by a session that never went idle again), `request-stale` (a press, or a written note,
  the pass first acted on after its patience: it was not running, or the session went idle
  only then), `note-unwritten` (no note within
  10 minutes of the asking), `note-refused` (something at the note's name that is not a note),
  `not-typed`, `adoption-timeout` (no finished turn within 30 minutes, not counting time a
  spent usage limit held it). The waits for the pane, the note and the finished turn all hold
  behind a limit as in WF-CONT-003 step 5. Each failure sends one
  notice and keeps the old session running.
- **Side effects:** One `rollovers` row and its history; the note's folder, removed at every
  terminal state and again on each later pass while the session runs (only its own names: a
  folder the agent left more in keeps the rest and its `.gitignore`); one successor session on
  success. Never `request.json`, and nothing under `.claude/`.
- **Invariants:** The service types only its two fixed sentences: `NOTE_REQUEST` holds the
  note's path, and `NOTE_FIRST_MESSAGE` holds the note's path and then the folder the note was
  written for (the recorded note folder, never the successor's own launch folder), each made
  of the folder and the rollover's id, held printable, one line, without a backtick and at
  most 512 characters — the note's words, or anything else an agent wrote, are never typed.
  Nothing is typed into a
  pane that is not idle. Each sentence is typed at most once, across restarts, except that
  `NOTE_FIRST_MESSAGE` is typed again once per usage limit that held the successor. "Cancel
  rollover" before the request is typed means nothing is typed. The old session is never
  stopped before its successor's finished turn — for an agent whose hooks are filed by thread,
  its own exact finished turn (BL-169).
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 7, Task 4.2), for
  Antigravity: both verdicts of `docs/acceptance-agy-note-rollover.md` say `note is followed`, and the
  whole rollover ran on a real Antigravity 1.6.7 with a stand-in model, under "Ask" and under "Full
  access" (`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_agy`). Was:
  2026-12-30 on branch `rollover-limit`, for the hold behind a usage limit and
  the second typing: `tests/integration/test_rollover_across_a_limit.py`, the replay of the
  2026-12-29 incident in `tests/integration/test_rollover_incidents.py`, and a real tmux pane
  with a stand-in agent in `tests/live/test_rollover_across_a_limit_live.py`. Was: 2026-12-27 on branch `backlog-sweep` (backlog-sweep Sub-plan 2, Task 3.4):
  Pi's note rollover — its record `docs/acceptance-pi-note-rollover.md` says
  `Verdict: note is followed`, a real Pi 1.11.0 successor on a stand-in model read the note
  from its folder and its finished turn adopted the rollover
  (`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_pi`), and a fake
  Pi runs the flow on real tmux (`tests/e2e/test_terminal_rollover.py`). Antigravity is not
  declared this sweep (owner, 2026-12-27: "Skip Antigravity this sweep"; BL-186). Was: 2026-12-26 on branch `backlog-sweep` (backlog-sweep Sub-plan 2, Task 2.3):
  one live real Codex note rollover with the thread binder wired
  (`docs/acceptance-codex-note-rollover-thread.md`): the predecessor stayed running while the
  successor's first turn ran and was stopped after its own exact turn; unit and integration
  tests cover the late fallback-filed turn and the unbound timeout. Was: 2026-12-26 on branch
  `backlog-sweep` (backlog-sweep Sub-plan 2, Task 1.2):
  unit tests of the two-field first message and the note folder below the repository's top, and
  `tests/e2e/test_note_rollover.py` and `tests/e2e/test_terminal_rollover.py` on real tmux with
  fake agents. Was: 2026-12-22 on branch `agent-controls` (project-first Sub-plan 6, Task 3.3): one
  live rollover on OpenCode 2.6.4 with a stand-in model, one real turn following a note
  (`docs/acceptance-2026-12-21-opencode-note-rollover.md`), and the same flow with a fake OpenCode on
  real tmux. Was: 2026-12-22 on branch `grok-parity` (project-first Sub-plan 5, Task 3.3): one
  live rollover on Grok Build 2.0.25 (`docs/acceptance-2026-12-21-grok-note-rollover.md`) and the same
  flow with a fake Grok on real tmux. Was: 2026-12-20 on branch `backlog-sweep` (backlog-sweep
  Sub-plan 4 Stage 2, Task 2.2): step 2's note folder below the repository's top, by unit tests of the pass and
  `tests/e2e/test_note_rollover.py` on real tmux with fake agents; no live rollover was run
  for this change. Was: 2026-11-20 (Sub-plan 5 Task 2.6): unit tests of the pass and the note
  folder, the whole flow on real tmux with fake agents, and one live rollover each on Claude
  Code 2.1.329 (`auto` mode) and Codex 0.171.0, the fresh session stating the fact the old one
  was told.

## WF-CONT-008 — Fresh session in the same working folder

F6 operates on the agent displayed in the console. Telegram’s **Fresh session**, behind the card's
**⋯ More**, operates on the selected session card. Both act on one press, with no confirmation (DEC-169). The folder and the
permissions are read once, at the press. The result names the source, the profile, the working
folder and the effective permissions, and says the original closes once both are ready. A fresh
conversation inherits that folder and those permissions. The operator supplies the first
conversational command.

When the recorded folder no longer exists — a removed worktree, or a deleted folder outside
the project — the result names it as gone and says the fresh conversation opens in the
verified project folder. The folder and the gone folder come from one reading, so the result
cannot name a folder other than the one the session opened in. A recorded folder that still
exists but fails the folder check, for example one replaced by a link, is still refused. So is a
project whose registered folder changed. Resuming the same conversation still refuses a missing
folder.

Before the replacement starts or is found again, an open rollover of the original that has
not started a successor yet (requested, or `ready` read) ends as cancelled, its cause "owner
pressed Fresh": it would otherwise start a second successor beside the replacement. The same
check runs again just before the original is closed, for a `ready` read since. One whose
successor is already starting is left to finish, with the cause noted on its history.

A stable replacement identity lets a repeated press recover a launch across console
restarts. The console displays and focuses the replacement and checks for an empty ready
prompt before requesting an idle-only graceful close of the named original. A changed
folder, unverified readiness or failed display leaves the original available. If closing
times out, reopen the original and press F6 to retry with the existing replacement. If
the process exited and its pane could not be removed, select the preserved original in
Sessions and press **c** to finish cleanup.

Telegram shows the successor card before requesting the close. A dialog, a draft or
failure to show that first card leaves the source open. The successor records the
source, folder and permissions read at the press. After resolving a dialog, choose **Finish replacement** on the successor
card to retry the guarded close. If the original closed before its acknowledgement
arrived, reopening the successor identifies the original
and reports that it already closed. The desktop keeps its current focus.

Coverage lives in `tests/e2e/test_telegram_fake_backend.py`,
`tests/integration/test_folder_bound_resume.py`,
`tests/unit/adapters/tui/test_function_keys.py` and
`tests/frontend_contract/test_one_press_acts.py`.

- **Last verified:** 2026-12-19 against RA `eaf8f366` (branch `rollover-root-causes`, Sub-plan 3
  `2026-12-19-rollover-root-causes-sub-03-predecessor-plan.md`, Stage 2 gate): the cancel before
  the replacement, and again before the close, by
  `test_R10_fresh_cancels_an_open_rollover_before_its_replacement_starts` and
  `test_R10_a_second_fresh_that_finds_its_replacement_still_cancels`.
