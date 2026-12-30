# Compacting: what each agent's own call does

Date: 2026-12-30. Task: message-routes Sub-plan 4, 3.1.

OpenCode 2.6.7 and Codex 0.180.0, each in throwaway homes against a stand-in model on 127.0.0.1,
with its panes on private tmux servers. OpenCode ran in bubblewrap with its own network, on the
shared service and on a private server, with the same result. No account and no provider was used.
The stand-in took 3 to 4 seconds over a summary.

| | the call | the answer |
|---|---|---|
| OpenCode | `POST /api/session/{id}/compact` with `{}` | 200 and an inbox item: `type: "compaction"`, `delivery: "steer"` |
| Codex | `thread/compact/start` with `{threadId}` | `{}`, within 1 ms |

Both answer at once, before anything is compacted. Neither says so when the summary later fails.

## The session is idle

- **OpenCode** draws `Compaction` with a spinner, then the summary under it. A draft in the input
  stays. The model's next request holds the summary and the new message, none of the older ones.
- **Codex** draws `Compacting context`, then `Context compacted · 4s`. A draft stays. To the daemon
  it is a turn of its own: the thread reads `active`, and the turn holds no item until it ends, then
  one `contextCompaction`.

Verdict: OpenCode, an idle session -- it compacts, and the pane shows it.
Verdict: Codex, an idle session -- it compacts, and the pane shows it.

## A turn is running

- **OpenCode** queues it into the turn: the pane draws `Compaction queued`. After the running tool or
  answer it compacts, and a turn that has more to do goes on from the summary alone.
- **Codex ends the turn.** The pane draws `Conversation interrupted`, the turn reads `interrupted`,
  its answer never comes, and the compaction starts. It answers `{}` as for an idle one. A `!`
  command of the owner's is ended too (`command aborted by user`), and so is a compaction that
  already runs, which then starts again.

Verdict: OpenCode, a running turn -- it cuts in after the next step, so ask first.
Verdict: Codex, a running turn -- it ends the turn without a word, so ask first.

With a question open, OpenCode took the call (200), kept the question, and compacted after the
answer.

## What tells that it finished

- **OpenCode**: the session works until then, and it ends in a "finished" event, as a turn does. One
  that is interrupted ends in "interrupted". A second call right after draws `Nothing to compact yet`.
- **Codex**: the turn reads `completed`. **No hook of ours fires**, so no "finished" event comes, and
  the project's own `working` stays false throughout.

Verdict: finished -- OpenCode tells it as a turn's end; on Codex only the daemon and the pane do.

## The context figure afterwards

- **OpenCode**: 4899 tokens before. The figure stays until the next answer, then reads 3218.
- **Codex**: 14448 before. It writes a new count with the compaction: 9230. The next answer replaces
  it with the model's own.

Verdict: the figure falls on both -- on Codex at once, on OpenCode with the next answer.

## A message sent while it compacts

- **OpenCode** takes a steered one, and the model reads it once, after the summary.
- **Codex** refuses a steer (`cannot steer a compact turn`, `docs/acceptance-steer.md`). The relay
  then held the message for the next "finished" event, and none came: it was still waiting when the
  compaction had ended.

Verdict: on Codex a message must not be held for a compaction to end.

## The conversation the pane has left

After `/new`, a call with the old conversation's id compacted that one on both agents. The pane
showed nothing of it.

Verdict: neither agent looks at the pane -- address only the conversation it shows.

## Nothing to address

OpenCode answers 404 for a conversation it does not have, and for a session nobody has written to.
Codex compacts such a session once its thread is loaded, and refuses a thread that is not.

Not measured: a real provider's summary, since the stand-in showed every case. A summary that is
longer than the model's window. Codex with a question open: the thread reads `active` then too. A
compaction that either agent starts by itself at the moment of the call.
