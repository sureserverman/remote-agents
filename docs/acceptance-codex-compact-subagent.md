# Codex: compacting a conversation whose sub-agent is at work

Date: 2027-01-01. Task: agent-state Sub-plan 5, 3.3 (BL-225).

Codex 0.180.0 in a throwaway home on `scripts/dev/drill_tmux.sh`'s private server, with a stand-in
model on 127.0.0.1: no login, no quota. The parent's turn started one sub-agent and ended. The
sub-agent ran one `sleep 12` and then answered with a report. `thread/compact/start` was called for
the parent, as `adapters/agents/codex/compact.py` calls it. Each case ran once with each of Codex's
two kinds of sub-agent tools: v1, and v2 (`multi_agent_v2 = true`).

## Verdicts

Verdict (the parent meanwhile): it reads `idle` from the end of its own turn, 12 s before its sub-agent ends. `docs/acceptance-paused-turns-others.md` found the same.
Verdict (the sub-agent): a compaction of the parent does nothing to it. Its turn went on and read `completed`.
Verdict (its report): it is not lost. The parent's model read it in its next turn, also when it came in the middle of the compaction.
Verdict (a press on Compact): busy while the sub-agent works, and started once it has ended, on both kinds.

## What was seen

| The compaction | v1: the report is read | v2: the report is read |
|---|---|---|
| none | next turn, first request | next turn, second request |
| over before the sub-agent ended | next turn, first request | next turn, second request |
| running while it ended (the summary took 14 s) | next turn, first request | next turn, second request |
| started after it had ended | by the model that wrote the summary, and then only in the summary | next turn, first request |

- v1 puts the report into the conversation as the owner's words, `<subagent_notification>`, so a
  later compaction summarises it like all else. v2 keeps it as mail, `agent_message`, until the
  parent runs again.
- `thread/loaded/list` names the sub-agent, and `thread/read` of it gives `parentThreadId` and its
  own `status`. The thread Codex writes a title with has no parent and is `ephemeral`.

## What was built

Nothing breaks, so the answer "busy" is a choice and not a repair. The session is at work: it waits
for a report, and OpenCode's compact answers the same. Compact now asks about every loaded thread
whose line of parents leads to the one it would compact, and answers busy while one is `active`.

Not measured: a real model, since the stand-in showed every case. A parent that wants to wait for or
write to its v1 sub-agent after a compaction: the id it was given may not be in the summary. Two
sub-agents at once, and a sub-agent of a sub-agent (covered by a test on a made-up daemon only). A
sub-agent that asks the owner something meanwhile. macOS.
