# Stage 3 premises — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Goal: the owner's console comes back from a fold with its panes at the right sizes, whatever happened to the terminal meanwhile.
Risk: LOW — tmux hook arguments and one relayout call, each under a real-tmux test.

Outcomes:
- Works: folding to one pane and unfolding restores the three panes at their sizes
- Works: resizing the terminal while folded, then unfolding, gives the right column its sessions and feed rows at once, without another resize
- Works: attaching a second terminal to a folded console leaves it folded

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: tmux 3.4's `if-shell -F -t <target>` evaluates the format against the target's window, so a layout hook fired from another session's zoomed window reads the console's own zoom flag (Task 3.1; the Risk line's "tmux hook arguments").
Checked: 2026-12-20, tmux 3.4, a private server (`tmux -L ra-premise-<pid> -f /dev/null`): session `ra-console` with two panes unzoomed, session `other` with two panes zoomed; `if-shell -F -t other: '#{?window_zoomed_flag,0,1}'` and `if-shell -F -t ra-console: '...'`, each setting a global option.
Result: console zoom 0, other zoom 1; evaluated against `other:` the condition read zoomed (`no`), with `-t ra-console:` it read unzoomed (`yes`). Server killed after.
Verdict: holds

## Premise 2
Assumption: a client attached through a pty fires `client-attached` on the console session (Task 3.3's real-client test).
Checked: not run before the task; Task 3.3's test attaches a real client and is the check.
Result: —
Verdict: not checkable here before Task 3.3 — the task's own test drives a real attach
