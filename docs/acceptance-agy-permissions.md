# Antigravity's permission modes and cards, measured (2026-12-23)

Antigravity CLI 1.6.3 on Linux with `--no-server`, on the owner's login, in throwaway folders. The
screens are in `tests/fixtures/panes/agy/`. The vendor's pages are
[Modes](https://antigravity.google/docs/cli/modes.md) and
[Permissions](https://antigravity.google/docs/permissions.md).

Two settings decide together, and `/config` shows both: **Agent Mode** (`agentMode`) and **Tool
Permission** (`toolPermission`).

| Launch | Agent Mode | Tool Permission |
|---|---|---|
| no argument | request review | request-review |
| `--settings '{"agentMode":"","toolPermission":"request-review"}'` | request review | request-review |
| `--mode auto`, alone and with `--sandbox` | request review | the account's own |
| `--dangerously-skip-permissions` | request review | `always-proceed (overridden by dangerously-skip-permissions)` |
| `--settings '{"agentMode":"accept-edits","toolPermission":"always-proceed"}'` | accept-edits | always-proceed |

The last status row names a mode other than request review: `accept-edits · Gemini Helium · high`. It
says nothing of the tool permission.

**A folder under the temp folder is not a fair test of the file cards.** Files under `$TMPDIR`, or
`/tmp` when it is unset, are written without a card in every mode. The file cards below were drawn
with `TMPDIR` pointing elsewhere. A drill that expects one must do the same.

## Ask

Verdict ask: offered

`--settings '{"agentMode":"","toolPermission":"request-review"}'`. It holds against the account's own
defaults: in a home whose `settings.json` said `accept-edits` and `always-proceed`, both were in force
without the argument, and neither with it. The mode was read off the last row, and the tool
permission off Antigravity's own log: `CLI settings initialized: … toolPermission=request-review`.
`--settings` is for the session only and is never saved.

**The last `--settings` replaces the ones before it** (1.6.4, 2026-12-24). Our launch has one of its own,
which asks for the context mark. With the argument above behind it the mark was gone, and the box is known
by its mark, so the pane took no message. The argument that is sent holds all three keys:
`--settings '{"usageIndicators":["context"],"agentMode":"","toolPermission":"request-review"}'`. With it
the mark was drawn, the box read idle, and the log said `toolPermission=request-review`. Full access has no
`--settings`, and kept the mark.

**Where Antigravity has its Auto mode, this argument still starts request review** (1.6.7, 2027-01-01, on
the owner's login, where Auto is now what a session without it starts in). The box is empty, no mode is
named on the last row, and a command and a new file each drew their card.

`--mode default` is **not** an argument. It prints
`warning: unrecognized --mode value "default" (valid: accept-edits, auto, plan)` and goes on.

A command, an edit and a new file each drew their card. A few plain commands, such as `ls`, run
without one.

## Approve for me

`--settings '{"toolPermission":"request-review"}' --mode auto`. **Both are needed.** `--mode auto` alone
leaves the tool permission as the account has it, and against the looser home above that was
`always-proceed`: every command would have run unasked. With both it was `request-review`. The agent
mode was request review in both cases, not the account's `accept-edits`.

The mode needs Antigravity's own sandbox and a personal account. **On this computer it is not
available**, and the session starts in request review instead. `/config` says why:

```
Warning: 'auto' mode unavailable: AppArmor restricts unprivileged user namespaces
(kernel.apparmor_restrict_unprivileged_userns = 1; ...)
```

Nothing is said at launch. `--sandbox` changes nothing about it. So with both arguments this choice asks
more where it does not work, and not less. The working mode was not seen.

## Full access

`--dangerously-skip-permissions`. A command and an edit both ran with no card.

## Agent default

A launch with no permission argument follows the owner's own `settings.json`. With neither setting in
it, this computer gives request review.

## Command card

`command_card.txt` and `command_card_50.txt`.

```
Command
────────────────────────────────
Requesting permission for:
   <the command>

Run this command?
> 1. Yes, run command
  2. Yes, and always allow in this conversation for commands that start with 'cp'
  3. Yes, and always allow for commands that start with 'cp' (Persist to settings.json)
  4. No, cancel

  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command
```

At 50 columns the options wrap to the left edge and the footer is cut.

**After a refusal it can offer two more** (1.6.4, 2026-12-24, `command_card_refused_before_80_styled.txt`).
`No, cancel` keeps its place, and these follow it:

```
  5. No, and always deny for commands that start with 'cp' in this conversation
  6. No, and always deny for commands that start with 'cp' (Persist to settings.json)
```

They were there after a `cp` was refused in the pane and the conversation that `/clear` opened asked for
one. They were not there for the `cp` that followed a refused one in the same conversation. What decides
it is not known, so either card is read.

**The whole command is not always on it.** It wraps at the pane's width with no mark, so the
wrapped lines cannot be joined back with certainty. A long one is worse: options 2 and 3 repeat its
first 50 characters or so, line breaks included. A command of 139 characters in 42 lines left
neither `Run this command?` nor option 1 on a pane of 40 rows, and the lines above were not in the
scrollback (`command_card_long.txt`). The whole command is in `PreToolUse`
(`docs/acceptance-agy-hooks.md` § Tool calls), which comes just before the card.

## File edit card

`edit_card.txt`, `edit_card_50.txt`, `create_card.txt`, `create_card_50.txt`.

| | An edit | A new file |
|---|---|---|
| Header | `Pending edit` | `Create file` |
| Question | `Accept this file edit?` | `Allow creation of this file?` |
| `1` | `Yes, accept this change` | `Yes, allow creation` |
| `2` | `No, reject this change` | `No, deny creation` |
| `Escape` | refused | denies, and ends the turn |

`Escape` on an edit draws `Esc disabled during file edits — press 1 to accept or 2 to reject.`
(`edit_card_after_escape.txt`). **So Interrupt cannot end a turn that waits on an edit card.**

`No` is `2` here and `4` on the command card.

## A subagent's question

`subagent_card.txt`. It is not a card but a block above the box, with no numbers:

```
┃ self: Shell Command Runner needs approval for Bash
┃ ──────────
┃
┃ <the command>
┃
┃ ctrl+k approve · alt+j manage
```

The box under it is empty and the last row begins `? for shortcuts`, because the main turn has ended.
`Ctrl+K` allowed it. It is not one of the cards the bot can answer.

What is typed meanwhile goes into the box: `hello`, `1` and `y` stood there as a draft, the question
stayed and the command did not run (`draft_subagent.txt`). So the pane takes a message.

## Waiting signal

While a command card, a file card, a question of Antigravity's own or a subagent's question waits, two things are true, and
neither is at any other time:

- the pane's title is `⚑ 1 needs you · Antigravity CLI · <title>`;
- the last row holds `⚑ 1 needs you`, at 50 columns too.

The number was 1 each time; it reads as a count.

The title followed the card within 0.75 s. After an answer it stayed for up to half a second. The
first-start trust question does not raise it. `PreToolUse` cannot serve: it comes for calls that
draw no card as well.

A question of Antigravity's own is `question_card.txt`: `Question 1/1: …`, numbered choices, a
`Write-in...`, and `esc Skip`. At 50 columns it is `question_card_50.txt`.

## Answer by key

Verdict answer: offered

The digit alone answers; no `Enter` is needed.

| Card | Key | The screen afterwards |
|---|---|---|
| Command | `1` | the card is gone and the command ran |
| Command | `2` | the same; `cp` is not asked about again in this conversation |
| Command | `4` | `Command` / `⎿  User declined the tool call`, and the turn ends |
| Command | `Escape` | the turn ends |
| Edit | `1` | read from the option's own words; the new-file card's `1` was pressed |
| Edit | `2` | `Pending edit` / `⎿  User declined the tool call`, and the turn ends |
| New file | `1` | the card is gone and the file is there |

`3` on the command card writes the owner's `settings.json`. It was not pressed and is not for us to
offer.

**A `No` ends the turn**, on the command card and on the edit card, with
`⎿  Interrupted · What should Antigravity CLI do instead?` above the box and no `Stop` event
(`command_card_declined.txt`, `edit_card_declined_50.txt`). That line goes with the next message; the
`User declined` line stays. Antigravity does not go on without the call.

**Text typed while a card is up answers it:** a `4` inside a relayed message cancelled a command.

The command card is told from every other screen by its question and its numbered options together, at
the bottom of the pane, since an answer can quote one. The command wraps at a word. It
can be answered only while `Run this command?` and options 1 and 4 are all on the pane; a longer card
is for the owner's own hands.

The wrapped rows cannot be joined back into the command, so the bot shows the command that
`PreToolUse` told, and only while the card's rows are that very command. A row that ends well before
the pane's edge is a line break of the command's own (`adapters/agents/agy/ask_answer.py`).

Measured for that on 1.6.4 at 80 columns, 2026-12-24 (`command_card_wrapped_80_styled.txt`):

- Rows are filled to column 74, the first behind an indent of three.
- A word wider than a row is broken inside. The word after it starts a new row, though it would fit.
- A longer command was cut in its sixth row and ended in `...`, with no other sign: 450 of its 570
  characters were there. Whether rows or characters decide is not known.
- `Tab` turns answer 1 into `Yes, and tell Antigravity CLI what to do next` with a line to type on,
  and the row of keys into `enter Submit` (`command_card_amend_80_styled.txt`). A digit would then be
  typed. `Escape` there ended the turn, and the command did not run.
