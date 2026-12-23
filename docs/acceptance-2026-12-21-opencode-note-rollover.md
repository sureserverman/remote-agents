# Acceptance: rollover with a note on OpenCode (2026-12-22)

Project-first Sub-plan 6, Task 3.3 (BL-170). OpenCode 2.6.4, private servers on free ports, throwaway
homes. The owner's shared server and database were not used.

Verdict: note is followed
Evidence: the two runs below. One real turn was allowed (OD-29) and one was spent.

## 1. The whole rollover, with a stand-in model

`tests/live/test_note_rollover_live.py::test_rollover_with_a_note_on_a_real_opencode`, passed in 129
seconds. The panes, servers, plugin, press, pass and stop are real. The model is a small program on
this host, so nothing was spent.

| Step | Seen |
|---|---|
| Note requested | Typed once into the idle pane; the note was written where it was asked |
| Successor started | A fresh OpenCode in the same folder, typed the note's path once |
| Successor's first turn | It read the note and wrote the code word it had read into `answer.txt` |
| Adoption | OpenCode's own finished-turn report reached the pass, which took it as the adoption |
| Predecessor | Stopped and ENDED once the pass had accepted that turn |
| Afterwards | COMPLETED; the note's folder is removed |

A stand-in does as it is told, so this run says nothing about whether a real model follows a note.

## 2. The one real turn

`ollama-cloud/deepseek-v4.1-flash`, a fresh session, and one prompt: the service's own sentence,
*Read `<path>` and continue the work it describes.* The note held a code word made for the run and one
open step: write that word, and nothing else, into `answer.txt` "in this folder".

| Asked | Seen |
|---|---|
| Did it read the note? | Yes: the word stood nowhere else, and it wrote that word |
| Did it do the open step? | Yes: `answer.txt` holds the word and nothing else |
| Where? | **In the note's own folder**, not the project's |
| Did the turn end by itself? | Yes, `succeeded`, after five model calls |

**The test that ran this turn failed.** It looked for `answer.txt` in the project folder. The note's
"this folder" fits both, so the fault is the note's wording, not the session's. The verdict above rests
on the file and on OpenCode's own record of the session, read afterwards. The test's note now names the
whole path. It was not run again, because the one allowed turn was spent.

## What is not measured

- A real model **writing** the note. In run 1 the stand-in wrote it.
- Any other model. OpenCode runs whichever its owner chose.
- An OpenCode session on the shared server; both runs used private ones.
