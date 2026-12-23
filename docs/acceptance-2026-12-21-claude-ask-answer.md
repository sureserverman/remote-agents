# Claude: a hook's answer to a permission ask, measured (2026-12-23)

Verdict: offered
Evidence: the table below, from the real Claude Code 2.1.357 on a private tmux socket.

A throwaway home and a stand-in model that asks for one harmless copy in a scratch folder. No account
was used, so none of the turns the plan allowed on the owner's login (OD-30) was spent.

| The `PermissionRequest` hook | What Claude did |
|---|---|
| waits | Draws its dialog in the pane at once. Both can answer. |
| prints `allow` after 6 s | Closed the dialog, ran the command, drew `Allowed by PermissionRequest hook`. |
| prints `deny` with a message after 6 s | Closed the dialog, did not run it, gave the message to the model. The turn went on. |
| prints nothing after 6 s | Left the dialog open. |
| prints broken JSON, or exits 1 | The same. |
| runs past its `timeout` (set to 5 s) | Ended the hook with SIGTERM and left the dialog open. |
| waits while the owner answers Yes in the pane | Ran the command. The hook was **not** ended. Its later `deny` changed nothing. |
| waits while the owner presses `Esc` in the pane | Refused, and ended the hook with SIGTERM. |

What the hook received, with the paths and ids taken out:

```json
{"hook_event_name": "PermissionRequest", "tool_name": "Bash", "permission_mode": "default",
 "tool_input": {"command": "cp /etc/hostname made.txt", "description": "Copy a file"},
 "permission_suggestions": ["…"], "session_id": "…", "prompt_id": "…", "cwd": "…"}
```

What it printed:

```json
{"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
```

## What the service has to know

- **The plan expected the dialog to stay hidden while the hook waits. It does not.** So a long wait
  costs the owner at the computer nothing.
- **A second ask of the same turn comes after the first is answered**, with a hook process of its own.
  It carries the same `prompt_id`, so that id does not tell two asks apart.
- **A hook left waiting after an answer in the pane must find that out itself.** `PostToolUse` fires
  when the tool ran, and `Stop` when the turn ended.
- **`allow` does nothing to a question** (`AskUserQuestion`): the choices stayed open. A question gets
  no Allow and Deny.
- **`Write` asks the same way**, with the path and the whole content in `tool_input`.

**The hook may wait as long as its own `timeout` says.** With `timeout` at 86400 it answered `allow`
after 700 s, past the documented default of 600 s, and Claude ran the command.

Not measured: two subagents that ask at the same moment, and a plan approval (`ExitPlanMode`).

## A helper agent's request (added 2026-12-23)

Measured the same way, with a stand-in model, on 2.1.357. The main conversation started a background
agent, which asked to run `cp /etc/hostname made.txt`. Its `PermissionRequest` payload has the main
conversation's `session_id` and an `agent_id`; the main conversation's has none.

| The hook | The pane |
| --- | --- |
| waits | no question, for as long as the hook waits (12 s watched) |
| leaves at once, printing nothing | the question, headed `Bash command · from the general-purpose agent`, also while the main conversation works |

So a helper's request is reported and not waited on. Waiting would hide the question from the pane.
