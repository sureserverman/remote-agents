# Operator runbook

## Install, upgrade, and uninstall

**This supersedes the hand-installed unit.** Earlier revisions of this runbook opened by telling
you to put `systemd/remote-agents.service` in place yourself and run `systemctl --user
daemon-reload` and `enable --now` after it. That is no longer the install, and it was never a
whole one: there has never been a macOS file to copy, so a copy-the-unit procedure could only
ever describe one of the two platforms this tool supports. `remote-agents onboard
--install-daemon` renders and registers the daemon the platform it runs on actually uses. The
file under `systemd/` remains a reviewable reference for what the Linux renderer emits — do not
install it by hand.

Distribution is a **pinned tag installed with `uv`** (DEC-057), the same on Ubuntu and on macOS.
Nothing here is packaged for a system package manager and nothing runs as root.

Three prerequisites the bootstrap needs and deliberately does not install: `curl` — implied, it
is how you fetch the script — `git`, which `uv` shells out to for a `git+https://` source, and
`tmux`, which onboarding requires. The script does not pass `--yes` on your behalf, so on a bare
image a missing dependency stops onboarding with the exact `apt-get` or `brew` command printed
rather than escalating privileges for you. Install `tmux` in the provisioning step before this
one, or save the script and run it in a terminal and answer the prompt.

### Installing

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash
```

The line ends at a **running service**, not at an installed executable: after `uv tool install`
it hands off to `remote-agents onboard --install-daemon`. It fetches Astral's `uv` installer
only when `uv` is absent, from a *versioned* URL, and verifies a committed SHA-256 before
executing a byte of it; a mismatch aborts and the fetched bytes never run. An already-present
`uv` is used as-is and nothing is fetched at all.

**A running service is not a finished host, and what is missing is named here rather than left
to `doctor` to reveal.** Nothing on this path installs the Claude status-line hop: not the
bootstrap, and not `remote-agents upgrade`, which re-runs onboarding as a child with
`stdin=DEVNULL`. Onboarding *offers* it, but only in a terminal — so a piped install, which is
the form the one-liner takes, is never asked and installs nothing. Run it yourself afterwards:

```bash
remote-agents install-agent-hooks --provider claude
```

Until it is installed, Claude's row in the `Limits` pane reads `no reading yet` — honest
under DEC-061, and indistinguishable from an agent that genuinely publishes nothing. The
`claude_limits` line of `remote-agents doctor` is the artifact that tells the two apart, and it
does not move `healthy` either way. Nothing else is outstanding for limits: Codex's are asked of
`codex app-server` with its own rollout files as the stamped fallback, and OpenCode's and
Cursor's account limits are opt-in Settings switches, off by default. OpenCode's declared
account shape has one unqualified metered reading (2026-12-26) but is still not qualified, so on its own
account the row reads *withheld, see Settings*; `doctor` reports `opencode_limits_source` and `opencode_plugin` beside
`claude_limits`, without moving `healthy`. The installer's own closing output names the Claude
command for the same reason, so an operator who scrolls back has it without re-reading this
page.

**A piped run cannot prompt.** `curl | bash` makes this script's own remaining text the process's
stdin, so onboarding sees a non-tty and refuses to prompt rather than reading the installer's
bytes as if they were an answer. Supply the three Telegram values through the environment for a
piped run — run onboarding once in a terminal and it names those three variables precisely. To
pass the script an option you need bash's `-s --`, because a piped `bash --no-onboard` is bash's
own option and fails before the script runs:

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash -s -- --no-onboard
```

`--no-onboard` is the installer script's only option, and it belongs to the script rather than to
`onboard`, which has no such flag. It stops once the tool is installed; run `remote-agents
onboard --install-daemon` when you are ready. Because onboarding never runs on that path, its own
report of the status-line hop never prints either — the installer's closing lines are the only
place a `--no-onboard` run hears about it.

The same two steps without the fetched script:

```bash
uv tool install --managed-python \
  "remote-agents @ git+https://github.com/sureserverman/remote-agents@v7.8.1"
remote-agents onboard --install-daemon
```

`uv tool install` puts the console script in `uv tool dir --bin` — `~/.local/bin` here — which a
fresh login shell need not have on `PATH` and which is absent from macOS's default path
outright. `uv tool update-shell` is what the installer's own closing output points you at when
it is missing. Confirm the executable resolves at all with the three read-only commands:

```bash
command -v remote-agents
uv tool dir --bin
uv tool list
```

**The bot token is never a command-line argument, and no flag would take one.** Every process's
argv is readable by every other process on the host and lands in shell history. `--bot-token-file
<path>` names a *file*. `--bot-token` is declared only so that passing it can be refused without
argparse echoing the value back in its own "unrecognized arguments" line, and it is hidden from
`--help` so that advertising it does not invite the mistake. If you have already passed one, the
refusal tells you to rotate that token; nothing can un-leak it.

There is likewise **no `--version` flag**. It exits 2, and the parser redacts what it did not
recognise rather than printing it back:

```text
remote-agents: error: unrecognized arguments: <not shown>
```

Ask `--help` instead, at the top level or on `onboard`, which is the authority on the flag set:

```bash
remote-agents --help
remote-agents onboard --help
```

`--install-daemon`, `--remove` and `--print-daemon-path` are mutually exclusive. Asking for two
is refused by argparse before anything is composed, rather than one of them silently winning.

**Re-running onboarding is safe, and re-running it is what an upgrade does.** It never clobbers
what it did not write: a config you have edited and a credential you pasted are both kept, with a
line saying so, and the daemon is rewritten only when the rendered definition actually changed.
Two side effects are worth knowing. `--install-daemon` means "register *and* start", so it will
bring up a service you had deliberately stopped — stop it again afterwards, or use `--remove`. And
since 0.48.0 it **restarts a service that is running**, upgrade or not, so a bot mid-conversation
drops what it holds in memory (see [when notifications stop arriving](#when-notifications-stop-arriving-and-nothing-complains)).

**Run in a terminal, onboarding offers the Claude status-line hop, and every gate between that
offer and your `~/.claude/settings.json` is a skip rather than an assumed yes.** It is skipped
when stdin is not a tty, because there is nobody to ask and a prompt into a closed pipe is the
thing the credential resolver already refuses to do. It is skipped under `--yes`, which exists
so an unattended run does not
*block* on the dependency prompt: suppressing a question is not answering it, and this is the
step in onboarding that writes a file onboarding does not own. And it is skipped when the hop is
already there, because re-offering something the host has is how a prompt gets trained into
reflexive assent. Only an explicit `yes` installs, and it installs once. Declining changes
nothing about the exit status — the hop is outside the boundary DEC-058 draws — and
`remote-agents install-agent-hooks --provider claude` is available at any later time.

**Its exit status answers for onboarding's own work, not for the whole host (DEC-058).** Zero
means the parts onboarding owns are in place: the system dependencies, the credential file, and
the daemon when `--install-daemon` was passed. The full `doctor` report still prints, and it can
still say `healthy: false` for work that is yours rather than onboarding's — a genuinely fresh
host has no projects registry. Those components are named as outstanding rather than as faults,
on stdout, under `onboarding complete. Still to do, and not part of onboarding:`.

> **On a genuinely fresh host, `add-project` just works — there is nothing to create first.**
> If `~/.claude/projects-registry.yaml` does not exist, `add-project` creates it (and its parent
> directory), then records your project in it, in one step. `doctor`'s `core` component goes
> healthy as soon as that file exists.
>
> A registry that exists but does **not** parse is a different matter and is still refused — this
> creates an absent registry, it never repairs a corrupt one. Fix the file, or move it aside.
>
> **When it creates one, it says so on stderr — read that line.** It names the file it made and
> points at `registry_path`. That notice exists for one failure it would otherwise hide: if
> `registry_path` is wrong — a typo, an unmounted volume, a home baked in on another machine —
> `add-project` will happily create an empty registry *there*, exit zero, and leave `doctor`
> green, while your real registry goes untouched and unused. If you see that notice and you did
> not expect a new registry, check the setting before adding anything else.
>
> *Two decisions sit behind that. DEC-058 refused to let **onboarding** create this file, because
> doing so silently, to make a health check pass, fabricates a record of your projects that
> nobody asked for — and that still holds. DEC-060 allows **`add-project`** to create it, because
> there the operator has asked, in as many words, for a project to be recorded. The accepted cost
> is that an absent registry and a deliberately-emptied one are no longer distinguishable.*
>
> *This was a dead end until 2026-08-26 (BL-003): the writer appends a YAML block sequence item,
> well-formed only after an existing block sequence, so `projects: []` — the one empty spelling
> that read cleanly — was the one the append corrupted. Found by the macOS acceptance drill
> ([`acceptance-2026-08-26-macos-install-drill.md`](acceptance-2026-08-26-macos-install-drill.md))
> and reproducible on Linux.*

### Upgrading (DEC-057)

**0.80.0 is the oldest version you can upgrade from or roll back to** (DEC-185). A tag older than
v0.80.0 is refused: `remote-agents upgrade --version` exits 2 and installs nothing. On an older host,
run `remote-agents upgrade --version v0.80.0` first, following that tag's own runbook, and let the
service start once.

**Rolling back from 0.90.0 or later while the bot waits for a project name:** 0.89.0 does not know
that step and leaves every typed word unanswered. Press **Cancel** under the question, or type
`back`. A keyboard button only sets the step aside; press **Cancel input** after it.

`remote-agents upgrade` does all of this in one command (`--version vX.Y.Z` to name a tag). By
hand: re-run the bootstrap at a newer tag, then re-run onboarding, which re-registers the daemon
and restarts it if it is running:

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash
remote-agents onboard --install-daemon
```

The script pins the tag it was fetched from — the copy on `main` carries the current release —
so fetching it again is what moves you forward. To name a tag yourself, in either direction,
set `REMOTE_AGENTS_VERSION`. It is refused unless it is tag-shaped, and the script prints both
the repository and the version before installing anything:

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | REMOTE_AGENTS_VERSION=v7.8.1 bash
remote-agents onboard --install-daemon
```

**Do not reach for `uv tool upgrade`.** It honours the requirement the tool was installed with,
and that requirement is a pinned tag — so it prints "Nothing to upgrade" and exits 0 having done
nothing, which is worse than no advice at all. Changing the tag is what moves the install. uv
reuses one tool directory across versions, so the daemon definition usually does not change;
re-running onboarding is cheap and leaves the definition alone when nothing moved, and it is what
rewrites the definition on the upgrades that *do* relocate the executable.

**Re-onboarding restarts a running service and proves it** (BL-104, DEC-102). It reads the
service's process id, restarts it (`systemctl --user restart`, `launchctl kickstart -k`), reads the
id again, and prints `restarted: pid A -> B`. Anything short of a new, non-zero id — the restart
failed, the id did not change, no process is running — is reported with the command to run, and
onboarding (and so `upgrade`) exits 1. A service that was stopped is started, not restarted. The
managed agent sessions live on their own tmux server and keep running across the restart; the
console's panes do not pick up the new code until `remote-agents console close` and re-entry.

### Uninstalling (DEC-051)

**The order is the contract here, not a preference.**

```bash
remote-agents onboard --remove      # unregister the daemon and delete what it installed
uv tool uninstall remote-agents     # then take the tool itself away
```

`uv tool uninstall` deletes the console script, so taking the tool away first leaves you nothing
to run the uninstaller with — while the daemon stays registered naming an executable that no
longer exists. Under `Restart=on-failure` on Linux, or `KeepAlive` with `SuccessfulExit` false on
macOS, that is a service which keeps retrying rather than one that is gone. Already done it the
wrong way round? Re-run the installer, then do it in this order.

`--remove` takes away the daemon and nothing else. Your config and your credential file are left
exactly where they are and it prints `left alone:` naming both; an uninstaller that deleted a bot
token would be unrecoverable in the one way that matters.

The sweep is every path any version of this tool ever *caused to exist*, not only the ones this
version writes:

| | Linux (systemd) | macOS (launchd) |
|---|---|---|
| Definition | `~/.config/systemd/user/remote-agents.service` | `~/Library/LaunchAgents/remote-agents.plist` |
| Also swept | `~/.config/systemd/user/default.target.wants/remote-agents.service` | `~/.local/state/remote-agents/remote-agents.log` and `remote-agents.err` |
| Unregistered with | `systemctl --user disable --now remote-agents.service` | `launchctl bootout gui/<uid>/remote-agents` |

The `default.target.wants` symlink is what `enable` writes and `disable` removes. It is in the
ledger because on a host with no session bus `disable` fails, the definition is deleted anyway,
and a dangling link in the supervisor's own directory would then be beyond the reach of any later
`--remove`. The two macOS log files are not rendered by this tool at all — launchd opens them
itself, before the job runs, because the plist names them — and leaving them would leave daemon
output sitting in the state directory after the daemon was gone.

Removal reports honestly in both directions. A host that was never installed to gets `no daemon
installed for <supervisor>` and exit 0, because that is the answer rather than a failure. A host
where the files were swept but the supervisor refused to unregister gets `removed <paths>, but
<supervisor> would not unregister the service` and exit 1 — deleted files plus a supervisor that
still holds the service is not a completed removal.

### Where is the daemon?

```bash
remote-agents onboard --print-daemon-path
```

Real output on this host:

```text
/home/user/.config/systemd/user/remote-agents.service
```

One line and no prose around it, and it changes nothing on the way to answering — it runs ahead
of every branch that would create a directory, write a config, or ask for a credential. This is
what to run when you do not yet know what state a host is in, and it is what the upgrade
contract's own check reads the definition back with. It names the *definition*: on macOS that is
deliberately narrower than what removal sweeps, because the two log files exist on account of the
plist rather than being part of it.

### Cutting a release

One tag, `vX.Y.Z`, releases the service and the planning plugin in `planning/` together. Both carry
that number; `test_the_release_version_agrees_across_all_mirrors` fails when they differ.

1. Set the number in every mirror that test and `planning/scripts/check-version-mirrors.py` read,
   write its entry in `planning/CHANGELOG.md`, and rebuild the six host packages.
2. On the commit to be tagged, run the linter (`uv run --locked ruff check .` and
   `uv run --locked ruff format --check .`), both suites (`uv run --locked pytest -q -n 3
   --timeout=300 tests` and `bash planning/scripts/run-tests.sh`) and the parity sweep
   (`python3 planning/scripts/check-host-parity.py --committed`).
3. Push the branch (`git push origin <branch>`) and start CI on it by hand:
   `gh workflow run ci.yml --ref <branch>`. Add `-f macos=true` for a release that changes macOS
   code, and once per plan: macOS runs nowhere else. Wait for that run. It is the only one a release
   gets, and it checks what this workstation cannot: a clean machine.
4. Fast-forward `main` (`git merge --ff-only <branch>`), push it (`git push origin main`) and go
   straight on to the tag. `main` is now the commit that passed, and neither push starts another
   run: cite the one from step 3 (`gh run list --commit <sha>`). If `main` cannot be fast-forwarded,
   bring it into the branch and go back to step 2, because that makes a new tree. `main` goes before
   the tag: Claude Code, Codex, Grok and the bootstrap one-liner read `main`, while `upgrade` offers
   a tag the moment it is pushed.
5. Tag that commit, then push the tag by name: `git push origin vX.Y.Z`, never `--tags`.

The 42 `planning--v*` tags are the plugin's releases up to 6.2.0, from when it had a repo of its own.
No new one is made. That repo's plain tags, `v1` to `v6`, are never fetched or pushed here:
`remote-agents upgrade` would offer them as versions of the service.

## Health checks

`doctor` is the read-only report, and it is the same report onboarding ends with — one function
builds both, so the two cannot disagree about what a healthy host is.

```bash
remote-agents doctor --json | python3 -m json.tool
remote-agents doctor --profiles --json | python3 -m json.tool
```

From a repository checkout, `uv run --locked remote-agents …` reaches the same subcommands
against the same deployed config; the installed console script is what a host that was onboarded
rather than developed on will have.

**`doctor` exits 0 whether or not the host is healthy.** Its status answers "was this report
producible", not "is this host well": it is non-zero only when the deployed config cannot be read
or loaded, in which case the report carries `checked: false` and an empty `components`, because
the registry and database paths are read out of the very file that would not load. Anything
scripted against `doctor` must read the `healthy` key, never `$?`. Measured on this host,
`healthy: false` with a degraded `service` still exited 0.

**An agent that is missing and in use makes the report unhealthy.** In use means a live session, a
schedule that is not paused, or a rollover under way. The `profiles` component then reads
`agent_in_use_missing`, and `missing_agents` names the agent and what uses it. The program is looked
for where the running service looks, and with your shell's PATH only while the service's is not known:
"cannot be found by the service, only from this shell" means that it is on your PATH and not on the
service's, so link it into `~/.local/bin`. An agent that
nobody uses and nobody installed does not count. One that you removed on purpose counts until its
schedule is deleted or paused.

Three fields name the host the report is about, which matters the moment a report is read by
someone who is not sitting at it:

```json
"platform": {"machine": "x86_64", "release": "7.0.0-28-generic", "system": "Linux"},
"service_supervisor": "systemd",
"service_liveness_meaning": "running"
```

`release` is the kernel version on both platforms — the Darwin kernel version on a Mac rather
than the marketing one — so a bug report can act on it instead of on a field meaning two
different things. `machine` is there so a derived value can be checked against the host that
derived it: the LaunchAgent's `PATH` comes from `brew --prefix`, which is `/opt/homebrew` on
Apple Silicon and `/usr/local` on Intel. `service_supervisor` is a **label, and nothing may
branch on it** (DEC-054) — it says which adapter answered, not which one to ask.
`service_liveness_meaning` is `running` on both platforms, so a healthy `service` component means
a live process on either, never merely a registered one.

### What the report says

Profile entries are `AVAILABLE` when their executable is
present; version reporting is informative and local updates remain launchable. A missing
executable is `BLOCKED` and must not be launched from Telegram. Each launch still has to reach
its agent-specific readiness state.
The full doctor reports the non-secret state of core, store, the surface store (`ui_store`,
`ui.sqlite3`), tmux, Telegram credential-file boundary, service, each profile, and — since BL-029 — the deployed **config** checked against
the schema this build requires. It must report `healthy: true` before normal operation. An
unreadable config reports `healthy: false` with `checked: false` and an empty `components`,
because the registry and database paths are read out of the config that would not load, so
nothing else was probed and nothing else is claimed.

`doctor` also reads back one session's recorded lifecycle history (BL-030). The
`session_events` table has been the durable audit trail since the first migration and had no
read path, so the only way to see it was to open sqlite by hand:

```bash
uv run --locked remote-agents doctor --history <session-id>
uv run --locked remote-agents doctor --history <session-id> --json | python -m json.tool
```

Events are listed in write order, not timestamp order — a graceful stop records its request,
the pane exit and the cleanup inside one operation, and the second-resolution timestamps tie.
The callback token stored on each row is never printed; the sanitized `error_code` is.

Confirm Telegram's discoverable owner shell without printing the credential:

```bash
uv run --locked remote-agents telegram-ui-audit --json | python -m json.tool
```

The report must be healthy, with no default/global commands and exactly `/projects`,
`/sessions`, `/limits`, `/settings` and `/help` in the configured owner's chat scope, plus
Remote Control's command on a host that offers it. `/start` is
deliberately absent from that list: it stays registered as a handler because Telegram
requires it, and is not advertised because it lands where `/sessions` lands. `/launch` and
`/resume` still answer, with Projects, and are not advertised either. The owner chat's menu opens
commands; the bot description and short description are checked against the reviewed values.

### Health checks — Linux

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user is-active remote-agents.service
systemd-analyze --user verify "$(remote-agents onboard --print-daemon-path)"
journalctl --user -u remote-agents.service -n 100 --no-pager
```

**`systemctl --user` needs a session bus, and so does `doctor`.** Without `XDG_RUNTIME_DIR` set,
`systemctl` answers `Failed to connect to bus: No medium found` — and `doctor`, which probes
liveness through `systemctl --user is-active --quiet`, then reports `service: degraded
(service_inactive)` for a service that is running perfectly well. Measured on this host: the same
`doctor --json` returned `healthy: false` with `service_inactive` from a shell with no
`XDG_RUNTIME_DIR`, and `healthy: true` with it exported, seconds apart. A non-login SSH session
or a cron shell is exactly where this bites, and the report gives no hint that the bus was the
problem.

`systemd-analyze --user verify` is read-only and exits 0 for a well-formed unit. It reads the
*file*, so it exits 1 with `Unit remote-agents.service not found.` when the definition has been
removed while the service still runs from the fragment systemd loaded earlier. That is a real
state, observed on this host: `is-active` said `active`, `is-enabled` said `not-found`, and
`systemctl --user status` called it `Loaded: loaded (…; bad; preset: enabled)` at the same
moment. It means the running code is not the code on disk. Re-run `remote-agents onboard
--install-daemon` to put the definition back and restart onto it.

#### Codex's sandbox under the service

**Symptom.** A managed Codex session's commands print `bwrap: No permissions to create new
namespace`, and under Approve for me every command is escalated instead of running in Codex's
sandbox. On Ubuntu, a process that builds an unprivileged user namespace is moved into AppArmor's
`unprivileged_userns` profile, and every pane inherits the label of the dedicated tmux server that
started it. Units before v0.70.3 set two hardening lines that did exactly that to the service
(BL-147, DEC-140); v0.70.3's unit no longer sets them.

**The doctor line.** `remote-agents doctor` reads the AppArmor label of three processes: the
service (whose label the next tmux server inherits), the dedicated tmux server (whose label every
pane inherits), and Codex's shared app-server daemon (which runs Codex's turns, starts its own
session from a pane, keeps that pane's label, and outlives the tmux server). Only an enforcing
`unprivileged_userns` label counts; complain mode allows the namespace. The report's `sandbox`
entry holds a `line` and a `reason`:

- `sandbox: ok` — none of the three is in an enforcing `unprivileged_userns` profile.
- `sandbox: panes cannot start a sandbox; …` — then each fix that is needed, in the order it must
  run, and the reason of the first:
  - `service_cannot_sandbox` — the installed unit is older than the code and still confines the
    service. Re-run `remote-agents onboard --install-daemon`.
  - `panes_cannot_sandbox` — restart the dedicated tmux server. `KillMode=process` keeps it, and
    its label, across a service restart and an upgrade.
  - `agent_daemon_cannot_sandbox` — stop Codex's daemon with `codex app-server daemon stop`; the
    next Codex session starts a new one under the clean server.

No `sandbox` entry at all means no label could be read: no AppArmor, macOS, or no process to ask.

**The restart.** Killing the dedicated tmux server ends every managed session and the console,
including its four surface panes. Restart resume (DEC-127) brings the sessions back when the
service restarts, and lists any it skips. Stopping Codex's daemon ends any Codex pane still
attached to it, so do it in the same window.

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
tmux -L remote-agents kill-server
codex app-server daemon stop
systemctl --user restart remote-agents.service
remote-agents doctor   # its 'sandbox' entry reads: 'line': 'sandbox: ok'
```

Re-enter the console afterwards so its surface panes are drawn again.

#### `sudo` and setgid files in a managed session

**Symptom.** In a managed session `sudo` fails with `The "no new privileges" flag is set`, or a
`chmod` that sets a setgid bit is refused. `grep NoNewPrivs /proc/self/status` prints `1` there.
Older units set `NoNewPrivileges=`, `RestrictSUIDSGID=` and `LockPersonality=` on the service, and
every pane inherited them through the dedicated tmux server. The unit no longer sets them.

**The fix.** Re-run `remote-agents onboard --install-daemon` to write the current unit. A pane
gets the change only from a tmux server started after that, so do the restart above. In a new
session `grep NoNewPrivs /proc/self/status` then prints `0`.

#### The user bus, the keyring, the display and the SSH agent in a managed session

**Symptom.** In a managed session `systemctl --user` fails with `Failed to connect to bus`, `gh`
cannot read its token from the keyring, a password dialog never appears on the desktop, or `ssh`
finds no agent. Older versions gave an agent six variables and none of the login session's.

An agent now also gets `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`, `DISPLAY`,
`WAYLAND_DISPLAY`, `XAUTHORITY` and `SSH_AUTH_SOCK`, each only when the process that launched it
has one (DEC-158). The values are read when that process started. A service started before the
desktop exported its display has none to give, and a session launched earlier keeps what it got:
`systemctl --user restart remote-agents.service`, then launch a new session. With a display set,
a tool may open a browser or a dialog on the desktop instead of printing a link. Pi's non-secret
continuation switches `PI_PLAN_CONTINUE`, `PI_PLAN_CONTINUE_MAX` and
`PI_PLAN_CONTINUE_HOOK_TIMEOUT` are passed the same way when set in that process's environment.
For a console, export them in the shell you start or re-enter it from. If its
`tmux -L remote-agents` server is already running, also set them on it with
`tmux -L remote-agents set-environment -g PI_PLAN_CONTINUE 1` (likewise the other two), then
`remote-agents console close` and re-enter the console from that exporting shell: keeping the
export covers the close ending the server, where re-entry starts a fresh server from the shell.
For the Linux service, put them in `~/.config/environment.d/*.conf` and run
`systemctl --user daemon-reload` (durable), or run `systemctl --user set-environment
PI_PLAN_CONTINUE=1` (temporary until the user manager is replaced, such as logout or reboot),
then `systemctl --user restart remote-agents.service` and launch a new session. On macOS the
LaunchAgent carries only `PATH` by design, so these switches reach only a console prepared as
above, not bot-launched sessions.

#### Files an agent creates are readable only by the owner

**Symptom.** In a managed session `umask` prints `0077`. A file the agent creates is `0600` and a
folder is `0700`, so a build, a package or another account cannot read them, and a test that
expects an ordinary file mode fails only there. Older versions let the agent inherit the
service's `UMask=0077`.

The session runner now sets `0022` just before it starts the agent (DEC-159). The service keeps
`0077`, so its own files stay owner-only. A session launched earlier keeps `0077`: close it and
launch or resume it again. The console's own panes are not agents and keep `0077`.

### Health checks — macOS

```bash
plutil -lint "$(remote-agents onboard --print-daemon-path)"
launchctl print "gui/$(id -u)/remote-agents"
tail -n 100 ~/.local/state/remote-agents/remote-agents.err
```

**A Mac sitting at the login window has no service, and that is correct rather than broken
(DEC-054).** The LaunchAgent is bootstrapped into `gui/<uid>`, the user-*login* domain, which
`launchctl(1)` distinguishes from `user/<uid>` precisely on this point: it is created when the
owner logs in at the GUI. After a reboot with nobody at the screen there is no domain to
bootstrap into and the plist is never read, so `launchctl print` on that target fails and
`doctor` reports `service_inactive`. Neither is a fault. Log in at the screen and look again
before treating it as one. Onboarding prints this note itself the moment it installs a
LaunchAgent, for the same reason: unless it is said out loud, the absence reads as a failure.

The trade was chosen deliberately — the service is available only while the owner is logged in,
in exchange for keeping the job in the same session as the GUI applications the agent CLIs
expect to live beside, and keeping the whole thing unprivileged and reading a 0600 file out of
the owner's own home.

**Do not read `launchctl print`'s exit status as liveness.** It exits 0 for a job whose `state =
not running` exactly as for a running one, because zero means *bootstrapped* — and the cases you
actually run `doctor` for, a moved binary or a permanent spawn failure, all leave a job
bootstrapped and dead. That is why `doctor` asks `pgrep -U <uid> -f 'remote-agents serve'`
instead, which answers by exit status alone. `launchctl print` is for your eyes, not for a
script: its own man page says not to rely on the structure of that output.

The accepted cost of the `pgrep` probe, recorded in DEC-054: `-f` is an unanchored substring
match, so a `remote-agents serve` you started by hand in a terminal satisfies it even with the
launchd job dead. The service *is* running; the supervisor is not the one running it.

To bring the service back on either platform, re-run onboarding rather than driving the
supervisor by hand:

```bash
remote-agents onboard --install-daemon
```

It tries the supervisor's own start verb on an already-current definition before falling back to
a full unregister-and-re-register, so a service you merely stopped is not answered with a
rebuild.

## Telegram acceptance checklist

Open `/start` in the configured private chat. Sessions shows the total, active and
preserved counts. The persistent keyboard has Sessions and Limits in its first row,
Projects in its second, and Settings in its third. The current
screen carries the actions for the selected record. If the keyboard is hidden, use
the command menu or open `/limits` directly.

Limits lists banked resets by provider, type and local expiry. The available total can
exceed the number with reported expiry details. While entering text, tap Limits to
inspect the account, then **Return to input** to resume the same bot-side entry. Prefix
a reserved label with `=` to send it literally, for example `=Limits`.

Claude's banked resets read `Banked resets unavailable` (measured 2026-12-22): Anthropic withholds
them from this service, which does not call itself Claude Code. Up to 0.90.0 this read
`No banked resets`, which was wrong.

Choose **Fresh session…** on the running session you intend to replace. It acts on that
press (DEC-169); its result names the folder, provider and permissions it started with. Telegram opens the replacement card before closing the
original. If a dialog or draft blocks the close, inspect both sessions. Once the new
composer is ready, choose **Finish replacement** on its card. After a delivery error
or restart, reopen the replacement in Sessions. Its card identifies the original and
tells you if it already closed. Retrying from an open original reuses the same live replacement.

Each row's picker button reads `<mark> #<sequence> <project>`, the mark being the agent's own — ✳️ Claude
(both spellings), 🔷 Codex, 🔺 OpenCode, 🔶 Grok (the `cursor-agent` profile; a row says `unverified` when its pane was not read to run Grok), 🥧 Pi, 🛸 Antigravity — so two sessions of different
agents in one project are told apart on the keyboard and not only in the row text above it.
A profile that declares no mark renders the label without one, unchanged. There is no Home screen and
no Refresh: every
route back to a screen re-reads what it shows, so the counts and the session list are current
on arrival. `/projects`, `/sessions`, `/limits`, `/settings` and `/help` offer the same
owner-only entry points from Telegram's command menu; `/start` stays registered but is not listed, because it
lands where `/sessions` lands.

1. Open Projects and use Search to find a project by name. The screen names the expected
   input; use Cancel or Back to leave it, and retry an empty or unmatched search.
2. Choose the project, then **New session**, then an agent. The session starts on that press — there is no review screen and no label
   step in front of it — and the screen shows what it waits for until the agent reports ready.
   Press the same agent a second time while it starts: the repeat is dropped, not serviced,
   and no second session appears.
3. Launch two sessions for the same project/profile, then open one and use `⋯ More` → `Rename` to name it.
   Send `Skip` to leave a session unnamed and `Cancel` to leave the step. Their project, agent,
   mode, and sequence remain distinguishable whether or not either carries a name, and a name
   set here also shows on the local surface, which reads the same store.
4. Open Sessions, inspect one active session, and verify that inline output is bounded, escaped,
   and clean, and that Back returns to that session with its actions intact. For oversized
   output, verify the separate UTF-8 `session-output.txt` attachment and that Telegram refuses
   to forward it.
5. Stop and close one session. Verify the screen shows what it is waiting for while the agent
   exits, then **lands on the session list** with "✅ Stopped · <session>" as its lead line above the
   remaining rows — not on a screen of its own, and with no way back — and that the session
   reaches ENDED in that single action with its pane gone from
   `tmux -L remote-agents list-panes -a`. Stopping the *last* running session should still show
   the outcome, above an empty list.
6. For a separate active session, use `⋯ More` → Force stop and verify the confirmation names the session,
   says what is lost, and explains the state it is in. The kill is the first row and `‹ #n project` follows it.
   Go back once, then confirm it.
7. With more sessions than one page holds, page through Sessions with `‹ Prev` and `Next ›`, open a
   row from a page other than the first, and verify Back returns to that page rather than to
   the top of the list. The keyboard's Sessions button and `/sessions` still open the
   first page.
8. Open Projects. The project you have launched from most recently is first, ahead of registry
   order — including the first time after a service restart, with nothing pressed
   beforehand. Confirm a search that matches both projects agrees with it.
9. Restart `remote-agents.service`, press a button drawn before the restart, and verify that it
   still works: it renders the screen it names rather than reporting anything. Verify the
   remaining managed session has the same identity.
10. Use `tmux -L remote-agents list-panes -a` only for local read-only confirmation. Never use
   the default tmux server for this service.
11. For a live managed Claude session only, open its card, then `⋯ More`. It offers one
    `📡 Remote Control` button, which acts on one press: it reads the pane first and turns it the direction that reading
    implies, and an unreadable pane is only ever turned on (DEC-084, DEC-169). The result names the
    direction. The observed result is stored with the session,
    on this surface and in the terminal, and still is after a service restart. A press the pane
    refuses — the agent is working, asking something, holding text in its composer, another key
    is being sent, or the screen is not its prompt — answers `Remote Control: not changed — <why>.`
    and keeps the stored reading: try again once the pane is idle. A press that ends on a pane
    nothing can read answers `Remote Control: unknown.` and clears the stored reading: do not
    retry remotely; inspect and recover locally. Never share the resulting Remote Control URL or
    a pane capture outside the owner workflow.

11a. **Codex Remote Control is a different thing with the same name, and it is host-level.**
    It appears beside `Limits` on the console and under `/remote` and Settings on the bot, rather
    than on a session, because it is a
    setting on the shared `codex app-server` daemon this machine runs: on means this host is
    enrolled with OpenAI's relay and a paired phone can drive the Codex sessions running here.
    Toggle it from its row in Settings in the terminal (`h` opens it) or `/remote` in Telegram;
    each acts on one press and says what each direction costs before it (DEC-169).

    Verify the reading is one of the six words and that `no daemon` is not read as `off` — the
    enrolment preference outlives the daemon, so a stopped daemon says nothing about whether
    this host is enrolled. `off` is `codex app-server daemon disable-remote-control`. It
    restarts the daemon, and a settled pane reconnects but loses its conversation. `codex
    remote-control stop` is never issued by this service and should not be issued by hand while
    managed Codex panes are running, because every TUI attached to that daemon exits when it
    goes.

    **Either direction restarts the daemon, so a toggle waits for a Codex session that is still
    starting** (BL-037). A pane inside its first second or so, or the second after its trust
    answer, exits on a restart. Verify the guard: launch a Codex session and press the toggle
    at once. The toggle waits until the session's footer (`<model> <effort> · <path>`) is
    drawn, and the pane survives. A launch pressed while a toggle is running answers "launch
    again in a moment" with nothing started. A `codex` started by hand takes no part in this, and
    neither does a trust question answered in the pane rather than with the bot's Trust button.

    **Every Codex launch is daemon-backed.** Codex 0.162 starts the daemon itself when none is
    running. Whether a session that reconnected across an enable is visible to the phone has
    not been measured; restart one that is not.

    **Never share a pairing code, and never repeat one.** `Pair a phone` mints a short-lived
    secret shown exactly once — a modal in the terminal, one unforwardable message in Telegram.
    Anyone who has it gets control of this machine until it expires, a phone that pairs keeps
    its access afterwards, and nothing in this service can revoke either. Delete the Telegram
    message once the phone is paired; Telegram keeps it otherwise. If a code is lost or seen by
    anyone else, turn Codex Remote Control off — that is the only lever here — and mint a new
    one when you are ready.
12. Open a project with earlier work in two or more agents. Under **New session** its buttons
    mix the agents, newest first, ten at a time with **Older** and **Newer**. Each reads the
    agent, the age and a bounded provider title or resume description when supplied, never a
    provider ID. Pressing one
    resumes it on that press — there is no review screen in front of it, exactly as there is
    none in front of a launch — and a second press of the same button is dropped rather than
    starting a second session. Open the project again and verify that the conversation is no
    longer among the earlier ones: its session is a row above them. Stop that session and
    verify that the conversation is back, and that pressing it starts a new session. The bot does not scan, control, or adopt arbitrary local agent
    processes; use only provider-catalogued conversations to create a new managed session.
13. Open Projects and then Add Project — it sits beside Search there. The area buttons must name only eligible existing
    directories under the configured `dev_root`, excluding hidden ones, `archive`, and
    `archives`. Enter a rejected name
    such as `New Thing` and confirm it is refused with no directory created, then enter a valid
    name and confirm that Review shows the area and the name before the mutation. Cancel at Review
    and verify nothing was created or appended. Repeat and confirm, then verify that the new
    project is selectable from Projects without restarting the service, and that a second create
    with the same area and name is refused.

The bot keeps one message in the chat and edits it. A restart also sends one silent message that
carries the navigation keyboard, in place of the earlier one. A step
that waits for typing is asked on that same message and is still open after a restart.
Messages the owner sends unprompted are left in place rather than deleted, which is deliberate:
only the command messages the bot answers are removed. Telegram also stops permitting an edit 48
hours after a message was sent; when it refuses, the live view is re-sent as a new message and the
old one deleted, so an old chat occasionally shows the view move rather than change in place.

For the auditable host-local profile trace, run:

```bash
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 \
  uv run --locked pytest -m live_acceptance tests/live/test_profiles_through_telegram.py -q
```

## Sending a message to a session

A running session's screen offers **✉️ Send message** when its agent declares a composer this
project can read (DEC-099). Tap it, send the message, and the bot answers on the same
screen. Send Cancel or Back instead to leave the step without sending.

The `messages` line on a running session's page says which way a message would go when the page was
drawn (DEC-215); draw the page again after a change in the pane. An
OpenCode 2 session takes it *through its server*, a Codex session *through its daemon* and a Pi
session *through this project's extension*: a draft in the input does not refuse the message and
stays where it is. The line then ends in *also while it works*: a message to a working session goes
into its running turn. Every other session has it *typed into its pane*, by the rules below. For
Claude, two other ways in were looked at and are not used: its local socket
(`docs/acceptance-claude-message-socket.md`) and a channel of our own
(`docs/acceptance-claude-channel.md`). So was Grok's shared leader, which is not used either
(`docs/acceptance-grok-leader.md`). A `/` message is always typed. So is every message to an OpenCode session in each of these cases:

- its server does not answer;
- its conversation has no title yet, or one that another conversation shares;
- its pane shows another conversation, or an agent, model or variant picked there but not used yet;
- its pane approves by itself (`Build auto`), or is too narrow to draw the whole line under the input;
- two of its models are drawn with the same name.

And every message to a Codex session in each of these (DEC-216):

- its daemon does not answer;
- its pane has not yet shown which conversation it runs, or the session was started by a version
  before 0.70.0's permission presets, with flags of its own;
- its pane shows another conversation, after `/new` or `/resume`, until the service has learned of it;
- another open conversation would have the same title: the same name, or none yet in the same folder;
- `tui.terminal_title` is changed in Codex's configuration, so the title cannot be compared;
- its daemon no longer has the method. `remote-agents doctor` then prints a `messages` line that
  names Codex and says it is typed into its pane again. Another daemon is asked anew.

**A Codex message waits for the session's permissions** (DEC-236). When Codex's daemon restarts it
forgets them, and the service sets them again within seconds. A message or a `/` command sent
meanwhile waits up to 15 seconds and then goes once. Two replies mean that nothing was sent:

- *this session's permissions are not back yet. Send it again*: look whether Codex's daemon runs
  (`codex app-server daemon version`), then send the message again. With no daemon every message to
  a session whose mode was set gets this answer. A message that was already queued is kept until they are back.
- *this session's permissions could not be set again*: pick the mode on the session's page, then send
  the message again.

Two sessions do not wait, and a message there can run on Codex's own configuration: one just started, and
one whose page says "its conversation is not proven". While the page still says "waiting for an empty, idle
pane to confirm its conversation", a restarted daemon is waited for. Empty the pane's input, or let its turn
end, then send the message again.

A `codex` you started by hand in the same folder is never sent anything. OpenAI does not promise this
way in to a second program, so check it after a Codex update, on Linux only and without spending quota:
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_codex_message_route.py`
There is no switch for it: to have every Codex message typed again, go back to a version
[below 0.108.0](#rollback-and-local-recovery).

And every message to a Pi session in each of these (DEC-217):

- the extension is not installed, or the one in the pane is of another release. Run
  `remote-agents install-agent-hooks --provider pi`, then type `/reload` in Pi or start the session
  again;
- the session was started before 0.109.0, or from a console that was still running an earlier
  version. `/reload` is not enough there: start it again;
- the extension did not take the message within five seconds. It is taken back first, so it cannot
  arrive twice.

The message waits as a file in a folder of the session's own, under
`~/.local/state/remote-agents/activity/pi-inbox/`, and is gone as soon as it is taken. A Pi that has
no login for its model refuses a message without telling the extension: the reply is then *Handed to
…, but not confirmed*, and the pane shows Pi's error. After a Pi update, check it without spending
quota: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_pi_message_route.py`

What was measured is in [acceptance-opencode-message-route](acceptance-opencode-message-route.md),
[acceptance-codex-message-route](acceptance-codex-message-route.md) and
[acceptance-pi-message-route](acceptance-pi-message-route.md).

- **Idle — sent.** The pane is captured fresh. Only an empty composer at rest counts as idle.
  The text is pasted as one bracketed paste, so a multi-line message arrives as one message.
  `Enter` is pressed only once the text shows in the composer and no dialog is on screen. The
  reply is *Sent*.
- **Working — sent into the running turn.** On OpenCode, Codex and Pi, when the `messages` line ends
  in *also while it works* (DEC-218). The reply is *Sent into the running turn of …*. OpenCode and Pi
  read it after the tool or the answer that runs. Codex cuts the answer it is writing and starts it
  again with the message. If you interrupt that turn first, Codex drops the message and says nothing,
  OpenCode reads it with your next message, and Pi puts it back into its input. A turn that ended in
  that moment gets it as a new message, once. A message that was still waiting is dropped, and the
  reply says so. After an update of one of the three, check it without
  spending quota: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_steer.py`.
  What was measured is in [acceptance-steer](acceptance-steer.md).
- **Busy — queued.** Asking a question, or working where the message cannot go into the turn: Claude,
  Grok, Antigravity, a `/` command, or a session whose messages are typed. The message waits in
  `ui.sqlite3`. Only
  these two are queued, because only they end in a "finished" event. There is one per session; a newer message replaces it, and the reply says so. It
  goes out after that session's next "finished" event (Claude and Codex `Stop`, OpenCode's
  `session.execution.succeeded` on v2 or `session.idle` on v1, Grok's and Antigravity's `Stop`, Pi's
  `agent_settled`), and the
  pane is checked again first. Still busy means it keeps waiting. A message queued behind a turn
  that ends with its hook's "finished" record is typed within a few seconds of the turn's end
  (measured 2.93 s on Pi, 2026-12-26; [acceptance-held-message-wait](acceptance-held-message-wait.md)):
  the fast check wakes the 30 s activity pass for that
  session's own spool file (BL-185). On
  Claude and Codex, since 0.49.0 and once the hooks are re-installed, a turn that is streaming
  its answer counts as busy too, and a message queued behind a turn stopped with Esc -- which
  fires no "finished" event -- is typed within about 3 s of the stop (DEC-104). The
  owner is told *Sent queued message to …* when it goes, or *Dropped queued message …* with the
  reason when the retry meets something waiting cannot fix (the session stopped, a draft in the
  input, a tmux failure). A service stop that interrupts a retry drops the message rather than
  risk typing it twice after the restart. A retry that fails partway is reported too, as a
  message that *may have been typed* — check the session before sending it again (BL-107). A
  notice due while Telegram's flood hold is on is kept and sent once the hold clears, rather
  than lost.
- **Refused — not sent.** The reply names the reason: the session isn't running, the message was
  empty, it starts with `!`, the agent has no readable composer, a `/` command went to an agent
  whose command menu cannot be read, the input already holds a half-typed draft, the screen was
  not recognised, or another sender was typing into the pane. Those last three can sit on an idle
  agent indefinitely, so a message queued behind one would fire hours later, out of context. An
  agent this service has no "finished" event for refuses a busy send rather than queueing it,
  because nothing would deliver it. Claude, Codex, OpenCode, Grok, Pi and Antigravity all have one once
  their hooks are installed; without the install, nothing
  arrives to deliver a queued message, so a busy send is refused then too. Pi also reads busy over
  a compaction, which ends in no "finished" event: a message is queued only while a turn of Pi's is
  running, and refused as busy otherwise. Codex is the same, over a compaction and over a shell
  command you run with `!`. A shell command you run in Pi with `!` refuses a typed
  message the same way. One that goes through the extension starts its turn beside the command.
- **Unconfirmed.** The text was pasted but the composer was not seen to take it or clear. The
  reply says *Typed, but not confirmed*: the text may still be in the agent's input, where the
  next `Enter` at the desk would submit it. Check the session before sending again; it is never
  retried, because a double submit is worse than an unconfirmed one. For a message that was
  not typed the reply is *Handed to …, but not confirmed*: it may have arrived, so look at
  the session before sending it again.
- **Cancel.** A queued reply carries **Cancel queued message**, and so does the session screen,
  under the waiting message's first line (`queued` fact). A stop or an end clears it too. There
  is no expiry. A Cancel that lands while the message is already being sent cannot stop it: the
  reply says it may still arrive, and the delivery notice says it overtook the cancel. A claim
  older than two minutes is one a crashed retry left behind, not one being typed, so a Cancel
  then answers *Queued message cancelled.*

What the relay never does: type into a dialog, press `Enter` on one, send a keystroke or a key
name, run a `!` shell command, or answer an approval. Slash commands are reachable where the
agent shows a command menu this project reads (Claude, Codex, Grok and Antigravity), and in Pi, which opens no
menu for a pasted one. So a compromised Telegram
account can `/clear`, `/logout` or `/exit` such a session; that is the accepted cost recorded in
DEC-099. A command that opens a panel (Codex's `/status`) runs and is reported as not confirmed,
because the input is no longer on the screen; until someone presses `Esc` in the pane, later
messages wait or are refused.

To drill it: send one message to an idle session and one to a busy Claude session, and watch the busy
one arrive after its turn ends. The automated drill is
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest tests/live/test_prompt_relay.py -q -ra`, on a
scratch tmux server. It spends a few short agent turns, so a plain run skips it.

## Settings

Settings is `/settings` on the bot and `F2` or `,` in the console. Both have the same sections, in the same
order. The contract is [WF-SET-001](workflows/settings.md).

| Section | What it holds |
|---|---|
| **Remote Control** | Whether new sessions of an agent start connected, whether this computer can be reached from an agent's app, and OpenCode's pairing. |
| **Launch permissions** | What each agent may do without asking, for the sessions started from now on. |
| **Model and effort** | Each agent's default model and effort for new sessions, and `the agent's own` to clear it. |
| **Usage limits** | Where each agent's limits are read from, and how long an early reset notice stays. |
| **Recovery** | Whether a session resumes after a limit lifts and after a restart, and whether one rolls over on a handoff. |
| **This terminal** | The console's theme and project order. The bot does not have this section. |

**In the console every setting is one line**, a short title and a short value. Move to a row and read the strip
under the list. It names the setting in full, says what its value means, and says after `Enter sets:` what a
press will do, with what that reads, calls or costs. Enter then acts at once. Four kinds of row open a list
instead: launch permissions, OpenCode's pairing, a switch of this computer that can go either way, and an account
that takes a key, whose strip says while it is off what turning it on reads and calls. A model
row opens a one-field screen for a typed name; the effort row steps through the agent's levels
and `the agent's own`. A click on another row only moves the cursor there; click again to press.

**A press that changes nothing** and says that the row was read again means that the setting was no longer what
the row showed, mostly because it was changed elsewhere. Read the row and press again.

**An account row** in the limits is one plan that is spent: an agent's own, or a provider's, such as Ollama
Cloud, whichever agent spends it. An account whose switch is off has no row there; its row in Settings, under
Usage limits, stays. What each switch reads and calls is in
[WF-LIM-001](workflows/account-limits.md).

**The `[models]` and `[efforts]` tables in `config.toml`** hold each agent's default model and
effort by profile id: a valid model name or `"own"`, and a level the agent declares or `"own"`.
Settings writes them through the one config writer; `the agent's own` clears a row in one press.
A fresh launch takes them and a resume keeps its own model and effort ([WF-CTRL-004](workflows/agent-controls.md)).
**Rolling back below 0.103.0: delete the `[models]` and `[efforts]` tables from `config.toml`
first**, if it has either; an older version refuses the file while they are there, even empty,
and then neither the service nor the console starts.

**The `[limit_accounts]` table in `config.toml`** holds the switches of the provider accounts, `"off"` or
`"on"`. Settings writes it on the first press, and an account it does not name is off. The agents' own switches
stay in `[limits]`. **0.97.0 is the lowest version that loads a file with a
`[limit_accounts]` table**, and it reads nothing from it. Its keys are account names in lower-case letters, digits and hyphens, and its values
are text in quotes, such as `ollama-cloud = "on"`. With any other value there, `on` without quotes included, a bot
or console that is started does not open, and `remote-agents doctor` names the key. A name that holds `token` or
`secret` is refused, as anywhere in the file.

**Where a provider account's key comes from.** Three places are looked in, in this order, and the first key found
is the one read:

1. OpenCode's login store, `~/.local/share/opencode/auth.json`.
2. Pi's, `~/.pi/agent/auth.json`, or `auth.json` in the folder `PI_CODING_AGENT_DIR` names. A value Pi would run
   or expand (`!…`, `$NAME`) is no key.
3. A key of your own, in `~/.config/remote-agents/account-keys.json`.

| Account | Its entry in the agents' stores | What it reads and calls |
|---|---|---|
| Ollama Cloud | `ollama-cloud` | The plan's windows, from `https://ollama.com/api/balance` |
| OpenCode Go | `opencode-go` | The five hours, the week and the month, from `https://opencode.ai/zen/go/v1/usage` |
| OpenRouter | `openrouter` | The free requests used today and the credit, from `https://openrouter.ai/api/v1/key` and `https://openrouter.ai/api/v1/credits` |

Each account is off until you turn it on. An account that is on is asked at most once a minute by each process
that shows limits, and once more when the key file changes. Its key goes to its own host only, and no call sends
a prompt. The account's row in Settings says whose key is read, and so does its `limit_accounts.<account>` line
in `remote-agents doctor`.

**To enter a key of your own**, open the account's row in the console's Settings
([WF-LIM-003](workflows/account-limits.md)). The bot takes no key. The file maps each account, under the name in
the table's second column, to its key. It must be yours, no link, and mode 0600: one that others can read is not
read, and where no agent's store holds a key either the limits row says `the key file is not private`. `chmod
600 ~/.config/remote-agents/account-keys.json` closes it to others.

**To remove a key by hand**, when the console cannot be opened, name the account in the last word:

```bash
python3 -c 'import json, sys
path, account = sys.argv[1:]
keys = json.load(open(path))
keys.pop(account)
open(path, "w").write(json.dumps(keys, indent=2) + "\n")' ~/.config/remote-agents/account-keys.json openrouter
```

A `KeyError` means that the file holds no key under that name, and nothing was changed.
`rm ~/.config/remote-agents/account-keys.json` removes them all. Nothing is restarted: the next reading does without
the key. It is still valid at the provider, so revoke it there if it got out.

### Changing a running session's permissions

A running session's detail offers **Permissions** when its agent declares live choices, on both
the bot and the console. The choice is for that running session; the Settings default and the
session's stored launch choice are unchanged. The offered choices are the ones the agent declares
live: Codex changes on its daemon; OpenCode changes its session rules on its server (safe while
the pane is attached, mid-turn and with a question pending); Claude and Grok change by guarded
`Shift+Tab` steps; Antigravity and Pi offer none. A session launched on "Agent's own
configuration" can be moved to a named live choice for Claude, Grok and OpenCode; it cannot be
moved back to the agent's own configuration, and Codex refuses that change (relaunch with a
mode).

A mode changed by hand in a Codex pane is not seen here. Pick the mode that the page shows to have it
set again; the answer is *applied again* (DEC-208). In Codex `/fork` and `/side` work beside a mode set
by 7.6.0 or later, except in a rollover's successor that was given a folder outside its project, until
the rollover ends. In a session whose mode an earlier version set, pick the mode once more first
([acceptance-codex-message-route](acceptance-codex-message-route.md)).

A stepper only presses `Shift+Tab` on an idle, empty pane, reading the mode before the first press
and after each one. A busy pane, a dialog or a draft holds the change without pressing anything;
an unknown label steps back and reports a failure. Claude's live choices are Ask and Approve for
me, and Grok's are Ask and Approve for me; **Full access is never a live choice for Claude or
Grok** — for them it is picked at launch only. Codex offers Approve for me, Ask me and Full access
live, and OpenCode offers Ask me and Full access live. Grok writes the new mode to its own settings, so the choice's label says
`Grok keeps this as its default`. Antigravity's `/config` and `/permissions` pages write to its
own settings, which this project never writes (DEC-196), so its session page says to change it
in the pane. Pi has no permission modes (DEC-193).

**To set Grok's saved mode back**, close Grok and edit `$GROK_HOME/config.toml` (default
`~/.grok/config.toml`). Under `[ui]`, set `permission_mode` to `"auto"` (auto-review),
`"always-approve"` or `"ask"` (Agent); remove the line to return to Grok's own default
(auto-review). A mode changed by `Shift+Tab` in a managed session is saved there too, and stays
after the session ends.

## OpenCode 2 control

The full workflow contracts are in
[OpenCode 2 control](workflows/opencode-control.md) (`WF-OC-001` through `WF-OC-006`). This
section is the operator summary.

- **Launch and ownership.** OpenCode 2 sessions launch on OpenCode's shared background service,
  started when it is stopped. When it is turned off in OpenCode's settings they launch on a
  per-session `opencode serve` instance this service owns: loopback ephemeral port, a minted `OPENCODE_PASSWORD` in the
  server's and pane's environment (never argv), readiness through authenticated `/api/info`,
  and a 0600 record under the private state directory's `opencode-servers/`. Stop, cleanup and
  force-stop interrupt the session's running turn and its subagents first. They then stop a
  private server; they never stop the shared service, because other sessions run on it. On a
  private server an orphaned idle server is swept after a two-minute grace, with
  running or unknown work left alone. A server that cannot be started or verified holds the
  launch, and the message says why. Listing conversations never starts the shared service.
- **Turn notices and recovery.** The generated plugin reports a finished turn with bounded final
  words, permission and form asks with their question/command detail, and an interrupted turn;
  a failed turn ends its turn marker and announces nothing (terminal failure is unclaimed), and
  no limit kind is claimed. A first-turn loss is resumable because the conversation mark is
  written at turn start; a surviving engine is reattached rather than restarted, and its
  work-status answer prevents a duplicate nudge. Ambiguous ownership, wrong folder, failed
  record write, unreadable sibling or failed probe holds. A pending ask survives reattachment
  and is answered once. **An unsent draft is lost with a lost tmux server** (OD-13,
  2026-12-16): OpenCode keeps it in the client and this project stores no prompt text or
  keystrokes to restore it.
- **Request review.** On a verified running OpenCode 2 session, a permission request shows the
  complete escaped command and any persistent grant pattern before **Allow once**, **Always
  allow** and **Deny**; an oversized or unfaithful rendering offers only the pane. A form
  shows every field with its options, descriptions and custom entry, paging and reviewing before
  **Submit**, with **Back** and **Dismiss**. Multi-select and unobserved field types stay
  pane-only. Every press or typed answer re-reads the message, running state, server generation
  and the exact request including its full displayed payload; a stale, changed or replaced
  request refuses by name and never settles a newer one. Request payloads stay in memory, not
  in SQLite callback rows or logs.
- **Relay, provider queue, interrupt and commands.** The local deferred message and OpenCode's
  provider inbox are listed separately and never mirrored. Cancel re-reads id, delivery and
  whole text before deleting; because OpenCode's DELETE answers 204 even for an unavailable or
  delivered item, a successful delete is reported **uncertain**, never cancelled. Replacement is
  withheld whole before any delete/enqueue with the owner's text kept, and a `steer` item is
  never replaced. **Interrupt** appears before the stops only for a verified running turn bound
  to its marker start time; it issues one provider interrupt and reports only the provider's own
  confirmation, keeping the session open and leaving its queue waiting. **Interrupt all** is a
  second action beside it, offered only when the agent's control declares `interrupts_subagents`
  and the session or a subagent is at work, including when its own turn has ended; its label
  says it drops queued messages. One press ends the session's turn and every running descendant
  (never a same-folder sibling), reports how many ended or that nothing was running, and puts
  the cost on the label first (DEC-203). OpenCode 2.5.1's command route was measured and is not
  routed (name-only dispatch can be shadowed by a project template and has no immutable
  identifier); a `/` line is refused on the provider replacement route, and no surface offers
  a command row or text-to-command path.
- **Host pairing.** Settings shows **OpenCode Remote Control** on both surfaces, with `/pair` as
  a shortcut. The reading reports configured, serving and route facts separately; disabled,
  foreign-listener, broken-route and unreadable states are not shown as off. Pairing is
  host-wide: a paired client can see every OpenCode session on this host and can answer and
  prompt each one on the shared service, where new managed sessions run. The action list says so before a link is minted, and names the managed sessions on a private
  server, which it cannot control. **Stop
  shared service** is refused, with their number, while managed sessions use it. Revoking clients
  and disabling the route restart the service: the action list gives the number of sessions interrupted before the press, their panes stay open, and OpenCode continues their turns. A local link is labelled local-only, shown once in a protected message or ephemeral console modal, and
  expires in five minutes. An internet link (Expose and pair) is sent as a copyable, tappable
  message with a Copy link button and no preview, and the console shows it with a QR code to
  scan with the phone; a granted client's access lasts about 400 days and survives stopping
  or restarting the service. Start/stop, local link, route disablement and client revocation are
  separate actions, each on one press with its consequence on the list; a press drawn against an
  older state is refused without mutation. Internet exposure (Expose and pair) is offered since
  0.84.1, on its own press with its own consequence; the owner turned it on before the disposable-host
  check ran (DEC-164), so revocation over the internet route is unproven. Stopping is **not** revocation; disable the
  route with `opencode service set remote false` (and restart a serving service), and revoke
  clients by rotating the service password (`opencode service unset password` then restart),
  verifying the old credential fails. The product never runs `opencode service set password
  <value>`, never starts a disabled service, never overrides a foreign listener or unreadable
  state, and never runs `opencode pair --remote --yes` without an owner press for that call.
- **The Ollama Cloud plan.** Settings **Ollama Cloud** toggles `ollama-cloud` in
  `[limit_accounts]` (`off` default). On reads the `ollama-cloud` key OpenCode stores in
  `~/.local/share/opencode/auth.json`, else the one Pi stores in `~/.pi/agent/auth.json`, in place
  and never copied, else the owner's own in `~/.config/remote-agents/account-keys.json`, and asks
  `https://ollama.com/api/balance` at most once a minute in each process that shows limits (the
  service, and each open console, keeps its own minute); `doctor` reports it on its
  `limit_accounts.ollama-cloud` line as `on (reads your stored Ollama Cloud key and calls ollama.com)`,
  followed by the place the key is read from. `no key found` means that no place holds one (run
  `opencode auth login` for Ollama Cloud, or enter a key in the console's Settings), and `OpenCode's key was refused` that ollama.com
  refused the one OpenCode holds (`Pi's key` and `own key` are said the same way). To turn it off, open its row in
  the console and choose `Turn off`, press it off in the bot, or set the key to `"off"`; its limits row then goes away. Until
  0.97.0 this was OpenCode's switch at `ollama-cloud` (DEC-170). A file that still says so
  reads as this account on and OpenCode's own switch off, and the first press on either row
  moves it. Before rolling back below 0.97.0, delete the `[limit_accounts]` table, and below 0.86.0
  also set `opencode_limits_source` to `off` if it still reads `ollama-cloud`: older versions
  refuse each and the service would not start.
- **The OpenCode Go plan.** Settings **OpenCode Go** toggles `opencode-go` in `[limit_accounts]` (`off`
  default). On reads the `opencode-go` key from the same places as Ollama Cloud's, in the same order, and asks
  `https://opencode.ai/zen/go/v1/usage` at most once a minute in each process that shows limits. The row has the
  five hours and the week, and under them the month on a line of its own. A window that is used up reads `full`.
  **OpenCode documents this call at another address, so this one may stop answering**: the row then reads
  `unreadable`, and nothing here needs repair. What it answered on 2026-12-26, and what OpenCode's page says, is in
  [acceptance-opencode-go-usage.md](acceptance-opencode-go-usage.md). It is not OpenCode's own switch below, which
  asks OpenCode's service.
- **The OpenRouter credit.** Settings **OpenRouter** toggles `openrouter` in `[limit_accounts]` (`off` default). On
  reads the `openrouter` key from the same places, in the same order, and asks `https://openrouter.ai/api/v1/key` and
  `https://openrouter.ai/api/v1/credits` at most once a minute in each process that shows limits. The row has the
  free requests used today, which start again at midnight UTC, and the credit. Where OpenRouter refuses the
  second call to this key, the row says what the key spent and not what is left. What was spent today and this
  month is that one key's, not the account's.
- **Opt-in account limits.** Settings **OpenCode limits** toggles
  `limits.opencode_limits_source` (`off` default; `usage-api` opt-in) on both surfaces. Off
  makes zero account requests, and OpenCode then has no limits row. (Whatever the
  switch says, the shared service is asked for its model list, on this host, with its own password: that
  is where a session's context window comes from. Each process keeps the list five minutes.)
  `On` currently reads `OpenCode limits: withheld, see Settings` and still makes zero account requests because no
  authorized change has qualified the shape (`METERED_SHAPE_QUALIFIED = False`; one unqualified
  reading was captured on 2026-12-26). A
  qualified reader would only ask the already-running shared service's loopback read-only
  limits route, using its own existing login; it never starts the service, copies the Console
  login or changes provider settings. Local session context still comes from read-only
  `opencode.db` token accounting. No OpenCode limit screen or terminal stop evidence exists, so
  no OpenCode stop/lift is inferred; the existing once-only lift path is unchanged and a
  simulated lift is regression evidence only. **Rolling back below 0.84.0:** finish all managed OpenCode sessions, let the service
  publish an empty roster, then stop the service and console. The command below refuses while a
  managed session is still on the shared service or on a private server. Run
  `remote-agents install-agent-hooks --provider opencode --prepare-downgrade` with 0.84.0.
  Keep the service stopped and delete `opencode_limits_source` from `[limits]` first (the switch writes it on first use and older
  versions refuse unknown keys), and re-run `remote-agents install-agent-hooks --provider
  opencode` with the older version so its generated plugin matches its parser.
- **After upgrading.** Run `remote-agents install-agent-hooks --provider opencode`, then
  `remote-agents doctor --json` and check `opencode_plugin`: `OpenCode plugin current` is ready;
  `OpenCode plugin out of date (run remote-agents install-agent-hooks)` means run the installer;
  a `not ours` message means something else stands at the generated path and must be moved
  aside first. `opencode_limits_source` reports `off` or the opt-in cost. Until the
  installer runs, sessions on the shared service send no notices. A running OpenCode 2 server
  loads the reinstalled plugin by itself, with no restart. Sessions
  launched before this build on `--standalone` keep pane and relay use but have no server,
  so request, queue and interrupt actions stay unavailable until restarted as a new managed
  session. Remove the plugin with `remote-agents install-agent-hooks --provider opencode
  --remove`; removal deletes the generated file only if it carries this project's marker and
  restores `opencode.json` byte for byte.

## Grok Remote Control

Grok's Remote Control is a row under **Remote Control** in [Settings](#settings), on both surfaces:
`Grok Remote Control` in the bot and on its Settings page the console calls `Grok · this computer`.
The contracts are [WF-GROK-001 and WF-GROK-002](workflows/grok-remote-control.md). What was measured is
in the records for [the switch](acceptance-grok-remote-control.md),
[macOS](acceptance-grok-remote-control-macos.md) and [pairing](acceptance-grok-pairing.md). On macOS a
press was tried with a stand-in for Grok, not yet with a real one (BL-208).

The switch lives in Grok's own `/remote` panel, so the row shows the last reading with its age
(`read 2m ago`) and a press opens that panel to read it. The bot and the console share that reading.
A press that stops after its key leaves the row unknown with both directions offered: press again, or
look in Grok's panel. With no idle Grok session open, the
service starts one short-lived Grok pane on a private tmux server, uses the panel, closes the pane
and says so in the row's result. That pane runs with the owner's own Grok login in the fixed folder
`~/.local/state/remote-agents/remote-control/cursor-agent`; Grok's own workspace and trust lists
gain that folder once. If Grok asks to trust it, the row names the folder and closes the pane
without answering: trust it in Grok, then press the row again.

**Turn it on or off by hand**, without the bot or the console: open Grok Build in a terminal, type
`/remote` and press Enter on its one-entry menu. On the Remote Control row press Enter to turn it
on; to turn it off move to the row, press `x`, then press Enter on `Remove this computer`. The
panel reads `Off` afterwards. A temporary pane is not left running.

**Approve or refuse a phone.** Open a Grok session first and leave it idle: a phone reaches this computer
only while Grok is open on it, and Grok's app says so when none is. Ask from the phone. Then press
`Phones asking Grok to pair` in the bot, or `Grok · phones asking` in the console's Settings. Compare the code with the one on the phone
before you approve: an approved phone can drive this computer through Grok. The bot shows the codes in
a message of its own and removes it at your next press. After a restart of the service, or a press on a
notice or an old button, that message can stay: delete it yourself. Turning Remote Control off unpairs
every phone. Grok's own panel does the same by hand. The owner answered a real phone with the bot's
buttons on 2027-01-01.

## Antigravity Remote Control

Two settings, both under **Remote Control** in [Settings](#settings), and both off until you turn them on. The
console's rows call them **Antigravity · this computer** and **Antigravity · new sessions**. The contracts are
[WF-AGY-001 and WF-AGY-002](workflows/antigravity-remote-control.md), and what was measured is in the
[record](acceptance-agy-remote-control.md).

| Setting | What it makes reachable | How long |
|---|---|---|
| **Antigravity Remote Control** | This computer. From Antigravity's app or website one can open any folder on it, start Antigravity there and see its active conversations. | Until you turn it off. A restart of the computer does not end it. |
| **Antigravity sessions start connected** | Each Antigravity session that is started or resumed here while it is on. | Until that session ends. |

**Who can reach it:** whoever is signed in to your Google account. That, and what the app can open, is
Antigravity's own statement and was not tested here. There is no pairing code to give out or take back.

**What the switch can start by itself.** Turning it on starts Antigravity's own daemon, and that resumes
conversations that were cut off in the middle of a turn or with a question open. They can run commands
and they use quota: one start used the last 8.9 percent of a week's limit. A force stop, a crash or a
reboot can leave such a conversation. Expect the same when the daemon starts by itself after a restart.

**What a connected session gives.** A session that resumes by itself after a restart and a scheduled one
start connected too. Whoever opens a session has the access it was started with: with **Full access**,
commands run with nobody asked. The pane shows a private link that opens the session, and **Inspect** sends
what the pane shows, the link with it, to the chat. Do not pass it on.

**What is not shown here.** A conversation started from Antigravity's app runs in Antigravity's daemon. It is
not a managed session: no list here shows it, and it sends no notices.

**Turn both off by hand**, without the bot or the console (Linux):

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
agy remote-control stop
sed -E -i.bak --follow-symlinks 's/^([[:space:]]*"?agy_start_connected"?[[:space:]]*=[[:space:]]*)true/\1false/' ~/.config/remote-agents/config.toml
```

The first command after `export` stops the daemon and takes away its systemd unit, so it does not come back.
Expect work that was started from the app to end with it; sessions running here go on. The second is read at
the next launch, with no restart of the service.

**Neither cuts a session that was started connected.** This lists the `agy` programs that were started so, each
with its folder:

```bash
for p in $(pgrep -f 'agy .*--remote-control'); do echo "$p $(readlink /proc/$p/cwd)"; done
```

End each of those sessions. Antigravity's own page also names `/remote-control off`, typed in the pane; that
was not tested here. A session where someone typed `/remote-control` is not in the list.

**Check the two settings:**

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
agy remote-control status
systemctl --user list-unit-files 'antigravity-cli-daemon*'
grep -n agy_start_connected ~/.config/remote-agents/config.toml
```

- `status` must say `Daemon status: inactive`. Any other word there is not "off". Its output holds your
  account's address and a private link, so do not paste it anywhere.
- The second command must list no unit. If one is still there, run
  `systemctl --user disable antigravity-cli-daemon.service`.
- The third must print the key with `false`, or nothing. If it still prints `true` on a line that does not start
  with `#`, open the file and change that word by hand: the command above leaves a key written as
  `remote_control.agy_start_connected` or inside `{ }` alone.

`remote-agents doctor` prints the switch's state without the address and the link. It does not print the other
setting.

All of this was measured on Linux with systemd. On macOS only `agy remote-control status` tells how the
switch stands.

## Screen checks after an agent update

An agent update can change its screen so remote-agents no longer reads it. Codex 0.174 did on
2026-12-04: every message to it was refused with "the agent's screen wasn't recognised" until
the owner tried the bot. The service now checks for this itself.

**What runs.** Two minutes after `serve` starts, then hourly, the service reads each agent's
`--version`. For an agent version, or a remote-agents version, it has not checked, it starts
that agent in a throwaway folder under `~/.local/state/remote-agents/screen-checks/run-*/`:

- its own home, with a dummy key or none and, where the agent asks, the project marked trusted (Pi
  gets no key and is told to stay offline);
- `env -i` with only `PATH`, `TERM`, `HOME`, the XDG folders and the agent's own variables;
- a tmux server of its own (`ra-screen-check-*`), never `remote-agents`.

It then reads three screens with the same checks the relay and the thread binder use before
they press `Enter`:

0. **open** (Grok Build only): its sign-in chooser is drawn, and `Esc` ("Continue signed out")
   is pressed once;
1. **idle**: the empty composer reads IDLE. For Grok Build this is not the relay's own check,
   which refuses any dialog: the screen must read IDLE once the line of its `Signed out:`
   notice is taken away, so the notice with any other dialog or a running turn still fails;
2. **draft**: a fixed text typed key by key reads as a draft that may be sent;
3. **shell-start**, **shell-paste** (Codex and Claude): after a fresh start on a fresh tmux
   server, a pasted `!true …` line reads as shell mode.

`Enter` is never pressed, so no turn runs and no quota is spent. The dummy key may be sent at
start and is refused (Claude shows a 401 notice); the owner's logins are never read. The servers,
their sockets and the run folder are removed at the end. An agent that ignores the hangup is
killed 3 s later, through a handle opened while it was the check's pane, so a process that has
since been given its number is never signalled. Each run folder names the process that owns it
(`owner`) and each agent it started (`agents`: pid and start time); before the next check, a
folder whose check is not running is removed with the servers it lists, and an agent it recorded
is killed if its start time still matches. A folder another running process owns is left alone. A check that fails is run once more at once
before it counts, so a slow start is not news. Codex's startup update check is off in its
throwaway home: an outdated Codex would otherwise open on "Update available" and read FAIL.

**Linux only.** `env -i` hides the owner's logins on Linux: they live in files under the home it
replaces, and no keyring is reachable without the session's D-Bus address. On macOS it was
measured on 2026-12-20 ([`acceptance-2026-12-18-screen-check-macos.md`](acceptance-2026-12-18-screen-check-macos.md)):
the throwaway home hides the login keychain file, but Claude Code queries the per-user
data-protection keychain at every start, which no environment hides. So no agent is checked
there; `doctor` shows `not checked: measured on Linux only`.

**The `cursor-agent` alias.** It runs Grok Build. The check confirms that from the first line
`--version` prints, `grok 2.0.15 (…)`. Grok is checked over its signed-out
screens, with no login: `open`, `idle` and `draft` above, no shell step. Only its composer and
draft patterns are exercised that way; its signed-in idle, busy, permission and plan screens are
not. Any other line is `not checked: the
program its alias runs could not be told from its --version`, never a failure, and sends no
notice: a Grok whose `--version` line changes shape goes quiet here, so read `doctor` after a
Grok update. Switching the alias away from a version that failed deletes that notice.

**What you see.** Nothing, when the screens read. When one does not, one Telegram message:

> ⚠ Codex 0.175.0 changed its screen. remote-agents 0.77.0 can't read it, so messages to Codex
> sessions will be refused until remote-agents is updated. It failed at the idle step. Screens
> saved in ~/.local/state/remote-agents/screen-checks/codex-0.175.0.

The message is deleted when a later check of that agent reads PASS. That happens after a
remote-agents upgrade (a new version re-checks every agent) or after the agent updates again.

**Reading the captures.** The folder holds one `<step>.txt` per step reached (and `.ansi`, the
styled capture the patterns read), plus `result.txt` naming the failed step and why. A later PASS
of that agent deletes the folder with the message. The last
file is the screen nobody could read: compare it with `tests/fixtures/panes/<agent>/` to see
what changed, add it there as a fixture, and fix the agent's `ComposerScreen`.

**Checking by hand.** `remote-agents doctor` prints `screen_checks`, one line per agent: the
version, `PASS` or `FAIL at <step> (<why>); screens in <folder>`, and when it was checked. It
names the program for `cursor-agent` (`Grok Build 2.0.15: PASS · …`). It also shows `not
checked yet` before the first pass (for `cursor-agent` too, until the pass has read what its
alias runs), and
`not checked: <why>` when tmux itself failed or the service stopped mid-check. A check stopped
with the service runs again at the next start; a tmux failure is tried again after 6 hours, not
every hour. `needs a login`, `measured on Linux only` and `declares no composer` are not tried
again until the agent or remote-agents changes version: no rerun could change them.
The record is `~/.local/state/remote-agents/screen-checks.json`. Deleting it makes the next
pass check every agent again. Running the check yourself, from a checkout:

```bash
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_screen_check_live.py
```

A failed check is an alert, never a gate (DEC-002, DEC-155): the agent still launches, and
only messages to it are refused, as they would be anyway.

### Interrupting a turn

**Interrupt** ends the turn that is running and leaves the session open. Both surfaces offer it
above the stops, only while a turn is known to be running. The button is bound to the turn it was
drawn for; if that turn has ended and another has started, the press is refused and you refresh.
One key or one request is sent, never two. **Interrupt all** is a second action beside it for a
control that declares `interrupts_subagents` while its session or a subagent is at work
(`at_work`, including when the session's own turn has ended): one press ends the session's turn
and every running descendant by `parentID` — never a same-folder sibling — and answers with the
count, or that nothing was running; the press is bound to the family its row showed and refuses
another. Its label says it drops queued messages (DEC-203). Plain
Interrupt keeps OpenCode's queue; measured on 2.6.7, a steering message or a message that starts
a turn is lost with Interrupt all, while a `queue` item waiting behind a running parent turn
stays in the inbox and runs on a later turn.

| Agent | How the turn is ended | What to know |
|---|---|---|
| Claude | `Esc` in its pane | Text you had typed stays. A message queued in Claude starts at once. Interrupted before its first output, Claude puts your message back in the input. |
| Grok | `Ctrl+C` in its pane | Not sent while its input holds text, which the key would delete. |
| Pi | `Esc` in its pane, once | Not sent while the list a typed `/` opens is drawn: the key would close that. Text you had typed stays. Messages waiting in Pi go back into its input, unsent. While Pi waits to try the model again, or shortens the conversation by itself, the press ends that wait and is answered "did not confirm"; a message you had typed into Pi behind it is then sent. |
| Antigravity | `Esc` in its pane, once | Text you had typed stays. A message queued in Antigravity goes back into its input, unsent. Not sent while its command list, a card or a question is drawn. |
| Codex | its shared daemon, by the turn's id | Only for a session whose thread runs on the daemon. One started with a permission flag in its own command runs outside it and is not offered Interrupt. Interrupt ends a turn only in the conversation the pane itself said it shows. After `/new` or `/resume` the service asks the pane again with one `!` line, once the pane is empty and idle; until then Interrupt is not offered and you act in the pane (DEC-207). |
| OpenCode | its server | A subagent it started may work on: look at the session, or press **Interrupt all** to end the turn together with its subagents. The label warns that queued messages are dropped; plain Interrupt keeps the queue. See the OpenCode section on its queue and interrupt. |

Claude, Grok, OpenCode, Pi and Antigravity need their hooks installed (`remote-agents install-agent-hooks
--provider claude`, `--provider grok`, `--provider opencode`, `--provider pi`, `--provider agy`): the hook is what says a turn started. Without it
there is no Interrupt button.

When nothing was sent, the answer says why:

- *could not tell which program the session runs*: the pane could not be verified.
- *the agent is asking a question, or a menu is open*: the key would answer it. Answer it first.
- *the agent's input holds text*: send or clear it in the session first (Grok).
- *something else was typing into the session*: try again.

*The agent did not confirm the interrupt* is different: it **was** sent, once. Look at the session
before you press again.

### Compacting a session

**Compact** makes the agent go on from a summary of the conversation. OpenCode and Codex sessions
have it, on the bot and on the console. One press acts, and it cannot be undone (DEC-219). For the
others, send `/compact` as a message where the agent takes one; Pi's extension does not do it for you
(DEC-217).

- *Compacting*: the agent took the request. The pane shows the summary, or why there is none.
- *The session is busy*: a turn, a question, a subagent or another compaction runs. In Codex a `!`
  command counts too. So does a message of the service's that is still on its way. Nothing was asked,
  because Codex would end the turn. A Codex session with a subagent at work can look idle in its pane;
  what a compaction would do there is in
  [acceptance-codex-compact-subagent](acceptance-codex-compact-subagent.md).
- *This conversation could not be reached from here*: the pane shows another conversation than the
  service knows, or the server or the daemon does not answer. The service log has the reason, after
  `was not compacted`. After `/new` or `/resume` in Codex, wait until the service has asked the pane
  again (DEC-207), or type `/compact` in the pane.
- *The agent did not confirm*: it was asked, once. Look at the session before you press again.

After an update of one of the two, check it without spending quota:
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_compact.py`. What was
measured is in [acceptance-compact](acceptance-compact.md).

### Answering a permission request from the bot

The "needs your input" notice shows the whole request, with **Allow** and **Deny**. Allow is for
this one time; only the session's page has **Always allow**, and only for OpenCode. Claude, Codex,
OpenCode, Grok and Antigravity have it. Pi asks for no permission (DEC-193). What it needs:

- **Claude:** its hooks, installed by 0.93.0 or later. Its hook waits for your press while the pane
  shows the same question; whichever comes first wins. It waits for a day at most. A helper agent's
  question has its own asker's file and a 30-second wait: the notice says a helper agent asks and
  that it waits 30 seconds, and its **Allow** and **Deny** buttons are there for that wait. A question
  that the bot could not show with its buttons does not wait: the pane asks after 3 seconds. When the
  wait ends unanswered the buttons go and the notice says the question is in the pane. With the
  service stopped, or its hook not acknowledged within 3 seconds, the hook leaves at once and only
  the pane asks.
- **Codex:** a session on its daemon. One started with its own permission flag has no buttons. The
  ask is read and answered in the conversation the pane itself said it shows. After `/new` or
  `/resume` there are no buttons until the pane, empty and idle, has been asked again (DEC-207).
  A file edit shows its files and line counts, not the new text: open the session to read it. Wider
  permissions last until the turn ends. A question of Codex's own has its options on the notice, and
  **Type your own answer** where Codex takes one. The session's page has **Answer question** too.
  The session's page on the console has the same answers (DEC-220).
- **Grok:** its hooks, and a card that is whole on the screen.
- **Antigravity:** its hooks, and a command card that is whole on the screen. The command you read
  is the one its hook noted, and the card must show that very command. Antigravity cuts a long
  command on its card, after some 450 characters at 80 columns: such a one has no buttons. Nor has a
  card on which you pressed `Tab` to add your own words, or a command that holds a tab or another
  sign that a screen does not show as it is. The card does not say which command it asks for, so
  there must be only one: when Antigravity asks for two commands in one step, or once a helper agent
  or another `agy` ran a command, you answer in the pane. Two commands count only for their own
  step. After a helper agent or another `agy`, it lasts until a turn ends by itself with nothing
  left running. One that you refuse or interrupt does not count. After a helper agent, Antigravity
  can say that something still runs when nothing does, and then that turn does not count either. So
  it can be several turns. There are no buttons either while another `agy` that began between two
  turns holds the session. If that one was killed, answer in the pane; then send a message from the
  bot, or press Interrupt while a turn runs: the buttons come back after the next turn that ends by
  itself. Nor are there after 32 calls in one step, or 128 by helper agents and other `agy`s. If the
  session runs one `agy` after another in the background, a press may say that the request is no
  longer waiting while its card still stands: nothing was sent, so answer in the pane.
- **OpenCode:** its server, as before.

> **Upgrading to 0.93.0: re-run `remote-agents install-agent-hooks --provider claude`.** With the
> older entry Claude ends the waiting hook after ten minutes. The notice then says "Answered in the
> pane, or no longer waiting here." while the question may still be open in the pane.
> `remote-agents doctor` calls the older entry `stale`. A Claude session that was already
> running may keep the older limit until it is started again.

What the notice can say after a press or a look, unless another question is reported at that moment
and takes its place:

- "✅ Answered: Allow once", or the name of another answer. The agent took it. If you answered in the pane at the same
  moment, look there: the pane's answer may have been first.
- "Answered in the pane, or no longer waiting here." There was no press from the bot.
- "The wait is over. The question is in the pane." A Claude helper agent's 30-second wait ended
  unanswered; answer it in its pane.
- "Nothing was sent: that request is no longer waiting. It was answered in the pane, or it ended."
- "The agent cannot be reached, so nothing was sent." The buttons stay, so you can try again.
  Antigravity's card is also told so when it is not whole on the pane, or when a helper agent or
  another `agy` ran a command while it waited: then answer in the pane.
- "The answer did not reach the agent." or "The decision was not confirmed." It is not tried again.
  Answer in the pane, or look there first.
- "Cannot be shown whole here." The request is too long, or has characters you would not see or would
  see in another order, such as right-to-left letters, or a space after a backslash at the end of a
  line. For Antigravity also: its card does not show for certain which command it is. There are no
  buttons.

A file edit in Grok or Antigravity, any other card of theirs that is not for a command, a question with
choices in Claude, Grok or Antigravity, a plan, a Codex request that this version does not know, and
anything asked by a helper agent that Antigravity started have no buttons either, and the notice does
not say why. A Codex edit of more than 20 files, or with very long names, shows as many as fit,
says how many more there are, and is answered in the pane. A Claude
helper agent's question has buttons for its 30-second wait while the service acknowledges its hook;
a newer helper agent's question takes the notice, and while the older one's buttons can still be
pressed they answer the older one (DEC-192). For a file edit
in OpenCode the notice names the file and not the change, because that is all the request says:
open the session if you want to see it first. A button on an older notice answers nothing once
another request has taken its place. Grok does not name its requests, so there is one exception: if
you answered its card in the pane and it asks for the very same command again, the older button
answers the new card until the service has read the new report, about half a minute, or longer
while Telegram is slow.

## Scheduled sessions

Schedules are rows in the domain store (`schedules`, migration 17). Only the bot's service fires
them, on its own 30-second pass; the console panes list and change them but never fire one.

- **Restart.** A run due while the service was down starts on the first pass after the restart
  if it is no more than 15 minutes late; otherwise it is reported *missed* with how late, and a
  repeating schedule moves to its next time. A restart in the middle of a run cannot launch it
  twice: each run claims `sched:<id>:<time>` in `idempotency_claims` before it launches, and a
  run found already claimed is reported (*may have started before a restart … check its
  sessions*) rather than launched again. The message is typed at most once; a send that may have
  typed is never retried.
- **What the service keeps in memory.** A notice Telegram refused is retried each pass for ten
  minutes, and lost if the service stops first. A one-shot is deleted when it fires, before its
  message is typed, so a crash while typing loses the schedule, the message and the notice; the
  session it started stays, labelled `scheduled`.
- **Stopping the service mid-run.** A run's message is typed in the 90 s after its launch. A
  stop or an upgrade in that window cancels the typing: the run is already recorded, so the
  session stays open with no message typed, and no notice is sent. Upgrade away from schedule
  times.
- **Host time zone.** `doctor` prints `schedule_zone`: the zone named by the `/etc/localtime`
  symlink, or `UTC (fallback: /etc/localtime names no zone)`. The zone is read each time a next
  start is worked out, so changing it needs no restart; a next start already worked out keeps
  its instant until it fires.

To drill it: on the deployed service, schedule a one-shot for `claude` two minutes ahead with
the message `reply with the word OK and nothing else`. Expect one session labelled `scheduled`,
the message typed and answered in its pane (`tmux -L remote-agents capture-pane -p -t <pane>`),
exactly one *Scheduled run started* message with its Open button, and the schedule gone from
the list afterwards. The automated drill is
`uv run --locked pytest tests/e2e/test_terminal_scheduled_launch.py -q`, on a scratch tmux
server, run alone.

## Session rollover

A plan-executing session -- Claude, Codex, OpenCode, Grok Build, Pi or Antigravity -- that hands off at a gate is replaced by one fresh
session of the same agent that takes over its work. The old session is stopped only after that
successor says it accepted
(DEC-115). Only the bot's service does this, on its own 30-second pass; the console panes show
it and ask for it but never act.

- **The switch.** `rollover.auto_rollover`, in the `[rollover]` table of `config.toml`, is **off
  by default**. Flip it with *Roll over to a fresh session on handoff* in Settings, on either
  surface (`/settings` on the bot, F2 in the terminal); the first flip writes the table. A
  missing table or key reads as off. A value that is not `true` or `false`, or an unknown key in
  `[rollover]`, is refused when `serve` or the terminal starts (`rollover.auto_rollover must be
  true or false`). Each pass reads the file afresh, so a flip needs no restart, and an edit that
  breaks the value while running reads as off until it is fixed. With it off, no workflow rollover is opened, launched,
  typed or stopped, and an open one waits where it stands. Its patience counts from its last
  move (or from the reset a spent usage limit held it for), so one left waiting long may end `adoption-timeout` or `predecessor-not-idle` when the
  switch comes back on. **A rollover with a note is not governed by the switch**: it runs only
  on your own press, and it runs whatever the switch says
  ([Rollover with a note](#rollover-with-a-note)).
- **The mark.** `rollover.mark_at`, also in `[rollover]`, is optional: a table of profile to an
  integer from 50 to 99, such as `mark_at = { claude = 80, codex = 85 }`. A running session at
  or over its profile's figure reads `context 83% - roll over?` on both surfaces. It is only a
  mark: nothing is typed and nothing is sent; roll it over yourself if you want to. A value
  outside 50-99, a non-integer or an unknown profile is refused when `serve` or the terminal
  starts, naming `rollover.mark_at` and the range. A profile left out, or a session whose
  context limit is unknown, is never marked. It is not a Settings row.
- **What starts one.** Claude, Codex, OpenCode, Grok Build, Pi and Antigravity sessions take
  part: each runs a planning plugin that writes handoff envelopes. On all six that is
  the planning plugin built from `planning/` in this repo, which stamps
  `planning-handoff` and learns who it is by running `PLANNING_SUPERVISOR_ID_CMD`. Envelopes
  under the older `remote-agents-handoff` id, from the retired coder-plugins and
  engineering-skills copies, are not read since 0.67.1.
  Which agents roll over is each one's own declaration (its adopt command): Claude and Grok
  Build use `/planning:executing-plans --adopt-handoff <id>`, Codex uses
  `$planning:executing-plans --adopt-handoff <id>`, OpenCode the plain text
  `run the executing-plans skill with --adopt-handoff <id>` (its composer has no command menu,
  so a `/` command would be refused), Pi `/skill:executing-plans --adopt-handoff <id>`, and
  Antigravity `/executing-plans --adopt-handoff <id>` (the Pi and Antigravity adoption lines
  were measured in `docs/acceptance-pi-plan-rollover.md` and
  `docs/acceptance-agy-plan-rollover.md`). Grok Build's line is typed as one paste, which
  opens no command menu. A `cursor-agent` session rolls over only when its pane was read to run
  Grok Build; one that is unverified -- its program never read -- is never rolled over or typed
  into, and an owner's request on one fails `not-rollable`.
  A `ready` envelope from a running one, under `.claude/handoffs/` at the session's handoff
  root (the planning plugin, 1.0.0 or later), opens a rollover -- if it is seen
  within five minutes of being written. One written while the switch was off or `serve` was
  down is cleared, never acted on: the plugin has already told you to resume by hand. So does the
  owner's **Rollover now**: the button on the bot's session screen, or `l` on the terminal's
  sessions list. It writes `request.json` for the workflow, which hands off at its next gate.
  The press says *Rollover asked for — it happens at the workflow's next handoff.* It is offered
  on a running Claude, Codex, OpenCode, Pi or Antigravity session, or a `cursor-agent` session
  read as Grok, with the switch on and no rollover open.
  **Cancel rollover**
  withdraws a request while it is still only requested, on either surface (in the terminal it is
  a row of the session's detail). Once the workflow has answered, only the pass ends the
  rollover. `request.json` is one file per handoff root: a second request at the same root waits
  until the first rollover ends.
- **The handoff root and destination.** The writer reports its control-channel Git top
  level through the bounded command in `PLANNING_SUPERVISOR_ID_CMD` with
  `PLANNING_HANDOFF_ROOT` set. Only an owned acceptable Git root is recorded. The v2
  transaction freezes this source channel separately from destination root/branch/plan/
  locator. Later reports do not reroute it. The destination must name exactly one
  registered project or its live canonical worktree. Invalid/unavailable, alias or
  ambiguous destinations give a named refusal and preserve the predecessor. Legacy v1
  keeps its source project and validated source channel. Retired writer identities remain
  refused (DEC-132). A request written at the default root still cannot reach a plan that
  never reports its different control root; that workflow request ends `request-unanswered`.
- **Codex identity.** Cross-repository writer attribution requires the exact native thread
  to have an independent recorded managed conversation binding. A daemon-starter variable,
  reported root or heuristic hook mark cannot create one. Fresh unbound Codex threads
  refuse, including their first cross-repository call; this native capability remains
  unqualified. Resume such work manually until independently supported; never substitute
  another managed session's identity.
- **The sequence.** The service freezes destination project/folder and the predecessor's
  requested permission snapshot before launching one successor under `rollover:<handoff_id>`.
  A cross-project v2 successor belongs to the destination project, with worktree cleanup
  ownership retained when applicable. Destination trust holds for your explicit answer.
  The service types only the fixed provider adopt command. Matching acceptance must arrive
  before the predecessor can be stopped gracefully onto an idle, empty composer, checked
  again under its key lock. A turn is never interrupted to do it.
- **Folder recovery and completion.** Recorded outside-folder conversations now appear
  under their original project and can be manually or restart resumed. A restart keeps the
  predecessor's confirmed permission mode; a manual resume takes the current default.
  Missing, moved, ambiguous or noncanonical roots hold; legacy automatic rows without root
  provenance also hold. Existing conversation reuse needs a verified matching live/preserved
  pane or displays a named hold without replacement. A correlated v2 whole-workflow finished
  response clears only its matching outstanding request; it launches/stops nothing.
  See [continuation contracts](workflows/session-continuation.md) for source scope and the
  separate native/provider/Telegram acceptance limits. These instructions do not install
  or activate the source checkout.
- **Restart.** Every step is recorded before it is taken, so a `serve` restart part-way finds
  the record and never repeats the step. A launch found in flight with no successor recorded is
  given up (`successor-unknown`), never launched again. A successor found up is waited on, never
  typed to twice. A stop found in flight is never sent again: a stopped predecessor completes the
  rollover, a running one ends `STOP_FAILED`.

**What the session row says**, on both surfaces, after the state word:

| Note | Meaning |
| --- | --- |
| `rollover pending · waiting for workflow boundary` | Asked for; the workflow has not handed off yet |
| `rollover pending · waiting for another session's request` | Another session's request holds this checkout |
| `starting successor` | Waiting for the old session to go idle, or launching the new one |
| `starting successor · waiting for folder trust` | The new session is up on its folder-trust question; trust it and the rollover carries on |
| `starting successor · waiting for this session to be idle` | The new session is trusted; its command goes in once this session is idle |
| `successor validating handoff` | The command is being typed, or is typed; waiting for `accepted` |
| `successor accepted · stopping` | Accepted; the old session is being stopped |
| `rollover failed · predecessor preserved` | `FAILED`; the old session was not touched |
| `stop failed · use force stop` | `STOP_FAILED`; the old session is still yours to stop |
| `continued from #N`, `continued as #N` | The lineage a completed rollover leaves |

The two failure notes show while the old session is still running. A completed rollover has no
state note, only its lineage.

**Only failures send a Telegram message**: *Rollover failed*, the session, why, and *Predecessor
preserved*, or *Rollover stop failed*. It has a button that opens the session. A completed rollover is silent; the row
redraws. A message Telegram refuses is retried for ten minutes, and lost if the service stops
first. The row note is the standing record.

**The message deletes itself** (0.66.0). It goes once the rollover is resolved, or an hour
after it was sent, whichever comes first. Resolved means the session it names has stopped, or a
newer rollover of that session has opened. A `predecessor-gone` failure is removed by time or a
newer rollover only, since its session was already stopped when the message was sent. The message
ids are kept in the UI store (`expiring_notices`), so a restart still removes them on time.

**Force stop stays manual** (DEC-007). A rollover never force-stops. After `STOP_FAILED`, the
owner stops or force-stops the old session.

**A failure holds the next handoff.** After `FAILED` or `STOP_FAILED`, that session's next
`ready` is not acted on until the owner presses **Rollover now** again. Every ending clears the
handoff's envelopes, so its id cannot be adopted by hand afterwards. A failure after the launch
can leave the successor open; the message says so (*Its successor #N is still open*). Stop it
if it is not needed.

### Rollover with a note

A session that runs no plan has no workflow to hand off, so **Rollover now** would only wait
for a plan that never comes (`request-unanswered`). **Rollover with a note** moves it instead (BL-119, WF-CONT-007):
the button on the bot's session screen, or the row of the same name in the terminal's session
detail. It is offered on a running session of Claude, Codex, Grok (since 0.91.0), OpenCode
(since 0.92.0), Pi (since 0.100.0) or Antigravity (since 7.8.0), with no rollover open, **whatever the auto-rollover switch says**: your press is the
consent for this one rollover.

1. Once the session is idle, the service makes a folder for this one rollover in the
   session's folder, `.remote-agents-note-<id>/` (git ignores it), and types one fixed
   request: *Write a handoff note for a fresh session to
   `<root>/.remote-agents-note-<id>/note.md` … Write only that file, then stop.* Not under
   `.claude/`: Claude asks before it writes there. Antigravity under "Ask" asks before it writes the
   note anywhere, and the rollover waits for your answer to that card (measured in
   `docs/acceptance-agy-note-rollover.md`). The row reads *rollover with a note · waiting for this session to be idle*, then
   *… waiting for the session's note*.
2. Once the note is there and the session is idle again, a fresh session of the same agent
   starts in the same folder (through the usual trust and permission steps) and is typed one
   fixed message: *Read `<path>` and continue the work it describes. Work in `<folder>`.*
   `<folder>` is the folder the note was written for (the session's folder, recorded when the
   note's folder is made), so a note that says "this folder" means that one.
3. When that fresh session finishes its first turn, the old one is stopped gracefully, only onto
   an idle composer. The row reads *continued as #N*; the note's folder is removed, as it is
   when the rollover fails or is cancelled. A note the session writes after a failure or a
   cancel is removed on the next pass, while that rollover is still the session's latest. Anything else the agent left in the folder stays, with
   the folder's `.gitignore`, for you to look at.

The service types only those two sentences. Neither holds a word the agent wrote, and each is
typed at most once, except that the fresh session's is typed again after a usage limit stopped it.
**Cancel rollover** before the request is typed means nothing is typed.

Its own failure codes (the old session is kept running in every one, and one notice says so):

- **`predecessor-not-idle`** — the session was not idle within 10 minutes of the press, or it
  wrote its note and then never went idle again. Let it finish, then press again.
- **`request-stale`** — the press, or the note the session wrote, was not acted on within 10
  minutes: the service was down or busy, or the session went idle only after that. No fresh
  session was started and nothing more is typed, because a late hand-over could land while you
  were using the session. If the press was stale, nothing was typed; if the note was, the
  request had been typed and the note is removed. Press again.
- **`note-unwritten`** — the session wrote no note within 10 minutes of being asked, not counting
  time a usage limit stopped it. Look at its
  pane: it may have refused, or be asking you something. Press again when it is idle.
- **`note-refused`** — what the session left at the note's name is not a note (a link, a
  directory, an empty file, over 32 KiB, another user's). Remove it and press again.
- **`not-typed`** — the request, or the fresh session's first message, was not confirmed typed.
- **`adoption-timeout`** — the fresh session did not finish a turn within 30 minutes, not
  counting time its spent usage limit held the rollover. After a limit its first message is
  typed again, once, and the 30 minutes count from then. It is left
  open: look at its pane, and stop whichever session you do not want.

### Failure codes and what to do next

Each is recorded on the rollover as `FAILED: <code>`. None of them touches the old session.

**"Ask again" takes two steps.** The old session ended its turn when it handed off, and its
plan reads a request only at a gate. So press **Rollover now**, then tell the old session to
carry on with its plan. At its next gate it hands off again, and the pending rollover picks up
that new handoff. Until then the row reads *rollover pending · waiting for workflow boundary*,
for up to 24 hours from when you asked, or from its own turn where another session's request
held the checkout, not counting time a usage limit stopped the old session
(5 hours at most when no reset is known). A session the limit stopped before it handed off goes on
only when something resumes it: "resume after a limit" does; with that off, or for an agent whose
limit stops are not read, tell it to carry on yourself. After that the request is given up as
`request-unanswered`. At the plan's last gate a request does not hand off, because the plan
closes out instead, so cancel the pending rollover then.

- **`predecessor-not-idle`** — the old session was not idle for 10 minutes, so nothing was
  launched. Let it finish its turn, clear its input or answer its question, then ask again.
  After a folder-trust hold (see `successor-untrusted`) the successor was launched but never
  typed to: it is left open, so stop it before asking again.
- **`predecessor-gone`** — the old session stopped before its successor was up. Nothing is left
  to stop; launch or resume by hand if the work should go on.
- **`launch-failed`** — the launch raised, or answered with no session. Its key is claimed, so
  it is never retried. Read the journal for the error, check the project's sessions for a stray
  one, then ask again.
- **`successor-unknown`** — a launch may have happened with no successor recorded: a restart
  mid-launch, or a launch key already claimed. Look in the project's sessions for a new session
  of the same agent from that time, stop it if unwanted, then ask again.
- **`successor-untrusted`** — the successor sat on its folder-trust question for 2 hours with
  no answer. A successor on that question does not fail the rollover at once (DEC-125): the
  rollover holds, types nothing, and the bot sends the usual trust message. Press **Trust**
  there and the rollover carries on, typing its command once — but only while the old session
  is still running and idle; if you went back to working in it, the rollover waits for it to be
  idle again for up to 10 minutes from the trust (then `predecessor-not-idle`), and ends as
  `predecessor-gone` if it stopped. A held rollover cannot be cancelled: choosing *No, exit*,
  or stopping the successor, ends it as `successor-failed`. Only after 2 hours unanswered is it
  this code; the successor is left open, still asking. Trust it, stop it, then ask again.
  **A Codex successor on "Hooks need review"** holds the rollover while the question is
  open. Inspect its session detail. **Trust all and continue** trusts the reviewed hooks,
  which can then run outside the sandbox; Codex remembers them until they change. The bot
  then asks Codex whether any hook is still waiting for review. If one is, the reply says
  the hook files changed after the review opened, and the next session asks again.
  **Continue without trusting** declines the reviewed hooks and keeps the agent running.
  To read the hook definitions first, choose *Review hooks* in the native pane. Rollover
  resumes after the dialog clears and the thread binds. A decline can leave that binding
  unavailable.
  The two-hour hold starts at the first hold, including folder trust.
  **A Codex successor in another project** (its handoff root is the old session's checkout)
  may also write that checkout's `.claude/handoffs/` folder from inside its sandbox, and
  nothing else of it, under *Approve for me* and *Ask*, so its acceptance lands (BL-144,
  DEC-148). The grant is withdrawn when the rollover ends. A `.claude` or `handoffs` that is
  a link, or not yours, gets no grant.
  Claude asks again in a folder that became its own git repo after the first session started:
  its trust lookup stops at the repo root, so trust inherited from a parent folder no longer
  applies.
- **`successor-failed`** — the successor failed to start, or its pane went away (also after it
  accepted, before the old session was stopped). Inspect it, then ask again.
- **`not-typed`** — the command could not be typed, or its send was not confirmed; the message
  names why. *no adopt template declared* means the agent stopped declaring an adopt command while
  the rollover was open (a revert across a restart); nothing was typed. The successor is
  left open; for any other cause it may hold the half-typed command. Stop it, then ask
  again. A successor you trusted that then shows a second question (a permission or MCP
  prompt) ends here at once rather than waiting again.
- **`adoption-timeout`** — no `accepted` within 30 minutes, not counting time a spent usage
  limit held the rollover (the session row then says it waits for the limit reset, or for the
  usage limit when no reset is known). A minute after the reset, or after 5 hours when no reset
  is known, the command is typed again, once, with "resume after a limit" on or off, and the 30 minutes count from then. When it could
  not be, the message says *not typed again after the limit* and why: the successor held your
  draft or a dialog, it or the old session was busy, or the service restarted while typing. The
  successor is left open. Its
  envelopes are cleared, so look at its pane: if it says it adopted the handoff and is working
  the plan, it took the work over late -- stop the old session yourself; otherwise stop the
  successor.
- **`id-mismatch`**, **`no-ready`**, **`cwd-mismatch`**, **`branch-mismatch`**,
  **`plan-missing`** — the successor refused the handoff and wrote its own `failed`: the wrong
  handoff, no handoff found, another directory, the checkout on another branch, or the plan not
  found. It is left open. Fix what it names, stop it, then ask again.
- **Any other refusal the planning writer publishes** -- `state-ownership`,
  `run-not-runnable`, `locator-mismatch`, `pending-subplan` and the rest of its closed set --
  ends the rollover at once, in words, at either envelope version; the successor is left open
  as above. On 2026-12-10 a refused `accept` wrote nothing and the rollover waited out its
  30 minutes instead.
- **`not-rollable`** — the session's agent writes no envelopes, or its program was never
  verified. Only Claude, Codex, OpenCode, Pi and Antigravity sessions roll over, and
  `cursor-agent` ones read as Grok; the detail says which.
- **`no-handoff-root`** — the project is in no git checkout and the session's writer never
  reported a root, so there is nowhere for envelopes. Rollover needs the project inside a git
  repository, or a planning writer that reports where it works.
- **`request-unwritten`** — `request.json` could not be written. Check that `.claude/handoffs/`
  at the checkout's top level is writable, then ask again.
- **`request-lost`** — the written request was gone, or named another session, before the
  workflow answered. It is never written again. Ask again.
- **`request-unanswered`** — no workflow handoff answered the request within 24 hours of asking, or
  of its turn where it waited behind another session's request, so it was given up and the
  checkout is free for another request. The old session is untouched. If its plan is still
  running, ask again and tell it to carry on.

**`STOP_FAILED`** means the successor accepted and holds the work, and the graceful stop of the
old session was not sent or did not verify. Stop the old session when it is done, or force stop
it. The cause is recorded as the code:

- **`predecessor-not-idle`** — not idle (or not running: orphaned, still starting) for 10
  minutes before the stop, or not idle under the stop's own key lock when the keys were due.
- **`stop-unconfirmed`** — the stop raised, the terminal answered it not exited with no cause,
  or a restart found it in flight with the session still running or not settled within 10
  minutes. The stop may have landed: check the session.
- **`graceful_timeout`** — the exit keys went in, and it did not exit in time.
- **`composer_holds_text`** — its input held text.
- **`keys_busy`** — something else was typing into it.
- **`agent_asking`** — it was asking a question, or a menu was open.
- **`unknown_session`** — its pane could not be found. The stop may have landed: check the
  session.

## Session worktrees

A second session on a git project can run in its own worktree (BL-116). The README's
[Worktrees](../README.md#worktrees) section is the owner's view; this is what to check and do.

- **When the choice appears.** Only with another session on the project in `starting`,
  `untrusted`, `running` or `stop requested`, and only for a project folder that is the top of
  its repository. A press while nothing contends launches as before. Schedules never ask and
  always launch in the shared folder (DEC-114).
- **Where folders live.** `~/.local/state/remote-agents/worktrees/<project>/<session id>/`,
  behind a `<project>/` folder made mode 0700 (git creates the session folder under your
  umask), on branch `ra/<first 8 of the session id>`. The rows are `worktrees` and
  `session_worktrees` in `sessions.sqlite3` (migration 19).
- **The copy list.** `[worktrees] copy` and `[worktrees.projects]` in `config.toml`, both
  optional; a missing table is not drift. A listed path that is absolute, contains `..`, or names
  git's state or a secret is refused at load, naming the key (`worktrees.copy` or
  `worktrees.projects`). Only untracked regular files are copied, never through a symlink.
- **Trust.** Nothing is pre-written (DEC-016). Codex and Claude inherit the main repository's
  trust, measured on 2026-10-09: [acceptance record](acceptance-2026-10-09-worktree-trust.md).
  Grok has not been measured there; if it asks, answer it as usual.
- **A failed creation** leaves nothing: the launch fails with git's one-line reason, and any
  branch, folder or copy made so far is undone with git's unforced verbs. If even that undo was
  refused, the reason names what was left and the command that clears it.
- **Auto-removal.** `serve` alone runs the cleanup, every 60 seconds; the terminal never does. A
  folder goes, with its branch, only when every session bound to it has ended, no rollover for
  them is open, it was cut from a branch that now contains its branch and every commit its own
  refs, reflogs and pseudo-refs reach, and `git status` lists nothing in it but unchanged copies
  (ignored files and `.git`-named entries included). It never forces. A removal cut off by a
  shutdown stays and is listed as dirty. So, usually, does a worktree an agent built or tested
  in: its `.venv`, `node_modules` or build output are ignored files, and a `status` listing past
  the read cap (64 KiB) reads as dirty, not as a `git:` refusal.
- **`doctor`'s `worktrees` list.** Every recorded, not-removed worktree, as
  `path · branch · reason`: `unmerged`, `not on its branch`, `dirty`, `in use`, `detached base`,
  `removable` (the next pass takes it), or `git: …` / `fault: …`. It never moves `healthy`. An
  absent list means the store could not be read at this build's schema or the listing ran past
  its 30-second bound.
- **Removing a kept worktree by hand.** Look first — `git -C <path> status --ignored` and
  `git -C <project> log <base>..ra/<id>` — because unforced `worktree remove` refuses modified
  and untracked files but **deletes ignored ones without asking**, and `branch -d` judges
  "merged" against the main checkout's current branch, not the recorded base. Then, from the
  main checkout: `git -C <project> worktree remove <path>` and
  `git -C <project> branch -d ra/<id>`. Use `--force` / `-D` only once you know what you are
  discarding. The row stays recorded; the next
  pass sees the folder, entry and branch gone and marks it removed.
- **The git line.** Read per render through `Backend.git_summary` (the terminal's row marks on its
  one-minute context refresh), bounded at two seconds without waiting on git, one read per
  folder at a time, never stored. A worktree is measured from the `merge-base` of its branch and
  its base branch (the commit it was cut from when it has no base branch), with its unchanged
  copies not counted as dirty; a shared folder against `HEAD`, prefixed `checkout:` — the whole
  repository for a project that is a subfolder of one. Counts are `diff --shortstat`'s, so a
  change of any size still has a line; it needs git 2.28 or later (`--no-relative`; the plan's
  Preflight pins 2.36). Reads run with `LC_ALL=C`, so the counts parse under any locale. A
  base branch deleted since the worktree was cut measures from the commit it was cut from. No
  line means no git, a repository with no commit yet, a
  read past its bound, a git refusal, or a folder that is gone.

## Resuming after a restart

When a reboot or a tmux crash takes the managed panes, the next `serve` start brings each
interrupted session back in its own conversation, once (DEC-127). Only the bot's service does
this. The terminal never does.

- **The switch.** `restart.resume_interrupted`, in the `[restart]` table of `config.toml`, is
  **on by default**. Flip it with *Resume after restart* in Settings, on either surface
  (`/settings` on the bot, F2 in the terminal). The first flip writes the table. A missing table
  or key reads as on. A value that is not `true` or `false`, or an unknown key in `[restart]`, is
  refused when `serve` or the terminal starts (`restart.resume_interrupted must be true or
  false`). `serve` reads the switch once at startup, and an unreadable file counts as off. The
  Settings row then says *Could not read*, or *Last known* with the last value it read. With the
  switch off, nothing is resumed and nothing is written, so conversation marks and started
  marks wait until a start with it on.
- **What counts as interrupted.** A record still `running`, or a `failed` one with a readable
  conversation mark, whose pane is gone, **and** a tmux server that is gone or started after that record was
  created. The mark proves the agent took a turn, so a launch judged failed while it worked comes
  back, and one that never ran does not. Restarting only the service
  leaves the panes alive, so nothing is resumed. Killing one pane while its server runs is not a
  restart either. The record ends as before, and nothing comes back.
- **What comes back.** Each interrupted session is resumed with `--resume <id>` /
  `resume <id>` / `--session <id>` of its last conversation, in its worktree if it had one,
  labelled *resumed after restart*. The conversation is the agent's own id, which the hook writes
  at each turn's start to `~/.local/state/remote-agents/activity/conversations/<session>`. With
  no such mark, the session's `resume_source_id` is used. A Codex session is resumed on the
  conversation its pane has proven (DEC-207), then on the one it was started on, and only then on the
  mark, which a `codex` you started by hand in the same folder may have written last. If the pane may
  have moved on without having said so, nothing is typed into it, and the notice says *it may have
  moved to another conversation just before; check it*. Pi's extension writes the mark when a
  turn ends, and when a conversation that already has an answer is opened: after `/new`, a crash
  during the first turn brings the earlier conversation back. OpenCode's plugin writes the mark when
  a turn ends, from OpenCode's own session id; on OpenCode 2 it also marks the turn's start, so a
  turn interrupted by a crash is known to have been running. A sub-agent's session is never
  marked, nor is an `opencode run` started inside another agent's running turn. That needs the
  plugin this build generates, so run `remote-agents install-agent-hooks --provider opencode`
  after upgrading; until then `doctor` prints `OpenCode plugin out of date (run remote-agents
  install-agent-hooks)`. Running OpenCode 2 sessions load the new plugin by themselves.
  On OpenCode 2 a surviving engine is reattached instead of restarted, and its own work
  status decides whether a running turn is left alone (`not nudged:work survived`; unknown
  holds). Sessions that were in the middle of a turn are
  then sent the same one-line nudge as a session resumed after a usage limit. Idle ones are
  resumed and left alone. An unsent draft is not preserved across a lost tmux server (OD-13).
  **A turn that survived is left alone (DEC-142).** If tmux alone crashes while a Codex turn
  runs, the turn goes on in Codex's daemon, which every managed Codex shares (DEC-139), and the
  resumed pane shows it running (`• Working (12s • esc to interrupt)`). Nothing is typed into it, and the
  notice lists it as
  resumed but not told to carry on, because its turn was still running. A reboot ends the daemon
  and the turn with it, so that session is nudged once Codex has booted; a spinning title while a
  slow MCP server starts is waited out, not taken for a turn. One residual: a surviving turn that
  shows no busy line when the service looks -- Codex streaming its answer, or between tool calls
  -- is read as a boot, waited out, and nudged after it ends. A Codex session that starts a turn
  of its own before the nudge is typed is left alone too, with the same reason. Codex and
  OpenCode 2 are read this way (an OpenCode 2 turn runs in a server outside its
  pane and is reattached); every other agent's turn ends with its pane, so its busy screen is waited out.
  **The stale marker (BL-138).** A turn's marker names the conversation that started the turn.
  If you interrupt a turn, run `/clear`, or submit a new prompt before the old turn's marker has
  ended, the older conversation can stay marked. A restart then resumes and nudges that one.
  How each agent clears it ([acceptance-hook-terminal-sessions](acceptance-hook-terminal-sessions.md)):
  Claude's `/clear` fires `SessionStart` with `source: clear`, which ends the stale marker and
  records the new conversation before its first prompt, while a nested `claude -p` starts with
  `source: startup` and leaves it alone; Grok keeps the pane's terminal session across `/new`,
  whose `SessionStart` ends a stale marker and records the new conversation, and a
  command-started Grok has another session and takes neither (a helper subagent shares the
  session but is ignored by its payload's subagent fields); Antigravity takes the marker at its
  first message ([acceptance-agy-hooks](acceptance-agy-hooks.md)). Codex does not take it over:
  its hooks run in the shared app-server daemon, each in a detached shell session of its own.
- **What is skipped, and why.** Each skip is listed in the notice:
  - `not-resumable`: the agent has no resume (`cursor-agent` while its alias does not run Grok),
    or its program was not found when the service started.
  - `no-conversation`: no mark and no `resume_source_id`. For example, an OpenCode session that
    never started a turn, or one whose plugin predates the build that writes a turn's start mark.
  - `not-held` (0.80.0 and later): a conversation was recorded, but the program the profile now
    runs does not hold it in that folder: a Grok conversation Grok no longer has, or keeps for
    another folder.
  - `handed-off`: a rollover's successor had already accepted the work.
  - `not-adopted`: it was a rollover's successor that had not accepted the work yet. The
    session it was taking over comes back instead, and the rollover then fails.
  - `already-open`: another live session holds the conversation.
  - `superseded`: an earlier start left it half-done, and the conversation was opened since.
  - `worktree_removed`: its worktree is gone.
  - `interrupted`: an earlier start claimed the launch and did not finish.
  - `launch_error` or `launch_failed`: the resume itself failed.

  A resume refused before it started is not a skip. Examples are the Codex daemon guard and
  a folder that could not be read. The notice says *it will be tried again at the next start*.
- **The notice.** One message per start: *Resumed N sessions after restart*, then each of them, with
  why where it was not nudged, then the sessions not resumed with their reasons. It also says how many
  sessions could not be judged when tmux could not be read. A `failed` session is counted there
  only when its marks could be read. It waits until the bot is attached.
  If nothing was interrupted, nothing is sent.
- **Once, durably.** Every decision is written to `interrupted_resumes` in `sessions.sqlite3`
  (migration 20) before the first launch. A session with a final outcome is never acted on
  again. A start cut off mid-pass carries on at the next start without launching or typing
  twice. Only one `serve` runs the pass: it holds `restart-resume.lock` beside the database, and
  a second `serve` resumes nothing (its journal says `another serve holds the restart resume
  pass`). Once the pass has decided, the conversation marks of ended sessions are deleted. To
  see what a start decided:
  `sqlite3 ~/.local/state/remote-agents/sessions.sqlite3 "select * from interrupted_resumes"`.
- **Timing.** The pass runs beside polling, so the bot answers at once. The worktree cleanup's
  first pass waits for the whole pass: every launch, then the nudges. A nudge is tried every 3 s,
  31 times, for an agent to reach its prompt — about 90 s, longer when a send is slow. On Linux,
  `serve` starts at login, so after a reboot the resume happens when you log in.

## Telegram credential denial and recovery drill

The test suite exercises a known-invalid credential against Telegram without reading or replacing
the production credential. Run it together with the configured-owner check:

```bash
set -a
. ~/.config/remote-agents/telegram.env
set +a
uv run --locked pytest -m live_telegram tests/live/test_telegram_owner.py -q
```

Rotate a production credential only when required by an incident. A revoked or replaced
credential must cause polling failure and a supervisor restart attempt — `Restart=on-failure` in
the systemd unit, `KeepAlive` with `SuccessfulExit` false in the LaunchAgent, which is the same
promise in launchd's spelling — and it must not mutate tmux sessions. Restore service only after
the replacement token is present in `~/.config/remote-agents/telegram.env` with mode `0600`.

On Linux:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user restart remote-agents.service
systemctl --user is-active remote-agents.service
journalctl --user -u remote-agents.service -n 100 --no-pager
```

On macOS the job has no restart verb of its own that also re-reads the definition, so re-run
onboarding and read the log files the plist names:

```bash
remote-agents onboard --install-daemon
tail -n 100 ~/.local/state/remote-agents/remote-agents.err
```

## Drills

A drill never opens a tmux server by hand. It goes through one helper:

```bash
scripts/dev/drill_tmux.sh limits bash -c 'tmux -L "$RA_DRILL_SOCKET" send-keys -t drill date Enter'
```

The server is private, named `ra-drill-<pid>-limits`, and holds one session, `drill`. It and its
socket are removed when the command ends, fails or is stopped, and on Linux also when it is killed
outright. A command that is stopped has five seconds for its own cleanup. The drill does not see the pane it was started from: `TMUX` and
`REMOTE_AGENTS_SESSION_ID` are cleared.

**A drill that starts `remote-agents` itself needs a scratch `HOME` and a scratch `TMUX_TMPDIR`,
both exported before the helper.** The program does not act on the drill's server. It acts on
`-L remote-agents`, which is your live one, with the database under its `HOME`. With both set,
`-L remote-agents` is a new server under `$TMUX_TMPDIR/tmux-<uid>/`. The helper does not end that
one: the drill stops it by its pid.

To see what earlier drills and killed test runs left, and to remove it:

```bash
python3 scripts/dev/reap_drill_leftovers.py            # list only
python3 scripts/dev/reap_drill_leftovers.py --check    # the same, exit 1 when there is anything
python3 scripts/dev/reap_drill_leftovers.py --apply    # stop and remove what is listed
```

It lists a tmux server, or a process nobody waits for, only when the drill or test run it names is
gone, so read the list for what it says and not for what it leaves out: a server opened by hand
names nobody and is never listed. The live service, its console and the default tmux server are never listed either. The
next test run also ends the servers of a killed one by itself.

## Drill: does the macOS daemon behave like the Linux one?

[`docs/drill-service-restart-session-survival.md`](drill-service-restart-session-survival.md)
asks whether restarting the service takes running agent panes with it, and answers no on Linux
because of `KillMode=process`. **launchd has no such directive.** The analogue is
`AbandonProcessGroup`, and it is a *consequence* of what `bootout` signals rather than a setting
whose name says what it does — so it is worth less on trust and more on evidence. If it were
wrong, or a later edit dropped it, stopping the service would silently take every in-flight
agent session and the work inside it.

`tests/contract/supervisor/test_launchd_supervisor.py` pins that the key is written into the
plist. That is a claim about a file. The automated half of the behavioural claim is
`tests/live/test_launchd_lifecycle_drill.py`, and it must run **on the Mac, in a terminal on a
machine you are logged in at**:

```bash
uv run --locked pytest tests/live/test_launchd_lifecycle_drill.py -q
```

Two markers guard it, and they are two different reasons rather than one stated twice.
`skipif sys.platform != "darwin"` is about the **host** — a Linux machine has no launchd, and the
command above skips there rather than failing, which is why it is safe to leave in a script that
runs on both. `requires_session` is about the **session**, and it is the reason a hosted macOS
runner cannot host this either: `bootstrap gui/<uid>` needs a domain that only a console login
creates. Enumerate everything CI therefore never runs with:

```bash
uv run --locked pytest --collect-only -m requires_session -q
```

The tests that need `node` are a marked set too, `requires_node`, which CI does run (it installs
and asserts `node`); list them with `-m requires_node` in place of `requires_session`.

What the drill asserts, in order: that no probe session exists beforehand — so its presence
afterwards proves the job created it — then that `bootstrap` succeeds, `kickstart` succeeds, the
probe's tmux session appears, `bootout` succeeds, and the job is really gone. Only then does it
assert the tmux session is **still there**. Every step before the last exists so that the
survival is evidence rather than a coincidence of the session never having been owned.

It is disposable by design (ARCH-11). It writes a throwaway label,
`remote-agents-test-launchd-drill`, never the production one — a `bootout` on the wrong target
would stop the owner's real service on the very machine this runs on — and it uses its own tmux
socket, `remote-agents-test-service`, which the production gateway refuses to mistake for the
real one. The teardown is a fixture rather than the end of the test body, so it deregisters the
job and deletes the plist whether or not the assertions pass, and a second test asserts that
nothing was left registered. **Do not run two of these concurrently:** the label and the socket
are fixed constants, so each run would observe the other's state.

The owner-run half is the Linux drill's procedure with the macOS commands substituted — launch a
real session, take the service down under it, and confirm the *same pane pid* afterwards, which
is the negative half and the one that matters. `launchctl kickstart "gui/$(id -u)/remote-agents"`
is the supervisor's own start verb, and `remote-agents onboard --install-daemon` is the supported
way to re-register a changed definition; neither `launchctl load` nor `launchctl print` belongs
in that procedure, for the reasons under [health checks](#health-checks--macos). Record the
result as `docs/acceptance-<ISO date>-launchd-lifecycle.md` to the standard the Linux drill sets:
a real reading per step, the actual pids, and a step you did not perform marked unperformed
rather than folded into a blanket confirmation. Name the file here or in the code it supports: a
test refuses a record nothing points at.

## Agent activity notifications

> **`activity_poll_seconds` under `[limits]` is required, not defaulted.** `config.py` checks that
> table against an exact key set, and refuses unknown keys and missing ones. It is the same rule
> that rejects a typo'd key: this file is small, exact and hand-edited, and a silently defaulted
> knob is one the owner never learns they have. The shipped value is in
> `config/remote-agents.example.toml`, and the error names the key.
>
> **`activity_quiet_polls` is retired and needs no action.** It was required alongside
> `activity_poll_seconds` until 2026-08-30, when the pane-digest watch it paced was removed. A
> config still carrying it loads and ignores it, and one without it loads too — the key is
> tolerated rather than required, so no host has to be edited on account of the retirement. Leave
> it or delete it; `doctor` reports neither as drift.
>
> **`claude_context_window` is optional, and stating it is what draws Claude's context bar.**
> Added 2026-08-30 under `[limits]`. Claude publishes no context ceiling anywhere a third party
> can read — the transcript records what each turn used and never the window it used it out of,
> and the model name does not answer it either — so without this key a Claude session's row and
> detail show a bare token count and no percentage, which is correct rather than degraded: a
> reader may never invent a number a provider does not publish (DEC-061). Declare it and the
> gauge gets a bar and a percentage, stamped as declared configuration rather than as something
> measured:
>
> ```toml
> [limits]
> claude_context_window = 1000000
> ```
>
> Optional like the retired key and unlike everything else in the table, so a config without it
> loads unchanged. `remote-agents doctor --json` reports `config.claude_context_window_stated`,
> which is how to tell "not declared" from "declared and wrong". Codex needs nothing here — it
> states its own window, and its bar has always drawn.
>
> **`doctor` now catches this class before the restart does.** Run `remote-agents doctor --json`
> against the deployed config first: it no longer raises on a config it cannot load, and reports
> the drift under `config` — `missing` and `unknown` naming the keys, and `invalid` carrying the
> refusal for **any other reason `load_config` says no once the key sets agree**. That is wider
> than an out-of-range number: a section that is not a TOML table, a path that is relative or does
> not exist, and the refusal of a file carrying a token or secret all land there too — as does a
> file that is not valid UTF-8. Most name the setting at fault; the token refusal deliberately
> names nothing, and reads only `TOML must not contain tokens or secrets`. `healthy` is `false`
> for any of them. Naming the keys is the point: a report that said only "the config is wrong"
> would send you back here to work out which one.

The service sends unprompted messages when a managed agent stops working, one message per
session per delivery pass, beside the live view rather than inside it. Two sources feed them and
only one has to be installed. A managed `claude` session reports through Claude Code's own
hooks. Codex is hybrid: its `Stop` hook reports `completed`; when Codex emits it, its
`PermissionRequest` hook reports `needs_answer`. On **codex-cli 0.154.0 that hook fires for
every escalation raised**, including `apply_patch` — measured 3 of 3 in
`docs/acceptance-2026-09-19-ask-payloads.md`. On 0.151.0 it did not, which is why the service
also watches the managed pane's content-free `Action Required` title and emits one *inferred*
`needs_answer` until that title clears; that path remains as the fallback for a host still on an
older build. The **title watcher** captures no command, prompt, path or transcript — it reads a
marker and nothing else — and Telegram remains observation-only. A provider-reported permission
in the same pass wins over the title edge, so the two never describe one wait twice.

**Codex `Stop` carries the agent's own last line, and since 2026-09-19 so does a Codex
approval.** A completed Codex turn arrives with the agent's closing sentence, bounded to one line
exactly as Claude's is — the `last_assistant_message` field, read from the hook payload after it
was measured rather than assumed (`docs/acceptance-2026-08-29-codex-activity-detail.md`).

**An approval reported through the hook now names what it is asking (DEC-098).** The owner ruled
on 2026-09-19 that, as the sole operator and the sole recipient of these notifications, their own
commands and paths are not a leak — so `tool_input.description` (the agent's own one-sentence
reason) and `tool_input.command` are read and rendered as `<reason> — $ <command>`, either half
alone when the other is absent. `apply_patch` was measured carrying a command and no reason.

What is **still refused**, on that event and every other: `transcript_path`, `cwd` and `prompt`.
The widening was by exactly two named keys, and
`tests/provider_contract/per_provider/test_codex_quirks.py` asserts it against the whole
serialized record rather than field by field.

An **inferred** wait — one the pane-title watcher raised rather than the hook —
**names no command**, and that is unchanged: the service never renders words for a pane it
deliberately did not read.

**One field is now read, and it is not a description.** `tool_name` — the tool class, e.g.
`Bash` — was declined until 2026-09-06 because the only field it could have landed in was the
one that means *the agent's own words*, where a bare token reads as a sentence the agent wrote.
That was a wording decision nobody had taken (DEC-067), and DEC-074 took it: the token goes in a
field of its own, and each surface words it itself. So a Codex approval from the **hook** tells
you it is waiting *about a shell command* — and, since DEC-098 reversed the refusal above, names
the command underneath it. The class is still the headline and the words still ride beside it in
the expandable quote; that separation is DEC-074's and is unchanged. An approval read from the
**pane title** says only that something is waiting, because a title carries no tool class and no
words to read — open the session to find out what.

Run `remote-agents install-agent-hooks --provider opencode` after upgrading from the
single-file activity plugin, and again after each `remote-agents` upgrade so the generated
plugin matches its parser. It replaces the old entry with a local package at
`$XDG_CONFIG_HOME/opencode/remote-agents-activity/index.mjs` (by default under
`~/.config/opencode`). The installer uses the native `plugins` array when present. Otherwise it uses
`plugin`, which both OpenCode 1.19.3 and 2.4.5 accept. Add `--remove` to unregister the
package and delete its generated code. `remote-agents doctor --json` reports `opencode_plugin`:
`OpenCode plugin current`, `OpenCode plugin out of date (run remote-agents install-agent-hooks)`
or `OpenCode plugin path holds something the installer did not write (move it aside, then run
remote-agents install-agent-hooks)` when something else occupies the generated path.

OpenCode 2 managed panes launch onto OpenCode's shared background service: the pane is `opencode
--session <id>` and carries no session identity, because that service runs other sessions too.
When the service is turned off in OpenCode's settings, the pane gets a server this service
starts: `opencode serve` on a loopback port it picked, with a credential it minted, and the pane is `opencode --server
http://127.0.0.1:<port> --session <id>`. The credential is in the pane's and the server's
environment (`OPENCODE_PASSWORD`), never in argv; the server's environment also carries the
session's identity, because the plugin runs inside the server rather than in the pane. The
service keeps the pid, port and credential in `opencode-servers/<session-id>.json` under its
state directory, mode 0600, and stops that server when the session ends, is cleaned up or is
force-stopped; a reconciler pass stops an orphan after a two-minute grace only when the
provider says no work runs (running or unknown work holds). Start, adoption, stop and sweep are
serialized by a per-session lock and verify process identity before any signal. If a server
cannot be started or verified, the launch holds (`SERVER_UNAVAILABLE`) instead of opening a
second engine. The plugin matches the managed conversation before reporting
`session.execution.succeeded` as completion with bounded final words, `session.execution.interrupted`
as an interruption, or `permission.asked`/`form.created` as a wait; a permission ask carries its
class and the command (`resources[0]`), a form ask carries its question, and transcript text
stays out. A failed execution ends its marker and announces nothing (terminal failure remains
unclaimed), and no limit kind is reported. A `session.model.selected` that names another model is
a line in the console's Feed, `new model`, with the names of both, and is sent to nobody. **The session screen answers both asks** through that
server: complete command and grant pattern with Allow once / Always allow / Deny, or every
form field with paging, option descriptions, custom entry, Review, Submit and Dismiss; unknown
field types and multi-select stay pane-only. Every press or typed answer re-reads the exact
request and full displayed payload, so a stale or changed request refuses by name and never
settles a newer one. `/pair` reads the host's shared service and offers the actions that
verified reading allows; a local link is minted on its press, is local-only, is shown once in a protected
message or ephemeral console modal, and expires in five minutes. A paired client can control
every session on the shared service and none on a private server, and internet exposure is offered on its own press, with its consequence on the list (DEC-164,
DEC-169). The spool keeps the provider conversation ID in the
resume mark. A plain OpenCode 2 launch has no managed root and creates no subscription.
OpenCode 1 uses the same package's v1 handler for `session.idle` and `permission.asked`.

**Like Claude's hook, the plugin loads in every OpenCode session on the host, managed or not.**
It is a global config entry, so a plain `opencode` you start from a shell loads it too, as
JavaScript inside OpenCode's own process for the life of the session. OpenCode 1's handler returns
at once unless the environment carries the identifier this service gives its panes
(`REMOTE_AGENTS_SESSION_ID`). OpenCode 2's reads the private roster of managed conversations for
each event and sends nothing for any other, so an unmanaged session spools nothing. **OpenCode 1's `completed`
carries no closing sentence, permanently**: its `session.idle` has one field, its own session id
(`docs/acceptance-2026-09-06-opencode-activity.md`). On OpenCode 2 the plugin holds the turn's
`session.text.ended` text in memory (bounded at 4096 bytes) and attaches it only to that turn's
succeeded completion; the spool's 240-character detail bound still applies. Neither limit kind
is reported: OpenCode 1 has no event to read one from, and the OpenCode 2 handler subscribes to
no limit event. A running OpenCode 2 server loads a reinstalled plugin by itself.

`install-agent-hooks --provider grok` (0.80.0 and later) writes its own file,
`~/.grok/hooks/remote-agents.json` (under `$GROK_HOME` when that is set), for Grok Build, which
the `cursor-agent` alias runs. It registers
`SessionStart`, `UserPromptSubmit`, `Stop`, `StopFailure`, `StopCancelled` and `Notification` (the
last and `StopFailure` since 0.91.0); the file is the installer's alone,
and the installer refuses a symlink at the file, at `hooks/` or at the Grok root. `doctor`'s
`grok_hook` reports `missing`, `installed`, `out_of_date` (it still reports; since 0.95.0) or
`unusable`. Since 0.89.0 the same command, with or
without `--remove`, also takes out the one `stop` entry an older release may have left in
`~/.cursor/hooks.json`, once its work on Grok's own file has succeeded. It names the file when it
changes it, and leaves every other entry alone. With `--settings` or `GROK_HOME` pointing
elsewhere it does not touch that file.
**Run it, and `doctor`, with `GROK_HOME` unset.** Managed panes never carry `GROK_HOME` (the pane
environment is a fixed list, DEC-158), so managed Grok always reads `~/.grok`; a hook written under
another `GROK_HOME` would never fire for them, and doctor would be checking that other file.

None of these are installed by the unit, by `serve`, by `doctor`, or by `scripts/install.sh`.
Onboarding's offer of the Claude status-line hop also reaches this installer without the command
being typed — in a terminal, on an explicit yes (see **Installing** above). It runs the `claude`
install below, so accepting it installs this provider's event hooks along with the status line.
Install them once per host:

```bash
uv run --locked remote-agents install-agent-hooks
uv run --locked remote-agents install-agent-hooks --provider codex
uv run --locked remote-agents install-agent-hooks --provider opencode
uv run --locked remote-agents install-agent-hooks --provider grok
uv run --locked remote-agents install-agent-hooks --provider pi
uv run --locked remote-agents install-agent-hooks --provider agy
```

The `pi` line writes one generated file, `~/.pi/agent/extensions/remote-agents.js`, mode 0600, and
changes no setting of Pi's. Pi loads it into every session on this computer, inside its own process.
It works only for a session this project started, and only while Pi runs on a screen, not for
`pi -p`. It listens to `session_start`, `session_shutdown`, `message_start`, `agent_start`,
`tool_execution_start`, `tool_execution_end`, `agent_end` and `agent_settled`, and to four events after
which it asks how full the context is. It sends the session's id, the outcome and Pi's last words,
bounded; never your prompt. While Pi runs a tool, the tool's name and its command or file stand in the
session's step file (DEC-232). It also gives Pi each message this project leaves in the session's
folder, as yours (DEC-217). That is the one thing it asks of Pi. Its handlers return
nothing, so it can neither block a tool call nor answer a question. A report that fails or is slow
costs Pi nothing. A link is refused where the file, the `extensions` folder or `~/.pi/agent` must
be, so a `~/.pi/agent` linked from a dotfiles folder is too. Run it with
`PI_CODING_AGENT_DIR` unset: managed panes never carry that variable, so they always read
`~/.pi/agent`. Sessions already running load the extension once they are started again, or on
`/reload` in Pi. Until
it is installed, Pi starts and has its messages typed, its row reads *activity not reported*, a message sent
while it works is refused, and there is no Interrupt.

The `agy` line writes one entry named `remote-agents` into `~/.gemini/config/hooks.json`, and makes the
file if there is none. Every other entry stays as it is. It has four events: `SessionStart`,
`PreInvocation`, `PreToolUse` and `Stop`. They report which conversation the session is in, and a turn's
start and end. `PreToolUse` comes before every tool call. It notes the command, the path or the
question for the notice and for the page's line on what it does now (since 7.3.0), answers nothing, and
leaves the decision to Antigravity. Your prompt stands
in every payload and is never read. A turn's end carries no last words. Antigravity waits for a hook
at most ten seconds.

> **Upgrading to 0.45.0 or later: re-run the `claude` line.** Claude gained a
> `PermissionRequest` hook on 2026-09-19 (DEC-098), and that is the hook that makes an approval
> notification name the command or the question instead of the constant
> `Claude needs your permission`.
>
> **If you do not re-run it, Claude approval notifications stop arriving altogether.** Not
> wordlessly — at all. The same change removed `permission_prompt` from the notification map,
> because on a re-installed host it is the wordless twin of the new event; a host with neither
> has no route from a Claude approval to your phone, and nothing logs that it is missing. An
> agent waiting on a question at 3am will simply never tell you.
>
> Re-running is idempotent and leaves one entry per event. `remote-agents upgrade` does **not**
> do it for you — the installer is a separate command by design, because it writes into a file
> outside this project's control.

> **Upgrading to 0.49.0 or later: re-run the `claude` and `codex` lines.** Both gained a
> `UserPromptSubmit` hook on 2026-09-24 (BL-108, DEC-104). On each submit it leaves a marker
> file, `turns/<session id>` in the activity spool, holding only the agent's own id for its
> session, and that agent's `Stop` removes it. The relay reads
> that marker to know a turn is running while Claude streams its answer, when its screen shows
> nothing busy. The hook reads the event's name and the agent's own session id, never the
> prompt.
>
> **If you do not re-run them, nothing breaks.** No marker is written, and the relay goes on
> reading the screen alone, as before 0.49.0. A message sent while Claude streams can then still
> be typed into the running turn. Agents read their hooks when a session starts, so sessions
> already running pick the hook up only once they are relaunched.

> **Upgrading to 0.68.0 or later: re-run the `claude` line.** It gained a `SessionStart` hook on
> 2026-10-30 (DEC-135). When a managed session starts it leaves an empty file,
> `started/<session id>` in the activity spool, and keeps nothing the session said. That file is
> how the service knows Claude came up when its own startup warnings hold the banner off the
> screen.
>
> **If you do not re-run it, nothing else changes.** A launch whose banner stays off the screen
> is recorded `failed` at 20 seconds, as before 0.68.0, and is promoted to `running` by the
> repair pass after its first prompt. Agents read their hooks when a session starts, so sessions
> already running pick the hook up only once they are relaunched.

> **Upgrading to 0.89.0 or later: run the `grok` line if this host ever ran
> `install-agent-hooks --provider cursor`.** That provider is gone, so the `stop` entry it wrote in
> `~/.cursor/hooks.json` now fails (exit 2) each time the older Cursor program ends a turn. The
> `grok` line takes the entry out. On a host without Grok, add `--remove`.

> **Upgrading to 0.91.0 or later: run the `grok` line again.** Grok's hook gained two events. Until
> it is re-run, `doctor` reports `grok_hook: unusable`, and a Grok that waits for your permission
> sends no notice; finished turns are reported as before.

> **Upgrading to 0.93.0 or later: run the `claude` line again.** Its `PermissionRequest` entry gained
> a longer limit, so that the hook can wait for your press. Until it is re-run, `doctor` calls it
> `stale`, and the buttons stop working ten minutes after the question.

> **Upgrading to 0.94.0 or later: run the `pi` line if you use Pi.** It is new. Until it is run, Pi's
> rows read *activity not reported*.

> **Upgrading to 0.95.0 or later: run the line of every agent you use again.** Each hook command now
> starts Python isolated (`-I`, DEC-195). Before, a file such as `logging.py` in the project's folder
> could be loaded by our hook in place of Python's own. Until it is re-run, `doctor` calls the entry
> `stale`, and it works as before. Codex then opens a new session on *Hooks need review*: read them and
> trust them. The `agy` line is new; without it an Antigravity session reads *activity not reported*.

> **Upgrading to 0.109.0 or later: run the `pi` line again if you use Pi.** The extension now hands Pi
> your messages. Until it is re-run, `doctor` calls it `stale`. A Pi session that was already running
> has its messages typed, as before, until you start it again. 0.110.0 changes the extension once more,
> so that a message can go into a running turn: run the line after that upgrade too. So does 0.112.0,
> whose extension also says how full the context is. After each of them, start every Pi session that was
> already running again: until then its messages are typed, and its context is read off Pi's footer.

> **Upgrading to 7.2.0 or later: run the `opencode` line again.** Its plugin now follows the jobs that a
> session started. Until it is re-run, `doctor` reads `OpenCode plugin out of date`, and a turn that ends
> while a shell or a helper agent runs still says "finished". A running OpenCode loads the new plugin by
> itself within its next turn. The other agents' hooks are the same lines as before.

> **Upgrading to 7.3.0 or later: 7.3.0 needs `install-agent-hooks` for `claude`, `opencode` and `pi`.** Run
> the line of each of these that you use again. They now tell what a session is doing, which its page shows
> (see *What a session is doing now*). Until then `doctor` calls them `stale`, their pages have no such line,
> and everything else works as before. Then start each running Claude and Pi session again. A running
> OpenCode loads the new plugin by itself. Codex and Antigravity need nothing. Claude gains six hooks, and
> waits for them at each tool call, about 20 ms before it and as long after it, in every Claude session on
> this computer. Before you go back
> below 7.3.0, read *Rolling back below 7.3.0*.

> **Upgrading to 7.4.0 or later: 7.4.0 needs `install-agent-hooks` for `pi`.** Run the `pi` line again, then
> start each running Pi session again. Its extension now also says what the session used, which its page shows
> (see *What a session used*). Until then `doctor` calls it `stale`, the page has no such line, and everything
> else works as before. The other agents' hooks are the same as in 7.3.0.

`--remove` takes any of them back out. For opencode that deletes the generated plugin file as
well as its entry, and it deletes only a file carrying this project's own generated-file marker:
anything else standing at that path is left alone. For claude the same install also wraps the
`statusLine` command in the status-line hop that feeds the limits pane, carrying the previous
command in the wrapper's own `--then` argument; `--remove` restores it byte-for-byte, and a
`statusLine` of another type, or a wrapper this installer did not write, is left alone and
named in the outcome summary.

For Codex, then run `/hooks` in the local Codex session and review the exact `remote-agents`
definition before trusting it. If the command, event names, or destination are not the definition
you installed, leave it untrusted and remove it rather than accepting an unexpected global hook.
The managed session’s Telegram card answers its startup hook review either way: **Trust all and continue** or **Continue without trusting**. To inspect the hook definitions before trusting them, choose *Review hooks* in the native pane.

With no arguments this writes to `~/.claude/settings.json` — the owner's global agent
configuration, which this project does not own — and adds one matcherless group to each of
`Stop`, `StopFailure`, `Notification`, `PermissionRequest`, `UserPromptSubmit`,
`SessionStart` and, since 7.3.0, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `SubagentStart`,
`SubagentStop` and `Interrupt` (the
`INSTALLED_EVENTS` of `adapters/agents/claude/hooks.py`), each holding one command. The six new ones run
`python -I -m remote_agents.step_event` with a word for the event; the others run:

```json
{
  "hooks": [
    {
      "type": "command",
      "command": "/path/to/.venv/bin/python -m remote_agents agent-event"
    }
  ]
}
```

The command names the interpreter that performed the install rather than the `remote-agents`
console script, because a hook runs with whatever environment the agent happened to have and a
virtualenv's `bin` need not be on its `PATH`; a hook that fails to resolve is worse than no hook,
because nothing reports it. Re-run the install after moving or rebuilding that virtualenv. A group
is recognised by the parsed words after the interpreter, so a stale entry is replaced rather than
joined by a second one.

**It merges, and it only ever adds those twelve groups.** Every other key, every other event, and
every other group under those twelve events is copied across untouched — including a `SessionEnd`
hook of your own, which is the case this host's real settings file presents. **It is idempotent:**
a second run reports `agent hooks already current in <path>` and writes nothing. If an entry
already runs this subcommand in a form the installer does not recognise — a wrapper, a hand-edit,
a future version — the summary says so and names the events, because it will not touch that entry
and the hook then runs twice for them.

**It refuses rather than damages.** A settings file that is not valid JSON is left exactly as it
was found and the command exits 1:

```text
~/.claude/settings.json is not valid JSON (Expecting property name enclosed in double quotes:
line 2 column 1 (char 19)); it has been left untouched
```

The same refusal, always without writing, covers a `hooks` key that is not a JSON object, one of
those twelve events whose value is not a JSON array, a file whose exact formatting cannot be
reproduced (so a later `--remove` would reformat the rest of it), an empty `"hooks": {}` block
that removal could not tell apart from no `hooks` key at all, and a file that changed on disk
while the command was preparing its edit. Each prints its reason on standard error and exits 1.

Three flags exist and no others. `--settings <path>` names the file to operate on, `--activity-dir
<path>` names the spool the installed command will write to, and `--remove` takes the hooks out
again. Both path flags default to the real ones and exist so that the live drill can drive a real
agent end to end without going near either. `--activity-dir` must be absolute, and it is refused
when another user can write to any existing ancestor of it without the sticky bit. Note that
`serve` always drains `~/.local/state/remote-agents/activity`, so an `--activity-dir` pointing
anywhere else in production means the hooks spool where the service does not read. `doctor` calls
such hooks out of date, and a plain install puts them right.

**The installed command runs Python isolated (`-I`) since 0.95.0.** An agent runs a hook in the
project's folder, and before that a file there with the name of one of Python's own modules, such as
`logging.py`, was loaded in its place. Hooks installed by an older release go on reporting, `doctor`
calls them out of date, and each agent's install line replaces them. Codex asks you to trust its
hooks again. Before going back below 0.95.0, take the hooks out with `--remove`: an older release
does not know this command as its own, and its install would add a second one.

### Verifying the install

Confirm the twelve groups are present:

```bash
python3 -m json.tool ~/.claude/settings.json | grep -c 'remote_agents agent-event'
python3 -m json.tool ~/.claude/settings.json | grep -c 'remote_agents.step_event'
```

Each must report `6`. The second is new in 7.3.0. The first was less in older releases (`5` before 0.68.0, which added `SessionStart`; `4` before 0.49.0, which added `UserPromptSubmit`). Then confirm the guard, which is what makes a global hook safe to install —
the hook writes nothing and exits 0 when `REMOTE_AGENTS_SESSION_ID` is absent from its
environment, so a Claude session started outside a managed pane notifies nobody (a Codex hook is
guarded by the roster instead, below):

```bash
mkdir -p /tmp/ra-hook-check
printf '{"hook_event_name":"Stop","last_assistant_message":"drill"}' \
  | env -u REMOTE_AGENTS_SESSION_ID \
    uv run --locked remote-agents agent-event --activity-dir /tmp/ra-hook-check
ls -A /tmp/ra-hook-check
printf '{"hook_event_name":"Stop","last_assistant_message":"drill"}' \
  | REMOTE_AGENTS_SESSION_ID=drill \
    uv run --locked remote-agents agent-event --activity-dir /tmp/ra-hook-check
ls -A /tmp/ra-hook-check
```

The first listing must be empty and the second must hold exactly one `0600` file named
`drill-<timestamp>.json`. Both invocations exit 0: a hook that fails must never break the agent it
is attached to, so every path through it — a malformed payload, an oversized one, an unwritable
spool, no stdin at all — reports success and costs at most one record. Remove the drill directory
afterwards; it is not the spool the service reads.

The variable itself is injected only into the panes this service launches or resumes, as part of
the curated environment (`HOME`, `LANG`, `LC_ALL`, `PATH`, `TERM`) those panes are given. It is
launch-time context for the hook and never an authority on which session is which; the store and
the tmux inventory remain the authority, exactly as they are for a stop (DEC-006).

**It is inherited by descendants of a managed pane, and the hook cannot tell that apart.** The
variable goes into the managed agent's own process environment — the fixed runner `execvpe`s the
agent with it — so every process started beneath that agent carries it too: a `claude` you start
from a shell inside a managed session, and a `claude` the managed agent runs through its own Bash
tool. Those sessions spool under the **parent's** session id, so their `Stop` or `SessionEnd`
reaches you as a notification naming a managed session that has not finished or ended. Nothing here
is configurable, so this is knowledge rather than a setting: an unexplained "finished" for a session
you can see still working usually means a nested `claude`. A *sibling* tmux pane does not inherit it
— the variable never enters the tmux server's environment, only the launched process's — so an
unrelated pane on the same server is silent, as is any `claude` started outside the managed tree.

**Once the service has written a roster, Codex hooks do not read the variable: they run in the
shared daemon.** Codex runs every turn in one app-server daemon per `CODEX_HOME`, and the pane is
only a client of it. The daemon spawns the hooks, so they carry the environment of whichever pane
started the daemon, which may be a session that ended days ago
(`docs/acceptance-2026-10-13-codex-hook-attribution.md`). So the service keeps a roster of its
live Codex sessions (starting, running, or waiting on folder trust) at
`~/.local/state/remote-agents/activity/identity/codex.json` (mode `0600`). It writes it when the
service starts, on every activity pass, and before every launch or resume. When that file exists,
a Codex hook names its session from the payload's thread id and folder, in this order (DEC-126):

1. a thread id equal to a session's resumed-from id is that session's, whatever the folder;
2. otherwise, among the sessions working in the payload's folder, the latest one created no later
   than the thread (the thread id is a UUIDv7, so it carries its own creation time);
3. otherwise, when exactly one session works in that folder, that one;
4. otherwise nobody's: the hook writes nothing.

With no roster file, as on a host where the service has never run, the hook falls back to the
variable. A roster file that others can read or write, that is not the owner's, that is a symlink,
that is oversized, that is a pipe, or that does not parse names nobody. Every Codex session then
goes quiet until the next activity pass rewrites the file.

Folder and time are evidence, not proof, so some threads are filed under the wrong session, and
one is filed under none:

- a `codex` you start by hand in a folder where a managed Codex session is live is filed under
  that session;
- with two managed sessions in one folder, a thread the older one opens after the newer one
  started (a `/new`, a reviewer or subagent thread) is filed under the newer one, and one the
  time rule cannot place is filed under neither;
- a subagent thread is filed under its parent's session.

An unexplained Codex "finished" on a session you can see idle usually means one of these. A
`Stop` filed under nobody also leaves that session's turn marker in place, so the session reads
busy until the service sees on screen that the turn is over. The feed also stores nothing for a
session that is not live, for every provider, so an event that reaches an ended session is dropped
rather than shown (DEC-031, DEC-126). If the store cannot be read, the event is stored anyway.

### Removing the hooks

```bash
uv run --locked remote-agents install-agent-hooks --remove
uv run --locked remote-agents install-agent-hooks --provider codex --remove
uv run --locked remote-agents install-agent-hooks --provider opencode --remove
uv run --locked remote-agents install-agent-hooks --provider grok --remove
uv run --locked remote-agents install-agent-hooks --provider pi --remove
uv run --locked remote-agents install-agent-hooks --provider agy --remove
```

Use the first command for Claude (the default provider), the second for Codex, the third for
OpenCode, the fourth for Grok Build, the fifth for Pi, and the last for Antigravity; removal must name the same provider that installed the hooks. Pi's
deletes its one generated file, only when it carries this project's marker, and leaves every other extension. Each of the others deletes only the
groups — for OpenCode, the one `plugin` entry — its installer wrote, and
restores that provider settings file to its pre-install content **byte for byte** — the file's own
indentation, separators and trailing newline are recovered from its original bytes rather than
re-picked by a JSON writer, and the install refuses outright when it cannot promise that. A group
you have hand-edited to run this command beside one of your own is left alone, because failing to
remove a hook is recoverable and deleting somebody else's is not. OpenCode's removal applies that
same rule to a second artifact: it deletes the generated `.mjs` file only when the file begins with
this project's own generated-file marker, so anything else standing at that path — a file you wrote,
or one another tool put there — is left where it is. On a host that was never installed
to, `--remove` reports `no agent hooks in <path>` or `no settings file at <path>` and exits 0.

### When notifications stop arriving and nothing complains

**Start with the hooks.** `remote-agents doctor --json` reports `hooks`, one line for each agent:

| Line | Meaning | What to do |
|---|---|---|
| `installed` | This release's hooks are in the agent's settings. | Nothing. |
| `missing` | None of ours are there, or OpenCode's settings no longer name our plugin, so the agent reports no activity. | Run the command the line names. |
| `stale` | Ours are there, but another release or another install wrote them. | Run the command the line names. |
| `changed by hand` | Our command runs from an entry somebody has edited or wrapped. | Take that entry out first: the installer leaves it alone, so running the command alone would add a second and report each event twice. |
| `unreadable` | The file is broken, is a link where ours must not be one, or is somebody else's file under our name. | Run the command: it says why and changes nothing. |
| `installed, waiting for you` | Codex has new or changed hooks, ours or a plugin's, and runs none of those until you trust them. A new session opens on that question. | Open a Codex session and answer *Hooks need review*. |

Codex is asked through its running daemon. With no daemon the line says that the review could not be
read. `grok_hook` and `opencode_plugin` stay as they were.

The failure mode to know about is a symlink standing anywhere on the spool path. The hook opens its
directory through a check that refuses to write *through* a link, and it cannot say so: it is
running inside the agent's process, where raising would disrupt the session the owner is working
in. So it returns 0, writes nothing, and does that on every event for as long as the link is there.
The service is the half that can complain, and does — `serve` calls `ensure_directories`, which
raises `production paths cannot traverse symlinks` and refuses to start. If notifications have gone
quiet with a healthy service, check the path itself before anything else:

```bash
namei -l ~/.local/state/remote-agents/activity
ls -A ~/.local/state/remote-agents/activity | wc -l
```

Every component must be a real directory, and the leaf `drwx------`. A spool that stays empty while
managed Claude sessions finish work is this fault; a spool that grows without shrinking is the
opposite one, and points at the service rather than at the hook — check
`journalctl --user -u remote-agents.service` for the three lines the activity pass can log —
`draining the activity spool failed`, `the approval watch failed`, and
`delivering activity notifications failed`. Each source is guarded separately on purpose, so
which one appears tells you which half failed. (This said `activity watch pass failed` until
2026-08-30, a string that has never appeared in the source — an operator following it found
nothing and concluded the pass was healthy.)

The other way notifications go missing is a restart. Whenever Telegram is unreachable, refusing
sends, or simply behind — a burst of more than ten messages in one pass is throttled and the
remainder queued, which is ordinary and clears itself within seconds — the undelivered ones are
held **in memory only**, and a pass that delivered nothing while holding some says so: `holding N
undelivered notification(s) in memory; a restart now loses them`. It used to fire on *any*
non-empty queue, which meant it also fired on the ordinary throttled pass just described — in
simulation, on eight of forty passes with Telegram working perfectly — so the line an operator
was meant to spot an outage by was one they learned to scroll past. It now names the case worth
looking at: nothing got through, and a restart right now would drop those N. It still reports the
queue rather than the cause, so it does not by itself mean Telegram is failing. The queue itself holds at most 200, matching what one drain may
hand over; past that, eviction falls on the session holding the most of the queue rather than on
whatever arrived first, so a chatty session can no longer push out a quiet session's only report.
There is nothing behind that queue, and that
is DEC-026 rather than an omission: a durable queue was weighed against a schema migration and a
second spool to drain and bound forever, and declined, because the session itself is the
authoritative record of what an agent did. What a restart during an outage costs the owner is
being told, not the fact. So if that warning is in the journal and you must restart anyway, read
the sessions afterwards rather than waiting on the notifications — they are not coming.

### What each notification means

A message about what an agent reported names the session by its agent's mark, number and project, and
carries a `↗ Open #n` button that renders that session's detail into the live view. A message that
asks something has the answers above it. There is no other button: a notification is not a screen, so
it may not carry navigation. It is sent apart
from the live view, so navigating the live view (Back, a bar destination, a session detail)
leaves it alone — the anchor's pruning does not own it.

The service's other messages have the same shape, a bold line and what it is about: a scheduled run
starting or failing to start (**Scheduled sessions**), a rollover that failed (**Session rollover**),
and a provider resetting its limits early (described at the end of this section, DEC-097). One that is
about a single session still there has its `↗ Open #n` button.

A session gets one message per delivery pass rather than one message per observation, so several
things it has to report in one pass ride together instead of arriving as separate messages that
each push the live view down again. A lone observation keeps the old shape: the sentence, then
the agent's text on its own line. Two or more take `• ` bullets, newest first, each folding the
agent's text onto the same line after an em-dash; the message holds at most five lines, and
anything past that is summarized in a trailing `and N earlier.` line rather than growing the
message without bound. Two observations of the same kind carrying the same text collapse to one
line bearing the later timestamp; the same kind with different text is not the same report, so
both survive. An observation the message could not fit is not lost — it stays queued, and on the
next pass it claims a line ahead of what the message is already showing, because there is no
second message for it to go out in.

**A session owns one message, and later news replaces it.** The first observation sends that
message; each later report sends a new one carrying the story so far and deletes the one it
supersedes. Three turns half an hour apart used to leave three messages in the chat, each
pushing the menu further up; they now leave one, and it is the newest thing in the chat rather
than buried where the first report landed. The `↗ Open #n` button moves onto the
replacement, so it keeps working across the swap.

Sent-then-deleted rather than edited in place, deliberately: an edit is silent and stays where
it was, so an updated message you are never told about is most of the value gone. The cost is
that every update notifies, and what keeps that from buzzing ninety-six times overnight is
**what was said**, not a clock: a kind the standing message already carries is amended into it
**silently**, and only something the owner has not been alerted to arrives. Two kinds carry a
second fact the kind does not. A `needs_answer` whose text matches none of the standing ones
is a *different* question, and the owner cannot answer what they were never shown, so it
arrives (DEC-048). A `limit_reached` on a window the standing message does not already name
arrives too: a 5-hour stop and then a weekly one are two different waits (DEC-034, narrowed).

The message is replaced from scratch — starting over from the next report rather than
continuing the story — only once the old one has left the chat, which is what pressing
`↗ Open #n` does. You have read those lines and acted on them; the next message is about
what has happened since.

**Which message a session owns is durable, so a restart does not start a second one.** It is a
row in `standing_notifications` keyed on the chat and the session, written when the message is
sent and rewritten whenever it is amended or replaced. Before it existed that record was
process memory: the service restarted at 21:23 on 2026-08-20, the session it had already
notified about reported again at 21:35, and the notifier — having forgotten which message was
its — sent a second one. The live view could not tidy up after it either, because the screen it
re-sends is also process memory, so the restart left one notification above the menu and one
below it for a single session. Both halves are visible in the journal as a `Started` line
between two observations for the same session; only the first half is fixed here, and the menu
staying put after a restart until you next press something is unchanged.

**Stopping a session retires its board alerts.** A stop in Telegram triggers activity cleanup
immediately. The ordinary polling pass also finds sessions stopped from the console or during
downtime. It checks the session record before touching a notice. The console Feed retains the
activity history.

The bot records superseded menu and alert IDs in its UI database and retries temporary
Telegram failures after a delay. If Telegram refuses deletion, the bot tries to clear the
old keyboard or mark an alert as obsolete. If Telegram refuses both operations, an old
message may remain visible. Its obsolete buttons cannot perform the old action. The journal
records the affected chat and message ID. Telegram provides no general private-chat history
lookup for a bot. A message whose ID was lost before this upgrade, or in a crash between
Telegram accepting a send and the bot saving its ID, may need manual removal.

Two things follow from Telegram ordering a chat purely by send time, and both were added after
the first real run showed what their absence feels like. **Pressing `↗ Open #n` deletes that
notification**: it has been acted on, and left in place it becomes one of a growing pile of
alerts already dealt with, each still offering the button just pressed. And **every pass that
sends a new notification moves the live view to the bottom of the chat**, re-sending it below
whatever arrived, because a new notification always lands *below* the menu and editing the anchor
in place cannot move it back. Without that, the menu drifts upward until reaching it means
scrolling past the notifications. A replacement counts here exactly like a first notification —
it is a new message and it lands below the menu — so any pass that delivers moves the menu. The
move re-binds the
screen's callback tokens to the new message, so no button on it dies; if the move fails, the
notifications are still delivered and the menu simply stays where it was.

| Kind | Headline the owner sees | Source | Reported or inferred |
|---|---|---|---|
| `completed` | ✅ **Finished its work** | Claude's `Stop` hook; Pi's `agent_settled` with the outcome `finished`; Antigravity's `Stop`, without last words | reported |
| `paused` | ⏸️ **Paused: background work still running**, with the counts where the agent gives them: "Paused: 2 shells and 1 helper agent still running". It never rings | a turn that ended while the agent's own work still runs: Claude's `Stop` with entries in `background_tasks`; Grok's `Stop` with entries in `backgroundTasks`; OpenCode 2's `session.execution.succeeded` while its plugin knows of a running job; Codex's turn end while its server says that a command or a helper runs; Antigravity's `Stop` with `fullyIdle: false`, without counts (since 7.2.0). Time never turns it into `completed` | reported |
| `limit_reached` | ⛽ **Hit a usage limit** | Claude's `StopFailure` hook, `error: rate_limit` | reported |
| `output_limit` | 📏 **Hit its output ceiling** | Claude's `StopFailure` hook, `error: max_output_tokens` | reported |
| `needs_answer` | ❓ **Waiting for an answer** | Claude's `PermissionRequest` hook (since 2026-09-19); `Notification` with `notification_type: agent_needs_input`; OpenCode 2's `permission.asked`/`form.created`; Grok's `Notification` with `notification_type: permission_prompt` (since 0.91.0), without the command, and only when its pane may show a question: Grok also sends it for a helper agent's request that it approved itself (DEC-213). While a helper's card that was told still stands, more of them ring no second time (DEC-231) | reported |
| `needs_answer` | the same | Antigravity's title `needs you`, with its hook's words when its screen shows that very question (DEC-194) | inferred |
| `interrupted` | ⏹️ **Interrupted** | OpenCode 2's `session.execution.interrupted` (2026-12-16); Grok's `StopCancelled` (since 0.91.0), also after "No, reject"; Pi's `agent_settled` with the outcome `interrupted`; Antigravity's `Stop` after an error, or any other end but a finished one; it sends nothing for a cancelled turn. Of a session that is `paused`, also a turn that failed: Claude's and Grok's `StopFailure`, OpenCode 2's `session.execution.failed` (since 7.2.0) | reported |
| `model_changed` | 🔀 **Changed its model** (never sent: it is a line in the console's Feed) | OpenCode 2's `session.model.selected` (2026-12-26) | reported |

OpenCode reports its own kinds through the generated plugin: `completed` on OpenCode 2 carries
bounded final words from `session.text.ended`, `needs_answer` carries the permission command or
the form question, and `interrupted` is its own non-completion kind (nothing queued is typed
into it). OpenCode 1's completion is wordless permanently because `session.idle` carries only
its session id. Neither OpenCode generation reports `limit_reached` or `output_limit`, and
OpenCode 2's `session.execution.failed` ends its turn marker without producing a notice, but for
a paused session, which it says was interrupted (since 7.2.0). Retries are not failures.

What each agent reports at such an end, and what wakes it, was measured on 2026-12-31:
[Claude](acceptance-paused-turns-claude.md), [OpenCode](acceptance-paused-turns-opencode.md), and
[Codex, Grok, Pi and Antigravity](acceptance-paused-turns-others.md). A session left on a dev server says
"paused" until its next turn ends with nothing running (DEC-230).

#### What a session is doing now

While a turn runs, the session's page says what the agent does, on the bot and in the console (DEC-232,
since 7.3.0): ``Now: running `make test` (12 s)``, `Now: editing service.py (3 s)`, `Now: using Grep (1 s)`
or `Now: a helper agent (2 m)`. It is no notice and never rings. The page is drawn again when you open or
refresh it, not by itself.

| Agent | Where it comes from | What is read |
|---|---|---|
| Claude | six hooks of its own | the tool's name, and a command or a file's name ([measured](acceptance-claude-live-steps.md)) |
| Codex | its daemon | the command or the changed files' names, whether it waits for a helper agent, and how many steps of its plan are done; another tool, such as an MCP server's, has no line (BL-253) ([measured](acceptance-codex-live-items.md)) |
| OpenCode | our plugin | the tool's name, and a command or a file's name ([measured](acceptance-opencode-live-steps.md)) |
| Pi | our extension | the tool's name, and a command or a file's name ([measured](acceptance-pi-live-steps.md)) |
| Antigravity | its `PreToolUse` hook | the tool's name, and a command or a file's name |
| Grok | nothing | no line (BL-251) |

Codex also has `Plan: 3 of 7 steps done`, but only where its `config.toml` says `enabled = true` under
`[tools.update_plan]`: without that Codex offers its model no plan.

The step stands in `activity/steps/<session id>` in the state folder, mode 0600 in a folder of mode 0700. It
is one line of at most 160 characters, and it is replaced at each step and removed when the turn ends. It is
in no log, no Feed line and not in the store. On the bot it is sent to Telegram with the page, as the command
of a question is. A command may hold a password: then the page shows it too.

No line while an agent works means that its hooks are old (`doctor` says `stale`), that the session started
before they were renewed, or that it runs no tool just then. On Codex it can also be a tool that is neither a
command nor a file change.

#### What a session used

The session's page says what the session used so far, on the bot and in the console (DEC-233, since 7.4.0):
`Used: 412k in, 38k out · $1.84`. *In* is what the model read for the first time, without what came from its
cache. *Out* is all it wrote. Helper agents are counted in.

| Agent | Tokens | Cost |
|---|---|---|
| Claude | from its transcript | with `~`: Claude's own estimate, which on a subscription nobody is billed |
| Codex | from its session file | none: Codex states none |
| OpenCode | from its database | its own figure |
| Pi | from our extension | its own figure |
| Grok, Antigravity | no line: they state neither | |

The line is there once it is known which conversation the session holds. Claude's hooks say so at the first
prompt, so without them a Claude session that was not resumed has no such line. A Codex pane is asked soon
after its start, and a session that could not bind its thread has none either.

Where each figure comes from was measured: [acceptance-session-spend](acceptance-session-spend.md).

#### When a Claude session was last active

`Active 4 s ago` on the page of a busy or paused Claude session says that Claude told the service something
four seconds ago (DEC-235, since 7.5.0). It is off until you set a port. To switch it on:

1. Put this into `~/.config/remote-agents/config.toml`. Any free port from 1024 to 65535 will do.

   ```toml
   [telemetry]
   port = 4318
   ```
2. Restart the service, and re-enter the console.
3. Close and relaunch each Claude session that should have the line. A running one keeps what it was
   started with.

`remote-agents doctor` says under `telemetry` whether the service listens, and names a port that another
program holds. In that case the service runs on without it, and sessions launch as if no port was set. To
switch it off, remove the table and restart. Versions below 7.5.0 refuse a config file that has it.

The service listens on 127.0.0.1 only, and hears only sessions that it or the console launched, each by a
token of its own. It keeps the last event's name and time, the tool's name, and the sums of tokens and cost,
in `activity/telemetry/<session id>` in the state folder, mode 0600. That file goes with the session.
Prompts, answers, commands and file names are not asked for and not kept. Any program that runs as you can
read a session's token, and could make that session's last-active, step and spend lines wrong. It can do
nothing else with it.

**Do not set a port where people you do not trust have an account on this computer.** A running session
keeps sending to the port it was started with. While the service is stopped or restarts, a program of
another user can take that port. It would get the session's token and Claude's raw events, and for a
signed-in account Anthropic says these carry the e-mail address and the account's ids. Another user can also
keep the service's connections busy, and then events are lost.

An old time is no proof of a stuck session: a long command or a long answer sends nothing until it ends.
After ten minutes without an event the line goes. With the export on, the `Used:` line takes the export's
figures, unless they are lower than the transcript's.

If you already send Claude's events to a collector of your own, the service sets nothing and you keep yours.

What Claude exports, and what it costs a turn, was measured:
[acceptance-claude-telemetry](acceptance-claude-telemetry.md). So were Claude's own background sessions
(`claude --bg`), which this project does not use:
[acceptance-claude-background-sessions](acceptance-claude-background-sessions.md).

#### An agent's last answer

On the bot, `⋯ More` → **Last answer** sends what the agent last answered (DEC-234, since 7.4.0). Codex and
OpenCode are asked for it ([measured](acceptance-last-answer.md)). For Claude, Grok, Pi and Antigravity you get
the pane's screen, and the message says so. A long answer is cut to 500 lines or 128 KiB, and its end is
kept. The text is read at your press and kept in no file, log or Feed line on this computer. It does go to
Telegram, as a screen sent by Inspect does.

It is the last *finished* answer. While a new turn runs, or after one that failed or was interrupted, it is
the answer of the turn before.

"The agent could not be reached" means that Codex's daemon or the session's OpenCode server did not answer
within five seconds, or refused, as an old version may. "It is not certain which conversation this session
shows" means that the pane has left the conversation the session was proven to hold, as after `/new`, or that
none is proven yet. Inspect shows the screen in both cases.

#### Codex questions told by the pane's title

A Codex question that only the pane's title shows is told too when it comes right after one that the
daemon told. After a daemon-told question the service looks again within ten seconds, until it has seen
the title settle.

The four sentences this table used to quote ("The agent has finished its work.") were replaced
by these headlines on 2026-09-02; the table kept the old wording until 2026-09-06, which is
the drift a runbook is least able to afford — it is read when something is wrong.

The five that are sent are the agent reporting on itself, and each may carry at most one bounded, escaped
line of what it last said. **Since 2026-09-06 that line is drawn collapsed**, inside a
`<blockquote expandable>` the owner opens with a tap, so it is one gesture away rather than on
screen — the headline and the session's identity are what a glance gives them. A notification
with nothing to quote carries no quotation at all. Everything else those hook fields can carry — every other value of
`error`, every other `notification_type` — is dropped rather than mapped to the nearest neighbour:
reporting the wrong reason an agent stopped is worse than reporting nothing.

Codex is the exception to the table's Claude-hook source wording: `Stop` is reported, while a
supported Codex `PermissionRequest` is reported only when the provider actually emits it, which
codex-cli 0.154.0 was measured doing for every escalation (above). For an approval the hook does
not reach — an older build — the managed pane's title marker, `Action Required | <project>` behind a
bracket Codex animates between two frames, is observed through tmux metadata only and becomes one
inferred `needs_answer` on the transition into that state. It is matched from the start of the
title with either frame admitted, so a title that merely contains the marker does not match
(DEC-063). The title is never retained, and it must
clear before another such notification can be sent. If tmux title metadata is temporarily
unavailable, the marker is cleared rather than left standing — nothing is emitted while it cannot
be read, and the next readable active title re-arms one generic inferred notice rather than risking
a new local approval being missed. It may therefore repeat an otherwise unchanged prompt after a
title-read outage, without revealing what approval is needed.

**Codex's daemon tells both too, since 0.112.0** (DEC-222). The service listens to each managed Codex
session that runs on Codex's shared daemon, and answers nothing there. So a finished turn and a question
are told though Codex has not been allowed to run our hooks yet (*Hooks need review*), and a request for
wider permissions or a question of Codex's own says which of the two it is. A notice that only the
daemon told carries none of Codex's words. Whatever told it, it arrives once. The hooks and the title
go on as before, and are all there is while the daemon does not answer, for a session started with flags
of its own, and until the pane has shown which conversation it runs. `remote-agents doctor` says how it
stands on this computer, in its `turns_and_waits` line for Codex:

- *heard from its daemon, beside its hooks and its pane's title*;
- *by its hooks and its pane's title: no daemon that runs tells of them*: no daemon runs, or this
  version of Codex no longer has the method.

OpenAI does not promise this to a second program. After a Codex update, check it without spending quota:
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_codex_thread_watch.py`
What was measured is in [acceptance-codex-thread-watch](acceptance-codex-thread-watch.md). There is no
switch for it: a version below 0.112.0 does not listen.

An interruption is not a completion: nothing queued for the session is typed into it, because
only a `completed` releases a waiting message, and it carries no closing sentence of its own.

**A notification has to be worth acting on, and two kinds that once appeared here were not.** The
bar is no longer only "does this say why the agent stopped" but "is there anything for the owner
to do about it", and both are now checked at the mapping, so a record that fails the second is
drained, deleted and dropped exactly like one that fails the first:

- **`ended`**, from `SessionEnd`. It fired whenever a session ended, including one the owner had
  just ended themselves — the graceful stop types `/exit` into the pane, so pressing Stop in
  Telegram reliably produced a message reporting that press back. Every `reason` mapped to the
  same sentence, so it could not even distinguish the owner's exit from any other.
- **the inferred `needs_answer`**, from `notification_type: idle_prompt`. A sixty-second timer
  upstream, with recorded false positives and false negatives. When it was wrong it interrupted
  the owner for nothing; when it was right, `permission_prompt` or `agent_needs_input` had usually
  said so already, and said it as a fact rather than a guess.

The hook still fires for both, and `install-agent-hooks` still registers `SessionEnd` — the
records are still written and still drained off disk. What changed is that nothing is built from
them, which is deliberate: a kind that is never produced cannot then be rendered, rate-limited, or
delivered by mistake somewhere downstream.

`limit_reached` and `output_limit` are separate because the next move differs: a rate limit is
waited out or paid around and the work is untouched, while a reply that hit its output ceiling is
simply continued from. They were one kind under the `limit_reached` sentence until this was
corrected, which named the alarming one for the routine event.

The field names above are the ones the installed agent actually sets — `StopFailure` carries
`error`, `SessionEnd` carries `reason`, `Notification` carries `notification_type`. Two of the
three were wrong in the shipped code (`error_type` and `end_reason`), which made `limit_reached`
unreachable: a managed session stopping on a rate limit spooled a record whose reason was null and
the drain dropped it, silently. `tests/live/test_agent_activity_hooks.py` now reads the installed
bundle rather than a fixture, so the same drift fails a test instead of losing notifications.

**Notifications are only sent about a session that is still live** — `starting`, `running`, or
`untrusted`. The last is the clearest case rather than the marginal one: a message about a
session waiting on its folder-trust dialog is not the owner's own action reported back to them,
it is the only way they learn a launch they started is standing still.
A record that has reached `stop_requested`, `preserved`, `failed`, `ended` or `orphaned` is one
the owner has already dealt with, so an agent's report about it tells them their own action back.
That check is made when the message is *sent*, not when the record was drained, which is the case
that matters: an activity can wait in the retry queue across passes while Telegram is refusing
sends, and the owner can press Stop while it waits. Declining to speak is logged as
`not notifying about a session that is no longer running`, separately from the rarer
`dropping an activity this service will not speak about`, which means a session this service can
no longer identify at all.

An **inferred** observation appends one further sentence, "This is a guess, not something it
reported." Two signals are inferred: a title that says a question waits, when nothing says which (Codex's
`Action Required` described above, and Antigravity's `needs you`), and
a limit stop read off the pane rather than reported by a hook (DEC-107). Nothing said either, so
each is worth telling the owner and not worth telling them as a fact. The terminal feed marks the
same rows with `~` beside the kind glyph, explained first in the feed's title as "~ guessed"; it is a character rather than a colour, so it survives `NO_COLOR` (DEC-010). The hedge is appended on the
observation's *confidence* rather than on its kind, which is why it has now outlived two of its own
subjects: an upstream idle timer this service no longer maps, and the pane-digest report retired
on 2026-08-30. A future inferred signal is hedged by that rule rather than by whoever writes its
wording.

**The pane-digest watch was retired on 2026-08-30.** It reported that a managed pane's
captured output had gone unchanged across a configured number of polls, and it was the only
signal `opencode` and `cursor-agent` ever had. It went because it failed the "is there anything to do about it" bar in
the same way `ended` did: a pane holding still belongs equally to an agent that has finished, an
agent that is thinking, and an agent nobody has typed at since Tuesday, and the message could not
tell them apart. Its config knob, `activity_quiet_polls`, is retired with it and is described
under the upgrade note above.

`activity_poll_seconds` lives under `[limits]` in `~/.config/remote-agents/config.toml`. The
shipped sample sets it to `30` (bounded 5–600), which is how often the service reads the title of
each running Codex pane and drains the hook spool.

Separately, and not configurable, repetition is suppressed by **what was said** rather than by
a clock — a `Stop` hook fires per turn rather than per task, so an agent working through a long
instruction reports "finished" repeatedly and each report is true. A kind the session's standing
message already carries has been put in front of the owner, so a fresher copy of it is amended
into that message **silently**; a kind the message does not carry has been told to nobody and
earns a message that arrives. The first alert of a kind is therefore as prompt as it ever was,
and what is taken away is the second and later copies of it.

`needs_answer` is the first exception, and it is the reason a timed window could go. A second
question is not the first one asked again — it is the agent blocked on something else — so a
`needs_answer` whose **text** matches none of the standing ones counts as unheard and arrives.
Since 2026-09-19 that text is the real command or question (see the approval section above),
which is what makes the comparison meaningful: before it, every Codex ask carried identical
words, so a genuinely different second question was indistinguishable from the first and the
owner was never shown it.

`limit_reached` is the second exception, since 2026-10-09. A stop whose window is named — `5h`,
`week` — arrives when the standing message names at least one window and not that one, because
the second wait is a different length. A stop with no window never alerts on that account, and
neither does any stop while the message names no window, as one written before windows were
recorded does. The message carries one limit line, its newest, so the comparison is always one
window against one. The
accepted cost: a session stopped `5h`, then `week`, then `5h` again arrives each time.

An identical re-render is not sent at all — it would say exactly what the message already says.

**There is no timed suppression window, and there has not been since 2026-08-23 (DEC-048).**
An earlier revision of this page described one that doubled from 2 minutes to 64. It was
removed because it suppressed *content*, not merely interruptions: a gated observation was
neither sent nor held, and the drain had already deleted the record, so a genuinely new
question arriving behind a repeating one was destroyed rather than delayed. Nothing at any
later pass told the owner that the question they were reading had been superseded.

Two paragraphs that stood here — about when a repeat advanced the backoff, and about the
doubling being fixed "in this release" — went with it on 2026-09-19. They described the
mechanism's internals in the present tense directly beneath the sentence saying it no longer
exists, which is the clearest possible demonstration of why prose needs the same sweep code
gets.

One further bound sits above all of that, and it is the only one about the chat rather than about
a session's news: **at most ten messages are sent per poll.** The per-session limit cannot
provide this, because twenty sessions stopping at once are twenty separate keys and none of them
suppresses another — past Telegram's per-chat rate, at which point its refusals would come back as
a growing backlog. Nothing is dropped: the remainder stays queued and the next poll takes it, so a
burst arrives spread over a minute or two instead of being refused.

**Two of those messages are not about a live session.** One is a scheduled
run that did not start (**Scheduled sessions**, DEC-114). The other: when a provider clears a plan's
usage windows ahead of the instant it had itself recorded for them, the owner gets one Telegram
message for that provider — `Limits reset early`, then `Claude · 5h 91% → 2%, wk 64% → 0%` —
naming every window that moved and what it moved from. DEC-097 admits it as the
account-level exception to the rule that a notification is about a live session, and admits it on
that rule's own test: a wiped meter changes what the owner can do in the next hour. A rollover
that arrives on the schedule the provider published is silent, a window merely filling up is
silent — it is not a threshold alarm — and two readings carrying different source stamps are
never compared at all, because a `status line` figure held against a `usage API` one is two
instruments differing rather than an event (DEC-087, DEC-061). It reaches the bot only: the local
feed reads `agent_activity`, which is the record of what agents did to their sessions, and an
account's meters are not a session's news.

It is driven by a fourth periodic pass beside reconcile, activity and trust: **each provider's
limits are read every 300 seconds**, one call per tick to the same
argumentless `Backend.limits` both surfaces already use, which answers for every provider at
once. Unlike `activity_poll_seconds` that period is not
configurable and there is no config key to add — nobody has asked to tune it, and it is paired
with the five-minute grace the rule applies at a window's own deadline, which is what keeps a
wipe that beat its schedule by a minute — or a provider's clock disagreeing with ours — from
reading as news. An ordinary rollover is silent for a simpler reason: by the time the drop is
visible its published instant has already passed. Each pass
compares a provider's reading against the one before it and then
replaces it; the first reading after a start is a baseline and reports nothing.

Two costs were accepted for that shape, and both are worth knowing before you go looking for a
message that never came. **An early reset around a service restart is missed**, because the
baseline is held in memory and does not survive the process — persisting it was offered to the
owner and declined, as a migration and a store port to cover a gap of minutes. Missed, never
invented, and that direction is the whole design: a false "your limits were reset" is the one an
owner would act on, so every guard in the rule fails towards silence. **And with the Claude
limits source set to `status line` — `claude_limits_source = "status-line"`, the default, reading
the status-line hop's recording — an early Claude reset is noticed only when the next Claude
session reports**, because that is when the figure moves at all. The watcher never reaches for
the usage API on its own, so DEC-087's opt-in remains the only thing that decides what is read.
Codex has no equivalent gap: its figures are asked of `codex app-server` on each pass, so they
move whether or not a Codex session has run.

**A drop counts only if the window was replaced** (0.66.0). The new reading's reset instant
must be more than the five-minute grace later than the old one, or unstated. A wipe starts a new
window, and a new window ends later. A drop that keeps the old instant is a stale copy of the
same window. Codex writes one into a session's first `token_count` after a start or resume, then
corrects it seconds later (`5h 66% → 17% → 66%`). The rollout-file fallback and the status-line
hop can both read such a copy, and before 0.66.0 either could report it as an early reset.
Two readings of a provider account are compared only if the same key answered both. A new key
may belong to another account, whose lower figure is no reset.
Every detection now writes a journal line, `early limits reset detected for <provider> (source
…): <window> <from>% -> <to>% (was to reset <instant>)`, so a message can be checked afterwards.

**How long the message stays is a Settings choice**, *Early limits reset notice*, on either
surface: `off`, `for 1 hour` (the default) or `for 6 hours`. It is `limits.early_reset_notice`
in `config.toml` (`"off"`, `"1h"`, `"6h"`). With it off the watch still runs and journals what
it finds, and sends nothing. A sent message deletes itself after the chosen time, and a newer
early reset for the same provider replaces it. Like the rollover message, its id survives a
restart.

## Local terminal visual baselines

Every position the terminal wizard can be in has a committed SVG baseline under
`tests/unit/adapters/tui/snapshots/`, captured through Textual's own `App.export_screenshot()`
and compared byte-for-byte by `tests/unit/adapters/tui/test_tui_snapshots.py`. The rest of that
directory asserts behaviour — that a key issues a command, that a rendered row decodes to an
action — so the baselines are the only thing asserting what the owner actually *sees*. A change
that drops a state explanation, reorders a confirm so the destructive row rests under the cursor,
or renders into a pane nobody displays passes every other test in the suite and fails here.

When a change to the surface is meant to alter what is on screen, regenerate it and then
**review the SVG diff** before committing:

```bash
REMOTE_AGENTS_SNAPSHOT_UPDATE=1 uv run --locked pytest tests/unit/adapters/tui/test_tui_snapshots.py -q
git diff -- tests/unit/adapters/tui/snapshots/
```

Read the diff rather than accepting it. An unreviewed regeneration turns the baselines from a net
into a rubber stamp, and it is most tempting precisely when a change was *expected* to move
them — which is when a second, unintended change rides along unnoticed. To read one as rendered
text rather than as markup, strip the SVG's text nodes:

```bash
python3 -c "import re,html,sys;print(html.unescape(''.join(re.findall(r'<text[^>]*>(.*?)</text>',open(sys.argv[1]).read(),re.S))))" \
  tests/unit/adapters/tui/snapshots/SESSION_DETAIL.svg
```

A missing baseline fails rather than being written silently, so a newly added position must be
generated deliberately and looked at once. Five things are pinned to keep the captures
reproducible — three environment dependencies (the terminal size, the theme, and colour via
`NO_COLOR` / `FORCE_COLOR`) and two wall-clock ones (the age column and the input cursor's
blink timer, the two that would flake on a merely busy machine). The count matters when you
are diagnosing a failure: an unpinned theme or colour setting fails *all thirty* baselines at
once, so a mass failure points at the environment rather than at your change. See the test
module's docstring for the full rationale rather than duplicating it
here; it is the copy that sits next to the code and will be updated with it.

## The key row

Both terminal surfaces — `remote-agents tui` and every pane of the console — answer the same
eleven function keys, and on the console they are tmux **root** bindings on this project's own
server, which is what makes them work from inside a displayed agent. Read this before either
checklist below: several steps press a key and accept what happens.

| Key | Action | Borrowed from |
|---|---|---|
| `F1`, `?` | help — the panel that lists every key | htop, mc |
| `F2`, `,` | settings | htop Setup |
| `F3` | toggle console panes | console layout |
| `F4` | waiting sessions | console navigation |
| `F5`, `Ctrl+R` | refresh | browsers, k9s |
| `F6` | fresh session | session lifecycle |
| `F7` | add project | mc Mkdir |
| `F8` | stop and close — issued without asking | mc Delete |
| `F9` | force stop — asks first | htop Kill |
| `F10`, `q` at the resting position, `Ctrl+Q` | quit — inside the console, close the console | htop, mc |
| `F11` | unbound; the terminal's | terminal full-screen |
| `F12` | projects | existing root key |

Around them, `j` `k` `g` `G` move within a list, `q` is Back on a pushed screen, `/` filters,
`:` and `Ctrl+P` open the command palette, and Escape, Enter and the arrows are unchanged.

Four facts that are easy to get wrong when a key appears not to work:

- **The console takes these keys from every pane on its server.** A root binding is not
  scoped to our own panes; it is taken before any pane sees it, and then delivered to the
  console pane that owns the act.
- **An agent that binds `F2` gets it behind the prefix.** OpenCode binds `F2` to
  `model_cycle_recent`, and Grok Build and Antigravity bind `F2` too. At each of these panes, press the tmux prefix
  (usually `Ctrl-b`), then `F2`. Claude Code, Codex and Pi bind no function key.
  Antigravity also binds `F4`, `F6` and `F7`, which the console keeps, and `F5`. The console hands
  `F5` to it, which starts its voice dictation.
- **`F2` is not forwarded to the pane you are in.** It always opens Settings in the projects
  pane and selects that pane. With an agent in the left slot it runs `console projects` first
  (F12's exchange), so the agent goes back to its own window. `,` and the palette in a
  right-hand pane ask the console for the same thing.
  A Settings row marked **Last known** shows its last successful reading. **Could not read**
  means the first read failed. **Unavailable** means the host lacks that control. Refresh
  Settings to read the value again.
- **An agent this project does not curate will lose a function key it binds, and nothing
  reports it.** That is a stated, accepted cost of the row rather than a defect, tracked as
  BL-094.
- The console has one tmux status row for function keys, each written with its name: `F6 fresh`,
  or `F6fresh` at 160 columns and under. **A click on a key there is that key**, dimmed or not; a
  click on `F11`, a gap or the right end does nothing (DEC-211). So a click goes where the press
  would: on `F5 refresh`, with an Antigravity pane focused, it starts Antigravity's voice dictation
  and refreshes nothing, and on `F8 stop` it stops at once. A second click within 0.3 seconds
  is not counted, so a double click is one press. It needs tmux 3.4 or later and `mouse on`. The
  binding, `MouseDown1Status`, is installed with the bar, so a running console gets it on the next
  surface start. The Sessions action line shows commands for the highlighted row. F1 explains how
  the stop keys select a session.
- **Under console hosting `F10` closes the whole console, and only there.** A console surface
  pane is one of four processes arranged into a tmux session, not an app that owns its terminal,
  so "leave the program" means leave remote-agents: `ra-console` is removed and the owner is
  handed back the shell they entered from. Every managed session keeps running, and the next
  `remote-agents` builds fresh panes (DEC-096). The footer draws that entry as `close console`
  rather than `quit`, which is the only thing about the key that differs between hostings — it
  stays bound, `F1` lists it in both, and `Ctrl+Q` and the resting `q` mean whatever it means.
  The teardown runs outside the console as `remote-agents console close`, because a process
  tearing down the session it is sitting in could die half-way through and report nothing.
- **That covers the position you are in most often, and it is how BL-097 was closed.**
  While an agent is *displayed* in the left slot, `F10` is taken by the tmux **root** binding and
  forwarded: the active pane carries no console slot mark and no curated agent reserves `F10`
  (OpenCode and Grok Build reserve `F2`; Antigravity reserves `F2` and `F4` to `F7`), so the forwarding script's third branch
  delivers it **to the sessions pane** — exactly as if you had pressed it there, and that pane's
  quit is the console-aware one. The teardown's first step swaps the displayed agent back into
  its own window, so the agent survives a press made from inside it; if the verify that follows
  still finds an agent in the console's window, the kill is refused and the console stays up.
  Refusing the key in the forwarding script's third branch was BL-097's own proposed fix and was
  **not** taken: the key is given a correct meaning rather than removed from the one position the
  owner is in most often. The cost, stated because it is real: one press closes four panes and
  asks nothing first — a global binding may not raise a modal (DEC-025, DEC-027), so the only
  question ever asked is the existing unsaved-work warning. Nothing is destroyed by it, no store
  is written, and one `remote-agents` restores the surface.

## Local terminal acceptance checklist

`remote-agents tui` launches one curated agent on this host and then hands the terminal to its
tmux pane. It needs no Telegram credentials and no running service, but accept it with the
service active, because the point of the check is that both surfaces work over one store:

```bash
uv run --locked remote-agents tui
```

1. Confirm the surface opens on the project list with the cursor on its first row. Press `/`,
   type to narrow it, press enter to move back into the list, and choose a project with the
   arrows and enter.
1b. Confirm choosing the project opens its sessions: the ones the sessions list has, then New
    session, then the earlier ones of every agent, newest first. Confirm the cursor rests on New session, that
    moving down a long history draws more rows, and that enter on New session opens the agent
    list.
2. Confirm the agent list names each curated profile and the blocking reason beside any that is
   unavailable, and that selecting a blocked one is refused rather than launched.
2b. Open the sessions list (the palette's Sessions entry) and confirm each row carries a context gauge after its age —
    a bar and a percentage for a codex session, and for a claude session the same only if
    `claude_context_window` is declared, otherwise a bare token count. Then confirm `s` on a
    running row acts **on that list**: no detail opens, the other rows stay, the stopped row
    goes, the outcome is announced, and the cursor rests on nothing. Press `f` on another row
    and confirm the modal opens over the list, that Escape returns to the list, and — this is
    the one that regressed once — that the surface still answers keys afterwards.
3. Confirm the agent list is the last thing asked — there is no label step and no review step —
   and that its breadcrumb names the project while its status line says a ready launch hands
   this terminal to the session's pane. Back is highlighted rather than an agent, so confirm a
   stray enter leaves the flow rather than launching, and that one Down reaches the first agent.
4. Choose an agent, and confirm this terminal is replaced by the attach and the pane holds the
   chosen agent — with nothing asked between the choice and the pane. Detach with tmux's own binding — `Ctrl-b d` on a stock tmux, or `d` under whatever
   prefix `~/.tmux.conf` sets on this host, since this project ships no tmux configuration and
   sets no prefix. The session must survive the detach.
5. In Telegram, open Sessions and confirm the session started from the terminal is listed,
   inspectable, and stoppable exactly like one the bot started. Launch one from Telegram and
   confirm it is equally a managed session for the terminal's store; neither surface owns a
   session the other cannot manage.
6. Run `remote-agents tui` from inside a tmux client **that is not the project's own server**
   (any socket other than `-L remote-agents`) and launch. The launch must still happen, but the
   attach must be refused rather than nested, printing the command that reaches the new session.
   Nothing is launched twice. Hosted by a client on the project's own server, the surface
   instead switches that client to the new session and stays alive — that path is exercised by
   the console acceptance steps, not this one.
6b. Open a session's detail from the sessions list, choose Rename, type a name and press enter. Confirm
    the detail comes back naming it and the sessions list agrees, and that an empty entry
    leaves the existing name alone rather than clearing it. This is the capability the local
    surface gained when the launch-time label step was removed; naming happens here now.
6c. Choose a project and then one of its earlier sessions, and confirm it resumes at once with
    the agent its row names — there is no agent to choose and no confirmation step, matching
    Telegram — and that this terminal is handed to the resumed pane. Confirm Resume from the
    palette goes to the project list, and is absent when no conversation service is wired.
7. Press `F7`, confirm the offered areas are the eligible existing directories under the
   configured `dev_root`, enter a rejected name such as `New Thing` and confirm nothing is
   created, then create a valid one and confirm it becomes selectable without leaving the app.
   Escape is Back, `F10` quits — in a **bare** terminal; inside the console the same key closes
   the whole console, so confirm this step outside the console — and `F5` re-reads the screen you are on
   rather than returning to the project list; confirm on the sessions view that it re-lists in place.
   Confirm `F1` opens a panel naming every key of the row above, that Refresh is absent from
   that panel on a screen with nothing to re-read, and that typing a project name greys `F7`
   and withdraws Sessions and Resume from the palette rather than discarding what you typed.

## Console acceptance checklist

The three-pane console, driven by hand at the terminal you actually use. Run it with the
service active, so the second writer is real.

**Size the terminal first.** The agent's pane is about 60% of the width, permanently. At 200
columns that is comfortable; at 100 it is tight. Do this check at the width you normally work
at, because that is the claim being accepted.

```bash
uv run --locked remote-agents
```

1. Confirm one window, four panes: the projects surface on the left, and on the right the
   sessions list, the agent limits under it, and the notifications feed under those. Confirm the left pane rests with the keyboard on
   the projects list and the filter above it, which `/` reaches.
2. Press `Ctrl-b o` (or your own prefix + `o`) and confirm focus moves through all four panes
   and back. The console takes no key for this — if it stops working, your prefix changed, not
   this project's bindings. (The console does take one key behind the prefix — `prefix h`, the
   fold — which step 15 drives.)
3. Launch a session from the projects pane. Confirm the agent appears in the **left** pane and
   that the sessions list and the feed are still on screen beside it.
4. With the agent in front, confirm the sessions pane lists it, and that the session you just
   launched is the row the cursor is on and the row marked `▸` in yellow — starting a session
   moves the cursor to it. Press `d` on its row and confirm the detail opens **in the sessions
   pane** — every stop, inspect, rename and Remote Control affordance is here, and the agent
   stays displayed. Escape back to the list and confirm the **action line** under the list names
   each local shortcut (`a attach i inspect r rename c clean up m remote l rollover`). The hint
   names `d` for Details and `F12` for Projects. On a running row, open Help and confirm
   Clean up is unavailable. Return to the list and press `s`, `f` and `p`. The selection,
   session state and displayed pane should stay put.
5. With Projects on the left, select the second of two sessions. Confirm the yellow `▸`
   follows each arrow press. Open a session on the left, then move the cursor to a different
   row. The background follows the cursor. The bold name and `◀ open` stay with the session
   on the left. Return to Projects before continuing this stop check. End the selected session from Telegram and let the list refresh.
   Check that the marker clears and that F8 asks for a selection. Press an arrow key
   to select a new row.

6. Let the agent finish a turn, or stop one from Telegram, and confirm a line arrives in the feed
   while the agent is still in front. This is the whole point of the layout: news reaches you
   without leaving the agent. Click a notification or press Enter on it to show and focus
   its session on the left. Click the small arrow or press Space to read the details in the
   Feed. A notification for a session that has ended opens its details there.
7. Press `F12`. Confirm the projects surface comes back to the left pane and the agent's pane
   returns to its own window. It is one of the eleven root keys of *The key row* above, and the
   only one that is not simply delivered to a pane — bringing the surface home is an exchange,
   which is the one console operation tmux cannot perform by itself.
8. Attach a second terminal with `tmux -L remote-agents attach-session -t ra-console:` and
   confirm it shows the same four panes rather than building a fifth.
9. **The dangerous one.** With an agent displayed, run
   `tmux -L remote-agents kill-session -t ra-console` and confirm the agent's process is gone
   and its session name is not — this is DEC-040's accepted cost, and it is why step 7 comes
   first in normal use. Then confirm the supported route does not have that cost: display an
   agent again, run `remote-agents console close`, and confirm the console is gone while the
   agent's session and its pane process are both still alive — the teardown sends it home
   before it kills anything (DEC-096). Then run `remote-agents` again and confirm a fresh console comes up, and
   that it names any defunct `ra-<uuid>` still holding an old projects surface so you can kill
   it by hand.
10. Kill one pane's process (`tmux -L remote-agents kill-pane -t <the feed pane>`), run
    `remote-agents` again, and confirm exactly that pane comes back, beside the one it belongs
    to, with the window back in its proportions.
11. Run `remote-agents doctor --json` and confirm `console.panes_splittable` is `true`. It read
    `console.window_linkable` until the console stopped linking windows; if you have scripts
    reading that field, they need the new name.
12. Display session A and highlight session B in Sessions. Press `s`, `f` and `p`
    there and confirm both sessions keep running and A stays displayed. Press `d`
    to open B’s detail and Escape to return. From another pane, press `F9` and
    confirm the prompt names A. Cancel and confirm both sessions still run.
    Press `F12` to bring Projects back, highlight B, then press `F9`. The prompt
    should now name B. Confirm only when B is a disposable test session.

    **Three refusals are deliberate**, and each is a key that visibly does nothing. First, press
    `r` on a sessions-pane row, which takes you to the rename box, and there press `F8`:
    confirm no session is stopped. The two stops are refused wherever the text you are typing
    is a commitment — the rename box and the new-project name step — while the navigating keys
    still work and Escape returns to the text intact. Second, redo the cursor drill of step 5b
    and, with nothing marked, press a session key from the projects pane: confirm it reports
    `No session is selected.` and does nothing. A vanished row leaves no selection as well as
    no cursor, on either sessions position. Third, only a pane the console is currently
    showing may read that selection: a plain `remote-agents tui` started from a shell on this
    server, and the projects surface after step 3's exchange parked it in the agent's own
    window, are both told `Session keys act on the console's own panes.` The question is
    asked at the moment the key is pressed, not once at start-up, which is why an exchange
    changes the answer for a process that never restarted.
13. **The row is the console's, not the server's.** First press `F12` to bring the
    projects surface home: while an agent is *displayed*, DEC-039's attach command names the
    session showing that pane — `ra-console` — so attaching with it would put you on the console
    and the key would fire correctly, reading as a broken guard. With no agent displayed,
    confirm the command the session detail hands you names `ra-<uuid>`, run it from a terminal
    outside the console, and press `F4`. Nothing must happen: the
    sessions pane must not move and no detail must open. Then press `F8` from that same client
    and confirm **nothing is stopped** — this is the one that matters. A tmux key table belongs
    to the *server* and every agent is attached to that server, so without the guard in the
    binding this key reaches the console's sessions pane and stops a row you cannot see,
    unasked (DEC-018). Detach with your prefix then `d`.

14. **From inside a displayed agent, with nothing extra to press.** Display an agent in the left
    pane again as in step 3 and put the keyboard in it. Press `F4`.
    Confirm the sessions pane opens the detail of its marked row and that the agent's own
    pane received no keystroke — its output is unchanged. This is the position the row exists
    for and the reason it is bound at the tmux root rather than behind the prefix: tmux takes
    the key before the agent sees it. The cost is that the console takes these keys from every
    pane on its server, which is what the fourth bullet of *The key row* is about.

    **Then check the one pass-through.** Display an **OpenCode** session, press your tmux prefix
    and then `F2` in it. Confirm the model switch happens *in that pane* and that Settings does
    **not** open: OpenCode declares `F2` (`model_cycle_recent`) on its own descriptor, and the
    prefix binding reads the pane's profile at press time and hands the key over. Then press `F2`
    alone, from that pane and from any other, and confirm Settings opens in the projects pane,
    with focus there.

15. **The fold, and it is three presses rather than one.** With an agent displayed as in step
    3, press `Ctrl-b h` (or `h` under your own prefix). Confirm the sessions, limits and feed
    panes *slide* off the right edge rather than vanishing in one jump, and that the agent now
    has the whole window. Note the width you did this at — the motion is eight steps, so a very
    narrow window has less of a slide to show.

    Then, still folded, launch a second session from Telegram, or trust one from the bot's
    notification. Confirm the column **stays away** while the console displays the new agent.
    This is the case the fold exists for and the one it is easiest to get wrong: the exchange
    that puts an agent in front unzooms the window without saying so, so the console re-applies
    the fold after every exchange it makes.

    Press `Ctrl-b h` again and confirm the column slides back to its usual proportions with the
    sessions list showing the session you just launched as `running`. `Ctrl-b z` — tmux's own
    zoom — is left bound beside the fold and reaches the same place instantly, without the
    slide.

    Two limits, both by design. The fold is a property of the console's *window*, so it does
    not survive step 9's kill: a rebuilt console comes up unfolded.

    And each press is a **separate program** — the key runs `remote-agents console panes`, one
    process per press — so two presses a fraction of a second apart are serialised by the
    console's own lock rather than racing. Press it twice quickly and confirm: nothing is
    abandoned half-way, and the second press does not fold an already-folded column back and
    forth. If it wanted what the first press was already doing, it finds the column there and
    does nothing; if it wanted the opposite, it happens after the first finishes (DEC-008 — a
    repeat is dropped, never a cancel of the one in flight).

    **Also press `Ctrl-b h` from a terminal attached to an *agent* rather than to the
    console** — the session detail hands you that `remote-agents attach ra-<uuid>` command —
    and confirm nothing happens. A tmux key table belongs to the *server*, and every managed
    agent is attached to the same one, so the binding asks which session the pressing client
    is on and does nothing unless it is the console, exactly as the function-key row does
    in step 13.

## Terminal and service on one database

The terminal and the service are separate processes writing one SQLite file — the **domain**
store, `sessions.sqlite3`. A second file beside it, `ui.sqlite3`, holds what the Telegram surface
writes about itself; only `serve` writes it in normal running, so nothing in this section is about it. Which
tables are where, and why, is DEC-090. The terminal refuses
any `database_path` outside the private state directory exactly as `serve` does, so sharing the
store is not a configuration accident; two consequences of it must be understood before a second
surface is used. The structure those processes share — the layers, which of them may depend on
which, and what each surface owns — is in [`docs/architecture.md`](architecture.md); what follows
is the operational half, what sharing one store costs the operator.

One table in the domain store is pruned on a clock: `limit_stop_outcomes`, what became of each
usage-limit stop. Once a day `serve` deletes outcomes decided more than 90 days ago, except a
`nudging` row (the record that keeps "carry on" from being typed twice) and any row of a session
that has not finished (since 0.61.0, BL-111).

Duplicate-command protection is durable and does hold across processes: every launch claims an
idempotency key with a unique insert into the database, so a key one process has claimed is
refused in the other. The per-process `SessionLocks` do not hold across processes. Each
`SessionService` constructs its own, so they serialize concurrent mutations only inside the
process that owns them, and the service's per-session serialization does not extend to the
terminal. On a single-owner host this costs nothing: one person driving one surface at a time
never produces the concurrency those locks exist to arbitrate. What is left unserialized has
widened, though, because the terminal is no longer launch-only: it gracefully stops, cleans up,
force stops, and toggles Remote Control on sessions it never started, and each of those writes
changes an existing record rather than creating a fresh identity. If two people used the bot and
the terminal at the same moment, only SQLite would be arbitrating between them, and a writer that
cannot take the file lock within one second fails rather than waiting,
which surfaces as a reported error rather than a damaged record. Do not hand the bot to a second
person while working in the terminal, and do not drive one session from both surfaces at the same
moment.

Each process also holds its own catalogue and its own profile probe, both taken when it starts. A
project created in the terminal is invisible to a running service until it re-reads — opening
Projects from the keyboard re-reads the catalogue, as does `/projects`,
so no Refresh press is needed for this — and one created from Telegram or the command line is
invisible in a running terminal until it re-reads the catalogue — press `F5` on the project list,
or use Add Project, which re-reads on the way out. `F5` re-reads only
what the screen it is pressed on shows, and the catalogue is what the project list shows; on the
sessions view it re-runs the readiness pass and the session list instead. No screen's Refresh
re-probes the agents: one installed after the terminal started stays reported as unavailable
there until the terminal is restarted, and the
service's profile list is a snapshot of its own start in the same way. When the two surfaces
disagree about which projects or agents exist, neither is wrong; refresh or restart the older
process, and treat `doctor --profiles`, which probes when it is run, as the current answer.

## Console recovery

The console — the `ra-console` tmux session the bare `remote-agents` command enters — is
presentation only: it writes no record, and every failure inside it costs you the display and
nothing else.

**The console turns `mouse on` on its own tmux server**, in `ensure()`, every time a surface
starts — so an existing console picks it up on the next start rather than only a freshly built
one. It is scoped to this project's socket (`tmux -L remote-agents`) and reaches no other tmux
server you run.

*Why it is set at all, since tmux's default was `off` before 3.8:* with `mouse off`, tmux enables
terminal mouse reporting only on behalf of the **active** pane's application. The console's resting
state is an agent displayed in the left slot, and an agent that does not ask for mouse — codex
reports `mouse_any_flag=0` — means tmux never asks the terminal to report mouse at all. Clicking a
surface pane then does nothing whatever, which reads as a broken pane rather than as a setting. All
three surface panes report `mouse_any_flag=1`: they want it and will use it.

*The cost, which is why tmux did not default to it before 3.8:* **native terminal text selection now needs
Shift held**, and the wheel enters tmux copy-mode in panes that do not request mouse. To undo it
for a session — `tmux -L remote-agents set -g mouse off`; it returns on the next surface start,
since `ensure()` is idempotent. Opened as BL-098. Since v0.70.4 the service leaves any mode a pane
is in (copy-mode from the wheel, or view-mode showing a binding's output) before it types into
that pane, so a message, a stop or a rollover can drop you out of a scroll-back. Before that, keys
went to the mode, and a stop's `/exit` hung there and froze the bot until it was killed.

**The borders between Sessions, Limits and Feed do not drag.** A drag there used to leave the
sessions list squeezed until the next terminal resize, because the limits pane fits its own height
and tmux gives the rows it does not need to the feed (BL-199). The border beside the projects pane
still drags, and so do borders in an agent's own session. If that drag crosses one of the others, the
heights move with it and go back when you let go; let go on the status bar, or pull it all the way to
the window's edge, and they wait for the next terminal resize. The two bindings, `MouseDrag1Border` and `MouseDragEnd1Border`,
are installed with the layout hooks, so a running console gets them on the next surface start.

**The console is one window of four panes** — projects left, and on the right sessions, limits,
then feed — and it shows an agent by **exchanging** that agent's pane into the left slot. The
projects surface goes to live in the agent's own window until it is swapped back (DEC-040),
which is why the sessions list and the feed stay on screen while you work in an agent.

**Closing the console has a verb, and it is the one to use:**

```bash
remote-agents console close
remote-agents
```

`console close` is what `F10` runs from inside a pane, and it is three steps in this order: send
a displayed agent home, re-read the arrangement, then kill `ra-console` (DEC-096). The middle
step is there because the first cannot be trusted — the send-home swallows its own failure into
a log line, which is right for a key and wrong for a teardown — so a pane in the console's window
still carrying a session id refuses the kill outright. A refusal is reported in the console's own
status bar and as a non-zero exit, which is what a deploy script reads; a console that was
already gone is not a refusal and exits zero. It runs detached, off any pane, because a teardown
running inside the session it removes could die between the send-home and the kill and finish
neither.

**A bare `tmux -L remote-agents kill-session -t ra-console` while an agent is displayed destroys
the agent's process.** Its pane physically lives in the console's window, so `kill-session` takes
it, and the agent's session name survives without it — nothing looks obviously wrong at a glance.
`remain-on-exit` does not save it: that governs a process exiting, not tmux killing the pane out
from under it. That is exactly the hazard `console close` refuses on your behalf; if you kill by
hand anyway, press `F12` first to bring the projects surface back.

**If a pane's process dies**, the console rebuilds exactly that pane on the next start, and puts
the window back in its proportions afterwards — including its own projects surface, which is
split back in beside the sessions pane. "On the next start" is literal: nothing watches the
panes, so a pane that dies mid-session stays dead until `remote-agents` runs again. An ordinary
start does *not* resize anything, so a layout you adjusted by hand survives until the terminal is
next resized or attached, which puts the proportions back. Letting go of a mouse drag on one of the
console's borders puts the sessions list's height back, and not the width.

**Upgrading an already-running console, which is the surface-side half of every deploy.** A
console is a tmux session, so it outlives the code that built it: after deploying a new version,
`remote-agents` attaches to whatever console is already there rather than replacing it, and its
four panes go on running the code they started on. So the step is **close and re-enter**, and it
replaces the older "respawn the four surface panes by process" (DEC-096):

```bash
remote-agents console close
remote-agents
```

From inside the console, `F10` is the same two seconds of work.

Managed sessions do not live in that session and survive it.

**If the console ends up with two panes claiming the same slot**, it says so in the projects
pane's status line and asks to be restarted — but, like the pane rebuild above, **only at a
start**. A duplicate that appears while the console is already up is silent until
`remote-agents` runs again, which is also when it would be noticed. Nothing removes the extra
automatically: a pane the composer cannot be sure it created is not its to kill, so the fix is
the same close-and-re-enter above. It is reachable because every pane process runs the same
start-time repair and the lock between them is per-process, so two callers reading the same
stale arrangement can each split for the same missing slot.

**A stop steps the console aside first, whichever surface issues it.** Stopping or cleaning up
the session the console is showing kills the agent's pane — and that pane is physically *in* the
console window. Both surfaces now bring the projects list back to the left slot before the kill
lands, so the console never drops to two panes and there is nothing to watch repair itself. The
emptied `ra-<uuid>` disappears on its own, since a window with no panes takes its session too.

The local surface always did this. The bot did not — it is a different process, and DEC-005's
premise was that only one process arranges these panes — so a stop from your phone used to leave
the console a pane short, sessions and feed stretched across the full width, until its next
sessions reload put the surface back up to **ten seconds** later. The bot now holds a composer
of its own for that one operation. It never *builds* a console, and on a host that has never run
`remote-agents` it does nothing at all.

**Both processes take `~/.local/state/remote-agents/console.lock` while they arrange panes.**
That file is the whole reason a second writer is safe: every arrangement here reads the pane
layout and then acts on it a couple of tmux round trips later, so two processes deciding from
one stale reading is not an untidy screen — it puts a live agent's pane into another session's
window, where stopping *that* session destroys it. Nothing is ever written to the file; only the
lock matters. If it cannot be created the surfaces fall back to per-process locking with a
warning, which is the guarantee this had before. If one surface wedges while holding it the
other waits five seconds, says the console is busy, and leaves the panes alone — a stop is never
held up by a display.

**The console still puts itself back together if something goes wrong.** A crash mid-exchange,
a `swap-pane` by hand, or a kill that outruns the step-aside can still leave one of the
console's panes stranded in a stopped session's window. The console moves it back in
(`join-pane`, the one place this project uses it) and restores the window's proportions — on the
next sessions reload, at the next start, or on the way through your next click on a row.

This is repaired rather than reported because a swap could not do it: `swap-pane` trades, and
there is nothing in a stopped session's window worth having, so trading would send a *second*
console pane out to replace the first. Left unrepaired that compounded — with the projects pane
gone, the pane sitting in position 0 is the **sessions list**, and showing an agent exchanged
into *that*, so the console lost a second pane and the agent appeared across the top. Observed
on 2026-08-21; the console now refuses to show a session at all rather than pay for it that way,
and says so in the pane you pressed from.

**What recovery still cannot do.** Two states are reported rather than repaired, because nothing
safe distinguishes them. A console **predating the pane-slot marks** has nothing saying which
slot a stranded pane is, so there is no position to move it back to. And a console that has lost
**more than one** pane this way — possible only on a build without the repair above — cannot be
put back either, because the pane a reclaimed one rejoins beside is itself missing. Both say the
console is a pane short and ask to be restarted, and name any defunct `ra-<uuid>` still holding
an old surface, which you can kill by hand.

Note that *re-attaching* is not restarting: running `remote-agents` while the console already
exists attaches a second client to the running dashboard, and does not re-run that repair.
**Entering always starts at the projects surface** (since 0.61.0, BL-103): before attaching, an
agent shown in the left slot is sent back to its own window, as `console close` does on the way
out. The console is one shared layout, so a second terminal entering moves the agent out of the
left slot for a client already attached too. If the move fails, entry goes ahead regardless.

If the console cannot be prepared at all, the bare command says so and exits non-zero.
`remote-agents doctor` reports whether this host's tmux supports what the console needs, under
`console.panes_splittable`, and two lists read off the running server, both empty when all is
well and both absent when the server could not be read (a timeout, or no `tmux`).
`console.unexpected_sessions` names any session other than `ra-console` or a managed `ra-<uuid>`
holding a console pane: a console renamed by hand, whose F-keys, F2 and prefix `h` go inert.
`console.duplicate_slots` names any console slot marked on more than one pane, which is what
entering after a rename leaves, and the F-key scripts then deliver nothing. Neither moves the
verdict (BL-043). The first field read `console.window_linkable` until the console stopped
linking windows, and the probe behind it round-trips a pane split, a pane id read back from
tmux, and a pane-scoped option, which is what the console actually does. A key that will not
install costs you that key and not the console: the panes are built first, and a failed
`bind-key` is logged rather than fatal. Each entry then unbinds every key tagged
`remote-agents:` that this release no longer installs, and logs `unbound the retired console
key` for each (BL-096). Verify with `tmux -L remote-agents list-keys -N -T root`: every console
key is listed with its note, and a key you bound yourself is not listed. `remote-agents tui`
still runs the combined dashboard directly in the current terminal, where opening a session
falls back to the exec-attach handoff.

**Recovery reports reach you on screen, not in a log.** What the start-time repair moved is
announced in the projects pane; what it could not put right stands in that pane's status line
until it is dealt with, because nothing in the process is going to fix it. Both used to go to a
logger with no configuration and to a stderr line the terminal erased microseconds later.

**Attaching to a session while it is displayed.** The copyable attach command follows the pane,
so it names the console while that agent is shown there (DEC-039). A session target you type
yourself does not: `attach-session -t ra-<uuid>` is a *window* target, and while that agent is
displayed its window holds the projects surface instead.

## Local recovery without Telegram

When the service is down, its credential has been revoked, or Telegram is unreachable, every
post-launch action still exists on this host. `remote-agents tui` reads the same private
configuration and the same session database as `serve`, and it is the one of the two that does
not require the Telegram environment file, so it starts where `serve` would refuse to:

```bash
uv run --locked remote-agents tui
```

1. Check the `Limits` pane before anything else: it shows one row per account — Claude, Codex, OpenCode, Antigravity, Ollama Cloud,
   OpenCode Go, Grok and OpenRouter; Pi publishes none and has no row — with the
   window columns aligned by kind. Claude's and Codex's are always there. The others are off by default, and
   an account that is off has no row: switch it on in Settings, under Usage limits. OpenCode's row then reads `OpenCode limits:
   withheld, see Settings` while no measured sample qualifies its account shape. Enter on
   such a row lists the switch's other values. Each row shows its gauges or says which silence it is, `no reading yet`,
   `unavailable` or `unreadable`. Codex's figure is asked of `codex app-server` and falls
   back to the rollout file, stamped, when the child cannot answer. Claude's comes from the
   **status-line hop**: `install-agent-hooks --provider claude` wraps the owner's Claude Code
   `statusLine` command in `remote-agents statusline --then <previous>`, which records the
   `rate_limits` Claude Code hands its status line to `~/.local/state/remote-agents/claude-limits.json`
   and then runs the previous command unchanged; the pane reads that recording while it is
   under thirty minutes old and stamps the row `status line`. Until the hop is installed the
   Claude row reads `no reading yet`, and `remote-agents doctor` says so in its `claude_limits`
   line (`status-line hop installed` / `not installed`) without moving `healthy`.
   A second Claude source is opt-in: `claude_limits_source` under `[limits]` in `config.toml`
   is `"status-line"` by default; set it to `"usage-api"` and the service reads the OAuth token
   out of `~/.claude/.credentials.json` and calls `https://api.anthropic.com/api/oauth/usage`
   for the figures, stamping the row `usage API`, with the hop as its fallback on any failure.
   That is a credential read and an outbound call the service otherwise never makes, which is
   why it is a switch you throw and not a fallback the service reaches for; the file is
   consulted on every read, so flipping it needs no restart. `remote-agents doctor` reports
   the source in force in its `claude_limits_source` line, worded with that cost.
   **It also changes when a Claude limit stop lifts** (since 0.61.0, DEC-118). The usage API is
   asked live, so a reading taken more than a minute after the stop that shows the stop's own
   window below 95% lifts it ahead of its published reset: the limit line is retired, and with
   `resume_after_limit` on, "carry on" is sent to the session. On the status-line source a
   Claude stop still waits for its reset or a new period. Cursor's usage API lifts early by the
   same 95% rule.
   Cursor's usage is opt-in the same way and off by default: `cursor_limits_source` under
   `[limits]` is `"off"`; set it to `"usage-api"` (one press in Settings on either surface, which says first what that press sets) and
   the service reads the login token out of `~/.config/cursor/auth.json` and calls
   `https://api2.cursor.sh` for the month's figures, stamping them `Cursor API`. It never
   changes or refreshes that token, and it sends at most one request a minute from each
   surface. `remote-agents doctor` reports it in its `cursor_limits_source` line. With the switch off there is no `grok` row.
   `cursor-agent` runs Grok Build and nothing renews that login, so the reading lapses at the
   token's own expiry; a token past it is not sent. From then on the row comes from `cursor-agent usage --json`, Grok's own command with Grok's own
   login, stamped `Grok usage`: the month and its reset, with no `cursor`/`other` pool split.
   The service first runs `cursor-agent --version` (at most once a minute) and asks `usage`
   only when that prints `grok <version>`. Grok's CLI may renew its own login while it runs,
   as it does when you run it; the service never touches `~/.grok/auth.json` itself.
   A network or server fault on the Cursor read does not switch sources. A signed-out Grok
   reads "sign in to grok": run `cursor-agent`, which signs Grok in.
   Antigravity's limits are opt-in too: `agy_limits_source` under `[limits]` is `"off"`; set it to
   `"usage-command"` (one press in Settings on either surface) and each surface runs `agy usage --json`,
   at most once a minute and for at most ten seconds. That command calls Google with your own login and
   spends no quota. The row shows what is spent of the week and when it resets, stamped `agy usage`.
   Signed out it reads "sign in to antigravity": start `agy` in a terminal and sign in. Any other answer
   than the measured one reads `unreadable`. An account with several groups of limits was not seen; if
   they come in the measured shape, the row shows the most spent one, and the opened row names it.
   `remote-agents doctor` reports the switch in its `agy_limits_source` line. The reading starts and
   lifts no limit stop.
   The bot's `/limits` carries the same rows and the same facts, one window per line: bar, percent,
   `↻` countdown, pace words, and each agent's source and age. `/sessions` ends in one line, the
   account closest to its limit.
   The pane must never collapse to
   `No agent limits reported.` once a read has landed and any agent reported; that sentence
   belongs to the moment before the first read and to a host with no limits reader wired.
1. Open the command palette with `:` or `Ctrl+P` and choose Sessions, which is available from any screen. Sessions lists every managed session the
   shared store holds, including ones the bot launched and ones an earlier terminal run started.
   ENDED records are filtered because nothing is left to reach or stop. Readiness is refreshed
   once as the list opens, so a launch recorded as FAILED whose pane has since become ready is
   listed as RUNNING rather than sending an operator to repair something that already works.
   Escape returns to the project list.
2. Select a row for its detail: the session's identity, its state, and one line explaining what
   that state means. The record is re-read from the store every time detail opens, because the
   store has a second writer and the session may have been stopped elsewhere while the list was
   on screen. Use `a` for Copy attach, `i` for Inspect, `r` for Rename, `c` for Clean up,
   `m` for Remote Control and `l` for Rollover where offered. Standalone Sessions
   also offers `s` to stop and close and `f` to force stop. In the console, use the
   highlighted row’s detail for a stop on that row. F8 and F9 stop the displayed
   agent, falling back to the visible selection when Projects is displayed.
3. Copy attach prints the command that reaches the pane, or states that there is none because the
   pane is not live or the pane found for that session belongs to a different project or agent.
   Inspect output renders the session's captured output, sanitized and bounded, in a scrollable
   pane; escape returns to detail. Output containing NUL is refused rather than printed, because
   a pane emitting it is not rendering text.
4. The stops offered are exactly the ones the shared policy allows from the session's current
   state: graceful only from RUNNING, cleanup only from PRESERVED, and force from RUNNING,
   STOP_REQUESTED, PRESERVED, FAILED, or UNTRUSTED. Both surfaces label them from one map beside that
   policy — "Stop and close", "Clean up", "Force stop" — so an action is named the same wherever
   it is offered. Stop and close is the whole stop: once the pane exits it is cleaned up in the
   same action and the session reaches ENDED, so its output is not left to read. Clean up is
   therefore the answer to a pane that died on its own, which reconciliation preserves for
   inspection until the owner closes it. Claude Remote Control is offered only for a RUNNING
   Claude session, as one row that acts on one press and whose result names the direction the pane read implied. That
   answer comes from the same shared policy Telegram reads, so the two surfaces cannot disagree
   about which direction a session is offered, and a refused press shows the same
   `Remote Control: not changed — <why>.` line on both. The record is read again and the policy re-checked at the
   moment the action is issued, so an action that has become illegal since the list was drawn is
   explained rather than attempted.
   Two of those actions — Stop and close, and Clean up — are not confirmed, on either surface
   (DEC-018), so their keys are one keypress from ending a session. What keeps that safe is the
   list's cursor: it re-reads itself every ten seconds, restores your place by session rather
   than by position, and when the session you were on has gone it leaves the cursor on **no row
   at all**. It never slides onto a neighbour. If a key seems inert after a session ended
   elsewhere, that is why — press an arrow to pick a row again.
5. Force stop is confirmed a second time, on a screen of its own that names the session and
   states that the kill is immediate, cannot be undone, and loses whatever the agent has not
   saved. Cancel is the first entry and the highlighted one, so a stray or repeated enter aborts;
   confirming means moving to the other row on purpose. No screen rests the cursor on an entry
   that mutates, and a stop that fails leaves the cursor on Back rather than on the button
   that just failed, so a second enter is never a blind retry of a kill.
6. ORPHANED is two situations, and what is offered depends on which. It never meant the pane is
   gone — that ends the session. It means the record and this host's panes could not be
   reconciled, and reconciliation knows two ways that happens, so the record now remembers which
   applied.
   - **A running agent was found with no record of it**, and was taken back into the list. This
     is usually a live agent the database lost. It offers **Force stop**, which is the action its
     pane actually supports, and the screen says so in as many words. The lifecycle permits
     exactly this one transition out of ORPHANED and nothing else — there is no way to simply
     dismiss the row, because clearing it without acting would hide a working agent rather than
     stop it.
   - **The pane was found but was neither live nor preserved.** The evidence supports no action,
     so none is offered. Every record written before the provenance column existed reads this
     way too, because how it got there cannot be worked out after the fact.

   Either way, inspect it with `tmux -L remote-agents list-panes -a` and resolve it at the tmux
   level, only after its ownership and output have been established. Forcing the first kind kills
   a pane this tool never properly owned — that is intended, and it is still a kill.

A row of a project's history starts a new managed session continuing a saved conversation. A row
marked *Loaded on Codex's daemon* may be open in a `codex` you started by hand. Resumed here, both panes
show one conversation, and the one started by hand runs with this session's permissions, Full access
included. Close it first if you do not want that. The
history holds the agents that were installed on this host when the process started. When a session
cannot be salvaged, force stopping it and resuming its conversation into a fresh session is the
local recovery route that keeps the prior work. That route depends on a conversation being bound
only to a session that has not ended: force stop takes the session to ENDED, which frees the
conversation to be resumed again. While the earlier session is still live, resuming the same
conversation returns that session rather than starting a second one — on either surface — so
end it first. The ended record keeps the conversation it was resumed from, so the audit trail
still says what was resumed.

A stop issued from the terminal reaches a session the service launched, and one issued from
Telegram reaches a session the terminal launched, because the profile a graceful stop needs is
resolved from the curated launch factories rather than from the launching process's memory of it.
Those factories hold only the profiles this host reports available. If no factory is curated here
for that session's profile, the graceful stop fails closed: nothing is sent to the pane, and the
session is not recorded as stopped, rather than claiming a stop that never happened.

Both surfaces now say so, and say which of two things went wrong, because the two have nothing
to do with each other. "The stop was never sent" is this case — no profile could be resolved on
this host, so no exit sequence was signalled, and `doctor --profiles` is where the answer is.
"The agent did not exit in time" is the other one — the sequence was sent and no clean exit was
seen before the wait ran out, which is about the agent rather than this host's configuration. The
wording is deliberately "no clean exit was seen" rather than "the agent was still running": a pane
destroyed mid-wait lands here too, and claiming it is still running would be more than the
observation supports. Until that distinction was added, the detail simply re-rendered the session as
RUNNING and the bot asserted the timeout wording for both, so this paragraph was the only place
an operator could learn the first case existed. It is no longer load-bearing in that way, which
is the point; check `doctor --profiles` when the surface tells you the stop was never sent.
Force and cleanup resolve no profile, because they remove the managed tmux session itself, so
force remains available when a graceful stop cannot be resolved.

The two-writer caveat above still applies, and it now governs stops as well as launches.
`SessionLocks` serializes the mutations issued through `SessionService`, and only inside the
process holding them — reconciliation's own writes do not take it at all — so a stop from the
terminal and a stop from the service are not serialized against each other; across the two
processes the only arbitration is SQLite's one-second busy timeout and the
durable idempotency keys. That is sound for a single owner on one host and would not be for
concurrent operators. Drive a given session from one surface at a time, and let the other
surface's next list read the result.

## Adding a provider account

For a developer: a provider whose limits are read with a bare key. The pattern to copy is
`src/remote_agents/adapters/accounts/openrouter/`, and the decision is DEC-200.

1. **Measure or cite the answer.** Use the provider's document, or one request the owner agreed to. Where the
   provider documents nothing, record the address, the date and the shape in a file under `docs/`, as
   [acceptance-opencode-go-usage.md](acceptance-opencode-go-usage.md) does, and cite it here.
2. **Write the package** `src/remote_agents/adapters/accounts/<package>/`, named as the account's id with `_` for
   each `-`. `reader.py` holds a `KeyedReader` that
   maps the answer and guesses nothing. `ENTRY_NAMES` there holds the names the key is stored under in OpenCode's
   and Pi's stores: check them in each agent's documents. `__init__.py` holds `descriptor()`: the account's id, its
   layout, and the words of its switch, which is off by default and says what it reads and calls. No id may hold
   `token` or `secret`.
3. **Add its line** to `src/remote_agents/adapters/accounts/registry.py`, where its row stands among the
   accounts. That is the only shared code that changes. The key's places, the key step, both Settings screens, the
   limits rows and `doctor` follow from it.
4. **Record its answers** as `tests/account_contract/fixtures/<package>/*.json`, with made-up figures and no real key.
   Each file is one reading: `read_at`, and `answers`, which maps each address asked to its body.
   The reader contract and the sweep for leaked keys drive every registered account from them.
5. **Pin its words** in `tests/unit/adapters/agents/test_declared_limits_words.py`, and test its refusals beside
   the other readers in `tests/unit/adapters/accounts/`.
6. **Write it down**: its rows in [WF-LIM-001](workflows/account-limits.md), its key in
   `config/remote-agents.example.toml`, and its line in the table under [Settings](#settings).

While one of its windows is full, a rollover waits for the reset if that agent's store holds the account's key.
A window labelled `month` is the exception and holds none. Check that this is right for the new account.

## Project creation and de-registration

Create a project from this host with:

```bash
uv run --locked remote-agents add-project --area infra --name new-thing
```

The command reads the same private configuration as `doctor`, so omitting `--config` targets the
production registry. The area must already exist directly under the configured `dev_root`, and it
must be a directory the workspace offers: hidden directories, `archive`, `archives`, and any name
outside the slug rule below are not eligible areas. The command creates `<dev_root>/<area>/<name>`
and appends one `{path, name, area, enabled, added}` entry to the registry named by
`paths.registry_path`, then prints the canonical path it recorded, which differs from the literal
`<dev_root>/<area>/<name>` when the development root traverses a symlink. A refusal exits
non-zero and prints a reason on standard error; refusals raised before the registry write name
their cause, while a failure inside the write is reported as `project could not be catalogued`
without its specific cause. Area and name must each be lowercase letters, digits, and single
hyphens, 1 to 64 characters; the check runs before any filesystem effect. A canonical path the
registry already holds is refused, including one recorded by a disabled entry. `F7` in
`remote-agents tui` runs the same use case and the same append-only write from the terminal,
under the same area eligibility and the same slug rule.

The append keeps the registry's existing bytes as an exact prefix and publishes atomically under an
exclusive lock; a symlinked registry is written through rather than replaced. Before the extended
document replaces the registry it is loaded back through the ordinary reader and must both read
cleanly and contain the new entry, so a create either lands a readable registry or changes nothing.
A name or area that YAML would otherwise read back as a number, date, or boolean — `2026`, `no`,
`on` — is quoted for that reason; ordinary names stay unquoted. The lock serializes cooperating writers only, so do not hand
edit the registry while a create is in flight. The lock leaves a `.lock` file beside the registry;
it is created once and never removed.

Confirm the result rather than trusting the reply:

```bash
tail -n 6 ~/.claude/projects-registry.yaml
uv run --locked remote-agents doctor --json | python -m json.tool
```

The `tail` path above is the default; use whatever `paths.registry_path` names on this host. The
appended block must be the last five lines and `healthy` must still be true, with
`projects.registered` one higher than before.

A failed registry write is normally self-cleaning: the created directory is removed and the
failure is reported, so there is nothing to undo. The one case that needs an operator is a create
that could not clean up after itself, which logs `left an uncatalogued project directory behind
after a failed create`. That record goes wherever the process that
created the project logs: the `add-project` command writes it to standard error, while a create
started from Telegram writes it to the service journal. The record names no path; the directory
is the area and name that were chosen. Confirm it is empty
and remove it with `rmdir`; never use a recursive delete here. The project is absent from the
registry in that state, so no registry change is required.

Nothing in this tool removes or edits a registry entry, and hand-editing the registry is
discouraged by the file's own header because the portfolio tooling runs drift detection over it.
When a registration must be undone, copy the file first, then delete the five appended lines of
that entry's block and re-run the doctor command above to confirm `projects.registered` fell by
one. A malformed edit is not a partial failure: any schema or YAML error makes the whole registry
read as degraded, which drops **every** registered project from the catalogue at once and causes
further `add-project` calls to refuse to extend it. Restore the copy if the doctor check does not
report the expected count.

De-registration withdraws a project from the control plane. The catalogue lists the registry
alone (DEC-156), so a de-registered project is no longer listed or launchable, and its directory
is left untouched. Setting `enabled` to `false` does the same, and additionally leaves the path
permanently claimed against a future `add-project`.

## Rollback and local recovery

To halt the control plane while preserving managed tmux panes for local recovery, on Linux:

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user disable --now remote-agents.service
tmux -L remote-agents list-panes -a
```

On macOS, boot the job out of its login domain instead. That leaves the plist on disk, so this
halts the service without uninstalling it — `remote-agents onboard --remove` is the one that
takes the definition away:

```bash
launchctl bootout "gui/$(id -u)/remote-agents"
tmux -L remote-agents list-panes -a
```

The panes survive either one. `KillMode=process` is what promises that on Linux and
`AbandonProcessGroup` is its launchd analogue, which is the property the [macOS
drill](#drill-does-the-macos-daemon-behave-like-the-linux-one) exists to check on real hardware.

To bring the control plane back on either platform, re-run onboarding rather than restoring a
unit by hand — it re-renders the definition for the code that is now installed, reloads it where
the supervisor needs reloading, and registers it:

```bash
remote-agents onboard --install-daemon
remote-agents doctor --json | python3 -m json.tool
```

Rolling the *code* back is the upgrade path run at the earlier tag, down to
[the oldest supported one](#upgrading-dec-057): re-run the installer with
`REMOTE_AGENTS_VERSION` set to the tag you are returning to, then onboard again. The database needs
nothing: an older version opens it, and its `doctor` reports `database_ready` false after any
release that migrated. An older version refuses a config with a key it does not know, so delete
the keys named below first.

**Rolling back below 7.3.0: take Claude's hooks out first**, while the newer version is still installed:
`remote-agents install-agent-hooks --provider claude --remove`. An older version does not know the six
hooks that tell what Claude does now, and neither replaces nor removes them: each tool call of each Claude
session would then run a command that is not there. No tool is stopped by it, and its `doctor` does not
tell. Then install the hooks again with the older version, and start every running Claude session again.

**Rolling back below 7.2.0 brings the "finished" two minutes after a pause back**, and an older version skips
the `paused` rows in the feed. A message in the chat that says "Paused" at the rollback is not removed
when its session stops; delete it by hand. Nothing has to be undone first.

**Rolling back below 0.112.0 leaves Codex's turns and questions to its hooks and its pane's title, and
Pi's context to its footer.** Nothing has to be undone first. For Pi, run `remote-agents
install-agent-hooks --provider pi` with the older version afterwards, and start every running Pi session
again: until then its messages are typed.

**Rolling back below 0.111.0 leaves Codex's file edits, wider permissions and questions to its pane
again.** Nothing has to be undone first, and nothing has to be run after an upgrade to it.

**Rolling back below 0.110.0 takes Compact away, and a message to a working agent waits for the end of
its turn again.** Nothing has to be undone first. For Pi, run `remote-agents install-agent-hooks
--provider pi` with the older version afterwards.

**Rolling back below 0.109.0 has every Pi message typed into its pane again**, below 0.108.0 every Codex
message too, and below 0.107.0 every OpenCode message. Nothing has to be undone first. For Pi, run
`remote-agents install-agent-hooks --provider pi` with the older version afterwards.

**Rolling back below 0.105.1: look for a mode change under way first.** Open the page of each running
Claude and Grok session: one with a permission change still under way says that the change is held. Wait
until the page says that it is applied. If it does not end, pick the mode you want on that page and wait
for that one. Do not set the mode in the pane instead: the change on record stays, and the older version
would make it again. An older version does not know that the pane is held. It types messages into it,
while the pane can stand in a mode that asks nothing, and it tries to finish the change instead of
stepping back to the stricter mode.
It also reads a session whose model was refused and whose permission change failed as a refused model
alone, until a mode is picked again.

**Rolling back below 0.103.0: delete the `[models]` and `[efforts]` tables from `config.toml` first**, if it
has either. 0.103.0 writes them on the first press on a model or effort row; an older version refuses the
file while they are there, and then neither the service nor the console starts.

**Rolling back below 0.99.0 stops the OpenCode Go and OpenRouter readings**, and Ollama Cloud's key is then
read from OpenCode's store alone: not from Pi's, and not one you entered yourself. Nothing has to be undone
first: from 0.97.0 an older version loads their lines in `[limit_accounts]` and ignores them. The keys stay
in `~/.config/remote-agents/account-keys.json`; delete that file if you do not mean to come back.

**Rolling back to 0.97.0 stops the Ollama Cloud reading** once a press moved it to `[limit_accounts]`: that
version accepts the table and reads nothing from it. To have it back there, press OpenCode's limits row until
it shows Ollama Cloud.

**Rolling back below 0.97.0: delete the `[limit_accounts]` table from `config.toml` first**, if it has
one. 0.98.0 writes it on a press on the Ollama Cloud row, and on the first press on OpenCode's where the file
still said `ollama-cloud`. An older version refuses the file while it is there, even empty, and then neither the
service nor the console starts.

**Rolling back below 0.96.0: delete the whole `[remote_control]` table from `config.toml` first**, or any
line that starts with `remote_control`. An older version refuses the file while one is there, even empty or
with the key off, and then neither the service nor the console starts. Turn **Antigravity Remote Control** off
before you go back, too: an older version has no switch for it, and the daemon would stay on. End the
sessions that were started connected, or they stay reachable; [how to find
them](#antigravity-remote-control).

**Rolling back below 0.95.0: end the Antigravity sessions, delete their schedules, and take the hooks of
every agent out first**, while the newer version is still installed: run each line of
[Removing the hooks](#removing-the-hooks). An older version does not recognise the new commands, and does
not know Antigravity. It refuses a `config.toml` that holds `agy_limits_source`, or names `agy` under
`mark_at` or `[permissions]`. Then install the hooks again with the older version.

**Rolling back below 0.94.0: end the Pi sessions, delete their schedules and take Pi's reporting out
first**, while the newer version is still installed: `remote-agents install-agent-hooks --provider pi
--remove`. An older version does not know Pi: it cannot remove that file, and it refuses a
`config.toml` that names `pi` under `mark_at` or `[permissions]`.

**Rolling back below 0.93.0: re-run `remote-agents install-agent-hooks --provider claude`** with the
older version afterwards. Claude's hook entry of 0.93.0 may run for a day; the older hook never needs
that. Nothing in the database has to be undone.

**Rolling back below 0.92.0: remove the `[permissions]` table** from `config.toml`. An older version
refuses the file while it is there. OpenCode keeps **Ask me** and **Full access** on each conversation
started with them, and an older version neither shows nor removes them. Before rolling back, set
OpenCode's launch permissions to **Agent's own configuration** and resume each such conversation once.
Finish or cancel every open rollover first, of any agent. One going to another project carries its
permissions, which 0.91.0 refuses for every agent but Codex; and 0.91.0 cannot do OpenCode's note rollover.

**Rolling back below 0.91.0: let every note rollover of a Grok session finish, or cancel it, and
then take Grok's hooks out first, while the newer version is still
installed.** Run `remote-agents install-agent-hooks --provider grok --remove`, roll back, then run
it without `--remove`. A note rollover needs the hooks, so it must end before they go; and an
older version refuses one that was only asked for, or may not manage to type the note's message
into the new session. An older version knows four of the six events. It leaves the other two in
the file, where they record nothing and its own `--remove` misses them.

**Rolling back below 0.84.0**

1. While 0.84.0 is running, finish and close managed OpenCode sessions. Allow the service
   to reconcile the engines and publish an empty roster. Close the console and stop the
   service using the supervisor instructions above. Keep both stopped throughout the change.
2. With the 0.84.0 executable run
   `remote-agents install-agent-hooks --provider opencode --prepare-downgrade`.
   Older hooks discard notifications even beside an empty candidate roster. The command
   removes only that empty OpenCode roster and refuses a running publisher, outstanding
   engine records or an unreadable roster. On refusal, stay on 0.84.0, reconcile the
   indicated state and retry. Never delete server records to bypass the check.
3. Delete `opencode_limits_source` from `[limits]` if present. Install the earlier version,
   run `remote-agents install-agent-hooks --provider opencode` with that version, then
   restart the service. Relaunch OpenCode and check for a permission notice and completion.
   If abandoning the downgrade, restart the candidate service to republish the roster.

**Rolling back 0.81.0 to 0.80.0: take the OpenCode plugin out first, while 0.81.0 is still
installed.** Run `remote-agents install-agent-hooks --provider opencode --remove`, then
`remote-agents upgrade --version v0.80.0`, then `remote-agents install-agent-hooks --provider
opencode`. 0.80.0 recognises only its single-file entry
(`remote-agents/activity-plugin.mjs` under `plugin`), so it cannot see or remove 0.81.0's package
entry: installing over it adds a second entry, and its doctor reports the plugin missing. 0.80.0
drives OpenCode 1 only. Session ids need nothing: they are ordinary `--session` values.

**0.88.0 caps OpenCode's shared server (DEC-182), and the unit change needs onboarding.** Every
5 s the service moves `opencode serve --service` and the commands it runs into
`ra-opencode-shared-<pid>.scope` (12 GiB, no swap): past the cap the kernel kills the biggest
command there, usually a Gradle daemon or an emulator, and nothing else. Check it with
`systemctl --user status 'ra-opencode-shared-*'`. The service unit also gains
`ManagedOOMPreference=avoid`, which `upgrade` installs (it re-onboards). A move caps later growth
only: memory already charged to the origin cgroup stays charged there until freed. A daemon an
OpenCode command detached *before* the server was moved -- a Gradle or Kotlin daemon -- follows
its server on the next pass when it started after the server and is still in an OpenCode pane's
own `tmux-spawn-*.scope`; any other origin keeps the descendants-only rule, and the service's
own group is never swept. Since 7.7.0 a pane's own OpenCode, and what it runs itself, stay
under the pane's limit, and a pane opened after the server is never taken for its origin. A session
that an older version already moved stays where it is until you restart it. Rolling back below 0.88.0
leaves a running server in its scope until it restarts; nothing moves the next one.

**Rolling back below 0.87.0 also turns Grok rollover off.** 0.86.0 names no Grok adopt template, so a Grok
session's `ready` is never acted on and a requested Grok rollover fails `not-rollable`. Let an open Grok rollover
finish first: one left open is never carried on.
**Rolling back below 0.86.0 also turns OpenCode rollover off.** 0.85.1 names no OpenCode adopt template, so an
OpenCode session's `ready` is never acted on and a requested OpenCode rollover fails `not-rollable`. Let an open
OpenCode rollover finish first: one left open is never carried on.
**Rolling back below 0.105.0 also turns Pi and Antigravity plan rollover off.** 0.104.0 names no Pi or
Antigravity adopt template, so their sessions' `ready` is never acted on and a requested plan rollover fails
`not-rollable`. Let an open plan rollover finish first: one left open is never carried on.

Do not remove a
managed tmux session until its ownership and output have been inspected.

`remote-agents tui` keeps working while the service is disabled, because it needs neither the unit
nor the Telegram credentials, so a curated launch and the local control plane described under
[local recovery without Telegram](#local-recovery-without-telegram) both remain possible during a
rollback. It attaches only to the session it has just started and never adopts an existing one;
reach a pane that outlived its launch with `tmux -L remote-agents attach-session -t ra-<session>:`.

Before changing bot profile metadata, retain a private rollback snapshot of the avatar,
descriptions, owner-scoped commands, and menu behavior. Restore that snapshot through the
Telegram profile controls if a rollback is required; do not replace the credential as part of a
usability rollback.

For a damaged session database, follow [database recovery](database-recovery.md). The restore
command refuses to replace a healthy database and preserves corrupt evidence.
