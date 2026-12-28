# Grok's Remote Control

Contracts for switching this computer's Remote Control from Grok Build's own panel. Human review is
still required before these become canonical. What was measured is in
`docs/acceptance-grok-remote-control.md`; paired-device approval was not measured and is not built.

## WF-GROK-001 — Switch Grok's Remote Control for this computer

- **Entry:** Bot: Settings → Remote Control → `Grok Remote Control`. Console: Settings →
  `Grok Remote Control` (drawn as `Grok · this computer`).
- **Preconditions:** Grok Build is installed and signed in as the owner. No idle Grok session is
  required: when none is open, the press starts one short-lived Grok pane for the panel and closes
  it afterwards. A Grok pane already busy, holding draft text, or showing a dialog is not used.
- **Steps:**
  1. The row shows the last reading for this machine: on, off, or unknown, with how long ago it was
     read (`read 12s ago`). Reading status sends no key and opens no panel; before the first reading
     the row says that it has not been read yet. The switch's page and result also show a note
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
     confirmation. It reads the panel again, closes it with Escape, and reports the state read
     back.
  5. When the panel reads `On in another Grok window`, turning on presses no key and reports on
     with that note. When Grok's panel is not one it knows, when the pane asks about folder trust,
     when Grok is signed out, or when the pane is not idle and empty, it reports why in this
     project's words, presses no action key, and closes any panel or temporary pane it opened.
  6. Changes are serialised by one lock across processes. Another change already holding it makes
     this one refuse without sending a key. The console takes no press on a row it has not just
     read as unchanged; a bot button names the direction it offers.
- **Postconditions:** The row shows the state read from Grok's panel after the press, with its age;
  any panel this press opened is closed; any temporary Grok pane it opened is ended.
- **Side effects:** Turning on lets a phone signed in to the owner's Grok account ask to control
  this computer through Grok, and it stays on until removed in Grok's panel. Grok's panel says
  turning off removes this computer from its Remote Control and resets its pairing, returning it
  as a new computer; what that does to a phone already paired was not measured. The first
  temporary pane adds one folder entry to Grok's own workspace and trust lists; trust entries are
  not written by this service.
- **Refusals:**
  - The pane is not idle with an empty composer, or its program is not verified as Grok Build: no
    key is sent (DEC-177). A trust or sign-in screen is reported and answered by nothing.
  - The panel's title, switch row, footer or confirmation differs from the one that was read, or
    the expected action is not offered: no action key is pressed; a panel this press opened is
    closed. A panel whose shape changed says so and nothing is pressed; the screen-check recipe is
    not taught this panel.
  - A temporary pane asks whether to trust its folder: the refusal names the folder and says the
    pane was closed; the owner trusts it in Grok before pressing again. A temporary pane that could
    not start is reported without a key.
  - Two callers at once are serialised; a lock held past its wait refuses before any key.
    `F2` is never sent to Grok.
  - Pairing approval is not offered: `HostRemoteControlSpec.requests` is `None` and the control has
    no approve or refuse operation. Apparent device rows are never echoed with a code.
- **Invariants:**
  - Reading status sends no key and opens no panel; only a press reads the panel.
  - Only the row and action the panel was just read to show are pressed. No message or prompt is
    typed into any pane; only the measured `/remote` command and the panel's measured keys are
    sent to an idle, empty, verified Grok pane.
  - A panel or temporary pane opened for a press is closed on every exit path, including failure.
  - No pairing code or provider screen text is stored, logged or echoed; provider text is replaced
    by this project's words.
- **See also:** DEC-070, DEC-071, DEC-075, DEC-084, DEC-099, DEC-103, DEC-122, DEC-145, DEC-155,
  DEC-163, DEC-164, DEC-166, DEC-167, DEC-169, DEC-177, DEC-178, DEC-180, DEC-192, DEC-198,
  DEC-199, DEC-206; `docs/acceptance-grok-remote-control.md` and the earlier panel survey
  `docs/acceptance-2026-12-21-grok-remote.md`.
- **Last verified:** 2026-12-28 on branch `backlog-sweep`, by
  `tests/frontend_contract/test_grok_remote_control_row.py`,
  `tests/unit/adapters/agents/cursor/test_remote_control.py` and
  `tests/unit/adapters/tmux/test_grok_controls.py` with recorded fixtures.

## WF-GROK-002 — Approve a device that asks to pair

- **Entry:** none: approval is not built.
- **Preconditions:** a device signed in to the owner's Grok account asks to pair while Remote
  Control is on.
- **Steps:** none are offered. Grok's pairing screen, any code it shows, and the row and key that
  approve or refuse a device were not measured: no device asked during the ten-minute wait the
  owner authorised under OD-25. `HostRemoteControlSpec.requests` is `None`, the control exposes no
  `waiting`, `approve` or `refuse` operation, and neither surface draws a device row or button.
  BL-173 stays open for this approval alone.
- **Postconditions:** nothing is approved or refused from this product. The owner acts in Grok's
  own panel or on the device, if it asks.
- **Side effects:** none from this product.
- **Refusals:** no request is accepted because the screen and keys are unmeasured; a row that
  looks like a waiting device is not shown or acted on, and any code is stripped before it could
  leave the reader.
- **Invariants:** no pairing code is stored, logged or shown; this product sends no key to a
  pairing screen it has not measured; approval is added only after the screen and keys are
  measured.
- **See also:** DEC-071, DEC-163, DEC-192, DEC-198, DEC-206; BL-173.
- **Last verified:** 2026-12-28 on branch `backlog-sweep`, by
  `tests/unit/adapters/agents/cursor/test_remote_control.py` and the unfilled pairing verdict in
  `docs/acceptance-grok-remote-control.md`.
