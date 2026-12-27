# Acceptance: a Claude helper's question when its hook waits (2026-12-27)

Backlog-sweep Sub-plan 3, Task 3.1 — the measurement behind BL-181.

Claude Code 2.1.358 on Linux, in a throwaway `HOME` and project, with a stand-in model on
127.0.0.1 that scripts an `Agent` call and a helper's `Bash` ask (`cp /etc/hostname made.txt`).
No account or login was used and no quota was spent. The `PermissionRequest` hook was a probe of
the same shape as the service's: it writes its payload, waits a set time, then prints the
service's own allow or deny JSON, or exits silently. Each pane ran on a private tmux server
opened by `scripts/dev/drill_tmux.sh`, with a throwaway `HOME` and `TMUX_TMPDIR`;
`python3 scripts/dev/reap_drill_leftovers.py --check` reported nothing afterwards.

In every run the helper's question was **not** drawn in the pane while its hook waited. The
pane showed only `✻ Waiting for 1 background agent to finish` and the helper's row; the
question appeared only after the hook exited without a decision (silently or by timeout).

## What the hook receives, and the form of `agent_id`

| Field | Helper's `PermissionRequest` |
|---|---|
| `session_id` | the main conversation's UUID (e.g. `a3721281-94b9-4e54-8b59-e25e6b86333c`) |
| `prompt_id` | the turn's UUID, the same as the main conversation's |
| `agent_id` | 16 lowercase hex characters (e.g. `a4479ee92ffd3a4bd`) |
| `tool_name` | `Bash` |
| `tool_input` | `{"command": "cp /etc/hostname made.txt", "description": "Copy a file"}` |

The helper's `PreToolUse`, `PostToolUse`, `PermissionRequest` and `SubagentStop` entries all
carried the same `agent_id`; `SubagentStart` carried it too. Main-conversation hooks carried
no `agent_id`. Two helpers in one turn differed only in `agent_id`.

Verdict: (agent_id) a helper's `agent_id` is 16 lowercase hex characters, shared by every hook
that names that helper, while `session_id` and `prompt_id` are the main conversation's and the
same for both helpers.

## An allow or a deny printed after 20 s

The hook waited 20 s, then printed the decision. The pane showed no question at the start or at
4 s of the wait.

| Decision printed at 20.04 s | The command | After the hook exited |
|---|---|---|
| `allow` | ran: `made.txt` appeared; `PostToolUse` 60 ms later | `SubagentStop` 100 ms later; the pane showed `Agent "helper 0" finished · 20s` |
| `deny` (with the service's message) | did not run: no file; no `PostToolUse` | `SubagentStop` 34 ms later; the pane showed `Agent "helper 0" finished · 20s` |

Verdict: (allow after 20 s) a helper's hook that waited 20 s and then printed `allow` was
honoured; Claude ran the command although the pane never drew the question, and the helper
finished.

Verdict: (deny after 20 s) a helper's hook that waited 20 s and then printed `deny` was
honoured; Claude did not run the command, the helper finished, and the pane never drew the
question.

## A silent exit after 30 s

The hook waited 30 s and exited silently. At 5 s the pane showed no question. At 30.01 s the
hook left, and the pane then drew the helper's question, headed as the earlier record names it:

```text
 Bash command · from the general-purpose agent
 Copy a file

╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 cp /etc/hostname made.txt
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and always allow access to /etc from this project
   3. Yes, and switch to auto mode · auto mode handles these prompts for you
   4. No

 tab to amend · ctrl+x ctrl+k twice to stop background agents · esc to cancel
```

Verdict: (silent exit after 30 s) a helper's hook that exits silently after 30 s still leaves
the pane's question, drawn immediately after the hook exits; it is not drawn while the hook
waits.

## Two helpers asking at once

Two `Agent` calls were issued in one assistant message; each helper asked to run a `Bash`
command. Both `PermissionRequest` hooks started 13 ms apart (pid 2492763 and 2492766) and waited
concurrently for 4.01 s. They carried the same `session_id` and `prompt_id`, and different
`agent_id`s: `a4b0018aa4fb300e2` and `a93383965121ebcdf`. Both were allowed after 4 s, both
commands ran (`made-a.txt`, `made-b.txt`), and the pane showed both helpers finish at 4 s.

Verdict: (two helpers at once) two helpers of one session ask concurrently with hooks 13 ms
apart; their payloads share `session_id` and `prompt_id` and differ only in the 16-hex
`agent_id`.

## What ends a hook that is waiting

| What happened while the helper's hook waited | The hook | The pane |
|---|---|---|
| `Esc` in the main pane | still waiting 5 s later; the helper still running | nothing changed |
| the main turn's `Stop` fired 8.0 s into the wait | still waiting 5 s after Stop | `✻ Waiting for 1 background agent to finish` |
| `Ctrl+X Ctrl+K` twice | SIGTERM at 3.11 s; helper stopped | `Background agents stopped` / `Task "helper 0" was stopped by the user` |
| Claude's own hook timeout, set to 8 s in the test settings | SIGTERM at 8.01 s; nothing ran | the question above was drawn immediately |

Verdict: (what ends a waiting hook) the main turn's end does not end a helper's waiting hook,
and `Esc` in the main pane does not reach a background helper's hook; `Ctrl+X Ctrl+K` twice
ends it with SIGTERM like the helper, and Claude's own hook timeout ends it with SIGTERM and
then draws the question.

Not measured: more than two helpers at once; helper types other than `general-purpose`; ask
tools other than `Bash`; a hook timeout above 8 s (the service installs 86,400 s); stopping a
helper from the agents view; any Claude version other than 2.1.358.

## End to end on the real hook and answer file (Task 3.4)

Installed Claude Code 2.1.358 in a throwaway `HOME`, the service's generated hooks
(`install_agent_hooks`) and a stand-in model on 127.0.0.1; no account or login was used and no
quota was spent. One main turn launched two background helpers, asking for `Bash` copies in
two files (`cp /etc/hostname made.txt` and `cp /etc/hostname made-1.txt`). The service's
`acknowledge_helper_asks` acknowledged both ask files. One ask was read and answered through
`ClaudeAskAnswers.answer_permission`, which wrote the answer under that asker's own name; the
hook took it and its command ran (its file appeared in the working folder). The other ask was
acknowledged and left unanswered: the pane drew no question at 5 s, then drew
`Bash command · from the general-purpose agent` after the 30-second wait, and its command did
not run.

The live test is `tests/live/test_claude_helper_ask.py`: `1 passed in 35.39 s`; afterwards
`python3 scripts/dev/reap_drill_leftovers.py --check` reported nothing.
