# Antigravity's Remote Control, measured (2026-12-24)

Antigravity CLI 1.6.4, a personal account, Linux with systemd. The daemon was started seven times, for
under 20 seconds each. Addresses, links, ids and the instance name are left out.

Verdict switch: offered
Verdict launch: offered

`stop` ends no running session, and on and off are told apart by the first line of `status`. The owner
keeps the switch knowing what a start can resume and spend (section *Start*), and that it comes back
after a restart (section *What it installs*).

## Status readings

`agy remote-control status` exits 0 in each case below. The state is on the first line.

| Case | First line |
|---|---|
| never started, or stopped | `Daemon status: inactive` |
| running | `Daemon status: active` |
| signed out (an empty home), daemon never started | `Daemon status: inactive` |
| no address of the user's systemd in the environment, daemon running | `Daemon status: Failed to connect to bus: No medium found` |

So the exit status says nothing, and a first line that is neither word is "unknown", never "off".
Signed out reads like stopped, so `status` cannot tell that a start would fail. `start` returned with the
state already `active` each time. A failed daemon was not seen.

## Start

`agy remote-control start --session` took 1.3 s, exited 0, and `status` read active 0.3 s later.

- **It resumes unfinished conversations and runs a model turn in each, without being asked.** Two
  seconds after the start, 20 conversations got the message "All your background tasks have been stopped
  due to server restart. […] Please resume your work and restart tasks as needed." and the model
  answered. All 20 were conversations that earlier drills had left in the middle of a turn. Five tool
  calls followed: one listing of helper agents, which ran, and four shell commands, which were cancelled
  when the daemon was stopped. The weekly limit went from 8.9 percent left to 0.
- **Which conversations it resumes:** those whose session was closed in the middle of a turn or with a
  question standing. A finished conversation, one whose question was denied and one whose turn ended in an
  error were not resumed at the next start. Antigravity's list does not mark them
  (`conversation_summaries.db` has the same values for both kinds). With none left unfinished, five starts
  resumed nothing, and the one made with no turn of ours beside it spent nothing.
- **A second start restarts a running daemon** (the journal shows it stopped and started again).

## Stop

`agy remote-control stop` took 1.0 s, exited 0, and `status` read inactive. A second one took 0.7 s and
also exited 0.

## Running sessions

A session as this project launches it (`--no-server`), in a throwaway folder, driven by the service's own
terminal code:

| The session, when the daemon starts | What happened |
|---|---|
| idle | nothing; the next message was answered |
| a turn running | the turn ran on, and got no message to resume |
| a permission question standing | the card stayed as it was, and a Deny from here was taken; nothing ran |

With the daemon on, the last row of the waiting pane also said `⚑ 1 needs you · alt+[ agents`. After
`stop` the session took a message and answered. A stop while a turn may still have been running did not
end the session; that the turn was still running then was not proven.

`status` names no conversation, and the daemon's log did not name ours. Whether Antigravity's app lists the
session was not seen: that takes the owner's phone.

## Signed out

In an empty home, `start --session` printed `Error: not signed in: run `agy`, sign in, then run `agy
remote-control start`` and exited 1, before it reached for systemd. With no way to reach the user's systemd,
`stop` exits 1 with `Error: failed to reload systemd`.

## What it installs

- `~/.config/systemd/user/antigravity-cli-daemon.service`, with `ExecStart=<agy> remote-control serve`,
  `Restart=on-failure` and `WantedBy=default.target`, and its link in `default.target.wants`: the unit is
  enabled. `stop` removes both.
- **`--session` does not mean "until logout, once".** An enabled unit starts again with the user's
  systemd, so at each login. Where lingering is on, as on this host, that systemd starts with the computer
  and does not end at logout. Read from the unit and from `loginctl`; no logout was tried.
- After `stop` these stay in `~/.gemini/antigravity-cli/`: `antigravity-oauth-token-unified` (0600),
  `antigravity-oauth-token-unified-session` (empty), `antigravity_state.pbtxt`, and
  `remote-control-serve-telemetry.json`. The instance name stays assigned.

## What it prints

`start` and `status` print the account's address and a link. `status` also prints the instance name:
the computer's name and a few words that the first start adds. The
journal holds the account's address.

## Launch connected

`agy --no-server --settings '{"usageIndicators":["context"]}' --remote-control` opens a connected session
(2026-12-24). The flag stood last, and also before a second `--settings` (the Ask choice). It was tried with

| Permission choice | Arguments beside the flag | Result |
|---|---|---|
| Ask | a second `--settings` with `toolPermission` | connected, and a command raised its card |
| Full access | `--dangerously-skip-permissions` | connected |

The folder's trust question comes first and was answered as in any launch. The pane then runs
`/remote-control` by itself, which takes no turn. `settings.json` was the same afterwards.

## Screens when connected

The start adds one block above the box, and nothing below it changes (`remote_idle.txt`,
`remote_idle_50.txt`, `remote_busy.txt`, `remote_busy_50.txt`; name and link ids replaced):

```
> /remote-control
  ⎿  Remote control on for this session.
     Hostname: <computer's name and a few words>
     Open https://antigravity.google.com/r/<id>-v2 on another
     device to take over.
```

Read by the service's own rules: the empty box is idle at 100 and 50 columns, typed words are a draft, a
turn is busy at both widths, and a command's card is a dialog whose Deny was taken from here. The context
mark stays, and `Ctrl+D` twice ends the session. **The link is on the screen**, so a picture of the pane or
its text carries it. Whether opening it asks for a sign-in was not tested.

## With and without the daemon

The flag does not need the daemon: every connected launch but one ran with it inactive, and none started it.
Each launch had a new name and a new link of its own. The daemon has one name for the computer.

Started beside a connected session, the daemon left it idle, and after `stop` the session showed no notice
and took a message. Which of the two the phone lists, and whether a connected session stays reachable
after the daemon stops, was not seen: that takes the owner's phone.

## Resume connected

`--conversation <id> --remote-control` resumes and connects. The block then ends in
`on another device to continue this conversation.` and its link also names the conversation. It reads idle.

## Not available

| Case | What the pane shows | Read as |
|---|---|---|
| Signed out (an empty home) | Antigravity's sign-in list, as without the flag | a dialog |
| No way out to the network (a proxy address where nothing listens) | the block says `Remote control is disabled by organization policy.`, above an empty box whose rows name no model and carry no context mark | unknown |

The unknown screen comes from the missing network, not from the flag: a launch without the flag draws the
same box and reads unknown too, while one with a network reads idle within a second of its trust answer. So
a failed connection adds one line to the pane, with a reason that is not the real one, and nothing else. Pulling the network under a session that is already connected was not tried.
