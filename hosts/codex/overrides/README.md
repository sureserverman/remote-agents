# planning (Codex)

An eleven-skill pipeline (v6.0.0) that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages end
in runnable checks, execute it Red-Green with honest gates and code review, and keep a
backlog and decisions. This is the Codex build of the plugin; the skills are invoked as
`$planning:<skill>`.

## Installation

Add the marketplace and install the plugin:
```bash
codex plugin marketplace add sureserverman/staged-planning
codex plugin add planning@staged-planning
```

Install the agent roles. A Codex plugin cannot ship roles, so this plugin keeps them as
templates and copies them into your Codex home on request. Run the second command again
after every plugin update; it is safe to repeat:
```bash
python3 <plugin folder>/scripts/install-agents.py            # report
python3 <plugin folder>/scripts/install-agents.py --install  # copy or update the roles
```
Each role is written on the newest model of its tier (terra) that Codex lists for your
account, because Codex retires models by name. When the list has none, the role runs on your
session's model, and the report says so. A comment in the role says the plugin set its model.
`--install` replaces a role this plugin installed earlier (`outdated`, `stale-model`). It
leaves a role you edited (`differs`), also when you only set another model. Keep that
comment: without it, a role that equals one a release shipped counts as the plugin's.
When Codex's model list cannot be read, the report says so: a new role then gets the model
this release was built with. Start Codex once and run the install again.
`<plugin folder>` is the installed copy under `$CODEX_HOME/plugins/cache/` (by default
`~/.codex/plugins/cache/staged-planning/planning/<version>/`). The roles are
`planning:code-reviewer`, `planning:architecture-researcher`,
`planning:design-handoff-reproducer` and `planning:goal-evaluator`.

Trust the hooks. Plugin hooks start untrusted on Codex; review and trust each one
in `/hooks` to turn them on, and again after an update that changes them.

## Skills

| Skill | For |
|---|---|
| `$planning:brainstorming` | a validated design before non-trivial work |
| `$planning:architecting-projects` | researched architecture options and an approved choice |
| `$planning:planning-projects` | a plan of the right size: Direct, Light, Standard or Master |
| `$planning:executing-plans` | running a plan through Red-Green loops and stage gates |
| `$planning:applying-design-handoff` | reproducing a local design handoff pack |
| `$planning:honest-gates` | integrity rules for any check, gate or done claim |
| `$planning:backlog` | the deferred-work register |
| `$planning:decisions` | the decision register and its reasons |
| `$planning:workflow-spec` | behavior contracts and regression audits |
| `$planning:project-maturity` | the ship-readiness checklist |
| `$planning:migrating-plans` | an old plan brought to the current format, done work kept |

## Hooks

- **plan-continue** (Stop). On Codex a final message ends the turn and nothing resumes it,
  so while a plan is in flight this hook continues every stop except a recorded one: a
  blocker recorded with `plan-state.py set-blocker` (an `ACTION NEEDED:` block comes after
  it), a finished run (unless only its master plan's close-out is left), a measured handoff, or stale state. A loop guard ends it after 25
  continuations with no movement (`CODEX_PLAN_CONTINUE_MAX`). It is opt-in per session:
  start the Codex session that executes a plan with `CODEX_PLAN_CONTINUE=1`.
- **run-card** (SessionStart, after a compaction). It gives the session driving a plan its
  place back: the stage and task, and the calls it needs next; after a sub-plan's `finish`, what
  its master is still owed.
- **seen** (SessionStart). Leaves a mark for the session, with the plugin's version and the time,
  in `~/.cache/staged-planning/codex-hooks-seen/` (under `$XDG_CACHE_HOME` when set), so a run
  can tell that hooks run. A mark is removed after 180 days.

## Sandbox and hooks

At Preflight a run executes `scripts/host-check.py` and repeats its three lines. None of them
stops the run.

- **git folder: read-only.** Codex's `workspace-write` sandbox keeps a repo's git folder
  read-only, so every commit and change of the run state asks for approval. Approving
  them as they come is the safe choice. The other is to add the folders the line names to
  `writable_roots`, as below. A linked worktree has two, and a new worktree needs its own added.

  Know what that allows. The setting holds for every Codex session, in any project, until you
  remove it. A sandboxed command in any of them can then change this repo's git hooks and
  config, and what it puts there runs with your full rights the next time you or your editor
  run git in the repo.
- **the project is not writable.** Codex was started in another folder, or its sandbox is
  read-only. Start it in the project, with `--sandbox workspace-write` if it already was.
- **records home: read-only.** Plans and registers outside the project cannot be written until
  the folder is in `config.toml` (in `$CODEX_HOME`, by default `~/.codex`). It must exist: Codex
  skips one that does not.

  ```toml
  [sandbox_workspace_write]
  writable_roots = ["/absolute/path/to/records"]
  ```

- **hooks: no plugin hook has run.** Trust each one in `/hooks`. Codex asks again when an update
  changes a hook. The line reads the mark of one hook, so it does not say that all are trusted.
  If they are trusted and a new session still says so, the hook could not leave its mark: look
  at `python3` on its `PATH`, and at the cache folder.

After either change, start a new session.

## Where artifacts live

Records live in the project's records home: the repo's `docs/` when nothing is configured,
or wherever a configured records resolver says. Every skill asks `lib/records_home.py`; an
unreachable records home stops the skill and creates nothing. Plans go to
`<records home>/plans/`, the backlog to `<records home>/backlog.md`, decisions to
`<records home>/decisions.md`, and the live execution state to
`<repo>/.claude/plan-progress.json` (private, gitignored).

## What differs from the Claude Code build

The progress bar is a footer provider: pick **Plan progress** in `/statusline` (codex-cli
0.178.0 or later). A provider replaces Codex's own status line,
so this one draws your `tui.status_line` items first, in Codex's words, and puts one bar
per plan under them, the same rows as in Claude Code's status line. `task-progress` is the one item it cannot draw: Codex does not send
its task list.

The whole plan opens in Codex's sidebar, as the file `plan-view.md`: every plan in flight, a
master's sub-plans, each stage with its gate count and each task with its mark. A run's first
report links the file. To open it, press `Ctrl+X`, then `t`, move down to `plan-view.md` and
press Enter. Or ask Codex to show the plan; the tab it opens is a snapshot until you focus it
(`Ctrl+X`, then `s`) and press Enter. The sidebar sits beside the chat in a terminal of 100
columns or more. The file follows the run only while **Plan progress** is your status line;
otherwise it shows the plan as it was when you last asked for it. It is kept in
`~/.cache/staged-planning/plan-view/`, one folder per project, and is safe to delete.

There is no slash command. A design handoff is read from a local export only. Context use is read from Codex's session rollout. The
repository's `docs/host-matrix.md` lists every feature's status on each host.

## License

MIT
