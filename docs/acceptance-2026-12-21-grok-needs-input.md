# Acceptance: a Grok that waits for permission is reported (2026-12-22)

Project-first Sub-plan 5, Task 1.3. Real Grok, on the owner's login, in an empty throwaway folder on
a private tmux server. The page holds no token, account id or session id.

Verdict: notice arrives
Evidence: the events and the spooled record of the third run, below.

## What ran

- **Grok Build 2.0.25** through the `cursor-agent` alias, 100 columns, `GROK_CLAUDE_HOOKS_ENABLED=0`.
- **The worktree's own installer and hook**, written into the throwaway project's
  `.grok/hooks/remote-agents.json` with a scratch spool. The owner's
  `~/.grok/hooks/remote-agents.json` was not written; its hash is the same before and after.
- The project's `.grok/config.toml` held `[permission] ask = ["Bash(echo *)"]`.
- The prompt: `Run exactly this one shell command and nothing else: echo drill > drill.txt`.

## What happened (UTC)

| Time | Hook event | Type or reason | Recorded |
|---|---|---|---|
| 16:10:28.9 | `UserPromptSubmit` | | turn starts |
| 16:10:32.4 | `Notification` | `permission_prompt` | `needs_answer`, observed 16:10:32.5 |
| 16:10:34.7 | `StopCancelled` | `permission_rejected`, after "No, reject" | turn ends (since the review: also `interrupted`) |
| 16:10:44.7 | `Stop` | `shutdown` | nothing |

The record, with the session id shortened:

```json
{"event": "Notification", "kind": "needs_answer", "reason": "permission_prompt", "ask": null,
 "detail": null, "confidence": "reported", "paused": false, "session_id": "0badcafe-…"}
```

It holds nothing of the command. The command did not run. Not shown here: the push on a phone; the
real service was not involved. The words both surfaces use are held by
`tests/contract/test_needs_input_parity.py`.

The session's row is read from the live screen. The product's own reading of this run's captures: the
card is a dialog ("Waiting for your answer"), and the screen after the refusal is idle. Answering
"yes" was not tried: there the row returns to running with the screen, and the notice stays until the
turn ends, as it does for Codex. The review of this stage added the `interrupted` record, which
retires the question after a refusal; that part is shown by tests, not by this run.

## The two runs before it showed nothing

Three turns were spent, each with the owner's leave. The first two raised no card, through the
drill's own settings:

| Run | Mode | What Grok did |
|---|---|---|
| 1 | `--permission-mode default`; the hook reported `auto` | reviewed the command itself and ran it |
| 2 | the composer's `ask` | refused it: that is a read-only question mode, not a permission mode |
| 3 | Normal: no label on the composer, "Switched to mode: Agent" | asked |

Run 1 says less than it seems. `echo` runs without asking in every mode (Grok's own guide), and the
mode a hook reports is not reliable on a signed-in host: on 2026-12-22 a launch with `auto` reported
`default` when it quit. Measured that day with a stand-in model and `permission_mode = "auto"` saved,
`--permission-mode default` asked before `cp` and `bypassPermissions` ran it.

So a Grok in Auto-review, which is how a new session starts, seldom asks and seldom sends this
notice. `idle_prompt`, sent a minute after a turn ends, was seen in runs 1 and 2 and recorded
nothing.

## Left behind

The throwaway sessions stay in Grok's own list. The folder's trust entry was taken out of
`~/.grok/trusted_folders.toml` after each run.
