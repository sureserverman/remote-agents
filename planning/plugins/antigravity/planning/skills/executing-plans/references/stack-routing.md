# Stack routing — which subagent (and stack skill) gets a task

Read by `executing-plans` at Step 3.2 and by `dispatch.md` (the brief and the
dispatch). It answers two questions for a ready task: **should
this go to a subagent at all**, and if so **which subagent type, and which stack
skill should that subagent load first**.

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

`Dispatch: YES` tasks are the only tasks this table routes .
A `Dispatch: NO` task runs inline.

---

## Routing table

Match by what the task touches. Pick the most specific row that fits; fall through to
`general-worker` when nothing does.

Agent names are the bare names Antigravity dispatches with `invoke_subagent`: this
plugin's agents (`code-reviewer`, `architecture-researcher`, `design-handoff-reproducer`,
`goal-evaluator`, `general-worker`) and any installed agent are bare. The table names no other plugin's agent or skill.
Stack work goes to whatever is **installed**: read the agents and skills the session
lists, and pick the one whose description matches the task's stack. When none matches,
dispatch `general-worker` working from the task brief alone, and say so in the brief.
`../scripts/validate-stack-routing.py` fails on any row naming an agent or skill this
plugin does not ship.

| Task / stack signal | Subagent type | Stack skill the subagent loads first |
|---|---|---|
| A language, framework, platform or domain stack — source files, build files, UI screens, game design, catalog translation | an installed agent whose description matches the stack; otherwise `general-worker` | the stack's skill, if one is installed |
| Reproduce a Claude Design handoff pack (redesign to spec, any stack) | `design-handoff-reproducer` | `applying-design-handoff` |
| Research ONE architecture candidate — evidence, layout, libraries (any stack) | `architecture-researcher` | `architecting-projects` (dispatching context only — the skill orchestrates, the agent researches) |
| Find-and-fix investigation, unknown location | `architecture-researcher` then `general-worker` | — |
| Independent review of an integrated diff | `code-reviewer` | — |
| Fresh goal evaluation at the final gate | `goal-evaluator` | — |
| Nothing above fits | `general-worker` | — |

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

An installed stack agent's `tools:` line may hold no shell or no git write. Read it before
dispatch. Such a task can still be dispatched: tell the agent to make the edits and report, then
run the task's `Test:` and write the commit from this session.

## Resolving a capability whose plugin isn't enabled

The table names this plugin's agents and skills. With `invoke_subagent`, use an
Antigravity agent's bare role name and a clean brief. When a role is not installed or its
plugin is disabled, dispatch `general-worker` with the missing role's Markdown body from
the installed plugin's `agents/` injected as its operating instructions (below its
frontmatter), or with the skill's `skills/<name>/SKILL.md` text when a skill is needed. Skills load by their
bare slash name when the plugin is enabled. Resolve the plugin folder through
`<planning-plugin>` or the installed plugin directory, and confirm the file exists with
`read_file` before relying on it.

---

## Keeping this table honest

Every agent and skill this table names must resolve to a built-in or an agent or skill
this plugin ships. `../scripts/validate-stack-routing.py` checks this and fails on drift
(renamed/removed agent, typo, a name from another plugin).
In the source repository it runs in CI as one of the validators `scripts/run-tests.sh`
runs (the script is not part of the installed plugin); from that repository's root, run
it with:

```
python3 core/skills/executing-plans/scripts/validate-stack-routing.py
```
