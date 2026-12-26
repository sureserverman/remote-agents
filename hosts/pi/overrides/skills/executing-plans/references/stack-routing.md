# Stack routing — which role (and stack skill) gets a task

Read by `executing-plans` at Step 3.2 and by `dispatch.md` (the brief and the
dispatch). It answers two questions for a ready task: **should this go to a child
agent at all**, and if so **which role, and which stack skill should that child load
first**.

The point is *context hygiene*, not speed or token thrift. A child runs in its own
context window and returns only a condensed result, so the orchestrator's window stays
focused on plan state and stage gates instead of filling with file dumps, build logs,
and search noise.

---

## Decision rule — the field decides

**Caveats (don't oversell delegation):**

- It is **not** a token saving: the child's tokens still count.
- Children start fresh: no conversation history, no previously-read files, no
  already-invoked skills. Brief them completely (`dispatch.md` § Brief each agent).
- Children cannot talk to each other — only the orchestrator integrates their results.

`Dispatch: YES` tasks are the only tasks this table routes. A `Dispatch: NO` task runs
inline.

Pi has no native subagent types: the package extension exposes the shipped roles in
`<planning-plugin>/agents/` through its dispatch adapter when it is enabled. When the
adapter is unavailable, a `Dispatch: YES` task runs inline in the parent session, which
is an ordinary outcome.

---

## Routing table

Match by what the task touches. Pick the most specific row that fits. Stack work goes to
whatever is **installed** — an installed skill or a role whose description matches the
task's stack; when none matches, the parent runs the task inline from the brief alone and
says so in the brief. `<planning-plugin>` is the installed package folder.

| Task / stack signal | Agent role | Stack skill the child loads first |
|---|---|---|
| A language, framework, platform or domain stack — source files, build files, UI screens, game design, catalog translation | an installed skill's stack role when present; otherwise inline in the parent session | the stack's skill, if one is installed |
| Reproduce a Claude Design handoff pack (redesign to spec, any stack) | `design-handoff-reproducer` | `applying-design-handoff` |
| Research ONE architecture candidate — evidence, layout, libraries (any stack) | `architecture-researcher` | `architecting-projects` (dispatching context only — the skill orchestrates, the role researches) |
| Find-and-fix investigation, unknown location | `architecture-researcher`, then inline in the parent session | — |
| Independent review of an integrated diff | `code-reviewer` | — |
| No other fit | inline in the parent session | — |

When the table names a stack skill, put it in the dispatched role's prompt
(`## Stack skill — invoke <skill> first`) so the delegate authors to the stack's
conventions instead of generic defaults.

The **design-handoff redesign** row carries the redesign path on its own: the
`applying-design-handoff` skill orchestrates and dispatches `design-handoff-reproducer`
for precise per-slice reproduction. Platform idiom is the dispatched role's job,
informed by an installed skill matching the TARGET stack — not this row, which names
`applying-design-handoff`. When none is installed, the role works from its own
judgment; there is no separate per-surface UI agent to pair it with.

**Exception — Garmin Connect IQ / Monkey C** (`*.mc`, `monkey.jungle`, `manifest.xml`, watch
face / data field / widget / glance). A Claude Design handoff pack is a visual
HTML/component spec; it does **not** map onto Monkey C's resource-layout / `Dc` model. Do
not drive Connect IQ work through `applying-design-handoff` for precise reproduction —
treat a handoff pack there as loose visual inspiration, not a fidelity target.

---

## Not every routed role can commit

A role product's `tools:` line may hold no shell or no git write. Read it before
dispatch. Such a task can still be dispatched: tell the role to make the edits and
report, then run the task's `Test:` and write the commit from this session. The parent
alone integrates, ticks, commits and hands off.

## Keeping this table honest

Every agent and skill this table names must resolve to a role or skill this package
ships. `../scripts/validate-stack-routing.py` checks this and fails on drift
(renamed/removed role, typo, a name from another package).
In the source repository it runs in CI as one of the validators `scripts/run-tests.sh`
runs (the script is not part of the installed package); from that repository's root, run
it with:

```
python3 core/skills/executing-plans/scripts/validate-stack-routing.py
```
