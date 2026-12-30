# Grok: what a shared leader does to a pane's session

Date: 2026-12-30. Task: message-routes Sub-plan 7, 2.1.

Grok Build 2.0.31 on Linux, in throwaway homes on a loopback stand-in model, each pane on a
private tmux server. No login was used, no real turn was spent and no `session.sqlite` was opened.
Nothing here is built: Grok is still typed into.

Without a leader each Grok window runs a background service of its own. With one, windows share it.

## How a pane gets a leader

| Tried in a home that signs in with an API key | A leader |
|---|---|
| `--leader --leader-socket <path>` | yes: a `grok agent leader` process and one shared service |
| `[cli] use_leader = true` | no |
| `[features] shared_daemon = true` | no |

The guide that ships with 2.0.31 says the same: on this route `use_leader` "turns nothing on", and
`shared_daemon` leaves out a window that signs in with an API key.

Verdict: enable -- by the flag `--leader` when the pane is started. The config keys did nothing here.

## A second client on an idle pane

A second Grok window, started with the same flags and `--resume <conversation>`, joined the session.
A prompt typed into it was drawn in the first pane too, answer included, and reached the model once.

A client with no window could not do it. `grok agent --leader … stdio` prints "ignoring --leader: with
Grok's background service it only works when opening the interactive TUI". Its `session/load` was
refused with `held_by_other_process`, and so was that of a plain `grok agent stdio`.

Verdict: pane follows -- yes, one prompt is one turn, but only from a second window. A program would
still have to type, into a window nobody sees.

## A second client while a turn runs

Both windows drew `Queued 1` and `#1` with the text. The running turn went on, and the prompt became
the next turn. A draft in the first pane's input stayed there.

Verdict: busy -- the prompt is queued in both windows and runs after the turn.

## What a leader changes for this project

| | Without a leader | With one |
|---|---|---|
| Hooks of a second pane, on its own conversation | carry that pane's `REMOTE_AGENTS_SESSION_ID` | carry the **first** pane's |
| A permission question | in its own pane | in every window on the session; one answer closes both |
| Another window joins on `--permission-mode bypassPermissions` | it may not send: "Nothing was sent. This session is open in another Grok window", with an offer to take over or fork | the first pane, started on `default`, runs commands without asking |
| Trust question for a new folder | asked | asked |

The hooks run in the shared service, which has the environment of the window that started it. So this
project would file the second session's activity under the first. The payload still names the right
conversation.

The first pane kept running commands without asking after the other window was closed. Its border
showed no mode the whole time. Alone, or beside a window on `default`, it asked each time.

Verdict: what changes -- hooks name the wrong session, and one window's Full access silently becomes
the other's. Trust does not change.

## After the pane is gone

The leader, its service and its socket were still there 6 seconds later and gone at the next look, 15
seconds after. The guide gives 10 seconds after the last window leaves.

The guide also has a setting, `shared_daemon_keep_alive`, off by default, that keeps a service with
work in it for up to 12 hours.

Verdict: after exit -- by default nothing stays for long; the shared service ends by itself within 15
seconds.

Not measured: a home signed in to Grok, where `shared_daemon` may act; the leader's own socket, whose
protocol the maker does not describe; work left running when the last window closes; macOS; any Grok
version but 2.0.31.
