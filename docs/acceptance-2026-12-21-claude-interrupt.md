# Claude's interrupt key, measured (2026-12-22)

Verdict: Esc interrupts

Claude Code 2.1.356, in a throwaway home on a private tmux socket, with a stand-in model that
streams lines or asks for a `sleep 40`. No account was used, so the prompt the plan allowed on the
owner's account (OD-28) was not needed.

| Case | `Esc` once | `Ctrl+C` once |
|---|---|---|
| An answer is streaming | Turn ended, session open | Turn ended, session open |
| A command is running | Turn and command ended, session open | The same |
| An answer is streaming, text in the box | Turn ended, text kept | Turn ended, text kept |
| An answer is streaming, a message queued | Turn ended, the queued message started at once | The same |
| Nothing has been answered yet | Turn ended; the message goes back into the box and no line is drawn | Not measured |
| The same, with text in the box | Turn ended, `Interrupted` drawn, text kept | Not measured |
| Nothing is running | Nothing | Nothing |

`Ctrl+C` twice, 0.4 s apart, ended the turn and did not exit. A second `Ctrl+C` is still Claude's
documented exit, so `Esc` is the one declared. It is sent once.

## What the service has to know

- **No hook fires.** Neither key runs `Stop` or `StopFailure`. Only the screen says the turn is
  over, so the service ends the turn's marker itself.
- **While an answer streams, no busy line is drawn.** The footer says `esc to interrupt`, and text
  in the box hides that. The marker its submit hook wrote is what shows a turn is running.
- **A queued message has already run its submit hook.** It starts under the same marker, so the
  marker is kept when the screen shows the next turn, with a new start time: a second press of the
  same control is refused instead of ending the queued turn.
- **On a permission question `Esc` declines.** The service sends nothing there.

The service's own terminal code was then run on the same set-up. It ended an answer, an answer
with text in the box, a running command and an answer with a message queued, each in about 0.5 s,
and sent an idle Claude nothing.

**A limit.** Any other look at the pane also ends an old marker on a screen that shows the
`Interrupted` line last. If Claude ever drew that line a moment before a queued message, the queued
turn would run unmarked. That was not seen in any run.

## The screens

An answer, before:

      line 52
      line 53
      line 54
      line 55
      line 56
    ──────────────────────────────────────────────────────────────────────────────
    ❯
    ──────────────────────────────────────────────────────────────────────────────
      ⏸ manual mode on · esc to interrupt

After:

      line 53
      line 54
      line 55
      line 56
    ∷ Interrupted · What should Claude do instead?
    ──────────────────────────────────────────────────────────────────────────────
    ❯
    ──────────────────────────────────────────────────────────────────────────────
      ⏸ manual mode on · ? for shortcuts

A running command, before:

    ● Waiting · 2s
      ⎿  $ sleep 40; echo hi (3s)
         (ctrl+b twice to run in background)
    · Quantumizing… (3s · ↓ 3 tokens)
    ──────────────────────────────────────────────────────────────────────────────
    ❯
    ──────────────────────────────────────────────────────────────────────────────
      ⏸ manual mode on · esc to interrupt · ← for agents

After:

    ❯ TOOLONE
      No result recorded for 1 call
      ⎿  $ sleep 40; echo hi
      ⎿  Interrupted · What should Claude do instead?
    ──────────────────────────────────────────────────────────────────────────────
    ❯
    ──────────────────────────────────────────────────────────────────────────────
      ⏸ manual mode on · ? for shortcuts · ← for agents
