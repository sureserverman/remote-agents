# Acceptance: a phone asks to pair with Grok (2027-01-01)

Agent-state Sub-plan 6, Task 4.3 (BL-173). Real Grok Build 2.0.31 on the owner's login, in a private
tmux server made by `scripts/dev/drill_tmux.sh`, in the folder that the service uses for its own
short-lived Grok. Remote Control was already on. The owner made a phone ask, twice. Every digit and
every run of capitals was masked before a screen was shown or kept, and the phone's name is replaced.

Verdict (the row): an asking phone is the first row under `Controlling this computer`: `● <its name> asking`. A panel that is open shows it by itself, or after `r`
Verdict (the code): it is the line under that row, `Code ####-####`, two groups of four. It is there while the phone asks, and gone after an approval or a refusal. Nothing else shows a code
Verdict (the keys): with the phone's row selected the footer reads `Enter approve` and `x reject`. Each acts at once, with no second question. A refused phone is gone from the panel within half a second. An approval first reads `Working…` on the Remote Control row, for about four seconds, and then the row reads `● <its name> paired · last used <age>`
Verdict (selecting the row): the rows are Remote Control, Computer name, Target and then the phone, so it is three Down keys from the start. The footers on the way are `Enter pause` with `x remove`, `Enter rename`, and no action at all. After a refusal the selection is on Computer name
Verdict (another Grok): a Grok started while the first one still has the switch reads `On in another Grok window` and, after `Reading the devices…` for a second or two, the same asking phone with the same kind of code
Verdict (after the pane): the switch stays on and the phone stays paired when the Grok that approved it ends; a new Grok reads both
Verdict (switching off): the confirmation gets one more line, `Resets pairing    1 device must approve it again`. After it the switch reads Off and no phone is paired. Switched on again, the phone is not paired: it has to ask again
Switch after the measurement: on, as before it. No phone is paired
permission_mode after: unchanged
Not measured: how long a request stays open; two phones that ask at once; what `Enter` on a paired phone's row does, since its footer offers only `x remove`; any version other than Grok Build 2.0.31

Pairing: measured

## What follows for this project

- A paired phone is a row under the same heading as an asking one. Only the word at its end tells
  them apart, so a reader that takes every row there for a waiting phone is wrong.
- On the device row `x` refuses or removes the phone; on the first row `x` removes the computer. The
  footer must be read before the key, not only the row.
- The remove confirmation has a line more while a phone is paired.

## The bot's buttons and a real phone (2027-01-01, 7.8.0)

The owner tried them on their own phone and told what happened. Nothing else was recorded.

- **A Grok session open and idle:** the phone asked, and the bot's buttons answered it.
- **No Grok session open:** the phone could not ask. It was told to make sure that Grok is running on the
  computer. That sentence is not in this project. At 22:10 the service had opened its short-lived Grok,
  read the panel as connected and closed it again.

So the switch can read `Connected` while no phone can reach this computer. Grok's manual agrees: it
speaks of "the Grok process that holds the Remote Control connection"
(`22-permissions-and-safety.md`, 2.0.31). Not measured: Grok's shared background service
(`features.shared_daemon`), which is not switched on here.
