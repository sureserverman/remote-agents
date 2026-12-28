# Acceptance: rollover with a note on a real Grok session (2026-12-22)

Project-first Sub-plan 5, Task 3.3 (BL-170). Real Grok, on the owner's login, in a throwaway
repository on a private tmux server, with the drill's own database and activity folder.

Verdict: note is followed
Evidence: `tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_grok`, passed in
125 seconds.

## What was done

- **Grok Build 2.0.25** through the `cursor-agent` alias, both panes 80x24, Grok's own default
  permissions.
- The press, the note request, the successor, its first message and the stop are the service's own
  pass. Two prompts were sent, both the service's fixed sentences.
- A code word made for the run stood in the folder's `AGENTS.md`, which was removed once the note was
  written, so the successor could know the word only from the note.

## What happened

| Step | Seen |
|---|---|
| Note requested | Grok wrote `note.md` where it was asked, holding the code word, the open step, and that it had not done that step |
| Successor started | A fresh Grok in the same folder, verified as Grok, typed the note's path once |
| Successor's first turn | It read the note and wrote the code word, and nothing else, into `answer.txt` |
| Adoption | Its `Stop` hook reported the finished turn, and the pass took it as the adoption |
| Predecessor | Stopped by Grok's `Ctrl+D` twice; its pane is gone and its session is ENDED |
| Afterwards | COMPLETED; the note's folder is removed |

## What the first run found

The first run sent nothing: the request was pasted and `Enter` was withheld, so the rollover failed
`not-typed`, as it should when a draft cannot be read back. Two causes, neither about the note, both
fixed before the second run (`ac738ea5`):

- **A long message on a small pane.** On an 80x24 welcome screen Grok's box is one row high and shows
  a longer draft's end under a scroll bar. Every first message past about 70 characters was refused.
- **A wide pane.** From 140 columns Grok draws a sidebar of the owner's sessions, and no reading of
  such a pane recognised it.

## What is not measured

- A predecessor that is asked in the middle of a long conversation, or near its context limit.
- A folder Grok does not trust yet: the drill answered the question for the first session, and the
  successor started in the same folder.
