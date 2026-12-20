# Stage 3 premises — 2026-12-18-backlog-sweep-sub-02-limits-plan

Goal: the owner's limits pane says ages, the header and the short layout correctly, and the record holds one real OpenCode account reading.
Risk: MEDIUM — Task 3.6 depends on the owner's OpenCode account having something to read.

Outcomes:
- Works: an opened row read seconds ago says `read 40s ago`, not `0m ago`
- Works: on a narrow terminal, pressing `h` updates the Remote Control words in the header at once
- Works: a very wide, short dashboard keeps the wide table
- Works: the one-line-per-agent layout reads the same on both surfaces as in v0.85.1

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: the owner's OpenCode shared service is running, so Task 3.6's one metered read has a loopback service to ask.
Checked: `opencode service status` (2026-12-19T00:5xZ)
Result: `http://127.0.0.1:49374` — the background server answers on loopback.
Verdict: holds

## Premise 2
Assumption: the owner's OpenCode account has something to read (the Risk line).
Checked: `opencode auth list`, provider names only (keys redacted by sed)
Result: `Ollama Cloud  API key  stored`, `OpenAI  OAuth  stored`, `OpenRouter  OpenRouter  stored` — no OpenCode Console or Go login.
Verdict: not checkable here without spending the one read OD-16 allows. The login list predicts `no account reading` (`data: null`), which Task 3.6's Test names as one of its three results and records in place of BLOCKED; the Goal's "one real OpenCode account reading" is then the real route's real answer, not a measured allowance. Reported at the gate.

## Premise 3
Assumption: the console's Settings and limits pane can be driven on a private tmux socket with a throwaway HOME (OD-24), for Outcomes 1-3.
Checked: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_provider_settings_live.py` (Task 2.6, 2026-12-19)
Result: `1 passed`; the owner's config.toml unchanged.
Verdict: holds
