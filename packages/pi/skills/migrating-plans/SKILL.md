---
name: migrating-plans
description: Use to bring a plan written by an earlier version of this plugin up to the current format, keeping the work already done. Triggers on "migrate this plan", "upgrade my old plans", "convert this plan to the new format". One run takes one master and its unfinished sub-plans, or one plan.
---

> On Pi, `<planning-plugin>` is this package's installed folder: the folder that
> holds `package.json` and `skills/`. In a shell command use its absolute path,
> quoted. Invoke a skill with `/skill:<name>` or load it by name. Role agents
> ship as data in `agents/`. Ask the owner with the extension UI (`ctx.ui.select`
> or `ctx.ui.input`) and wait for the answer; in non-interactive mode persist the
> pending question and stop safely. A timeout or cancellation is never consent.
# Migrating Plans

Bring an old plan to today's format without losing a line of its history. A script reads
and checks; you rewrite. One run takes **one master and its unfinished sub-plans, or one
standalone plan**.

**Announce at start:** "Using the migrating-plans skill on `<plan>`."

The script is `python3 <planning-plugin>/skills/migrating-plans/scripts/plan-migrate.py`
(below: `plan-migrate.py`). Its subcommands:

- `plan-migrate.py inspect [--json] [--repo <project repo>] <plan>` — the state, action and
  gaps of the plan, or of a master and every sub-plan its register links.
- `plan-migrate.py gaps` — the gap IDs `inspect` can report.
  `references/format-generations.md` gives the version that made each one and its fix.
- `plan-migrate.py snapshot <plan>` — copies the plan to `.pre-migrate/<name>.orig` beside
  it.
- `plan-migrate.py verify <plan> --before <snapshot>` after an in-place rewrite, or
  `plan-migrate.py verify <plan> --regenerated` after a regeneration.

Exit codes:
- **Exit 0:** done.
- **Exit 1:** `verify` printed findings, one per line with its class, or `snapshot` refused
  because a copy or a fingerprint already exists.
- **Exit 2:** usage, a file that cannot be read or written, or `verify` refused its inputs
  (not this plan's snapshot, no plan in it, plan unchanged, snapshot stale).
- **Exit 3:** `inspect` found no plan structure.

## Inspect

Resolve the plan's project repository: the repo the plan's tasks commit in; ask the owner
if the plan does not name it. Then run `inspect --repo <project repo>` on the named plan:
on a master it reads every sub-plan too. Without `--repo`, the report says the run state was
not checked, and a run in flight goes unseen; with it, a clean check names the repo checked. **Exit 3** means the file is a
note, or its task headings are in a form the script cannot read. Report that and stop; such
a plan is rewritten through `planning-projects` by the owner's choice.

Each row's action decides what happens to that file:

- **`skip`**: completed, abandoned, or done with no close-out. Write nothing. If every row
  is `skip`, report `nothing to migrate` and stop.
- **`in-place`**: partly executed. Rewrite the file where it is (§ Rewrite in place).
- **`regenerate`**: never started. Write the plan new at the same path (§ Regenerate).
- **`ask`**: a task's done-state is not in the document (`unknown_stages`), or rests only on
  a commit subject (`confirm_stages`). Ask the owner (§ One owner round), then act on the answer: work
  done makes the file `in-place`; nothing done makes it `regenerate`. A master reads `ask`
  through its sub-plans' rows; it then takes `in-place`. No answer: that file is not written.
- **`refuse`**: a run is in flight for the plan, a legacy run state names it, a register
  link is missing, or the run state cannot be read. Any `refuse` row stops the whole run
  before any write. Name the run id to finish or stop, or the link to fix. The owner stops a
  run by cancelling it: `plan-state.py set-blocker` with `cancelled: true` and their words as
  `owner_source`, in that run's repo and branch. A stopped run no longer refuses.

A legacy run state (no `schema_version`) is a run from an earlier version: the report gives
its `plan-state.py migrate` command, which brings it under today's tools so the owner can
finish or stop it. Fill each `<…>` from the legacy file or the owner's answer, never by
guess; then stop, and migrate the plan after that run ends. Never edit
`.claude/plan-progress.json` by hand.

The set is migrated only when every row that is not `skip` was written and verified.

## One owner round

Ask everything in one batched round, before any write:

- For each stage in `unknown_stages`: which of its tasks were done.
- For each stage in `confirm_stages`: whether the commits named in the report really
  finished those tasks.
- Any gap `G-OWNER-MISSING` or `G-RULES`: the questions the plan's execution will stop
  for, asked from `../planning-projects/references/owner-decisions.md`, and recorded in its
  form. A `G-OWNER-FORM` entry is rewritten, not asked (§ Rewrite in place), unless it cannot keep the
  owner's words.

Quote each answer, dated. An answer you did not get is not an answer: never write an owner
quote the owner did not give. A question the owner leaves open is recorded `ask at
execution`. For a live check on copies, say so in the `**Migrated:**` line and invent no
quote.

## Snapshot

Run `snapshot` on each file you will write, **before any write to it**. **Exit 1** means a
copy already exists. If the message says it is identical to the plan, that copy is this
plan's snapshot; go on. Otherwise, if this run wrote the plan after that snapshot (a run
cut short), go on to § Verify against it; if not, stop and tell the owner. Never delete, move or overwrite
anything in `.pre-migrate/`; setting an old snapshot aside is the owner's call.

## Rewrite in place

Finished stages, done and `[~]` tasks, and every ticked box are history:

- A done or `[~]` task keeps its heading and every line of its body. The only addition
  allowed is one bare `- **Status:** [x]` (or `[~]`) line as its first field, when it had
  none.
- A finished stage keeps its text. A ticked box stays ticked, with the same words, under the
  same stage.
- A task is ticked `[x]` only on a recorded answer. So is a newly ticked box.

Bring the open part to today's rules, one gap at a time, from `inspect`'s list and
`references/format-generations.md`:

- `- **Status:** [ ]` on each open task;
- `Dispatch:` for `Parallel:`;
- `**Outcomes:**` on the open stages, from the Goal and the Research Summary;
- `### Stage N Gate` headings;
- one `(goal)` check, in the final gate;
- the owner decisions: each `G-OWNER-FORM` entry rewritten to the strict form with the
  owner's quoted words and date kept. One entry covers one position, so an entry naming two
  open stages is split into one per stage, the same answer under each; a qualifier the form
  cannot name moves into the decision text;
- the validators' `V-` classes.

A master with no gap gets only the `**Migrated:**` line, naming what each sub-plan became.

Under `Date:`, add a new line:

`**Migrated:** <date> — from <gap IDs>; done-state evidence: Stage N: <status|checkbox|commit <sha>>, owner, <date>: "<their words>"; …`

Label each piece of evidence `Stage N:`, `Sub-plan N:` or `Preflight:`. Every task you tick
and every box you tick needs the owner's quote under its own label.

## Regenerate

A never-started plan is planned again through `planning-projects`:
- `../planning-projects/references/plan-document-template.md`;
- its owner-decision round (`../planning-projects/references/owner-decisions.md`);
- its validators and its Dry run.

Do not use a copy of those here. The old plan is the request; its Research Summary and
Goal carry over where they still hold, and so do its `## Owner decisions` entries, quotes
and dates kept, so the owner is not asked again. Write the result to the same path. Under `Date:`,
add `**Supersedes:** \`.pre-migrate/<name>.orig\``, and add a `**Migrated:**` line when the
owner answered for unknown stages. A regenerated plan starts with nothing done: no `[x]` or
`[~]` task, no ticked box.

## Verify

Run `verify` on every file you wrote: `--before <its snapshot>` after § Rewrite in place, or
`--regenerated` after § Regenerate. On a master, verify the sub-plans first and the master last, and
edit no file after its `verify` passed. A plan is reported migrated only when `verify` exits
0 for it. On exit 1, read each finding:

- A kept-work class means the rewrite lost history: `DROPPED-HEADING`, `DONE-UNTICKED`,
  `PARTIAL-UNTICKED`, `DONE-EDITED`, `DONE-MOVED`, `GATE-UNTICKED`, `DUPLICATE-ID` or
  `CLOSED-BY-MIGRATION`. Restore that history from the snapshot.
- `EVIDENCE-MISSING` means a tick has no recorded answer. Untick it, or ask.
- `MIGRATED-MISSING`, `SUPERSEDES-MISSING`: add the line § Rewrite in place or § Regenerate names.
- `REGENERATED-DONE-WORK`: the plan had work done; migrate it in place, not anew.
  `REGENERATED-CLAIMS-WORK`: a regenerated plan claims none.
- `REGISTER-*`: the master's register disagrees with its sub-plans; `CONTRACT-*`: a
  contract warning the rewrite added.
- `G-` and `V-` classes are format work still open in the open part.

Repair and re-run. If you cannot make it pass, copy the snapshot's bytes back over the plan
and report the file as not migrated. Never report a plan migrated while its `verify` fails.
**Exit 2** names a misuse. A stale snapshot means the plan changed since an earlier
`verify` passed; the owner sets that file's `.orig` and `.verified` aside before a new run.

## Report

Per file: its action, its snapshot path, the gaps it closed, and the owner answers it
recorded. Then list the files skipped or refused, and why. `.pre-migrate/` is the plans'
only history in a records home outside git: say where it is.
