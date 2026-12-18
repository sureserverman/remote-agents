# Plan demo — 2026-12-18-backlog-sweep-sub-01-one-press-plan

Environment: (see below)

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

Setup (all outcomes): throwaway HOME /tmp/claude-1000/s/964768819984/scratchpad/demo-home-26d8fc0a with dev/infra/demo, projects-registry.yaml and .config/remote-agents/config.toml as the brief says. Two additions were needed: the brief's config alone stops the tui with `root has unknown or missing keys: ['limits']`, so config.toml is config/remote-agents.example.toml with its three paths pointed at the throwaway HOME; and the registry entry needed `added: 2026-12-18` before the project was listed (see m2); console run as `HOME=<home> tmux -L ra-demo-26d8fc0a new-session -d -s demo -x 150 -y 50 "env -u TMUX HOME=<home> .venv/bin/python -m remote_agents tui ..."`, read with capture-pane (-e for the highlight colour), typed with send-keys.

# Stage 1

## Outcome 1
> Works: F6, or "Fresh session" on the bot, opens the fresh session at once; the result names the folder and the permissions it started with, and that the original closes when both are ready
Verdict: not shown here
Evidence: needs: a logged-in agent session on the owner's host (and the owner's phone for the bot half). Seen here only: F6 on the dashboard with no session running answers `Display the session you want to replace first.` and opens nothing.


## Outcome 2
> Works: Reconnect closes and reopens the stuck pane at once; the stuck notice already says unsent typing is lost
Verdict: not shown here
Evidence: needs: a stuck pane of a logged-in agent session on the owner's host (bot half: the owner's phone on the upgraded service).


## Outcome 3
> Works: the Remote Control press reads the pane and flips it; the result says which way it went
Verdict: not shown here
Evidence: needs: a logged-in agent session on the owner's host (bot half: the owner's phone on the upgraded service).


## Outcome 4
> Works: force stop still asks first, with Cancel under the cursor
Verdict: not shown here
Evidence: needs: a logged-in agent session on the owner's host. Seen here only: F9 on the tui dashboard with no session does nothing.


## Outcome 5
> Fresh on a session whose folder was removed → it opens in the project folder and the result names the folder that is gone
Verdict: not shown here
Evidence: needs: a logged-in agent session on the owner's host whose folder is then removed.


## Outcome 6
> A Remote Control press on a pane that cannot be read → it turns it on, never off, and says the reading failed
Verdict: not shown here
Evidence: needs: a logged-in agent session on the owner's host whose pane cannot be read.


## Outcome 7
> A second tap on the same Reconnect button → nothing more happens
Verdict: not shown here
Evidence: needs: a stuck agent session on the owner's host and the owner's phone (the button is a bot button).


# Stage 2

## Outcome 8
> Works: a limits row moves to its next value at once; the value's label says what it reads and where it calls
Verdict: holds
Evidence: Settings (F2) row, before: `Claude limits source · status line` / `A press sets: usage API (reads your Claude credential, calls Anthropic)`; config.toml line 31 `claude_limits_source = "status-line"`.
One Enter on the row, no dialog: header `Claude limits source is now usage API (reads your Claude credential, calls Anthropic).`; row `Claude limits source · usage API (reads your Claude credential, calls Anthropic)` / `A press sets: status line`; config.toml `claude_limits_source = "usage-api"`.
One more Enter: header `Claude limits source is now status line.`; config back to `"status-line"`.
The other limits rows carry the same labels: `OpenCode limits · off` / `A press sets: on (reads the OpenCode service, which calls opencode.ai; unqualified, so withheld)`; `Cursor limits · off` / `A press sets: on (reads your Cursor login, calls Cursor; then Grok's usage command)`. Those two were not pressed (OpenCode reaches the host's shared service; Cursor's runs Grok's command).


## Outcome 9
> Works: the Codex host's Remote Control turns on or off at once; the screen that offers it says the daemon restarts and running Codex sessions lose their conversation
Verdict: not shown here
Evidence: The screen half holds. `h` on the dashboard opens Settings with the cursor on this row, and the row reads: `Codex Remote Control · unreachable` / `Remote Control on: Turning it on enrols the whole machine with the relay. The Codex daemon restarts, so Codex sessions already running reconnect but lose the conversation they are in. Restart one your phone cannot reach afterwards.` / `Remote Control off: Turning it off unenrols the whole machine, so a paired phone stops reaching any Codex session on it. The daemon restarts, so an attached Codex session loses the conversation it is in; the pane itself survives.`
The press was not made (OD-23). needs: the owner's host, with the owner choosing to restart the Codex daemon.


## Outcome 10
> Works: each OpenCode pairing action runs at once; the action list says what each one does to the host and to running sessions
Verdict: not shown here
Evidence: Enter on `OpenCode Remote Control · port held by another process · local only` showed only a notice, no action list: `Something other than the recorded OpenCode service is listening on the fixed port; it is not used or trusted. Host scope: a paired client can see every OpenCode session on this host. It can answer and send prompts to each one on the shared service, where new managed sessions run. A session on a private server may be listed, but an answer sent there does nothing.` The throwaway HOME has no record of the host's service, so the real listener reads as foreign and no pairing action is offered. needs: the owner's host with its OpenCode service in a readable state, and the owner choosing to press a pairing action.


## Outcome 11
> Works: a schedule's Delete removes it at once
Verdict: holds
Evidence: Dashboard › demo › `Schedule a session` › claude › `Tomorrow at 09:00` › `Once` › message `demo schedule message` › `Save this schedule` → notice `Scheduled: claude · demo · once 19 Dec 09:00 · next tomorrow 09:00`.
`All schedules` lists `claude · demo · once 19 Dec 09:00 · next tomorrow 09:00  —  demo schedule message`; choosing it shows the schedule's name as the header and `Pause` / `Delete` / `Back`.
One Enter on `Delete`, no dialog: header `Deleted.`, list `No schedules yet. Choose Schedule a session on a project to make one.`; `sqlite3 'file:<db>?mode=ro' 'select count(*) from schedules'` → `0`.


## Outcome 12
> A pairing press made against an older state of the service → refused as stale, and the list is redrawn
Verdict: not shown here
Evidence: No pairing action list was reachable here (see Outcome 10), and a pairing press is out of bounds (OD-23). needs: the owner's host, a pairing list drawn and then the service's state changed before the press.


## Outcome 13
> A limits press whose write the config file refuses → the row shows the unchanged value, as today
Verdict: holds
Evidence: As briefed, `chmod 444 config.toml`, then one Enter on `Claude limits source · status line`: the write was **not** refused. Header `Claude limits source is now usage API (...)`, config now `"usage-api"`, file size 3471 → 3469, mode still `-r--r--r--`. The writer replaces the file through the writable folder, so a read-only file does not stop it (see Minor finding m1).
To make the write fail by the same route, `chmod 555 .config/remote-agents` (config.toml md5 b1a91646… before), then one Enter on `Claude limits source · usage API`: notice `Claude limits source could not be changed; it is still usage API (reads your Claude credential, calls Anthropic).`; row still `Claude limits source · usage API (...)` / `A press sets: status line`; md5 unchanged b1a91646…. Folder restored to 700, one more press set it back to `status line`.


# Stage 3

## Outcome 14
> Works on the bot: an old "Fresh session…" or other opener button now acts at once
Verdict: not shown here
Evidence: needs: the owner's phone on the upgraded service


## Outcome 15
> Works on the bot: an old "yes" button under a question still acts, or says its state is stale
Verdict: not shown here
Evidence: needs: the owner's phone on the upgraded service


## Outcome 16
> Works: on the real console, F6 opens a fresh session with no modal and F9 still asks
Verdict: not shown here
Evidence: needs: the owner's real console (`remote-agents console`) with a logged-in agent session on the owner's host. Out of bounds here (OD-23 allows only `remote-agents tui` and no agent start). Seen in the tui only: F6 with no session → `Display the session you want to replace first.`, no modal; F9 with no session → nothing.

# Findings

Blocking: none. No Outcome shown here fails; no crash; every press made gave the user a result.

Material: none.

Minor:
- m1. Outcome 13 as briefed: a `chmod 444` config.toml does not make a Settings write fail. The write goes through the folder and replaces the file, keeping mode 0444. The owner's read-only mark is silently overridden. The refusal path itself works (shown with a read-only folder).
- m2. Pre-existing, outside this plan: a registry entry without `added:` (as the brief's recipe wrote it) makes the dashboard show `Projects 0` and `No project matches that filter.` with an empty filter. Nothing says the registry failed to read.
- m3. The `status line` value of `Claude limits source` and the `off` values carry no "reads / calls" text, only the opt-in values do. Arguably fine, since they read nothing new.

Residuals (not shown here): Outcomes 1–7, 9 (press), 10, 12, 16 need a logged-in agent session, the owner's real console, or a host-wide daemon press; 14–15 need the owner's phone.

Environment: tmux server `ra-demo-26d8fc0a` session `demo` ended with kill-session (server gone); throwaway HOME deleted. No agent started, no `serve`, no bot token, owner's HOME untouched.
