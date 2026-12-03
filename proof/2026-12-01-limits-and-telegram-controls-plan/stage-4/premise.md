# Stage 4 premises — 2026-12-01-limits-and-telegram-controls-plan

Goal: The owner can replace the intended session from Telegram with the same guarantees as F6.
Risk: HIGH — the final close affects a live session and a retry could otherwise launch another replacement.

Outcomes:
- Confirmation shows the source, folder/worktree, provider and effective permissions. The replacement opens as an empty conversation. The original receives its graceful close only after verification.
- An active turn, draft, changed folder, pending hook decision or unavailable replacement gives the owner a recoverable result that identifies both sessions when created.

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: F6 already shares a deterministic launch identity and Telegram can await publication of its successor card.
Checked: Read fresh_successor and LiveView.render at b00dc466 and ran the existing concurrent Fresh launch integration test.
Result: Both requests returned one successor. LiveView.render awaits edit or send and returns its message ID.
Verdict: holds

## Premise 2
Assumption: The intended Telegram phone is available for visual qualification.
Checked: The handoff names the outstanding handset observation. The execution scope excludes private sends and supplies no intended handset session.
Result: No physical observation.
Verdict: not checkable here — no intended handset session.
