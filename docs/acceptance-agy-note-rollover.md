# Acceptance: rollover with a note on Antigravity (2027-01-01)

BL-186's note half, agent-state Sub-plan 7, Task 4.2. Master OD-38 allows two short real turns, one
under "Ask" and one under "Full access", with the quota read before and after.

Verdict (ask): note is followed
Verdict (full access): note is followed
Quota before: 81.73%
Quota after: 78.19%

Antigravity CLI 1.6.7 on Linux, `Gemini Hydrogen (Medium)`. The quota is `agy usage --json`, Gemini Models
/ gemini-weekly; it read 79.73% between the two turns. Two readings a minute apart with nothing run
have differed by 0.3, so the figures are good to about that.

## 1. The whole rollover, with a stand-in model

`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_agy`, passed under both
presets in 128 s each. A real `agy` in a throwaway home, with a local stand-in for the Gemini API
(`_AgyNoteModel`): no login was read and no quota was spent. The panes, the note folder, the hooks, the
rollover pass and the stop are the service's own.

| Step | Seen |
|---|---|
| Note requested | The service typed `NOTE_REQUEST` once; `write_file` wrote the note where it was asked |
| Under "Ask" | A `Create file` card for the note and another for the successor's file. The drill answered each with `1`, as the owner would, and the rollover waited for it |
| Under "Full access" | No card |
| Successor started | A fresh session in the same folder, typed `NOTE_FIRST_MESSAGE` once |
| Successor's first turn | `read_file` read the note, and the code word it held was written into `answer.txt` |
| Adoption | The finished turn's hook reached the store, and the pass took it as the adoption |
| Afterwards | COMPLETED; the predecessor was ENDED, and the note folder was removed |

## 2. The two real turns (OD-38)

`test_a_real_agy_follows_the_note`, each run once on the owner's login. A fresh session was launched in
its own folder and typed the first message, which names a note in a folder below it. The note's open
step asks for the names of "this folder" in `answer.txt` there.

| | Ask | Full access |
|---|---|---|
| Read the note it was named | yes | yes |
| Listed the note's folder, not its own | yes | yes |
| Cards | `Command` for `ls -la`, `Create file` for `answer.txt` | none |
| Turn | 11.1 s, 3 answers | 13.0 s, 4 answers |
| Tokens: new input, cached, output | 17,605, 21,153, 712 | 19,863, 32,456, 846 |

- **Under "Ask" the owner has to answer.** The note itself is a new file, so a note rollover there
  waits on at least one card before the old session can hand over, and on more in the new one.
- **The login** was bound read-only into the throwaway home, as in
  `docs/acceptance-agy-plan-rollover.md` § 3. The owner's file kept its inode, size and time.
- **A drill of the cards needs its own `TMPDIR`.** `agy` writes a file under `$TMPDIR` without asking in
  any mode (`docs/acceptance-agy-permissions.md`), and the first rehearsal drew no card for that reason.

## Not measured

Not measured: a real model writing the note (the stand-in wrote it in the whole rollover; the real
turns read one); "Agent default"; any version but 1.6.7; a card the service itself answers from the
owner's press on the phone during a rollover.
