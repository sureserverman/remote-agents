# Codex: a second client's answer to an approval, measured (2026-12-23)

Verdict: offered
Evidence: the table below, from the real Codex 0.180.0, its own daemon and a private `CODEX_HOME`.

A stand-in model asked for one harmless copy in a scratch folder, with `approval_policy =
"on-request"`, which is what "Ask me" sets. Codex stood at 96% of its week, so the owner's login was
not used.

| Case | What happened |
|---|---|
| A second client calls `thread/resume` and the thread asks | It receives `item/commandExecution/requestApproval`, with the command, the folder and the reason. The pane draws its own question too. |
| It replies `accept` | The command ran, the pane's question closed, and the next turn worked. |
| It replies `decline` | The command did not run, the turn went on, and the next turn worked. |
| The owner answers in the pane | The client gets `serverRequest/resolved`. A reply it sends after that changes nothing. |
| The client connects 4 s after the ask | `thread/resume` sends the request again, under the same id. |
| The client leaves without answering | The pane's question stays, and answers. |
| A file edit outside the writable folders | `item/fileChange/requestApproval`; `accept` wrote the file and `decline` did not. |

```json
{"method": "item/commandExecution/requestApproval", "id": 3, "params": {"kind": "command",
 "itemId": "…", "turnId": "…", "threadId": "…", "reason": "Copy one file?", "cwd": "…",
 "command": "/bin/bash -lc 'cp /etc/hostname made.txt'",
 "availableDecisions": ["accept", {"acceptWithExecpolicyAmendment": "…"}, "cancel"]}}
```

`decline` is not in `availableDecisions`, and was taken. `cancel` also ends the turn.

## What the service has to know

- **No standing connection is needed for a command.** The service can connect when it shows the ask,
  leave, and connect again for the press.
- **A file edit does not say which file.** The path and the change are only in `item/started`, sent
  before the ask to a client that was already there. A client that comes later finds them neither in
  the request nor in `thread/turns/list` nor in `thread/items/list`. An edit that cannot be shown must
  not be offered for approval.
  **Corrected 2026-12-30:** `thread/resume` sends that client the edit's `item/started` as well, with
  its files (`docs/acceptance-codex-questions.md`).
- Codex 0.180.0 no longer starts with `approval_policy = "untrusted"`. This project never sets it.
