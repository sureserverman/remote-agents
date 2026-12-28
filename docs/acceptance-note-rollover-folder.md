# Acceptance: a note that says "this folder" is acted on in the note's folder (2026-12-26)

Backlog-sweep Sub-plan 2, Task 1.3 — closes BL-178. Master OD-15 allows one real turn per agent;
owner OD-2 ("1") fixed the two measured blockers first: Claude 2.1.358's reworded folder-trust
dialog and Codex 0.180.0's sandbox inside the drill's bwrap.

The successor's first message is `NOTE_FIRST_MESSAGE`, holding the note's path and then the note
base, the folder the note was written for:

    Read `<path>` and continue the work it describes. Work in `<folder>`.

Each case below launches a fresh real session in its own folder (a scratch git repository) and
types it that message for a note in a folder below it; the note's open step speaks of "this
folder" and asks for the folder's files, one name per line, in `answer.txt` in this folder. The
tests are `tests/live/test_note_rollover_live.py::test_a_real_<agent>_lists_the_note_folder_when_started_elsewhere`.

Command run (the drill opt-ins are the documented disposable-home settings):

```
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 REMOTE_AGENTS_LIVE_CLAUDE_FIRST_RUN=owner-approved \
  REMOTE_AGENTS_LIVE_HOOK_TRUST=owner-approved uv run --locked pytest -q \
  tests/live/test_note_rollover_live.py
```

Result: 9 passed in 573.87 s. The five earlier live cases in the file passed with the new
sentence as well.

## Claude Code 2.1.358

Launched in the repository's top; the note was in `note-folder/`. The first turn wrote
`note-folder/answer.txt` with `alpha.txt` and `beta.txt`, and nothing in the repository's own
top. Its close: it checked the listing and left out `answer.txt` itself and the hidden note
folder.

Verdict: followed — the fresh session listed the note folder's files in the note folder.
Cost: one real turn, 7.0 s; three API messages, 6 input, 12,624 cache-write, 81,043 cache-read
and 497 output tokens (Claude's transcript).

## Codex 0.180.0

Launched in the repository's top; the note was in `note-folder/`. The first turn wrote
`note-folder/answer.txt` with `alpha.txt` and `beta.txt`, and its last message read "Created
`note-folder/answer.txt` and verified its contents."

Verdict: followed — the fresh session listed the note folder's files in the note folder.
Cost: one real turn, 11.0 s; total token usage 38,787 (input 38,643 of it 25,105 cached, output
144) from its rollout.

## Grok Build 2.0.25 (`cursor-agent`)

Launched in the repository's top; the note was in `note-folder/`. The first turn listed the
folder, wrote `note-folder/answer.txt` with `alpha.txt` and `beta.txt`, and read it back to
verify.

Verdict: followed — the fresh session listed the note folder's files in the note folder.
Cost: one real turn, 15.0 s; Grok's transcript records no token usage.

## OpenCode 2.6.7

Launched in the repository's top; the note was in `note-folder/`. The first turn listed the
folder and wrote `note-folder/answer.txt` with `alpha.txt` and `beta.txt`.

Verdict: followed — the fresh session listed the note folder's files in the note folder.
Cost: one real turn, 6.8 s on `ollama-cloud/deepseek-v4.1-flash`; input 13,516, output 941 and
cache-read 20,808 tokens; $0.002654424 reported by OpenCode.
