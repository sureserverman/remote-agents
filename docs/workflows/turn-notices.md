# A turn runs, and ends: finished or paused

Contracts for what the owner is told when an agent's turn ends, and what a session's page says while it
runs, on the bot and in the console.
Claude, Codex, OpenCode, Grok and Antigravity say when they paused on their own work. Pi has no such work, by its
documents, so each end of its turn is a finish. Human review is still required before these become canonical.

## WF-TURN-001 — A turn finishes

- **Entry:** An agent's turn ends and none of its own work runs on. Or a paused session's work ends and
  no turn follows.
- **Preconditions:** The session is RUNNING. The agent's hooks are installed, or for Codex its daemon is
  listened to (DEC-222).
- **Steps:**
  1. The agent's hook reports the end. For a Codex session on its daemon, the daemon may report it first.
  2. Within about half a minute the service reads the report. It drops one about a session that has
     stopped since.
  3. The bot sends `Finished its work`, with the agent's last words behind a tap where the agent gave
     them. It takes the place of the session's earlier notice, a "Paused" one too.
  4. The console's Feed gets the same line. The session's row no longer says `paused`.
  5. A message the owner left for this session is typed.
- **Postconditions:** One notice for one end, whichever source told it. The row says `running`, as for any
  session whose program runs.
- **Side effects:** One row in the feed, with one bounded line of the agent's last words (DEC-037).
- **Failure states:**
  - A turn that failed says nothing, unless the session was paused: then it says `Interrupted`, since
    nothing else would end the pause. A Claude usage limit or output ceiling has a notice of its own.
  - The service was down: the reports wait on disk and are told when it is back.
  - A Codex turn that ended while neither the hook nor the daemon was heard is not told.
- **Invariants:**
  - "Finished" is told when the agent says that nothing of its own runs. No timer makes a finish.
  - Of a paused session it is told at least two seconds after that, and only if the agent did not wake
    again: other work may have ended during that very turn. Grok's hooks do not tell of a wake, so its
    pane is looked at. Codex does not wake by itself, so its finish is told at once.
  - An agent that wakes itself sends no notice for the wake, only for how that turn ends.
- **See also:** DEC-031, DEC-104, DEC-222, DEC-230; WF-TURN-002; WF-OC-002 for OpenCode's own events; the
  runbook's table of notice kinds.
- **Last verified:** 2026-12-31 on branch `agent-state` (agent-state Sub-plan 1), by
  `tests/integration/test_paused_turn_hold.py`, `tests/unit/application/test_codex_watch_pass.py` and, with
  the real Claude and OpenCode and a stand-in model, `tests/live/test_paused_turn_live.py`.

## WF-TURN-002 — A turn pauses on its own work

- **Entry:** An agent's turn ends while a shell, a helper agent or another job that it started still runs.
- **Preconditions:** As WF-TURN-001, with the hooks of 7.2.0 or later.
- **Steps:**
  1. The agent reports the end and says what runs.
  2. The bot sends `Paused: 2 shells and 1 helper agent still running`, without a sound. The Feed has the
     same line.
  3. The session's row says `paused` on both surfaces, and leads its note with that line.
  4. The work ends. Claude, OpenCode, Grok and Antigravity then wake by themselves, and that turn ends in WF-TURN-001 or in
     another pause. Where more work ended meanwhile, they wake once more, and nothing is told between. Codex does not wake: the end of the work is the finish.
- **Postconditions:** The session is paused until it does something else. A question from a helper agent is told
  meanwhile, and the pause stands.
- **Side effects:** One row in the feed, with three counts: shells, helper agents, other. No command and
  no description of the work is kept.
- **Failure states:**
  - The work never ends, such as a dev server: the session says `paused` until its next turn ends with
    nothing running. It never says that it finished.
  - A shell stopped by hand in Claude's `/tasks`: Claude reports nothing, so the row stays `paused` until
    the next turn.
  - Antigravity does not say what runs, so its line has no counts. A subagent that ends beside a command
    that still runs says "finished" too early (BL-246).
  - OpenCode's server restarts during a pause: nothing is told until the next turn ends.
  - Codex cannot say what runs: the work counts as over, and the session says "finished".
- **Invariants:**
  - A pause never rings, and moving the menu below it does not ring either.
  - No time turns a pause into a finish.
  - A message the owner left for a paused session is typed after 120 seconds in which the session did nothing else, or
    at its finish if that is sooner. A question that waits stops that count.
- **See also:** DEC-230, which replaced DEC-129's timer; DEC-037; WF-TURN-001; the measurements in
  `docs/acceptance-paused-turns-claude.md`, `docs/acceptance-paused-turns-opencode.md` and
  `docs/acceptance-paused-turns-others.md`.
- **Last verified:** 2026-12-31 on branch `agent-state` (agent-state Sub-plan 1), by
  `tests/provider_contract/test_paused_turn_contracts.py`, `tests/integration/test_paused_turn_hold.py`
  and, with the real Claude and OpenCode and a stand-in model, `tests/live/test_paused_turn_live.py`.

## WF-TURN-003 — The page says what the agent is doing

- **Entry:** The owner opens a session's page while its turn runs.
- **Preconditions:** The session is RUNNING, is not paused and waits for no answer. Its agent tells its
  steps: Claude, Codex, OpenCode, Pi and Antigravity do. Grok does not (BL-251). The hooks, the plugin and
  the extension are those of 7.3.0 or later; for Codex its daemon is listened to (DEC-222).
- **Steps:**
  1. The agent starts a command, a file change, another tool or a helper agent. Its source writes that
     down in the session's own file.
  2. The page shows one line: ``Now: running `make test` (12 s)``, `Now: editing service.py (3 s)`,
     `Now: using Grep (1 s)` or `Now: a helper agent (2 m)`.
  3. A Codex session that keeps a plan has a second line: `Plan: 3 of 7 steps done`.
  4. The step ends, and its line goes. The next one takes its place at the page's next refresh.
  5. The turn ends, and both lines are gone.
- **Postconditions:** Nothing of the step is left. The turn's end follows WF-TURN-001 or WF-TURN-002.
- **Side effects:** On the bot the line is part of the message that Telegram holds, until the page is drawn
  again.
- **Failure states:**
  - No source can be heard: no line, no gap, and nothing else changes.
  - Codex runs a tool that is neither a command nor a file change, such as an MCP server's: no line
    (BL-253).
  - Of two calls at once only the newest is shown.
  - A call that one of Claude's deny rules refuses stays until the next step or the turn's end.
  - After a lost connection to Codex's daemon the plan is unknown until Codex changes it.
- **Invariants:**
  - The line is one line of at most 160 characters, with no control character.
  - A page that asks the owner something shows no step: an agent names a call before it is allowed.
  - A step is in no notice, no Feed line, no log and not in the store.
- **See also:** DEC-232; DEC-037 and DEC-162 for what is kept and how an ask's words are cut; the
  measurements in `docs/acceptance-codex-live-items.md`, `docs/acceptance-opencode-live-steps.md`,
  `docs/acceptance-pi-live-steps.md` and `docs/acceptance-claude-live-steps.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 2), by
  `tests/frontend_contract/test_current_step_surfaces.py`,
  `tests/security/test_current_step_is_never_kept.py` and, with the real Codex, OpenCode, Pi and Claude and
  a stand-in model, `tests/live/test_current_step_live.py`. Antigravity was not run.

## WF-TURN-004 — The page says what the session used

- **Entry:** The owner opens a session's page, on the bot or in the console.
- **Preconditions:** The agent states what a session used: Claude, Codex, OpenCode and Pi do, Grok and
  Antigravity do not. Pi does with the extension of 7.4.0 or later.
- **Steps:**
  1. The agent's own figures of this conversation are read, with its helper agents'.
  2. The page shows one line: `Used: 412k in, 38k out · $1.84`.
  3. Codex states no cost: `Used: 412k in, 38k out`. Claude calls its cost an estimate: `~$1.84`.
- **Postconditions:** None. The line is a fact of the page and no notice.
- **Side effects:** None.
- **Failure states:**
  - The agent has stated nothing yet, or the session never started: no line.
  - It is not known which conversation the session holds: no line, since the folder's newest may be another
    session's. Claude's hook names it at the first prompt, Codex's pane soon after the start.
  - Its figures cannot be read: no line, and the rest of the page is as it was. For Codex and OpenCode the
    context line comes from the same file, and goes with it.
  - For a moment after Claude's `/clear` the old cost can stand beside the new tokens.
  - Helpers of a Codex conversation older than 30 days are not in its total.
- **Invariants:**
  - *In* is what the model read for the first time: cache writes with it, cache reads not. *Out* is all it
    wrote, reasoning included. That holds for every agent.
  - A cost is the agent's own figure. None is worked out here, and a cost of zero is not drawn.
  - Both pages draw the same line.
- **See also:** DEC-233; WF-TURN-003; the sources in `docs/acceptance-session-spend.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 3), by
  `tests/frontend_contract/test_session_spend_surfaces.py` and
  `tests/provider_contract/test_session_spend_contracts.py`.

## WF-TURN-005 — The page says when a Claude session was last active

- **Entry:** The owner opens a Claude session's page, on the bot or in the console.
- **Preconditions:** `[telemetry] port` is set, the service listens on it, and the session was launched or
  resumed after that. The owner's own settings send Claude's events nowhere else.
- **Steps:**
  1. Claude tells the service on this computer of each tool call, request and answer.
  2. The service keeps the last event's name and time, the tool's name, and the sums of tokens and cost.
  3. The page of a busy or paused session shows one line: `Active 4 s ago`.
  4. Where our hook has named no step, an allowed tool call is the step: `Now: using Grep (1 s)`.
  5. The `Used:` line takes the export's figures, unless they are lower than the transcript's.
- **Postconditions:** What is kept goes when the session ends.
- **Side effects:** On the bot the line is part of the message that Telegram holds, until the page is drawn
  again.
- **Failure states:**
  - No port is set, or the service does not run: sessions launch without the export, and there is no line.
  - Another program holds the port: the same, one line in the service's log, and `doctor` names the port.
  - The service restarts during a turn: the line is old until the next event.
  - One long command or answer: nothing is sent while it runs, so the time grows. After ten minutes the line
    goes.
- **Invariants:**
  - The service listens on 127.0.0.1 alone, and nowhere without a port.
  - A request without the token of a live session changes nothing.
  - No prompt, answer, command, path or account id is kept or logged.
  - A session that waits for the owner, or that stands idle, has no such line.
  - The line is no notice and decides nothing.
- **See also:** DEC-235; WF-TURN-003 and WF-TURN-004; the measurements in
  `docs/acceptance-claude-telemetry.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 4), by
  `tests/frontend_contract/test_last_active_surfaces.py`, `tests/security/test_telemetry_receiver.py` and,
  with the real Claude and a stand-in model, `tests/live/test_claude_telemetry_live.py`.
