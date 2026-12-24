# Antigravity's Remote Control, measured (2026-12-24)

Antigravity CLI 1.6.4, a personal account, Linux with systemd. The daemon was started seven times, for
under 20 seconds each. Addresses, links, ids and the instance name are left out.

Verdict switch: offered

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
