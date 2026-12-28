# Progress state file

`<repo-root>/.claude/plan-progress.json` is the run's execution state. On OpenCode the
package's TUI part draws it on its own lines directly above the prompt, in the
`session.composer.top` slot, every 2 seconds, each row as Claude Code's status line shows
it (the tree glyph under a master, the 20-cell bar, the same colours). That slot exists in a
session only, so the home screen shows no bar: `src/tui.tsx`, exported as `./tui`, through
the same `plan-progress.py` renderer every host ships, so a run started in any agent shows
here. It shows once the package is
listed in `plugins` in `~/.config/opencode/opencode.json`; that one entry loads its TUI part
too. The
core plugin's status-line installer, its chain script and the Claude Code band have no
OpenCode surface, and this package ships none of them. The file is written at every
transition whether or not the slot shows it, because it is the recoverable execution state:
the gate checks, the next session and any reader learn from it where the run got to.

Every run is an owned v2 run, started by `init` at Preflight. The
[execution-state contract](execution-state-contract.md) operations are the only writers.
Keep the snapshot after finish: it is the run's terminal evidence.
The next `init` moves a finished snapshot to `.claude/plan-state-archive/<run_id>.json`
itself, on the run's branch or another; never move state files by hand unless a refusal asks for it. A
refusal about a leftover run ends with the command to run (`plan-state.py release` for one whose snapshot,
branch or folder is gone). A damaged file names its fault and no command: report it to the owner.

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
| A handoff at a gate | `set-blocker` | the five Stop-condition fields with disposition `handoff`, plus the measured `reason` and the `handoff_id` minted by `handoff-envelope.py new-id` |
| Close-out starts | `transition` | `{"phase": "closeout"}` |
| Close-out's last step | `finish` | `{"evidence": "<the Completed line and its commit>"}` — refused until the plan has its closing line, and while `**Completed:**` stands over a `[~]` gate box with no `**Blocked-accepted:**` line; the refusal prints the line to write |

`show` (payload `{}`) prints the state and needs neither option.
Readers (the gate checks, the next session) consume phase/task/plan projections and
structured blocker metadata.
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
| The executor stops at a stage gate on a `handoff` verdict from `context-usage.py` | `phase: "handoff"`, `stage`, `reason` (that script's `reason:` text verbatim, e.g. "context: … is 72.9% > 60%") |
| Close-out finishes (last step) | clear it with `plan-state.py release`, which keeps a copy |

Schema (all on one line is fine):

```json
{"plan": "plans/foo-plan.md", "phase": "task", "stage": 2,
 "task": "2.3", "task_desc": "parse config entries",
 "updated": "<ISO-8601 UTC now>"}
```

`plan` is the plan file's path — absolute, or relative to the repo root.
Always refresh `updated` from the clock, never a placeholder: it is the next reader's only
record of when the run last moved. Nothing on OpenCode acts on its age.

`remediation_round` is optional and only meaningful with `phase: "gate"` — set it
when a gate is being re-run after a failure, so a loop that is quietly on its third
round is visible in the file rather than inferred. Omit it on a gate's first run.
`remediation_budget` is likewise optional and only changes the denominator.

`reason` is only meaningful with `phase: "handoff"`. Copy it verbatim from the `reason:`
line `context-usage.py` printed with its `handoff` verdict — do not paraphrase it, because it
is the one record of which measured rule fired. The bar does not show it, so the field is
read by the next session and anyone who opens the file:

```json
{"plan": "plans/foo-plan.md", "phase": "handoff", "stage": 2,
 "reason": "rule context: now=…", "updated": "<ISO-8601 UTC now>"}
```

## Readers on OpenCode

**The idle hook reads it.** OpenCode has no Stop hook. Unless
`OPENCODE_PLAN_CONTINUE=0`, the package's `experimental.idle` hook reads the state when a turn
ends and continues a run that is in flight (`plan-continue-hook.md`); a state write never
holds the session. The `phase` values stay a contract all the same — `blocked`,
`closeout` and `handoff` are what a stop on purpose looks like to the next reader, and a
placeholder or hand-written `updated` misdates the run for that reader.

**The gate checks.** The package's `../scripts/plan-progress.py` is the core script: the
renderer the TUI slot draws, and `--budget-check` and `--stage-order-check`. `--budget-check` reads the remediation accounts this
file records, so recording each round accurately is not bookkeeping on OpenCode: it is the
input to the one check that can stop a runaway remediation loop. Run it from the repo root by
the package path, and read it by what it printed (`gate-failure-procedure.md` § The read-only
budget projection). The slot shows the core's bar markers (`⊘ GATE BLOCKED`, `⚠ status
lag`, `⊘ STAGE ORDER`, `↻N/M`, `⏸ HANDOFF`) only while OpenCode is open; `--stage-order-check`
exits 2 with its reason printed on the condition `⊘ STAGE ORDER` shows.

**The todo list — only when this session has the `todowrite` tool.** Where it is listed,
mirror each transition this file records into it — task start, task green, gate open, gate
green, close-out — with the current stage's tasks as its items. It is a tool call, so it
leaves the turn running, like the state write beside it. Where it is not listed, the state
file and the plan's `Status:` fields stay the record; never post the count as a message
instead.

Done/total counts are **not** in the file — they come from the plan's authoritative `Status:`
fields, so a forgotten update can never record wrong progress, only a wrong current-task
label. The file is private local derived state: never commit it — during the git bootstrap,
ensure `.claude/plan-progress.json` is gitignored (append it if the repo doesn't already
ignore it). For a master plan, the
state file always points at the **sub-plan** currently executing.

**The plan view.** In a session the person types `/plan-view` (or picks "Plan view" in the
command palette) to open the whole plan in a panel beside the chat: every plan in flight, a
master's sub-plans, each stage with its gate count, each task with its mark and `▶` on the one
the run is on. It redraws with the bar, from the same file and the plan. `/plan-view` again, or
`q` in the panel, closes it; the host's `<leader>right` puts the keyboard in it to scroll. Only
the person opens it: no tool call does.

**Not shipped here:** the status-line installer and chain script, the Claude Code band, and
the live-window sidecar `.claude/plan-context.json` that only the Claude
Code planning mod writes. The bar needs only the `plugins` entry above.
