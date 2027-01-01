# Staged Planning for Antigravity

An eleven-skill pipeline (v7.4.0) that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages
end in runnable checks, execute it Red-Green with honest gates and code review, and keep
a backlog, decisions and a maturity checklist. This is the Antigravity build of the
plugin.

## Install

```bash
agy plugin install <clone>/planning/plugins/antigravity/planning
```

Antigravity copies the folder into `~/.gemini/config/plugins/planning`; its manifest's
`name` is `planning`. Check what loaded with:

```bash
agy plugin list --json
```

The plugin is enabled by default; `agy plugin disable planning` turns it off and
`agy plugin enable planning` turns it back on. To remove it, first take out the status
line if you installed it, `python3 <planning-plugin>/scripts/statusline-install.py --remove`,
then run `agy plugin uninstall planning`. Uninstalling alone leaves a `statusLine` setting
that points at a deleted script; the clone's copy,
`python3 <clone>/planning/plugins/antigravity/planning/scripts/statusline-install.py --remove`,
still removes it.

## Quick start: shortest tested path

1. Install: `agy plugin install <clone>/planning/plugins/antigravity/planning`.
2. Check the loaded plugin and version: `agy plugin list --json`.
3. Ask for a plan with `/planning-projects`, then run it with
   `/executing-plans <plan file>`.
4. Watch progress: `python3 <planning-plugin>/scripts/statusline-install.py --install`
   (or inspect once with `python3 <planning-plugin>/scripts/plan-view.py --json`).
5. Remove: `python3 <planning-plugin>/scripts/statusline-install.py --remove` if you did
   step 4's install, then `agy plugin uninstall planning`.

To upgrade, update the clone and repeat step 1; `agy plugin list --json` reports the
version actually loaded. Pin the tested host CLI version, agy 1.6.4, when reproducing a
result. `agy plugin disable planning` removes the plugin's active behavior without
deleting project records, and `agy plugin uninstall planning` removes the installed
package while preserving unrelated settings. [Limits](#limits) says what model runs have
shown and what is still provisional.

## Skills

Each skill is invoked by its bare slash name or discovered from its description:
`/brainstorming`, `/architecting-projects`, `/planning-projects`, `/executing-plans`,
`/applying-design-handoff`, `/honest-gates`, `/backlog`, `/decisions`,
`/workflow-spec`, `/project-maturity` and `/migrating-plans`.

## Agents

`code-reviewer`, `architecture-researcher`, `design-handoff-reproducer`, `goal-evaluator`
and `general-worker` ship as Antigravity agents with explicit tool arrays and no model pin,
so each runs on the session's model. `excludeDefaultComponents: true` keeps their context
to their role; `code-reviewer` declares only `read_file` and `send_message`.

## Continuation (opt-in)

The plugin wires a native Stop hook, a PreInvocation recovery hook and a PostToolUse
session-bind hook in its root `hooks.json`. Set `ANTIGRAVITY_PLAN_CONTINUE=1` to let an
owned run continue an early normal stop once per bounded phase/stage/task window
(`ANTIGRAVITY_PLAN_CONTINUE_MAX`, default 3); cancellations, errors, blocked/held runs,
pending approvals and completed work always stop. The `session-bind` hook binds a
conversation only when it observes that session's own successful `plan-state.py`
transition, or its resume of a held run (`set-blocker` back to `working`). The statusLine command installed by the setup script is
`python3 <planning-plugin>/scripts/statusline.py`; it records the run-bound sample
internally by calling the sibling `scripts/usage-capture.py` so the sample carries fresh
`current_usage`/`context_window` numbers (a rounded `used_percentage` is never used).
Do not configure `usage-capture.py --write` as a separate statusLine command: it only
prints JSON status and would replace the plan bar. Until those two pieces are wired, the continuation and recovery hooks fail
open (allow / no card), while manual `python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`
and `context-usage.py --limit` remain explicit fallbacks.

## Recovery

The root `hooks.json` also registers a `PreInvocation` adapter that injects the run card
once after a reliable compaction/summary boundary in the session bound to the exact run.
Without a boundary signal, run `python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`;
resume and handoff envelopes work without a supervisor.

## Limits

A skill body is loaded up to 24000 bytes on agy 1.6.4; the two long skills are split at
natural boundaries into references the skill reads before use. The repository's
`docs/host-matrix.md` records every feature's status on each host.

Two runs on agy 1.6.4 cover the main steps between them. A signed-in run with a Gemini
model showed planning, parallel workers, one continuation, and automatic compaction with
the recovery card, one request late. A run with a non-Google model through an API key
started from a finished plan. It showed parallel workers, one continuation, review and
repair, a handoff to a new session and, once resumed, the finish. The status line updated
in tmux in both.

Still provisional: one run that does all of this, the repair, handoff and finish with a
Google model, compaction at the default threshold, a real supervisor starting the next
session (a stand-in was used), cancelling a running worker, the standalone IDE window and
any design connector. Local design packs import without a connector.

## Progress display and plan view

The opt-in status line is one `statusLine` entry in
`~/.gemini/antigravity-cli/settings.json`:

```bash
python3 <planning-plugin>/scripts/statusline-install.py --preview
python3 <planning-plugin>/scripts/statusline-install.py --install
python3 <planning-plugin>/scripts/statusline-install.py --status
python3 <planning-plugin>/scripts/statusline-install.py --remove
```

`--install` writes `stack_with_default: true` so Antigravity keeps its own default
status line above the plan rows. An existing custom `statusLine` is refused unless
`--chain` is passed; with `--chain` the existing command stays the base and runs on the
same stdin before the core `plan-progress.py` rows, and `--remove` restores it. A script
that already runs `plan-progress.py` is refused as a duplicate bar. The installer follows
a regular symlinked settings file, preserves every unrelated key, is idempotent, leaves
later user edits to `statusLine` untouched on removal, and refuses malformed/unreadable
settings without changing them. The installed `scripts/statusline.py` command records
the run-bound context sample internally through `scripts/usage-capture.py`; it is not
a separate `usage-capture.py --write` statusLine entry.

`python3 <planning-plugin>/scripts/plan-view.py [--cwd <repo>] [--json]` prints the
current rows plus stage, task and agent detail. Antigravity 1.6.4 documents no in-client
panel contribution, so the view is static and says so; interactive band/pane parity is
lost. Utility routes are the bundled skills `/backlog`, `/decisions` and
`/project-maturity`; they do not shadow built-in user commands because the plugin does
not ship `commands/` entries. After installation, a hook or statusLine may be reported
as pending review/trust by Antigravity; approve it only for the package you installed.

## Setup, trust, model and limits

- **Install/remove the plugin:** `agy plugin install <clone>/planning/plugins/antigravity/planning`;
  remove with `statusline-install.py --remove`, then `agy plugin uninstall planning`. Lists with `agy plugin list --json`.
- **Trust and hooks:** the plugin ships three hooks (`plan-continue`, `run-card`,
  `session-bind`). Antigravity may report them as pending review; approve only the
  installed `planning` package for the workspace you intend. The qualification runner
  never answers a hook review prompt and reports pending hooks separately.
- **Model selection:** no agent pins a model or effort; Antigravity uses the session's
  selected model. Per-agent model overrides are not documented in 1.6.4.
- **Continuation opt-in:** set `ANTIGRAVITY_PLAN_CONTINUE=1` (or `AGY_PLAN_CONTINUE=1`)
  in the host environment; optional `ANTIGRAVITY_PLAN_CONTINUE_MAX` (default 3). Until
  the statusLine command and the `session-bind` hook have observed a transition or a resume, the
  lifecycle hooks fail open (allow/no card).
- **Usage availability:** install the statusLine command with `statusline-install.py`
  (it runs `scripts/statusline.py`, which records the sample through
  `scripts/usage-capture.py`); a separate `usage-capture.py --write` command only writes
  the sample and does not render the bar. Without a fresh, bound, exact sample the
  context verdict is `unknown`; `--limit` and manual `run-card.py --root <repo>` remain
  explicit fallbacks. `context_window_size` is raw capacity, not the active
  auto-compaction ceiling; pass the measured `--limit` or exact `compaction_limit` when
  known.
- **UI limits:** Antigravity 1.6.4 documents no plugin panel/band contribution; the
  static `plan-view.py` is an on-demand detail route, not an interactive pane. The
  statusLine is opt-in and global once installed; `--remove` restores/keeps existing
  entries as described above.
- **Recovery:** the PreInvocation card fires once after a reliable explicit compaction
  boundary (transcript line or non-boolean locator) in the bound top-level session;
  bare boolean flags or token dips never trigger it. Manual `run-card.py` and the
  handoff-envelope scripts work without a supervisor.
- **Local design packs and connector inspection:** the shared synthetic fixture is at
  `planning/docs/workflows/fixtures/local-design-pack` in this repository. Import it into a new
  destination with `python3 <planning-plugin>/scripts/design-intake.py --source
  planning/docs/workflows/fixtures/local-design-pack --dest <new-pack> --json`. The intake
  validates the pack read-only, refuses symlinks, missing declared assets, denied access
  and mismatched snapshots, copies files read-only and records snapshot metadata with
  `connector: null`. Inspect what connector the installed host exposes with
  `python3 <planning-plugin>/scripts/design-intake.py --probe-connector --json`; report
  the returned observation without assuming a connector exists. In agy 1.6.4 the probe
  scans the installed `agy --help` CLI surface and reports no design connector command;
  generic MCP support is not a design connector and Claude Design access is not claimed.
- **IDE distinction:** the same package targets the CLI and the standalone IDE, but the
  isolated install exercises the CLI loader; opening it in an IDE window and approving
  its native prompts is a separate compatibility observation.
- **Roadmap/live status and 5.x compatibility:** offline tests cover the adapters;
  [Limits](#limits) lists what is still provisional. The core skill, record, progress and
  handoff formats stay compatible with 5.x hosts; plans from earlier formats are
  inspected and migrated with the `migrating-plans` skill, with a snapshot kept before
  any write.
