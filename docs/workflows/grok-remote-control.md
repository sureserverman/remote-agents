# Grok's Remote Control

Contracts for switching this computer's Remote Control from Grok Build's own panel. Human review is
still required before these become canonical. What was measured is in
`docs/acceptance-grok-remote-control.md`; answering a phone that asks to
pair (WF-GROK-002) was measured in `docs/acceptance-grok-pairing.md`.

## WF-GROK-001 — Switch Grok's Remote Control for this computer

- **Entry:** Bot: Settings → Remote Control → `Grok Remote Control`. Console: Settings →
  `Grok Remote Control` (drawn as `Grok · this computer`).
- **Preconditions:** Grok Build is installed and signed in as the owner. No idle Grok session is
  required: when none is open, the press starts one short-lived Grok pane for the panel and closes
  it afterwards. A Grok pane already busy, holding draft text, or showing a dialog is not used.
  It works on Linux and on macOS. On macOS a press was tried with a stand-in for Grok, not yet with
  a real Grok Build (`docs/acceptance-grok-remote-control-macos.md`, BL-208).
- **Steps:**
  1. The row shows the last reading for this machine: on, off, or unknown, with how long ago it was
     read (`read 12s ago`). There is one reading for this computer, shared by the bot and the console
     and kept over a restart, whichever of them made it. Reading status sends no key and opens no
     panel; before the first reading the row says that it has not been read yet. A kept reading that
     cannot be trusted (a link, someone else's file, one that does not parse) is unknown. The switch's page and result also show a note
     carried by the reading, such as when a temporary Grok pane was opened and closed, or that
     Remote Control is on in another Grok window.
  2. Offered directions follow the reading: on offers off; off offers on; an unknown reading offers
     both so that one which may be on can be stopped. What each direction costs is shown before
     the press. One press acts, with no question after it.
  3. A press uses an idle, empty, verified Grok pane when one is open. Otherwise it starts a
     short-lived Grok in its own tmux server in the fixed folder
     `~/.local/state/remote-agents/remote-control/cursor-agent`, with the owner's login, and closes
     that pane when the press ends. The pane is never a managed session and receives no prompt.
  4. The control types `/remote` into the empty composer, presses Enter on its one-entry menu, and
     reads the whole panel. On results, pressing Enter only when the selected row is Remote Control
     and the footer names the action that turns it toward the wanted state (turn on or resume);
     off presses `x` only when the footer offers remove, then presses Enter on the remove
     confirmation. Before the first of these action keys the shared reading becomes unknown, and only
     the wanted state read back makes it known again. It reads the panel again, closes it with
     Escape, and reports the state read back. When Grok closes the panel by itself it is opened
     again within the time limit; one still being drawn is waited for, and nothing is typed into it.
  5. When the panel reads `On in another Grok window`, turning on presses no key and reports on
     with that note. When Grok's panel is not one it knows, when the pane asks about folder trust,
     when Grok is signed out, or when the pane is not idle and empty, it reports why in this
     project's words, presses no action key, and closes any panel or temporary pane it opened. The
     row then keeps its last reading.
  6. Changes are serialised by one lock across processes. Another change already holding it makes
     this one refuse without sending a key. The console takes no press on a row it has not just
     read as unchanged; a bot button names the direction it offers.
- **Postconditions:** The row shows the state read from Grok's panel after the press, with its age,
  on both surfaces; any panel this press opened is closed; any temporary Grok pane it opened is ended.
- **Side effects:** Turning on lets a phone signed in to the owner's Grok account ask to control
  this computer while Grok is open here, and it stays on until removed in Grok's panel. Grok's panel says
  turning off removes this computer from its Remote Control and resets its pairing, returning it
  as a new computer: a phone that was paired has to ask again. The first
  temporary pane adds one folder entry to Grok's own workspace and trust lists; trust entries are
  not written by this service.
- **Refusals:**
  - The pane is not idle with an empty composer, or its program is not verified as Grok Build: no
    key is sent (DEC-177). The file the pane runs is asked for its version: found through `/proc` on
    Linux and with `lsof` on macOS. A trust or sign-in screen is reported and answered by nothing.
  - The panel's title, switch row, footer or confirmation differs from the one that was read, or
    the expected action is not offered: no action key is pressed; a panel this press opened is
    closed. A panel whose shape changed says so and nothing is pressed; the screen-check recipe is
    not taught this panel.
  - A temporary pane asks whether to trust its folder: the refusal names the folder and says the
    pane was closed; the owner trusts it in Grok before pressing again. A temporary pane that could
    not start is reported without a key.
  - An error, a cancel or a killed process after an action key leaves the row unknown, with both
    directions offered.
  - Grok's panel does not open, or does not settle: the press ends at its time limit (20 seconds for
    each wait) and says why.
  - The reading cannot be written before an action key: the key is not sent.
  - Two callers at once are serialised; a lock held past its wait refuses before any key.
    `F2` is never sent to Grok.
- **Invariants:**
  - The row never says off once a key that may have turned the switch on was sent, until off is read
    from Grok's panel again.
  - Reading status sends no key and opens no panel; only a press reads the panel.
  - Only the row and action the panel was just read to show are pressed. No message or prompt is
    typed into any pane; only the measured `/remote` command and the panel's measured keys are
    sent to an idle, empty, verified Grok pane.
  - A panel or temporary pane opened for a press is closed on every exit path, including an error and
    a cancel. A service that is killed during a press leaves the temporary pane, and its next start
    ends it, after any press that the console is making. A tmux that fails for several seconds on
    end can leave the panel open.
  - No pairing code or provider screen text is stored or logged, and a press on the switch echoes
    none; provider text is replaced by this project's words.
- **See also:** DEC-070, DEC-071, DEC-075, DEC-084, DEC-099, DEC-103, DEC-122, DEC-145, DEC-155,
  DEC-163, DEC-164, DEC-166, DEC-167, DEC-169, DEC-177, DEC-178, DEC-180, DEC-192, DEC-198,
  DEC-199, DEC-206, DEC-209; `docs/acceptance-grok-remote-control.md` and the earlier panel survey
  `docs/acceptance-2026-12-21-grok-remote.md`.
- **Last verified:** 2027-01-01 on branch `agent-state`, by
  `tests/integration/test_grok_shared_reading.py`,
  `tests/integration/tmux/test_grok_control_pane.py`,
  `tests/frontend_contract/test_grok_remote_control_row.py`,
  `tests/unit/adapters/agents/cursor/test_remote_control.py` and
  `tests/unit/adapters/tmux/test_grok_controls.py` with recorded fixtures.

## WF-GROK-002 — Approve or refuse a phone that asks to pair

- **Entry:** the bot's `Remote Control` section or `Grok Remote Control` page,
  `Phones asking Grok to pair`; or the console's Settings, `Grok · phones asking`.
- **Preconditions:** Remote Control is not read as off. A phone signed in to the owner's Grok
  account asked to pair with this computer. It can ask only while a Grok is open here: the
  connection belongs to a running Grok. The short-lived one of step 1 is not one to count on.
- **Steps:**
  1. The press opens Grok's `/remote` panel, in an idle Grok session or a temporary one
     (WF-GROK-001), waits until Grok has read its devices, and closes it.
  2. Each phone that asks is listed by its name, with `Approve` and `Refuse`. Its code is shown for
     the owner to compare with the phone: on the bot in one message apart, which cannot be
     forwarded and is removed at the next press; on the console in the dialog, until it closes.
  3. A press on either answer opens the panel again. It must show one phone that asks with that name
     and that code. The selection is moved down to it, and the key is sent only while its row is
     selected and the footer offers `Enter approve` and `x reject`.
  4. The panel is read until that phone no longer asks and, for an approval, is listed as paired.
  5. When no phone asks, both surfaces say so, and that a Grok session must be open for one to ask.
- **Postconditions:** the result says `Approved` or `Refused` with the phone's name only when that
  was read back. An approved phone stays paired until Remote Control is turned off.
- **Side effects:** the switch's own reading is made new by each look. A temporary Grok session may
  be started and ended.
- **Refusals:** a phone that left, has another code, or shares its name and code with another gets
  no key, and the result says that nothing was pressed. A request is answered once; after that, or
  after a restart, the owner looks again. A phone whose row this reader does not know is pointed to
  Grok's own panel. An answer that was sent and not read back is told as not confirmed.
- **Invariants:** no code is in a file, a log, a store row, a button or the view the bot redraws;
  the console's palette, which can save a picture of the screen, does not open over a code; the
  panel is read before every key.
- **See also:** DEC-122, DEC-163, DEC-169, DEC-198, DEC-199, DEC-206, DEC-209; BL-173.
- **Last verified:** 2027-01-01 on branch `agent-state`, by
  `tests/unit/adapters/agents/cursor/test_remote_pairing.py`,
  `tests/frontend_contract/test_grok_remote_control_row.py` and the panel recorded in
  `docs/acceptance-grok-pairing.md`. The owner answered a real phone with the bot's buttons; the
  console's were not pressed for one.
