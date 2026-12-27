# Acceptance: rollover with a note on Pi (2026-12-26)

Backlog-sweep Sub-plan 2, Task 3.1 — the note half of BL-183. Master OD-17 allows short real Pi
turns for its note rollover where the stand-in cannot show a case.

Verdict: note is followed
Evidence: the stand-in rollover below (`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_pi`, passed in 126.94 s) and one real Pi turn (OD-17, spent once).

## 1. The whole rollover, with a stand-in model

Pi 1.11.0 on Linux, in a throwaway `HOME` and Pi agent folder, with the stand-in model on
127.0.0.1 (`_PiNoteModel` in the live test): no login was read and no quota was spent. The panes,
the note folder, the Pi activity extension, the rollover pass and the stop are the service's own.

| Step | Seen |
|---|---|
| Note requested | The service typed `NOTE_REQUEST` once; Pi's `write` wrote the note where it was asked |
| Note folder | `<root>/.remote-agents-note-<id>/` held `.gitignore` = `*` and `note.md` |
| Successor started | A fresh Pi in the same folder, typed `NOTE_FIRST_MESSAGE` once |
| Successor's first turn | Pi's `read` read `note.md` from that folder and wrote the code word into `answer.txt` |
| Adoption | Pi's `agent_settled` (finished) reached the activity store, and the pass took the turn as the adoption |
| Predecessor | Still running while the successor ran; stopped and ENDED after the adoption |
| Afterwards | COMPLETED; the note folder and its `.gitignore` were removed |

The run's history (rollover `n-36ba7d2b213de8b239af`): requested 23:06:41; note requested 23:07:10;
note written 23:07:42; first message typed 23:08:12; adopting 23:08:13; successor accepted 23:08:43;
predecessor stopping 23:08:43; completed 23:08:44. One stand-in turn each for the predecessor and the
successor; the stand-in model costs nothing.

## 2. The `.gitignore` question

**A note folder that ignores every file can still be read by Pi.** The live test asserted, at the
moment the successor read it, that the note's folder held `.gitignore` with `*`, and that the
`read` tool's path was inside `.remote-agents-note-<id>/`. Pi's `read` opens the path it is handed
and does not consult `.gitignore`; its `grep` does respect `.gitignore`, and the first message names
the note's path directly.

## 3. The one real Pi turn (OD-17)

Pi 1.11.0, print mode (`pi -p --approve`), a throwaway home and agent folder holding a copy of the
owner's `opencode-go` login (mode 600, removed afterwards), `PI_OFFLINE=1`. One prompt: the
service's own `NOTE_FIRST_MESSAGE` naming a note in a `.remote-agents-note-live/` folder whose
`.gitignore` is `*`, asking for the code word in `answer.txt` in that folder.

Result: exit 0 in 4.4 s on `opencode-go/deepseek-v4.1-flash`; `answer.txt` held the code word and
nothing else. The word was written nowhere but the note.

## 4. What is not measured

Not measured: a real model writing the note, or a whole rollover on a real model (the stand-in ran
the whole pass; the real turn only read the note from the first message); any Pi version other than
1.11.0; Pi's plan rollover, which waits for staged-planning 6.0.0 (BL-183's other half).
