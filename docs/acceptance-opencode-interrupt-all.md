# Acceptance: ending an OpenCode session with its family (2026-12-27)

Backlog-sweep Sub-plan 3, Task 2.1 — the measurement behind BL-179.

OpenCode 2.6.7 on Linux, with a local loopback stand-in model, a throwaway `HOME` and project,
the service's generated activity plugin and roster, and no login or metered provider. The
shared server ran its fixed-port service inside bubblewrap with private network and process
namespaces; the private server ran `opencode serve` on its own free loopback port. No tmux
server was opened (the API was driven directly), and
`python3 scripts/dev/reap_drill_leftovers.py --check` reported nothing afterwards.

Each measured family started in one folder: parent **P**, which delegated to child **C**, which
delegated to grandchild **G**. A separate session **S** ran in the same folder but had no
parent relationship. P's own turn was then running slowly, C was streaming after spawning G,
and G was waiting on a shell permission ask, so the active map held all three plus S:
`at_work(P)` returned **C, G, P** (in that order). The family loop below is the one in
`opencode/shared.py`'s `end_turn`: poll `at_work(P)` and interrupt any conversation in it at
most once a second, stop after two empty polls 0.3 s apart, with a 5 s deadline.

Verdict: on both the shared server and a private server, a family is the parent and every
descendant by `parentID` (here depth two), never a same-folder sibling; interrupting the
family ends all of them in 1.6–2.1 s with every interrupt call under 30 ms, well inside the
5 s deadline; a queue message waiting on a running parent stays in the inbox and runs on a
later turn, while a steering message (and either kind of message that starts a new parent
turn) is consumed and lost; the bot spools two `interrupted` records for the managed parent
(one per parent interrupt call) and none for the child, grandchild or sibling, which one
activity pass collapses to one Interrupted notice for the session.

## Which sessions a family holds

| Session | `parentID` | In `at_work(P)` | Ended by the loop |
|---|---|---|---|
| P (managed parent) | none | yes | yes |
| C (child) | P | yes | yes |
| G (grandchild) | C | yes | yes |
| S (same-folder sibling) | none | no | no |

`GET /api/session/{id}` gives `parentID` for C and G, so lineage walking reaches C, G and P
and excludes S. Both engines behaved the same: after the loop `running` still held only S and
`at_work(P)` was empty. The loop interrupted C and P twice (the child's cancellation wakes the
parent, starting another parent turn); G once.

## Queued and steering messages

Measured on both engines through `POST /api/session/{id}/prompt` (`delivery: "queue"` or
`"steer"`) while P was running alongside C and G:

| Delivery | In inbox before | After the family loop | Seen by the model during the loop | Later |
|---|---|---|---|---|
| `queue` | yes | **still there**, same id and text | no | a following prompt delivers it to the model and empties the inbox |
| `steer` | yes | gone | no | not delivered |

When P's own turn had already ended and only C and G were working (the BL-179 own-turn-ended
case), sending either a `queue` or a `steer` message started a new P turn immediately (inbox
empty, P active); the family loop interrupted that turn after the model had seen the message,
so the message was consumed and lost. Plain `interrupt` of P alone left both a `queue` and a
`steer` item waiting in the inbox after 1.5 s (measured on the private server).

So the cost is exact: a message that had started or starts a turn — a steering message, or a
queue/steer message sent while P's own turn is idle — is lost with the family; a `queue` item
waiting behind a still-running P turn survives in OpenCode's inbox and is delivered on a
later turn rather than dropped.

## Call times against the 5 s deadline

Every interrupt answered `{"interrupted":true}` (200). Latencies are the HTTP call round
trips; the loop total includes the once-a-second re-interrupt window.

| Engine | Trial | Interrupt calls (ms, in order) | Loop total (s) | Timed out at 5 s |
|---|---|---|---|---|
| private | queue | 4.8, 29.4, 17.2, 3.6, 4.8 | 2.047 | no |
| private | steer | 5.8, 23.2, 12.3, 3.3, 7.6 | 1.813 | no |
| shared | queue | 3.5, 15.6, 6.9, 4.0, 2.9 | 1.758 | no |
| shared | steer | 1.3, 19.7, 6.8, 1.8, 4.2 | 1.649 | no |

All measured calls were below 30 ms against `OpenCodeApi.REQUEST_TIMEOUT_SECONDS` (5.0 s);
the longest family loop was 2.047 s against the 5 s `end_turn` deadline. The idle-parent
runs on both engines took 1.47–1.49 s each, with the slowest single call 21.3 ms.

## Notices the bot would send

With the generated activity plugin installed and the parent conversation on the roster, each
trial on each engine spooled **two** `session.execution.interrupted` records for the managed
parent session (one for each parent interrupt call). Nothing was spooled for C, G or S: the
plugin reports only rostered conversations, so subagent events are dropped. In one activity
pass the bot's notification policy collapses same-session same-kind rows to one line, so the
bot sends **one** Interrupted notice for the session (a second pass would add no new alert
kind); the child, grandchild and sibling produce none.

Not measured: a nested family deeper than parent → child → grandchild, a child with a sibling
subagent of its own, a permission ask or form open on the parent when the family is interrupted,
a message queued while the parent is waiting on an approval, a failed/interrupted HTTP call
against a wedged server near the 5 s bound, OpenCode versions other than 2.6.7, and telemetry
from a real Telegram chat (the notice count is read from the spooled records and the
notification policy).
