"""Grok Build's Remote Control panel, read as a pure value.

Measured on 2.0.25 at 120 columns (`docs/acceptance-grok-remote-control.md`,
`tests/fixtures/grok_migration/remote_*_120.txt`). The panel is drawn over the composer, so
this reader reads only the frame the panel itself draws: its `Remote Control` title and
border, the rows inside it, and the footer the composer's top rule carries.

**A panel is returned only whole.** The title, both vertical edges, both section headings,
the footer with its escape key and the bottom border must all be present. A frame cut off
halfway reads as nothing rather than as Off: the wrong direction here would tell a surface
this machine is off when the panel merely left the screen.

**The selected row is what the footer's Enter names.** Grok draws no textual cursor in the
measured frames; the footer does say what Enter will do, and the row that action belongs to
is the one selected. A confirmation to remove the computer is its own row, not the switch.

**A waiting device is a row, never a code.** The pairing screen was not measured (no device
asked). Any unrecognised row under `Controlling this computer` is kept as a device row with
digit runs removed, so even a screen this project has not seen cannot carry a pairing code
through the reader.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class PanelSwitch(StrEnum):
    """The Remote Control row's value."""

    OFF = "off"
    CONNECTED = "connected"
    PAUSED = "paused"
    OTHER_WINDOW = "other_window"


class PanelRow(StrEnum):
    """The row the footer's Enter action belongs to."""

    REMOTE_CONTROL = "remote_control"
    REMOVE_CONFIRMATION = "remove_confirmation"


class PanelAction(StrEnum):
    """What the footer says Enter does."""

    TURN_ON = "turn_on"
    PAUSE = "pause"
    RESUME = "resume"
    REMOVE = "remove"


@dataclass(frozen=True, slots=True)
class RemotePanel:
    """One whole measured panel.

    `switch` is None on the remove confirmation, which is not a switch state. `waiting` holds
    device rows only, with any code removed before it can leave this module.
    """

    switch: PanelSwitch | None
    selected: PanelRow
    enter: PanelAction
    waiting: tuple[str, ...] = ()
    remove_offered: bool = False


_ESCAPE = re.compile(r"\x1b(?:\[[0-9;:?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_TOP = re.compile(r"^(?P<indent> *)┌─ Remote Control ─.*─┐ *$")
_SWITCH = {
    "Off": PanelSwitch.OFF,
    "Connected": PanelSwitch.CONNECTED,
    "Paused": PanelSwitch.PAUSED,
    "On in another Grok window": PanelSwitch.OTHER_WINDOW,
}
_ACTION = {
    "turn on": PanelAction.TURN_ON,
    "pause": PanelAction.PAUSE,
    "resume": PanelAction.RESUME,
    "remove": PanelAction.REMOVE,
}
_ACTION_FOR_SWITCH = {
    PanelSwitch.OFF: PanelAction.TURN_ON,
    PanelSwitch.CONNECTED: PanelAction.PAUSE,
    PanelSwitch.PAUSED: PanelAction.RESUME,
    PanelSwitch.OTHER_WINDOW: PanelAction.PAUSE,
}
_PLACEHOLDERS = {
    "No device is paired or asking to pair",
    "Pair from Grok Build on your phone",
    "Reading the devices…",
    "Reading the devices...",
}
_REMOVE_ROW = re.compile(r"^Are you sure\?\s{2,}Remove this computer$")


def _safe_device_row(row: str) -> str:
    """Keep a waiting device's name while dropping anything that could be a pairing code."""
    kept: list[str] = []
    for word in row.split():
        if len(word) >= 2 and any(character.isdigit() for character in word):
            continue
        if len(word) >= 4 and re.search(r"[-_/:]", word):
            continue
        kept.append(word)
    return " ".join(kept)


def parse_remote_panel(screen: str) -> RemotePanel | None:
    """The whole Remote Control panel this screen draws, or None for anything else."""
    lines = _ESCAPE.sub("", screen).splitlines()

    top_at = next((at for at, line in enumerate(lines) if _TOP.match(line)), None)
    if top_at is None:
        return None
    top = lines[top_at]
    left = len(top) - len(top.lstrip(" "))
    right = len(top.rstrip(" ")) - 1
    if top[left] != "┌" or top[right] != "┐" or right <= left + 1:
        return None

    rows: list[str] = []
    bottom_at: int | None = None
    for at in range(top_at + 1, len(lines)):
        line = lines[at]
        if len(line) <= right:
            return None
        if line[left] == "└" and line[right] == "┘":
            bottom_at = at
            break
        if line[left] != "│" or line[right] != "│":
            return None
        rows.append(line[left + 1 : right])
    if bottom_at is None:
        return None

    # The footer is the block of non-empty rows directly above the bottom border.
    end = len(rows)
    while end > 0 and not rows[end - 1].strip():
        end -= 1
    if end == 0:
        return None
    start = end
    while start > 0 and rows[start - 1].strip():
        start -= 1
    footer = " ".join(" ".join(rows[start:end]).split())
    if not re.search(r"\bEsc (?:close|cancel)$", footer):
        return None
    actions = re.findall(r"\bEnter (turn on|pause|resume|remove)\b", footer)
    if len(actions) != 1:
        return None
    enter = _ACTION[actions[0]]

    content = [row.strip() for row in rows[:start]]
    content = [row for row in content if row]
    headings = {row.split(" ─", 1)[0] for row in content}
    if "This computer" not in headings or "Controlling this computer" not in headings:
        return None
    if not any(row.startswith("Computer name ") for row in content):
        return None

    switches = []
    for row in content:
        found = re.match(r"^Remote Control\s{2,}(.+)$", row)
        if found is not None:
            switches.append(found.group(1).strip())
    confirming = any(_REMOVE_ROW.match(row) for row in content)

    if confirming:
        if switches or enter is not PanelAction.REMOVE:
            return None
        switch: PanelSwitch | None = None
        selected = PanelRow.REMOVE_CONFIRMATION
    else:
        if len(switches) != 1 or enter is PanelAction.REMOVE:
            return None
        switch = _SWITCH.get(switches[0])
        if switch is None or _ACTION_FOR_SWITCH[switch] is not enter:
            return None
        selected = PanelRow.REMOTE_CONTROL

    waiting: list[str] = []
    after = False
    for row in content:
        if row.split(" ─", 1)[0] == "Controlling this computer":
            after = True
            continue
        if not after or row in _PLACEHOLDERS:
            continue
        device = _safe_device_row(row)
        if device:
            waiting.append(device)

    remove_offered = re.search(r"\bx remove\b", footer) is not None
    if enter is PanelAction.REMOVE:
        remove_offered = False
    return RemotePanel(switch, selected, enter, tuple(waiting), remove_offered)


#: The reader's name before the parser sweep learned it by its `parse_` prefix; kept as an alias.
remote_panel = parse_remote_panel
