# Project sessions

Draft contracts captured from the implemented source. Human review is still required before
they become canonical. They describe the one route to a session: choose a project, then act on
what its screen shows. What a resume inherits, and its folder and worktree rules, are in
[session-continuation](session-continuation.md).

## WF-PROJ-001 — A project opens on its sessions

- **Entry:** Bot: **Projects** on the keyboard, `/projects`, `/launch` or `/resume` →
  `LaunchResumeScreens._projects_reply`, then a project → `_project_sessions_reply`. Terminal:
  a row of the projects list → `ProjectSessionsScreen`. Both read
  `application/project_sessions.py::project_sessions`.
- **Preconditions:** The project is in the registry and its folder exists.
- **Steps:**
  1. Read the catalogue again. A project that is gone answers "The project is no longer
     available." and offers the way back.
  2. Read the project's listed sessions, by the same rule as the sessions list.
  3. Collect the conversations that listed sessions of any project are known to be in.
  4. Ask every agent installed when the process started for its conversations of this project,
     all at once, each with five seconds (`ANSWER_SECONDS`). The bot shows "Reading the
     project's sessions…" meanwhile. If the read fails it says so and offers Projects.
  5. Leave out the conversations of step 3 and those that cannot be resumed. Merge the rest,
     newest first.
  6. Draw the listed sessions, then **New session**, then the history. On the bot each row is
     one button led by its agent's icon: a session reads `#n · state · age`, with the owner's
     name for it before the state, and a history row `age · description`. The terminal's history
     row reads `agent · age · description`.
  7. Name on one line the agents that did not answer. The bot's title says how many sessions are
     open and how many earlier, and leaves a zero part out; with neither, and no silent agent, it
     says "No earlier sessions".
  8. A long history: the bot shows ten rows with **‹ Newer** and **Older ›**, which turn from a
     row and not from a page number. The terminal draws ten more as the cursor nears the end.
- **Postconditions:** Nothing was started, resumed or stopped. On the terminal the cursor rests
  on **New session**, or on the row it was on before a re-read.
- **Side effects:** As opening the sessions list, the read can correct the state of a session
  recorded as failed or awaiting trust. The bot records which page of projects Back returns to.
- **Invariants:**
  - Both surfaces show the same rows, in the same order, with the same line for a silent agent.
  - A running session whose pane shows a question reads "waiting for input" on its row, here and in
    the sessions list, until a read finds the question gone (`waiting_sessions`).
  - One slow or failing agent costs its own rows only.
  - A history an agent did not answer for is never called empty.
  - A conversation a listed session is known to hold is not listed a second time. One launched
    by an agent that reports no conversation is not known, and may be.
  - No button or row shows a provider's own conversation id.
  - A bot button of the old Launch and Resume screens still answers. A list or a step opens the
    project it names, or Projects. An agent still launches. A conversation resumes if this
    process has listed it since it started; else the bot says the button was out of date and
    draws Projects, since that old button names no project to read again.
- **Last verified:** 2026-12-22 against commit `6383b632`

## WF-PROJ-002 — A new session starts from its project

- **Entry:** **New session** on a project's screen. Bot: `launch.agents`, then an agent
  (`launch.profile`) → `LaunchResumeScreens._launch_reply`. Terminal: `ProfilesScreen.choose`.
- **Preconditions:** The project is still in the catalogue. The agent is available on this host.
- **Steps:**
  1. Draw the curated agents (Claude, Codex, OpenCode, Grok, Pi, Antigravity), with scheduling
     where the host offers it. The bot alone says what permissions each agent would start with,
     and its **Permissions** button lists the agents to choose for one of them; Pi has no line and
     no row (DEC-212, DEC-193). A choice reaches that launch and that agent only. The terminal
     starts each agent with its default from Settings. An agent that cannot be launched says why
     on the terminal.
  2. Choosing an agent launches it. No name is asked for.
  3. Where another session is working in the project, ask first: its folder, or a worktree of
     its own. The bot's agent press spends nothing in that case.
  4. The bot checks the project, the agent and the permission choice again, then claims the
     button, then launches.
  5. The bot answers that the session started, asks a trust question, or says why it did not
     start. The terminal is handed to the session's pane, or prints how to reach it.
- **Postconditions:** At most one new session per press, recorded under the project.
- **Side effects:** A session record, its launch permissions, a pane, and a worktree with its
  branch when that was chosen.
- **Invariants:**
  - **New session** itself starts nothing.
  - The terminal's agent list rests on Back, so a repeated enter launches nothing.
  - A second press of the same bot button is dropped.
  - A failed check claims nothing, so the button can be pressed again.
- **Last verified:** 2026-12-22 against commit `f9e828b4`. The terminal's list with no permission
  row: 2026-12-29 on branch `review-fixes`. Pi: 2026-12-23 on branch `pi-agent`.
  Antigravity: 2026-12-23 on branch `agy-agent`, `tests/live/test_agy_profile.py`.

## WF-PROJ-003 — An earlier session is resumed from the history

- **Entry:** A history row. Bot: `resume.confirm` → `LaunchResumeScreens._resume_reply`.
  Terminal: `ProjectSessionsScreen._resume` → `RemoteAgentsTui.issue_resume`.
- **Preconditions:** The conversation can still be resumed, by the agent its row names.
- **Steps:**
  1. Resolve the row's opaque reference. After a restart the bot reads the project again and
     resolves once more, since an agent resolves only what this process listed. If that finds
     nothing and an agent did not answer, it names the agent and offers **Try again**.
  2. Refuse a conversation that is gone or can no longer be resumed. For one that is gone the bot
     says the button was out of date and draws the project's screen, or Projects. The bot also
     checks the project and the agent.
  3. The bot claims the button. Both surfaces then send one `ResumeCommand`, with the row's own
     agent.
  4. The permission is the current default; Pi has none. The history has no permission choice. A bot button
     drawn before 0.90.0 may carry one, which counts if step 1 finds its conversation.
  5. The bot says whether the press resumed the conversation or found it attached to a session
     already. The terminal goes to that session's pane either way.
- **Postconditions:** One managed session holds the conversation, and the project's history no
  longer lists it. A refusal leaves the screen usable. On the terminal, a resume that was sent and
  did not start rests the cursor on **New session**.
- **Side effects:** As WF-CONT-004: a session record, its permission snapshot and a pane, when a
  session was started.
- **Invariants:**
  - One press resumes, with no agent to choose and no question. The terminal's status line and
    the bot's screen say so before the press.
  - A conversation that Codex's daemon has loaded, and that no managed session holds, is marked before
    the press: "Loaded on Codex's daemon. It may be open in another pane, which would take this
    session's permissions." The bot marks the row with ⚠️ and writes the sentence once above the rows;
    the terminal writes it under each such row. It is a warning and no refusal, because a conversation
    that a pane has left stays loaded too. A daemon that does not answer within two seconds adds no
    warning and holds up no row.
  - A second press of the same bot button is dropped.
  - The bot never says "Resumed" about a session the press did not start.
  - A failed terminal resume is not repeated by a second enter.
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 5, Stage 2): the warning, by
  `tests/unit/application/test_project_sessions.py` and
  `tests/frontend_contract/test_project_sessions_surfaces.py`. Before that: 2026-12-22 against commit
  `6383b632`. Pi: 2026-12-23 on branch `pi-agent`, on the
  real Pi 0.85.1: `pi --session` in the folder its session file records. Antigravity: 2026-12-23 on
  branch `agy-agent`, `tests/live/test_agy_profile.py`: `agy --conversation` in the folder that its
  own list records.

## WF-PROJ-004 — A typed step keeps the keyboard

- **Entry:** Bot only. **Search** or **Add project** on the projects list, and every other step
  that reads typed text (`_TEXT_ENTRY_ACTIONS`) →
  `PrivateBotBoundary._begin_guided_text_entry`, then `PrivateBotBoundary.text`.
- **Preconditions:** The press or message is the owner's, in the owner's private chat. No other
  typed step is suspended.
- **Steps:**
  1. At service start, before polling, send the navigation keyboard once and silently. If
     Telegram refuses or asks to wait, the start goes on and the next press sends it.
  2. Draw the question in the live view, with a **Cancel** button. Send no message.
  3. Read the owner's next text as the answer, quoted from the question or not. A reply to some
     other message is not the answer.
  4. Refuse a wrong value by drawing the question again with the reason.
  5. On a good value, draw the result, close the step, then remove the typed message.
  6. **Cancel**, `cancel` or `back` returns to the screen the step was opened from.
  7. A keyboard label opens its screen and suspends the step. The next screens offer **Return to
     input** and **Cancel input**. `=` before a label enters it as text.
- **Postconditions:** The step is answered, cancelled or suspended. The keyboard is still there.
- **Side effects:** The open step is stored, so it survives a restart. A finished answer does
  what its step is for.
- **Invariants:**
  - The bot sends one reply markup only, the navigation keyboard. It never sends `ForceReply` or
    `ReplyKeyboardRemove`.
  - The keyboard is two rows of two on every host: Sessions and Limits, then Projects and Settings, each
    behind its mark and none in a colour. A label opens its screen with its mark or typed without it.
  - A screen Telegram refuses to draw loses neither the typed answer nor the step.
- **Last verified:** 2026-12-22 against commit `f9e828b4`
