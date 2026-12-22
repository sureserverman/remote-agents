# Grok's interrupt key, measured (2026-12-22)

Verdict: Ctrl+C interrupts, when Grok's text box is empty.

Grok Build 2.0.25, in a throwaway home on a private tmux socket, with a stand-in model that streams
lines or asks for a `sleep 40`. No account was used, so no quota was spent. The profile is
`cursor-agent`.

| Case | Key | What happened |
|---|---|---|
| An answer is streaming | `Ctrl+C` once | Ended in about 0.1 s: `Turn cancelled by user in …`. `StopCancelled` fired. The session stayed open. |
| A command is running | `Ctrl+C` once | The same, and the command ended. |
| An answer is streaming, text in the box | `Ctrl+C` once | The text was deleted **and the turn went on**. |
| An answer is streaming, a message queued | `Ctrl+C` once | The turn ended and Grok sent the queued message next. |
| Nothing has been answered yet | `Ctrl+C` once | The turn ended, the message went back into the box, and `StopCancelled` fired. |
| Any running turn | `Esc` | Nothing happened to the turn. |
| Nothing is running | `Ctrl+C` once | Nothing. Grok stayed open. |
| An answer is streaming | `Ctrl+C` twice, 0.4 s apart | The turn ended. Grok stayed open. |

So the service presses `Ctrl+C` once, and only when the pane was verified to run Grok (DEC-177),
the turn the owner saw is still the marked one (DEC-104), the screen shows it running, nothing is
being asked and the text box is empty. The marker and the screen are read under the key lock,
right before the key.

The service's own terminal code was then run on the same set-up: an answer and a running command
were each reported interrupted in about 0.1 s, text in the box and an idle Grok got no key, and
with a message queued the first press ended the first turn while a second press for that same turn
was refused.

**Not measured.** Grok's guide says `Ctrl+C` opens a panel when subagents are running. The service
confirms an interrupt by `StopCancelled`, by the `Turn cancelled by user` line, or by the prompt
put back in a box that was empty. Without any of them it reports that the interrupt was not confirmed, and presses nothing more.
