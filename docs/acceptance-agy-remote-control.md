# Antigravity's Remote Control, measured (2026-12-24)

Antigravity CLI 1.6.4, a personal account, Linux with systemd. The daemon was started seven times, for
under 20 seconds each. Addresses, links, ids and the instance name are left out.

Verdict switch: offered
Verdict launch: offered

`stop` ended none of the sessions it was tried beside: idle, a turn running, a question standing (section
*Running sessions*). The first line of `status` tells running from not running. It does not tell signed out
from stopped, and starting and failed were never seen. "Offered" stands all the same: signed out, a start
refuses and changes nothing, so the switch learns it there, and any other first line is read as unknown.
The owner keeps the switch knowing what a start can resume and spend (section *Start*), and that it comes
back after a restart (section *What it installs*).

## Status readings

`agy remote-control status` takes 0.3 s and exits 0 in each case below. The state is on the first line.

| Case | First line |
|---|---|
| never started, or stopped | `Daemon status: inactive` |
| running | `Daemon status: active` |
| signed out (an empty home), daemon never started | `Daemon status: inactive` |
| no address of the user's systemd in the environment, daemon running | `Daemon status: Failed to connect to bus: No medium found` |

So the exit status says nothing, and a first line that is neither word is "unknown", never "off".
Signed out reads like stopped, so `status` cannot tell that a start would fail. `start` returned with the
state already `active` each time, so "starting" was not seen, and neither was a failed daemon. Whether
`inactive` can stand beside a unit that is still enabled, and would so come back, was not seen either.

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
  The other four stood beside turns of ours, so what they spent cannot be told apart.
- **What a resumed turn may do was not measured.** The four shell commands were cancelled by the stop;
  whether they were running or waiting for an answer is not known, nor under which permission choice a
  resumed conversation runs. Assume that it can run commands with nobody asked.
- **A start that nobody pressed was not tried** (a boot, a login, a restart after a crash). It runs the
  same `remote-control serve`, so assume that it resumes too: work cut off by a crash, a reboot or a force
  stop can go on by itself.
- **A second start restarts a running daemon** (the journal shows it stopped and started again). It took
  1.3 s, exited 0 and printed the same three lines.

**Through our own switch** (`tests/live/test_agy_remote_control.py`, 2026-12-24): on made the daemon's unit
active, a second on kept the same process, and off made it inactive. A session opened before took typing
after each. The weekly limit read 75.71 percent left before and after, with nothing unfinished to resume.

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

With the daemon on, the last row of the waiting pane also said `⚑ 1 needs you · alt+[ agents`.

| The session, when the daemon stops | What happened |
|---|---|
| idle | it took a message and answered |
| a turn running | the turn ran to its end. One was seen busy just before the stop; of another, the model's answer began 1.3 s after the stop, by the session's log |
| a permission question standing | the card stayed, and the Deny was taken after the stop |

`status` names no conversation, and the daemon's log did not name ours. Whether Antigravity's app lists the
session was not seen: that takes the owner's phone.

## What it exposes

From Antigravity's page (https://antigravity.google/docs/remote-control.md, read 2026-12-24), **not seen here,
for it takes the owner's phone:**

- Whoever is signed in to the same Google account, in a browser or in the phone app, can select this
  computer, open any folder on it or make a new one, start agent tasks and see the active conversations.
- The daemon starts at boot, stays after a logout, and comes back by itself after a crash.
- It is also the shared server for sessions that are set to use one. Ours are started with `--no-server`.
- A connected session has a tunnel of its own, open for as long as that `agy` runs or until
  `/remote-control off`. So turning the daemon off does not cut it, and "off" must not be told as "this
  computer cannot be reached".

A conversation started from the phone runs in the daemon and not in a pane of ours, so this project neither
shows nor manages it. With which permissions it runs was not found on the page.

## Signed out

The environment was `env -i` with a new `HOME`, a `PATH` and a `LANG`, so with no address of the session bus.
There `start --session` printed `Error: not signed in: run `agy`, sign in, then run `agy
remote-control start`` and exited 1, before it reached for systemd. With no way to reach the user's systemd,
`stop` exits 1 with `Error: failed to reload systemd`.

**This is not to be repeated as a safe test.** In 1.6.3 an empty home was still signed in, through the
keyring (`docs/acceptance-agy-screens.md` § Signed out). Here an empty home was signed out with the bus's
address and without it. Whether 1.6.4 changed that, or the first start of the daemon did when it wrote its
login file (section *What it installs*), is not known. A start that turns out signed in resumes conversations.

## What it installs

- `~/.config/systemd/user/antigravity-cli-daemon.service`, with `ExecStart=<agy> remote-control serve`,
  `Restart=on-failure` and `WantedBy=default.target`, and its link in `default.target.wants`: the unit is
  enabled. `stop` removes both.
- **`--session` does not mean "until logout, once".** An enabled unit starts again with the user's
  systemd, so at each login. Where lingering is on, as on this host, that systemd starts with the computer
  and does not end at logout. Read from the unit and from `loginctl`; no logout was tried.
- **The first start wrote a login token to disk**, `antigravity-oauth-token-unified` (0600) in
  `~/.gemini/antigravity-cli/`, and `stop` leaves it. So stay `antigravity-oauth-token-unified-session`
  (empty), `antigravity_state.pbtxt`, and `remote-control-serve-telemetry.json`. The instance name stays assigned.

## What it prints

Every line, with the private words named. No line but those marked holds one.

| Command | Lines |
|---|---|
| `start` | `Remote-control daemon started.` · `Signed in as: ` **address** · ``Run `agy remote-control status` to get this machine's instance name, then open `` **link** ` to find it.` |
| `stop`, also when already stopped | `Remote-control daemon stopped.` |
| `status` | `Daemon status: …` · `Active since: …`, only when active · `Instance name: ` **name** ` (find it at ` **link**`)` · `Signed in as: ` **address** |
| `status`, on the error output | `Check logs with: journalctl --user -u antigravity-cli-daemon.service -n 50` |

**The instance name shares its line with the link**, so it ends at ` (find it at `. It is the computer's name
and a few words that the first start adds. The journal holds the account's address.

## Launch connected

`agy --no-server --settings '{"usageIndicators":["context"]}' --remote-control` opens a connected session
(2026-12-24). The flag stood last, and also before a second `--settings` (the Ask choice). It was tried with

| Permission choice | Arguments beside the flag | Result |
|---|---|---|
| Ask | a second `--settings` with `toolPermission` | connected, and a command raised its card |
| Full access | `--dangerously-skip-permissions` | connected |

The folder's trust question comes first and was answered as in any launch. The pane then runs
`/remote-control` by itself, which takes no turn. `settings.json` was the same afterwards.

**The connection is the session's, not the conversation's** (1.6.4, 2026-12-25). A conversation that had been
connected and had taken a turn was resumed 11 times without the flag. By Antigravity's own logs, none of
the 11 started a connection; the launch with the flag logged one.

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
mark stays, and `Ctrl+D` twice ends the session. The block was drawn when the box was first read, at the
first look after the trust answer; which of the two came first was not seen.

**The link is on the screen, so whatever reads the screen carries it.** In this project that is Inspect in
the bot, which sends the pane's text to the owner's chat, and the console's own view of the output. Claude's
remote link stands in its pane, and goes the same way. A narrow pane breaks the link over two rows, after
`/r/`, so no pattern for one row finds it. Antigravity's page says that it is opened "signed in to the same
Google Account"; that was not tested, so treat it as private.

## With and without the daemon

The flag does not need the daemon: every connected launch but one ran with it inactive, and none started it.
Each launch had a new name and a new link of its own. The daemon has one name for the computer. (The
fixtures write the same stand-in for both.)

Started beside a connected session, the daemon left it idle, and after `stop` the session showed no notice
and took a message. By Antigravity's page the phone lists both, each under its own name. That was not
seen.

## Resume connected

`--conversation <id> --remote-control` resumes and connects. The block then ends in
`on another device to continue this conversation.` and its link also names the conversation. It reads idle.

## Not available

| Case | What the pane shows | Read as |
|---|---|---|
| Signed out (an empty home) | Antigravity's sign-in list, as without the flag | a dialog |
| No way out to the network (a proxy address where nothing listens) | the block says `Remote control is disabled by organization policy.`, above an empty box whose rows name no model and carry no context mark | unknown |

The unknown screen comes from the missing network, not from the flag: a launch without the flag draws the
same box and reads unknown too, while one with a network reads idle within a second of its trust answer. In
this one kind of failure the flag so adds one line to the pane, whose reason is not the real one. A policy
that really forbids it may say the same (the page gives another sentence for that, `Remote control is not
enabled for your account.`), and a connection that fails with the network up was not tried. Pulling the network under a session that is already connected was not tried.
