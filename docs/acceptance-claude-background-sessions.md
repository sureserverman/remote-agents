# Claude: its own background sessions

Date: 2027-01-01. Task: agent-state Sub-plan 4, 1.1.

Claude Code 2.1.358 on Linux (Ubuntu 24.04, tmux 3.4), in four throwaway homes, with a stand-in model
on 127.0.0.1 and a dummy key. No login and no real turn were used. The tmux servers were opened by
`scripts/dev/drill_tmux.sh`. Each home had this project's hooks and its status line hop, and a probe
beside them that wrote down the session id it was given. The work folder was empty and no repository.
The maker's page is <https://code.claude.com/docs/en/agent-view.md>, read the same day. It calls this a
research preview. Nothing here is built.

## Verdicts

Verdict: start -- `claude --bg` returned in 0.15 s and prints an id of eight characters. The first call starts a supervisor (`claude daemon run`), which belongs to no terminal. Each session gets a terminal host (`bg-pty-host`) under the supervisor and a Claude process (`bg-spare`) under the host. That Claude process sends the turn's requests, so neither the supervisor nor a pane runs the turn.

Verdict: attach -- `claude attach` in a tmux pane draws the session, and questions and keys behave as in a plain pane, but for the keys that leave it.

Verdict: state -- a working session, one that waits on a question, a finished one and one with only a background shell can be told apart, by `status` and `waitingFor`. `state` cannot be relied on: after a turn it is mostly a model's opinion. **A plain pane is listed too, with the same `status` and `waitingFor`.**

Verdict: cost -- one call takes 44 ms, and starts no supervisor.

Verdict: hooks -- all of this project's hooks that the drill set off fire, but they do not see the session's own id. They see the id of whoever started the supervisor.

Verdict: status line and remote control -- the status line command runs, with the same wrong id. Remote Control was refused for want of a subscription, in a plain pane too, so it is not shown here.

Verdict: stop -- closing the pane, `/exit` and a kill of the attach process all leave the session at work. It ended only with the supervisor. The maker's page has `claude stop` for it.

Verdict: leftovers -- when the supervisor is stopped its sessions end within seven seconds, but a background shell runs on, with no parent and no row that says so.

## Attach, beside a plain pane

The same keys went to an attached pane and to a plain one, and the two screens were compared.

| Sent to both | Result |
|---|---|
| a command question: Down, then `1` | same question and same four choices; the command ran in both |
| a choice question: Down, Enter | the screens were equal to the letter until the answer; "Blue" taken in both |
| typed text and Enter; a bracketed paste of two lines and Enter | same |
| Esc while a command ran | both interrupted, and both sent the `Interrupt` hook |
| Shift+Tab; `/status` | same; `/status` says `background job · attached` |

An attached pane adds the session's name to the line above the input box. These keys differ:

| On an empty prompt, attached | What happens |
|---|---|
| `/exit`, Left, or Ctrl+C twice | the pane stays, and shows Claude's list of all sessions |
| Ctrl+Z | the attach process ends |
| Ctrl+D once | nothing |

**That list has an input box which says "describe a task for a new session".** The maker's page says text
sent there starts one. A service that types into the pane would be talking to the list. The drill did not
type there.

Left on the empty prompt of a *plain* pane does it too: "Your session moved to the background". The
pane then showed the list. The conversation went on in another process, under a new session id. Its hooks
then named another session (see "Hooks"). This was done once. This project's panes are plain panes.

## What the listing says

`claude agents --json`, read about every 0.3 s. Each case ran twice, in two homes.

| The session | `status` | `waitingFor` | `state` |
|---|---|---|---|
| runs a command | `busy` | | `working` |
| asks to run a command | `waiting` | `permission prompt` | `blocked` |
| asks a question with choices | `waiting` | `input needed` | `blocked` |
| has finished its turn | `idle` | | `done` |
| has ended its turn, and a background shell still runs | `busy` | | `done` |
| ended its turn with "Which one do you want, A or B?" (once) | `idle` | | `blocked` |

- The maker's page says running background work counts as working. Here `status` said so and `state` did not.
- A question showed in the listing within 0.3 s of its `PermissionRequest` hook. An ended turn showed
  0.3 s after its `Stop` hook.
- A plain pane's row has `pid`, `kind` `interactive`, `sessionId`, `status` and `waitingFor`. It has no `id`
  and no `state`. It read `busy` at work, `waiting` with `permission prompt` on a question, `idle` after
  a turn, and `busy` with only a background shell.
- A closed plain pane has no row. A background session without a process shows only with `--all`, as `done`, `stopped` or `failed`.

**Where `state` comes from.** When a background turn ends, Claude sends the model one more request. It asks
for a JSON object with `state`, `detail` and `needs`, judged from the last words of the answer. The drill counted
28 of these for 29 ended turns. The turn that ended in a question mark got its `blocked` without one.
Plain panes sent none. When the stand-in's reply was not JSON, Claude asked once more. A finished session
then stayed `working` for as long as it was watched (two homes). So on a real login each
turn may cost one more small request, and the `done` and `blocked` above, after a turn, are what the
stand-in was told to answer.

## Cost

Twenty calls in a row, with nine sessions listed, four times: median 43 to 44 ms, from 40 to 53 ms, and 50 ms
of processor time. `--all` made no difference. The load average was 1.8. A call with no supervisor running answers
`[]` or the kept rows, and starts nothing.

Each idle session keeps its two processes. One pair held 65 MB of memory (its share, `Pss`).

## Hooks and the session id

`SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Notification`,
`Stop`, `Interrupt` and `SessionEnd` all fired.

| How the session was started | `REMOTE_AGENTS_SESSION_ID` its hooks saw |
|---|---|
| the first `claude --bg`, with `ra-sleep` | `ra-sleep` |
| later ones, each with an id of its own, or with none | the first one's |
| with an id, where the supervisor was started without one | none |
| with no matter what, where an attach pane with `ra-x` had started the supervisor | `ra-x` |
| a plain pane with its own id, moved away with Left | the first one's |
| with `--settings '{"env":{"REMOTE_AGENTS_SESSION_ID":"ra-by-settings"}}'` | `ra-by-settings`, and again after `claude respawn` |

So this project's files for five sessions all landed under one id. An attached pane's own variable
changes nothing. The way round is the last row, or Claude's own `sessionId` from the listing.

## Stop

Each on a session in the middle of a nine-second command, twice, with the same result.

| What was done | The attach process | The session |
|---|---|---|
| pane closed | gone | ran on, and ended its turn with `Stop` |
| attach process ended with TERM | gone | the same |
| attach process ended with KILL | gone | the same |
| `/exit` | stays, and shows the list | the same |

A *plain* pane closed in the middle of a command took its Claude process with it, both times, and its
background shell too, both times.

## Leftovers

`claude daemon stop --any` was run with a command, a background shell and a question open, twice.

- The sessions ended at once and sent `SessionEnd`. The terminal hosts were gone after six to seven seconds. The running command ended too.
- **The background shell (`sleep 444`) ran on, both times**, as a child of the user's service manager. Its
  session read `done`. A third one, a command Claude had itself moved to the background after its
  120-second limit, outlived a killed supervisor.
- An attach pane stayed open, and blank.
- The files stay: `daemon.log`, `daemon/` and `jobs/<id>/` in Claude's folder, and the empty folder `/tmp/cc-daemon-<uid>`.

The supervisor was killed outright three times. With an attach pane open, a new supervisor was up within a second and took
over all three sessions. With none open (twice), the sessions ran on for about a minute, then ended.
After that kill the sessions that had been at work or waiting read `failed`, and the sockets stayed in `/tmp/cc-daemon-<uid>/`.

`claude attach` on a stopped session started a supervisor and brought the conversation back. The question it had been
waiting on was gone: "Interrupted".

## Kept apart from the owner's, and removed

The supervisor's socket is `/tmp/cc-daemon-<uid>/<hash>/control.sock`. The hash is the first eight
characters of the SHA-256 of Claude's folder, so a scratch `HOME` has a supervisor of its own. This was checked
with `claude daemon status` before the first `claude --bg`. `XDG_RUNTIME_DIR` was a scratch folder too.

The owner had no supervisor running. Their `settings.json` and the files of their last supervisor were the same
before and after, and their three remote-agents sessions kept their process ids.

Ended by the drill:

- its supervisors 2405702, 2416726, 2443956 and 2460131, and one in the second home whose pid was not kept,
  with `claude daemon stop --any` in the drill's own home; 2446523, 2447427 and 2466770 with a kill, by pid.
  Their hosts and sessions ended with them.
- by pid, the shells left over: 2442158, 2444219 and 2446903, with their `sleep` 2442159, 2444220 and 2446904
- its four tmux servers and stand-in models, which `drill_tmux.sh` ended

Removed by the drill:

- the homes and work folders `/tmp/rabg1` to `/tmp/rabg4`
- `/tmp/cc-daemon-1000`, which was not there before, with the sockets of the last killed supervisor
- `/tmp/claude-1000/-tmp-rabg1-work` to `-tmp-rabg4-work`, where Claude keeps the output of background shells

## Overall

Verdict overall: no

- The state it gives is given for a plain pane too. Nothing has to move to the background to read it.
- The hooks name the wrong session unless the id is given another way.
- A closed pane no longer ends a session, and a stopped supervisor leaves shells behind. This project would have both to clean up.
- `/exit` and Left leave a pane that looks alive and is not the session.
- It costs one more model request per turn, and it is a research preview.

What is worth its own look is the listing alone, for the panes this project already runs. `status` and
`waitingFor` come in 44 ms, and the row's `pid` is the pane's own process.

Not measured: a signed-in account, and so Remote Control, the real model's judgement of `state`, and which model is asked; a project that is a repository, where the maker's page says a background session moves its edits to a worktree; the trust question; auto mode's own refusals; the supervisor's stop of a session left idle for an hour, and its restart after an update; helpers and the hooks `SubagentStart`, `SubagentStop`, `StopFailure` and `PostToolUseFailure`; `claude stop` and `claude rm`, which were read about and not run; the listing on a busy host; macOS; any version other than 2.1.358.
