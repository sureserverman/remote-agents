# Grok: a key on the permission card, with a read-back, measured (2026-12-23)

Verdict: offered
Evidence: the table below, from the real Grok Build 2.0.25 on a private tmux socket.

A throwaway home and a stand-in model that asks for one harmless copy in a scratch folder, at 100 and
50 columns, started with `--permission-mode default`. No account was used.

| Key | What happened |
|---|---|
| the digit before `Yes, proceed` (`2`) | At once: the card went, the command ran. |
| the digit before `No, reject …` (`3`) | At once: the card went, `◆ Rejected …` was drawn and the turn ended. |
| `4`, `Never allow: cp /etc/hostname` | A lasting rule, and the turn ended. Never to be sent. |
| `1`, `y`, `n` | Nothing on this card. |
| `Esc` | The card stayed and lost its keys to the scrollback. |

The card of a command, from `tests/fixtures/grok_migration/permission_card_command_100.txt`:

      ┃  ›  Copy a file
      ┃  │ cp /etc/hostname made.txt
      ┃  2 (●) Yes, proceed
      ┃  3 (○) No, reject (type to add feedback)
      ┃  4 (○) Never allow: cp /etc/hostname
      ┃    (○) Yes, and don't ask again for anything (always-approve mode)

## What the service has to know

- **The digit is the row's, not the answer's.** On a file edit `2` is `Yes, allow edits in …/ and
  memory for this session`, and plain `Yes` is `3` (`permission_card_edit_100.txt`). The digit is read
  from the row whose words match, each time.
- **A long command is cut.** At 50 columns the card says `Ctrl+F to expand`
  (`permission_card_collapsed_50.txt`). What cannot be read whole must not be offered.
- **A second ask replaces the first at once**, with the same rows. Only the command differs, so the
  card is compared with the one the owner was shown before the key is sent.
- **The hook event carries no command** (`Tool permission requested`). The card is the only place it
  is read from.
- After either answer the card is gone. A card that is still there with the same command was not
  answered.

The folder-trust screens also say `Yes, proceed`. Only the card has it behind the bar, with `No,
reject (type to add feedback)` under it. Task 2.4's test holds the matcher to every captured screen.

## Added while it was built (2026-12-23, same Grok 2.0.25, stand-in model, throwaway home)

- **A second form of the card.** For `bash …`, `curl …` and others Grok offers
  `1 Always allow: …`, `3 Yes, proceed`, `4 No, reject …`, `5 Never allow: …`, and an
  `e edit pattern` row. So `1` can be a lasting rule, and no digit means the same on every card.
- **A space at a row's end or break is drawn as an underlined `·`.** A `·` of the command's own is
  not underlined. Only a capture with its escapes tells them apart.
- **A character Grok will not draw is written out, underlined**: a no-break space as `\u{a0}`.
- **The card's keys can be elsewhere**: after `Esc` (`Tab:permission`), while a refusal's reason is
  typed (`Enter:send │ Esc:back`), and while a rule is edited (`Enter:save │ Esc:cancel`). A digit
  is then text, or nothing.
- **At 34 columns** `No, reject (type to add feedback)` is cut.
- **An answered card gives its place to the input box**, while the command still runs too.

## What else is reported while a card waits (2026-12-31, Grok 2.0.31, stand-in model, throwaway home)

In always-approve, with an `ask` rule for `cp`. A helper agent ran a command every two seconds, and
Grok approved each one itself.

| What waited | For | Reports besides its own |
|---|---|---|
| The conversation's own command card | 22 s | none |
| The same card without its keys (after `Esc`) | 31 s | none |
| The conversation's question (`elicitation_dialog`) | 31 s | none |
| A helper's card, the main turn over, a second helper at work | 26 s | 13 `permission_prompt` |

So only a helper's card has other reports beside it. Such a card starts with
`Subagent "<name>" (<type>):`, and its rows do not change while it waits
(`helper_card_100.txt`, `helper_card_later_100.txt`, 14 seconds apart). The service tells it once
while it is on the pane. A report beside the conversation's own card is a new question.

Two helpers that ask one behind the other: the second one's report came at once, 6 seconds after the
first card was drawn and while it was still up. The first was answered 14 seconds later, and the second
card took its place within half a second, with no report of its own. So a report made while a card stands
may be of a question that waits behind it, and the service tells of that one when its card comes.

Not measured: a plan card with a helper at work. In plan mode Grok asks before it starts one.
