# Answering a permission ask

Contracts for what happens when an agent asks for permission, or asks a question of its own, and the
owner is not at its pane.
Claude, Codex, OpenCode, Grok and Antigravity have it. Pi asks for no permission (DEC-193). Human review is still
required before these become canonical.

## WF-ASK-001 — Answer from the bot

- **Entry:** The "needs your input" notice → `Allow once`, `Deny`, or `Always allow` where the agent
  offers a lasting grant (OpenCode only). The session's page on the bot has the same answers. For Codex
  and OpenCode the session's page on the console has them too (DEC-220). A question of Codex's or
  OpenCode's own is asked on the notice, with a button for each option and `Type your own answer` where
  the agent takes one (DEC-229). The session's page answers it too: `Answer question`. A wait of a Codex session on its
  daemon may be told by the daemon, with its kind, though Codex has not yet been allowed to run this
  project's hooks (DEC-222).
- **Preconditions:** The session is RUNNING, its agent waits on a request that can be read, and all of
  it can be shown. Otherwise there are no buttons. A request that was read and cannot be shown whole
  says so; one that cannot be read adds nothing to the notice. Claude, Grok and Antigravity need their
  hooks. A Claude helper agent's question is answered from the bot only while the service has
  acknowledged its hook, which it does only for a question that the bot would show with its answers:
  the notice says a helper agent asks and that it waits 30 seconds, and its two answers are shown for
  that wait. Any other question of a helper is asked in the pane, and the notice says to open it. Codex needs a session on its daemon and addresses the
  conversation the pane itself said it shows (DEC-207); while the pane is still to be asked there are
  no buttons.
- **Steps:**
  1. The agent asks. Its pane shows its own question meanwhile, except a Claude helper agent's,
     whose question Claude draws only after its hook has left.
  2. The notice shows the action and the whole request, then the buttons. `Always allow` is there only
     when what it would permit can be shown whole; the notice says what that is, unless it is the very
     request above it. For a Claude helper
     agent it says a helper agent asks and that it waits 30 seconds. An OpenCode request for a
     file edit names the file and not the new text, so the notice does too. For Codex the action is one
     of three. A command is shown whole. A file edit is shown as every file it adds, changes, deletes
     or moves, with its line counts, whether it replaces a file that is there, and `OUTSIDE THE PROJECT`
     where that holds. Wider permissions are shown as the network and each folder, and that they last
     until the turn ends.
  3. A press is checked: the owner, this chat, this message, this ask, and not used before.
  4. The request is read again and compared with the one that was shown. Any difference sends nothing.
     Where several Claude helper agents ask, the one that was pressed is read, not the newest.
  5. The answer goes the agent's own way: Claude's waiting hook prints it, Codex's daemon and
     OpenCode's server are told, and Grok's or Antigravity's card gets the number beside the answer.
     For a Claude helper the answer is written under that helper's own asker name.
  6. The notice says what came of it, and the buttons go. They stay if the agent could not be reached.
     If another question is reported before the answer is through, its notice replaces this one and says
     nothing of this answer. When a Claude helper agent's 30-second wait ends unanswered, the notice
     loses its buttons and says the question is in the pane.
  7. A question shows its first field, `question 1 of n` when there are several, every option and what
     each means. Where one option is the whole answer, a press sends it and the notice says so. Where
     there is more to ask, or the owner types the answer, the press opens the question on the chat's
     screen with that answer filled in, and the notice goes; the answers are sent from the review there.
     A read that fails there keeps the answers given so far and says so; only an agent that says
     nothing waits ends the question. A review too long for one message is cut, and each cut is marked.
- **Postconditions:** The agent did or did not run what was shown, or the notice says that nothing was
  sent or that the answer is not confirmed.
- **Side effects:** One row that says this ask was answered, with no words of the request. While Claude
  waits, its request is in a file only the owner can read; it is emptied or removed
  afterwards. Antigravity's hook keeps the commands of the current step in such a file
  until the next step or the end of the turn; after a turn that was stopped, until the next one or the
  end of the session. The commands of a helper agent, or of another `agy` that the session runs, stay
  there until a turn ends with nothing left running, or the session ends. The report of the ask waits in another until the service reads it, about half a minute
  while it runs.
- **Invariants:**
  - `Allow once` is for this one time. Only `Always allow` grants anything lasting, and only what the
    notice showed.
  - A question has no answers on the notice when it takes several values, has more than eight options,
    a label over 40 characters, or words that do not fit. The notice then says to open the session, or
    the pane where the session's page cannot answer it either. On the page an option too long for its
    button stands in the message.
  - What cannot be shown whole, or not in its own order, is not answered here. Nor is a command with a
    space between a backslash and the end of a line: it is not seen, and it makes the next line a
    command of its own.
  - One press answers one ask, once, on whichever surface came first. Nothing is sent a second time.
  - A Claude helper agent's question waits in its own asker's file and never replaces the session's
    own question or another helper's ask file.
  - No text is typed and `Enter` is not pressed. Only Grok and Antigravity get a key, and only onto
    that very card.
  - Antigravity's card wraps a command without a mark. The request shown is the command its hook
    noted, only when it is the only command noted, and only while every row of the card is that
    command. So there are no buttons with a second command in the same step, or once a helper agent
    or another `agy` ran a command, whatever it was, until a turn ends by itself with nothing left
    running, or the session ends. A turn that is refused or interrupted does not count, and after a
    helper Antigravity can say that something still runs when nothing does, so it can last for
    several turns. Nor are there while another `agy` that began between two turns holds the session.
    If that one was killed, answer in the pane; then send a message from the bot, or press Interrupt
    while a turn runs: the buttons come back after the next turn that ends by itself. Nor are there
    without a note, on a card that cuts the command, for a command that itself holds a tab or
    another sign that a screen does not show as it is, or after 32 calls in one step or 128 of the
    others: older ones are not kept. The notice then says "Cannot be shown whole here". If a helper
    agent or another `agy` runs a command while a card with buttons waits, the request stays, and a
    press sends nothing. This rests on the hook having noted the call that asks: if it could not,
    and the one command noted wraps to the same rows, that other one would be shown.
  - Answering puts none of the request's words in the journal or the store. The report of the ask does
    keep one shortened line of the command, for the notice and the feed, as before (DEC-098, DEC-162).
  - For Codex the ask is read and answered only in the conversation the pane has proven. The ask of a
    Codex started by hand in the same folder is never answered (DEC-207).
  - The console opens a request with the cursor on the request, at its top, where `Enter` does
    nothing: Allow once is below what it allows. A question opens the same way, and the review of its
    answers opens on the first answer, not on `Submit answers`.
  - An option whose meaning does not fit the bot's message is not offered there, and the page says to
    choose it in the pane.
  - A Codex file edit of more than 20 files, or whose names do not fit, shows as many as it can and
    how many more, and has no buttons. A Codex
    request with a field this version does not know, or whose files Codex did not send, adds nothing
    to the notice.
  - A question of Codex's own is answered as a whole: an option for each of its fields, or typed words
    where Codex takes them. `Dismiss question` closes it with no answer, and the turn goes on.
- **See also:** DEC-192, DEC-207, DEC-220, DEC-229; WF-OC-001 for OpenCode's forms and `Always allow`; the runbook's
  "Answering a permission request from the bot".
- **Last verified:** 2027-01-01 on branch `agent-state` (agent-state Sub-plan 6) for several helpers, a
  helper's question that cannot be shown, and the question's pages, by
  `tests/unit/adapters/agents/claude/test_ask_answer.py`,
  `tests/unit/application/test_ask_answers.py`, `tests/integration/test_self_answered_asks.py` and
  `tests/frontend_contract/test_form_answer_surfaces.py`; no real phone was tried.
  Before that: 2026-12-31 on branch `bot-redesign` for `Always allow` and a question's answers on
  the notice, by `tests/unit/adapters/telegram/test_notice_answers.py` and
  `tests/security/test_ask_answers.py`, with a stand-in for the agent.
  Before that: 2026-12-30 on branch `message-routes` (message-routes Sub-plan 5) for Codex's file
  edit, wider permissions and question, by `tests/live/test_codex_questions.py`,
  `docs/acceptance-codex-questions.md` and `tests/frontend_contract/test_ask_answer_surfaces.py`.
  Before that: 2026-12-27 on branch `backlog-sweep` (backlog-sweep Sub-plan 3, Tasks 1.4 and
  3.4): the Codex conversation the pane shows, by
  `tests/unit/adapters/agents/codex/test_ask_answer.py` and
  `docs/acceptance-codex-present-conversation.md`; the Claude helper's 30-second wait and own
  asker name, by `docs/acceptance-claude-helper-ask.md` and `tests/live/test_claude_helper_ask.py`.
  Before that: 2026-12-23 on branch `bot-answers` (project-first Sub-plan 7), by
  `docs/acceptance-2026-12-21-ask-answers-built.md` for Claude, Codex and Grok with a stand-in
  model, and `tests/security/test_ask_answers.py`.

## WF-ASK-002 — Answer in the pane

- **Entry:** The agent's own question in its pane, on the computer.
- **Preconditions:** None from this project. The question is there with or without the bot.
- **Steps:**
  1. The owner answers in the pane: a command, and for Codex also a file edit, wider permissions or a
     question of its own, whether or not it had buttons on the bot.
  2. The service looks again at what the session waits on, every few seconds at first and then less
     often.
  3. The ask is no longer there: its buttons go, and the notice says "Answered in the pane, or no
     longer waiting here." Of a question it says "Answered, or no longer waiting."
- **Postconditions:** The agent has the pane's answer, and only that one. A Claude helper agent's
  question is in the pane after its 30-second wait ends unanswered, or after 3 seconds when the
  service did not acknowledge its hook.
- **Side effects:** Claude's waiting hook ends without a word; a helper's wait of at most 30 seconds
  ends this way too.
- **Invariants:**
  - The agent takes the first answer, and the later one changes nothing. If the pane's answer lands while
    the bot's is on its way, the notice may still name the bot's.
  - Nothing says which answer was given in the pane, since that is not known.
  - A new question gets a new message, so the phone rings, also when the bot cannot read it. One that
    was only guessed from the pane, or repeats the very words the notice has, may not.
  - A Grok question that is over before the service next looks, normally within half a minute, longer
    after an outage, is not told and leaves no row in the feed. Grok reports a helper agent's request also when it approved it
    itself, and only its pane tells the two apart. A pane that cannot be read is told (DEC-213).
  - While a Grok helper agent's card that was told still stands, further reports ring no second time. One
    of them may be of a question that waits behind that card: it rings when its own card comes and the
    service next looks. A report beside the conversation's own card is a new question, and rings
    (DEC-231).
- **See also:** DEC-213, DEC-220, DEC-231; DEC-189 for the row's `waiting for input`.
- **Last verified:** 2026-12-31 on branch `agent-state` (agent-state Sub-plan 1) for Grok's reports, by
  `tests/integration/test_self_answered_asks.py`. Before that: 2026-12-30 on branch `message-routes` (message-routes Sub-plan 5) for a Codex question
  that the pane answered first, by `tests/live/test_codex_questions.py`. Before that: 2026-12-27 on
  branch `backlog-sweep` (backlog-sweep Sub-plan 3, Task 3.4),
  by `tests/live/test_claude_helper_ask.py`, `docs/acceptance-claude-helper-ask.md` and
  `tests/unit/adapters/telegram/test_ask_notice.py`; before that 2026-12-23 on branch
  `bot-answers`, by the three `*-ask-answer.md` records of 2026-12-21.

## WF-ASK-003 — Press a stale button

- **Entry:** A button on a notice whose ask is over: answered, replaced, or from before the service was
  restarted.
- **Preconditions:** None.
- **Steps:**
  1. The press is matched with the ask that message was drawn for.
  2. The ask is over or another one took its place: nothing is sent to the agent.
  3. The owner is told, or the notice already says it. An old button of any other screen is told *That
     button was out of date* over that screen as it is now.
- **Postconditions:** The ask that waits now, if any, still waits.
- **Side effects:** After a restart the notice gets new buttons if its ask still waits.
- **Invariants:**
  - A press never answers a request other than the one shown above it. One exception is known: Grok
    names no ask, so if a card was answered in the pane and the very same command is asked again, the
    old button answers the new card until its report is read, about half a minute, or longer while Telegram is slow.
  - One message can be untrue: if the session runs one `agy` after another in the background, a press
    may say that the request is no longer waiting while its card still stands. Nothing is sent. Answer
    in the pane.
  - A pane made too small to show Antigravity's whole card keeps the request, unless what is left of the
    card is the end of another command or quotes one. A press then sends nothing
    and says that the question stays in its pane; the buttons work again once the card fits.
  - A press from another person, another chat or another message reaches no agent.
  - A session that has closed is not started again by a press.
- **See also:** DEC-011, DEC-122, DEC-192, DEC-229.
- **Last verified:** 2026-12-31 on branch `bot-redesign`, by the same tests and
  `tests/contract/adapters/telegram/test_stored_actions_still_answer.py`. Before that: 2026-12-23 on branch `bot-answers`, by `tests/security/test_ask_answers.py` and
  `tests/frontend_contract/test_ask_answer_surfaces.py`.
