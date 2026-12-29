# Acceptance: proving which conversation a Codex pane shows (2026-12-29)

The measurement behind asking a pane again after `/new` or `/resume`. It is repeated by
`tests/live/test_codex_rebinding.py`.

Codex 0.180.0 with a short private `CODEX_HOME`, its own shared daemon, the service's generated
hooks and a stand-in model on 127.0.0.1. No account or login was used and no quota was spent. The
panes ran on a private tmux server opened by `scripts/dev/drill_tmux.sh`, with a throwaway `HOME`
and `TMUX_TMPDIR`.

One managed pane ran a turn in its first conversation, opened a second with `/new`, ran a turn
there, went back with `/resume <first>` and ran a turn again. Then a second `codex` was started by
hand in the same folder and ran a turn. A line is `!printf "%s" "$CODEX_THREAD_ID" > <file>`, pasted
as the service pastes its own.

## What each sign named

| Moment | The daemon's loaded threads | The managed session's mark | A `!` line in that pane |
|---|---|---|---|
| Fresh pane, before a turn | first | none | first |
| Just after `/new`, before a turn | first and second, on the first look | first | second |
| After the first turn there | first and second | second | not asked |
| Just after `/resume <first>`, before a turn | first and second, unchanged | second | first |
| After the next turn there | first and second | first | not asked |
| After a start by hand and its first turn | first, second and the one started by hand | the one started by hand | the hand pane's own names the one started by hand |

Verdict (line after new): the line names the conversation `/new` opened, before its first turn.
Verdict (line after resume): the line names the resumed conversation, before its next turn.
Verdict (earliest sign): the daemon's loaded-thread list for a new thread, at once; the mark, at the first turn, for a `/resume` to a thread still loaded.
Verdict (settings before a turn): Full access set on the `/new` thread before its first turn held for that turn (`never`, `danger-full-access`).

A thread left by `/new` stays loaded, so the list shows that a conversation is new and never which
one a pane shows. A `!` line fires no hook: the mark did not move until a turn ran.

## What tells a pane's thread from another

`thread/read` answered the same for the managed pane's threads and for the one started by hand:
`originator` `codex-tui`, `source` `vscode`, no parent. So nothing the daemon says tells those two
apart, and only the pane's own line does. The mark does not either: the turn run by hand moved the
managed session's mark to its own thread.

A sub-agent's or a reviewer's thread is told apart: `source` is a `subAgent` and `parentThreadId`
names its parent (Codex's own schema, `codex app-server generate-json-schema --experimental`, and
the headers of this computer's rollouts).

`originator` does not say who opened a thread. It is the name of the first client that reached the
daemon, given to every thread after that. Measured 2026-12-29 on 0.180.0, on two private daemons:
with a pane first, that pane's threads read `codex-tui`; with the service first, the same pane's
threads read `remote-agents`, the one for the title too. In ten runs left to chance the service was
first in five, and a `/new` was then never seen. So the service no longer reads it, and a conversation
started from the phone (`codex_chatgpt_android_remote` where it was seen) is asked about like one
started by hand.

After the first turn of a conversation Codex opens a thread of its own to write the title. It is on
the daemon's list, in the same folder, with the same `originator` and no parent. It is told apart
by `ephemeral` `true` (`threadSource` `thread_title`). A side chat (`/side`) is a conversation the pane
shows: `ephemeral` `false`, `threadSource` `tui_side_chat`, `forkedFromId` the main one, and its first
turn moves the mark.

One listing over the daemon's socket took 0.03 s.

Not measured: `/fork`, the `/new` picker's choice of a separate worktree, a thread the daemon has
let go of, and any Codex version other than 0.180.0.
