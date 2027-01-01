# Acceptance: Grok's Remote Control on macOS (2027-01-01)

Agent-state Sub-plan 6, Task 4.2 (BL-208). The drill Mac: macOS 27.3.1 on Apple silicon, tmux 3.8,
over SSH. No service was started, no bot token was there, and nothing was installed. It has no Grok
Build: its `cursor-agent` is the program from before Grok (2026.10.22), and there is no `~/.grok`.

Verdict (before): a press waits 15 seconds, says that a temporary Grok pane could not be started, and sends no key. That is so for every program, because no pane is ever verified without `/proc`
Verdict (after, a program that can be verified): a stand-in that draws the recorded Grok panel is verified from the process table. The press turns it on in 1.8 seconds with the same keys as on Linux, a press for off reads it as off in 1.3, and no pane, process or socket is left
Verdict (after, a program that is not Grok): the Mac's own `cursor-agent` is not verified and gets no key
Verdict (what names a program): `ps` prints the name that a process was started under, and for a Grok pane that is `cursor-agent`; `lsof -d txt` lists the file it runs first, with its device and inode, and keeps the old inode after the file is replaced or deleted
Not measured: a press on a real Grok Build on macOS, since none is installed on the Mac; BL-208 stays open for that one try

## What was done

- The product's own code was copied to a temporary folder, once from before the change and once with
  it, and run by the Python of the installed `remote-agents`. The pane was bound by the same
  function that the service uses (`_bind_control_panes`), with a scratch home and a private tmux
  socket folder. The folder was deleted afterwards.
- The stand-in is the one from `tests/integration/tmux/test_grok_control_pane.py`. It is a Python
  program, so for it alone the expected version line was `Python <n>` and not `grok <version>`.
- The keys it logged for on and then off: `/remote`, Enter, Enter, Escape; `/remote`, Enter, Escape.
  The stand-in starts afresh for each press, so the second one found the switch already off.

| Started as | `ps -o comm=` | first file of `lsof -a -p <pid> -d txt -FftDin` |
|---|---|---|
| `/bin/sleep` under the name `cursor-agent` | `cursor-agent` | `/bin/sleep` |
| a link to `/bin/sleep` | the link's path | `/bin/sleep` |
| a program whose file was replaced | the path | the path, with the inode from before |
| a program whose file was deleted | the path | the path, with the inode from before |

`lsof` answered in 0.02 seconds. So the program is the first listed file, and only while the file on
disk still has the listed device and inode. Its `--version` line is then checked as on Linux.
