# Plan demo — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Environment: (see below)

Run on 2026-12-20, Linux (tmux 3.4), by the demo evaluator, within the owner's bounds (master OD-26): a private tmux socket only, no second service, no bot, no real agent logins, no pytest.

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

# Stage 1

## Outcome 1
> Works: a message sent while the session is idle is typed and sent, as today
Verdict: not shown here
Evidence:
Needs a running remote-agents service (bot Send message or a queued release) and a live OpenCode 2 session. The bounds forbid a second service and real OpenCode logins, and tests/e2e/fake_agents/ has no OpenCode fake. A person needs the owner's own service and bot with one OpenCode 2 session.


## Outcome 2
> Works: a message sent while a turn runs is held, even when the footer shows glyphs the service does not know
Verdict: not shown here
Evidence:
Needs a running remote-agents service (bot Send message or a queued release) and a live OpenCode 2 session. The bounds forbid a second service and real OpenCode logins, and tests/e2e/fake_agents/ has no OpenCode fake. A person needs the owner's own service and bot with one OpenCode 2 session.


## Outcome 3
> The pane shows the command palette, a picker or the slash menu → the message is held and the row says the pane is not ready
Verdict: not shown here
Evidence:
Needs a running remote-agents service (bot Send message or a queued release) and a live OpenCode 2 session. The bounds forbid a second service and real OpenCode logins, and tests/e2e/fake_agents/ has no OpenCode fake. A person needs the owner's own service and bot with one OpenCode 2 session.


## Outcome 4
> OpenCode's server does not answer → the screen decides, as today
Verdict: not shown here
Evidence:
Same as Outcome 1, plus a way to make that session's OpenCode server stop answering. A person needs the owner's service, bot and one OpenCode 2 session.


# Stage 2

## Outcome 5
> Works: a handoff into a branch that does not exist yet in another repository opens its successor there, and the successor creates the branch
Verdict: not shown here
Evidence:
The runbook (docs/operator-runbook.md, Session rollover) says only the bot's service runs rollovers, on its 30-second pass; the console only shows and asks for them. The bounds forbid starting a second service. A person needs the owner's service with two registered repositories and a planning plugin writing a v2 handoff into a new branch.


## Outcome 6
> Works: "Rollover with a note" on a Codex session working in a subfolder of a repository writes the note and hands over
Verdict: not shown here
Evidence:
The runbook (docs/operator-runbook.md, Session rollover) says only the bot's service runs rollovers, on its 30-second pass; the console only shows and asks for them. The bounds forbid starting a second service. It also needs a real Codex that writes the note (fresh_codex.py only draws a composer). A person needs the owner's service and one Codex session started in a subfolder of a repository. Premise not checked here: `session_folders` records that folder.


## Outcome 7
> A handoff naming another existing branch, a detached checkout, or an absent branch in the same repository → refused `branch-mismatch`, as today
Verdict: not shown here
Evidence:
The runbook (docs/operator-runbook.md, Session rollover) says only the bot's service runs rollovers, on its 30-second pass; the console only shows and asks for them. The bounds forbid starting a second service. A person needs the owner's service and a planning session whose handoff names another branch, a detached checkout, or an absent branch in the same repository.


## Outcome 8
> A project whose path holds a space, a quote or a `$` → the note rollover fails `no-handoff-root` and the notice says the folder name cannot be typed safely
Verdict: not shown here
Evidence:
The runbook (docs/operator-runbook.md, Session rollover) says only the bot's service runs rollovers, on its 30-second pass; the console only shows and asks for them. The bounds forbid starting a second service. The failure is also told as a bot notice. A person needs the owner's service and bot, and a project whose path holds a space, quote or `$`.


## Outcome 9
> A note request that went stale → the notice names how long that case waited
Verdict: not shown here
Evidence:
The runbook (docs/operator-runbook.md, Session rollover) says only the bot's service runs rollovers, on its 30-second pass; the console only shows and asks for them. The bounds forbid starting a second service. The result is a bot notice. The owner needs to see it on their bot, after a note request left more than 10 minutes.


# Stage 3

## Outcome 10
> Works: folding to one pane and unfolding restores the three panes at their sizes
Verdict: holds
Evidence:
Setup, shared by Outcomes 10-12. Built the way it ships: `uv tool install --managed-python .` from the worktree into a throwaway tool dir (scratchpad/demo/tools, bin). Throwaway HOME with a hand-written config.toml (`[paths]`, `[limits]`) and a one-project registry (`demo-proj`, a fresh git repo). `TMUX_TMPDIR` set to a private folder, so the console's `-L remote-agents` socket was `scratchpad/demo/tmuxtmp/tmux-1000/remote-agents`, not the owner's. The "terminal" was my own outer tmux (`ra-demo-d3b28628`, later `ra-demo-d3b28628-t1` and `-t2`), 200x50, running `remote-agents` with `TMUX` unset. Keys reached the console only through `send-keys` to my outer pane. No service ran (doctor: `service_inactive`). No agent was displayed: no agent profile can be launched here (doctor: `no_profile_available`), so the fold was driven with the projects surface in the left slot.

Console came up as four panes: projects left, then sessions, limits and feed on the right.
`list-panes -t ra-console`: `%0 w=119 h=49 x=0` | `%1 w=80 h=19 x=120 y=0` (sessions) | `%3 w=80 h=8 y=20` (limits) | `%2 w=80 h=20 y=29` (feed). Fold key is `prefix h`, bound to `remote-agents console panes`.

Pressed `C-b h` in the terminal. Pane sizes sampled every 250 ms:
- +250 ms: unchanged; +500 ms: `%0 w=188`, column `w=11`; +750 ms: `%0 w=200 h=49 zoom=1`. The column slid off, then the window zoomed. The screen showed only Projects across all 200 columns.

Pressed `C-b h` again:
- +500 ms: `%0 w=139`, column `w=60`, feed `h=1`; +750 ms: `%0 w=119`, column `w=80`, limits `h=27`, feed `h=1`; +1000 ms on: `%0 w=119 h=49 | %1 w=80 h=19 | %3 w=80 h=8 | %2 w=80 h=20 | zoom=0`.
These are exactly the sizes from before the fold. The screen showed Sessions 0, Limits (claude/codex `no reading yet`) and Feed (`No notifications yet.`) in their boxes.
Residual: not tried with an agent in the left slot (runbook step 15), because no agent could be launched here.


## Outcome 11
> Works: resizing the terminal while folded, then unfolding, gives the right column its sessions and feed rows at once, without another resize
Verdict: holds
Evidence:
Same setup as Outcome 10. Folded at 200x50 (`%0 w=200 h=49 zoom=1`). While folded, resized the terminal with `resize-window -x 150 -y 40`. The console client read `150x40`, still folded (`%0 w=150 h=39 zoom=1`, column panes `w=1`, heights 15/5/17).
Pressed `C-b h` once, with no further resize. 3 s later: `%0 w=89 h=39 | %1 w=60 h=15 | %3 w=60 h=8 | %2 w=60 h=14 | zoom=0`. That keeps the 60/40 split at the new width, and limits keeps its 8 rows.
Screen capture (scratchpad/demo/cap11.txt): the Sessions box was drawn 60 wide with its text wrapped to fit (`No managed sessions on this host. Launching one starts / it here. F12 returns to Projects.`) and its footer `No session is selected · j k to choose one` on its last row. Limits showed six rows and `read 14:42`. Feed showed its title and `No notifications yet.` in a box down to the bottom row. No frame was cut off or drawn at the old size.


## Outcome 12
> Works: attaching a second terminal to a folded console leaves it folded
Verdict: holds
Evidence:
Same setup as Outcome 10. The first outer server crashed when I opened a second session on it (`server exited unexpectedly`). That was my harness tmux, run with `window-size manual`, not the product. Its client left, and the console stayed folded with no client attached (`%0 w=200 h=49 zoom=1`). I then used one outer tmux server per terminal.
1. Terminal 1 (200x50) ran `remote-agents` into the folded console with no client attached. Sampled for 6 s: `zoom=1` throughout. The screen showed only Projects.
2. With terminal 1 still attached, terminal 2 (170x45) ran `tmux -L remote-agents attach-session -t ra-console:` (README step 8). `list-clients`: `/dev/pts/2 200x50`, `/dev/pts/22 170x45`. Sampled for 5 s: `%0 w=170 h=44 zoom=1`, column panes `w=1`. Terminal 2 showed only Projects.
3. Detached terminal 2, then entered again from it with `remote-agents`. Sampled for 6 s: still `zoom=1`.
4. Then pressed `C-b h` in terminal 2: `%0 w=101 h=44 | %1 w=68 h=17 | %3 w=68 h=8 | %2 w=68 h=17 | zoom=0`. The column was drawn at once at that size.


# Stage 4

## Outcome 13
> Works: a `not checked` for a reason that cannot change is not tried again until an agent or this service changes version
Verdict: not shown here
Evidence:
The screen check runs only inside `serve` (runbook, Screen checks: two minutes after `serve` starts, then hourly). The bounds forbid a second service. `remote-agents doctor` in the throwaway HOME printed `screen_checks: {claude, codex, cursor-agent, opencode: "not checked yet"}`, which is all it can show with no service. A person needs this build's service running on a disposable host, with an agent whose result is `needs a login` or `declares no composer`, watched across two hourly passes and then an agent version change.


## Outcome 14
> Works: a `not checked` from a tmux failure is tried again after 6 hours, not every hour
Verdict: not shown here
Evidence:
The screen check runs only inside `serve` (runbook, Screen checks: two minutes after `serve` starts, then hourly). The bounds forbid a second service. `remote-agents doctor` in the throwaway HOME printed `screen_checks: {claude, codex, cursor-agent, opencode: "not checked yet"}`, which is all it can show with no service. A person needs this build's service on a disposable host, a tmux failure during a check, and more than 6 hours of watching (or a host clock they can move).


## Outcome 15
> Works: a "screens changed" notice goes away once the check passes, even if the service restarted in between
Verdict: not shown here
Evidence:
The screen check runs only inside `serve` (runbook, Screen checks: two minutes after `serve` starts, then hourly). The bounds forbid a second service. `remote-agents doctor` in the throwaway HOME printed `screen_checks: {claude, codex, cursor-agent, opencode: "not checked yet"}`, which is all it can show with no service. The notice is on the bot. The owner needs to see it on their bot: a failing check, a service restart, then a passing check.


## Outcome 16
> The notice store cannot be read → nothing is sent in that pass, and nothing is sent twice
Verdict: not shown here
Evidence:
The screen check runs only inside `serve` (runbook, Screen checks: two minutes after `serve` starts, then hourly). The bounds forbid a second service. `remote-agents doctor` in the throwaway HOME printed `screen_checks: {claude, codex, cursor-agent, opencode: "not checked yet"}`, which is all it can show with no service. The result is that a bot notice is not sent. A person needs this build's service with an unreadable notice store and their bot.


## Outcome 17
> An agent that ignores the hangup → it is killed, and the check's folder is removed
Verdict: not shown here
Evidence:
The screen check runs only inside `serve` (runbook, Screen checks: two minutes after `serve` starts, then hourly). The bounds forbid a second service. `remote-agents doctor` in the throwaway HOME printed `screen_checks: {claude, codex, cursor-agent, opencode: "not checked yet"}`, which is all it can show with no service. `tests/e2e/fake_agents/screen_check_agent.py deaf` is the fake for this, but only the service's check can start it. A person needs this build's service on a disposable host with that fake on PATH as an agent.


# Stage 5

## Outcome 18
> Works: each open entry carries a `Re-verified` line dated in this sweep that names the outside event it waits for
Verdict: holds
Evidence:
Read `/mnt/vault/Portfolio/infra/remote-agents/backlog.md` (166 lines), without editing it. `grep -nE '^## '` lists ten open entries: BL-170, 169, 165, 163, 162, 126, 124, 112, 094, 039.
Each has exactly one `**Re-verified:** 2026-12-20` line, and each line ends with what it waits for:
- BL-170: one measured note rollover on a real OpenCode session and one on a real Grok pane.
- BL-169: the owner's choice of an exact adoption signal for a Codex note rollover.
- BL-165: the owner's go-ahead, with a disposable host, an OpenCode Console or Go login, and a real metered limit.
- BL-163, BL-162: a second chat bot being planned.
- BL-126: a host that runs many rollable sessions at once.
- BL-124: new evidence the owner accepts, such as a second host in use (§5) or an event a timer cannot serve (§9).
- BL-112: a Grok session reaching a real usage limit, captured at the stop and at the lift.
- BL-094: an uncurated agent becoming ordinary, then an owner decision.
- BL-039: the loop recurring under its reproduction, or a Textual release that fixes it.
None of these is work the code could do alone.


## Outcome 19
> Works: no entry this sweep closed (BL-148, BL-150, BL-161, BL-166) is still there, and every file or function an open entry names still exists
Verdict: holds
Evidence:
`grep -nE '^## BL-(148|150|161|166)\b' backlog.md` matched nothing (exit 1). Those ids appear only in the allocation note at line 12.
Every file or symbol an open entry names exists in the worktree (`test -e` and `grep -rn`, presence only):
- Files: `composition/service.py`, `adapters/agents/hook_identity.py`, `adapters/agents/codex/__init__.py`, `adapters/agents/cursor/grok_screens.py`, `application/owner_channel.py`, `application/limit_resume.py`, `application/console.py`, `adapters/telegram/`, `tests/live/test_opencode_internet_pairing.py`, `tests/live/test_opencode_metered_read.py`, `docs/acceptance-opencode-metered-limits.md`, `scripts/check_opencode_parity.py`, and `tests/e2e/test_console_panes.py`, which holds `test_a_transient_wide_split_then_narrow_leaves_the_sessions_pane_idle` at line 552.
- Symbols: `finished_turn_since` (called at service.py:1400), `note_rollover=True` (codex :201, claude :210), `idle_by_agent_word`, `PAYLOAD_THREAD`, `OwnerChannel.flush` / `holding`, five `self._sending = asyncio.Lock()` (schedule, rollover, binding, screen check, restart notifications), `RolloverPass`, `_tell`, `_type_text`, `STARTUP_PATIENCE = timedelta(seconds=90)`, `PaneState` (IDLE/BUSY/COMPOSING/DIALOG/UNKNOWN), `limit_screen=None` (grok_screens.py:111), `CONSOLE_BINDINGS`, `reserved_keys_by_profile`, and `Console.recover` (console.py:1550).
- `uv.lock` pins textual 8.2.8.
Minor: BL-169 cites `composition/service.py:1393`. The call is now at line 1400, so the cite is stale.


# Findings

Blocking: none. No Outcome shown here failed.

Not shown here (residual): Outcomes 1-9 and 13-17. Each needs the running service, the bot, or a live OpenCode or Codex session, and the bounds forbid all three. The plan goal is a pytest command, which another job runs. This demo did not run it.

Material: none.

Minor:
- BL-169 cites `composition/service.py:1393`. The `finished_turn_since` call is now at line 1400.
- Gate criterion 5 says "a reading of nine entries". The backlog holds ten open entries, because BL-170 was opened on 2026-12-20. The Task 5.1 commit also says ten.
- Outcomes 10-12 were driven with the projects surface in the left slot. The runbook's step 15 drives the fold with an agent displayed, and that was not tried.

Verdict: PASS with residuals.
