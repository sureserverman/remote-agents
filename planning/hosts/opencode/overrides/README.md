# opencode-staged-planning

An eleven-skill pipeline (v7.1.0) that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages end
in runnable checks, execute it Red-Green with honest gates and code review, and keep a
backlog and decisions. This is the OpenCode build of the planning plugin, one npm package.

## Installation

This package needs OpenCode 2. Install a release from Git; `<version>` is the one this
README's first line names, or a newer one:
```bash
opencode plugin add 'github:sureserverman/remote-agents#v<version>::path:planning/packages/opencode'
```

OpenCode keeps its own copy of that release and adds the specifier to the `plugins` array of
`~/.config/opencode/opencode.json`. For one project alone, write the same specifier into the
`plugins` array of an `opencode.json` at the project's root. To upgrade, remove the old one
first, because adding a newer tag leaves both:
```bash
opencode plugin remove 'github:sureserverman/remote-agents#v<old>::path:planning/packages/opencode'
opencode plugin add 'github:sureserverman/remote-agents#v<version>::path:planning/packages/opencode'
```
An entry from before 7.0.0 names another repo: remove it by the specifier `opencode.json` holds.

Naming the folder of a clone instead also loads, but then every session runs whatever that
folder holds at the time: keep that for trying a change.

That is the whole install: the one entry loads the skills, agents, commands and the
progress bar. On OpenCode 1, stay on staged-planning 3.1.1 (commit `d94b800`).

The plugin registers its own skills, agents and commands when it loads: each
`skills/<name>/SKILL.md`, each `agents/<name>.md` and each `commands/<name>.md`. OpenCode
applies your own config and files after the plugin, so a name you already define keeps
your copy, and the plugin names the file of its own that was replaced, once, on stderr.
Nothing is copied into `~/.config/opencode`, `~/.claude/skills` or `~/.agents/skills`.

OpenCode also lists skills from `~/.claude/skills` and `~/.agents/skills`. On OpenCode 1,
with one skill name in those two and `~/.config/opencode/skills`, only the latter copy
was listed and served; the others were hidden without a warning (not re-measured on 2). Which of
this package's copy and a same-named copy in those roots OpenCode serves is not measured,
so keep no skill of the same name there.

## Invoke skills by name

OpenCode's matching of a request to a skill description is unreliable, so name the skill:
"use the `planning-projects` skill to plan this", "run `executing-plans` on
`docs/plans/<plan>.md`". Every skill's description says so too.

| Skill | For |
|---|---|
| `brainstorming` | a validated design before non-trivial work |
| `architecting-projects` | researched architecture options and an approved choice |
| `planning-projects` | a plan of the right size: Direct, Light, Standard or Master |
| `executing-plans` | running a plan through Red-Green loops and stage gates |
| `applying-design-handoff` | reproducing a local design handoff pack |
| `honest-gates` | integrity rules for any check, gate or done claim |
| `backlog` | the deferred-work register |
| `decisions` | the decision register and its reasons |
| `workflow-spec` | behavior contracts and regression audits |
| `project-maturity` | the ship-readiness checklist |
| `migrating-plans` | an old plan brought to the current format, done work kept |

Commands: `/backlog`, `/decisions` and `/project-maturity` take the operation as their
first argument and hand off to the skill of the same name.

Agents, dispatched through the subagent tool by name: `code-reviewer` and
`architecture-researcher` (both deny edits), and
`design-handoff-reproducer`. A role with no agent of its own, such as the demo, runs on OpenCode's built-in `general` agent. The calling agent needs the `subagent`
permission; when it is denied, a plan run stops and says so rather than running the work
inline.

## Continuing a run at the end of a turn

OpenCode has no Stop hook that can refuse a turn's end, so the package continues a run
another way. It is on by default; start the server with `OPENCODE_PLAN_CONTINUE=0` to turn it
off. When a session's turn ends while its plan's owned
run is in flight and records no stop, the package's `experimental.idle` hook sends the
session the reason to continue, and the session answers it in the same execution. The hook
adds input; it never holds a turn. It leaves a turn ended at a recorded blocker, a measured
handoff, a finished run (unless only its master plan's close-out is left), an interrupted turn, a subagent's session, a session other than the
one driving the run, and after `OPENCODE_PLAN_CONTINUE_MAX` continuations (default 25) with
no progress. Switched off, a turn that ends waits for you: to carry on after a stop,
start a session and name `executing-plans` again.

## Context and compaction

OpenCode compacts a session by itself at 15% under the model's window (or its input limit),
and at least 16,000 tokens under it from a 32,000-token window up. A compaction drops detail a run needs, so after each stage gate the run
measures its context against that point: above 60% of it, or when the next stage would pass
90%, it hands off to a fresh session. The verdict names the point as `limit=` and where it was
read as `limit_source=`. `compaction.buffer` and `compaction.auto` in your `opencode.json` are
followed.

When a session does compact while it drives a run, the package adds the run card before the
model's next answer: the plan, the stage and task, and the calls that phase uses; after a
sub-plan's `finish`, what its master is still owed.

## Hooks

These adapters run inside the plugin on OpenCode's permission, tool and session events:
- **read-only shell** (`shell` calls of `code-reviewer` and `architecture-researcher`). It
  refuses any call that is not one of the reads their descriptions list.

## Where artifacts live

Records live in the project's records home: the repo's `docs/` when nothing is configured,
or wherever a configured records resolver says (`references/records-resolver.md`). Every
skill asks `lib/records_home.py`; an unreachable records home stops the skill and creates
nothing. Plans go to `<records home>/plans/`, the backlog to `<records home>/backlog.md`,
decisions to `<records home>/decisions.md`, and the live execution state to
`<repo>/.claude/plan-progress.json` (private, gitignored).

### A records home outside the repo needs a permission entry

OpenCode asks before a tool touches a path outside the working directory, and
`opencode run` refuses that request without asking. When your records home is outside the
repo, allow it in `opencode.json`:
```json
{
  "permission": {
    "external_directory": {
      "/absolute/path/to/records-home/**": "allow"
    }
  }
}
```
The package's own folder is outside the repo too. The plugin allows reads there itself:
its permission hook turns an `external_directory` request inside the package folder into
an allow, and nothing outside it. A deny in your config still wins, as OpenCode does not
ask the hook about a configured deny; then allow the package folder yourself, or the
skills cannot read their references or scripts.

A refused write does not fail the run: `opencode run` prints the refusal and still exits 0.
So never take a run's exit code as proof that its records were written. Check that each
record landed where the records home says, and treat a missing one as a failed run.

## What differs from the Claude Code build

The progress bar draws above the prompt from the package's `plugins` entry, the same rows as in Claude Code's status line. The bar's filled cells are orange here, so an OpenCode window is easy to tell from another host's. In a session, `/plan-view` or a click on `[ Plan ]` at the end of the bar's first row opens the whole plan beside the chat: every stage with its gate count and every task with its mark, following the run. `Ctrl+X`, then `→` moves the keyboard to the panel to scroll it. `/plan-view` again, or a second click, closes it. In a terminal narrower than 108 columns it fills the screen, and `q` closes it. Continuing a run at
the end of a turn is on by default (`OPENCODE_PLAN_CONTINUE=0` turns it off) and runs on OpenCode's idle hook. A design handoff is read from a local export only: OpenCode has no design tool.
A handoff works as on every host: the same tool writes the `RESUME HERE` block and tells a
supervisor (`ready`), and a session started with `--adopt-handoff <id>` verifies and accepts
it. With no supervisor, `ready` writes nothing and the next session is started by hand. Context use is measured from OpenCode's own
session store (§ Context and compaction). The repository's `docs/host-matrix.md` lists every
feature's status on each host.

## License

MIT
