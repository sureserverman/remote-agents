# Stage 5 premises — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Goal: the owner opens the backlog after the sweep and finds only entries that wait on something outside the code, each saying what.
Risk: LOW — a document edit, counted before and after.

Outcomes:
- Works: each open entry carries a `Re-verified` line dated in this sweep that names the outside event it waits for
- Works: no entry this sweep closed (BL-148, BL-150, BL-161, BL-166) is still there, and every file or function an open entry names still exists

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: the vault register `/mnt/vault/Portfolio/infra/remote-agents/backlog.md` is writable from this session and is the one file the owner reads (the Risk line: a document edit, counted before and after).
Checked: 2026-12-20, `cp` of the register to the scratchpad, `grep -c '^## BL-'` before and after the edit, and the edit itself.
Result: copied (backlog-pre-t51.bak); 10 entries before, 10 after; the edit landed. Checked late: Task 5.1 ran before this worksheet was written (the stage carried no Outcomes until the gate), so this records what the task met, not a check before it.
Verdict: holds
