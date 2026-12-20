# Stage 2 premises — 2026-12-18-backlog-sweep-sub-02-limits-plan

Goal: the owner sees what is left of the Ollama Cloud plan, and when it resets, in OpenCode's limits row on both surfaces.
Risk: HIGH — the stage rests on an outside service answering for the owner's key, and it reads a credential.

Outcomes:
- Works: the OpenCode limits row in Settings cycles `off`, `usage-api`, `ollama-cloud`, and a press changes it at once
- Works: with `ollama-cloud` chosen, OpenCode's row shows the plan's used share and its reset, and the opened row says `via Ollama API`
- Works: a plan with session and weekly limits fills the `5h` and `week` columns; a plan with a monthly allowance draws one `month` bar
- Works on the bot: the same row and the same Settings choice
- OpenCode holds no Ollama Cloud key → the row asks for a sign-in, and nothing is sent
- ollama.com refuses the key, or does not answer in 5 seconds → the row reads as unreadable, and the next try is a minute later

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: OpenCode keeps the owner's Ollama Cloud key in `~/.local/share/opencode/auth.json` under `ollama-cloud`, with fields `type` and `key`.
Checked: `python3 -I -c "import json,os;d=json.load(open(os.path.expanduser('~/.local/share/opencode/auth.json')));print(sorted(d['ollama-cloud']))"` (field names only), 2026-12-18 Preflight.
Result: `['key', 'type']`
Verdict: holds

## Premise 2
Assumption: `GET https://ollama.com/api/balance` with that key answers 200 in one of the two documented shapes (docs.ollama.com/api/balance, read 2026-12-18), and still carries quota percentages (a third-party page said they stopped on 2026-10-07).
Checked: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1 RA_OLLAMA_READ_BALANCE=1 uv run --locked pytest -q -s tests/live/test_ollama_cloud_balance.py` at 2026-12-19T00:06Z, one request (master OD-15).
Result: 200, `Shape: legacy`; `included.session` and `included.weekly` each with a decimal `remaining_percent` (45.49, 40.88) and a `resets_at`; `auth.json` size and mtime unchanged.
Verdict: holds — the legacy shape, with percentages; the reader must accept decimal percents.

## Premise 3
Assumption: the monthly-allowance shape is what other accounts answer.
Checked: not measurable with the owner's one account, which answers the legacy shape.
Result: the fixture `ollama_balance_monthly.json` is Ollama's own documented example.
Verdict: not checkable here — one account, one plan; synthetic per the stage's evidence claim
