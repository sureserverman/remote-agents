# staged-planning

The `planning` plugin for coding agents. It turns a vague idea into executed work:

- **brainstorming** asks only what it cannot infer, in batches, until the design holds;
- **architecting-projects** compares researched architecture options;
- **planning-projects** writes a staged plan, and every stage ends in a gate of runnable checks;
- **executing-plans** drives each task Red-Green, runs the gates, and dispatches reviews;
- **honest-gates** keeps a "green" claim tied to a command that really ran.

Around those, `backlog`, `decisions`, `workflow-spec` and `project-maturity` keep each
project's records, and `migrating-plans` brings a plan from an earlier version up to date.

It needs nothing set up. Plans and the other records go to `docs/` in the repo. Keeping
them somewhere else is opt-in, through a records resolver: see
[docs/configuration.md](docs/configuration.md).

## Install

### Claude Code

```bash
claude plugin marketplace add sureserverman/staged-planning
claude plugin install planning@staged-planning
```

On Claude Code 2.1.288 or later the plugin also draws plan progress as a band above
the prompt; its tests are pinned to 2.1.303. Elsewhere, `/planning:statusline` puts the
bar in the status line. How the other hosts show the plan is in
[docs/configuration.md](docs/configuration.md), and what each one supports is in
[docs/host-matrix.md](docs/host-matrix.md). Claude Code does not auto-update a
third-party marketplace: take a new release with `claude plugin update planning@staged-planning`.

### Codex

```bash
codex plugin marketplace add sureserverman/staged-planning
codex plugin add planning@staged-planning
```

Codex asks you to review a plugin's hooks before they run: open `/hooks` in Codex and trust
the planning ones. A Codex plugin cannot ship agent roles; `plugins/codex/planning/README.md`
gives the command that copies them into your Codex home.

### Grok

```bash
grok plugin marketplace add sureserverman/staged-planning
grok plugin install planning@staged-planning --trust
```

Grok holds a plugin's hooks back in a project folder you have not trusted: run
`/hooks-trust` once in each project you plan in, or start Grok there with `--trust`.
`/planning:statusline install` puts the bar in Grok's status row. Invoke skills by their
bare names (`/executing-plans`, `/backlog`). Agents run on the session's model.
`plugins/grok/planning/README.md` covers the rest.

### OpenCode

```bash
opencode plugin add 'github:sureserverman/staged-planning#v7.0.0::path:packages/opencode'
```

OpenCode keeps its own copy of that release and adds one entry to the `plugins` array of
`~/.config/opencode/opencode.json`. To upgrade, run `opencode plugin remove` with the old
specifier, then add the newer tag: adding alone leaves both. That one entry loads the skills, agents, commands and the TUI's progress bar. It needs
OpenCode 2; on OpenCode 1, stay on 3.1.1 (commit `d94b800`). OpenCode does not trigger
a skill reliably from prose, so name the one you want ("use the planning-projects
skill"). If your records live outside the repo, `opencode run` refuses to write there,
and still exits 0, until `opencode.json` allows that folder:

```json
{ "permission": { "external_directory": { "/absolute/path/to/records-home/**": "allow" } } }
```

### Antigravity

```bash
agy plugin install <clone>/plugins/antigravity/planning
```

Tested on agy 1.6.4. Check what loaded with `agy plugin list --json`. The plugin is
enabled by default; `agy plugin disable planning` / `agy plugin enable planning` toggles
it. To remove it, run the plugin's `scripts/statusline-install.py --remove` if you installed
the status line, then `agy plugin uninstall planning`. Approve pending hook review only for
the installed `planning` package. The same built package is the Antigravity IDE target;
the CLI install and the IDE loader are separate surfaces. See
[docs/configuration.md](docs/configuration.md) for the opt-in status line, continuation
and coexistence details.

### Pi

```bash
pi install git:github.com/sureserverman/staged-planning@v7.0.0
```

Pi keeps its own clone at that release and stays on it. To upgrade, run the command again
with the newer tag; `pi list` shows what is installed, and
`pi remove git:github.com/sureserverman/staged-planning` removes it. Tested on Pi 1.11.0;
later releases are unverified. For one project, add `--local --approve`; project-local
packages load only after trust. Skills are invoked as `/skill:<name>`, and `/planning-diagnose` reports the
loaded version and helper reachability.

### Moving from the old address

Before 7.0.0 the plugin had a repo of its own, `sureserverman/staged-planning`. From a clone
of this repo, `bash planning/scripts/switch-install-address.sh` shows what each host has;
`--to new` adds the commands that move it, and `--to new --apply` runs them. `--to old`
goes back.

`v7.0.0` is the first tag of this repo that carries the plugin. OpenCode reports the package
missing at an older one. Pi does not: it prints `Installed` and loads no planning skill. If Pi
has no `/planning-diagnose` after an install, the tag is too old.

## Use

Start with `/planning:brainstorming` or just ask for a plan ("plan this", "break this
down"). Run a saved plan with `/planning:executing-plans <plan file>`. The skills hand
off to each other; `core/README.md` describes each one in full. The captured user
workflows and host-specific guide differences are in
[docs/workflows/README.md](docs/workflows/README.md) and
[docs/configuration.md](docs/configuration.md); per-host feature status is in
[docs/host-matrix.md](docs/host-matrix.md).

## Repository layout

- `core/` — the host-neutral skills, agents, hooks and scripts;
- `hosts/<host>/` — what one host adds or overrides;
- `build/build.py` — builds one host's package from those two: `plugins/<host>/planning/`
  for Claude Code, Codex and Grok, `packages/opencode/` for OpenCode. The output is
  committed, and `build.py --host <host> --check` fails if it is stale;
- `scripts/host-install-check.py --host <host> --isolated` — installs a build into a
  throwaway home and checks what the host loaded;
- `scripts/run-tests.sh` — every suite and repo check, run over the sources.

## License

MIT — see [LICENSE](LICENSE).
