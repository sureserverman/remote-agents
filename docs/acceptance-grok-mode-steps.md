# Acceptance: Grok's permission modes and Shift+Tab (2026-12-28)

Backlog-sweep Sub-plan 4, Task 4.1. Real Grok Build 2.0.25, a stand-in model, no login.

Verdict: a running Grok session's mode is changed by Shift+Tab, one press at a time, and Grok writes the new mode to `$GROK_HOME/config.toml` so the change outlives the session
Verdict: the installed Grok cycles Agent (no border label; also announced as Normal) → plan → ask → auto-review → always-approve → Agent; `· plan`, `· ask`, `· auto-review` and `· always-approve` are the only border labels
Verdict: Ask (`--permission-mode default`) starts in Agent (no border label)
Verdict: Approve for me (`--permission-mode auto`) starts in auto-review
Verdict: Full access (`--permission-mode bypassPermissions`) starts in always-approve
Verdict: Agent's own configuration in a fresh home starts in auto-review (TUI default); `permission_mode = "ask"` starts in Agent and `permission_mode = "auto"` starts in auto-review
Verdict: Shift+Tab writes `[ui] permission_mode` to `$GROK_HOME/config.toml` within about 50 ms when it lands on auto-review (`"auto"`), always-approve (`"always-approve"`) or Agent (`"ask"`); stepping to plan or ask writes nothing and leaves the saved value
Verdict: during a running turn Shift+Tab changes the mode and the turn continues, and over a draft Shift+Tab changes the mode and keeps the draft

Evidence: the tables and fixtures below, from Grok Build 2.0.25 on a private tmux socket.

## What was done

- **Grok Build 2.0.25** (`cursor-agent --version`: `grok 2.0.25 (d45bc0d81417, public 1.0.116) [unified]`),
  in a throwaway `HOME` with a loopback stand-in model configured in `$GROK_HOME/config.toml` as
  `[model.standin]` (`api_backend = "chat_completions"`, `base_url = "http://127.0.0.1:<port>/v1"`).
  No owner login, API key or quota was used, and no Grok session database was opened.
- Every pane ran on the drill's private tmux socket (`scripts/dev/drill_tmux.sh`) with a throwaway
  `HOME` and `TMUX_TMPDIR`, `GROK_CLAUDE_HOOKS_ENABLED=0` and `GROK_DISABLE_AUTOUPDATER=1`.
- The launch choices matched the service's rows: Ask `--permission-mode default`, Approve for me
  `--permission-mode auto`, Full access `--permission-mode bypassPermissions`, and Agent's own
  configuration with no flag (fresh home, no `[ui] permission_mode`, and separately with `ask` and `auto`).
- One idle screen per mode was captured at 100×50 columns into
  `tests/fixtures/grok_migration/modes/`: `agent.txt`, `plan.txt`, `ask.txt`,
  `auto_review.txt`, `always_approve.txt`.
- The owner's `~/.grok/config.toml` held `permission_mode = "auto"` before this measurement and
  the same after it.

## Border labels and cycle order

Grok draws the mode as a suffix on the composer's bottom border after the model name:
`╰─… Stand-in · <label> ─╯`. In the Agent (Normal) state the border carries no suffix at all:
`╰─… Stand-in ─╯`. After each press the transcript also shows `Switched to mode: <name>`.

| Launch choice | Argument | Starts in | Shift+Tab cycle (one press each) |
|---|---|---|---|
| Ask | `--permission-mode default` | Agent (no border label) | Agent → plan → ask → auto-review → always-approve → Agent |
| Approve for me | `--permission-mode auto` | auto-review | auto-review → always-approve → Agent → plan → ask → auto-review |
| Full access | `--permission-mode bypassPermissions` | always-approve | always-approve → Agent → plan → ask → auto-review → always-approve |
| Agent's own configuration (fresh home) | none | auto-review | auto-review → always-approve → Agent → plan → ask → auto-review |
| Agent's own configuration (`permission_mode = "ask"`) | none | Agent (no border label) | Agent → plan → ask → auto-review → always-approve → Agent |
| Agent's own configuration (`permission_mode = "auto"`) | none | auto-review | auto-review → always-approve → Agent → plan → ask → auto-review |

The five border labels are:

| State | Border suffix | Message on entering |
|---|---|---|
| Agent (Normal) | none (`Stand-in ─╯`) | `Switched to mode: Agent` (from always-approve) or `Switched to mode: Normal` (from always-approve after a Full access launch) |
| Plan | `· plan` | `Switched to mode: Plan` |
| Ask | `· ask` | `Switched to mode: Ask` |
| Auto-review | `· auto-review` | `Switched to mode: Auto-review` |
| Always-approve | `· always-approve` | `Switched to mode: Always-Approve` |

The installed 2.0.25 draws `· plan` (not the older `· plan approval` of the 2.0.13 fixture) and
has a separate `· ask` state in the cycle; the border shows no suffix for Agent.

## When `config.toml` is written

| Transition by Shift+Tab | `[ui] permission_mode` written | Observed delay |
|---|---|---|
| to auto-review | `"auto"` | about 50 ms after the press |
| to always-approve | `"always-approve"` | immediate on the press |
| to Agent (Normal) | `"ask"` | immediate on the press |
| to plan | nothing (previous value kept) | — |
| to ask | nothing (previous value kept) | — |

Launching with a flag writes nothing by itself: the first Shift+Tab that lands on auto-review,
always-approve or Agent records that value. The file is $GROK_HOME/config.toml (the throwaway
home's `~/.grok/config.toml` here).

## Shift+Tab in the measured states

| State | Before | Pressed `BTab` once | After |
|---|---|---|---|
| Running turn (stand-in streaming) | `auto-review`; `[stop]` and `Ctrl+c:cancel` shown | Shift+Tab | `always-approve`; `Switched to mode: Always-Approve`; the turn kept running and finished when the stream ended; `permission_mode = "always-approve"` saved |
| Draft in composer (`keep this draft`) | `auto-review` | Shift+Tab | `always-approve`; the draft stayed in the input; `permission_mode = "always-approve"` saved |

The service's stepper is allowed to press only on an idle, empty pane (Outcome 2): Shift+Tab
changes the mode during a running turn and over a draft, so a held draft or a busy pane must
refuse the change before any key is pressed.

Not measured: a permission card, plan-approval card or other dialog open over the composer;
several Shift+Tab presses faster than one reading; a session resumed from a saved one; config
values other than `ask` and `auto`; behaviour when the auto-review feature is switched off;
`acceptEdits` and `dontAsk` launches; real account or real model turns (the stand-in covered every
screen and key case, so OD-30's short real turn was not needed). `python3
scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap` after the measurement.
