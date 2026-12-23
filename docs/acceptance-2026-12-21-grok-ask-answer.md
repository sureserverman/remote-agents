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
| `1`, `y`, `n` | Nothing. |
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
