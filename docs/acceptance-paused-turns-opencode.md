# OpenCode: what still runs when a turn ends

Date: 2026-12-31. Task: agent-state Sub-plan 1, 1.2.

OpenCode v2.6.7, in a throwaway home inside bubblewrap with its own network and process space,
against a loopback stand-in model. No account and no provider was used. The sessions were driven
over the server's own API, with no pane. Our generated plugin was loaded, and beside it a small
probe plugin that subscribes with the same call and wrote down the events. "The plugin is sent"
below means that probe. Our own plugin does not ask for the job event yet.

Each case ran two or three times with the same order of events, except where a count is given.
The first rounds had no `opencode-pty` helper process, the last had it, as the owner's machine
does. Only a server restart differs between them. Times are seconds from the turn's start, in the
last round. The stand-in answers at once, so a real turn is longer and the order is the finding.

## A shell

| time | a command in the background, `sleep 6` |
|---|---|
| 0.000 | `session.execution.started` |
| 0.163 | `experimental.job.updated`, `shell`, `running` |
| 0.181 | `session.execution.succeeded` |
| 6.145 | `session.inbox.enqueued`, type `synthetic`, then in the same millisecond the job, `completed` |
| 6.166 | `session.execution.started`, with nobody typing |
| 6.185 | `session.execution.succeeded` |

Verdict (event): sent -- the plugin gets `experimental.job.updated` when a background shell starts and when it ends, on a private server (4 runs) and on `serve --service` (3 runs).

Its fields are `id`, `created`, `type`, `data.info` and sometimes `location`. The session is in
`data.info.sessionID`: there is no `data.sessionID`. `data.info` holds:

- for every kind: `kind`, `id`, `sessionID`, `status`, `title` (all strings), and
  `time.started`, `time.completed` (numbers, the second only at the end)
- for a shell: `shellID` (the same value as `id`) and `command`
- for a helper: `childSessionID` (the same value as `id`), `agent` and `description`

`title` repeats the command or the description, so it is as private as they are.

Verdict (at the end): running -- the job's start came before `session.execution.succeeded` every time (94 of 94, by 10 ms or more), and `GET` from inside the plugin listed the same running jobs then (185 of 188 turn ends, 85 of them with a job running). The 3 that differed came after a server restart, below.

- **A foreground command** sends one event, `completed`, and never `running`. It is not in the
  `GET` list either. So an end can arrive for a job whose start was never sent.
- **A foreground command that outlives its timeout** moves to the background. `running` is sent at
  that moment, and it then behaves as above.
- **Two shells**, 4 s and 9 s: the turn woken by the first ended with the second still `running`.
- **A shell that ends inside the turn**, during a tool or during the last words: its `completed`
  comes before `session.execution.succeeded`, the turn reads the result, and no second turn follows.
- **A command that exits 3** ends as `completed`, not `error`. One killed with
  `DELETE /api/shell/{id}` ends as `error`. Both wake the session.

Verdict (wake): the job's end, then a new turn -- the end always came before the next `session.execution.started`, by 13 to 39 ms (72 wakes, median about 17). No event says that a turn was a wake, except the `synthetic` inbox item just before it.

## A helper agent

| time | a helper that runs `sleep 5` in the foreground |
|---|---|
| 0.040 | the job, `subagent`, `running`, `sessionID` the parent, `childSessionID` the helper |
| 0.050 | `session.execution.started` of the helper |
| 0.070 | `session.execution.succeeded` of the parent |
| 5.125 | `session.execution.succeeded` of the helper, then in the same millisecond the parent's job, `completed` |
| 5.140 | `session.execution.started` of the parent |

Verdict (helper): the same as a shell, and `sessionID` names the parent -- the helper's own session is in `childSessionID`. A shell the helper runs is a job of the helper's session, not the parent's.

- The helper tool never waited: the parent's turn ended while the helper worked, every time.
- A helper whose model fails ends as `error` and wakes the parent.
- A helper used a second time sends `running` again under the **same id**. An ended id may return.

**This contradicts a premise of the plan.** A helper that leaves its own shell in the background is
reported `completed` when its turn ends. The parent wakes, reads it and ends its turn with no job
of its own, while the helper's shell runs on. When that shell ends the helper wakes, and then the
parent wakes once more, with no job event for the parent at all (5 of 5 runs). A plugin that counts
only the parent's own jobs says "finished" there, and then again.

- Counting the jobs of the helpers too covers it while the shell runs.
- It does not cover the helper's second turn. Then no job runs anywhere, and a parent turn that
  ends in that window will still be woken (2 of 2). Only the helper's own `started` without an end
  shows it.
- With the experimental flag `subagent_join`, off in releases, the helper's job stayed `running`
  until its shell had ended (1 run).

## A cancelled job

Verdict (cancelled): the job arrives with status `cancelled`, and a turn follows 14 to 31 ms later, unless the cancel was quiet -- `POST /api/experimental/job/{id}/cancel` wakes the session as an ordinary end does. With `?quiet=true` the event still arrives and no turn follows.

- Interrupting a helper's session cancels its job in the parent, and the parent wakes.
- Interrupting the parent, idle or in a turn, leaves its background shell running. It wakes later.
- Deleting the session sends `cancelled`, and no turn.
- So after a quiet cancel no later turn ends the pause: the `cancelled` event is the last one.

## The plugin's own limits

Verdict (older server): it still loads and reports -- our plugin with two made-up event names added sent its four turn edges as before (3 runs). The server logs `ignoring unknown event types` with the plugin's name, once per load.

- **A second folder loads a second copy** of the plugin. That copy never got the start of a job
  that was already running, but did get the end of the turn (3 of 3). Whichever copy reports first
  must not read "nothing runs" from its own memory: the copies need one shared memory.
- **After a server restart** no job event is repeated and the memory is empty. On a private server
  the session was not woken by itself (5 of 5). On `serve --service` it was not either (2 of 2),
  and a second inbox item was delivered with the owner's next message (2 of 2).

## `GET /api/experimental/job?sessionID=`

It answers from inside the plugin, in 1 to 49 ms: 200 `{data: [info, …]}`, each `info` in the shape
above. Without a password it is 401. Only background jobs that have not been handed over are
listed. `&descendants=true` adds the jobs of the helpers' sessions.

- The password is in the plugin's environment (`OPENCODE_PASSWORD`) on a private server. On
  `serve --service` it is not. The plugin's context has no call for jobs.
- **It can be wrong for good.** After a private server was restarted with a shell running, the list
  said `running` long after the shell's time was up, also when a new turn had run (3 of 3). A pause
  held by this list alone would never end. On `serve --service` the list was empty after a restart.

Not measured: a real older build, since only an unknown name on 2.6.7 was tried. The kinds `image`, `video` and `codemode`, and progress events, since the stand-in starts none of them. A helper running across a server restart. What a pane's own keys cancel, since no pane was opened.
