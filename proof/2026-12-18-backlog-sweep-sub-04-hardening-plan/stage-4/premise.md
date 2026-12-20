# Stage 4 premises — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Goal: the owner's screen check starts a real agent only when that can change the answer, never leaves one running, and either runs on macOS or is on record as unsafe there.
Risk: HIGH — Task 4.4 starts real agents on another machine whose logins live in a Keychain.

Outcomes:
- Works: a `not checked` for a reason that cannot change is not tried again until an agent or this service changes version
- Works: a `not checked` from a tmux failure is tried again after 6 hours, not every hour
- Works: a "screens changed" notice goes away once the check passes, even if the service restarted in between
- The notice store cannot be read → nothing is sent in that pass, and nothing is sent twice
- An agent that ignores the hangup → it is killed, and the check's folder is removed

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: the macOS drill host answers SSH and has `tmux`, `uv` and the agents installed (Task 4.4; the Risk line and the Early premise).
Checked: 2026-12-20, `ssh -o BatchMode=yes -o ConnectTimeout=5 192.168.0.149 'sw_vers -productVersion; uname -m; zsh -lc "command -v tmux uv claude codex cursor-agent"; ls ~/.local/bin'`.
Result: 27.2.1, arm64. A plain SSH command's PATH finds none of them; through a login shell `tmux`, `uv`, `claude` and `codex` are in `/opt/homebrew/bin`, and `cursor-agent` is in `~/.local/bin` (not on the login PATH). `grok` and `opencode` are absent.
Verdict: holds — Task 4.4 must run through a login shell and put `~/.local/bin` on its PATH; it measures the agents the host has.

## Premise 2
Assumption: the drill host's securityd log can be streamed without more rights (`log stream --predicate 'subsystem == "com.apple.securityd"'`).
Checked: not before Task 4.4, which starts it beside the live test and records `not measured:` if it cannot.
Result: —
Verdict: not checkable here before Task 4.4 — the task's own run is the check
