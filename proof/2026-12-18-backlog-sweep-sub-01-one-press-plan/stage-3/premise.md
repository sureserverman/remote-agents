# Stage 3 premises — 2026-12-18-backlog-sweep-sub-01-one-press-plan

Goal: the owner's old bot messages still answer, and the documents and the real console match the one-press rule.
Risk: LOW — handlers for stored strings, deletions and documents.

Outcomes:
- Works on the bot: an old "Fresh session…" or other opener button now acts at once
- Works on the bot: an old "yes" button under a question still acts, or says its state is stale
- Works: on the real console, F6 opens a fresh session with no modal and F9 still asks

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: an old bot button carries a token the bot resolves from its own store, which survives the upgrade's restart, so a v0.85.1 question or confirm button can reach the upgraded bot with its stored action string.
Checked: read-only `sqlite3` (`mode=ro`) on `~/.local/state/remote-agents/ui.sqlite3`: `select action, count(*) from callback_states group by action`; no token, entity or chat id read out.
Result: the table exists in the persistent UI store (columns token, action, entity_id, owner_id, chat_id, message_id, mutation, claimed, created_at); 191 stored tokens, all navigation (`session.detail` 82, `sessions.open` 21, ...). None of Task 3.1's question/confirm strings is stored right now.
Verdict: holds — the store persists across restarts, so such buttons can exist at upgrade time; today's store holds none, so the Outcome's real-phone demo depends on the owner pressing an opener before upgrading.

## Premise 2
Assumption: a real tmux is on this host, so the console Outcome (F6 opens with no modal, F9 asks) can run on a private socket.
Checked: `tmux -V`
Result: `tmux 3.4`
Verdict: holds

## Premise 3
Assumption: the owner's phone on the upgraded service shows the old buttons acting (Outcomes 1 and 2 as the owner meets them).
Checked: no command — needs the owner's phone and the upgraded live service; the plan forbids using the bot token or the live service before close-out (OD-10 upgrades at close-out).
Result: —
Verdict: not checkable here — the owner's phone on the upgraded service; the fake-backend tests in Task 3.1 stand in, and the close-out names it.
