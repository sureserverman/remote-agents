# OpenCode 2 managed sessions on the shared service (measured)

Date: 2026-12-17
Task: 2026-12-17 shared service plan, Stages 1 to 4. Honors DEC-126, DEC-145.
Measured build: `opencode v2.5.1`, Linux x86-64, tmux 3.4, local loopback model, private HOME.

## How this was measured

Every run starts its own shared service inside `bwrap --unshare-net --unshare-pid` with a private
HOME, because port 49374 belongs to the whole machine. The owner's service, login and panes were
never contacted. No password, link, token or screen text is recorded here.

```text
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_opencode_shared_service.py tests/live/test_opencode_pairing_scope.py
```

The rows marked *probe* came from scratch probes in the same lab and have no kept test.

## Launch and identity

| Question | Observed |
|---|---|
| Does a pane start a stopped service? | Yes, at once, and the service inherits the pane's environment. So the pane carries no `REMOTE_AGENTS_*` name and no password |
| With `disabled: true` in OpenCode's settings | A plain pane opens and starts no shared service |
| What tells two sessions on the service apart | The conversation id in each event. The process carries no identity |
| How often one event reaches the plugin | Three times: the service loads three copies of it in one process. Each event has one id, and one notice is sent per id |
| A plugin replaced while the service runs | Loaded by itself within the next turn, in open and new panes (*probe*) |

## Turns, requests and stops

| Action | Observed |
|---|---|
| Restart of the service during a turn | The turn is not lost. OpenCode continues it by itself |
| Restart while an approval waits | It returns once, under a new id. The old id answers nothing |
| Interrupt while an approval waits | The turn and the request end. The pane keeps drawing the question for good. A pane reopened on the conversation works |
| Interrupt of a parent with a running subagent | The subagent goes on. It has its own conversation, which names its parent |
| Interrupt of a subagent | The parent starts a new turn within 0.01 s. So a stop interrupts the whole family and waits for quiet |
| Close of a pane | The turn and its request stay alive on the service |

## Pairing

| Action by a paired client | Observed |
|---|---|
| Answer the approval of a managed session on the service | 204. The original pane continues |
| Send a prompt to it | 200. The original pane runs the turn |
| List a managed session on a private server | Listed |
| Answer that session's request | Nothing is settled: 404 for the real id. `acceptance-opencode-pairing-scope.md` also saw a copy of the request, which took a 204 and changed nothing |
| Any request after clients were revoked | 401 |

## Host actions with managed panes open

| Action | Observed |
|---|---|
| Stop the service | It does not hold. A pane starts it again at once, under a new process |
| Revoke clients | New process, new password. Both panes stayed open; a waiting approval returned under a new id and was answered; the other pane ran another turn |

## The whole journey, from each surface

Run once from the bot (its production composition, with an in-memory chat for Telegram) and once
from the real `remote-agents tui` process in a terminal. Release 0.81.2 installed its plugin and
launched a session first. The current build then took over the same database and tmux server.

| Step | Observed on both surfaces |
|---|---|
| A session launched by 0.81.2, after the upgrade | Same pane and process. It takes a message and finishes a turn |
| Mint a link | Asked first. Names the 0.81.2 session and the private one as out of reach, and not the shared one |
| The paired client answers the 0.81.2 session and the private one | Their panes go on waiting. The owner then answers |
| The owner's turn, then the client's turn, in the shared session | Each runs once, in the same pane |
| Stop the service | Refused: one managed session uses it. The service keeps its process |
| The same two turns after a service restart | Each runs once, in the same pane, with the same client token |
| Revoke clients, while the shared session waits on an approval | Asked first, with the count. The client's token answers 200 before and 401 after. The approval comes back under a new id, and the owner's answer finishes the turn |
| The owner's next turn | Runs, in the same pane |
| Internet pairing | Not offered |

While a pane comes back from a restart the bot answers "Not sent — the agent's screen wasn't
recognised" and types nothing. A second press a moment later is sent.

## Not shown here

- A real phone. No route reaches this host while internet exposure is withheld.
- Any of this on macOS.
