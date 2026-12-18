# Stage 3 premises — 2026-12-18-pluggable-frontends-and-agents-sub-01-engine-channels-plan

Goal: a frontend wired into `serve` as a channel gets every notice, and the engine imports none of them.
Risk: MEDIUM — about 250 lines of pass wiring move between two composition modules; the order parts are built in is easy to break.

Outcomes:
- Works: it is built from the engine's parts, gets the one `Backend`, and receives every notice a pass sends
- Works: the engine runs every pass with no channel wired
- A channel raises while taking a notice → the other channels still receive it, and the journal has one line naming the channel

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: Python's import system lets `remote_agents.composition.service` load with no frontend library and no frontend adapter in `sys.modules`. This means no package `__init__` and no shared module pulls `telegram`, `textual`, `adapters.telegram` or `adapters.tui` in transitively.
Checked: the gate's goal command on the Stage 2 tree (1c2c83e0), plus an AST scan of every loaded `remote_agents` module for an import of those names.
Result: `0 []`. The scan printed no importer.
Verdict: holds

## Premise 2
Assumption: the installed service enters through `remote-agents serve --config …`, which reaches `bootstrap._serve`. If so, moving the composition behind `compose_service` changes no unit file and no deploy step.
Checked: `grep '^ExecStart' ~/.config/systemd/user/remote-agents.service`. This reads the file only; the service was not touched.
Result: `ExecStart=/home/user/.local/share/uv/tools/remote-agents/bin/remote-agents serve --config /home/user/.config/remote-agents/config.toml`
Verdict: holds
