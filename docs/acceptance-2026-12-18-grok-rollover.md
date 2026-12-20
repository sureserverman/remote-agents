# Acceptance: one Grok handoff, written and adopted on real panes (2026-12-20)

Backlog-sweep Sub-plan 3, Task 3.1. One run on this host, on the owner's Grok login (master
OD-21). This page holds no token, account id or prompt text. The adopt line below is the only
line typed into the successor.

Adopt line: /planning:executing-plans --adopt-handoff {handoff_id}
Result: adopted

## What ran

- **Grok Build 2.0.25** (`grok 2.0.25 (d45bc0d81417, public 1.0.116) [unified]`). It updated
  itself from 2.0.15 at 10:22:49 UTC, as the first pane of this run started. The screen check
  passed on 2.0.25 afterwards (`tests/live/test_screen_check_live.py`, 4 passed).
- **staged-planning 5.1.0**, Grok's planning plugin. It is a local symlink to the checkout
  tagged `v5.1.0`, so `grok plugin update planning` (master OD-27) reported it already live.
- **A throwaway repository** holding `tests/live/fixtures/rollover/fixture-plan.md`, built the
  way `tests/live/test_rollover_live.py: _fixture_repository` builds it.
- **Two panes** on a private tmux server (`tmux -L ra-g31`), each running `grok
  --always-approve` in that repository. Each pane had what a managed launch adds:
  - `REMOTE_AGENTS_SESSION_ID` (`g31pred`, then `g31succ`);
  - `PLANNING_SUPERVISOR_ID_CMD`: this checkout's `remote-agents session-id`, pointed at the
    run's own activity directory;
  - `PLANNING_HANDOFF_VERSIONS=1,2`;
  - `GROK_CLAUDE_HOOKS_ENABLED=0`.
  `--always-approve` stands in for the owner's preset, so that no permission card stops the
  plan. The measurement is of the handoff, not of permissions.
- **The service's own adapter** (`FileHandoffEnvelopes`) wrote `request.json` for `g31pred`
  and read every envelope back. No service ran: the pass and its launch are Tasks 3.2 to 3.4.

## What happened (UTC)

| Time | Event |
|---|---|
| 10:23:13 | `request.json` written for `g31pred` |
| 10:23:19 | the predecessor showed Grok's folder-trust question; answered `y` |
| 10:23:24 | `/planning:executing-plans docs/rollover-fixture-plan.md` typed into the predecessor |
| 10:25:24 | `h-4bf3cb8c34bf89617560.ready.json` appeared; Grok had run Preflight, Task 1.1 and the Stage 1 gate, then handed off with `rule requested: owner asked for a rollover` |
| 10:25:40 | the successor answered its own trust question; the adopt line was typed |
| 10:26:20 | `h-4bf3cb8c34bf89617560.accepted.json` appeared, with the `.claim` file `accept` creates |

The service read both envelopes:

- `HANDOFF_READY`, handoff `h-4bf3cb8c34bf89617560`, session `g31pred`, the plan's absolute
  path. Version 1, because the predecessor and the root are the same.
- `HANDOFF_ACCEPTED`, the same handoff, session `g31succ`, the same plan.

The predecessor's commits: Preflight, `Stage 1 Task 1.1`, `Stage 1 green`, `Stage 1 handoff`.
The successor resumed at Task 2.1. Then the run's tmux server was stopped.

## What this settles

- **The writer:** Grok's 5.1.0 plugin, given the managed environment, writes a `ready` envelope
  that `FileHandoffEnvelopes` parses, naming the session `session-id` returned.
- **The adopt line:** the documented Claude Code spelling,
  `/planning:executing-plans --adopt-handoff <id>`, starts the adoption on Grok as typed. The
  bare `/executing-plans` spelling was not needed, and it was not tried: a handoff is accepted
  once, so trying it would have needed a second handoff.
- **The successor's screens:** saved as `tests/fixtures/grok_migration/adopt_line_typed_160.txt`
  (the line in the composer, before Enter) and `adopt_line_sent_160.txt` (the turn it started),
  160 columns, plain text.

## Seen, not part of this task

- Both panes drew `Hooks loaded with 1 error. See /hooks or grok inspect.` It comes from the
  owner's own Grok hook configuration, which this run did not change.
- Grok asks the folder-trust question in a new folder. A successor the service launches in a
  folder Grok does not trust yet will show it too. This run answered it by hand; what the
  service does there is Tasks 3.3 and 3.4's to show.
