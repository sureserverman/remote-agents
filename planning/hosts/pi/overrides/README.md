# Staged Planning for Pi

An eleven-skill pipeline (v7.8.1) that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages
end in runnable checks, execute it Red-Green with honest gates and code review, and keep
a backlog, decisions and a maturity checklist. This is the Pi build of the plugin.

## Install

Pi 1.11.0 is the tested version; later releases are unverified. Install a release from Git:

```bash
pi install git:github.com/sureserverman/remote-agents@v<version>
```

`<version>` is any release from 7.0.0 on; this README belongs to the one its first line names.
Pi installs an older tag too, without an error, and loads no planning skill: if
`/planning-diagnose` is missing after an install, the tag is too old.
Pi keeps its own clone at that tag, so nothing you do in another checkout changes it.

Check what loaded with:

```bash
pi list
```

Personal packages are written to `~/.pi/agent/settings.json`. To install into one
project's `.pi/settings.json`, add `--local` and trust the project when Pi asks (or pass
`--approve`). Remove the package with
`pi remove git:github.com/sureserverman/remote-agents`.

## Quick start: shortest tested path

1. Install: `pi install git:github.com/sureserverman/remote-agents@v<version>` (add
   `--local --approve` for one project).
2. Check what loaded: `pi list`; `/planning-diagnose` reports the version and helper
   reachability.
3. Ask for a plan with the `planning-projects` skill, then run it with the
   `executing-plans` skill.
4. Watch progress in the widget above the editor; click `[ Plan ]` on it, or open
   `/plan-view`, to keep the whole plan beside the editor, or `/plan-view --text` for plain text.
5. Remove: `pi remove git:github.com/sureserverman/remote-agents`, or remove the entry from `.pi/settings.json`
   for project scope.

To upgrade, run the install command again with the newer tag: it replaces the old one. A package
from before 7.0.0 came from another repo and stays beside it: `pi remove` the address `pi list`
shows for it.
`pi update` never moves a tag. `/planning-diagnose` reports the version actually loaded. To
try a checkout you are working on, load it for one session with
`pi -e <clone>/planning/packages/pi`; installing that folder instead makes every session run
whatever it holds at the time. Pin the tested host CLI version, Pi 1.11.0, when
reproducing a result; later releases are unverified. Disabling continuation is the
default (opt in with `$PI_PLAN_CONTINUE=1`); removing a project package leaves global
settings and unrelated project settings untouched. [Limits](#limits) says what a
signed-in run has shown and what is still provisional.

## Skills

Pi discovers every skill in the package manifest. Each skill is invoked explicitly with
`/skill:<name>` or loaded by the model from its description: `brainstorming`,
`architecting-projects`, `planning-projects`, `executing-plans`,
`applying-design-handoff`, `honest-gates`, `backlog`, `decisions`, `workflow-spec`,
`project-maturity` and `migrating-plans`.

## Agent roles and dispatch

`architecture-researcher`, `code-reviewer`, `design-handoff-reproducer`, `goal-evaluator`
and `general-worker` ship as unpinned role data with Pi tool names. `code-reviewer`
declares only `read`, `grep`, `find` and `ls`, so it cannot write or execute project code.
The extension registers the typed `planning_dispatch` tool: each request names a role and
task, and the tool spawns a fresh installed Pi child with an isolated argv
(`--no-session --no-extensions --no-context-files --no-skills --no-prompt-templates
--no-mcp --no-approve` and a positive `--tools` allowlist) in a bounded pool (default
two), parses JSON events, accounts usage, enforces disjoint write scopes, times out hung
children and cancels whole process groups. Workers never commit; the parent alone
integrates, ticks, commits and hands off. Signed-in runs have used `general-worker` and
`code-reviewer`; the other three roles have not been exercised with a model.

## Context usage telemetry

The extension captures `ctx.getContextUsage()` on each turn with the active session,
branch, provider/model and effective compaction settings (including model-specific
`reserveTokens` overrides and disabled compaction) into a bounded, private, atomic sample
at `.claude/plan-context.json`. A successful `session_compact` observation is compared
with the configured threshold, and a sample counts for the run only when that session
recorded a successful `plan-state.py transition`, resumed the held run or accepted its
handoff; stale, foreign, disabled, null or
wrong-model samples return `unknown`. `/planning-diagnose` reports the loaded telemetry
helper.

## Continuation

The optional `agent_before_settle` adapter is opt-in with `PI_PLAN_CONTINUE=1`
(`PI_PLAN_CONTINUE_MAX` default 3). It asks the core
`hooks/plan_continue_classify.py` classifier through its `--inputs` contract, requires a
positive session-to-run binding from an observed successful `plan-state.py transition`,
resume of a held run (`set-blocker` back to `working`) or accepted handoff,
and keeps a durable private per-run/per-position counter. Aborted, stale, pending,
blocked, held, finished, malformed or timed-out boundaries and counter-write failures
allow the stop; an eligible working/repairing run or owed master close-out gets one
sanitized extension-authored `custom_message` continuation below the cap. An
incompatible Pi version disables the adapter with an explicit diagnostic. Injected text
is sanitized and bounded.

## Compaction recovery

A successful `session_compact` arms a marker for the active top-level session, and the
next `context` request includes the run card from the shipped `run-card.py` once. The
card is verified to name this run's id and root through a positive session-to-run binding;
held, foreign, ambiguous, stale, branch-changed, failed-compaction, reloaded or shut-down
sessions see no card. The manual fallback
`python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`
works without a supervisor. The core supervisor handoff protocol ships unchanged: a
supervisor identity command mints the id, `checkpoint` writes the RESUME HERE block,
`verify` validates it, and one-shot `accept` records the successor without copying state
pointers.

## Progress widget, plan view and utility commands

On session start the extension mounts a single widget key above the editor
(`setWidget`, placement aboveEditor) drawing the same rows as core
`plan-progress.py --json`: the tree glyph under a master, aligned names, the 20-cell
bar, counts and tail in the renderer's colors, cut to the terminal width. The bar's filled
cells are violet here, so a Pi window is easy to tell from another host's. It redraws on
writing tool results and polls with a bounded renderer call for external edits, without
starting a second bar. It never replaces the footer or another extension's widget and
releases its timer and its own key on reload or shutdown. RPC mode receives plain string
lines with no terminal escapes; print and JSON modes mount nothing.

`/plan-view`, or a click on `[ Plan ]` at the end of the widget's first row, opens a pane
at the right of the screen listing every plan in flight with
the selected plan's stage/task/gate detail and sub-plans. It stays open while you type in
the editor, and a ticked task shows within a few seconds. It lies over the chat text at the
right and takes at most half the screen's rows, so the prompt stays clear of it. `/plan-view focus` gives the pane
the keyboard: ↑/↓ picks a plan, PgUp/PgDn scrolls, Esc returns to the editor and leaves the
pane open. `q` in the pane, `/plan-view` again or a second click closes it. The button is
there in Pi's fullscreen mode, its default, from 24 columns; with `--tui-mode regular` the
terminal keeps the mouse, so there is no button. In a terminal narrower than
100 columns it opens as a centred overlay that keeps the keyboard until Esc. In headless modes (and with
`--text`) it emits the plain text equivalent; `--json` prints the renderer's document.
`/backlog`, `/decisions` and `/project-maturity` route their arguments to the bundled
skills. A command name already owned by a user prompt or another extension is kept
rather than shadowed: the extension registers a `planning-<name>` fallback and reports
the conflict in stderr and `/planning-diagnose`.

## Diagnostic command

The package's extension entry exposes `/planning-diagnose`, which reports the package
path, version, registered tools, the supported extension API and whether required helpers
resolve relative to the installed module. It also registers the `ask_owner` tool: with an
interactive UI it asks via `ctx.ui.select` or `ctx.ui.input` and waits for the answer; in
a non-interactive run it persists `.claude/pending-question.json` tagged with the owning
session and tells the caller to stop safely, never treating timeout or cancellation as
consent. The pending marker suppresses continuation only for its own session and is
removed when that session resumes, when the owner sends a new user prompt, or when an
observed transition, resume or accepted handoff binds the run. An incompatible Pi extension API fails loudly at load
instead of loading a partial toolset.

## Setup, trust, model selection and limits

- **Install / Remove:** `pi install git:github.com/sureserverman/remote-agents@v<version>`
  installs the package in the host-managed agent settings;
  `pi remove git:github.com/sureserverman/remote-agents` removes it. Check with
  `pi list`. For a disposable project, put the package in `.pi/settings.json` and run
  with `--approve` instead of changing global settings; remove that entry to uninstall
  the project scope. Qualification leaves unrelated settings and the owner profile
  untouched.
- **Trust:** project-local `.pi/settings.json` packages and project resources load only
  after trust (`--approve` or the interactive trust prompt); without it they are
  ignored. Global packages need no project trust. Approve only a package you installed;
  `/planning-diagnose` reports the loaded package path, version and helper
  reachability, and an incompatible extension API fails loudly at load.
- **Model selection:** no role definition pins a model or effort level. Dispatched
  children get the parent's current provider/model; no model or effort pin is passed.
  Existing host-managed sign-in is used in place; credentials are never copied,
  exported or logged.
- **Continuation opt-in:** the `agent_before_settle` adapter is opt-in with
  `PI_PLAN_CONTINUE=1` (`PI_PLAN_CONTINUE_MAX` default 3;
  `PI_PLAN_CONTINUE_HOOK_TIMEOUT` default 4 s). Without the opt-in it allows every
  stop; an incompatible Pi version disables it with an explicit diagnostic.
- **Usage availability:** context telemetry is captured on each turn with the active
  session, branch, provider/model and effective compaction settings; the
  `context-usage.py` override uses it only when fresh and positively bound to the exact
  owned run, otherwise the verdict is `unknown`. Explicit `--limit` and `--window`
  arguments remain available for manual calculation, and a compaction boundary sets
  the sample to null rather than inventing a reading.
- **UI limits:** the progress widget is above the editor in TUI/RPC mode; print and
  JSON modes mount no widget and no terminal escapes are sent to RPC or print.
  `/plan-view` opens its pane in TUI mode and prints its plain text equivalent in headless
  modes; RPC `custom()` cannot open the pane. The pane is chosen when it opens: resizing the
  terminal past 100 columns does not turn one form into the other. It retains
  existing footer and widget content and removes only its own widget on reload or
  shutdown.
- **Recovery:** a successful `session_compact` arms one marker and the next `context`
  request includes the verified run card once; failed compactions, retries, reloads,
  branch changes and shutdown clear or suppress stale markers. Manual
  `python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`
  and the unchanged supervisor handoff protocol work without a supervisor.
- **Local design packs and connector inspection:** the shared synthetic fixture is at
  `planning/docs/workflows/fixtures/local-design-pack` in this repository. Import it into a new
  destination with `python3 <planning-plugin>/scripts/design-intake.py --source
  planning/docs/workflows/fixtures/local-design-pack --dest <new-pack> --json`. The intake
  validates a local handoff pack read-only, refuses symlinks, missing declared assets,
  denied access and mismatched snapshots before leaving anything at the destination,
  copies files read-only in the same pack format and records `handoff-import.json`
  snapshot metadata with `connector: null`. Inspect what connector the installed host
  exposes with `python3 <planning-plugin>/scripts/design-intake.py --probe-connector --json`;
  report the returned observation without assuming a connector exists. The probe scans
  the installed Pi CLI help and configured `mcp.json` server names, reports configured
  design-named MCP candidates without treating them as an exercised connector, and does
  not fabricate a runtime tool inventory (`--help` does not enumerate tools;
  `/planning-diagnose` reports this package's tools). Generic MCP support is not a design connector and
  Claude Design access is not claimed.
- **Headless and interface distinction:** interactive TUI mode mounts the widget and the
  `/plan-view` pane; RPC, print and JSON modes receive plain text
  with no terminal escapes or widget. Compatibility with 5.x core plan, record, progress
  and handoff formats is retained; plans from earlier formats use `migrating-plans`,
  which snapshots before writing and verifies after.

## Limits

The repository's `docs/host-matrix.md` records every feature's status on each host.
One signed-in run on Pi 1.11.0, resumed once, took a small two-stage plan to its finish.
It showed parallel workers, review and repair, one continuation, automatic compaction
with the recovery card, the progress widget in tmux and a handoff to a new session.

Still provisional: compaction at the default threshold (the run used a reduced one), a
real supervisor starting the next session (a stand-in was used), other models and
terminals, and any design connector. Local design packs import without a connector.
