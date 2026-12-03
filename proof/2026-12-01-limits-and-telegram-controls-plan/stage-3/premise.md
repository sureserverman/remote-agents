# Stage 3 premises — 2026-12-01-limits-and-telegram-controls-plan

Goal: The owner can unblock a managed Codex session from Telegram by choosing either native hook answer.
Risk: HIGH — explicit approval can allow hooks to execute outside the sandbox and Codex can remember trust.

Outcomes:
- The selected session describes the pending hook count when available, the effect of trust, and both choices. Declining continues without the reviewed hooks.
- A changed prompt or an old session card tells the owner to inspect again and sends no confirmation into the new screen.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Native menu and identity

Checked on Codex 0.173.0 in independent private tmux sockets and disposable homes. See [the native observations](../3.1/native.md).

- The native menu identifies its rows and current selection. Direct native answers leave the agent alive. The implemented decline returns to the composer without trusting the fixture hook. Holds for the tested build.
- A changing configuration cannot identify the frozen versions in the open popup. A same-count replacement changed the daemon-reported hash while direct approval persisted the earlier hash. Task 3.1 specifies an actionable refusal in this case. The implemented affirmative request returned that refusal and left the menu up.
