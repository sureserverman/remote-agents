# Stage 2 premises — 2026-12-21-project-first-and-parity-sub-07-bot-answers-plan

Goal: The owner answers a permission ask from the bot for each agent that passed Stage 1.
Risk: HIGH — a press approves a command an agent will run.

Outcomes:
- Works: the notice shows what the agent asks to do, with Allow and Deny; a press answers the agent and the notice says what was answered
- Works: the owner answers in the pane instead → the notice says it was answered in the pane and its buttons are gone
- The owner presses after the ask is gone, or after a newer ask replaced it → `that request is no longer waiting`, and nothing is sent
- The owner presses twice → the second press is dropped
- The agent cannot be reached → the notice says so and the dialog stays in the pane
- An agent that did not pass Stage 1 → its notice has no buttons, as today

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: Claude takes an answer its `PermissionRequest` hook prints later, while the dialog is drawn.
Checked: `$SC/a7/claude.py` and the 700 s wait, on Claude 2.1.357 with a stand-in model (2026-12-23).
Result: allow ran the command, deny refused it, nothing printed left the dialog; allow after 700 s was taken.
Verdict: holds

## Premise 2
Assumption: a second client of Codex's daemon receives an approval request and may answer it.
Checked: `$SC/cq/drill.py` on Codex 0.180.0, its own daemon and a private `CODEX_HOME` (2026-12-23).
Result: `thread/resume` replays the request under the same id; accept and decline worked; the pane stayed usable.
Verdict: holds

## Premise 3
Assumption: a digit on Grok's permission card answers it at once and the screen shows it.
Checked: `$SC/a7/grok.py` on Grok 2.0.25 at 100 and 50 columns (2026-12-23).
Result: the digit before `Yes, proceed` ran the command, the one before `No, reject` refused it; the card went.
Verdict: holds

## Premise 4
Assumption: the console draws no answer button for OpenCode, as Task 2.5 says.
Checked: `grep -n PERMISSION_KEYS src/remote_agents/adapters/tui/screens/sessions.py`
Result: it does offer OpenCode's answers. The Outcomes do not rest on it; corrected in the Stage 1 note (OD-19).
Verdict: false, and no Outcome depends on it: the console stays as it is and gains no button

## Premise 5
Assumption: the owner's phone receives the notice and its buttons.
Checked: not possible from here; the live bot belongs to the owner.
Result: none.
Verdict: not checkable here — only the owner's phone on the upgraded service can show it (OD-16, OD-24)
