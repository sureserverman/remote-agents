# Stack routing — which agent (and stack skill) gets a task

Read by `executing-plans` at Step 3.2 and by `dispatch.md` (the brief and the
dispatch). It answers two questions for a ready `Dispatch: YES` task:
**which agent gets it, or whether the table routes it inline**, and **which stack skill is
loaded first**.

The point is *context hygiene*, not speed or token thrift. A spawned agent runs in its own
context window and returns only a condensed result, so the orchestrator's window stays
focused on plan state and stage gates instead of filling with file dumps, build logs, and
search noise.

**What Codex has to route to.** A Codex plugin cannot ship agent roles, so this plugin's
installer writes its four roles as TOML under `$CODEX_HOME/agents`. This table names three of
those four, and no other agent. Codex spawns an agent only when explicitly asked, with
`spawn_agent` and `fork_turns: "none"`, and no more at once than it has free slots
(the "On Codex" section of `../SKILL.md`).

---

## Decision rule — the field decides

The plan's `Dispatch:` field decides *whether* a task may be delegated, the executor
decides whether it is (`../SKILL.md` § Step 3.2), and this table decides only *how*. A
dispatched `Dispatch: YES` task goes to the agent its row names — or, where the row says
*inline*, it runs as **table-routed inline execution** in this session, on the same
`dispatch.md` brief and Red-Green rules.

**Caveats (don't oversell delegation):**

- It is **not** a token saving: the spawned agent's tokens still count.
- Spawned agents start fresh: no conversation history, no previously-read files, no
  already-invoked skills. Brief them completely (`dispatch.md` § Brief each agent).
- Spawned agents can't talk to each other — only the orchestrator integrates their results.

A `Dispatch: NO` task runs inline.

---

## Routing table

Match by what the task touches. Pick the most specific row that fits; fall through to
*inline* when nothing does.

Agent names are written as `planning:<agent>`: the plugin's name for the role the installer
writes as `planning-<agent>.toml` under `$CODEX_HOME/agents` (`~/.codex/agents` when `CODEX_HOME` is unset). Spawn the role by the name that file declares.
The table names no other plugin's agent or skill, and no agent Codex does not have. Stack
work has no agent here: Codex ships no general stack agent, and this plugin ships none, so
every stack routes *inline*, loading the stack's skill first when one is installed.

| Task / stack signal | Agent | Stack skill to load first |
|---|---|---|
| Research ONE architecture candidate — evidence, layout, libraries (any stack) | `planning:architecture-researcher` | `architecting-projects` (dispatching context only — the skill orchestrates, the agent researches) |
| Reproduce a Claude Design handoff pack (redesign to spec, any stack) | `planning:design-handoff-reproducer` | `applying-design-handoff` |
| Independent review of an integrated diff | `planning:code-reviewer` | — |
| A language, framework, platform or domain stack — source files, build files, UI screens, game design, catalog translation | *inline* | the stack's skill, if one is installed |
| Nothing above fits | *inline* | — |

When the table names a stack skill, put it at the top of the spawned agent's prompt
(`## Stack skill — invoke <skill> first`), or load it yourself before a table-routed inline
task, so the work follows the stack's conventions instead of generic defaults. If the named
skill is not installed, proceed without it and say so in the result.

The **design-handoff redesign** row carries the redesign path on its own: the
`applying-design-handoff` skill orchestrates and spawns
`planning:design-handoff-reproducer` for precise per-slice reproduction. Platform idiom
is the spawned agent's job, informed by an installed skill matching the TARGET
stack — not this row, which names `applying-design-handoff`. When none is installed, the
agent works from its own judgment.

**Exception — Garmin Connect IQ / Monkey C** (`*.mc`, `monkey.jungle`, `manifest.xml`, watch
face / data field / widget / glance). A Claude Design handoff pack is a visual
HTML/component spec; it does **not** map onto Monkey C's resource-layout / `Dc` model. Do
not drive Connect IQ work through `applying-design-handoff` for precise reproduction —
treat a handoff pack there as loose visual inspiration, not a fidelity target.

---

## *inline* is a routing outcome, not a failed dispatch

No agent exists on this host for the task, so this session runs it, with the plan's cycle budget and
its own commit. It is never a Stop condition. When a spawned agent did the work and did not commit,
run the task's `Test:` here and commit it.

## Resolving a capability that is not installed

Codex has no plugin-enablement switch and no capability index, so there is nothing to
resolve from disk. A stack skill the routing table names is either installed or it is not. If it is
not, do the work without it and say so in the result — do not silently substitute a
different skill. A planning role the installer has not written (no
`planning-<agent>.toml` under `$CODEX_HOME/agents`, `~/.codex/agents` when `CODEX_HOME` is unset; `python3 <planning-plugin>/scripts/install-agents.py --install` writes the missing ones) cannot be spawned: a task the table routes to it runs inline. A missing `planning:code-reviewer` is
different: the code review cannot run, which stops the run until the installer is run.

---

## Keeping this table honest

Every agent this table names must be one of this plugin's four roles, and every skill one
this plugin ships, or a stack skill that is only loaded if installed.
`../scripts/validate-stack-routing.py` checks the names against the plugin it sits in and
fails on drift (a renamed or removed agent, a typo, a name from another plugin):

```
python3 ../scripts/validate-stack-routing.py
```
