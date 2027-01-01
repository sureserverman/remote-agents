# Remote Agents

Remote Agents will be a private, single-owner Telegram control plane for curated agent
sessions running in isolated tmux servers on this host.

Its approved scope is limited to project browsing, project creation, managed session
lifecycle actions (launch, selected resume, list, inspect, Copy Attach, graceful stop,
cleanup, confirmed force stop, and Claude Remote Control state changes), one guarded message
into a managed session's agent, typed only when the agent is idle (DEC-099), and the owner's one
answer to a permission request the agent is waiting on.
It does not provide remote shell access, raw agent arguments, arbitrary keystrokes, or
arbitrary paths. Its only approved registry mutation is the append-only add-project entry
described below; no existing registry entry is ever edited or removed.

## Development

```bash
uv sync --locked
uv run --locked pytest -q
```

See [the architecture document](docs/architecture.md) for how the code behind both surfaces is
arranged: the layers, the dependency rule `tests/architecture/check_imports.py` enforces, and the
process model the terminal and the service share.
[The parity page](docs/agent-parity.md) says what each agent can and cannot do here, and why not.

## Installing

`remote-agents` is distributed as a **pinned tag installed with `uv`** (DEC-057), on Ubuntu and
on macOS alike. Nothing here is packaged for a system package manager, and nothing runs as root.

The bootstrap needs three things it deliberately does not install: `curl` — implied, it is how
you fetch the script — `git`, which `uv` shells out to for a `git+https://` source, and `tmux`,
which onboarding requires. It does not answer `--yes` on your behalf, so a missing system
dependency stops it with the exact `apt-get` or `brew` command to run rather than escalating
privileges for you. On a bare image install `tmux` in the provisioning step before this one, or
an unattended run ends at exit 1 with nothing registered.

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash
```

That fetches `uv` if the host has none — verifying a SHA-256 pinned against a *versioned*
installer URL before executing a byte of it, and using an already-present `uv` as-is — installs
this tool from the pinned tag, and then hands off to `remote-agents onboard --install-daemon`.
The one line therefore ends at a **running service**, not at an installed executable.

**It does not end at a fully configured one, and the gap is specific.** Nothing on this path
installs the Claude status-line hop. The bootstrap does not, and `remote-agents upgrade` does
not — it re-runs onboarding with the child's stdin closed. Onboarding *offers* it, but only when
it has a terminal to ask at, and a piped run has none. Until the hop is installed, Claude's row
in the plan-limits pane reads as absent, and an absent row looks exactly like an agent that
publishes no limits at all. Install it yourself after a piped run:

```bash
remote-agents install-agent-hooks --provider claude
```

Nothing else on the host is waiting on you for this. Codex's limits are asked of `codex
app-server` and fall back to its own rollout files, so no hook of ours stands behind them.
OpenCode's account limits, Cursor's and Antigravity's are read only once you switch them on in Settings;
OpenCode's declared shape has no authorized measured sample yet, so its own account
currently reads *withheld, see Settings*. `remote-agents doctor` reports which state this host is
in on its `claude_limits`, `opencode_plugin`, `opencode_limits_source` and
`agy_limits_source` lines, without moving
`healthy`.

To pass the script an option you need bash's `-s --`. A piped `bash --no-onboard` is bash's own
option, and fails before the script runs at all:

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash -s -- --no-onboard
```

### Installing without piping a fetched script into a shell

The bootstrap's own install step, run yourself. It is the same pinned tag; the script exists to
find `uv`, verify it, and sequence what follows, not to install anything different:

```bash
uv tool install --managed-python \
  "remote-agents @ git+https://github.com/sureserverman/remote-agents@v7.7.0"
remote-agents onboard --install-daemon
```

`uv tool install` puts the console script in `uv tool dir --bin` — usually `~/.local/bin`, which
a fresh login shell need not have on `PATH` and which is absent from macOS's default path
outright. `uv tool update-shell` fixes that. To check the executable resolves, run
`remote-agents --help`: there is no `--version` flag, and asking for one exits non-zero.

### Installing unattended

A piped run has no terminal to be asked at — `curl | bash` gives the script's own text to
stdin — so onboarding sees a non-tty and refuses to prompt. Supply the three Telegram values
through the environment; onboarding names them precisely if you run it once interactively:

```bash
REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=… REMOTE_AGENTS_OWNER_USER_ID=… \
  REMOTE_AGENTS_OWNER_CHAT_ID=… remote-agents onboard --install-daemon --yes
```

**The bot token is never a command-line argument.** On Linux `/proc/<pid>/cmdline` is
world-readable and argv lands in shell history, so there is no flag that takes the value: it
comes from the environment, or `--bot-token-file` names a path to read it from. Save the
installer and run it in a terminal instead, and onboarding prompts for all three.

**`--yes` does not answer the status-line hop's question, and that asymmetry is deliberate.** It
exists so an unattended run does not *block* on the dependency prompt, which is onboarding's own
work. Installing the hop writes `~/.claude/settings.json`, a file onboarding does not own, so
suppressing a question is not treated as answering it: an unattended run installs nothing there
and says so. An unattended host therefore needs `remote-agents install-agent-hooks --provider
claude` run against it before Claude's limits are readable.

### Upgrading

Re-run the bootstrap at a newer tag, then re-run onboarding:

```bash
curl -fsSL https://raw.githubusercontent.com/sureserverman/remote-agents/main/scripts/install.sh \
  | bash
remote-agents onboard --install-daemon
```

Or, from an install that already exists, in one command:

```bash
remote-agents upgrade            # --check to look without taking it
```

It finds the newest release tag, installs it, and re-runs onboarding with the new version, which
re-registers the daemon and **restarts the running service** — and proves it, printing
`restarted: pid A -> B`. If it cannot show a new process it says so, names the command to run
(`systemctl --user restart remote-agents.service`, or `launchctl kickstart -k …` on macOS), and
exits non-zero; there is no restart to remember by hand. A service that was stopped is started,
not restarted. Managed agent sessions keep running across it. `--version vX.Y.Z` names a tag
explicitly, which is also how you roll back off a bad release, to 0.80.0 at the oldest. A tag
older than v0.80.0 is refused: the command exits 2 and installs nothing, because a daemon older
than v0.80.0 cannot open this host's current store; 0.80.0 is the supported floor (DEC-185). Before you go back below
0.97.0, 0.96.0 or 0.95.0, do what the [runbook](docs/operator-runbook.md) says under "Rolling back below" that
version. One below 0.97.0 refuses a config file with a `[limit_accounts]` table, so delete the table first. One
below 0.96.0 refuses Antigravity's settings, and one below 0.95.0 does not know the new hooks.

**Upgrading to 0.95.0 or later, run the `install-agent-hooks` line of every agent you use again**;
the [runbook](docs/operator-runbook.md) says why.

**Upgrading to 7.3.0 or later, run the `claude`, `opencode` and `pi` lines again**, each where you use that
agent, and start its running Claude and Pi sessions again. Before you go back below 7.3.0, take Claude's
hooks out first: the runbook says how.

**Upgrading to 7.4.0 or later, run the `pi` line again** where you use Pi, and start its running sessions again:
until then their pages do not say what they used.

**From 7.5.0 a Claude session's page can say when it was last active.** It is off until you set a port: the
[runbook](docs/operator-runbook.md) says how, and on which computers not to. Before you go back below 7.5.0, take
the `[telemetry]` table out of the config file, for older versions refuse a file that has it.

**Re-run the OpenCode plugin installer after every upgrade**: `remote-agents install-agent-hooks
--provider opencode`, then check the `opencode_plugin` line from `remote-agents doctor --json`.
The plugin is generated when the installer runs, so a new release otherwise leaves the old one
in place and `doctor` says `OpenCode plugin out of date`. Until then new OpenCode 2 sessions send
no notices. Open ones load the new plugin by themselves. See
[OpenCode 2 control](docs/workflows/opencode-control.md).

Asking `uv` to upgrade the tool is **not** the path, and this is the reason `remote-agents
upgrade` exists. `uv tool upgrade` re-resolves the requirement the tool was installed with; that
requirement is an exact git rev, so it resolves to itself and reports `Nothing to upgrade` having
done nothing — correct behaviour, exit 0, and indistinguishable from being up to date. The pin is
deliberate and stays: an install that moved whenever the default branch moved would be a
credential-holding daemon changing under a host with live agent sessions on it. What the pin cost
was a working upgrade verb, and that is supplied rather than the pin being given up.

`doctor` reports the same comparison passively, under `release`, so falling behind is something
you learn from the command you already run rather than by accident. It never affects `healthy`:
being a release behind is a diagnostic, not ill health — the rule DEC-002 already sets for the
agent CLIs' own versions.

**None of that moves a console that is already up**, and one command is the whole surface-side
half of a deploy. A console is a tmux session, so it outlives the code that built it: its four
panes keep running whatever version they started on, and `remote-agents` attaches to what is
there rather than replacing it. So close it and enter again — which is also what `F10` does from
inside it (DEC-096):

```bash
remote-agents console close
remote-agents
```

Respawning the four surface panes by process was the older step and is retired: `console close`
sends a displayed agent back to its own window before it kills anything, and every managed
session keeps running across both commands.

### Uninstalling

**In this order — the daemon first, or nothing is left that can take it away:**

```bash
remote-agents onboard --remove      # unregister the daemon and delete what it installed
uv tool uninstall remote-agents     # then take the tool itself away
```

`uv tool uninstall` deletes the console script, so an operator who removes the tool first has
nothing left to run the uninstaller with, while the daemon stays registered naming an ExecStart
that no longer exists — which under `Restart=on-failure` is a service that keeps trying rather
than one that is gone. If that has already happened, re-run the bootstrap and then do it in the
order above.

`remote-agents onboard --remove` unregisters the daemon and deletes everything the install
caused to exist — the unit or the LaunchAgent, the `default.target.wants` symlink
`systemctl enable` writes, and on macOS the two log files launchd opens on the job's behalf.
Your config and your credential file are left alone. To see where the definition lives, ask:
`remote-agents onboard --print-daemon-path`.

## Production operation

Onboarding is where the host is actually configured, and the bootstrap ends by running it. Run
it again yourself at any time, on Ubuntu and on macOS alike:

```bash
remote-agents onboard --install-daemon
```

It probes the system dependencies and prints the exact command to install anything
missing — running that command only after you confirm it. It creates `~/dev`, the
projects tree the generated config names (`--dev-root` if yours is elsewhere), since
the config will not load without it. It generates
`~/.config/remote-agents/config.toml` from your own home rather than copying
`config/remote-agents.example.toml`, whose paths exist on no machine but the one it
was written on. It asks for the three Telegram values and writes them to
`~/.config/remote-agents/telegram.env` at mode 0600. And it writes and registers the
daemon your platform actually uses: a systemd user unit on Linux, a LaunchAgent on
macOS. Re-running it is safe — it keeps a config or a credential file you already
have, and rewrites the daemon only if the definition changed.

**Run in a terminal, it also offers the Claude status-line hop**, which is the step the one-line
bootstrap cannot take for you. The offer appears only when the hop is absent and only when there
is somebody to ask: a non-tty run installs nothing and names the command instead, and `--yes`
does not answer it. Answering `no` leaves the host exactly as it was, and
`remote-agents install-agent-hooks --provider claude` installs it at any later time — the same
command with `--remove` unwraps the status line it wrapped.

Its exit status answers for onboarding's own work, not for the whole host: a zero means the
config, the credentials and the daemon are as it left them, and `doctor` is what asks whether
everything else on this machine is happy (DEC-058). The hop is outside that boundary in both
directions: declining it does not make the exit status non-zero, and installing it is not what
makes onboarding succeed.

Two side effects of re-running are worth knowing. `--install-daemon` means
"register and start", so if the service is down it will be brought up, including
when you stopped it yourself. There is no way to ask a supervisor "is this registered?"
without either running the service or parsing output macOS documents as not being an
interface, so a stopped service and an absent one look the same from here. Stop it
again after onboarding, or use `--remove`. And since 0.48.0 a service that is running
is restarted and its new process proved, whether or not anything was upgraded.

**On macOS the service runs only while you are logged in at the screen.** The
LaunchAgent targets `gui/<uid>`, whose domain exists only after a console login — so a
Mac sitting at the login window after a reboot is one where this service is
legitimately absent rather than broken. That is an owner decision, recorded as DEC-054.

`systemd/remote-agents.service` is still in the repository as the behavioural reference
the generated unit is pinned against by
`tests/contract/supervisor/test_systemd_supervisor.py`. Do not install it by hand: it
carries a `%h` specifier and a hardcoded checkout path that the generated unit
deliberately does not, and a host running it is running a definition no version of this
tool would produce.

Check the result at any time:

```bash
remote-agents doctor --json | python -m json.tool
```

The owner’s Telegram menu includes `/projects`, `/sessions`, `/limits`, `/settings` and `/help`.
`/start` opens Sessions, with counts of total, active and preserved sessions. The keyboard under
the message field stays in place and reads
**🗂️ Sessions · 📊 Limits / 📁 Projects · ⚙️ Settings**.
**Projects** lists the projects, and a project opens on its sessions: the ones Sessions lists, then
**New session**, then the earlier sessions of every agent, newest first. Pressing an earlier one
resumes it at once. An agent that does not answer in time is named on a line of its own, and the
rest is listed. `/launch` and `/resume` still work, and open Projects.
Settings groups machine-wide controls under **Remote Control**, **Launch permissions**, **Usage
limits** and **Recovery**, on the bot and in the console, which adds **This terminal**.
Each acts on one press and says first what the press does (DEC-169): a limits row says what a
press sets, so turning one on names the login it reads and where it calls.
**Launch permissions** lists the agents, and each opens its default picker. On the bot, **Permissions**
under New session offers a one-session override for each agent. Where supported, `/remote` opens Codex host controls directly.
`/help` lists the commands this deployment offers, and the two ways to stop. Search, renaming, and
project creation ask their question on the screen, with a Cancel button: type the answer, or
send `Skip`, `Cancel`, or `Back`. Choosing an agent launches the session immediately — there is no
review step and no label to supply first — and a session is named afterwards, or never, with
`Rename`, behind `⋯ More` on its own detail screen. Ended records remain in local SQLite history but do not clutter the Telegram list.
Ending a session returns to the session list with the outcome as its lead line, rather than to a
screen of its own — so the next thing the owner wants is already on screen. The project list,
and search results, put recently-used projects first, weighted so that recent launches outrank a
larger burst from long ago.

The chat holds one bot message. Every screen is that message being re-rendered, a command is
answered by redrawing it and deleting the command itself, and a step that waits for typing is
asked on that same screen, with a Cancel button. A button does not expire: its
token is stored in SQLite and is valid for the message it was drawn on rather than for a clock,
so one drawn before a service restart still works after it. Replacing a screen prunes the tokens
it drew, so a press that lands after a redraw says that button was out of date and shows the
screen as it is now.

Every screen closes with the navigation it is entitled to: a way back to the screen that owns it,
named for where it goes (`‹ Sessions`), on its own row. A screen reachable from
everywhere has no parent, so the project list has no way back at all. There is no
`Refresh`: every screen re-derives what it shows on entry, so the view whose answer goes
stale on its own — the sessions list, and the counts in its heading — is current whenever you
arrive at it, and `Back` out of a session returns to the page of the list it was opened
from. An action that makes you wait, such as a launch or a stop that polls a pane,
replaces the screen with what it is waiting for and drops the keyboard until it finishes, so a
press cannot be repeated into a second launch.

A session's detail also reports what its agent has spent: the context window it is currently
carrying. **The rate-limit windows are not there**, and deliberately — they belong to the whole
agent rather than to any one session, so they are reported once per agent instead: under the
counts on the Sessions list in Telegram, and in the local terminal's own Limits pane. The context is read from the
working files the provider itself writes, except that of Grok, Pi and Antigravity (below): nothing is asked of the
agent, and nothing leaves the host. The limits can need a question: Codex's own server is asked, and each switch in
Settings says what it asks and with which login.
The providers publish very different amounts, and the screen says which case it is in rather
than filling a gap: codex reports its context against a stated window and both its rate limits;
claude's transcript records what a turn used and never the ceiling it used it out of, so its
percentage is computed against a window you state as `limits.claude_context_window` and the line
says `declared` where codex's says nothing; opencode's window is the one its shared background
service lists for the model in use, asked on this host and kept five minutes; a model it does
not list shows the count alone, and a window a project's own `opencode.json` overrides is not
seen; Grok writes neither down, so a running session's figures are read off the header it draws,
one look at its pane per read. The detail then says `read from the screen` and how long ago: a
screen with no header, such as a plan card, leaves the last reading standing until the session
starts a new conversation. Pi's are read the same way, off the last row it draws, and Antigravity's
off the `ctx` mark under its input box. Sessions started here turn that mark on for themselves; your
own Antigravity settings are not touched.
A rate-limit window belongs to the whole agent rather than to any session, so it is rendered
once per agent and never under a session, where the same figure read as that session's spend:
a block on the bot's Sessions screen, and a limits pane on the `tui` dashboard between the
sessions and notifications panes. The three-pane console does not carry that pane — its panes
are separate processes and the dashboard is not one of them.

**The terminal's pane carries one row per account.** That is an agent's own plan — Claude, Codex,
OpenCode, Antigravity and Grok — or the plan of a provider, whichever agent spends it: Ollama Cloud, OpenCode Go
and OpenRouter.
Pi publishes no limits, so it has no row. Codex and Claude are always read. The others are off until you
switch them on in Settings, and an account that is off has no row. Antigravity's asks its own command,
`agy usage --json`, which uses your own login and the network. A provider's asks that
provider's own host with the key OpenCode or Pi stores for it, or with one you enter in the console's Settings;
the [runbook](docs/operator-runbook.md#settings) says where that key is kept. OpenRouter's row has the free requests used today and
the credit. With OpenCode's switch
on, its row reads *OpenCode limits: withheld, see Settings* while that shape has no
authorized measured sample. Enter on such a row, or `/limits` in the bot, lists what else the
switch can be. OpenCode's per-session
context still comes from local token accounting, not the account route. Cursor, whose account Grok spends, meters its month as two pools, each a percent of its own pool. Its row
comes after those with a `5h` and a `week`, and only OpenRouter's follows it. With figures it has a header line of its own, `Cursor pool` and `other pool`, and the month's one countdown is
drawn once. The month's total is not drawn. Every other window is keyed by its kind, so a weekly
window is always under the weekly column. A window an agent did not publish is a dotted track,
not an empty bar, and an agent with no figure is its name and a phrase, with no bars at all.

**The week carries its pace.** Where a weekly (or daily) window has a live reading and a reset
time, the pane shows where an even spend would stand today. A `┃` tick sits in the week bar at
that point: fill past it is overspend. Where the pane is wide enough for one line per agent, a
header row names the columns, `↻` marks the countdown column, and the slot after the bars
says `on pace`, `▲ 14 over` or `▼ 7 under`. Where the pane stacks, each agent's name has a line
of its own with the same words at its end. A five-hour window has no pace, and neither does a
stale reading. Where the pane has the room the week bar doubles to sixteen cells. F1 explains the tick.
The slot says `■ at limit` instead when a window is `full`, and `as of 3h` when the reading is
stale: that row's bars dim and lose their countdown. A window with no column of its own, which is OpenCode Go's
month, has a line of its own under the row: one long bar over both columns, with its share, its reset and its own
pace in the week's cells. Where the pane stacks, such an account says each pace beside its window (`▼9`, `▲10`).
Where the dashboard's limits region has too
few rows for the layout its width selects, it shows one line per agent instead, and so does the
console's limits pane in a small window. The border says
when the pane last read, `read 22:36`.

**Enter opens a row.** It shows every window, the week's beside an even spend, and when each resets, for a month
the day too and an even daily share of what is left (`29% for 12d · 2.4% a day spends it evenly`), how
old the reading is and where it came from (`read  4m ago · via status line`), and each banked reset with its
expiry. A closed row says nothing of them.
A row that has only a phrase and none of these, such as *sign in to Ollama Cloud*, does not open.

**The bot's Sessions screen ends in one line**, the account closest to its limit, under `Limits`:
`codex    wk ██████░░ 71% ↻ 3d  ▲14`, showing that account's fullest window. `/limits` carries the detail: the read time, each
window on its own line with `↻` and pace words, the source on the account's name line, and banked
resets as plain text. The bot has no `┃` tick, no `expected` figure and no colour. A read that
fails marks every account *unreadable* on `/limits`, and leaves the line on the Sessions screen out.

An account that is on and has no figure keeps its row and says which silence it is rather than
leaving a blank: *no reading yet* (it does publish limits and none was found — including a
Claude cache older than its freshness bound, and an agent still answering) or *unreadable* (the read
itself failed, or `config.toml` cannot be read, so nobody knows whether its switch is on). Those
two are worth telling apart: the first may resolve on the agent's next turn, the second wants
a person. The pane shows a single sentence before its first read, and on a host that wired no
limits reader at all. Claude's
rate limits are the one figure that is not the session's own — Claude Code hands them to a
status-line command and never writes them down, so `install-agent-hooks --provider claude`
wraps that command in a hop of this project's own that records them, they are read from that
recording while it is fresh, and the line says where they came from. **On a host where that hop
was never installed, Claude's row therefore says *no reading yet* permanently**, and that reads
as transient when the cause is a step nobody took: `remote-agents doctor`'s `claude_limits` line
is what tells the two apart. A rate-limit window whose reset has already
passed is dropped rather than shown, because the window it counted against has since reopened.

Every keyboard is widened to one floor, so screens do not alternate between a narrow box and a
full-width one as you move between them. The padding sits on the navigation bar and is invisible;
no button label changes.

Inspect shows safely escaped terminal text inline when it fits, over a `‹ #7 project` button
back to the session it came from. Oversized output is sent as an unforwardable UTF-8 `session-output.txt` attachment; it
is read-only captured output, never an input channel.

For safe stop behavior, choose Stop and close: the agent exits on its own terms and its pane is
removed in the same action, so the session ends in one step and its output is not kept. Clean up
remains for a session whose pane died on its own, which is preserved for inspection until you
close it. Force stop names the session, says what will be lost, and explains the state it is in;
it offers the kill first with Cancel between that button and the navigation bar, so the row
nearest the habitual tap target is the harmless one. It is for a live session that cannot exit
gracefully. Each of them reports what the session actually did, and
a graceful stop that did not take effect says which of two unrelated things went wrong: the stop
was never sent, because no agent profile could be resolved on this host, or no clean exit was
seen before the wait ran out. One is fixed with `doctor --profiles`, the other is waited out or
forced, and both surfaces use the same words for them. Your own words reach a
pane only through Send message, below, and a schedule's first message. Every other key is part of an
action you chose: an answer to a question you were shown, an interrupt, a stop, Remote Control, a
rollover, or resuming after a usage limit.
The bot runs no shell command.

**Answers on a "needs your input" notice.** When an agent asks for permission, the notice
shows the whole request with **Allow once** and **Deny**. OpenCode can also offer **Always allow**, and
the notice says what that would permit. A question of Codex's or OpenCode's own shows a button for each
option, and **Type your own answer** where the agent takes one. When the agent asks several things at
once, the first press goes on to the rest on the chat's screen, and nothing is sent before you review it. Claude is answered through its
own hook, Codex through its daemon, OpenCode through its server, and Grok and Antigravity by the
number beside the answer on the card. An answer goes only to the request you were shown, only while it still waits,
and only once; the notice then says what came of it, also when you answered in the pane. If the agent
asks something else at that moment, the notice is about the new question instead. Grok has one
exception, for the very same command asked twice. A request that cannot be shown whole has no buttons:
open the session and answer it there. The same goes for a file edit in Grok or Antigravity, a
question with choices in Claude, Grok or Antigravity, a plan, and what a helper agent of Claude's or Antigravity's asks. For a file edit in OpenCode the notice
names the file and not the change. The cases are in the
[operator runbook](docs/operator-runbook.md#answering-a-permission-request-from-the-bot).

**Send message** (DEC-099) sits on a running session's screen when its agent has a composer the
project can read — Claude, Codex, OpenCode, Grok, Pi and Antigravity. Type the message when it asks,
and the bot answers with one of five outcomes. OpenCode and Codex take it through their own server,
and Pi through this project's extension, where they can; elsewhere it is typed. *Sent* means the
agent was idle and took it. *Sent into the running turn* means OpenCode, Codex or Pi was working and
took it at once; it may be lost if you interrupt that turn first. *Queued* means
the agent was asking a question, or was working and could not take it: the message waits, one per session with a newer one
replacing it, and goes out after that session's next "finished" event, when the pane is checked
again. The session screen shows its first line with a Cancel. *Not sent* names the reason —
including, for a typed one, a half-typed draft already in the agent's input, which a later
"finished" event would not clear. *Typed, but not confirmed* means the text went in and was not seen
to be submitted, so it may still be sitting in the input; it is never retried. One that was not
typed reads *Handed to …, but not confirmed*: it may have arrived, so look at the session before
you send it again. A Cancel that lands while a waiting message is already being typed cannot stop
it, and the bot says so. A message is never typed into a dialog, and `Enter` is never pressed on
one. A message starting with `!` is refused, because Claude, Codex, Pi and Antigravity would run it
as a shell command. A `/` command is sent only where the project can tell what `Enter` would run. In
Claude, Codex, Grok and Antigravity the menu has to offer exactly that command, or arguments after
the command have to have closed it. Pi opens no menu for a pasted command, so there none may be
drawn. OpenCode gets no `/` command. For Codex the arguments start on the command's own line,
because Codex would run a bare first line and drop the rest. One that opens a panel, such as Codex's
`/status`, runs and reads as *not confirmed*; the panel stays open until you press `Esc` in the
session. An agent with no "finished" event refuses a busy send rather than queueing it, because
nothing would ever deliver it; Claude, Codex, OpenCode, Grok, Pi and Antigravity each have one once
their hooks are installed.

**Interrupt ends the running turn and keeps the session.** Every agent has it, on the session's
screen in the bot and in the console, above the stops, while a turn is known to be running. It acts
on that turn only: if another has started since, it refuses. Claude, Pi and Antigravity are sent `Esc` and
Grok `Ctrl+C`, once; Codex and OpenCode are asked through their own servers. When it cannot be sent, or
the agent does not confirm it, the answer says which. The cases are in the
[operator runbook](docs/operator-runbook.md#interrupting-a-turn).

**OpenCode 2 adds a provider queue.** Its session screen lists the provider's
own queued items separately from the local deferred message. OpenCode's inbox cannot affirm a cancellation, so a
cancel reports its uncertainty and a replacement is withheld with the owner's text kept; a
`steer` item is never replaced. A `/` command is refused on that provider route: OpenCode's
command route is measured and deliberately not routed, so no surface offers command execution.
See [OpenCode 2 control](docs/workflows/opencode-control.md).

A project's history is a server-resolved catalogue selection. It may show a bounded provider-generated title
or provider resume description (Claude's stored last prompt and Codex's thread preview when no
title is available); provider IDs and transcript output remain server-side. The bot does not scan,
identify, terminate, or adopt arbitrary local agent processes. Only provider-catalogued
conversations can be resumed into a new managed tmux pane. Choosing a conversation resumes it
on that press: the bot reviews neither a launch nor a resume, so nothing stands between the
choice and the session, and a second press of the same button is dropped rather than serviced
into a second session. The local terminal surface behaves the same way — it kept a resume
review for a while, and dropping it is what brought the two surfaces back into line. A
conversation
is attached to the session it starts and cannot be resumed again until that session has
**ended** — not merely stopped, so a preserved, failed, orphaned or stopping session still
holds it. Until then the project's history leaves it out, since that session is a row of its own. A
button drawn before it was attached says which session holds it, rather than claiming a resume.
Closing that session puts the conversation back in the history. The ended record keeps the
conversation it was resumed from, so the history still answers what was resumed.
Copy Attach is offered only for a currently trusted live managed pane. Claude Remote Control is
available only on a live managed Claude pane as one `📡 Remote Control` button. It acts on one press: it reads the pane first, turns it the direction that reading implies, and
the result names that direction; the press uses the single
qualified enable/disable interaction; it never carries a prompt, transcript, or session URL. A
press the pane refuses — a turn running, a question open, text in the composer, another key
being sent, or a screen that is not the agent's prompt — answers `Remote Control: not changed`
with that reason, and the stored reading stays as it was.

The service also speaks first when a managed agent reports an outcome: it has
finished, it hit a usage limit, one reply hit its output length limit, or it is waiting for an
answer. Those are the kinds a provider can report about a session. The service's own messages —
a scheduled run, a failed rollover, a provider resetting its limits early — are separate, and the
operator runbook's *What each notification means* lists them. `claude`, `codex`, `opencode`,
`cursor-agent`, `pi` and `agy` each report for themselves. Grok, which `cursor-agent` runs, reports two of
the four through its hooks: it has finished, and (since 0.91.0) it is waiting for an answer to a
permission prompt. It also reports a cancelled turn. OpenCode joined
on 2026-09-06 through a generated plugin rather than a hook command. OpenCode 1 reports two of
the four — it has finished, and it is waiting for an answer — and its completion carries no
closing sentence, permanently, because its `session.idle` event has one field, its own session
id. On OpenCode 2 the plugin reports a finished turn with its bounded final words, a permission
or form ask with what is being approved or asked (DEC-076 as amended 2026-12-13), and an
interrupted turn; a failed turn ends its marker and announces nothing (a terminal-failure
notice is unclaimed until observed), and neither limit kind is claimed. On OpenCode 2 it also
marks a turn at its start and its end, so a restart knows a turn was interrupted and the relay
knows one is running. When a session goes to another model, the console's Feed gets a line that
names it, and the one before it if there was one. No message is sent. See [OpenCode 2 control](docs/workflows/opencode-control.md) for the
measured request, queue, pairing and opt-in limit boundaries.
only about a session that is still live, and only when
there is something to do about it: an agent reporting after the owner has already stopped its
session is telling them their own action back. **One session gets one message, not one per
report**: the first thing it says sends that message, and each later report sends a replacement
carrying the story so far and deletes the one it supersedes, up to what a message can hold and
saying anything repeated only once. A session that reports all night leaves one message in the
chat rather than ninety-six, and it is the newest thing there rather than buried where the
first report landed. Because a replacement notifies like any other message, a
replacement the owner has already been alerted about is amended in silently rather than
arriving again — and a **different** question is news and does arrive, because the owner
cannot answer what they were never shown (DEC-048). So is a usage limit on a different window
from the one the message already names: a 5-hour stop followed by a weekly one arrives twice,
because the second wait is a different length. The message stands beside the live view with one button that opens the session it names,
and it starts over from the next report only once it has left the chat — pressing `Open
session` deletes it. A
managed Claude session reports this itself through a global Claude Code hook, installed once with
`remote-agents install-agent-hooks` and removed with `--remove`. **None of the hooks on this page
are installed by the bootstrap, by the daemon, or by `doctor`** — onboarding's terminal-only
offer of the Claude status-line hop, described under [Installing](#installing), runs this same
command for `claude`, so accepting it installs this hook along with the status line. The
hook fires in every Claude session on the host — it starts a short-lived Python process each time —
but it writes nothing and exits 0 unless the environment carries the session identifier this
service injects into the panes it launches. Descendants of a managed pane inherit that identifier,
so a `claude` or an `agy` started from inside one is the exception and spools under its parent's
session.
Since 7.3.0 Claude has six more hooks, for its tools and its helper agents: `PreToolUse`, `PostToolUse`,
`PostToolUseFailure`, `SubagentStart`, `SubagentStop` and `Interrupt`. With them a session's page says what
it is doing now, such as ``Now: running `make test` (12 s)``. They keep the command, the file's name or the
tool's name only while it runs, and only for sessions started here. Claude waits for them at each tool
call, about 20 ms before it and as long after it, in every session on the host. OpenCode, Pi, Codex and Antigravity show the same line from
their plugin, extension, daemon and hook; Grok does not. Codex's names commands, file changes and a wait for a
helper agent, and no other tool.
Codex also shows how far its plan is, where its `config.toml` has `enabled = true` under
`[tools.update_plan]`.
Codex can additionally install its own `Stop`, `PermissionRequest` and `UserPromptSubmit` hooks
with `remote-agents install-agent-hooks --provider codex`. For Claude and Codex, `UserPromptSubmit`
leaves a per-session marker, a turn started, that the same agent's `Stop` removes (DEC-104). The prompt
relay reads it, because Claude draws nothing busy while it streams an answer. **Upgrading to
0.49.0 or later, re-run both installs**, then relaunch sessions to pick the hook up; without it
the relay reads the screen alone, as before. Codex 0.154.0 calls `PermissionRequest` for every
escalation (measured on that build); for an approval that hook does not reach, the managed tmux pane's
content-free `Action Required` title (either frame of its animated marker) produces one inferred
`needs_answer` notification until it clears. The hook's report carries one shortened line of the
command, as Claude's does, and it is kept for the feed; the title's carries no words. A completed Codex
turn carries the agent's own last line, bounded as Claude's is.
Codex does not claim rate- or output-limit notifications.
OpenCode installs a generated plugin instead of hook commands, with
`remote-agents install-agent-hooks --provider opencode`; the same command with `--remove` deletes
the plugin file as well as its `opencode.json` entry. It reports `completed`, `needs_answer` and
`interrupted` on OpenCode 2, carries the bounded final words on `completed`, and never claims
either limit kind; OpenCode 1 keeps its wordless completion and ask class only. On OpenCode 2
managed sessions run on OpenCode's shared background service. With that service turned off in
OpenCode's settings, each runs on a private `opencode serve` this service owns, on a loopback
port with a minted credential. The plugin is a global config entry, but it spools nothing for a
session that remote-agents did not launch, and its v2 handler drops sub-agents. **OpenCode 2 requests** show the command in Telegram. Always allow requires a
fully visible grant rule. Oversized requests, unknown field types and multi-select stay in the
pane. Telegram and the console page through supported forms for review before Submit. Each
decision rechecks the running session, engine and exact pending request. Telegram refuses by name
when a request changes. Console permissions use the native pane. `/pair` is OpenCode's Remote Control:
it reads whether the host's shared service is configured, serving and verified, offers the
actions that reading allows, and mints one local-only link that works once and expires in five
minutes. Each action runs on one press (DEC-169), and each action's consequence is on the list
before the press: a paired client can see every OpenCode session on this host and control each
one on the shared service, managed sessions it cannot control are named, and so are the sessions
and working turns a restart interrupts. Internet exposure (Expose and pair) is a separate action
with its own consequence on the list. The bot sends that link as a tappable message with a Copy link button, and the console
shows it with a QR code for the phone to scan. It is on
since 0.84.1 by the owner's decision (DEC-164), before its disposable-host check ran. Stopping the shared service does not revoke a paired
client: route disablement and client revocation are separate actions, each on its own press. Re-run
`remote-agents install-agent-hooks --provider opencode` after upgrading and check the
`opencode_plugin` line from `remote-agents doctor --json`.
Grok's hooks go into a file of their own, `~/.grok/hooks/remote-agents.json`, with
`remote-agents install-agent-hooks --provider grok`; `--remove` takes them out. They report a
finished turn, which is what lets the prompt relay queue a message for a busy Grok session, a
cancelled turn, and a permission prompt that waits for you. They carry no closing sentence, no
command and no limits: the prompt, the answer and the transcript path never leave the hook. One
exception waits for a usage limit, which nobody has seen Grok reach: such a stop leaves the error's
sentences about the limit, and a screen that keeps those, Grok's own key hints and the model's name
and blanks every other word, in
`~/.local/state/remote-agents/activity/limit-evidence/`, for a developer to read. Run
the install command again after upgrading to 0.91.0, which added the permission prompt.
Pi takes no hooks. It loads extensions, so this project generates one,
`~/.pi/agent/extensions/remote-agents.js`:

```bash
remote-agents install-agent-hooks --provider pi            # install, or bring up to date
remote-agents install-agent-hooks --provider pi --remove   # take it out
```

It reports a finished turn with Pi's last words, bounded, and an interrupted one, and which
conversation the session is in; it never sends your prompt. It also hands Pi the messages sent from
here, and cannot answer Pi or stop a tool. Every Pi on this computer loads it, and it works only for
the sessions started here. Without it messages are typed, the row reads *activity not reported*, and
there is no Interrupt and no queued message. Run the install again after each `remote-agents`
upgrade: `doctor` says when it is out of date.
Antigravity reads its hooks from one file, `~/.gemini/config/hooks.json`. Ours is one named entry in
it, `remote-agents`:

```bash
remote-agents install-agent-hooks --provider agy            # install, or bring up to date
remote-agents install-agent-hooks --provider agy --remove   # take it out
```

It reports a finished turn, without its last words, and one that an error ended. Antigravity sends
nothing for a cancelled turn; that is read off its screen when you press Interrupt here. The hook
notes the command, path or question of a tool call, so that the notice of a waiting question can say
what is asked. It never sends your prompt, and it never answers a tool call. Without it a session
still starts and takes messages; its row reads *activity not reported*, and there is no Interrupt, no
queued message and no Allow or Deny.

Two things the service says unprompted are not about a live session. One is a scheduled run
that did not start (see **Scheduled sessions**, DEC-114). The other: when a provider clears a
plan's usage windows ahead of the instant it had itself recorded for them, the owner gets one
Telegram message for that provider — `Limits reset early`, then `Claude · 5h 91% → 2%, wk 64%
→ 0%` — naming every window that moved and what it moved from. DEC-097 admits it as the
account-level exception to the rule that a notification is about a live session, and admits it
on that rule's own test: a wiped meter changes what the owner can do in the next hour. A
rollover that arrives on the schedule the provider published is silent, a window merely filling
up is silent — this is not a threshold alarm — and two readings that did not come from the same
source are never compared at all, because a `status line` figure held against a `usage API` one
is two instruments differing rather than an event (DEC-087). It is a bot message only; the
console's feed reads what agents did to their sessions, and this is not that. Two costs come
with it and neither is a false alarm: an early reset around a service restart is missed, and on
the default Claude source it is noticed only when the next Claude session reports. Both are
stated in full under
[what each notification means](docs/operator-runbook.md#what-each-notification-means).

See [the operator runbook](docs/operator-runbook.md) for acceptance, recovery, and rollback, and
[agent activity notifications](docs/operator-runbook.md#agent-activity-notifications) for
installing, verifying and removing the hooks.
Do not put secrets in this repository.

## Local terminal surface

The same curated launches are available on this host without Telegram. The front door is
the bare command:

```bash
uv run --locked remote-agents
```

With no arguments, `remote-agents` enters the **console**: a tmux session named
`ra-console` on the project's own server, whose single window is **four panes** — the projects
surface on the left at about 60% of the width, and on the right the running sessions, the agent
limits under them, and the notifications feed under those. A feed row the service guessed rather
than was told — a title-read approval, a screen-read limit stop — carries `~` beside its kind
glyph, and the feed's title says so. Each pane is its own process (`remote-agents pane
projects|sessions|feed`), because a terminal app owns a whole terminal and cannot span panes.
Run from inside the console it says so instead of nesting; run from inside somebody else's
tmux it prints the attach command instead.

Opening a session **exchanges** it into the left pane: the agent's own pane moves there and
the projects surface goes to live in that agent's window until it is swapped back, so the
sessions list and the feed stay on screen beside the agent you are working in. The whole
detail is one `d` away on the sessions pane. Press `F12` from any console pane to return
Projects to the left slot.

**Closing the console is a verb of its own — `remote-agents console close`**, which is what
`F10` runs from inside a pane. It sends a displayed agent back to its own window first, then
re-reads the arrangement and refuses to kill anything while a pane in the console's window still
carries a session; on a refusal it says why in the console's own status bar and exits non-zero
(DEC-096). A console that is already gone is not an error.

**A bare `tmux kill-session -t ra-console` while an agent is displayed destroys that agent's
process**, because its pane is physically in the console's window (DEC-040). That is the hazard
the verb above exists to take off you. With nothing displayed the two are equivalent, and every
managed session survives either.

If a pane's process dies, the console rebuilds exactly that one — including its own projects
surface — **on the next `remote-agents`**, not the moment it happens. Nothing watches the
panes; a pane that dies mid-session stays dead until you run the command again.

**Upgrading:** a console that was already running before this version keeps running whatever
it was. It is a tmux session, so it outlives the code that made it, and `remote-agents` will
attach to it rather than replace it. To get the three-pane console, close it once and enter
again:

```bash
remote-agents console close
remote-agents
```

Your managed sessions are not in that session and survive it.

### Keys the console takes

Press F1–F10, F12 and Alt+Left/Right directly in any console pane. The console installs
these bindings on its own tmux server. Ctrl+Left and Ctrl+Right reach the focused editor.

**A key a release stops using is removed when you next enter the console.** Every key the
console installs carries a `remote-agents:` note (`tmux -L remote-agents list-keys -N`), and on
each entry it unbinds the noted keys it no longer installs. A key you bound yourself on that
server carries no such note, and rebinding one of ours without `-N` drops the note, so neither is
ever touched. The costs:
- Rolling back to an older release that also does this unbinds the newer keys it does not know.
- While an upgrade is in progress, an old process still entering the console can do the same.
- The next entry by the new release puts those keys back.
- Unbinding a prefix key does not restore tmux's own default for it.

**Don't rename the `ra-console` session.** Every console key (F1–F10, F12 and prefix `h`) looks
for it by name, so a renamed console stops answering them. `remote-agents doctor`
names a renamed console under `console.unexpected_sessions`. Rename it back, before entering
again, with `tmux -L remote-agents rename-session -t <its name> ra-console`. Don't kill it:
an agent displayed in it at the time would go with it.

**F11 is unbound on purpose.** It is the full-screen toggle in almost every emulator, and a
binding of ours would be a key you lose without being able to tell which side took it.

**An agent's own F2.** F2 opens Settings in the left pane. OpenCode, Grok Build and Antigravity bind F2
themselves. With one of them focused, press the configured tmux prefix (usually Ctrl+B), then F2. In
OpenCode that cycles the model. Antigravity also binds F4, F6 and F7, which the console keeps, and F5,
which reaches it and starts its voice dictation.

**F3 or prefix then lowercase h** hides Sessions, Limits and Feed together. Press either
shortcut again to restore them.

- **It survives displaying an agent.** Folded, launch a session and the agent arrives in the
  full-width left pane with the column still away. The console remembers the fold as a
  property of its own window, because the exchange that puts an agent in front unhides a
  zoomed pane without saying so.
- **It does not survive killing the console.** A console rebuilt from scratch comes up
  unfolded, which is the state everything else assumes.

`prefix z` is tmux's own zoom and is left bound beside it: same destination, instantly, with
no slide.

Everything else uses tmux's own keys. **Moving between the four panes is `Ctrl-b o`** (or
the same `o` under whatever prefix this host's `~/.tmux.conf` sets) — the prefix reaches the
client before any key reaches a pane, so it works even while an agent is displayed. An
earlier design took a root key of its own for this; it was removed once that turned out to be
true, and moving between panes has cost no agent a keystroke since.

Each pane offers only the flows it owns: the projects pane keeps *Add project* and *Resume*,
which both begin by choosing a project. The sessions and feed panes offer neither.

### The function-key row

| Shortcut | Action |
|---|---|
| F1 | Open Help. Escape returns to the previous view. |
| F2 | Open Settings in the left pane. |
| F3 | Hide or show the three right panes. |
| F4 | Show sessions waiting for your answer. Each row gives a current reason. Enter opens that session. In the other session lists, here and on the bot, such a session reads *waiting for input*. A list follows an answer within about a minute, the bot’s open Sessions page within seconds; the bot’s project page and an open detail when you open them again. |
| F5 | Refresh the current screen. From an agent, refresh the console session list and keep typing in the agent; Antigravity gets the key itself, and starts its voice dictation. Use it to check an external change before the next automatic update. |
| F6 | Open a fresh session in the displayed agent’s exact working folder, with the same project, profile and effective permissions. It acts on one press; the result names the source and folder. The original closes gracefully once the replacement has a verified empty prompt. Enter your execution command yourself. |
| F7 | Open Add Project. |
| F8 | Gracefully stop the displayed session. With Projects displayed, select a visible Sessions row first. |
| F9 | Force stop the same target after confirmation. |
| F10 | Close the console and keep the agent sessions available. |
| F11 | Terminal fullscreen, when supported by the terminal. |
| F12 | Return to Projects. |
| Alt+Left / Alt+Right | Display and focus the previous / next live session in Sessions order. The list wraps and the sidebar keeps its current layout. |

With a row highlighted in Sessions, press **i** to inspect output, **d** for details and **r**
to rename. The console status line shows the main shortcuts. F1 includes the navigation keys
and the configured prefix for native F2. A terminal emulator can reserve a shortcut before
tmux receives it.

### Width

The agent's pane is permanently narrower than a whole window — about 60% of your terminal's
width. At 200 columns that is comfortable; at 100 it is tight, and worth knowing before you
size the terminal you keep the console in.

Every command with arguments is the CLI exactly as before — `serve`, `doctor`,
`add-project`, and the rest are unchanged.

The dashboard itself, in or out of the console, is:

```bash
uv run --locked remote-agents tui
```

`remote-agents tui` carries the same session actions the bot carries, driven from this host instead
of from Telegram, and one the bot has no way to offer: it hands this terminal to a session's tmux
pane. Naming works the same way on both now: a session is named after it exists, from its own
detail, and neither surface asks for a name at launch. It reads the same private configuration the service reads, defaulting to
`~/.config/remote-agents/config.toml`, and it opens the same SQLite store, refusing a
`database_path` outside the private state directory exactly as `serve` does. It drives that store
itself, so none of what follows needs Telegram credentials or a running user service: launch,
resume, the session list, inspect, Copy Attach, rename, all three stops, and Claude Remote
Control are available with the service stopped.

The dashboard rests on the project list and reports how many projects
are available. Use the arrows and enter to choose, or press `/` and type to narrow the list one
character at a time, then enter to move back into it; the list holds the registered projects only, so a
folder appears once it is in the projects registry. Choosing a project opens its sessions: the
ones the sessions list has, then **New session**, then the earlier sessions of every agent, newest first, each
with its agent, its age and what it was about. More of them are drawn as the cursor nears the
end. The cursor rests on New session, which starts nothing by itself: it opens the agent list, which names every
curated profile and shows the blocking reason beside one that cannot be launched here; choosing
a blocked one is refused rather than attempted. Choosing an agent launches it, with no name
asked for on the way; only when another session is working in the project does it ask first whether to
share the folder or use a worktree. The agent list carries the project in its
breadcrumb and says what going through with it does: a ready launch hands this terminal to the
session's pane, or prints how to reach it. It opens with Back highlighted rather than an agent,
so a stray enter mutates nothing and reaching an agent is one arrow key. Escape is
Back, F5 re-reads whatever the screen
you are on shows without leaving it, F7 adds a project, F10 quits — inside a console that means
closing the console rather than this one pane, which is what the bar (or, in `remote-agents tui`,
the footer) says — and F1 opens
a panel naming every key. Sessions and Resume have no key of their own: they are entries in the command
palette, which `:` and `Ctrl+P` both open. The whole row is *The function-key row* above.

The footer, F1's panel and the palette list only the keys that do something where you are, and
they are one answer rather than three: each asks the position the same question. Refresh
appears only where something can be re-read, Back is absent at the project list because there
is nowhere behind it, and Resume is absent entirely on a host that wired no conversation
service. While a flow holds work you would lose — a project name or a session name being typed,
or the add-project review holding one already committed — the three jumps that leave the flow
are withheld, so a keystroke meant for somewhere else does not discard it: F7 stays drawn and
greyed, and Sessions and Resume drop out of the palette. F2 Settings is withheld with them,
though escape would have come back to the typed value intact: a commitment screen is a position
the surface has asked you to finish, and offering a way off it is the same surprise one step
quieter. The launch flow is
deliberately not among them: it holds one list choice and nothing typed, so re-picking costs
one keystroke and greying the keys would be friction with nothing behind it. F10 is deliberately
not among them: quit means leave, and an app that refuses to close until an entry is cleared
would be the worse answer. It does take unsaved work with it.

The surface has three places to say something and each one says a different kind of thing. The
header carries a breadcrumb — `Projects › infra/existing` — which is where you are and what you
chose to get there (in `remote-agents tui`; inside the console there is no header, and each
pane's title is on its border). Below it is a single line of status: what to do here,
or the result you still need, such as the attach command for a session that did not come up.
It is exactly one *sentence*, at most two rows high, and it takes no rows at all when it has
nothing to say, so the list beneath it moves only when a message appears or goes. Inside the
console the panes say nothing there at rest: the pane's title already carries the count and the
order. Anything
that did not happen — a stop that raised, an agent that cannot be launched, a project the
catalogue no longer has — is a notification in the corner instead, because it is about the
action you just took rather than about the position you are standing on, which outlives it.

A launch that raises, or one whose session never reaches readiness, leaves you on the agent
list with the cursor resting on nothing, reports the reason, and attaches to nothing. Where the session's pane may still exist, the attach
command that reaches it stays on the status line rather than expiring with the notification.

Add Project is F7. The area is a choice between the existing directories the server enumerates
under the configured development root, further restricted to those the project identity rule also
accepts; a free-form area is never accepted. The name is typed and validated before anything is
created, and Review names the area and the name before the mutation. After a create the catalogue
is re-read, so the new project is selectable without leaving the app.

After a ready launch, where the surface goes depends on where it is hosted. From a bare shell
this process is replaced by the attach command for the session it just started,
`tmux -L remote-agents attach-session -t ra-<session>:`, exactly as before. Run inside the
console, the surface instead **exchanges** that session's pane into the console's left pane
and stays alive — nothing nests, nothing is switched, and the sessions list and feed stay
beside it. Either way the store is never held open across your work: the
surface's database connection exists only for the duration of a single store operation, so
however long it stays up beside running sessions, the terminal you type into holds no standing
database handle. The project ships no tmux configuration and sets no prefix, so detaching uses
tmux's own binding: `Ctrl-b d` on a stock tmux, or the same `d` under whatever prefix this
host's `~/.tmux.conf` sets. Detaching leaves the session running and managed; it stays listed,
inspectable, and stoppable from either surface. Started from inside somebody else's tmux
client, the launch still happens but the attach is refused rather than nested, and the command
to reach the new session is printed instead. An exec that cannot happen prints the same command
and exits non-zero, so a started session is never lost.

The palette's Sessions entry lists the managed sessions. The list is the shared store's rather than this process's, so a
session the bot launched, or one a previous run of this app started, is there too; each row names
the session, its state, how long ago it started, and how full its context window is — a bar and a
percentage where the provider states a ceiling, and the bare token count where it does not, which
is the same rule the detail's own context line follows. Readiness is refreshed once as the list opens,
for the reason the bot refreshes it: a launch that failed here may have become ready since, and a
stale FAILED row sends the owner to fix something that already works. Ended sessions are left out,
because the record is kept for audit but there is nothing left to reach.

Selecting a row opens that session's detail, re-read from the store rather than carried over from
the list, because the store has a second writer and a session can be stopped elsewhere while the
list is on screen. The detail names the session and its state, and explains in one line what that
state means. It offers exactly the stops the shared policy allows from that state: Stop and close
only from RUNNING (which ends the session outright, cleaning up the pane it exited), Clean up only
from PRESERVED — now reached only by a pane that died on its own — and Force stop from RUNNING,
STOP_REQUESTED, PRESERVED, FAILED, or UNTRUSTED. An untrusted session is forceable because its
pane is live and must be endable, and force is the only one of the three that fits: a graceful
stop signals an agent listening to nothing but its own dialog, and a cleanup wants preserved
output that a session which never ran does not have. A starting session offers none, because the
domain has no stop transition out of STARTING and reconciliation is what resolves one that is
stuck. An orphaned
session depends on how it got there: one that reconciliation adopted — a running agent found with
no record of it — offers Force stop and nothing else, while one whose pane evidence was merely
ambiguous offers none, as does any record predating the column that stores the difference.

Both surfaces spell those actions the same way, from one map beside the policy that decides which
of them to offer. Claude Remote Control's two directions come from that same place, so which of
Enable and Disable a session offers is one answer both surfaces read rather than two that happen
to agree. The stops share a single row under the read-only actions, which each get a row
of their own: Telegram has no separator, so shape is the only thing distinguishing an action that
ends a session from one that reads it.

#### Codex Remote Control, for the whole machine

In the dashboard's header the terminal shows this computer's Codex Remote Control — `on`, `off`,
`connecting`, `no daemon`, `link broken` or `unreachable` — and `h` opens its row in Settings,
which says what each direction costs and toggles it on one press. Its subject is
the machine rather than a row, which is why it sits with the host facts and not on the sessions
list: turning it on enrols this host with OpenAI's relay so a paired phone can drive the Codex
sessions running here.

`P` mints a pairing code and shows it once, in a modal any key dismisses. Nothing stores it and
nothing can revoke it from here, so treat it like a password: anyone who types it into the
ChatGPT app gets control of this machine until it expires, and a phone that pairs keeps its
access afterwards. Turning Codex Remote Control off is what ends that.

**Turning Codex Remote Control on or off restarts its daemon.** A settled Codex pane
reconnects and loses its conversation, so finish what you care about first. A pane still
starting would exit, so the toggle waits for one, and a launch pressed during a toggle asks you
to launch again in a moment. Every Codex session now lives in the daemon. If one you started
before turning it on is not visible to your phone, restart it.

In Telegram the same fact appears under `Limits` in `/sessions`, and `/remote` opens the
toggle and the `Pair a phone` button. Both surfaces act on one press, and each says what each direction costs before it.

The two keys are deliberately hidden from the footer, like `d`: the bar is shared with every
inherited binding, and these act on the host rather than on whatever row the cursor is on.

#### Antigravity Remote Control

Settings has two rows for it, both off until you turn them on:

- **Antigravity Remote Control** makes this computer reachable from Antigravity's app and website, for
  whoever is signed in to your Google account. It stays on after a restart, until you turn it off. Turning
  it on can also resume old conversations that were cut off, which may run commands and use quota.
- **Antigravity sessions start connected** makes each Antigravity session started or resumed from then on
  reachable in the same way, until that session ends.

There is no pairing code. Work started from Antigravity's app is not shown here. The
[runbook](docs/operator-runbook.md#antigravity-remote-control) says how to turn both off by hand and how
to check it.

#### Keys on the sessions list

Use `a` Copy attach, `i` Inspect, `r` Rename, `c` Clean up, `m` Claude Remote Control and
`l` Rollover on the row marked `▸`. In the console, `d` opens that row’s detail.
`F8` stops the session displayed on the left. `F9` asks before force-stopping that session.
With Projects on the left, those keys target the visibly selected Sessions row. Use the
highlighted row’s detail to stop it while another session is displayed.

The standalone Sessions list also offers `s` Stop and close and `f` Force stop on the
highlighted row.

A session that has just **started** takes the cursor, so the agent you launched is the one in
front of you and the one your keys are pointed at, with no hunt down the list. A session that
**leaves the list** — it ended, from here or from Telegram — leaves the cursor and the marker on
nothing at all, which is the next paragraph.

Clean up is available on preserved rows. If the highlighted session leaves the list,
the cursor clears. Press an arrow key to select another row.

Copy attach is always offered and answers when it is chosen: a pane that is not live, or one whose
project or agent does not match, is explained rather than left out, so a dead pane cannot be
mistaken for a surface that forgot to draw the entry. Inspect output renders the captured text
through the same sanitizer the bot uses, in a scrollable pane rather than under Telegram's message
bound, and refuses output containing a NUL byte for the reason the bot refuses it: a pane emitting
NUL is not rendering text, and printing it can corrupt the terminal. Claude Remote Control appears
only on a running Claude pane as one row that acts on one press, and whose result names the
direction the pane read implied, exactly as Telegram does; the observation is stored with the session, so it holds across
a restart and across the other surface. A refused press says why on the status line and leaves
that stored observation alone. Force stop alone moves to a step of its own before anything
is issued, with Cancel first and resting under the cursor, so going through with it means
choosing a different row on purpose rather than repeating the keystroke that raised it (DEC-169).

A saved conversation is continued from its project's screen. The history there mixes every
agent that was installed on this host when the program started. A conversation one of the project's listed
sessions is known to be in is left out, since that session is a row of its own. A row carries
safe metadata only; the provider ID and the transcript
stay server-side exactly as they do in Telegram, and what the row holds is an opaque reference the
server resolves, so a stale one resolves to nothing rather than to a path. Choosing a
conversation starts it — there is no confirmation step, matching the bot, which retired its own.
A ready resume hands this terminal
to the new session's pane exactly as a launch does; one that never reaches readiness prints the
command that reaches the pane instead. Resume has no key of its own: the function-key row is
spent on what acts on a session that already exists. The palette's Resume entry goes back to the
project list, where the project to continue in is chosen.

## Scheduled sessions

A schedule starts an agent in a project at a set time and types a message into it, with nobody
at the keys (DEC-114). Choose the project, then **New session**, then **⏰ Schedule** on the
bot or **Schedule a session** on the local terminal, under the agents. Both ask the same questions in the same order:

1. **The agent.**
2. **The time** — *in 1h*, *tonight 03:00*, *tomorrow 09:00*, or a typed `HH:MM` (its next
   occurrence) or `YYYY-MM-DD HH:MM`. Times are this host's local wall-clock time, and a schedule
   keeps its local time across a daylight-saving change.
3. **How often** — once, daily, weekdays, or days you pick. There is no cron syntax.
4. **The message** to type when the session starts. It is checked as you send it, by the same
   rule a message to a running session meets: one starting with `!` is refused, and so is a `/`
   command for an agent whose command menu cannot be read.
5. **A review** with the next start time, then save.

When a schedule is due, the bot's service starts a new session (labelled `scheduled`), waits for
its input box (up to 90 s), types the message once, and tells you: *Scheduled run
started*, with the session and a button that opens it. Every run that does not happen is reported too (the runbook's
**Scheduled sessions** names the few ways a report can be lost):

- **Missed** — the service was down at the time. On restart a run up to 15 minutes late still
  starts; later than that it is skipped, and the message says how late.
- **Skipped** — one of the agent's running sessions is stopped at a usage limit, or the previous
  run of the same schedule is still working (for agents whose hooks report their turns). An agent
  with no running session is launched even when its account is at its limit, and stops at once.
- **Started, message not typed** — a dialog came up on the new session (folder trust, a rate
  limit), its input already held text, its screen was not recognised, or the agent was not ready
  in time. The session is left open for you. If the session itself ended first, the message says
  that instead.
- **Did not start** — the launch failed (with its error), or the agent never became ready.

A repeating schedule then waits for its next time; a missed run is never made up later. A
schedule never starts twice for one time, even across a restart.

**Schedules** on the bot's sessions page, and **All schedules** on any project's screen in the
terminal, list every schedule with its next start, and pause, resume or delete it. Delete acts on
one press, and the list it is pressed from names the schedule it deletes. Resuming
starts from the next time after now. To change a schedule, delete it and make it again.
Nothing fires while the bot's service is stopped; the local terminal manages schedules but never
starts one.

## Launch permissions

**Launch permissions** in Settings holds one default for each agent but Pi, shared by Telegram and the
terminal. Codex starts with **Approve for me**; the others start with **Agent's own
configuration**, which launches them as before. Saving a choice affects future managed sessions of
that agent, including scheduled starts; existing sessions keep their recorded launch preset.

| Choice | Codex | Claude and Grok | OpenCode | Antigravity |
| --- | --- | --- | --- | --- |
| Approve for me | Workspace write with automatic approval review | `--permission-mode auto` | Not offered: nothing in OpenCode reviews a request for you | Not offered: it needs a sandbox, and without one Antigravity asks and does not say so |
| Ask me | Workspace write with approval requests reviewed by you | `--permission-mode default` | Asks before edits, commands, web access, MCP tools and anything outside the project | Its own ask mode, for this session only |
| Full access | No sandbox or approval prompts; choose this option explicitly | `--permission-mode bypassPermissions` | Allows everything, including what your own rules or the plan agent deny | `--dangerously-skip-permissions` |
| Agent's own configuration | No mode is sent; Codex uses its own configuration | No argument; the agent uses its own settings | No rules are added | No argument; Antigravity uses its own settings |

OpenCode keeps **Ask me** and **Full access** on the conversation, and they replace your own rules
there. **Ask me** asks about an action you denied, so your answer can allow it; **Full access**
allows it. An "Always allow" you gave OpenCode earlier still answers for you. The choice stays when
the session is closed, also for a plain `opencode`, until the conversation is resumed here with
**Agent's own configuration**. A conversation opened with `/new` inside the pane has neither.

**Pi has no permission modes, so there is nothing to choose.** It runs with the access Pi gives: it
edits files and runs commands as you, without asking, also in a session started from your phone.
Settings says so (DEC-193). Its question about trusting a project limits none of that.

A choice an agent has no equivalent for is not offered, and its row says which. Codex is told by
its daemon after launch, so a running Codex session can be changed from its detail. The other
agents are told once, when they start.

The settings live in remote-agents' `config.toml`:

```toml
[codex]
default_permissions = "approve_for_me"

[permissions]
claude = "ask"
cursor-agent = "provider_default"
```

The closed values are `approve_for_me`, `ask`, `full_access` and `provider_default`. An absent
`[codex]` key uses `approve_for_me`; an absent `[permissions]` key uses `provider_default`; an
invalid value or an unknown agent is refused. Neither surface changes an agent's own configuration
or hook trust.

On the bot, the agent list under New session has an optional permissions control for each agent but
Pi. Choose there to override one new session of that agent, or leave the normal launch unchanged.
Cancel saves nothing. The console's list has no such control: a session started there takes the
default from Settings. A project's history has none either: a session resumed from it takes
the current default. A restart or a rollover keeps the preset of its source session; a new
Settings default does not replace that snapshot. A legacy session with
no recorded preset uses the current default for its next process. Resuming an already running
conversation attaches only after its live or preserved pane and ownership are verified. If the
pane cannot be verified, resuming shows a hold and starts nothing; its existing preset stays intact.

Session detail shows the **requested launch preset**. Native permission controls inside the agent
remain available; remote-agents does not observe those later edits or claim that its snapshot
is the current native policy. See [the exact mappings and qualification limits](docs/profile-compatibility.md#permission-presets)
and the [continuation contracts](docs/workflows/session-continuation.md).

## Session rollover

A managed Claude, Codex, OpenCode, Grok Build, Pi or Antigravity session can hand work to a
fresh session at a plan gate.
Turn on *Roll over to a fresh session on handoff* in Settings to allow this. **Rollover now**
asks the workflow to hand off at its next gate; it does not interrupt a turn.

A compatible planning writer can name the destination repository, branch, plan and task.
The service resolves that folder to one registered project or recorded worktree and freezes
the destination with the source session's permission preset. A successor belongs to that
**destination project**, including when the plan files live in a separate records folder.
A changed, removed, unregistered or ambiguous destination receives a named refusal and keeps
the old session. A later folder report or Settings change cannot redirect an open handoff.

The successor waits for any folder-trust question, then receives its agent's adopt command:
`/planning:executing-plans --adopt-handoff <id>` for Claude and for Grok Build,
`$planning:executing-plans --adopt-handoff <id>` for Codex, the plain-text
`run the executing-plans skill with --adopt-handoff <id>` for OpenCode,
`/skill:executing-plans --adopt-handoff <id>` for Pi, or
`/executing-plans --adopt-handoff <id>` for Antigravity, with the explicit source-root locator.
The old session stops gracefully only after the successor accepts and the old pane is idle.
An interrupted launch with an unknown result holds for inspection; it never starts a second
pane to guess what happened. A verified workflow-finished signal clears only its matching
outstanding request and starts or stops no session.

A session that runs no plan can still move to a fresh one: **Rollover with a note**, on a
running Claude, Codex, Grok, OpenCode, Pi or Antigravity session, asks the idle agent to write a short handoff
note, starts a fresh session of the same agent in the same folder, types it the note's path, and stops the old
session once the new one has finished its first turn. It needs no switch: the press is the
consent. The service types only its two fixed sentences, never the note's words.

Each of the six needs the planning plugin, built from `planning/` in this repo.
Cross-project destinations require a
reader advertising protocol v2; existing sessions keep the capability advertised at launch.
The reader still supports v1 and rejects the retired protocol identity. Grok Build, behind
`cursor-agent`, rolls over with the plugin's Grok host; a `cursor-agent` session whose program was never verified does not roll
over. A fresh Codex conversation without an independent managed
conversation binding remains unsupervised, including its first cross-repo writer call; the
service never falls back to the shared daemon's starter identity.

A project's history includes appropriate persisted outside-folder conversations from ended
sessions as well as the project and its surviving worktrees. A resume retains the original project
association and folder, and takes the current permission default. Root changes or an unavailable existing pane produce a refusal or
visible hold. Source checks and the observed native Codex resume/hold route do not establish
the full native-provider, restart or Telegram acceptance matrix. See the
[continuation contracts](docs/workflows/session-continuation.md) and
[qualification and later reader-first installation](docs/profile-compatibility.md#continuation-routing-and-qualification).
Production installation remains a separate operator action.

## Worktrees

A second session on a project can work in its own git worktree instead of sharing the project's
folder. **When it is offered:** only when another session on that project is starting, running,
untrusted or being stopped, and only when the project folder is the top of a git repository (a
project that is a subfolder of its repository is never offered it). Then the launch asks
*Shared folder* or *Own worktree* — two buttons on the bot, a choice screen in the terminal
(Escape launches nothing). A lone session, a project outside git and every scheduled launch
start in the shared folder exactly as before.

**Where it lives.** *Own worktree* cuts a branch `ra/<first 8 of the session id>` at the main
checkout's current commit and checks it out in
`~/.local/state/remote-agents/worktrees/<project>/<session id>/`, outside your dev root so it is
never listed as a project. The session's pane starts there; a resume of its conversation and a
rollover successor reuse the same folder. remote-agents creates the branch and the folder and
never merges anything: merging the branch is yours.

**What it copies.** A fresh worktree holds every tracked file. Files you keep out of git are
copied from the main checkout when present and untracked — by default `CLAUDE.md`, `AGENTS.md`,
`.claude/settings.local.json` and `.claude/vault-context.md`. Change the list, or give one
project its own, in `config.toml`:

```toml
[worktrees]
copy = ["CLAUDE.md", "AGENTS.md", ".claude/settings.local.json", ".claude/vault-context.md", "docs/local-notes.md"]

[worktrees.projects]
"/home/you/dev/web" = ["CLAUDE.md", "docs/local-notes.md"]
```

A project's own list replaces the default for that project only. Absolute paths, `..`, and
anything naming git's state or a secret (`.git`, `.env`, `.env.*`, `.envrc`, `.netrc`, `.npmrc`,
`.pypirc`, `*.pem`, `.venv`) are refused when the file is loaded, and a symlinked file is never
copied. Nothing is trusted on the agent's behalf (DEC-016): Codex and Claude inherit the main
repository's folder trust in its worktree. **Grok has not been measured there**: if it asks,
answer it once, as for any new folder — the bot's trust row, or the dialog in the agent's own
pane in the terminal.

**When it goes away.** The bot's service looks every minute and removes a worktree, and its
branch, only when all of these hold:

- the session, and every session that resumed or took over in that folder, has ended, and no
  rollover is still open for any of them;
- the worktree was cut from a branch (not a detached HEAD), its branch is merged into that
  branch, and so is every commit its own refs and reflogs still reach — a commit you reset
  away or made on a detached HEAD keeps it;
- `git status` lists nothing in it except the copied files, each byte-for-byte as copied.
  Ignored files count: a worktree where an agent made a `.venv`, `node_modules` or build output
  is kept as `dirty`, because `worktree remove` would delete them without asking.

It never forces: git's own unforced `worktree remove` and `branch -d` do the work, and a
refusal leaves the folder. Anything else is kept, and `remote-agents doctor` lists every
worktree not yet removed as `path · branch · reason` (`unmerged`, `not on its branch`, `dirty`,
`in use`, `detached base`, `removable` — the next pass takes it — or a `git:` / `fault:` reason).

**Removing a kept worktree by hand.** Merge or keep what is in it first, then from the main
checkout:

```bash
git -C <project> worktree remove <worktree path>
git -C <project> branch -d ra/<id>
```

Neither is safe by itself: `worktree remove` refuses modified or untracked files but **deletes
ignored files without asking** (`.env`, `.venv`, build output, a gitignored copy), and
`branch -d` judges "merged" against the main checkout's current branch. Look with
`git -C <worktree path> status --ignored` and `git log <base>..ra/<id>` first. `--force` and `-D`
are yours to choose after that.

**The git line.** Every session's detail shows a `git` line — for a worktree, its branch and its
own changes since its branch and its base branch last met, so merging or rebasing the base in
does not count the base's commits as its own (`ra/3f2a1b2c · 6 files +182 −74 · 2 ahead ·
dirty`); its unchanged copies are not dirt. For a shared folder it is the whole checkout,
prefixed `checkout:`, since every session there shares it — for a project that is a subfolder
of its repository, the whole repository. Each row in the session list carries a short `±6` when
tracked files changed, or a bare `±` when only untracked ones did; on a shared folder that mark
is the checkout's, not the session's own. It is dropped first when the row is narrow. The line
is read on each render (the terminal's row marks every minute), bounded at two seconds, and
never stored. No line means no git, a repository with no commit yet, a read past its bound, or a
folder that is gone. Once a worktree's branch is merged into its base, the two meet at its tip,
so a merged worktree reads clean.

## Creating a project

A project can be created from this host, with the command below or with F7 in the local
terminal surface, or from Telegram. Every surface runs the same validated use case and the same
append-only registry write:

```bash
uv run --locked remote-agents add-project --area infra --name new-thing
```

In Telegram, Add Project offers the area as a choice between the existing directories the server
enumerates under the configured development root; a free-form area is never accepted. The project
name is typed when the screen asks for it and is validated before anything is created or written, and
Review names the area and the name before the mutation happens. Cancel returns to the
project list — the screen Add Project is offered from — without a mutation.

Area and name must each be lowercase letters, digits, and single hyphens, 1 to 64 characters. The
project is created at exactly one area directory below the configured `dev_root`, so no other
location can be targeted, and an existing directory is never replaced.

The registry write appends one `{path, name, area, enabled, added}` entry and nothing else. The
existing bytes of the registry named by `registry_path` are kept as an exact prefix rather than
rewritten in bulk, which is what the portfolio tooling's drift detection expects of any writer.
The write is serialized by an exclusive lock that covers cooperating writers only, so a concurrent
hand edit is not protected. The extended document is re-parsed before it is published, and
publication is atomic; a registry that does not already read cleanly is not extended, nor is one
whose shape a block append cannot extend, such as an empty flow-style `projects: []` list, and a
symlinked registry is written through rather than replaced. A canonical path the registry already
holds is refused, including one held by a disabled entry. If the registry write fails, the created
directory is removed, so the registry never holds an entry for a directory that is not there. A
removal that itself fails is reported rather than hidden, leaving an unregistered directory behind.

A project created from Telegram is selectable there immediately, because the bot re-reads the
catalogue after the mutation. One created with the command line or the local terminal surface
lands in a separate process, so a running bot does not see it until it re-reads: press Projects
on the keyboard, which re-reads the catalogue on entry. No registry field
outside that closed schema is written, and neither surface can edit or remove an entry that
already exists.

## Curated profiles and recovery

This host enables only six fixed interactive profiles. Their installed versions are
operator-managed and reported for diagnosis, not used as a launch gate. Check the current
machine's non-secret profile record with:

```bash
uv run --locked remote-agents doctor --profiles --json | python -m json.tool
```

The command reports `AVAILABLE` when the executable is present. A version probe is informative
only: local updates remain launchable and each launch must still reach its profile's readiness
state. A missing executable is `BLOCKED`; one blocked profile does not affect the others.

**Pi needs your own login first.** Start `pi` in a terminal, type `/login` and choose a provider. Until
then a Pi session opens on its prompt box and answers a message with *No API key found*.

**Antigravity needs your own login first.** Start `agy` in a terminal, sign in and accept its terms.
Until then a session stops on those pages, which only you can answer. Sessions started here run apart
from Antigravity's shared server (`--no-server`), and turn on its context mark for themselves alone.

The full doctor command reads only the private credential-file boundary, not its values. It
reports the core registry, SQLite store, fixed tmux command, active user service, Telegram
credential-file boundary, and every profile together; `healthy` is true only when all are ready.

A launched pane gets a small, fixed environment: `HOME`, `LANG`, `LC_ALL`, `PATH`, `TERM`,
`COLORTERM`; the login-session variables `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`,
`DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `SSH_AUTH_SOCK` when the launching process has them
(DEC-158); and Pi's non-secret continuation switches `PI_PLAN_CONTINUE`,
`PI_PLAN_CONTINUE_MAX`, `PI_PLAN_CONTINUE_HOOK_TIMEOUT` when set — and nothing else — because
the fixed runner `exec`s the agent with exactly that mapping rather than adding to what it
inherited. For a console started from a shell, export those switches in that shell before
starting the console; if its `tmux -L remote-agents` server is already running (the normal state
beside the bot), also set them on it with
`tmux -L remote-agents set-environment -g PI_PLAN_CONTINUE 1` (and likewise for
`PI_PLAN_CONTINUE_MAX` and `PI_PLAN_CONTINUE_HOOK_TIMEOUT`), then run
`remote-agents console close` and re-enter the console from the exporting shell. Keeping the
export in that shell covers the case where closing the console ends the server and re-entry
starts a fresh one with the shell's environment. For the bot service on Linux (systemd), set
them in the systemd user environment: put them in `~/.config/environment.d/*.conf` and run
`systemctl --user daemon-reload` (durable), or use
`systemctl --user set-environment PI_PLAN_CONTINUE=1` (temporary until the user manager is
replaced, such as logout or reboot), then `systemctl --user restart remote-agents.service` and
launch a new session. On macOS the LaunchAgent carries only `PATH` by design, so those switches
are not passed to bot-launched sessions; launch Pi from a console prepared by the console steps
above instead. `TERM` is
guaranteed rather than merely passed through: the daemon has no controlling terminal and so no
`TERM` of its own, and an agent handed no `TERM` renders monochrome, which is why a session
launched from Telegram used to look different from the identical session launched from the local
surface. Absent or `dumb`, it becomes `xterm-256color`. `COLORTERM` is passed on when the
launching process has one and never invented, since a truecolour claim is the terminal's to make.

See [the compatibility matrix and dedicated-socket recovery commands](docs/profile-compatibility.md).
