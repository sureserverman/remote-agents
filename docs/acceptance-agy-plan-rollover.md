# Acceptance: plan rollover on Antigravity (2026-12-29)

Backlog-sweep Sub-plan 7, Task 1.2 — BL-186's plan half. The owner answered the quota
question on 2026-12-29: "use antigravity with the openrouter" (sub-plan OD-2). The runs
therefore used Antigravity CLI 1.6.4 in Gemini API-key mode with
`GOOGLE_GEMINI_BASE_URL=https://openrouter.ai/api` and a custom `deepseek/deepseek-v4.1-flash`
model (low effort), in throwaway `HOME`s carrying staged-planning 6.1.0. No Antigravity
account quota was spent, the owner's `settings.json` was not touched (still 402 bytes,
mtime 2026-12-28 23:15:15Z), and `--no-server` was used throughout. The project was a
throwaway git repository with its own two-stage plan, under `scripts/dev/drill_tmux.sh`
with a throwaway `TMUX_TMPDIR`.

Verdict: adopts
Adoption text: /executing-plans --adopt-handoff {handoff_id}

Reap: `python3 scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap`.

Quota before the runs of sections 1 and 2: `agy usage --json` in the owner's HOME and login, 2026-12-29 00:35Z, Gemini
Models / gemini-weekly remaining_fraction 0.0041680000722408295 (0.4% left, reset
2026-12-30T20:28:14Z). This is not the 0% recorded after the 2026-12-28 turn in
`docs/acceptance-model-defaults.md`: that 0% did not persist as 0 on the next reading,
whose time and figure are these.

Quota after them: `agy usage --json` in the owner's HOME and login, 2026-12-29 01:11Z, Gemini
Models / gemini-weekly remaining_fraction 0.0041680000722408295 (0.4% left, reset
2026-12-30T20:28:14Z) — unchanged; no Gemini quota was spent on the OpenRouter route

## 1. Session id in the shell, and the envelope

A direct `-p` probe with `REMOTE_AGENTS_SESSION_ID=agy-env-probe` and
`PLANNING_SUPERVISOR_ID_CMD` pointing at `remote-agents session-id` printed from
Antigravity's own `run_command` shell:

```text
env=agy-env-probe cmd=agy-env-probe oc=
```

The session id reaches the shell its tools run in, the id command resolved it, and no
outer OpenCode variable leaked in.

A short plan run used `/executing-plans docs/plans/rollover-fixture-plan.md` with a
supervisor `request.json` naming its session `agy-pred-measure`. At the Stage 1 gate the
skill saw `rule requested: owner asked for a rollover`, committed `Stage 1 green` and
`Stage 1 handoff`, and wrote the version-1 envelope at
`<root>/.claude/handoffs/<handoff id>.ready.json`:

```json
{"protocol":"planning-handoff","version":1,"event":"HANDOFF_READY",
 "handoff_id":"h-7fd594c0733d053e51b5","managed_session_id":"agy-pred-measure",
 "timestamp":"2026-12-29T01:08:27Z","plan":"<abs>/docs/plans/rollover-fixture-plan.md"}
```

The writer's recorded session id is exactly the session's own managed id
(`agy-pred-measure`); the run's plan state was `phase: handoff`, disposition `handoff`.
The run took 118.6 s with the low-effort OpenRouter model.

## 2. The successor's first turn, under Full access and under Ask

Each fresh Antigravity successor was given its own prepared ready handoff (one for Full
access, `h-f1bacbd5f50fa999b1bc`, and one for Ask, `h-fa92b6992ef1f07c9156`, prepared the
same way as the producer run) and typed the same line in its composer:

```text
/executing-plans --adopt-handoff h-... 
```

- **Full access** (`--dangerously-skip-permissions`): the skill loaded, `verify` passed,
  the successor resumed the held run (`revision 2 -> 3`, `task`, `working`), wrote the
  accepted envelope (`managed_session_id: agy-full-succ`) and started Task 2.1. It took
  16.1 s and drew no permission card.
- **Ask** (`--settings '{"usageIndicators":["context"],"agentMode":"","toolPermission":"request-review"}'`):
  the same text loaded the skill and took the same path, accepting with
  `managed_session_id: agy-ask-succ` and `revision 3`, in 141.6 s. Every command it ran
  drew a command card: 12 cards were each answered with `1` (Yes, run command). No file
  edit or create card was drawn.

In both modes the accepted envelope is at `<root>/.claude/handoffs/<id>.accepted.json`
with the successor's managed session id, and the run resumes to `phase: task`,
disposition `working`. Under Ask the adoption needs someone (or the service) to approve
its command cards; the typed text itself starts it in both modes.

## 3. The service's live plan rollover (2027-01-01)

Result (live): passed
Quota before: 100%
Quota after: 81.7%

`tests/live/test_rollover_live.py::test_agy_rollover_live`, run once, on Antigravity CLI 1.6.7 with the
owner's login and `Gemini Hydrogen (Medium)`, from 18:32 to 18:35 UTC (162 s). Both figures are
`agy usage --json`, Gemini Models / gemini-weekly. It had not been run on 2026-12-29, when 0.4% was left.

| Step | Seen |
|---|---|
| The one message | `/planning:executing-plans <plan> and hand this over to a fresh session when Stage 1 is green.` Nothing was pressed and no request was written |
| Stage 1 | Done and committed, its gate passed, `Stage 1 green` |
| At the gate | `context-usage.py` ran once and said `unknown` (this home has no status-line sample). The session took the handoff path all the same, with `reason: rule requested: owner asked for a rollover` |
| The request file | Not looked for: no command names `request.json`, and none is a `find` |
| The service | Picked the `ready` envelope up, started a fresh session and typed `/executing-plans --adopt-handoff h-a553e1f474b8ef31afbb`, which Antigravity completed to `/planning:executing-plans` |
| The successor | Verified, resumed the held run, accepted, and did Stage 2 |
| The predecessor | Stopped by the service; its row says `continued as #2` |

What it took: 23 answers in the first session and 15 in the second; 155,000 new input tokens, 1,350,000
cached and 16,000 of output. That was 18 percent of the week, for a plan of two one-line files.

- **Permissions:** both sessions ran under "Full access". Under "Ask" see section 2.
- **The login** (DEC-145): `antigravity-oauth-token-unified`, bound read-only into a throwaway home,
  with no session bus, so the keyring was not reached. Two empty files that end in `-session` have to
  lie beside it, or `agy` says it is not signed in. The owner's file kept its inode, size and time.
- **No daemon was started.** The owner's own `antigravity-cli-daemon.service`, running since
  2026-12-27, was the same process before and after.
- **Rehearsed first, for nothing**, with `RA_AGY_STAND_IN` naming a local stand-in for the Gemini API.
  The rehearsal found that the service could not read 1.6.7's screens
  (`docs/acceptance-agy-screens.md` § What 1.6.7 changed). Without that fix this run would have stopped
  at the folder's trust question.

## Not measured

Not measured: whether the service's own card-answering path approves the command cards of a plan run
under "Ask"; any version other than 1.6.4 and 1.6.7; a refused or timed-out adoption; more than one
consecutive handoff.
