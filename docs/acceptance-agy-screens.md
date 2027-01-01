# Antigravity's screens and keys, measured (2026-12-23)

Antigravity CLI 1.6.3 (`agy`) on Linux, tmux 3.4 with no configuration file. Every `agy` ran in a
throwaway folder, on a server opened with `scripts/dev/drill_tmux.sh`, in the owner's own home and
on the owner's login: a new home opens on first-run pages whose terms only the owner can accept
(see Signed out). The owner's `settings.json` was put back afterwards (`tests/support/agy_drill.py`).

Every state was captured at 100 columns, on panes of 40 rows, and the main ones at 50 too. The
captures are in `tests/fixtures/panes/agy/`; a name ending in `_50` is the narrow one, and `_styled`
keeps the colours. A state with no `_50` file was not seen at 50 columns.
`press ctrl+c again to exit` and `press esc again to rewind` were read on the pane and not kept. The account's address, the drill's folder and one skill's name were changed, each to
another of the same length.

## What 1.6.7 changed (2027-01-01)

Antigravity replaced itself with 1.6.7 on 2026-12-31. Each state below was drawn again at 100 and 50
columns, and the captures ending in `_v167`, with `idle_auto`, are kept beside the older ones. Of the
50-column ones only the command card, the queued message and the Auto box were kept. Both spellings
are read.

| Where | 1.6.4 | 1.6.7 |
|---|---|---|
| Every row of keys: trust question, cards, lists, pages | `↑/↓ Navigate · enter Confirm` | `↑/↓ navigate · enter confirm` |
| The command card after `Tab` | `enter Submit` | `enter submit` |
| The last row with a queued message | `Press up to edit queued messages` | `press ↑ to edit queued messages` |
| The empty box in Auto mode | not seen | `Auto mode: edits & safe commands auto-approved (shift+tab to cycle)` |

- Until this was read, the Trust button did nothing on 1.6.7, no card or question was known, no `/`
  command was sent, and a session in Auto mode never took a message: its sentence was taken for a draft.
- Auto mode is the start of a session on the agent's own default and under "Full access", on this
  login. Under "Ask" the box is empty. `Shift+Tab` goes from Auto to plan.
- The cards' own words, the answers and their digits, the spinner, the two rules, the context mark,
  `Interrupted · ` and `press ctrl+d again to exit` are as they were.

**How they were drawn without a turn.** With `modelProvider: "gemini"` in `settings.json`,
`GEMINI_API_KEY` set to any word and `GOOGLE_GEMINI_BASE_URL` at a local server, `agy` takes its
answers from that server and needs no login. Auto mode is not offered there, so its box was captured
on the owner's login with nothing typed.

## Launch arguments

`agy --no-server --settings '{"usageIndicators":["context"]}'` opens a session whose turns run in
the pane's own process and whose divider carries the context mark. Both work together, and with
`--conversation <id>`. `--resume` and `-r` are other names for `--conversation`.

- `--settings` saves nothing: after eight launches `settings.json` differed only by the trusted
  folder. A folder named in its `trustedWorkspaces` is trusted for that session, and the file is
  not touched at all.
- A launch leaves an empty file in `crashes/`, a log in `log/`, and rows in
  `conversation_summaries.db`, all under `~/.gemini/antigravity-cli/`. A conversation's own file
  comes with its first message.
- `--conversation` from another folder works too. The folder's own trust question comes first.
- A conversation that is open in another `agy` opens all the same, under
  `⚠ Conversation already open`.

## Ready

`? for shortcuts`, on the last row, under the empty box. It is drawn within 0.3 s of the trust
answer, and never on the trust question or on a first-run screen. A resumed conversation has it too.

- Notices may stand above the box: `⚠ Warning` for a model that is gone, `⚠ Sign-in update needed`,
  and a news band of rows that begin with `┃` (`idle_banner.txt`). They change nothing below. A
  subagent's question begins with `┃` too (`docs/acceptance-agy-permissions.md` § A subagent's
  question).

## Idle

Two full-width rules with one row between them that holds `>` alone. The lower rule ends in the
context mark. The last row says `? for shortcuts` on the left and names the model on the right.

- After `Ctrl+D` the left of the last row says `press ctrl+d again to exit` instead
  (`exit_confirm.txt`), and after `Ctrl+C` `press ctrl+c again to exit`. The first was still there
  after 8 seconds.
- **While a command runs in the background** a panel stands between the lower rule and the last row:
  `● [20:58:31] sleep 25 running` and a third rule. The box is empty and takes a message. The last
  row still begins `? for shortcuts`, and at 100 columns ends `· 1 task(s) · /tasks`
  (`background_running.txt`, `background_running_50.txt`).
- The rules stay when a turn ends, and `? for shortcuts` comes back.

**In accept-edits and plan mode the empty box holds a grey sentence** (1.6.4, 2026-12-24,
`idle_accept_edits.txt`, `idle_plan.txt`): `Accept-edits mode: file edits auto-approved (shift+tab to cycle)`
and `Plan mode: research & plan only (shift+tab to cycle)`. A narrow pane cuts it and ends it in `...`.
It is known by its words, so the same whole sentence typed by the owner is taken for it. `Shift+Tab` went
from request review to accept-edits, then plan, then back.

## Draft

The draft stands after `> `, and its further rows are indented by two. With a draft in an
idle box the left of the last row is empty. During a turn, in shell mode and over the command list it
is not: it says what those sections say.

- It is wrapped at a word. The box grows with it: 15 lines were drawn whole (`draft_lines.txt`).
- A long paste is folded: 60 lines to `[Pasted text #1 +60 lines]`, 3,000 characters to
  `[Pasted text #2 3000 chars]` (`draft_folded.txt`). 17 lines are folded too, 15 are not; on a pane of 24 rows 13 are. At 80x24
  1,001 characters were folded and 1,000 were not.
- **A draft the pane has no room for shows its end**, under `↑ 2 more lines` on the row of the mark:
  1,000 characters at 80x24 (`draft_scrolled_80.txt`), 800 at 39x24 (`draft_scrolled_39.txt`).
- **All of it can be read**: `Ctrl+Home` shows its start over `↓ 19 more lines`, `Down` moves the view
  once the cursor leaves it, with a mark on either side, and `Ctrl+End` puts the first screen back.
  The numbers fit together, and the views are the draft row by row
  (`tests/fixtures/agy_draft_views.json`). Words typed before the paste may be seen nowhere else.
- `Ctrl+Home` and `Ctrl+End` change nothing on an empty box, the trust question or the open command
  list. `Ctrl+End` and `Enter` sent as one submit the whole draft (through `send_prompt`,
  2026-12-24).
- `Down` pressed one time less than the rows drawn puts the cursor on the last of them, and the next
  view repeats that row. What is typed meanwhile lands at the cursor: ` no` typed after each of
  the first looks was read by a later one (700 to 1,000 characters at 39x24, nothing submitted,
  2026-12-24).
- A page is drawn within 0.05 s of its keys, and no half-drawn one was seen: 48 readings of three
  drafts, looked at 0.05 to 0.5 s after each key press (2026-12-24).
- A blank line is a blank row, also at the edge of a page, and the numbers count it.
- 14 kinds of message were read right at 39x24, 80x24 and 39x14, none submitted: paragraphs, lists,
  code, a traceback, long addresses, a table, quotes, Chinese, Russian, rules, and lines that read
  like the box's own marks (2026-12-24).
- A tab is pasted as four spaces, by `prompt_text`: columns and indents are drawn as such.
- `⚠️` counts as one cell for `agy` and is drawn two wide. A row full of them (seven `⚠️ ok` at 39
  columns) spills over to the first column, and such a message is left in the box, unconfirmed.
  One in every line of a long message is read and accepted.
- At 80x8 the upper rule is out of the pane with a long draft, and the box is not known.
- tmux gives an emoji back without its joiner, and `1️⃣` without its variation mark.
- `!` at the start is shell mode: the mark becomes `!`, and the last row says
  `activated bash mode · esc to cancel` (`shell_mode.txt`).
- `Ctrl+U` deletes one row of a draft. `Escape` and `Ctrl+C` leave a draft as it is.

## Busy

A row above the box begins with a braille spinner, and the last row says `esc to cancel`.

| What runs | The spinner's words |
|---|---|
| The model answers | `⣟ Generating...` |
| The model thinks | `⣷ <its own summary, cut with ...> 1s` |
| A command runs | `⣟ Running command... 1s`, under `● Running (sleep 21)` |

So only the spinner is fixed, not the words. A `└ Tip:` row may stand between it and the box.

**Antigravity queues a message typed during a turn.** It is drawn as
`▸ <text> (alt+m to send immediately)` between the spinner and the box, and the last row says
`Press up to edit queued messages` in place of `esc to cancel` (`busy_queued.txt`).

## Command menu

A list **below** the box, five entries at a time, the chosen one marked `>`. Its own footer is
`↑/↓ Navigate · enter Select · tab Complete`, and the last row says `esc to cancel`.

- A pasted command opens it too: `/changelog` alone shows one entry. `/model` shows `/model` first
  and other matches below (`menu_pasted.txt`), and the match is loose: `/agent` lists `/agents`
  first and `/dispatching-parallel-agents` third.
- `Enter` runs a command that is typed whole. On a loose match it only writes the chosen name into the
  box, and a second `Enter` runs it: `/chlog` became `/changelog` (`menu_fuzzy.txt`).
- With arguments there is no list (`menu_arguments.txt`), and `Enter` submits the draft.
- An unknown command shows `No matches` (`menu_none.txt`).
- `/changelog` and `?` open a page that takes the whole screen, with the box above it for `?`
  (`dialog_changelog.txt`, `dialog_shortcuts.txt`). `Escape` closes both.

- `/skills` draws a hint of its own in the box, `/skills reload`, in grey. The box then does not hold
  what was pasted, so a relayed `/skills` is not submitted and stays there. No other command did.

- **`@name` at the end of a draft opens the same kind of list, of files** (`draft_file_list.txt`). `Enter`
  then writes the first match into the draft and sends nothing: `look at @he` became
  `look at @hello.txt`. A space after the name closes the list. An address such as
  `me@example.org` opens none.

## Pages under the box

`/hooks`, `/resume`, `/model`, `/config`, `/agents`, `/tasks`, `/mcp`, `/usage`, `/artifact` and
`/permissions` open a page **below an empty box that is still drawn**, and the page has the keys
(`dialog_hooks.txt`, `dialog_tasks.txt`, `dialog_usage.txt`,
`dialog_resume_50.txt`). So an empty box is not enough to
call the prompt idle: only the command list, the background panel and the last row belong under it.
Most pages end in a row that begins `Keyboard:`; `/hooks` ends in `↑/↓ Navigate · enter Select`,
`/usage` in `↑/↓ Scroll`, and `/diff`, which takes the whole screen, in
`←/→ switch view · esc dismiss` (`dialog_diff.txt`).

`/statusline` is not a page: it switches the status line off and saves that in `settings.json`. The
last row and the context mark are drawn as before, so the prompt is still read.
`/schedule` and `/goal` start a turn. No drill may send one of them.

## Trust question

Asked before anything else in a folder that is not in `trustedWorkspaces`, on a screen of its own:

`Do you trust the contents of this project?`

| Row | Key | What it does |
|---|---|---|
| `Yes, I trust this folder` (marked `>` when it opens) | `Enter` | The prompt opens, and the folder is added to `trustedWorkspaces` |
| `No, exit` | `Down`, `Enter` | `agy` ends with status 0, and nothing is written |

At 50 columns the folder's path wraps or is cut, and both answers stand whole on their own rows.
Rows are broken at a word: the question from 41 columns down (`dialog_trust_39.txt`), and at 24 the
first answer and the row of keys too (`dialog_trust_24.txt`). **On a pane too short for it the top
stays and the answers are cut off** (39x12, 24x12 and 80x8), so the row of the mark cannot be read.

## Interrupt

`Escape`, once.

| When it was pressed | What happened |
|---|---|
| An answer is streaming | It ended. `⎿  Interrupted · What should Antigravity CLI do instead?` stands above the box. |
| A command is running | The same, and the command's process ended with it. |
| A turn is running, text in the box | The turn ended. The text stayed (`draft_after_interrupt.txt`). |
| A turn is running, one message queued | The turn ended. The message went back into the box, unsent. |
| A turn is running, the command list is open | **Only the list closed.** The turn went on. |
| A command or new-file card waits | The card closed and the turn ended. The command did not run. |
| An edit card waits | **Nothing.** The card says that `Escape` is disabled. |
| A question of Antigravity's own waits | **Only the question is skipped.** The turn goes on. |
| Nothing is running, text in the box or not | A news band above the box is dismissed. Over an empty box it can arm `press esc again to rewind`. |

The `Interrupted` line stands directly above the box, and goes when the next message is sent.

`Ctrl+C` ends a turn too, and was not chosen: on an idle box it arms `press ctrl+c again to exit`,
so a press that comes just after the turn's end begins to close the session.

At 50 columns the line is cut: `⎿  Interrupted · What should Antigravity CLI do`.

## Quit

`Ctrl+D` twice. The first draws `press ctrl+d again to exit` on the last row.

| From | `Ctrl+D`, `Ctrl+D` | `Ctrl+C`, `Ctrl+C` |
|---|---|---|
| An empty box | ends | ends |
| A draft | nothing, the draft stays | ends |
| A running turn, a message queued or not | ends, the turn with it (`busy_exit_confirm.txt`) | interrupts, then arms; a third press ends |

- `agy` ends with status 0 and prints `agy --conversation=<id>` when the conversation has a message.
- Three `Ctrl+C` in a row end it from everywhere, but from an empty box the third can arrive while
  it is closing, and the program is then killed by it.

## Context mark

The lower rule ends in ` ctx 0% ──` at the start and ` ctx 5% ──` after one short turn, the same at
50 columns. It is there while a turn runs, over a draft and over the command list. It is not drawn
on the trust question or while a permission card is up.

## Function keys

`F2` and `F4` do nothing over an empty box; they rename and delete an entry of a list.
`F5` starts voice dictation; it was not pressed, because it records sound. The
words are those of Antigravity's own `?` page and `keybindings.json`, which also bind `F6`, `F7` and
`Shift+F6` to its live voice mode. No other function key is bound.

## Signed out

**The login is in the system keyring, not in the home folder.** In a throwaway home, and even
under `env -i`, `agy` found the owner's login through the session bus and opened signed in. So an
empty environment does not sign it out. It still opened on the first-run pages, a colour chooser and
then a page of terms with a box about the use of the owner's data, and went no further here: that
answer is the owner's.

With the bus out of reach (`DBUS_SESSION_BUS_ADDRESS` naming no socket) the first-run screens are a
colour chooser and a page of terms, and then a Google sign-in page that waits for a code. No prompt
is reached. The sign-in page is not kept as a fixture: it holds a one-time link.
