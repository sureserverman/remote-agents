# Configuration

planning works with no configuration at all. Plans, design and architecture docs, the
backlog, the decision register and the maturity checklist then live in the repo, under
`docs/`. Everything on this page is opt-in.

## The default: records in the repo

With no config file, or a config without `records_resolver:`, a project's **records home**
is `<repo>/docs/`. The skills warn once that records go to the repo and carry on.

## Moving records elsewhere: a records resolver

A **records resolver** is an external command that tells planning where a project's
records home is: a notes folder, a shared drive, a folder per client. planning never
knows what the other place is. The full contract (arguments, exit codes, timeout,
`--for-write`, `--decision-registers`, edge cases) is
[records-resolver.md](records-resolver.md).

Set it in the config file:

```yaml
records_resolver: [python3, ~/tools/my-resolver.py]
```

The value is a non-empty list of argv strings; anything else stops the skills (exit 2).
`~` is expanded in each element. An element that contains `/` must then be an absolute
path (exit 2 otherwise); an element without `/` is passed as written, and the first one,
the command, is looked up on `PATH`. Reading a config file needs PyYAML; without it the
skills stop (exit 2) rather than guess.

## Where the config file is found

The first that is set wins:

1. `$STAGED_PLANNING_CONFIG` — surrounding whitespace is stripped, and a blank value counts
   as unset. It must be an absolute path (`~` allowed); a relative one stops the skills
   (exit 2). A value naming a file that does not exist stops the
   skills (exit 2): a named config is a configured one, so it never falls back to the repo.
2. `$XDG_CONFIG_HOME/staged-planning/config.yaml` — `XDG_CONFIG_HOME` defaults to
   `~/.config`, and a relative value is ignored, as the XDG spec requires.

To see where a project's records go:

```bash
python3 <plugin>/lib/records_home.py --project <repo>
# prints the records home; exit 0 = a resolver's home, 3 = the repo's docs/, 2 = unreachable
```

## Environment variables

| Variable | Effect |
|---|---|
| `STAGED_PLANNING_CONFIG` | The config file to read (level 1 above). |
| `XDG_CONFIG_HOME` | Base of the default config location (default `~/.config`). |
| `STAGED_PLANNING_CHECKOUT` | A checkout of this plugin's repository. When set, a script running from an older cached copy of the plugin prints one warning line. |
| `STAGED_PLANNING_NO_STALE_WARNING` | Set to `1` to silence that warning. |

## Host setup and trust: user-visible differences

A fresh setup differs by host, even though every host loads the same skills, roles and
core scripts from one built package:

| Host | Fresh setup | Trust or permission step | Disable or remove |
|---|---|---|---|
| Claude Code | `claude plugin marketplace add sureserverman/remote-agents`, then `claude plugin install planning@staged-planning` | None beyond the plugin manager's install | Through Claude Code's plugin manager |
| Codex | `codex plugin marketplace add sureserverman/remote-agents`, then `codex plugin add planning@staged-planning` | Trust each hook in `/hooks`; trust again after an update that changes a hook | Through Codex's plugin manager |
| Grok | `grok plugin marketplace add sureserverman/remote-agents`, then `grok plugin install planning@remote-agents --trust` | `/hooks-trust` in each project, or start with `--trust`; project folders already need trust for hooks | `grok plugin uninstall planning` |
| OpenCode | `opencode plugin add 'github:sureserverman/remote-agents#v<version>::path:planning/packages/opencode'` | Allow an external records home with `permission.external_directory` in `opencode.json` | `opencode plugin remove` with the same specifier |
| Antigravity | `agy plugin install <clone>/planning/plugins/antigravity/planning` | Approve pending hook review only for the installed `planning` package | `agy plugin disable planning`, `agy plugin enable planning`; to remove, `scripts/statusline-install.py --remove` if you installed the status line, then `agy plugin uninstall planning` |
| Pi | `pi install git:github.com/sureserverman/remote-agents@v<version>` (7.0.0 or later); for one project add `--local --approve` | Global installs need no project trust; project-local packages and resources load only after `--approve` or the host trust prompt | `pi remove git:github.com/sureserverman/remote-agents`, or remove the entry from `.pi/settings.json` for project scope |

**Upgrading and pinning.** On Pi, repeat the install command with the newer tag; Pi stays on
the tag it was given. On OpenCode, remove the old specifier, then add the newer one.
Elsewhere, update the clone, then repeat the host's install command (or
use the host's plugin update route, such as `claude plugin update
planning@staged-planning`). Check the loaded version with `agy plugin list --json`,
`/planning-diagnose` on Pi, or the host's list command. Grok's documented upgrade is to
`grok plugin uninstall planning` and install again because its copy otherwise reports
already live. Pin the host CLI versions tested by this release: Antigravity 1.6.4, Pi
1.11.0, Claude Code 2.1.288 or later (the progress band tests pin 2.1.303), and OpenCode 2
(OpenCode 1 stays on 3.1.1). No role definition pins a model or effort; choose the model
in the host's own settings. For Lockfiles and build artifacts, the committed package is
one per host and is rebuilt exactly from `core/` and `hosts/<host>/`; do not hand-edit a
generated output.

**Fallback when a host surface is unavailable.** Hooks fail open (allow the stop, or show
no card) until they are trusted or configured; this is deliberate. The manual routes
remain available on every host:

```bash
python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>
python3 <planning-plugin>/skills/executing-plans/scripts/context-usage.py --limit <n>
python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --json
```

Handoff envelopes (`checkpoint`, `verify`, `accept`) work without a supervisor; the
supervisor route reads `$PLANNING_SUPERVISOR_ID_CMD`. On Antigravity, opt into
continuation with `$ANTIGRAVITY_PLAN_CONTINUE=1` (or the `$AGY_PLAN_CONTINUE=1` alias) and
set `$ANTIGRAVITY_PLAN_CONTINUE_MAX` if the default 3 is not wanted. On Pi, opt into
continuation with `$PI_PLAN_CONTINUE=1` and optional `$PI_PLAN_CONTINUE_MAX` or
`$PI_PLAN_CONTINUE_HOOK_TIMEOUT`. Antigravity can display a bundled status line after
`python3 <planning-plugin>/scripts/statusline-install.py --install`; `--preview`,
`--status`, `--chain` and `--remove` inspect, preserve or remove it. Pi mounts its widget
above the editor in interactive mode and prints plain text in RPC, print and JSON modes;
its `/plan-view` pane is interactive-only and falls back to plain text when headless.

**The whole plan beside the chat.** OpenCode, Pi and Codex can also show every stage and
task of the plan in flight, and follow the run:

- **OpenCode:** `/plan-view`, or a click on `[ Plan ]` at the end of the bar's first row,
  opens and closes a panel. It needs an open session. The prompt
  keeps the keyboard: `Ctrl+X`, then `→` moves it to the panel, where the arrow and page keys
  scroll and `q` closes. In a terminal narrower than 108 columns the panel fills the screen
  and has the keyboard. An OpenCode build with no session panels has no such command and
  no button.
- **Pi:** `/plan-view`, or a click on `[ Plan ]` at the end of the bar's first row, opens
  and closes a pane beside the editor, which keeps the keyboard;
  `/plan-view focus` moves the keyboard to the pane and Esc moves it back. In a terminal
  narrower than 100 columns it opens as a centred overlay that holds the keyboard until Esc.
  The button is there in Pi's fullscreen mode, its default. With `--tui-mode regular` the
  terminal keeps the mouse, so the bar has no button and `/plan-view` is the way in.
- **Codex:** the plan is a Markdown file, `plan-view.md`, shown in Codex's sidebar. Codex
  lists the file once the chat has linked it, which a run's first report does: press
  `Ctrl+X`, then `t`, move down to the file and press Enter. In any other session ask Codex
  to show the plan; the tab it opens is a snapshot until you press `Ctrl+X`, then `s`, then
  Enter. The sidebar sits beside the chat from 100 columns. The file follows the run only
  while **Plan progress** is picked in `/statusline`.

On both hosts a bar narrower than 24 columns has no button.

**The bar's colour tells the hosts apart.** The filled cells of the progress bar have one
colour per host:

| Host | Filled cells |
|---|---|
| Claude Code | green `#008c2f` |
| Codex | cyan `#168191` |
| OpenCode | orange `#c8590f` |
| Pi | violet `#8b5bd6` |
| Grok | grey `#767676` |
| Antigravity | blue `#1a73e8` |

Every other colour means the same on every host: the task marker and `✔` are green, a
blocked gate is red, a warning is yellow, a running gate is purple and the running plan's
name is cyan. The colour is not a setting: every package but Claude Code's, which has the
renderer's own green, carries it in `skills/executing-plans/scripts/bar-colour.txt`, and an
upgrade writes that file again.

**IDE distinctions.** The Antigravity CLI and its standalone IDE are separate loader
surfaces for the same built plugin package. The isolated CLI installation and its
`--check-built` sweep are exercised offline; opening the package in an IDE window and
confirming its native approvals is a separate compatibility observation and is not
assumed from the CLI result. Pi's renderer is also surface-dependent: the widget and the
`/plan-view` pane exist in the TUI, while headless RPC/print/JSON output contains no widget or terminal escapes.

## Coexistence with other plugins and integrations

Keep one installed copy of `planning` per host. A second copy from another marketplace,
or a copy that declares no identity, is reported as a duplicate by the repository's
status check; it can shadow skills or load the same hooks twice:

```bash
python3 planning/scripts/host-status.py --host <host> --expect planning@staged-planning \
  --forbid planning@example-market,planning@local
```

- **Shared records and worktrees.** Records live in the resolved records home (the
  repo's `docs/` by default), and execution state lives in the repo's private `.claude/`
  folder. Multiple hosts run against the same checkout share those records by design;
  keep the single per-host rule above. Do not copy `plan-state` pointers between
  worktrees or configure two hosts to write one project's records at once.
- **Name collisions.** A user's own skill or command with the same name is kept: Pi
  reports the skipped copy when the first listed package wins a skill name, and OpenCode
  reports the plugin file that a user config replaced. Grok also discovers plugins under
  `~/.claude/plugins/`, so installing both builds there creates a duplicate copy. A
  project-local Pi package stays inactive until trusted. Antigravity may leave new hooks
  in pending review; approve only the package you installed. Uninstalling one integration
  preserves unrelated settings and records.
- **Local design fixture and connector inspection.** The repository includes a small
  synthetic local handoff pack at `planning/docs/workflows/fixtures/local-design-pack`. Import it
  into a new destination without writing to the source:

  ```bash
  python3 <planning-plugin>/scripts/design-intake.py \
    --source planning/docs/workflows/fixtures/local-design-pack --dest <new-destination> --json
  ```

  The import validates the pack, copies only regular files read-only and records a
  `handoff-import.json` snapshot with `connector: null`. To see whether a connector is
  actually exposed by the installed host, run the probe and report what it returns:

  ```bash
  python3 <planning-plugin>/scripts/design-intake.py --probe-connector --json
  ```

  An unavailable or unlisted connector is expected; there is no assumption it exists.
  Generic MCP support is not a design connector, and Claude Design access is not claimed.
  Only a connector the host actually reports may be used for a connected import; when
  none is reported, local pack intake is the whole supported route.

## Compatibility with 5.x

The four established hosts keep their 5.x setup paths and their shared core skill,
records, progress and handoff formats; the Antigravity and Pi builds are additive hosts
built from the same core. Plans written in an earlier format are brought forward through
the `migrating-plans` skill, which inspects first, snapshots before writing and verifies
after. Existing plans carrying extra fields from older releases keep running as before.

