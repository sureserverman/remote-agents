# Stage 1 premises — 2026-12-18-backlog-sweep-sub-01-one-press-plan

Goal: the owner starts a fresh session, reconnects a stuck pane and toggles a Claude pane's Remote Control with one press on either surface.
Risk: MEDIUM — three flows change on two surfaces, and Fresh's check moves from the second press to the first.

Outcomes:
- Works: F6, or "Fresh session" on the bot, opens the fresh session at once; the result names the folder and the permissions it started with, and that the original closes when both are ready
- Works: Reconnect closes and reopens the stuck pane at once; the stuck notice already says unsent typing is lost
- Works: the Remote Control press reads the pane and flips it; the result says which way it went
- Works: force stop still asks first, with Cancel under the cursor
- Fresh on a session whose folder was removed → it opens in the project folder and the result names the folder that is gone
- A Remote Control press on a pane that cannot be read → it turns it on, never off, and says the reading failed
- A second tap on the same Reconnect button → nothing more happens

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1

Assumption: a bot button sent before the upgrade is still answered by the action string stored with its token, so an old opener or confirm button reaches the new one-press handlers (Outcomes rest on this; Stage 3 depends on it).
Checked: `grep -n "expire\|ttl\|claim\|def " src/remote_agents/adapters/sqlite/callback_state_store.py` on 2026-12-18 at 09a29445.
Result: no expiry or TTL column; tokens are evicted only over a 20 000-row capacity (`limit: int = 20_000`, `_evict_over_capacity`). A one-shot `claim_mutation` exists for mutating presses.
Verdict: holds.

## Premise 2

Assumption: nothing else outside the code. The stage changes only this project's two surfaces and its application services; it calls no new outside program, API or permission.
Checked: the stage's Goal, Outcomes and Risk line read against the task Scope fields.
Result: every Outcome is produced by code in `src/remote_agents/`; the real tmux pane is already exercised by the existing force-stop and fresh-session tests.
Verdict: holds.
