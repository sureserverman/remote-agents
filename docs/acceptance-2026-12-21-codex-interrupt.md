# Codex's interrupt over its daemon, measured (2026-12-22)

Verdict: `turn/interrupt` interrupts, by the turn's own id. No key is sent.

Codex 0.179.0 with a private `CODEX_HOME`, its own daemon and a stand-in model. No account was
used, so no quota was spent.

| Case | Answer |
|---|---|
| A turn is running | `thread/turns/list` names it (`inProgress`, id, start time). |
| `turn/interrupt` with its id | Confirmed in about 0.05 s. The pane drew `■ Conversation interrupted`; the session stayed open. |
| Text was in the box | It stayed. |
| `turn/interrupt` with another turn's id | Refused: `expected active turn id … but found …`. |
| The turn already ended | Refused: `no active turn to interrupt`. |
| Nothing was sent to the thread yet | `thread/turns/list` is refused (`not materialized yet`), so its status is asked first: `idle`. |
| The session was resumed (`codex resume <id>`, its daemon ended first) | The turn is found under the id it resumed, and ends the same way. |
| The thread is not on this daemon | `thread not loaded`. Interrupt is not offered. |

The last lines were run through `CodexTurnInterrupt` itself. A session started with a permission
flag runs off the daemon (DEC-139), so its turn cannot be interrupted from here.
