# Stack routing — which subagent (and stack skill) gets a task

Read by `executing-plans` at Step 3.2 and by `dispatch.md` (the brief and the
dispatch). It answers two questions for a ready task: **should
this go to a subagent at all**, and if so **which agent, and which stack skill should
that agent load first**. On OpenCode a subagent is dispatched by a task-tool call naming
the agent; the calling agent needs the `subagent` permission.

The point is *context hygiene*, not speed or token thrift. A subagent runs in its
own context window and returns only a condensed result, so the orchestrator's
window stays focused on plan state and stage gates instead of filling with file
dumps, build logs, and search noise. (Anthropic, "Create custom subagents" and
"Effective context engineering for AI agents".)

---

## Decision rule — the field decides

**Caveats (don't oversell delegation):**

- It is **not** a token saving: the subagent's tokens still count.
- Subagents start fresh: no conversation history, no previously-read files, no
  already-invoked skills. Brief them completely (`dispatch.md` § Brief each agent).
- Subagents can't talk to each other — only the orchestrator integrates their results.

A `Dispatch: NO` task runs inline.

---

## Routing table

Match by what the task touches. Pick the most specific row that fits; fall through to
`general` when nothing does.

Agent names are written as OpenCode dispatches them, bare: this package's agents
(`code-reviewer`, `architecture-researcher`, `design-handoff-reproducer`) are registered by their file names, and OpenCode's built-ins (`general`,
`explore`) are bare too. OpenCode has no plugin namespacing, so the table names no other
plugin's agent or skill. Stack work goes to whatever is **installed**: read the agents
OpenCode lists and the skills the session can load, and pick the one whose description
matches the task's stack. When none matches, dispatch `general` working from the task
brief alone, and say so in the brief. An older plan that names `general-purpose`, Claude Code's
name for the same role, is answered here too: dispatch `general`. `../scripts/validate-stack-routing.py` fails on any
row naming an agent or skill this package does not ship.

| Task / stack signal | Agent | Stack skill the agent loads first |
|---|---|---|
| A language, framework, platform or domain stack — source files, build files, UI screens, game design, catalog translation | an installed agent whose description matches the stack; otherwise `general` | the stack's skill, if one is installed |
| Reproduce a Claude Design handoff pack (redesign to spec, any stack) | `design-handoff-reproducer` | `applying-design-handoff` |
| Research ONE architecture candidate — evidence, layout, libraries (any stack) | `architecture-researcher` | `architecting-projects` (dispatching context only — the skill orchestrates, the agent researches) |
| Find-and-fix investigation, unknown location | `explore` then `general` | — |
| Independent review of an integrated diff | `code-reviewer` | — |
| Nothing above fits | `general` | — |

When the table names a stack skill, put it in the dispatched agent's prompt
(`## Stack skill — invoke <skill> first`) so the delegate authors to the stack's
conventions instead of generic defaults.

The **design-handoff redesign** row carries the redesign path on its own: the
`applying-design-handoff` skill orchestrates and dispatches
`design-handoff-reproducer` for precise per-slice reproduction. Platform idiom
is the dispatched agent's job, informed by an installed skill matching the TARGET
stack — not this row, which names `applying-design-handoff`. When none is installed, the
agent works from its own judgment; there is no separate per-surface UI agent to pair it
with.

**Exception — Garmin Connect IQ / Monkey C** (`*.mc`, `monkey.jungle`, `manifest.xml`, watch
face / data field / widget / glance). A Claude Design handoff pack is a visual
HTML/component spec; it does **not** map onto Monkey C's resource-layout / `Dc` model. Do
not drive Connect IQ work through `applying-design-handoff` for precise reproduction —
treat a handoff pack there as loose visual inspiration, not a fidelity target.

---

## Not every routed agent can commit

An OpenCode agent declares a `permissions` list of `{action, resource, effect}` rules. One that
denies `edit`, or allows `shell` only for read-only git, cannot commit; read the list in its agent
file before dispatch. Such a task can still be dispatched: tell the agent to make the edits and
report, then run the task's `Test:` and write the commit from this session.

## No capability index on OpenCode — an agent is listed or it does not exist

On Claude Code a plugin can be installed but not enabled, and a capability index at the
marketplace root lets a skill load a disabled plugin's component from disk. OpenCode has
neither: an installed package has no enablement switch, and no capability index sits
beside an install. So that load-from-disk branch **cannot fire here**, and no brief names
a path to load a component from. An agent either appears in OpenCode's agent list (this
package's three, the built-ins, whatever the user installed) or it does not exist: a task
whose stack has no installed agent goes to `general` with the stack skill, if any, named
at the top of its prompt. One of this package's own agents missing from the list is a
broken install — say so, never degrading to `general` silently. A task routed to it runs
inline; a missing `code-reviewer` stops the run.

---

## Keeping this table honest

Every agent and skill this table names must resolve to an OpenCode built-in (`general`,
`explore`) or an agent or skill this package ships. `../scripts/validate-stack-routing.py` checks this and fails on drift
(renamed/removed agent, typo, a name from another plugin).
It ships in this package; from the package root, run it with:

```
python3 skills/executing-plans/scripts/validate-stack-routing.py
```

The source repository's CI runs only the host-neutral copy of this check.
