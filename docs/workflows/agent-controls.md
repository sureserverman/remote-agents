# Agent controls

Contracts for six controls: an agent's permissions at launch, which Pi does not have; an agent's
default model and effort, which every agent has; Interrupt, which every agent has; a `/`
command, which OpenCode does not take; a message into a running turn, which OpenCode, Codex and
Pi take; and Compact, which OpenCode and Codex have. What each agent has and lacks is in [the parity page](../agent-parity.md). Human review is
still required before these become canonical.

## WF-CTRL-001 — Choose an agent's permissions

- **Entry:** Settings → Launch permissions → the agent, for its default, on the bot and on the
  terminal. The agent choice behind `New session`, for one launch, on the bot only (DEC-212). A
  running session's detail offers `Permissions` for an agent that declares a live choice
  (WF-CONT-006).
- **Preconditions:** The agent's descriptor declares `permission_presets` and exactly one way to say
  them: `launch_permissions`, `server_permissions` or `thread_permissions`.
- **Steps:**
  1. Settings draws one row per agent with its default. A choice the agent has no equivalent for is
     not drawn, and the row names it (OpenCode and Antigravity have no "Approve for me"). An agent with no permission
     modes (Pi) has no choice: the bot's page has a line, and the terminal a row, saying that it runs
     with the access Pi gives.
  2. The bot's agent choice offers a permissions row for each agent, and none for Pi. A pick is for the next launch of
     that agent only. No pick means the default that the list shows, also when it was changed since.
     The terminal's agent choice offers none. A launch there takes the default as it is when the
     launch starts, and one that cannot be read starts nothing.
  3. The choice is saved with the session before anything starts.
  4. It reaches the agent its own way. Claude, Grok and Antigravity get launch arguments. OpenCode's session
     gets its rules from the server, which are read back before the pane opens. Codex's thread is set
     on its daemon once the pane has said which conversation it shows (DEC-207). After `/new` or
     `/resume` the service asks again, with one `!` line in the empty, idle pane, and then gives that
     conversation the same permissions.
  5. A running session's mode is changed by WF-CONT-006, only for the choices its agent declares
     live. An agent declaring none (Antigravity) offers no live choice and its page says to change
     it in the pane; Pi has no permission modes.
- **Postconditions:** The session's detail names the choice it was started with, or says where to
  change it when the agent offers no live choice. The default is as it was.
- **Side effects:** One write to `config.toml` for a default. The session's own record for a launch.
- **Invariants:**
  - Full access is picked by name, never reached by stepping through another setting.
  - A pick for one agent never reaches another.
  - OpenCode rules that do not read back as sent open no pane.
  - Codex is given no permission argument at launch (DEC-139).
  - An agent with no permission modes is never drawn with a choice, and a pick for it is refused.
  - The detail says what was asked for at launch. A change made inside the agent is not seen,
    except that a Codex pane now shows another conversation (DEC-207), and that picking a mode
    for a running Claude, Grok or OpenCode session reads the session first (DEC-208).
  - While a Codex pane is still to be asked (it is busy, or holds a draft or a dialog), nothing is
    set, the page says it waits for an empty, idle pane, and Codex's own settings hold in the new
    conversation. A pane that was asked and did not answer is said on the page with the reason.
  - A Codex started by hand in the same folder is given nothing, and takes nothing from the session.
  - A Codex conversation a pane has left is still that session's to go back to, also beside another
    session in the folder. Another pane there may open it too, also after that session was closed.
    Its first turn, each time, makes the service ask again. Until the panes have answered, neither
    page offers a control, and a busy one does not keep the other waiting. A pane that said a
    conversation was not its own is asked once more when that conversation runs again after the
    answer, so one that it opens later is found.
  - A live mode change by a stepper is made by guarded steps on an idle, empty pane only.
    Nothing is typed into that pane until the change ends, and one that stops halfway ends on the
    stricter of its two modes (DEC-208). A message sent to it meanwhile waits, and the bot says that it
    is sent when the change ends. One thing is still typed there: a press on Claude's or Grok's Remote
    Control types its command while the change is held, and Interrupt and Stop press their keys. Full access is never a live choice for Claude or Grok. Codex and OpenCode offer the live
    choices their descriptors declare, including Full access.
- **See also:** WF-CONT-001 and WF-CONT-002 for storage and inheritance, WF-CONT-006 for a change on a
  running session, DEC-191, DEC-193, DEC-196, DEC-204, DEC-207, DEC-208.
- **Last verified:** 2026-12-29 on branch `review-fixes` (console polish, Stage 3): the pick for one
  launch is the bot's, by `tests/unit/adapters/tui/test_launch_list_has_no_permission_rows.py` and
  `tests/frontend_contract/test_permission_presets.py`. Before that: the same day and branch (review
  fixes, Stage 2): Codex's permissions
  reach only the conversation the pane has proven, by
  `tests/integration/test_codex_conversation_ownership.py`,
  `tests/unit/application/test_thread_rebinding.py` and `docs/acceptance-codex-rebinding.md`. Before
  that: 2026-12-28 on branch `backlog-sweep` (backlog-sweep Sub-plan 4, Task 5.3):
  per-agent live mode changes and the page's "change it in the pane" for Antigravity, by
  `tests/architecture/test_live_permissions_are_declared.py`,
  `tests/frontend_contract/test_permission_presets.py` and the four measured records. Before
  that: 2026-12-22 on branch
  `agent-controls` (project-first Sub-plan 6, Stages 1 and 4), by the tests of both surfaces and the
  records it cites: `docs/acceptance-2026-12-21-opencode-permission-rules.md`. Pi: 2026-12-23 on
  branch `pi-agent`, by the tests of both surfaces. Antigravity: 2026-12-24 on branch `agy-agent`,
  by the same tests and `tests/integration/test_launch_permission_arguments.py`.

## WF-CTRL-002 — Interrupt a running turn

- **Entry:** The session's screen on the bot, or its detail on the terminal → `Interrupt` and, for a
  control that declares `interrupts_subagents`, `Interrupt all`: beside it on the terminal, behind
  `⋯ More` on the bot (DEC-229).
- **Preconditions:** The session is RUNNING, a turn is known to be running, and when it started is
  known. Otherwise the button is not drawn. For Codex both come from its daemon and the pane must
  read busy, not a dialog: the turn is looked up in the conversation the pane itself said it shows
  (DEC-207). While the pane is still to be asked there is no button.
  For the others the start comes from the agent's hook (OpenCode's plugin), so without their hooks
  installed there is no button. `Interrupt all` is drawn only for a RUNNING session whose agent's
  control declares `interrupts_subagents` and whose family is at work (`at_work`: the session or a
  subagent of it), even when the session's own turn has ended.
- **Steps:**
  1. The button is bound to the turn it was drawn for.
  2. A press reads the turn again. Another turn, or none, is refused.
  3. One key (`Esc` for Claude, Pi and Antigravity, `Ctrl+C` for Grok) or one request (Codex, OpenCode) is sent.
  4. Claude, Grok, Pi and Antigravity are watched until the screen or the hook shows that the turn
     ended. Antigravity's hook says nothing of a cancelled turn, so its screen alone shows it. Codex's daemon
     and OpenCode's server answer for themselves. The answer says what happened.
  5. `Interrupt all` is a second action beside `Interrupt` for such a control (DEC-203). One press
     ends the session's turn and every running descendant by `parentID` — never a same-folder
     sibling — and reports how many conversations ended, or that nothing was running. The press
     is bound to the family its row showed; if another family is at work it is refused. Its
     shared label names the cost: it drops queued messages.
- **Postconditions:** The turn has ended and the session is open, or the answer says why nothing was
  sent, or that it was sent and not confirmed. After `Interrupt all`, the session and every subagent
  have ended and the answer gives the count or says nothing was running.
- **Side effects:** Claude starts a message queued in it at once. Claude interrupted before its first
  output puts your message back in its input. OpenCode's `Interrupt` ends the turn of the session's own
  conversation and leaves its queue waiting; a subagent it started may work on. `Interrupt all` ends
  that turn and every subagent of it too and reports the count; its label warns that queued messages
  are dropped: a steering message or a message that starts a turn is lost, while a `queue` item behind
  a running parent turn stays in the inbox (DEC-203). A permission question that Codex or OpenCode was waiting
  on ends with the turn. Messages waiting in Pi or Antigravity go back into the box, unsent. A command
  that Antigravity runs in the background goes on. A press while Pi waits
  to try the model again, or shortens the conversation by itself, ends that wait; a message
  the owner had typed into Pi behind it is then sent.
- **Invariants:**
  - Sent once, never repeated.
  - A press whose turn's start time has changed since the button was drawn is refused. A message queued
    in Claude that starts under the same time cannot be told apart.
  - No key is sent to a pane whose program is not verified, onto a question or the Remote Control
    menu, or over a draft the key would delete. A `/` menu open in Pi, and a list of
    commands or files or shell mode in Antigravity, count as such a menu. One open in Claude is not looked for: the key is expected to go to it, and the press is
    then answered "not confirmed".
  - "Interrupted" is said only when the turn was seen to end, or its daemon or server said so. A press
    that ended a wait of Pi's own is answered "not confirmed".
  - For Codex only a turn of the conversation the pane has proven is ended. A Codex started by hand in
    the same folder is never interrupted, and two sessions in one folder each keep their own
    (DEC-207).
  - `Interrupt all` is offered only for a declaring control with family work, is bound to the
    family it drew and refuses another, leaves a same-folder sibling alone, and is a separate
    action: plain `Interrupt` keeps its one-conversation behaviour and queue (DEC-203).
- **See also:** DEC-177, DEC-191, DEC-203, DEC-207; the runbook's "Interrupting a turn".
- **Last verified:** 2026-12-27 on branch `backlog-sweep` (backlog-sweep Sub-plan 3, Task 2.4):
  `Interrupt all` and its label, count and queue cost, by
  `tests/unit/adapters/agents/opencode/test_control.py`,
  `tests/unit/application/test_session_interrupt.py`,
  `tests/frontend_contract/test_interrupt_surfaces.py`,
  `tests/frontend_contract/test_one_press_acts.py`, both surfaces' interrupt unit tests and
  `docs/acceptance-opencode-interrupt-all.md`. Before that: 2026-12-27 on branch `backlog-sweep`
  (Task 1.4): the Codex conversation the pane runs now and its two mark bounds, by
  `tests/unit/adapters/agents/codex/test_turn_interrupt.py`,
  `tests/unit/application/test_session_interrupt.py`, `tests/live/test_codex_present_conversation.py`
  and `docs/acceptance-codex-present-conversation.md`. Before that: 2026-12-22 on branch
  `agent-controls` (project-first Sub-plan 6, Stage 2):
  `docs/acceptance-2026-12-21-claude-interrupt.md`, `docs/acceptance-2026-12-21-grok-interrupt.md` and
  `docs/acceptance-2026-12-21-codex-interrupt.md`, and the tests of both surfaces. Pi: 2026-12-23 on
  branch `pi-agent`, `docs/acceptance-pi-screens.md` § Interrupt. Antigravity: 2026-12-24 on branch
  `agy-agent`, `docs/acceptance-agy-screens.md` § Interrupt.

## WF-CTRL-003 — Send a `/` command

- **Entry:** A message that starts with `/`, sent to a session from the bot; a schedule's message.
  To compact an OpenCode or Codex session no command is needed (WF-CTRL-006).
- **Preconditions:** The session is RUNNING and idle, its input is empty, and its agent declares a
  command menu that can be read (Claude, Codex, Grok, Antigravity), or that a pasted command opens
  none (Pi).
  OpenCode declares neither and refuses before anything is typed. In Codex the session's permissions
  are in place: a command waits for them as a message does (WF-CTRL-005).
- **Steps:**
  1. The text is pasted into the agent's input, whole. That holds too where the agent takes a plain
     message another way: Pi's extension and Codex's daemon would hand a command over as plain text.
  2. The screen is read. `Enter` is pressed only when the menu's marked entry is exactly the command
     that was typed, or when a command with arguments has closed the menu. Codex opens a second menu
     for some arguments; its marked value has to be the one typed.
     In Pi it is pressed only when no menu is drawn.
  3. Otherwise nothing is run, and the answer says that the text is waiting in the session's input.
- **Postconditions:** The command ran as typed, or it did not run.
- **Side effects:** A command that opens a panel, such as Codex's `/status`, runs and is answered "not
  confirmed". The panel stays open until `Esc` is pressed in the session.
- **Invariants:**
  - `Enter` never runs an entry the owner did not type.
  - A menu that cannot be read counts as one that disagrees.
  - A bare command with more lines under it is not run in Codex, which would drop those lines.
  - A message that starts with `!` is always refused.
- **See also:** DEC-099, DEC-103, DEC-176, DEC-215, DEC-217, DEC-236.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 5, Stage 2): the wait, by
  `tests/unit/application/test_message_delivery.py`. Before that: 2026-12-22 on branch `agent-controls` (project-first Sub-plan 6, Stage 3): on a
  private Codex 0.179.0 with a stand-in model, and by the relay tests. Pi: 2026-12-23 on branch
  `pi-agent`, on the real Pi 0.85.1 with a stand-in model. Antigravity: 2026-12-24 on branch
  `agy-agent`, `docs/acceptance-agy-screens.md` § Command menu, and by the relay tests.


## WF-CTRL-004 — Set an agent's default model and effort

- **Entry:** Settings → Model and effort on both surfaces: the bot's `Model and effort` page
  and the console's Settings screen. A fresh launch, a rollover successor, or an agent's
  after-launch settings pass reads the stored values when it runs.
- **Preconditions:** The agent's descriptor declares `model_defaults`; an agent with none has
  no row, and the section names it. A model name is typed under the one rule
  `MODEL_NAME_RULE`; an effort is picked from the levels the agent declares.
- **Steps:**
  1. The section lists one model row and one effort row per agent that declares a default.
     Each row shows what is stored or `the agent's own` for `own` (absent means the same).
  2. On the console, Enter on an effort row steps through the agent's declared levels and then
     `the agent's own`; on the bot, one press stores the next level and redraws the row. An
     agent that declares no effort levels (Codex and OpenCode today) has only `the agent's own`
     in that row, and a press stores nothing and says so.
  3. A model row opens a typed entry: the bot's step takes the next message as the name with no
     input box, and the console opens a one-field screen. Both offer `the agent's own` to clear
     the stored name in one press; Back leaves the stored value unchanged.
  4. A typed name is checked by the one rule before any write: at most 100 letters, digits and
     `. _ : / -`, not starting with `-`. A refused name answers with that rule, stores nothing,
     and keeps the entry open. A stored value that breaks the rule is refused at config load
     with its key named.
  5. Settings writes `[models]` and `[efforts]` in `config.toml` as one profile id mapped to the
     stored name or level, or `own`, through `write_config_key`; every other byte is kept.
  6. A fresh launch of an agent that declares launch words adds its model and effort arguments
     after the permission words, each as its own argument. Codex and OpenCode are told after
     launch once by their own settings route (Codex's thread settings; OpenCode's session model
     route). OpenCode creates a conversation only at its first prompt, so a launch that owes a
     default creates it, with no permission rules of its own, before the pane opens; where that
     failed, the default stays owed until the conversation appears, and no automatic prompt
     waits for it. A rollover successor starts on the current default. A resume and a reopen add
     nothing: the conversation keeps its model and effort.
- **Postconditions:** The row shows what was read back from the stored value. The next fresh
  launch or successor uses it; an existing conversation's model and effort are unchanged.
- **Side effects:** One write to `config.toml` per change. A launch passes the stored words, or
  the after-launch pass sends the default once.
- **Refusals:**
  - A typed name that breaks the rule, an effort level the agent does not declare, or an agent
    that declares no default: nothing is stored and the owner is told why.
  - The row's shown value is no longer the stored one: the change is refused, nothing is
    written, and the row is read again.
  - A stored model the program refuses at start: the launch fails with the program's own words
    on the session's page, and the default is kept for the owner to correct.
- **Invariants:**
  - A typed name is checked by one rule shared by both surfaces and config load before it can
    reach a launch line; no value outside the rule is sent.
  - A typed model never adds an argument joined into one string; each word is its own argument.
  - Codex's launch line stays plain (DEC-139): its default is told after launch through its
    daemon.
  - A resume takes no model or effort default; only a fresh launch or successor does.
  - An agent that declares no default has no row, and the section names it.
  - Codex and OpenCode declare no effort levels from their record, so only a model default can
    be stored for them; an effort write is refused without touching config.
- **See also:** [WF-SET-001](settings.md), [WF-CONT-001](session-continuation.md),
  [WF-CONT-002](session-continuation.md), [WF-CONT-004](session-continuation.md),
  [WF-CONT-007](session-continuation.md); DEC-085, DEC-088, DEC-091, DEC-122, DEC-133, DEC-139,
  DEC-166, DEC-167, DEC-183, DEC-199, DEC-200, DEC-205; `docs/acceptance-model-defaults.md`.
- **Last verified:** 2026-12-28 on branch `backlog-sweep` (backlog-sweep Sub-plan 5, Task 3.4):
  `tests/frontend_contract/test_model_settings_surfaces.py`,
  `tests/unit/application/test_model_defaults.py`, `tests/unit/test_config.py`,
  `tests/integration/test_launch_model_arguments.py`,
  `tests/live/test_model_default_launch.py` and `docs/acceptance-model-defaults.md`.

## WF-CTRL-005 — Send a message into a running turn

- **Entry:** A message the owner sends with **Send message** in the bot, to a session whose agent is
  working. The console sends no messages: there the owner types into the agent's own pane.
- **Preconditions:** The session is RUNNING and its agent's route declares `steers` (OpenCode, Codex,
  Pi) and is ready. The text does not start with `/` or `!`.
- **Steps:**
  1. On Codex a message first waits for the session's permissions. A restarted daemon has forgotten
     them until the service sets them again, and a turn begun meanwhile would run on Codex's own
     configuration. The wait is read off the stored record and the daemon's identity. It lasts at
     most 15 seconds, then nothing is sent (DEC-236). Permissions that are in place add no wait.
  2. The message is sent as any other. The agent's screen, its server or its turn marker says that a
     turn runs, and nothing is sent.
  3. The relay asks `MessageDelivery.steer`, which hands the text to the agent's route for the turn
     that runs. Codex gets that turn's id with it, so a later turn cannot take it.
  4. The reply reads *Sent into the running turn of …*, and says that the message may be lost if that
     turn is interrupted before the agent reads it.
  5. If the turn ended in that moment, Codex and Pi take nothing. The message is sent once more as a
     new one, and the reply is that send's. OpenCode starts a turn with it by itself.
- **Postconditions:** The agent has the message once, in the turn that ran or as a new one. Nothing
  waits for the session. An older message that waited is dropped (newest wins), and the reply says so.
- **Side effects:** Codex cuts an answer it is writing and starts it again with the message. OpenCode
  and Pi read the message after the tool or the answer that runs.
- **Refusals:** The message is held, and the reply names the reason. It goes out when the turn ends,
  or when the change of the permission mode does:
  - the agent has no way to take it: Claude, Grok, Antigravity, or a session whose route is closed;
  - the agent waits for an answer: the text would be read beside it;
  - the message is a `/` command;
  - the session's permission mode is being changed.

  Nothing is sent and nothing is held, and the message has to be sent again, when:
  - Codex's permissions are not back after 15 seconds, also with no daemon running: "this session's
    permissions are not back yet. Send it again";
  - they could not be set at all: the reply says to pick the session's mode first.
- **Invariants:**
  - A message is never both sent into a turn and held.
  - One whose fate is unknown is reported as not confirmed and is not sent again.
  - A message that was already held is kept until the permissions are back.
  - A Codex session just launched, and one whose page says "its conversation is not proven", are sent to
    without that wait: no pick could end it. Such a message may run on Codex's own configuration. While
    the pane is still to answer which conversation it shows, a session that had its permissions waits.
  - Only the owner's new message goes into a running turn. A schedule, a nudge, a rollover's first
    line and a message that was already held wait for an idle session.
- **See also:** [WF-OC-003](opencode-control.md); DEC-099, DEC-104, DEC-203, DEC-207, DEC-208,
  DEC-215, DEC-216, DEC-217, DEC-218, DEC-236; `docs/acceptance-steer.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 5, Stage 2): the wait for
  the permissions, by `tests/unit/application/test_message_delivery.py`,
  `tests/frontend_contract/test_message_route_surfaces.py` and
  `tests/architecture/test_one_message_door.py`. Before that: 2026-12-30 on branch `message-routes` (message-routes Sub-plan 4, Stage 2):
  `tests/unit/application/test_prompt_relay.py`, `tests/frontend_contract/test_steer_surfaces.py`,
  and on the real OpenCode 2.6.7, Codex 0.180.0 and Pi 1.12.0 with a stand-in model,
  `tests/live/test_steer.py`.

## WF-CTRL-006 — Compact a session

- **Entry:** The session's screen on the bot → `⋯ More` → `Compact`, or its detail on the console →
  `Compact`.
- **Preconditions:** The session is RUNNING and its agent declares `compact` (OpenCode, Codex). The
  button is drawn while the agent works too; the press then says that it is busy.
- **Steps:**
  1. One press acts. No question is asked first (DEC-169, DEC-219).
  2. A message that the service is sending to the session goes first. One sent meanwhile waits for the
     press (BL-226).
  3. The agent is looked at: it must be idle, its subagents too, and its pane must show the
     conversation the press would compact. For Codex that is the one the pane has proven (DEC-207).
  4. The agent is asked once, OpenCode through its server and Codex through its daemon.
  5. The answer is one of four sentences: *Compacting*, the session is busy, the conversation could
     not be reached and `/compact` belongs in its pane, or the agent did not confirm.
- **Postconditions:** The agent goes on from a summary of the conversation, and its pane shows the
  compaction. Or nothing was compacted, and the answer says why.
- **Side effects:** The model no longer reads the older messages; this cannot be undone. The summary
  is a request to the agent's model. The context figure falls at once on Codex, and with the next
  answer on OpenCode. OpenCode ends with a "finished" notice, as after a turn. Codex sends none, and
  a message sent to it meanwhile is refused as busy.
- **Refusals:** Nothing is asked of the agent, and nothing is compacted:
  - a turn, a question, another compaction, a subagent or a `!` command of the owner's in Codex runs.
    A Codex conversation reads idle while its subagent works, so those are asked about too. A
    compaction would neither end the subagent nor lose its report (measured);
  - a message on its way to the session does not finish within 20 seconds;
  - the pane shows another conversation, as after `/new`, or which one it shows is not known;
  - the server or the daemon does not answer;
  - the session ended after the button was drawn.
- **Invariants:**
  - Asked once, never repeated, also when no answer came.
  - A conversation the pane does not show is never compacted.
  - *Compacting* is said only when the agent took the request. What came of it is shown in the pane
    alone: right after another compaction OpenCode has nothing to compact, and says so there.
  - A compact and a message of the service's do not meet: neither ends or joins the other.
  - A turn that the owner starts in the pane between the look and the request is not protected: Codex
    ends it, and OpenCode compacts after its next step. The same holds for a message of the service's
    when the press was made on the console, which is another program.
- **See also:** WF-CTRL-003 for the agents that take `/compact` as a message; DEC-169, DEC-207,
  DEC-217, DEC-219; `docs/acceptance-compact.md`, `docs/acceptance-codex-compact-subagent.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 5, Stage 3):
  `tests/unit/application/test_services_compact.py`, and on a private Codex 0.180.0 whose subagent
  worked. Before that: 2026-12-30 on branch `message-routes` (message-routes Sub-plan 4, Stage 3):
  `tests/frontend_contract/test_compact_surfaces.py`,
  `tests/unit/adapters/agents/codex/test_compact.py`,
  `tests/unit/adapters/agents/opencode/test_compact.py`, and on the real OpenCode 2.6.7 and Codex
  0.180.0 with a stand-in model, `tests/live/test_compact.py`.

## WF-CTRL-007 — Read an agent's last answer on the bot

- **Entry:** The session's screen on the bot → `⋯ More` → `Last answer`. The console has no such row: the
  pane is beside its list.
- **Preconditions:** The session is RUNNING. The row is there for every agent.
- **Steps:**
  1. One press acts. No question is asked first (DEC-169).
  2. Codex is asked on its daemon and OpenCode on the session's server, for five seconds at most. The
     conversation must be the one the pane has proven and still shows (DEC-207).
  3. The bot shows the last finished answer. One that does not fit the message is attached as
     `last-answer.txt`.
  4. Claude, Grok, Pi and Antigravity cannot be asked. The bot shows the pane's screen, as Inspect does,
     under "This agent's answer is read from its screen".
- **Postconditions:** The text is in the chat until the next screen replaces it, and nowhere on this
  computer.
- **Side effects:** The agent's words go to Telegram. An attachment cannot be forwarded, and is taken out of
  the chat when its session leaves the screen, unless the service was restarted meanwhile.
- **Failure states:** each has its own sentence, and the last two a button to Inspect:
  - there is no answer yet;
  - the agent could not be reached;
  - it is not certain which conversation the session shows.
- **Invariants:**
  - An answer that is still being written is never shown, nor is one of a turn that failed or was
    interrupted. The one of the turn before is shown then. Thoughts and the output of tools are left out.
  - 500 lines and 128 KiB at most, as for Inspect. The end is kept, and a line says that the beginning is
    cut.
  - The answer is in no file, no log, no Feed line and not in the store.
  - It is sent on a press alone: a notice that moves the screen down does not send it again.
- **See also:** DEC-234, DEC-037; `docs/acceptance-last-answer.md`.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 3), by
  `tests/unit/adapters/telegram/test_inspection.py`, `tests/security/test_last_answer_is_never_kept.py`
  and, with the real Codex and OpenCode and a stand-in model, `tests/live/test_last_answer_live.py`.
