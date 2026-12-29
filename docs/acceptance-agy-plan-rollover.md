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

Quota before: `agy usage --json` in the owner's HOME and login, 2026-12-29 00:35Z, Gemini
Models / gemini-weekly remaining_fraction 0.0041680000722408295 (0.4% left, reset
2026-12-30T20:28:14Z). This is not the 0% recorded after the 2026-12-28 turn in
`docs/acceptance-model-defaults.md`: that 0% did not persist as 0 on the next reading,
whose time and figure are these.

Quota after: `agy usage --json` in the owner's HOME and login, 2026-12-29 01:11Z, Gemini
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

## 3. The service's live plan rollover (Task 3.2)

Result (live): not run
Quota after the live run: `agy usage --json` in the owner's HOME and login, 2026-12-29
01:57Z, Gemini Models / gemini-weekly remaining_fraction 0.0041680000722408295 (0.4% left,
reset 2026-12-30T20:28:14Z; the command's text shows `Weekly Limit Remaining 0%`) — unchanged;
no Antigravity turn was started.

The live Antigravity plan rollover was not run: the quota before it was 0.4% of the week,
under Task 3.2's one-tenth floor. No Antigravity session or daemon was started and no quota
was spent. The outcome is listed for the owner on 0.105.0: run a staged plan on Antigravity
to its handoff gate when the weekly limit allows (it resets 2026-12-30T20:28:14Z); the Task
1.2 measurement and Stage 2 declaration predict it adopts. The service live rollover harness
for Antigravity is deferred as BL-202, owned by the owner after the quota reset.

## Not measured

Not measured: an Antigravity session or successor launched by the remote-agents service
or bot (no service ran for Task 1.2; Task 3.2's service live rollover was not run on the
0.4% weekly quota); whether the service's own card-answering path approves the Ask command
cards; any Agy version other than 1.6.4 or model other than
`deepseek/deepseek-v4.1-flash` on OpenRouter; a real run beyond the Stage 1 handoff to
close-out; a refused or timed-out adoption; more than one consecutive handoff.
