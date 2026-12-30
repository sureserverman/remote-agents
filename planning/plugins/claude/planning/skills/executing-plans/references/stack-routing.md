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
`general-purpose` when nothing does.

Agent names are written as Claude Code dispatches them: this plugin's agents use their
`planning:<agent>` form and built-ins (`general-purpose`, `Explore`) are bare. The table
names no other plugin's agent or skill. Stack work goes to whatever is **installed**: read
the subagent types and skills the session lists, and pick the one whose description
matches the task's stack. When none matches, dispatch `general-purpose` working from the
task brief alone, and say so in the brief. `../scripts/validate-stack-routing.py` fails on
any row naming an agent or skill this plugin does not ship.

| Task / stack signal | Subagent type | Stack skill the subagent loads first |
|---|---|---|
| A language, framework, platform or domain stack — source files, build files, UI screens, game design, catalog translation | an installed agent whose description matches the stack; otherwise `general-purpose` | the stack's skill, if one is installed |
| Reproduce a Claude Design handoff pack (redesign to spec, any stack) | `planning:design-handoff-reproducer` | `applying-design-handoff` |
| Research ONE architecture candidate — evidence, layout, libraries (any stack) | `planning:architecture-researcher` | `architecting-projects` (dispatching context only — the skill orchestrates, the agent researches) |
| Find-and-fix investigation, unknown location | `Explore` then `general-purpose` | — |
| Independent review of an integrated diff | `planning:code-reviewer` | — |
| Nothing above fits | `general-purpose` | — |

When the table names a stack skill, put it in the dispatched agent's prompt
(`## Stack skill — invoke <skill> first`) so the delegate authors to the stack's
conventions instead of generic defaults.

The **design-handoff redesign** row carries the redesign path on its own: the
`applying-design-handoff` skill orchestrates and dispatches
`planning:design-handoff-reproducer` for precise per-slice reproduction. Platform idiom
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

The routing table names agents and skills by the identity Claude Code uses **when
their plugin is enabled** — a registered `<plugin>:<agent>` type, an invocable skill.
But a task can need a capability whose plugin isn't in the current session's
loadout (a fresh project, a narrow task profile). Enablement only controls what
Claude Code *injects and registers* at session start; the component files are on
disk regardless. So resolve the capability from disk instead of assuming it's
registered.

**Find the index.** `capability-index.json` lives at the marketplace repo root and
lists every component: `plugin`, `kind` (skill/agent/command), `name`, repo-relative
`path`, `description`, `model`, `disable_model_invocation`, `requires_enablement`.
There is no absolute `root` field — resolve each component's `path` **against the
directory that contains the index file** (that directory *is* the marketplace root
by construction, so the index is machine-independent). Match the task against
`description`/`name` to pick the component the routing table points at.

Then, by `kind`:

- **Skill** — put an explicit instruction in the delegate's prompt to **Read the SKILL.md**
  at that `path` and follow it (load its `references/` the same way the skill's own
  body directs). Caveat: a skill reached this way runs **without its
  frontmatter `allowed-tools` scoping** — that scoping only applies when Claude Code
  invokes the skill as a registered skill. If the skill relies on a restricted tool
  set, say so in the brief or prefer enabling the plugin.
- **Agent** — the agent isn't a registered subagent type, so you can't set
  `subagent_type` to it. Instead dispatch a `general-purpose` subagent and **inject
  the agent's `.md` body** (below its frontmatter) into the prompt as its operating
  instructions, and pass the agent's frontmatter **`model`** as the subagent's model
  so the pin is preserved (e.g. a `model: sonnet` agent still runs on Sonnet). This
  is the same content the agent type would carry; only the delivery differs.
- **`requires_enablement: true`** — the component depends on machinery that only
  activates on enablement (native hooks, a native or bundled MCP server), so it
  **cannot** be faithfully lazy-loaded. Do **not** Read-and-follow it. Stop and tell
  the user which plugin to enable and why (e.g. "this task needs the device-emulator
  plugin's MCP server — enable that plugin for this session").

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
