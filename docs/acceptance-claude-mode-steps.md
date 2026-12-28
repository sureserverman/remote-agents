# Acceptance: Claude's permission modes and Shift+Tab (2026-12-28)

Backlog-sweep Sub-plan 4, Task 3.1. Real Claude Code 2.1.358, a stand-in model, no login.

Verdict: a running Claude session's mode is changed by Shift+Tab, one press at a time, on an idle pane
Verdict: Ask starts in manual mode and cycles manual → accept edits → plan → auto → manual; Full access is not in the cycle
Verdict: Approve for me starts in auto and cycles auto → manual → accept edits → plan → auto; Full access is not in the cycle
Verdict: Full access launches behind a warning dialog (No, exit / Yes, I accept); once accepted it starts in bypass permissions and cycles bypass → auto → manual → accept edits → plan → bypass
Verdict: Agent's own configuration in a fresh home starts in auto mode on 2.1.358 and cycles auto → manual → accept edits → plan → auto; Full access is not in the cycle
Verdict: during a running turn Shift+Tab changes the mode and the turn continues
Verdict: over a draft Shift+Tab changes the mode and keeps the draft
Verdict: over a permission approval dialog Shift+Tab changes no mode (the mode line is not drawn) and the dialog stays; the first option's wording changes
Verdict: Full access is reached by stepping only on a session started with Full access; the `--allow-dangerously-skip-permissions` flag would put it in every session's cycle, and the service's curated launch rows do not pass it
Evidence: the tables and fixtures below, from Claude Code 2.1.358 on a private tmux socket.

## What was done

- **Claude Code 2.1.358** (`claude --version`), in a throwaway `HOME` with each launch choice from
  `domain.profiles._PERMISSION_ARGUMENTS`: Ask `--permission-mode default`, Approve for me
  `--permission-mode auto`, Full access `--permission-mode bypassPermissions`, and Agent's own
  configuration with no `--permission-mode` argument.
- Every pane ran on the drill's private tmux socket (`scripts/dev/drill_tmux.sh`), with a throwaway
  `HOME` and `TMUX_TMPDIR`, and `ANTHROPIC_BASE_URL` pointed at a loopback model answering with
  plain text, a slow stream, or one `Bash` tool call. No login, account or quota was used.
- The first-run onboarding and folder trust were pre-seeded in `.claude.json`; no wizard was
  answered. On the Full access launch the startup warning dialog was answered `Yes, I accept`.
- A fresh home started without `--permission-mode` prints `Auto mode is now Claude Code's default
  permission mode.` and starts with `⏵⏵ auto mode on`.
- One idle screen per mode was captured with `tmux capture-pane -p` into
  `tests/fixtures/claude_modes/`: `manual_mode.txt`, `accept_edits.txt`, `plan_mode.txt`,
  `auto_mode.txt`, `bypass_permissions.txt`.

## Mode lines and cycle order

| Launch choice | `--permission-mode` | Starts in | Shift+Tab cycle (one press each) | Full access in cycle? |
|---|---|---|---|---|
| Ask | `default` | `⏸ manual mode on` | manual → accept edits → plan → auto → manual | no |
| Approve for me | `auto` | `⏵⏵ auto mode on` | auto → manual → accept edits → plan → auto | no |
| Full access | `bypassPermissions` | `⏵⏵ bypass permissions on` (after its warning dialog) | bypass → auto → manual → accept edits → plan → bypass | yes |
| Agent's own configuration | — | `⏵⏵ auto mode on` | auto → manual → accept edits → plan → auto | no |

The mode line is the bottom line of the pane on an idle composer:

- `⏸ manual mode on · ? for shortcuts · ← for agents`
- `⏵⏵ accept edits on (shift+tab to cycle) · ← for agents`
- `⏸ plan mode on (shift+tab to cycle) · ← for agents`
- `⏵⏵ auto mode on (shift+tab to cycle) · ← for agents`
- `⏵⏵ bypass permissions on (shift+tab to cycle) · ← for agents`

The two words change with the mode's indicator (`⏸` for manual and plan, `⏵⏵` for accept edits,
auto and bypass), and the suffix changes between `? for shortcuts`, `(shift+tab to cycle)` and both
with or without `← for agents`. Starting Full access shows this warning before the composer:

```
  WARNING: Claude Code running in Bypass Permissions mode
  ...
  ❯ No, exit
    Yes, I accept

  enter to confirm · esc to cancel
```

The default cursor rests on `No, exit`. Accepting it is per-home; the pane then shows the usual
composer with `bypass permissions on`. A session started with Full access also prints, from plan
mode onwards, `∷ Session was started with bypass permissions, so plan mode won't ask before most
edits or commands. Start a new session without bypass permissions for prompts in plan mode.`
when it reaches plan mode. That notice stays in the transcript for the rest of the session.

## Shift+Tab in the measured states

| State | Before | Pressed `BTab` once | After |
|---|---|---|---|
| Running turn (slow stream) | `⏸ manual mode on · esc to interrupt · ← for agents` | Shift+Tab | `⏵⏵ accept edits on (shift+tab to cycle) · esc to interrupt · ← for agents`; turn continued |
| Draft in composer (`keep this draft`) | `⏸ manual mode on` | Shift+Tab | `⏵⏵ accept edits on (shift+tab to cycle)`; draft still in the box |
| Permission dialog (`Do you want to proceed?` for `touch made.txt`) | no mode line drawn; option 1 `Yes` | Shift+Tab | dialog still up, still no mode line; option 1 became `Yes, and tell Claude what to do next` |

The service's stepper is allowed to press only on an idle, empty pane (Outcome 2), and this is
why: Shift+Tab is taken by the dialog when one is up, does change the mode under a running turn,
and does change the mode with a draft in the box (keeping the draft).

## Full access by stepping

Without `--allow-dangerously-skip-permissions`, a session started on Ask, Approve for me or the
agent's own configuration cycles only through manual, accept edits, plan and auto. Bypass
permissions is absent. Started on Full access (`--permission-mode bypassPermissions`), the same
cycle includes bypass permissions between plan and auto. Adding
`--allow-dangerously-skip-permissions` to an Ask launch (measured on 2.1.358) puts bypass
permissions in that session's cycle too, between plan and auto, and the notice above then says the
session started with bypass permissions; the service's curated launch rows do not pass that flag.

Not measured: a resumed session's cycle; declining the Full access warning dialog; dialogs other
than a Bash command approval (trust, exit with background work, add-directory); accept edits and
plan mode's own tool behavior; a real account or live model turn (the stand-in covered every screen
and key case, so OD-20's short real turn was not needed); windows narrower than 200 columns and
other terminal sizes; sending Shift+Tab twice without waiting between keys; whether a home that
accepted the warning dialog before still shows it. `python3 scripts/dev/reap_drill_leftovers.py
--check` printed `nothing to reap` after the measurement.
