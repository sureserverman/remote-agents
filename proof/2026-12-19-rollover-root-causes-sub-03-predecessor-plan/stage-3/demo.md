# Plan demo — 2026-12-19-rollover-root-causes-sub-03-predecessor-plan

Environment: (see below)

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

Setup for every run (console only, per OD-3: no `serve`, no Telegram, no real agent):
- Build: `UV_TOOL_DIR=<scratch>/tools UV_TOOL_BIN_DIR=<scratch>/bin uv tool install --managed-python .` at 22:59 from the worktree at `26dd885a` (the uncommitted edits to `rollover.py` and the others that appeared later, from 23:13, are not in it).
- Throwaway HOME `/tmp/claude-1000/s/089490077836/scratchpad/demo/home`: a config.toml with `[paths]`, `[limits]` and `[rollover] auto_rollover = true`, a one-project registry (`qualification`, a git repo on `main`), and its own state database.
- Every command ran under `env -u TMUX HOME=<home> XDG_*=<home>/… TMUX_TMPDIR=<scratch>/tmuxdir PATH=<home>/bin:…`. `strace -e execve` on the first `tui` showed it runs `tmux -L remote-agents …`. With `TMUX_TMPDIR` set, that socket was `<scratch>/tmuxdir/tmux-1000/remote-agents`, a private server; the surfaces themselves ran on a private `tmux -L ra-eval-s3`.
- `claude` on that PATH was a stand-in script, not Claude: `--version` prints `2.1.346 (Claude Code)`. It draws the fixture `tests/fixtures/panes/claude/idle.txt`, which is Claude's idle screen, and logs every line typed to it. On `/exit` it exits. No model was called.

# Stage 1

## Outcome 1
> Works: the old session is stopped within one pass of its last turn ending, whatever its screen draws around the composer.
Verdict: not shown here
Evidence: needs the service's rollover pass (`serve`), which is the only thing that stops a predecessor. Per the runbook: "Only the bot's service does this … the console panes show it and ask for it but never act". OD-3 forbids starting a second service. To show it, a person needs a host where `serve` may run, plus a real Claude session with the planning band mod that hands off `ready`.


# Stage 2

## Outcome 2
> Works: the old session exits after its successor accepts, also when it left a background task running.
Verdict: not shown here
Evidence: same cause as Outcome 1. Only the service's pass sends the post-accept `/exit` and answers "Background work is running". To show it, a person needs `serve` on a host where it may run, and a real Claude predecessor with a background task.


## Outcome 3
> The owner presses Stop or Fresh on a session whose rollover is open and has no successor started yet → the rollover is cancelled first, named as cancelled by the owner, and the stop then runs; once a successor has started, the rollover finishes over the stopped session, or fails `predecessor-gone` naming the owner's stop if its successor still waits on its folder-trust question.
Verdict: holds (Stop with no successor, console); not shown here (Fresh; the started-successor half; the bot)
Evidence:
1. `remote-agents tui --config <home>/.config/remote-agents/config.toml`. Then: Enter on `qualification`, then "Launch a new session", then `claude`. The tui attached to `ra-ab25cd1f-…`, which drew the idle Claude screen. Detached with C-b d. (The two earlier launches, #1 and #2, failed while the stand-in was being fixed. They have nothing to do with the Outcome.)
2. `remote-agents pane sessions --config …` (the console's sessions pane) listed `qualification · claude #3  running`. Its key bar read `a attach i inspect r rename c clean up m remote l rollover`.
3. Selected #3 and pressed `l`. The toast read "Rollover asked for — it happens at the workflow's next handoff." The detail menu now offers "Cancel rollover". The throwaway DB holds `rollovers` row `d3fd5ba5…`, state `requested`, successor empty. Its history row 1 is `→ requested` at 23:15:16.
4. Picked "Stop and close" in that menu. The toast read "**Stop and close: the session has ended. Its open rollover was cancelled first.**" The header read "That session is no longer available."
5. The stand-in's log shows `got '/exit\n'` then `exit`. The session row is now `ended`, and its tmux session is gone from the private server. The rollover row is `cancelled`. Its history row 2 is `requested → cancelled`, detail `owner stopped the session`, at 23:15:36.
6. The sessions list now shows only #1 and #2. The feed pane read "No notifications yet."

Not shown here: Fresh (F6 works on an agent shown in the full console, which was not set up). Also not shown: the half where a successor has started (`predecessor-gone` and finishing over the stopped session), because it needs the service's pass. The bot's side needs the owner's Telegram.


# Stage 3

## Outcome 4
> Works: a rollover failed for a reason the service raised shows "Retry rollover"; one press launches a fresh successor for the same handoff id.
Verdict: not shown here
Evidence: only the service's pass ends a rollover FAILED and launches its successor, and OD-3 forbids starting `serve`. No owner action on the console makes a FAILED rollover, and seeding the database would not be the user's route. To show it, a person needs `serve` on a host where it may run: a `ready` from a real Claude/Codex plan session, a failure the service raises (for example `predecessor-not-idle`), then "Retry rollover" on the console and on the bot, with the owner's Telegram for the bot.


## Outcome 5
> The successor had already written `accepted` or `failed` for that id → the action is not offered; the session's row says the handoff is spent and names its code.
Verdict: not shown here
Evidence: same cause as Outcome 4. A spent handoff needs the pass to launch a successor that writes `accepted` or `failed`. To show it, a person needs `serve` and a real successor session (or the owner's live service), plus the owner's Telegram for the bot.


# Findings

- Blocking: none. No Outcome was seen to fail. Everything that could run on the console held.
- Residual: Outcomes 1, 2, 4 and 5 are not shown here, and neither are the Fresh and started-successor halves of Outcome 3. All of them act only in the service's pass, and OD-3 forbids a second service. Every bot side needs the owner's Telegram.
- Minor: in the console's sessions pane, the Stop result says "Its open rollover was cancelled first" but not who cancelled it. The words "owner stopped the session" appear only in the rollover's stored history. Once the session has ended its row leaves the list, and the feed shows nothing, so on this surface the owner has no screen where that cause is named.
- Minor (observation): after `l` (Rollover now), no `request.json` appeared under the project's `.claude/handoffs/`; only the `requested` row was written. The runbook says the press "writes `request.json` for the workflow". This may be the service's job, which was not running, so it is not judged here.
- Minor (usability): in the agent picker and the session-detail menu, no row is highlighted when the list opens. Enter right away acts on no row. In the agent picker it went back to the project menu without launching.
- Note: the worktree gained uncommitted edits during this demo, from 23:13 on (`application/rollover.py`, `rollover_book.py`, `ports/rollover_store.py`, the incidents test and the workflow doc). This demo used the build from `26dd885a`, made before them. The gate must run on whatever is committed in the end.
- Not checked by the demo: the plan goal's test command and the e2e test. This demo may not run test suites; the gate runs them.

Cleanup: `tmux -L remote-agents kill-server` and `tmux -L ra-eval-s3 kill-server` under the private `TMUX_TMPDIR`. That ended both stand-in agents, both surfaces, and the strace wrapper that had attached to the private server. A `ps` scan found no process with the scratch path. No background jobs were started. The owner's service, database, tmux server and Telegram were not touched.
