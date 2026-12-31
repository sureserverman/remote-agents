# Profile compatibility and local recovery

Get the current machine-readable view with:

```bash
uv run --locked remote-agents doctor --profiles --json | python -m json.tool
```

The profile record contains no credentials, terminal output, project paths, prompts, or
environment values. `AVAILABLE` means the executable is present; its version is diagnostic
information only, so a local update does not disable Telegram launches. Every launch still has
to reach its agent-specific readiness state. Authentication is never bypassed and stays a
local operator action.

**Workspace trust is not.** A launch that lands on an agent's folder-trust dialog is recorded
`untrusted` on the first capture that shows it, rather than spending the startup budget and
failing (DEC-016). The owner answers from the bot, which is where the pane is *not* visible;
the local surface shows the word and hands over the dialog itself, because the console has the
agent's pane on screen (DEC-047). Saying *yes* is confined to the agents whose dialog this
project can read — Claude's, Codex's, Grok Build's, Pi's and Antigravity's — and is a keypress into that exact dialog. A new or unrecognised dialog holds rather than receiving guessed keys. Saying
*no* is available for every agent, because it ends a session that never started. It takes
effect without a confirmation step (DEC-078) — not uniquely, since Stop and close and Clean up
are unconfirmed too (DEC-018), but it is the only ending offered from a state whose stop policy
otherwise carries force alone.

| Profile | Fixed launch argv | Availability/auth/trust | Resume catalogue / selection | Readiness evidence | Fixed graceful exit |
| --- | --- | --- | --- | --- | --- |
| `claude` | `claude`, or `claude --remote-control ra-<uuid>` when the stored Remote Control default reads *on* | executable must be present; sign-in stays local; asks `Trust this folder?`, answered yes on the row `Yes, I trust this folder` | documented UUID filenames/project directories plus a bounded generated title or stored resume description; enabled when the catalogue is available | `Claude Code` on the screen | `/exit`, Enter |
| `codex` | `codex`, with no added argument; a permission preset is applied after launch | executable must be present; sign-in stays local; asks `Trust this folder?`, answered yes on the row `Trust and continue` | feature-probed app-server `thread/list` with a bounded provider title or preview when supplied | `Codex` on the screen | `/exit`, Enter, Enter |
| `opencode` | v1: `opencode`; v2: `opencode --session <id>` on OpenCode's shared service, or `opencode --server http://127.0.0.1:<port> --session <id>` on a private server when that service is turned off, or `opencode --standalone --session <id>` when no server can be used | executable must be present; sign-in stays local; raises no folder-trust dialog | bounded `session list --format json` in the registered project and worktree directories | `Ask anything` on the screen | Ctrl-C |
| `cursor-agent` | `cursor-agent` | executable must be present; sign-in stays local; asks `Do you trust the contents of this directory?`, answered yes with the key `y` | Grok's own record of each session, `~/.grok/agent-host/sessions/<uuid>/meta.json`: its id, its one folder, its title and the end of its last turn. A session with no finished turn, an archived one and one naming several folders are not listed; `session.sqlite` is never opened. Offered only while the alias runs Grok. After a lost tmux server, a Grok session reopens with `--resume <uuid>` only when the alias runs Grok and Grok's `~/.grok/agent-host/sessions/<uuid>/meta.json` names exactly one folder, absolute, and it is the session's folder (the alias is the file a launch runs, `~/.local/bin` first) | `Grok Build` on the screen | Ctrl-D, Ctrl-D |
| `pi` | `pi` | executable must be present; sign-in stays local; asks `Trust project folder?`, answered yes with the key `Enter` while the row marked is the one that says only that | Pi's own session files, `~/.pi/agent/sessions/--<folder>--/*.jsonl`: the id and the folder in the first line, and the name given with `/name`, else the first message. A session appears when its first answer has ended | `%/` on the screen, the context figure on Pi's last row | Ctrl-C, Ctrl-D |
| `agy` | `agy --no-server --settings {"usageIndicators":["context"]}`, or `agy --no-server --settings {"usageIndicators":["context"]} --remote-control` when *Antigravity sessions start connected* reads *on*; a resume adds the same word after its conversation | executable must be present; sign-in stays local; asks `Do you trust the contents of this project?`, answered yes on the row `Yes, I trust this folder` | Antigravity's own list, `~/.gemini/antigravity-cli/conversation_summaries.db`: the id, the title, else the first words, and the first folder. The file and its write-ahead log are copied, and the copy is read. Subagents and sessions with no message are not listed | `? for shortcuts` on the screen, the last row under the empty box | Ctrl-D, Ctrl-D |

### Pi qualification, December 23, 2026

Measured on Pi 0.85.1 with a stand-in model on this computer, so no provider's own errors or limits
were seen: [its screens and keys](acceptance-pi-screens.md), [its events and files](acceptance-pi-events.md).
Its activity comes from one generated extension: `remote-agents install-agent-hooks --provider pi`
writes `~/.pi/agent/extensions/remote-agents.js`, and the same command with `--remove` deletes it.
Log in first: start `pi` in a terminal and type `/login`. What Pi lacks here is in
[the parity page](agent-parity.md).

### Antigravity qualification, December 24, 2026

Measured on Antigravity CLI 1.6.3 and 1.6.4 with the owner's own login: [its screens and
keys](acceptance-agy-screens.md), [its hooks](acceptance-agy-hooks.md), [its files and its usage
command](acceptance-agy-files.md), [its permissions](acceptance-agy-permissions.md), [its Remote
Control](acceptance-agy-remote-control.md). Its activity comes
from one entry in `~/.gemini/config/hooks.json`: `remote-agents install-agent-hooks --provider agy` writes
it, and the same command with `--remove` takes it out. Log in first: start `agy` in a terminal. No screen
that says a usage limit was reached has been seen (BL-188). What Antigravity lacks here is in [the
parity page](agent-parity.md).

### Cursor to Grok Build qualification, December 7, 2026

Since 0.89.0 the service drives Grok Build alone behind the `cursor-agent` alias, and verifies it
per pane; 0.80.0 to 0.88.1 also drove the older Cursor program. It has a native Grok hook installer (`install-agent-hooks --provider grok`). It registers
`SessionStart`, `UserPromptSubmit`, `Stop`, `StopFailure`, `StopCancelled` and `Notification`,
and doctor's `grok_hook` reports `missing`, `installed`, `out_of_date` (another build's command) or
`unusable` (an entry missing for any of the six is unusable). A completion is a `Stop` with `reason: end_turn` and a `promptId`, from the
session's conversation, counted once per `promptId`. `SessionStart` names the conversation at
launch and on `/new`, which starts a new Grok session id (measured 2026-12-08); on `/new` in the
pane's own terminal session it also ends a stale marker from an interrupted turn and records
the new conversation (measured 2026-12-26, `docs/acceptance-hook-terminal-sessions.md`). A
cancelled turn records `interrupted` (since 0.91.0), a quit in the middle of one included. A quit
from idle, a child agent and a duplicate record nothing. A
`Stop` past the 32 KiB bound still completes: Grok sends `hookEventName`, `sessionId`,
`promptId` and `reason` before its answer. A completion releases a queued message only after
the pane reads idle with an empty composer.

| Fixture or operation | Observed result | Operator action |
| --- | --- | --- |
| Cursor `2026.12.04-3564be9`, 100 and 50 columns | Sign-in, trust, idle, draft, busy, permission and quoted-placeholder captures. The narrow trust screen classified as unknown. | Attach for narrow trust. Preserve any existing draft and use the final composer to identify idle. |
| Grok Build `2.0.13`, 100 and 50 columns | Esc reached signed-out operation on a default launch. An explicit session-ID launch stayed on the sign-in screen. Trust offered y/n. A draft remained visible after ❯. Ctrl+D twice from empty signed-out idle exited. | Treat sign-in and signed-out operation as manual. Hold automatic trust, input and exit until signed-in controls are qualified. |
| Grok Build `2.0.13` signed in, 100 and 50 columns | Captured: idle, draft, busy, permission, cancelled, plan approval and offline retry. The composer stays open during a turn. Busy screens show `Ctrl+c:cancel` and `[stop]`. One Ctrl+C on an empty prompt cancelled a running turn (`signed_in_cancelled_*.txt`). Observed live, with no replayable capture: one Esc does not clear a draft, while two Esc presses within 800 ms or one idle Ctrl+C do; the second Ctrl+D quit only when sent promptly after the "press again" notice; Shift+Tab cycled auto-review, always-approve, an unlabelled mode, plan and ask. | Identify idle by the final composer, no `Ctrl+c:cancel`, and no permission or plan-approval card (the plan card shows no cancel hint). An empty ❯ composer alone is not idle. Read the screen back between the two Ctrl+D presses. Task 2.2 must capture the keystroke cases before relying on them. |
| Grok Build `2.0.15`, throwaway home, 120 columns (screen check, 2026-12-20) | With no login, the sign-in chooser shows first. Esc ("Continue signed out") leaves it for an empty composer under `Signed out: /feedback works, and /login signs in.` A typed line shows as a draft and the notice goes. Captures: `tests/fixtures/grok_migration/throwaway_home/`. | None. The hourly screen check presses Esc there and reads the signed-out composer and a draft; a Grok update that redraws them sends one "changed its screen" notice (BL-155). |
| Grok idle quit, signed out | In the earlier signed-out drill (not in a fixture), three simultaneous roots in one workspace had distinct session IDs at startup. Exiting B, unmanaged U, then A produced Stop and SessionEnd for each root's own ID. Each Stop had a reason and lacked status. The signed-in trace below confirms this. | Withhold completion and queue release on these events. |
| Native hook installation | Measured with the four events of 0.80.0: Grok's inspector lists the four owned entries (`session_start`, `user_prompt_submit`, `stop`, `stop_cancelled`) alongside an enabled Claude Stop. It did not list the flat Cursor Stop in this configuration. Removing the Grok entry preserved both other files. | Install the Grok hook. Since 0.89.0 that also takes the flat Cursor entry out. |
| Limits and rollback | This host enables Cursor's usage API. A disposable copy of the legacy CLI required sign-in before its channel updater would switch. On 2026-12-08 Grok 2.0.13's `usage --json` (Grok's own login) reported the same account's month and reset as the Cursor API, with no pool split. Grok does not renew `~/.config/cursor/auth.json` (expires 2027-01-13). Grok's limit screen is unobserved. | Preserve the enabled quota view. Rehearse the forward and inverse switch with the signed-in canary before live cutover. |

#### Grok lifecycle decision table, signed in, December 7

`tests/fixtures/grok_migration/lifecycle.json` holds the allowlisted trace: event names,
reason and status words, whether a `promptId` was present, and identity labels derived by
comparing hashed ids. Rows sharing a `turn` label carried the same `promptId`. Five panes ran in one
workspace: managed A and B, unmanaged U, C with Claude-format hooks turned off, and F offline.
B was quit and resumed as B2 with `--resume`.

| Case | Native events | Decision | Owner of the withheld action |
| --- | --- | --- | --- |
| Turn completed, including after tools, with a plan card open, after a child, after resume | `Stop` with `reason: end_turn` and the turn's own `promptId`; never a `status` field. No child ever sent `Stop`, so "no `subagentType`" is a guard, not a measured case | Completed parent turn: the only positive signal | Task 3.2 licence |
| Idle quit | `Stop` with `reason: shutdown`, no `promptId`; `SessionEnd` in either order | Not a completion | Task 3.2 |
| Ctrl+C interrupt, also during offline retry | `StopCancelled` with `user_interrupt`; no `Stop` | Not a completion | Task 3.2 |
| Permission rejected | `PermissionDenied`, then `StopCancelled` with `permission_rejected` | Not a completion | Task 3.2 |
| Child turn | `SubagentStart`; child's own session id, `UserPromptSubmit`, `SubagentStop`, `SessionEnd`; all carry `subagentType` | Not a parent completion | Task 3.2 |
| Plan approval card open at turn end | `Stop` with `end_turn` | Completion is real, but the pane is not ready for input | Task 3.2 queue release reads the screen back |
| API failure | Not observed: offline turns kept retrying for 2.5 minutes | `StopFailure` ends the turn and is not a completion, by Grok's own hook document (2.0.25); still not seen from a run. One that names `rate_limit` also leaves its error text and a redacted screen in `activity/limit-evidence/` (BL-112); the owner is told nothing from it | licensed 2026-12-22 |
| Claude-format hooks in `~/.claude/settings.json` | Grok ran them for every event they register: `SessionStart`, `UserPromptSubmit` (a child's too), `Notification` and both `Stop` kinds, including the quit `Stop` with `shutdown`. Read through the Claude licence, that quit was a completed turn for the pane's managed session. With `GROK_CLAUDE_HOOKS_ENABLED=0` in the pane, none ran. | Fixed in this stage: the Claude and Codex licences drop any payload carrying Grok's `hookEventName` before the turn marker or a record. Launching Grok panes with the variable remains Task 2.1's | Task 2.1 |
| Flat Cursor `stop` in `~/.cursor/hooks.json` | Never ran | No effect | none |
| Identity | Each pane ran its own process. Each hook carried its own pane's environment and its own session id. `active_sessions.json` maps each process id to its session id. Resume kept the session id. | Pane environment and payload id agree | Task 2.1 binding |

The terminal matrix records each width, build, source, action and missing observation in
`tests/fixtures/grok_migration/terminal.json`. Fixture text and paths were redacted.
The pinned Linux x86-64 Grok binary reported commit `c886b8920efa` and matched the vendor SHA-256
`1f7bb5405f8f23ccaa306f0333b5f2320edbd36177f6954befb5236f6d59879d`. The public
unified feed reported 2.0.13 at the time of measurement.

The concurrency drill used two fixture-labelled tmux roots and a third without a managed
session variable. The signed-in drill ran the owner's login read-only in a disposable home
(DEC-145); the owner's file was unchanged after every run. Exhaustion was not observed, so
automatic draft resubmission stays on hold. Production supervisor binding, restart recovery
of the real service and queue delivery are qualified by later tasks.

**Claude's** Remote Control — the *pane* action — is available only for a live managed
`claude` pane. A press acts at once (DEC-169): it reads the pane, turns it the
direction that reading implies, and uses the qualified in-pane interaction; a stale or unclassifiable capture fails closed. No other profile has a Remote
Control of that kind.

The second curated spelling, `claude-remote`, is **retired as of 0.41.0**. It was
`claude --remote-control ra-<uuid>`: one launch flag modelled as a separate agent, which put
the choice in every picker and made it a property of whichever session the owner happened to
start. Claude's flag is now chosen once per launch from a host-wide setting — Claude's own
`remoteControlAtStartup`, edited from either surface's Settings screen — and stored sessions
that named the retired id were rewritten by migration 13. Antigravity has no setting of its own for
this, so its choice is `remote_control.agy_start_connected` in this project's `config.toml`, off until
it is set. It governs launches and resumes, and changes no session that is already running.

That is a statement about the pane action and not about the words "Remote Control". Codex
publishes one too, with a different subject — the machine rather than a pane — and it is
described in its own section below. Reading the sentence above as "only Claude can be remote
controlled" was the misreading this paragraph now exists to prevent.

The profile arguments are defined in the closed catalogue. Telegram can select a named
permission preset; it does not accept an executable, path, raw argument or arbitrary keystroke
as launch configuration.

## Permission asks

What each agent accepts as an answer from outside its pane, measured on 2026-12-23. Pi asks for no
permission, so it has no row. In all of these the
pane shows its own question meanwhile and can answer it. Since 0.93.0 the bot's Allow and Deny go
this way ([the runbook](operator-runbook.md#answering-a-permission-request-from-the-bot)). OpenCode
is answered through its server, below. The built control on the three real programs:
[record](acceptance-2026-12-21-ask-answers-built.md). Antigravity was added in 0.95.0.

| Agent | The answer | Never answered from outside | Record |
| --- | --- | --- | --- |
| Claude 2.1.357 | what the `PermissionRequest` hook prints | a question with choices, a plan, a helper agent's request: its question is drawn only when the hook has left | [record](acceptance-2026-12-21-claude-ask-answer.md) |
| Codex 0.180.0 | a second client's reply on its daemon | a file edit: the request does not name the file; network access; wider permissions | [record](acceptance-2026-12-21-codex-ask-answer.md) |
| Grok 2.0.25 | the digit before the row on its card | a card that cuts the command, or is not for a command | [record](acceptance-2026-12-21-grok-ask-answer.md) |
| Antigravity 1.6.3 | the digit before the row on its card | a card that is not whole, cuts its command, or is not for the command its hook noted; a file edit; its own question; a subagent's request | [record](acceptance-agy-permissions.md#answer-by-key) |

## Permission presets

Both surfaces use one closed catalogue and one persisted remote-agents default per agent. No
setting edits an agent's own configuration. Pi has no permission modes and is offered none: it runs
with the access Pi gives (DEC-193).

Claude and Grok are told by one launch argument, the same on a fresh start and a resume. Checked on
2026-12-22 (Claude 2.1.356, Grok 2.0.25): a launch with each value starts in the mode it names,
whatever the agent's own settings say. The absent-key default is `provider_default`.

| Persisted value | Label | Claude and Grok |
| --- | --- | --- |
| `approve_for_me` | Approve for me | `--permission-mode auto` |
| `ask` | Ask me | `--permission-mode default` |
| `full_access` | Full access | `--permission-mode bypassPermissions` |
| `provider_default` | Agent's own configuration | None |

Antigravity is told by launch arguments too, the same on a fresh start and a resume
([measured on 1.6.4](acceptance-agy-permissions.md)). The absent-key default is `provider_default`.

| Persisted value | What the launch adds |
| --- | --- |
| `approve_for_me` | Not offered: its mode needs a sandbox, and where that is refused it asks and does not say so |
| `ask` | `--settings '{"usageIndicators":["context"],"agentMode":"","toolPermission":"request-review"}'` |
| `full_access` | `--dangerously-skip-permissions` |
| `provider_default` | None |

OpenCode is told on its server, before its pane opens, by the session's own permission rules
([measured on 2.6.4](acceptance-2026-12-21-opencode-permission-rules.md)). The absent-key default is
`provider_default`. A launch whose rules cannot be read back is held, and no pane starts.

| Persisted value | Rules on the session |
| --- | --- |
| `approve_for_me` | Not offered |
| `ask` | `ask` for `edit`, `shell`, `webfetch`, `websearch` and `*_*` (MCP tools, paths outside the project); a denial of one of these becomes a question |
| `full_access` | `allow` for `*`; it outranks every denial, the plan agent's on edits among them |
| `provider_default` | None; rules left by an earlier launch from here are taken away |

Codex is told on its daemon instead, after launch. Its absent-key default is `approve_for_me`.

| Persisted value | Label | Launch arguments, fresh and selected resume |
| --- | --- | --- |
| `approve_for_me` | Approve for me | None |
| `ask` | Ask me | None |
| `full_access` | Full access | None |
| `provider_default` | Agent's own configuration | None |

Every Codex session starts as plain `codex`, or `codex resume <provider-thread-id>`. Since
v0.70.0 no preset adds a switch: Codex 0.167 runs a TUI started with any command-line config
override, the permission switches included, on an embedded app server instead of the shared
daemon, and Codex Remote Control reaches only threads on that daemon
(`codex-rs/tui/src/daemon_startup.rs`, `exclusion()`). The preset adds no model/provider
selection. Full access is an explicit choice.

For each new process, precedence is:

| Priority | Source |
| --- | --- |
| 1 | Explicit per-launch override (a resume button drawn before 0.90.0 may carry one; it counts when that button still finds its conversation) |
| 2 | Inherited source session's confirmed mode, for restart/rollover (a live change may have moved it since launch; a pick still in flight is never inherited) |
| 3 | Current persisted default, which a manual resume with no pick takes |

An inherited legacy source without a preset falls back to the current default. An already
running conversation is reused only when its pane and project/profile ownership are verified;
unavailable or unreadable pane evidence holds without changing its preset. Unknown stored metadata is shown
as unknown; it is never displayed as a fabricated default. Invalid values or an override for
a provider without this capability refuse before a new pane. Stale buttons re-check capability;
an OpenCode 2 ask additionally binds the exact request and displayed payload, so a changed,
missing or replaced request refuses by name without settling a newer one.

The stored value describes the requested launch configuration. Native in-pane edits are not
tracked, and a managed policy may constrain or refuse a requested mode. An older CLI that
lacks a requested option is unsupported for that mode; there is no substitute argv or silent
fallback. Existing sessions are preserved when configuration cannot be read or saved.

**Native qualification: prepared, not run at this sub-plan.** Local composition, argument,
persistence and frontend checks do not prove effective native policy. The final combined gate
runs `tests/live/test_codex_permission_presets.py` serially with `-m live_acceptance` and
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`. Four cases each launch and resume one disposable native
session, observe actual `turn_context` approval policy, sandbox and reviewer, and check the
saved snapshot after the default changes. The probe asks only for a text reply and rejects
tool use. Collection alone is not native acceptance.

The drill requires Linux bwrap, Codex, tmux and existing file authentication. Its private home
uses a read-only bind of that auth file, not a credential copy or writable symlink. Normal
profiles and hook trust are unchanged; writable state is confined to owned fixture directories.
It selects no model/provider. Missing auth/CLI/support and managed-policy disagreement remain
an open native claim, reported as BLOCKED or failed evidence. Optional
`REMOTE_AGENTS_CODEX_PRESET_REPORT` records only version, preset and observed policy tuples
after successful cleanup. Live fixture ownership/auth handling is audited again before the
master's final native run.

## Continuation routing and qualification

The v2 destination is explicit execution metadata, independent of the folder containing the
plan records. The reader resolves exactly one registered project or recorded worktree and
stores the source/destination identities, roots, branch, plan/task locator and preset before
launch. Registry changes, removed roots, branch mismatches and ambiguous folder ownership
refuse; later writer reports cannot redirect the frozen request channel or target.

The same folder authority serves manual and restart resume. Ended outside-folder bindings
remain discoverable under their recorded project, deduplicated with the provider catalogue.
A removed worktree cannot be revived as an outside folder. Automatic legacy recovery without
an immutable registered-root snapshot holds; explicit current catalogue selection retains
historical session IDs and supplies its current project context. Existing presets remain
unchanged on a hold.

For Codex writer attribution, only an exact independent managed conversation binding can
establish identity. Current hook marks can reject a conflicting binding but cannot establish
one through their folder/time heuristic. A reported destination root is not identity proof.
Fresh unbound conversations, missing/stale evidence, ambiguity and unmanaged shells refuse;
the daemon starter's inherited session is never a fallback. The native first cross-repo
fresh-conversation claim remains open until that independent binding is demonstrated.

**Which programs roll over.** Claude, Codex, OpenCode, Grok Build behind `cursor-agent`, Pi
and Antigravity. Each declares its own adopt command, and a rollover types the one declared
for the program the successor's pane was read to run. Grok's is Claude Code's spelling,
`/planning:executing-plans --adopt-handoff <id>`, measured adopting on Grok 2.0.25 with
staged-planning 5.1.0 (`docs/acceptance-2026-12-18-grok-rollover.md`). It is typed as one
bracketed paste, which opens no command menu on 2.0.25; typed one key at a time, Grok's fuzzy
menu would replace the draft with its highlighted entry. Pi's is
`/skill:executing-plans --adopt-handoff <id>` and Antigravity's is
`/executing-plans --adopt-handoff <id>`, both measured adopting with staged-planning 6.1.0
(`docs/acceptance-pi-plan-rollover.md`, `docs/acceptance-agy-plan-rollover.md`). A
`cursor-agent` session whose program was never read is unverified: Rollover now is not
offered on it, it is never typed into, and a request on it fails `not-rollable`. A Grok
predecessor stops on `Ctrl+D` twice, onto a composer its screen reads idle.

A same-root stage adoption resumes its existing owned run at the actual target task and
checks that run's latest saved handoff receipt. Different repositories retain independent
owned runs and source-channel outcomes; copying a predecessor's state or reusing a terminal
completed run is not destination acceptance.

**Evidence scope.** The five-project source matrix runs the Claude and Codex writers built
from `planning/` in this repo through A→B→B stage 2→C→D worktree→E with real application composition and SQLite, using a
synthetic terminal. It covers frozen presets, owner/automatic requests, root refusals and
restart/crash boundaries. Stage 2 separately observed a genuine completed Codex conversation
resumed through the public terminal and a named hold after its owned pane became unavailable.
That observation does not qualify every outside-folder, fresh-identity or restart case.
The final native four-preset/identity/destination-adoption/restart tests and independent
Stage 1/Telegram demonstrations remain separate required gates. Collection is not acceptance.

**Fixture safety.** The prepared drills confine writable state to owned directories and
mount existing credentials read-only over empty placeholders. Each uses private HOME and,
for Codex, a private CODEX_HOME with the qualified local plugin. They do not copy normal
provider/model choices or hook-trust state, and they never grant hook trust automatically.
Missing authentication, unsupported provider behavior or required owner hook review is
BLOCKED. Process cleanup verifies the exact private home, UID/start time and pidfd ownership;
unreadable ownership or failed cleanup retains the home and reports the failure.

**Later reader-first installation.** This is an operator procedure, not an action performed
by source qualification:

1. Preserve database and pending handoff evidence; pause new automatic launches before changing
   an installed service. Keep unresolved transactions available for inspection.
2. Install a compatible reader accepting v1/v2 before enabling a writer that emits cross-root v2.
   Apply only additive migrations; preserve folder, root, permission and routing metadata.
3. Install the corresponding qualified Claude/Codex writer builds and start fresh managed
   sessions to advertise capabilities. Existing sessions keep their recorded capability;
   a newer installed reader does not retroactively grant them v2.
4. Resolve provider authentication/folder trust and any explicit hook review locally, then run
   the separate native and user-route acceptance gates. An unverified install is not accepted.
5. Before rollback, drain or explicitly cancel open v2 transactions. Keep their immutable
   metadata and predecessor panes; do not destructively roll back the database schema.

## Local recovery

Use the dedicated managed socket only. Never run the equivalent command without
`-L remote-agents`, and replace the placeholder with the complete generated session ID.

```bash
# Read-only inventory of managed sessions. `#{pane_id}` is the address the commands below
# use: a session name resolves to whichever pane occupies that window, which stops being the
# agent's the moment the console is showing it.
tmux -L remote-agents list-panes -a -F '#{pane_id} #{session_name} #{pane_dead} #{@remote_agents_id}'

# Inspect one exact managed pane; its UUID must match the stored session record.
tmux -L remote-agents capture-pane -p -t %<pane-id>

# Remove one exact pane only after verifying its ownership metadata and preserved output.
tmux -L remote-agents kill-pane -t %<pane-id>
```

**Address the pane, not the session.** These commands named `ra-<uuid>:` until 2026-08-19.
That is a *window* target, and tmux resolves it to whatever pane is in that window now — so
with the console displaying an agent, `capture-pane` reads the wrong screen and, worse,
`kill-session` does not reach the agent at all: a window linked into another session is not
closed by killing the session it came from, so the command exits 0, the session name
disappears, and the agent keeps running. Take the pane id from the inventory above and use it.

If SQLite is unavailable or a profile reports `BLOCKED`, do not issue a mutation from the
service. Preserve the database files and use only the read-only inventory/capture commands
until the local cause is repaired.

The bot does not inspect, terminate, or adopt arbitrary local agent processes. Resume is limited
to provider-catalogued conversations started in a new managed tmux pane.

## Codex Remote Control

**It is a property of this machine, not of a pane.** Claude's Remote Control is a fixed action
on one live owned pane. Codex's is a machine-wide setting on the shared `codex app-server`
daemon: turning it on enrols this host with OpenAI's relay so a paired phone can drive the
agent sessions running here. Codex has one reading and one toggle for the whole computer
(Antigravity has another, of its own), and both surfaces show it beside `Plan limits` rather than on a session row, because it is not a
fact about any session.

**Which command each direction runs, and the one that is never run.** Turning it *on* picks
its verb from the state the host is actually in: `codex app-server daemon
enable-remote-control` when a daemon is already listening, and `codex remote-control start
--json` only when nothing is. Turning it *off* is always `codex app-server daemon
disable-remote-control`, which flips the persisted preference and the running daemon in one
step. `codex remote-control stop` is **never** issued: it tears the daemon down and leaves it
down.

**What "off" actually costs you, measured.** This paragraph has been wrong twice, in opposite
directions, so here is what was observed on a standalone install rather than what was reasoned
from source. Turning Remote Control off **does** restart the daemon: the app-server process is
replaced and the `--remote-control` flag is gone from its argv. An attached `codex` pane is
**not** killed — same pid, still at a usable prompt afterwards. What it loses is the
conversation: the TUI reconnects to the replacement daemon and reports `Reconnected. No input
was resent.` and then `This conversation is unavailable; no operation was sent.`, and that state
does not heal. So "off" costs you in-flight work in attached panes, not the panes themselves.
Finish or checkpoint anything you care about before pressing it.

**"On" restarts the daemon too, and a pane still starting does not survive either.** Measured
on codex-cli 0.162.1 (`docs/acceptance-2026-10-codex-enable-race.md`): `remote-control start`,
`app-server daemon enable-remote-control` and `disable-remote-control` all stop and restart the
running daemon whenever they change the preference. A pane past its daemon handshake reconnects
as above. A pane still inside it exits with `transport failed`. That is its first second or so
after a launch or resume, and the second after its trust question is answered. remote-agents
holds one lock across its own Codex launches, resumes and Trust-button answers until the
handshake is drawn, and across every toggle. A toggle waits up to 30 s for a starting session.
A launch waits 2 s for a toggle, then says "launch again in a moment" with nothing started. Two
things take no lock and can still be caught: a `codex` started outside remote-agents, and a
trust question answered by pressing Enter in the pane, in the second after the answer.

There is no gentler verb to switch to. An earlier version of this section proposed the daemon's
own `remoteControl/disable` RPC; no such client request exists in the app-server protocol (the
schema defines `RemoteControlEnableParams`/`RemoteControlDisableParams` as orphan types that no
method references), and the stdio transport it assumed does not work at all. See BL-040.

**Where the reading comes from, and what it cannot see.** Not from the daemon: it was asked
over `codex app-server proxy` for a `remoteControl/status/read` method until 2026-09-03, and
that method does not exist in the protocol while the transport never answered `initialize` on
any host this was run against, so the reading was always a fallback or an error (BL-040). The
CLI offers no read-only status verb either. The reading is therefore two local facts:

| `$CODEX_HOME/app-server-daemon/settings.json` | daemon running? | reading |
| --- | --- | --- |
| `remoteControlEnabled: false` | not consulted | **off** |
| `remoteControlEnabled: true` | yes | **on** |
| `remoteControlEnabled: true` | no | **no daemon** — on, but nothing is serving it |
| unreadable, absent, or not a boolean | — | **unreachable** — never "off" |

The preference is Codex's own file, rewritten on every toggle, so it stays right when *you*
flip Remote Control from a terminal — which is the thing a value this project remembered for
itself could never do. It is an internal file rather than a documented interface (DEC-063), so
it fails closed: anything unreadable is "no reading", and a future Codex that moves the file
degrades to honest silence instead of a confident "off" on an enrolled machine.

Two things this cannot see, and no surface claims otherwise. **Whether the relay link is
healthy** — a daemon can be up and enrolled and unable to reach OpenAI, and that reads as
**on**; the `link broken` reading now comes only from the enable command's own output, at the
moment of enabling. And **the machine's name**, which the settings file does not carry, so only
`Pair a phone` and a fresh enable can show it.

The reason "on" is a choice rather than a constant is the same reason `stop` is banned.
`codex remote-control start` reaches a function that, on a host which has not been
bootstrapped, tears down a running managed backend before starting its own. Probing first and
using the daemon-scoped verb when a daemon exists keeps that branch away from a machine with
live panes. It does not make the daemon-scoped verb harmless: as measured above, it restarts
the daemon whenever it changes the preference.

**Every Codex session lives in the daemon now.** `daemon_auto_start` is a stable Codex
feature, on by default, so a plain `codex` launch attaches to the daemon socket when it answers
and **starts the daemon itself** when it does not (measured on 0.162.1: the socket answered
about 0.55 s after the launch). Older releases started an embedded server instead, and a
session launched before Remote Control was on stayed invisible to the phone. Whether a session
that reconnected across an enable is then visible to the phone has not been measured. If one
is not, restart it.

**The pairing code is shown once.** `Pair a phone` mints a short-lived manual code, and both
surfaces display it exactly once: the terminal in a modal that any key dismisses and that no
snapshot ever captures, the bot in a single unforwardable message carrying one client-side `Copy code` button -- which sends nothing to the bot, so it cannot re-send the secret -- and which takes itself out of the chat at your next interaction with the bot.
Nothing stores it, nothing logs it, and nothing here can revoke one — anyone who types it into
the ChatGPT app gets control of this machine until it expires, and a phone that pairs keeps its
access afterwards. Turning Codex Remote Control off is what ends that access. If you lose a
code, mint another; the old one expires on its own.

**Starting the daemon needs OpenAI's standalone Codex install, not the npm package.** The
verbs that *start* one — `codex remote-control start` and `codex app-server daemon start` —
refuse without it (`Error: managed standalone Codex install not found at
~/.codex/packages/standalone/current/codex`), because that fixed path is where the daemon
starts and updates app-server from. The verbs that only flip the persisted preference,
`app-server daemon enable-remote-control` and `disable-remote-control`, work on either
distribution and answer with JSON.

So on a host with the npm package: the reading is `no daemon`, because none is running and
none can be started; pressing *off* succeeds and changes the stored preference; pressing *on*
reads `unreachable`, which is the honest answer for an install that cannot bring a daemon up.
The preference can be set, but nothing will ever serve it, so no phone can reach the machine.
`codex --version` and `codex remote-control --help` both succeed regardless, which is why the
absence shows up only when the toggle is pressed.

Install the standalone distribution if you want this feature:
`curl -fsSL https://chatgpt.com/codex/install.sh | sh`. Note it may place a `codex` on your
`PATH` ahead of an npm one; check `command -v codex` afterwards if the npm build is the one
you want launching sessions.

**Six readings, and three of them are not "off".** `on`, `off`, `connecting`, `no daemon`,
`link broken` and `unreachable`. `no daemon` means nothing is listening, so nothing can say
whether this host is enrolled — the preference outlives the daemon that serves it, which is why
it is not reported as off. `link broken` means the daemon answered and said its own connection
to the relay is broken. `unreachable` means `codex` did not answer at all, which on a host
without it installed is every path at once.

## Antigravity Remote Control

It comes in two kinds, and each has a row in Settings (DEC-198). One is a switch for this computer,
which starts and stops Antigravity's own daemon by `agy remote-control start --session` and `agy
remote-control stop`. The other is the start-connected default above, which connects one session by its
launch argument. Neither needs the other. There is no pairing, and no switch in a session's pane. What each
makes reachable, and how to turn both off by hand, is in the
[runbook](operator-runbook.md#antigravity-remote-control).

## OpenCode 2 control and host pairing

The full contracts are [OpenCode 2 control](workflows/opencode-control.md) (`WF-OC-001` through
`WF-OC-006`). Measured on `opencode v2.5.1`; OpenCode 1 keeps its earlier plugin behaviour and
gains no server, turn markers, remote ask answering, provider queue, interrupt or host
pairing. The acceptance records are `docs/acceptance-2026-12-14-opencode-events.md`,
`docs/acceptance-2026-12-16-opencode-queue.md`,
`docs/acceptance-2026-12-16-opencode-commands-not-routed.md`,
`docs/acceptance-opencode-pairing-scope.md`,
`docs/acceptance-2026-12-17-opencode-shared-service.md` and
`docs/acceptance-opencode-metered-limits.md`.

- **Engine and capability declarations.** OpenCode 2 sessions launch on OpenCode's shared
  background service, which is started when it is stopped. With that service turned off in
  OpenCode's settings, each gets an `opencode serve` this service owns: a loopback ephemeral port, a minted
  `OPENCODE_PASSWORD` in the server and pane environment (never argv), readiness through
  authenticated `/api/info`, a 0600 state record per session and a per-session cross-process lock.
  Server, ask-control and host-pairing factories are declared through the provider's runtime
  descriptor; a v1 or unprobed version gets none of them. A server that cannot be started or
  verified holds the launch (`SERVER_UNAVAILABLE`) rather than opening a second engine. A session
  that already runs keeps its engine after an upgrade. Sessions launched before this
  build on `--standalone` keep pane and relay use but expose no remote request/queue/interrupt
  controls until restarted as a new managed session.
- **Request review and turn outcomes.** A permission ask shows the complete command and any
  persistent grant pattern before Allow once / Always allow / Deny; oversized or unfaithful
  renderings offer only the pane. A form shows every field with paging, option descriptions and
  custom entry, Review/Submit/Dismiss; multi-select and unobserved field types stay pane-only.
  Every press or typed answer re-reads the exact request and displayed payload — a stale or
  changed request refuses by name and never settles a replacement. Request payloads stay in
  memory rather than SQLite callbacks. OpenCode 2 sends completion with bounded final words,
  asks with their question/command detail, and a separate `interrupted` kind; a failed turn ends
  its marker with no notice (terminal failure unclaimed) and no limit kind is reported.
  Conversation marks are written at turn start and completion so a first-turn loss recovers;
  recovery reattaches surviving work and holds on ambiguity, wrong folder, failed record
  write, unreadable sibling or failed probe. An unsent draft is lost with a lost tmux server and
  is not stored or restored (OD-13, 2026-12-16).
- **Relay, provider queue, interrupt and commands.** The local deferred message and OpenCode's
  provider inbox are shown separately and never mirrored. Cancel re-reads id, delivery and whole
  text; because OpenCode answers 204 even for an unavailable or delivered item, a delete's
  success is reported `uncertain`, never cancelled, and replacement is withheld whole with the
  owner's text kept. A `steer` item is never replaced. Interrupt is offered before the stops
  only for a verified running turn bound to its marker start time and reports only the
  provider's own confirmation; it keeps the session running. OpenCode 2.5.1's command route was
  measured and is not routed (no immutable identifier, a project template can shadow a built-in
  name, and a 204 proves neither completion nor a clear composer); a `/` line is refused on the
  provider replacement route, and no surface offers a command row or text-to-command path.
- **Host pairing scope.** Settings shows **OpenCode Remote Control** on both surfaces, with
  `/pair` as the shortcut. The verified reading separates configured state, service
  availability/identity and remote route; disabled, foreign-listener, broken-route and
  unreadable are never shown as off. Pairing is host-wide: a paired
  client can answer and prompt every session on the shared service, managed or not, and the
  original pane follows. It may list a session on a private server, but an answer there settles
  nothing. The action list says both before a link is minted (DEC-169). Stop is refused while managed sessions use
  the service; revocation and route disablement say how many they interrupt. Forwarding a private
  server's password or exposing a public listener is rejected. A local link is labelled local-only, delivered once through the protected path or ephemeral
  console modal, and expires in five minutes; granted client access lasts about 400 days and
  survives stopping/restarting the service. Start/stop, local link, route disablement and client
  revocation are separate actions, each on one press, with stale-reading rejection.
  Stopping is not revocation: route disablement uses `opencode service set remote false`
  (restarting a serving service), and revocation uses `opencode service unset password` then a
  restart, verifying old credentials fail. The product never runs `opencode service set
  password <value>`, never starts a disabled service, never overrides a foreign listener or
  unreadable state, and never runs `opencode pair --remote --yes` without an owner press for that call.
  Internet exposure is on (`REMOTE_EXPOSURE_QUALIFIED = True`, DEC-164) before the disposable-
  host check and revocation receipt; the physical phone demo remains separate
  (OD-3).
- **Opt-in account limits.** `limits.opencode_limits_source` is `off` by default and closed to
  `off|usage-api`, with a shared Settings row that acts on one press and says
  first what the press sets (DEC-169). Off makes no limits
  request; on currently reads `OpenCode limits: withheld, see Settings` and still makes none
  because `METERED_SHAPE_QUALIFIED = False` — one unqualified metered reading was captured on
  2026-12-26 (Go meters only), and the shape remains unqualified/withheld.
  The local session context reader stays read-only on `opencode.db`, and takes the model's
  window from the running shared service's `GET /api/model`, on loopback with its recorded
  password, whatever the switch says; a qualified account reader
  would only ask the already-running shared service's loopback read-only limits route, never
  starting it, copying the Console login or changing provider settings. No OpenCode limit
  screen or terminal stop evidence exists, so no stop/lift is inferred; a simulated lift is
  regression evidence only. The Ollama Cloud plan is an account of its own since
  0.98.0 (DEC-200): its switch is in `[limit_accounts]`, and it reads the key OpenCode
  or Pi stores, else one the owner entered, and calls ollama.com at most once a minute (DEC-170). Before rolling back below 0.97.0, delete that
  table, and below 0.86.0 also turn OpenCode's switch off if it still reads `ollama-cloud`, because older
  versions refuse each. Before rolling back below 0.84.0 finish all managed OpenCode sessions, let the service
  publish an empty roster, then stop the service and console. Run
  `remote-agents install-agent-hooks --provider opencode --prepare-downgrade` with 0.84.0.
  Keep the service stopped and delete `opencode_limits_source`
  from `[limits]` first, and re-run `remote-agents install-agent-hooks --provider opencode`
  with the older version so its generated plugin matches its parser.
- **Doctor and reinstall after upgrade.** Run `remote-agents install-agent-hooks --provider
  opencode` after upgrading, then check `remote-agents doctor --json`: `opencode_plugin` reads
  `OpenCode plugin current`, `OpenCode plugin out of date (run remote-agents install-agent-hooks)`
  or a `not ours` refusal naming the path; `opencode_limits_source` reports `off` or the opt-in
  cost. Both are plain data and do not move `healthy`. A running
  OpenCode 2 server loads the reinstalled plugin by itself (measured 2026-12-17 on 2.5.1). Removal
  (`--remove`) deletes the generated file only when it carries this project's marker and
  restores `opencode.json` byte for byte.
