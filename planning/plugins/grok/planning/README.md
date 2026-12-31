# planning (Grok Build)

An eleven-skill pipeline (v7.1.0) that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages end
in runnable checks, execute it Red-Green with honest gates and code review, and keep a
backlog and decisions. This is the Grok Build build of the plugin. Invoke a skill by its
bare name (`/executing-plans`), or as `/planning:<skill>` when another skill has that name.

## Installation

Add the marketplace and install the plugin:
```bash
grok plugin marketplace add sureserverman/remote-agents
grok plugin install planning@remote-agents --trust
```

From a clone, install the build folder itself. Grok names a local install after its
folder, so install it from a folder called `planning`:
```bash
grok plugin install <clone>/planning/plugins/grok/planning --trust
```

That install is a copy. After a `git pull`, run `grok plugin uninstall planning` and install
it again: `grok plugin update` reports "already live" and leaves the old copy (Grok 2.0.15).

Trust each project folder you plan in. In a folder you have not trusted, Grok asks, and
holds the plugin's hooks back until you do; the planning hook is what keeps a run going. Run `/hooks-trust` once in the project, or start Grok there with
`--trust`.

## Skills

| Skill | For |
|---|---|
| `/brainstorming` | a validated design before non-trivial work |
| `/architecting-projects` | researched architecture options and an approved choice |
| `/planning-projects` | a plan of the right size: Direct, Light, Standard or Master |
| `/executing-plans` | running a plan through Red-Green loops and stage gates |
| `/applying-design-handoff` | reproducing a local design handoff pack |
| `/honest-gates` | integrity rules for any check, gate or done claim |
| `/backlog` | the deferred-work register |
| `/decisions` | the decision register and its reasons |
| `/workflow-spec` | behavior contracts and regression audits |
| `/project-maturity` | the ship-readiness checklist |
| `/migrating-plans` | an old plan brought to the current format, done work kept |

The agents are `planning:code-reviewer`, `planning:architecture-researcher` and `planning:design-handoff-reproducer`. They carry no
model, so each runs on the model of the session that spawns it.

## Hooks

- **plan-continue** (Stop). While a plan is in flight it continues a stop the run did not
  record: a blocker recorded with `plan-state.py set-blocker`, a finished run (unless
  only its master plan's close-out is left), a measured handoff and stale state end the turn. It is opt-in per session: start Grok with
  `GROK_PLAN_CONTINUE=1`. `GROK_PLAN_CONTINUE_MAX` caps continuations with no movement.

## The progress bar

`/planning:statusline install` writes `[ui.status_line]` in `~/.grok/config.toml`: your
own row first, then one bar per plan under it. A plugin cannot set that row itself, and
wiring is global and one-time. `status` reports what is wired, and `remove` takes it out.
The same row gives the gate's context check its figure. Where Grok does not redraw the row
mid-turn, or in a headless run, which has no row, that check answers `unknown`, and an
`unknown` never stops a run.

## Where artifacts live

Records live in the project's records home: the repo's `docs/` when nothing is configured,
or wherever a configured records resolver says. Every skill asks `lib/records_home.py`; an
unreachable records home stops the skill and creates nothing. Plans go to
`<records home>/plans/`, the backlog to `<records home>/backlog.md`, decisions to
`<records home>/decisions.md`, and the live execution state to
`<repo>/.claude/plan-progress.json` (private, gitignored).

## What differs from the Claude Code build

There is no band or plan pane. A design handoff is read from a local export only. Grok
also discovers plugins under `~/.claude/plugins/`; with the Claude Code build installed as
well, Grok 2.0.15 lists only this one, which is written for Grok's tool names and payloads.
The repository's `docs/host-matrix.md` lists every feature's status on each host.

## License

MIT
