# A turn ends: finished or paused

Contracts for what the owner is told when an agent's turn ends, on the bot and in the console.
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
