# Progress state file

`<repo-root>/.claude/plan-progress.json` is the run's execution state. On Codex the
plugin's status-line provider draws it in the footer: `scripts/statusline-provider.py`, an
MCP server that answers through the same `plan-progress.py` renderer every host ships, so a
run started in any agent shows here. The user picks it once: `/statusline` → **Plan
progress**. It needs codex-cli 0.178.0 or later, where Codex's custom status line is on by
default; an older one shows a line saying so. A
provider takes the whole footer, so this one draws the user's `tui.status_line` items
first, as Codex would, and the plan rows under them, each as Claude Code's status line
shows it (the tree glyph under a master, the 20-cell bar, the same colours). The
core plugin's status-line installer, its chain script and the Claude Code band have no Codex
surface, and nothing here runs them. The file is written at every transition whether or not
the footer shows it, because the Stop hook, the gate checks and the next session read it to
learn where the run got to.

Every run is an owned v2 run, started by `init` at Preflight. The
[execution-state contract](execution-state-contract.md) operations are the only writers.
Keep the snapshot after finish: it is the run's terminal evidence.
The next `init` moves a finished snapshot to `.claude/plan-state-archive/<run_id>.json`
itself, on the run's branch or another; never move state files by hand unless a refusal asks for it. A
refusal about a leftover run ends with the command to run (`plan-state.py release` for one whose snapshot,
branch or folder is gone). A damaged file names its fault and no command: report it to the owner.

## Plan view

The user can keep the whole plan open beside the chat: `plan-view.md`, a Markdown file in
their cache folder with every plan in flight, a master's sub-plans, each stage with its gate
count and each task with its mark, shown in Codex's own sidebar. While **Plan progress** is
the status line the file follows the run; otherwise it changes only when `plan_view` is called.

- **In a run's first report**, call the plugin's `plan_view` tool and put the Markdown link it
  returns in the report. Its `cwd` is the folder this Codex session was started in, also when the
  run works in a worktree or another repo: the status line keeps only that folder's file current. A file linked in a message
  is one the user can open: `Ctrl+X`, then `t`, then `plan-view.md` under "Markdown files".
- **When the user asks to see the plan**, call `plan_view`, then `open_in_codex` with
  `{"target": {"type": "file", "path": "<the path it returned>"}}`. The tab opens as a snapshot;
  tell the user that `Ctrl+X`, then `s`, then Enter makes it follow the file.
- Never open the sidebar unasked, and call neither tool when this session does not list it.

## When to call each operation

Run `echo '<payload>' | python3 <planning-plugin>/skills/executing-plans/scripts/plan-state.py <op> --repo <repo root> --expected-revision <N> --operation-id <id>`.
`N` is the `revision` of the last receipt (0 for `init`). Make each `id` new and
descriptive (`s2-t2.3-start`). Re-sending the same id and payload after a lost reply
returns the original receipt.

| When | Operation | Payload |
|------|-----------|---------|
| Preflight starts, on the run's branch (after git bootstrap's branch or worktree) | `init` | `{"plan": "<plan path>", "source": "<the owner's request, quoted>", "scope": "plan"}` |
| A stage opens (Step 3.0, before its first task) | `transition` | `{"phase": "task", "stage": 2}` — no task, so `owner-decision.py match` reads the stage the run is in, not the last gate. A `task` transition naming a `stage` and no `task` empties `task` and `task_desc`, so the bar shows `S2/…` and no task from the stage before. A `gate` transition keeps them, so the status-lag marker still reads the last task at the gate |
| A task starts | `transition` | `{"phase": "task", "stage": 2, "task": "2.3", "task_desc": "<title>"}` |
| A stage gate runs | `transition` | `{"phase": "gate", "stage": 2}` |
| A remediation round starts, is verified, ends | `begin-round`, `record-verification`, `complete-round` | see the contract; the gate must first be named in a `transition` `gate` field |
| A Stop condition halts execution | `set-blocker` | `disposition`, `prevented_operation`, `evidence`, `dependency`, `remaining_work` (contract) |
| A handoff at a gate | `set-blocker` | the five Stop-condition fields with disposition `handoff`, plus the measured `reason` and the minted `handoff_id` |
| Close-out starts | `transition` | `{"phase": "closeout"}` |
| Close-out's last step | `finish` | `{"evidence": "<the Completed line and its commit>"}` — refused until the plan has its closing line, and while `**Completed:**` stands over a `[~]` gate box with no `**Blocked-accepted:**` line; the refusal prints the line to write |

`show` (payload `{}`) prints the state and needs neither option.
Readers (the Stop hook, the gate checks, the next session) consume phase/task/plan
projections and structured blocker metadata.
Do not manually edit its schema, counters, authority or progress receipts.

## Unowned legacy display format (historical compatibility)

The table below describes existing unowned legacy files, not how to write a v2 run.
Migration requires original gate evidence. Legacy-only overwrite/delete instructions
never apply to an owned snapshot.

Historical legacy display transitions:

| When | Write |
|------|-------|
| Preflight starts | `phase: "preflight"` |
| A task starts (incl. re-entering its Red-Green loop) | `phase: "task"`, `stage`, `task` ("2.3"), `task_desc` |
| A stage gate runs | `phase: "gate"`, `stage`, and on a re-run `remediation_round` (+ `remediation_budget` if the plan overrode the default 1) |
| Close-out starts | `phase: "closeout"` |
| A Stop condition halts execution | `phase: "blocked"`, `stage`/`task` if known, `note` (one line, e.g. "cycle budget exhausted") |
| The executor stops at a stage gate on a `handoff` verdict from `context-usage.py` | `phase: "handoff"`, `stage`, `reason` (that script's `reason:` text verbatim, e.g. "context 82% > 80%"), `handoff_id` (the id minted in `session-handoff.md` § On `handoff` step 0, verbatim) |
| Close-out finishes (last step) | clear it with `plan-state.py release`, which keeps a copy |

Schema (all on one line is fine):

```json
{"plan": "plans/foo-plan.md", "phase": "task", "stage": 2,
 "task": "2.3", "task_desc": "parse config entries",
 "updated": "<ISO-8601 UTC now>"}
```

`plan` is the plan file's path — absolute, or relative to the repo root.
Always refresh `updated` from the clock, never a placeholder: a reader marks state older
than 12h as stale, and on Codex the Stop hook then stops continuing the run.

`remediation_round` is optional and only meaningful with `phase: "gate"` — set it
when a gate is being re-run after a failure, so a loop that is quietly on its third
round is visible in the file rather than inferred. Omit it on a gate's first run.
`remediation_budget` is likewise optional and only changes the denominator.

`reason` and `handoff_id` are only meaningful with `phase: "handoff"`. Copy `reason`
verbatim from the `reason:` line `context-usage.py` printed with its `handoff` verdict — do
not paraphrase it, because it is the one record of which measured rule fired. The bar
does not show it, so the field is read by the Stop hook, the next session and anyone who
opens the file.
Copy `handoff_id` verbatim from step 0's `handoff-envelope.py new-id` output — the same id
the `RESUME HERE` block and the `ready` envelope carry:

```json
{"plan": "plans/foo-plan.md", "phase": "handoff", "stage": 2,
 "reason": "rule requested: owner asked for a rollover",
 "handoff_id": "h-0123456789abcdef0123", "updated": "<ISO-8601 UTC now>"}
```

## Readers on Codex

**The Stop hook.** The plugin's Stop hook (`plan-continue-hook.md`) reads an owned run's
`disposition` to decide whether to continue it: `working` and `repairing` continue at every
phase, and a recorded blocker, owner decision, handoff or `finish` lets the turn end, a `finish`
that leaves only the master's close-out to do excepted. On a
legacy state file it reads `phase` instead, where `blocked`, `closeout` and `handoff` let a
run stop on purpose. Either way a placeholder or hand-written `updated` reads as stale by
design. Codex runs a plugin hook only
after the user has trusted it in `/hooks`; until then nothing continues the run, and the
file is read only by the gate checks and the next session.

**The footer's task count — only when `update_plan` is listed.** Codex's footer can show
`Tasks n/m` from the `update_plan` tool, through its `task-progress` status-line item. The
tool is off by default; turning it on is the user's choice, in their Codex config:

```toml
[tools.update_plan]
enabled = true
```

and the count shows only when `task-progress` is also in their `tui.status_line` list and
no status-line provider is selected: a provider is not sent the task list, so the Plan
progress footer leaves the item out. This plugin never writes that config.
- **When `update_plan` is in this session's tool list**, call it at every transition this file
  records — task start, task green, gate open, gate green, close-out — with the current
  stage's tasks as its steps: `in_progress` on the task being executed, `completed` on each
  green one, the stage named in the explanation. It is a tool call, so it leaves the turn
  running, like the state write beside it.
- **When it is not listed, skip this rule.** Nothing draws the count; the state file and the
  plan's `Status:` fields stay the record. Never post the count as a message instead: that is
  noise in the turn, not a substitute.

Done/total counts are **not** in the file — they come from the plan's authoritative `Status:`
fields, so a forgotten update can never record wrong progress, only a wrong current-task
label. The file is private local derived state: never commit it — during the git bootstrap,
ensure `.claude/plan-progress.json` is gitignored (append it if the repo doesn't already
ignore it). For a master plan, the
state file always points at the **sub-plan** currently executing.
