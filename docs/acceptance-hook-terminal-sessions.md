# Acceptance: the terminal session a hook runs in, measured on Claude, Codex and Grok (2026-12-26)

Backlog-sweep Sub-plan 1, Task 3.1 — the measurement behind BL-190 and `keeps_its_terminal`.
Each agent was run in a throwaway home on a private tmux server opened by
`scripts/dev/drill_tmux.sh`, with the owner's login bound read-only into the throwaway home
(master OD-14, short real turns, no service and no bot token). A recorder command registered as
the agent's hook logged the hook process's `getsid(0)`, parent and event for every invocation;
that is the same call `activity_spool` makes. No prompt text, account id or token is kept here.

The terminal session of the pane's agent process is called **S** below. Every number named is a
different session id; identical letters are the same id.

## Claude Code 2.1.358

| Case | Hook event | Terminal session of the hook |
|---|---|---|
| A session starts | `SessionStart` | `A` (the hook's own shell, not `S`) |
| Its first prompt | `UserPromptSubmit` | `B`, different from `A` |
| The turn ends | `Stop` | `C`, different from `A` and `B` |
| After `/clear`, new conversation starts | `SessionStart` (`source: clear`) | `D`, a new session id and a new terminal session |
| Its first prompt | `UserPromptSubmit` | `E`, different from `D` |
| Nested `claude -p` started by a Bash command | `SessionStart` (`source: startup`), `UserPromptSubmit`, `Stop` | `F`, `G`, `H` — each hook's own shell |
| Helper agent started by the Task tool | `SubagentStart`, `SubagentStop`, its `UserPromptSubmit` | `I`, `J`, `K` — each hook's own shell |

Claude starts every hook command as `/bin/sh -c ...` in a detached session of its own: the hook's
parent is a new session leader, not the Claude process whose session is `S`. The Claude process
itself is the pane's process; the hook's `getsid` is never `S`, and two hooks of the same
conversation do not share a value. A helper agent's hooks have separate values again. The
SessionStart payload's `source` is `startup` for a session and a nested `claude -p`, and `clear`
after `/clear`, so `/clear` can still be told apart without the terminal session.

Verdict: does not — every hook runs in a detached shell session of its own, so its terminal
session identifies neither the pane nor the conversation.

## Codex 0.180.0

| Case | Hook event | Terminal session of the hook |
|---|---|---|
| A session's first prompt | `UserPromptSubmit` | `A`, parent = the shared app-server daemon |
| The turn ends | `Stop` | `B`, different from `A`; same parent daemon |
| After `/new`, new conversation's prompt | `UserPromptSubmit` | `C`, different from `A` and `B`; same parent daemon |
| Its turn ends | `Stop` | `D`, different from `C` |
| `codex exec` started by a shell command | `UserPromptSubmit`, `Stop` | `E`, `F`, each its own shell, same daemon |

Codex runs every hook in its per-home app-server daemon; hooks are its children and each gets a
detached shell session of its own. The daemon is shared by every Codex pane using that home
(DEC-126), so even a daemon's session could not name a pane.

Verdict: does not — hooks run in the shared app-server daemon and each in its own detached shell
session, never in the pane's terminal session.

## Grok Build 2.0.25

| Case | Hook event | Terminal session of the hook |
|---|---|---|
| A session starts and its first prompt runs | `SessionStart`, `UserPromptSubmit`, `Stop` | `A`, the Grok process's own terminal session `S` |
| After `/new`, new conversation starts and runs | `SessionStart`, `UserPromptSubmit`, `Stop` | `A` again — same terminal session, new conversation id |
| Nested `grok -p` started by a command | `SessionStart`, `UserPromptSubmit`, `Stop` | `B`, different from `A` (the command's own terminal session) |
| Helper subagent started by Grok's agent tool | `SubagentStart`, its `UserPromptSubmit`, `SubagentStop` | `A` — the pane's terminal session; its payload carries `subagentType`/`agent_type` and its `sessionId` is the helper's own |

Grok runs each pane's hooks in that Grok process's terminal session; `/new` replaces the
conversation inside the same process and leaves the session id the same. An agent one of its
commands starts runs in the command's own terminal session. A helper subagent shares the pane's
terminal session, so its events are ignored by the licence's `foreign` predicate instead
(`subagentType`/`agent_type` in the payload).

Verdict: keeps its terminal — the session and every new conversation after `/new` share the
pane's terminal session, while an agent started by a command has another.

Not measured: helper subagents of Codex; Claude hooks in a second pane sharing one home (its
rows already show each hook in a detached shell session); Codex in a second home (one shared
daemon per home is documented, DEC-126); Antigravity's own measurement is
`docs/acceptance-agy-hooks.md`.
