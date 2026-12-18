# Stage 3 premises — 2026-12-18-pluggable-frontends-and-agents-sub-02-backend-contract-plan

Goal: the owner sees the same Settings rows as before, and an agent that declares a switch gets its row on both surfaces with no frontend edit.
Risk: MEDIUM — both Settings screens change (about 2,200 lines between them) and stored callback tokens must keep resolving.

Outcomes:
- Works: each limits row and the Claude Remote Control row shows the same title, value and labels as in v0.84.2, and a press changes it as before
- Works: turning on a Cursor or OpenCode limits read still asks the same question first
- Works on the bot: a Settings message sent before the upgrade still answers its buttons
- A press whose write the config file refuses → the row shows the unchanged value, as it does today

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: a Settings button the installed v0.84.2 bot drew is a stored row of plain text (action, entity_id), resolved at press time by its action string, with nothing tying it to the code version that minted it -- so new code that accepts the same strings answers an old message.
Checked: `grep -n 'CREATE TABLE callback_states' -A6 ~/.local/share/uv/tools/remote-agents/lib/python3.14/site-packages/remote_agents/adapters/sqlite/migrations.py; grep -nE 'expire|ttl|created_at' .../adapters/sqlite/callback_state_store.py` (the installed tool, read only; the live service and its database were not touched)
Result: `callback_states` holds `action TEXT NOT NULL, entity_id TEXT NOT NULL`; "Nothing reads `created_at`. It is recorded for eviction order" -- eviction is by count (`ORDER BY created_at, rowid LIMIT ?`), not by version or age.
Verdict: holds

## Premise 2
Assumption: the action strings v0.84.2 mints for the Settings rows are the ones the worktree mints today, so "the ones minted before this task" is a fixed list the tests can pin.
Checked: `grep -oE '"settings\.[a-z_.]+"' <installed>/adapters/telegram/settings.py | sort | uniq -c`, diffed against the worktree's file at cd6bea8c
Result: 14 actions, identical sets: settings.claude, settings.limits_source, settings.cursor_limits.ask/.set, settings.opencode_limits.ask/.set, settings.section, settings.open, settings.early_reset, settings.resume_after_limit, settings.auto_rollover, settings.resume_interrupted, settings.permissions.open/.set. Entities for the rows Stage 3 moves: `claude` (Remote Control, limits advance), `cursor` / `opencode` (ask), the target value (set).
Verdict: holds

## Premise 3
Assumption: a Settings message sent to the owner's phone before the upgrade still answers its buttons after it.
Checked: not run -- needs the owner's phone on the upgraded service, and no task touches the live service or bot token.
Result: --
Verdict: not checkable here -- the owner's phone and the installed service; listed for the owner at close-out under OD-10. The host-side stand-in is Task 3.1's test that tokens minted with the old strings resolve.
