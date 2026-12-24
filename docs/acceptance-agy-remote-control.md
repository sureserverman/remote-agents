# Antigravity's Remote Control, measured (2026-12-24)

Antigravity CLI 1.6.4, a personal account, Linux with systemd. **Unfinished: no verdict is given.** The
daemon was started once, for 15 seconds, and the measurement was stopped because of what it did
(section *Start*). Addresses, links, ids and the instance name are left out.

## Status readings

`agy remote-control status` exits 0 in each case below. The state is on the first line.

| Case | First line |
|---|---|
| never started, or stopped | `Daemon status: inactive` |
| running | `Daemon status: active` |
| signed out (an empty home), daemon never started | `Daemon status: inactive` |
| no address of the user's systemd in the environment, daemon running | `Daemon status: Failed to connect to bus: No medium found` |

So the exit status says nothing, and a first line that is neither word is "unknown", never "off".
Signed out reads like stopped. Starting and failed were not seen.

## Start

`agy remote-control start --session` took 1.3 s, exited 0, and `status` read active 0.3 s later.

- **It resumes unfinished conversations and runs a model turn in each, without being asked.** Two
  seconds after the start, 20 conversations got the message "All your background tasks have been stopped
  due to server restart. […] Please resume your work and restart tasks as needed." and the model
  answered. All 20 were conversations that earlier drills had left in the middle of a turn. Five tool
  calls followed: one listing of helper agents, which ran, and four shell commands, which were cancelled
  when the daemon was stopped. The weekly limit went from 8.9 percent left to 0.
- **A second start restarts a running daemon** (the journal shows it stopped and started again).

## Stop

`agy remote-control stop` took 1.0 s, exited 0, and `status` read inactive. A second one took 0.7 s and
also exited 0.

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

`start` and `status` print the account's address and a link. `status` also prints the instance name. The
journal holds the account's address.
