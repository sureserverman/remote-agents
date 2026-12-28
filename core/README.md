# planning

An eleven-skill pipeline (v6.1.0) that turns a vague idea into executed work — including redesigning an app to a Claude Design handoff — and keeps each project's contracts and records honest. Each skill hands off to the next; they were designed as a unit.

## Highlights

- **A plan's goal is one gate check, in the final gate.** Every Standard plan, Light plan and master register entry carries at least one gate check marked `(goal)`: the plan's goal as one cheap sweep over the whole artifact it is about, never a subset by category, in the plan's final gate, repeated in an earlier gate only where that stage's own tasks can make it fail (`planning-projects/references/gate-authoring.md` § The plan's goal is one check, in the final gate). The gate evaluator is briefed with the plan goal as well as the stage goal, so a stage whose output already falls short of the plan goal, with no later stage planned to change it, is a Blocking finding.
- **Advisory validator notes carry a measured trigger rate.** `validate-gate-checks.py` reports `GOAL-CHECK-MISSING` when a plan, or a master entry, has no `(goal)` check, and `FILTERED-SUBSET` when a sweep is restricted by a category filter, such as an awk field match or a grep narrowing what `git ls-files`, `find` or `ls` printed; `(scoped)` answers it. Both are advisory because most hits are legitimate: measured 2026-10-08 over 800 plans in one owner's records homes, `FILTERED-SUBSET` fired 13 times and 1 was a true positive. Every gate heuristic ships with a severity and such a rate.
- **Only the project counts.** A fix round needs something that fails when the project is built, run or used. A check that turns out wrong is corrected once, then dropped and named in the report. A fix that breaks something that worked is taken out whole, not patched; one smaller fix is tried, and if that breaks something too the run stops and says what does not work. Each gate gets one fix round, then the work is cut back or you are asked.
- **One review, one demo.** One read-only code review per stage, or one for a small plan, and one try-out of the running product at the plan's last gate.
- **Measured handoffs.** `context-usage.py` reads exact context use from the session transcript and gives each stage gate a `continue | handoff | unknown` verdict. On `handoff` the executor writes a `RESUME HERE` block carrying a `handoff_id`. Under a supervisor, `handoff-envelope.py` writes the envelopes that let a fresh session adopt the run: it runs `verify`, then `accept`, and only then Preflight, and `accept` and `fail` are one-shot per id, so a handoff is adopted at most once.
- **Dispatch is checked, not trusted.** `Dispatch: YES` marks a task that is safe to hand to a sub-agent, and the executor decides whether it goes to one: two ready together, or one that would crowd the session's context, are dispatched; a lone one runs inline. `validate-dispatch.py` fails a plan whose dispatch fields are wrong, before the plan is presented and again at Preflight. `plan-progress.py --stage-order-check` stops a stage from opening before the gate it depends on.
- **Bounded verification cost.** On a plan that declares test-scope commands, a task's `Test:` runs under a 300 s budget (a Preflight `task-test budget: N s` line overrides it); going over is a Stop, and the test is never narrowed to fit.
- **Planning-authoring rules.** A `Test:` asserts the outcome, and each claim could go red. A sweep that forbids a call matches the bare name. A name a later task, gate or rollback uses is fixed by the task that creates it. Tool checks look where the build looks. No task re-does execution's Preflight.

## Installation

Add the marketplace:
```bash
/plugin marketplace add sureserverman/staged-planning
```

Install the plugin:
```bash
/plugin install planning@staged-planning
```

## The pipeline

```
vague idea
    │
    ▼
brainstorming           ── validate the design via Q&A: purpose, constraints,
    │                      alternatives, risks. Batched questions.
    ▼
architecting-projects   ── (designs with a structural surface) research 2–4
    │                      architecture candidates via parallel researcher
    │                      agents, user approves one, write the ARCH-ID doc.
    ▼
planning-projects       ── triage a format first (Direct / Light / Standard /
    │                      Master), then stage the work: tasks with Depends on /
    │                      Blocks / Dispatch fields, Red-Green cycles, gates.
    ▼
executing-plans         ── drive the plan: Red-Green loops, tiered test-scope
                           gates; tasks marked Dispatch YES whose dependencies
                           are all green go to agents together, or run inline.

  ┌─ cross-cutting, no fixed position in the flow ────────────────────────┐
  │ honest-gates       ── the integrity contract every gate above obeys.  │
  └───────────────────────────────────────────────────────────────────────┘
```

## Skills

### `brainstorming`

Use **before** any non-trivial creative or implementation work — new features, refactors, migrations, behavior changes. Turns a vague idea into a validated design by exploring purpose, constraints, alternatives, and risks, asking only what it cannot infer, in batches. Terminal handoff is to `architecting-projects` (designs with a structural surface) or straight to `planning-projects`.

**Triggers:** "I'm thinking about adding X", "what's the best way to", "should I refactor", "design a new", "let's brainstorm".

### `architecting-projects`

Use after a design is validated (or on a direct architecture request) to produce a researched, user-approved architecture document that `planning-projects` consumes. Derives 2–4 stack-concrete candidates, fans out one sonnet-pinned `architecture-researcher` agent per candidate in parallel (uncited claims are discarded), presents a comparison matrix for explicit approval, then writes a parser-safe `*-architecture.md` with stable `ARCH-NN` section IDs beside the plan. Plans cite the ARCH-IDs on structure-creating tasks and carry an architecture-conformance check in their final stage gate. On existing codebases, **re-architecture mode** inventories the current module map, requires each candidate's research to address the migration explicitly, and adds an `ARCH-NN Migration map` section whose ordered, build-green steps seed the plan's stage order.

**Triggers:** "design the architecture", "architecture options", "how should the codebase be structured", "compare architecture candidates", "pick an architecture".

### `planning-projects`

Produces a staged plan for a non-trivial project with phase gates before execution. Plans use a strict format with Stages, Tasks, `Depends on` / `Blocks` / `Dispatch` fields, Red-Green max cycles, and Stage gates that `executing-plans` can drive mechanically.

**Format ladder.** Every request is triaged to a format *first*, so the apparatus scales to the size of the job — and a trivial request may be declined a plan file entirely:

| Format | Shape | Use when |
|---|---|---|
| **Direct** | no plan file — just do it | the job is trivial and self-evident |
| **Light** | one stage, 2–5 tasks, one gate (`*-light-plan.md`) | small but worth a test-and-gate backbone |
| **Standard** | multiple stages, full task fields, per-stage gates | the default for non-trivial work |
| **Master** | 2–7 sub-plans linked by a register (`*-master-plan.md`) | >~6 stages / >~25 tasks, or several independently shippable workstreams |

The Light and Master formats are specified in `skills/planning-projects/references/light-plan-format.md` and `master-plan-format.md`; both are parser-safe by construction (zero backlog unify candidates, locked by the plan-parser fixture suite, `core/lib/tests/test-plan-parser.py`).

For big projects (roughly >6 stages / >25 tasks, or multiple independently shippable workstreams) it **decomposes** the work into 2–7 independently executable **sub-plans** linked by one **master plan**: the master holds the shared research, a sub-plan register (Status / plan link / Goal / cross-plan `Depends on`+`Blocks` / `Parallel`), and a `**Gate:**` block of integration checks per entry. The canonical format lives in `skills/planning-projects/references/master-plan-format.md` and is parser-safe by construction — a master plan yields zero backlog candidates in backlog unify (locked by the same fixture suite); the sub-plans carry the real tasks.

**Triggers:** "plan", "roadmap", "how should I build", "break this down", "what are the steps", "create a plan", "what order should I do this".

### `executing-plans`

Takes a plan file produced by `planning-projects` and executes it. The skill is a **trunk plus references**: what fires on every run stays in `SKILL.md`, while the master-plan and light-plan execution models, the review-scope and opt-out rules, the gate-failure procedure, the dispatch procedure and the progress-state schema load from `skills/executing-plans/references/` only when their condition is met. `planning-projects` is split the same way (plan template, task-field specs, set-valued-check rules). Drives Red-Green loops, respects the stage-gate model, and dispatches independent tasks per its `references/dispatch.md` — **without a confirmation turn, because approving the plan was the request** (a standing caution against calling the Agent tool is conditional, not absolute; with no plan in play it still applies and you still ask). **A run fixes the bug in front of it**; a similar bug elsewhere, or one outside the plan's tasks, goes to the backlog. It executes every rung of the format ladder — a **light plan** runs with proportionate machinery (Preflight-lite, inline no-parallel execution, one whole-diff review, a single stated version bump). Also executes **master plans** (`*-master-plan.md`): sub-plans run in register dependency order, each via the normal single-plan flow (ideally one per fresh session — the master file is the cross-session handoff artifact); each sub-plan completion flips its register `Status`, runs that entry's cross-plan `**Gate:**` checks, and commits `"Sub-plan N green"`; version bumps are deferred from sub-plan close-outs to the single master close-out.

Preflight includes a **git bootstrap** — if the project isn't a repo it runs `git init` (and offers a GitHub remote) so the per-task commits have somewhere to land. Execution **runs to completion**: stage gates are checkpoints, not approval gates, so it doesn't pause between green stages to ask permission — only the documented stop conditions halt it. At each stage gate it invokes a matching **platform stage-verify skill**, if one is installed whose description matches the project type (e.g. an Android build-and-smoke-test skill: build the debug APK, and if an adb device is attached, install + smoke-launch + run instrumented tests). At close-out it **bumps versions** for whatever the plan changed, across every mirror of the version string (e.g. a plugin's `plugin.json` and the root `marketplace.json`).

**Test-first Red-Green.** The task's test is written and run **before** the implementation, and must go RED for the reason the task names. A RED that means something else is a defective test, diagnosed as such on the spot rather than debugged against code the executor already believes correct — and repairing it doesn't spend the `Red-Green max cycles` budget, which bounds failed hypotheses about the product. Where the task's `Test:` names a `-k` selector, that selector is a naming constraint applied as the test is written, not a rename discovered after it passes.

**Tiered test-scope gates.** Gates run the tests their tier warrants rather than the whole suite every time — cheap host-side checks always run in full, expensive suites (device / instrumented / e2e) are scoped:

- **task-scope** — inside a task: the task's own `Test:` and nothing wider. The `stage-scope:` command never runs "for Task 2.3" — a break in a sibling module surfaces at the stage gate, which is the one place that sweep is scheduled.
- **fix-scope** — after a review fix inside a Red-Green cycle: the task's own `Test:` plus the test classes the fix touched.
- **stage-scope** — at an intermediate stage gate, **once per gate entry**: restricted to the modules the stage's commits touched, never `clean`.
- **plan-scope** — exactly one clean full pass, at close-out (the final stage's gate runs at this tier).

A recorded full pass is cited, not repeated, on the same tree and across code-free commits: Preflight's baseline, the gate of a stage that changes no code and a master's register gates run no full suite.

A scoped gate report always discloses what actually ran. Policy lives in `skills/planning-projects/references/test-scope-tiers.md`, shared with `planning-projects`.

**Review scope.** The plan declares how much reviewing its diff warrants:

| Scope | When | What runs |
|---|---|---|
| **none** | docs / config / version-bump / comment-only | the plan's own tests and gate checks |
| **light** | under ~200 changed lines across ~5 files, or no new behavior | + one code review over the whole diff, at close-out |
| **standard** | everything else, and what an undeclared run gets | + one code review per stage gate, and one demo at the plan's last gate |

The review is done by the bundled read-only `planning:code-reviewer`; the demo by a fresh agent that uses the product as its user would. Diffs without code are skipped.

**Live progress.** Execution state is mirrored to `.claude/plan-progress.json` at every transition, and `skills/executing-plans/scripts/plan-progress.py` renders it as a statusline progress bar (`⚙ plan ▐██████░░░░▌ 3/6 (50%) · S2/3 ▶ T2.2 …`). It chains after an existing statusline invoked as a plain `bash <script>` and prints nothing when no plan is executing; done/total are derived from the plan's authoritative `Status:` fields, so a missed update shows a wrong CURRENT-TASK label rather than wrong counts — and a `⚠ status lag N` marker when the markers themselves stop moving.

**One record, every agent.** Every host writes the run to `.claude/plan-progress.json` in the project, and every host's bar reads it through the same renderer, so a run started in Codex shows in Claude Code, OpenCode and Grok, and the other way round. Codex draws it through an experimental footer provider, OpenCode in a TUI slot, Grok in its status row (`/planning:statusline grok`).

**On Claude Code 2.1.288+ — the band and `/plan-view`.** The plugin also ships a mod (`hooks/mod/`, a Claude Code hooks module) that draws the same plans, counts and phase text as a band above the prompt, in the status line's colours and columns, sized to the window rather than the status line's unbounded width, with no settings entry to write. With more than one plan in flight, each row's own **Plan** button opens a pane for that plan: its bar, its stages and tasks (a master's: its sub-plans in flight). It reads the same `plan-progress.py --json` model, refreshed when a tool call in this session touches the state file or a plan file, and every 30 s — never while drawing. The band's **Plan** button, or `/plan-view`, opens a pane with the master, every stage with its gate count, every task with its status, the remediation round, and every agent this session has dispatched, with its outcome. On these builds `/planning:statusline` is optional: with both wired the bars show twice, and when your user settings run `statusline-chain.sh` the mod says so once per session.

**Wiring it — `/planning:statusline`.** The bar needs one entry in your global `~/.claude/settings.json`, and that entry is the one piece a plugin cannot ship: `statusLine` is not a plugin contribution point (a plugin's `settings.json` supports only `agent` and `subagentStatusLine`). So the plugin ships the parts — `scripts/statusline-chain.sh`, which runs your existing statusline first and appends the bar on the next line, resolving the renderer as its own sibling so it carries no absolute path — and `/planning:statusline install` generates the pointer. `status` reports what is wired, and the installer refuses to clobber a third-party `statusLine` without `--force`. What it can preserve as that base is a plain `bash <script>` entry; anything else (a `node` command, a pipeline, arguments of its own) is replaced under `--force`, reported on stderr, and kept in the timestamped backup. `remove` takes the bar back out — restoring a preserved base if there was one, otherwise clearing the key. Wiring is **global and one-time**, not per project.

**Running under a supervisor (the supervisor ships separately).** When a supervisor manages the session, `PLANNING_SUPERVISOR_ID_CMD` names its identity command (run with `PLANNING_HANDOFF_ROOT` set to the call's resolved root, so a supervisor may learn where this session's envelopes appear; one that ignores it loses nothing, and a command that takes no arguments still works) and a handoff also writes a `ready` envelope to `<repo>/.claude/handoffs/` (through `skills/executing-plans/scripts/handoff-envelope.py`). The supervisor launches a fresh session of the same project and profile and types `/planning:executing-plans --adopt-handoff <id>`. That session verifies the handoff, writes `accepted` or `failed`, and only after `accepted` does the supervisor stop the old one. A supervisor writes `request.json` to ask for a rollover; the running session honours it at its next gate as the `rule requested` stop. Unset, every envelope write is a no-op; the id still rides the `RESUME HERE` block and the state file, and the manual "resume in a fresh session" path still works. Protocol: [`references/handoff-protocol.md`](references/handoff-protocol.md); the handoff steps: `skills/executing-plans/references/session-handoff.md`.

**Triggers:** "execute this plan", "run the plan", "drive this plan to green", "work the plan in plan.md".

Dispatch routing is table-driven: `skills/executing-plans/references/stack-routing.md` routes each `Dispatch: YES` task to a subagent. This plugin's own work goes to its agents (`planning:design-handoff-reproducer`, `planning:architecture-researcher`, `planning:code-reviewer`); stack work goes to a stack-specialist agent, if one is installed whose description matches the stack, otherwise `general-purpose`, with the stack's skill if one is installed. The table routes nothing else: a `Dispatch: NO` task runs inline. A CI-enforced `validate-stack-routing.py` check reads every cell of the file's tables and fails the build on any agent or skill this plugin does not ship, and on any `<plugin>:<name>` id, backticked or not, from another plugin.

### `applying-design-handoff`

Redesigns an app to **precisely reproduce a Claude Design handoff pack** (the spec bundle from claude.ai/design — tokens, components, layout, assets), reshaping functionality to fit the design where they conflict. Auto-detects the input (a local exported bundle or a live claude.ai design-system project via the `DesignSync` tool), inventories the app and its `workflow-spec` contracts, builds a design→app fidelity map, and writes a **reconciliation report** — the design wins, but every behavior change is declared via `workflow-spec` (`Changes`/`Removes WF-*`) and destructive changes require user sign-off. Implementation is cross-platform: it delegates to the **`design-handoff-reproducer`** subagent for precise per-slice reproduction, briefed with whatever stack skill the routing table names for the surface, then runs a fidelity verify loop (separate evaluator, rubric-graded, max 3 iterations). `executing-plans` drives it for a design-handoff/redesign task and fires the fidelity loop as a stage-gate hook.

**Triggers:** "reproduce this design", "apply the handoff pack", "redesign to match the design", "implement the Claude Design spec".

### `honest-gates`

The integrity contract behind every gate in this plugin — and any acceptance check, test command, or "done" claim elsewhere. A gate is **GREEN** only when its real command ran *here* and passed; otherwise it is **RED** or **BLOCKED**. Never a stubbed task, fabricated evidence, a hidden exclusion, or a self-graded miss. Includes escalation rules for a genuinely blocked gate, so "I couldn't run it" stays distinguishable from "it passed". Applies eagerly — it does not wait to be asked.

**Triggers:** any point where something must pass, build, run, or be measured — before reporting a gate green, registering a build/test task, or recording test/benchmark evidence.

### `backlog`

Owns the per-project deferred-work register at `<records home>/backlog.md` (the repo's `docs/` unless a records resolver is configured; an unreachable records home stops the command). Append on defer, remove on implement, list on plan research. **It admits four kinds:** a significant improvement, a non-urgent decision the user must make, work the user explicitly chose to defer, and a defect outside the work in hand. `add` refuses a defect in what the running plan built: that is fixed, or the work is cut back. It also has:

- `unify <project-path>` — derive backlog candidates from this project's plans via the parser rules in `planning-projects/references/plan-parser.md` (`backlog/scripts/backlog-unify.py`). Dedups by exact `Source` string equality. Dry-run by default.
- `complete <BL-NNN> --summary "<text>"` — archive a backlog item as a short `<records home>/plans/YYYY-MM-DD-<slug>-done.md` plan-summary and remove the entry. Commit convention `Closes BL-NNN` remains the audit trail.

**Triggers:** "add to backlog", "defer this", "what's in the backlog", "BL-NNN is done", "unify plans and backlog for this project".

### `decisions`

Owns the project's architectural-decision register, `<records home>/decisions.md`
(`DEC-NNN`). Every entry carries the **reason** behind the choice: the constraint,
the evidence, the rejected alternative, the accepted cost.

- `add` / `list` / `read` — record and consult decisions for one project.
- `relevant` — **the question planning and execution actually ask:** which recorded
  decisions constrain the work in front of me? Returns a digest of the project's register
  and of any register the configured records resolver lists, rather than raw files.
  Superseded entries come back **marked, not filtered** — "we believed X and stopped" is
  what stops the rejected approach being re-proposed; malformed blocks come back
  **flagged, not dropped**.
- `supersede` — replace a decision that no longer holds. The old entry stays, marked
  `superseded by DEC-NNN`; its reason is the record of what was believed and why.

Underneath `relevant` is a deterministic script you can also run directly:

```bash
python3 <plugin>/skills/decisions/scripts/decisions-relevant.py --project <repo> --format json
```

An unreachable records home is exit 2, never an empty digest. A brand-new project with no
`decisions.md` yet gets `project_register: absent` and still receives any register the
resolver lists: an absent register never means "no decisions apply".

### `project-maturity`

Scaffolds and audits a per-project `<records home>/MATURITY.md` checklist across six publishing-readiness axes: Documentation, Security, Packaging, UI/UX, i18n, Testing & CI. Three subcommands:

- `init <project-path>` — scaffold MATURITY.md from a template.
- `audit <project-path> [--write]` — run deterministic auto-detectors (file globs, security-report findings parse, packaging-recipe presence, locale dirs, CI workflow detection). Dry-run by default. Never overwrites manual `[x] claim:` lines.
- `get <project-path>` — return parsed state as JSON for a caller (for example a cross-project plugin, if one is installed).

**Triggers:** "scaffold maturity", "is this ready to publish", "ship-readiness", "init MATURITY.md".

### `migrating-plans`

Brings a plan written by an earlier version of this plugin to the current format, keeping the work already done. One run takes one master and its unfinished sub-plans, or one plan. `plan-migrate.py inspect` reads each file's state and its gaps against today's format (`references/format-generations.md`); a partly executed plan is rewritten in place, a never-started one is planned again through `planning-projects`. Every file it writes is first copied to `.pre-migrate/<name>.orig`, and `plan-migrate.py verify` must pass before a file is reported migrated: it refuses a rewrite that drops, un-ticks, moves or edits done work, or ticks work without the owner's quoted answer.

**Triggers:** "migrate this plan", "upgrade my old plans", "convert this plan to the new format".

The UI/UX icon auto-detector recognizes the WebExtension layout — an `icons/` dir holding `icon*.{png,svg}` beside a `manifest.json` (e.g. `mozilla/icons/`, `chrome/icons/`, or root `icons/`) — in addition to root-level `icon.*`/`app-icon.*` and Android `res/mipmap-*`.

## Agents

Three subagents ship with the plugin, dispatched by their owning skill. You don't normally invoke them directly, though you can.

### `code-reviewer`

Reviews a completed task, a commit or a set of changes against the plan and coding standards, and reports findings graded Critical / Important / Suggestion. `executing-plans` dispatches it for its code reviews. It never edits, commits or switches branches.

**Model:** `sonnet`. **Tools:** read-only — `Read`, `Grep`, `Glob`, and read-only `git` (`diff`, `log`, `show`, `blame`, `status`).

### `architecture-researcher`

Researches **one** candidate architecture (a pattern plus a concrete module layout) and returns cited findings: evidence, a directory tree, boundary definitions, and risks. `architecting-projects` fans out one per candidate, in parallel, then discards any uncited claim before building the comparison matrix.

**Model:** `sonnet`. **Tools:** read-only plus `WebFetch`/`WebSearch` — it researches, it does not write code.

### `design-handoff-reproducer`

Reproduces **one** slice of a Claude Design handoff pack (a component or screen, plus its tokens and assets) precisely in the target stack, self-checking against the fidelity rubric. Dispatched per slice by `applying-design-handoff`. It reproduces; it does not design — and it **FLAGs** a behavior change back to the caller rather than applying one.

**Model:** `sonnet`. **Tools:** `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`.

## Hooks

### `plan-continue` — **off by default**

A `Stop` hook (`hooks/hooks.json` → `hooks/plan-continue.sh`) that refuses a turn ending on a
promise or an approval question while a plan is in flight, so an authorized run doesn't sit
waiting for you to say "carry on". An owned run is sent on while it is working or repairing, and
once it is finished with only its master's close-out left, unless the message asks under
`ACTION NEEDED`. On a state file from before runs had an owner it returns `{"decision":"block"}`
only when `.claude/plan-progress.json` reads `preflight`/`task`/`gate` **and** the last message
matches a promise (*"Next: Task 2.4"*, *"I'll start…"*) or an approval question (*"say the
word"*, *"ready to start Stage 2"*) while matching neither a wait marker (*"waiting on"*,
*"once it reports"*) nor an `ACTION NEEDED` block.

That distinction is the point: a turn that ends **waiting** on a dispatched reviewer is
correct on this host — Claude Code re-invokes when the agent reports — so blocking it would
spin. Measured over 39 turn ends (two sessions executing one master plan, 2026-08-29/30):
7/7 promise-shaped stops caught, 0 of the 30 legitimate waits blocked, and 1 of the 2 turn
ends that were neither blocked.

Enable per project in `.claude/settings.json`:

```json
{ "env": { "PLAN_CONTINUE": "1" } }
```

`PLAN_CONTINUE_MAX` (default 3) bounds continuations while the plan does not move. It fails
open on every unexpected condition and always exits 0. Full contract:
`skills/executing-plans/references/plan-continue-hook.md`.

### Run card — **on, silent outside a plan run**

A hook on `SessionStart`, matcher `compact` (`hooks/hooks.json` → `hooks/run-card.sh`). After a
compaction, automatic or manual, it gives the model the run's plan, stage and task and the
calls it needs next, at most 2,400 characters. Of the runs in the repo's worktrees it is the
one the session drives, read from the session's transcript; a session that drives none gets
the run in its own folder, or nothing. After a sub-plan's `finish` it says what the master is
still owed. Every error prints nothing and exits 0.

## Where artifacts live

Records live in the project's **records home**: the repo's `docs/` when nothing is
configured, or wherever a configured records resolver says
(`docs/configuration.md`, `references/records-resolver.md`). Every skill asks
`lib/records_home.py`; an unreachable records home stops the skill and creates nothing.

| Artifact | Path | Written by |
|---|---|---|
| Plans (all rungs) | `<records home>/plans/YYYY-MM-DD-<topic>-plan.md` | `planning-projects` |
| Architecture docs | `<records home>/plans/YYYY-MM-DD-<topic>-architecture.md` | `architecting-projects` |
| Backlog | `<records home>/backlog.md` | `backlog` |
| Decisions | `<records home>/decisions.md` | `decisions` |
| Maturity | `<records home>/MATURITY.md` | `project-maturity` |
| Behavior contracts | `<repo>/docs/workflows/` | `workflow-spec` |
| Live execution state | `<repo>/.claude/plan-progress.json` | `executing-plans` (private, gitignored; owned v2 terminal evidence retained) |

## Worked example

```text
/plugin install planning@staged-planning

"I want to add offline sync"
```

`brainstorming` fires and works through purpose, constraints, and alternatives, asking only what it cannot infer, in batches. Because the design has a structural surface, it hands off to `architecting-projects`, which fans out `architecture-researcher` agents over 2–4 candidates and presents a comparison matrix for your explicit approval, then writes the `ARCH-NN` doc.

```text
"plan it"
```

`planning-projects` triages a format first, runs its research phase (online sources, backlog scan, workflow specs, the architecture doc, and the **decisions scan**), and writes a staged plan whose structure-creating tasks cite `ARCH-NN` and whose constrained tasks cite `Honors DEC-NNN`.

```text
"execute the plan"
```

`executing-plans` re-checks the decisions for staleness at Preflight, drives Red-Green loops with a commit per green task, fans independent tasks out to subagents, runs the stage gates with their code review, and at close-out bumps versions across every mirror, reconciles the backlog, and records any supersede the plan declared.

## Why a separate plugin

All eleven skills reference each other by name (handoffs from brainstorming → architecting-projects → planning-projects → executing-plans; executing-plans → applying-design-handoff for redesign tasks; planning-projects/executing-plans ↔ backlog, decisions and workflow-spec; migrating-plans → planning-projects for a plan written again; and honest-gates binding every gate the pipeline reports). Splitting them across plugins would break the handoffs. They have no transitive runtime dependencies and can be installed alongside any other plugin without conflict.

## Owned execution protocol (development contract)

`skills/executing-plans/scripts/plan-state.py` and its required sibling `plan_state.py`
implement the versioned state API. Use expected revision and operation id; preserve
completed versus reserved repair and scoped owner amendments. Readers and Stop
adapters consume the same validated state. The contract is
[execution-state-contract.md](skills/executing-plans/references/execution-state-contract.md).

## License

MIT
