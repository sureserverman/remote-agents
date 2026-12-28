# Acceptance: OpenCode's rules changed on a running session (2026-12-28)

Backlog-sweep Sub-plan 4, Task 2.1. Real OpenCode, a stand-in model, no login.

Verdict: (pane attached and idle) a rules `PATCH` takes effect before the next tool call, and the pane draws no permission indicator or change of its own
Verdict: (during a turn) a rules `PATCH` takes effect on the next tool call of that same turn, in both directions
Verdict: (question pending) a rules `PATCH` is taken by the server but neither retracts nor answers the pending question; it stays on screen until answered
Evidence: the tables below, from OpenCode 2.6.7 on a private tmux socket.

## What was done

- **OpenCode 2.6.7**, `opencode serve --hostname 127.0.0.1 --port <free>` with `OPENCODE_PASSWORD` set, in a scratch home and working folder. The owner's service, database and login were not used.
- A tmux client joined that server with `opencode --server <url> --session <id>` on the drill's private socket (`scripts/dev/drill_tmux.sh`, throwaway `HOME` and `TMUX_TMPDIR`).
- The model was a loopback program answering a prompt with one `shell` tool call, `touch <marker>`; "slow" prompts held the answer until released, so a `PATCH` could land while the turn ran.
- Rules were changed with `PATCH /api/session/<id>` and read back with `GET /api/session/<id>`:
  - **Ask me**: `ask` for `edit`, `shell`, `webfetch`, `websearch`, `*_*`.
  - **Full access**: `allow` for `*`.
- Pending questions were read with `GET /api/session/<id>/permission` and the pane was captured before and after each change.

## Results

| State | `PATCH` | Status | Next tool call | Pane |
| --- | --- | --- | --- | --- |
| Attached, idle | Ask me → Full access | `204` | ran unasked (`touch probe-idle-ran` created) | unchanged; no permission prompt, no rules indicator |
| During a turn | Ask me → Full access | `204`, turn active at the patch | ran unasked (`touch probe-mid-allow` created) | no permission prompt |
| During a turn | Full access → Ask me | `204`, turn active at the patch | asked (`Permission required` drawn; `touch probe-mid-ask` not created) | drew the question |
| Question pending | Ask me → Full access | `204`; rules read back Full access | the existing pending question stayed (`1` before and after) and the command did not run until `once` was replied | question stayed on screen |

After each `PATCH` the server's own `GET` returned the new rules. The TUI draws no permission mode, and an idle pane did not change at all when the rules changed.

Not measured: a `PATCH` with no client attached or after the client detaches; clearing the rules with `[]`; two pending questions on one session at once; a `PATCH` that the server refuses. `python3 scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap` after the measurement.
