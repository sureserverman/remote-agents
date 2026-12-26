# Staged Planning for Antigravity

An eleven-skill pipeline that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages
end in runnable checks, execute it Red-Green with honest gates and code review, and keep
a backlog, decisions and a maturity checklist. This is the Antigravity build of the
plugin.

## Install

```bash
agy plugin install <clone>/plugins/antigravity/planning
```

Antigravity copies the folder into `~/.gemini/config/plugins/planning`; its manifest's
`name` is `planning`. Check what loaded with:

```bash
agy plugin list --json
```

The plugin is enabled by default; `agy plugin disable planning` turns it off and
`agy plugin enable planning` turns it back on. Remove it with
`agy plugin uninstall planning`.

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
transition; the opt-in statusLine command must run
`python3 <planning-plugin>/scripts/usage-capture.py --write` so the bound sample carries
fresh `current_usage`/`context_window` numbers (a rounded `used_percentage` is never
used). Until those two pieces are wired, the continuation and recovery hooks fail open
(allow / no card), while manual `python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`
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
