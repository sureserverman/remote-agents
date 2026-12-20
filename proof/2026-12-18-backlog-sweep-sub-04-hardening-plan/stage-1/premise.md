# Stage 1 premises — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Goal: the service never types into an OpenCode pane that is showing a menu or running a turn, whatever plugin draws its footer.
Risk: MEDIUM — a wrong lookahead could stop matching a real composer, which would hold every message.

Outcomes:
- Works: a message sent while the session is idle is typed and sent, as today
- Works: a message sent while a turn runs is held, even when the footer shows glyphs the service does not know
- The pane shows the command palette, a picker or the slash menu → the message is held and the row says the pane is not ready
- OpenCode's server does not answer → the screen decides, as today

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: OpenCode started `--standalone` with `env -i` and an empty home draws its composer with no login, and draws its overlays (ctrl+p palette) over it, so they can be captured (Task 1.2).
Checked: 2026-12-20, OpenCode 2.6.4 on this host, private tmux socket `-L ra-oc-premise`: `env -i HOME=<empty> PATH=... TERM=xterm-256color opencode --standalone`, then `send-keys C-p`.
Result: the composer drew in 1 s with "No provider selected / Connect a provider" and `ctrl+p commands` in the footer; no login was asked. ctrl+p drew "Search commands" with the command list over the composer box.
Verdict: holds

## Premise 2
Assumption: OpenCode's own server says whether a turn runs (`GET /api/session/active`), answering when authenticated as the product does (Task 1.3).
Checked: 2026-12-20, `opencode serve --port 47392` in a throwaway home with a minted password; `curl -u opencode:<pw> http://127.0.0.1:47392/api/session/active`; without credentials too.
Result: unauthenticated 401 `{"_tag":"UnauthorizedError",...}`; authenticated 200 `{"data":{}}` with nothing running, the shape `adapters/agents/opencode/api.py:49` reads (measured running shape on 2026-12-15 is `{"data":{ROOT:{"type":"running"}}}`).
Verdict: holds
