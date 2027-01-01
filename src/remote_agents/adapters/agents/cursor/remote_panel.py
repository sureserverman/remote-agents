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

**Phones are read apart** (`parse_remote_devices`, measured on 2.0.31 in
`docs/acceptance-grok-pairing.md`). One that asks and one that is paired stand under the same
heading, told apart by the word after the name, and the one selected by its background. The code
under an asking phone is kept out of every `repr`.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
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

    `switch` is None on the remove confirmation, which is not a switch state.
    """

    switch: PanelSwitch | None
    selected: PanelRow
    enter: PanelAction
    remove_offered: bool = False


class DeviceState(StrEnum):
    ASKING = "asking"
    PAIRED = "paired"


@dataclass(frozen=True, slots=True)
class PanelDevice:
    """One phone under `Controlling this computer`, by the name it gave itself."""

    name: str
    state: DeviceState
    selected: bool
    code: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class DevicesPanel:
    """The phones of one whole panel. `answers_offered` says that the footer names Enter to
    approve and x to reject; `settled` is False while Grok reads the list or works on a press;
    `unread` says that a row stands there that this reader does not know."""

    devices: tuple[PanelDevice, ...]
    answers_offered: bool
    settled: bool
    unread: bool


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
_DEVICES_HEADING = "Controlling this computer"
_DEVICES_LOADING = ("Reading the devices…", "Reading the devices...")
#: The last state word counts: the name before it is the phone's own, and may hold either word.
_DEVICE = re.compile(r"^● (?:(?P<asking>.+) asking|(?P<paired>.+) paired(?: · .*)?)$")
_NO_DEVICE = ("No device is paired or asking to pair", "Pair from Grok Build on your phone")
_CODE = re.compile(r"^Code +(?P<code>\S.{0,31})$")
_ANSWERS = re.compile(r"\bEnter approve\b.*\bx reject\b")
_REMOVE_ROW = re.compile(r"^Are you sure\?\s{2,}Remove this computer$")


@dataclass(frozen=True, slots=True)
class _Frame:
    """The panel's own rows, each with its line on the screen and the character its left edge is
    there, and its footer."""

    rows: tuple[tuple[int, int, str], ...]
    footer: str


#: How far the right edge of a row with a wide character may stand from where Unicode's widths put
#: it: the terminal and the program do not agree on every emoji.
_EDGE_SLACK = 2


def _columns(line: str) -> tuple[list[int], bool]:
    """The terminal column of each character, and whether any of them is not one cell wide.

    tmux writes a wide character once. One joined to the character before it takes no cell."""
    columns: list[int] = []
    column, joined, uneven = 0, False, False
    for character in line:
        columns.append(column)
        if joined or unicodedata.combining(character):
            width = 0
        elif unicodedata.category(character) in {"Cf", "Mn", "Me"}:
            width = 0
        else:
            width = 2 if unicodedata.east_asian_width(character) in {"W", "F"} else 1
        joined = character == "\u200d"
        uneven |= width != 1
        column += width
    return columns, uneven


def _edges(line: str, left: int, right: int) -> tuple[int, int] | None:
    """Which characters of this row are the frame's two edges."""
    columns, uneven = _columns(line)
    slack = _EDGE_SLACK if uneven else 0
    first = next((at for at, column in enumerate(columns) if column == left), None)
    near = [
        (abs(columns[at] - right), at)
        for at, character in enumerate(line)
        if character in "│┘" and abs(columns[at] - right) <= slack
    ]
    if first is None or line[first] not in "│└" or not near:
        return None
    last = min(near)[1]
    return (first, last) if first < last else None


def _frame(screen: str) -> _Frame | None:
    """The whole panel frame this screen draws, or None."""
    lines = _ESCAPE.sub("", screen).split("\n")

    top_at = next((at for at, line in enumerate(lines) if _TOP.match(line)), None)
    if top_at is None:
        return None
    top = lines[top_at]
    left = len(top) - len(top.lstrip(" "))
    right = len(top.rstrip(" ")) - 1
    if top[left] != "┌" or top[right] != "┐" or right <= left + 1:
        return None

    rows: list[str] = []
    firsts: list[int] = []
    bottom_at: int | None = None
    for at in range(top_at + 1, len(lines)):
        line = lines[at]
        edges = _edges(line, left, right)
        if edges is None:
            return None
        first, last = edges
        if line[first] == "└" and line[last] == "┘":
            bottom_at = at
            break
        if line[first] != "│" or line[last] != "│":
            return None
        rows.append(line[first + 1 : last])
        firsts.append(first)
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
    content = tuple(
        (top_at + 1 + at, firsts[at], row.strip())
        for at, row in enumerate(rows[:start])
        if row.strip()
    )
    headings = {row.split(" ─", 1)[0] for _, _, row in content}
    if "This computer" not in headings or _DEVICES_HEADING not in headings:
        return None
    return _Frame(content, footer)


def parse_remote_panel(screen: str) -> RemotePanel | None:
    """The whole Remote Control panel this screen draws, or None for anything else."""
    frame = _frame(screen)
    if frame is None:
        return None
    footer = frame.footer
    actions = re.findall(r"\bEnter (turn on|pause|resume|remove)\b", footer)
    if len(actions) != 1:
        return None
    enter = _ACTION[actions[0]]

    content = [row for _, _, row in frame.rows]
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

    remove_offered = re.search(r"\bx remove\b", footer) is not None
    if enter is PanelAction.REMOVE:
        remove_offered = False
    return RemotePanel(switch, selected, enter, remove_offered)


def parse_remote_devices(screen: str) -> DevicesPanel | None:
    """The phones this screen's panel lists, or None where no whole panel is drawn."""
    frame = _frame(screen)
    if frame is None:
        return None
    rows = [row for _, _, row in frame.rows]
    settled = not any(
        row in _DEVICES_LOADING or re.match(r"^Remote Control\s{2,}Working", row) for row in rows
    )
    grounds = _backgrounds(screen)
    plain = _ESCAPE.sub("", screen).split("\n")
    devices: list[PanelDevice] = []
    start = next(at for at, row in enumerate(rows) if row.split(" ─", 1)[0] == _DEVICES_HEADING)
    unread = False
    for at in range(start + 1, len(rows)):
        found = _DEVICE.match(rows[at])
        if found is None:
            under_asking = bool(devices) and devices[-1].code is not None
            known = rows[at] in _NO_DEVICE or rows[at] in _DEVICES_LOADING
            unread |= not known and not (under_asking and _CODE.match(rows[at]))
            continue
        line, edge, _ = frame.rows[at]
        state = DeviceState.PAIRED if found["asking"] is None else DeviceState.ASKING
        code = _CODE.match(rows[at + 1]) if at + 1 < len(rows) else None
        devices.append(
            PanelDevice(
                found["asking"] or found["paired"],
                state,
                grounds[line][plain[line].index("●")] != grounds[line][edge],
                code["code"] if code is not None and state is DeviceState.ASKING else None,
            )
        )
    offered = _ANSWERS.search(frame.footer) is not None
    return DevicesPanel(tuple(devices), offered, settled, unread)


def _backgrounds(screen: str) -> list[list[str]]:
    """The background each character of a styled screen is drawn on, by line and character."""
    grounds: list[list[str]] = [[]]
    ground, at = "", 0
    for escape in [*_ESCAPE.finditer(screen), None]:
        end = len(screen) if escape is None else escape.start()
        for character in screen[at:end]:
            if character == "\n":
                grounds.append([])
            else:
                grounds[-1].append(ground)
        if escape is not None:
            at = escape.end()
            if escape[0].startswith("\x1b[") and escape[0].endswith("m"):
                ground = _ground_after(escape[0][2:-1], ground)
    return grounds


def _ground_after(style: str, ground: str) -> str:
    """The background once this SGR sequence is applied."""
    codes = re.split(r"[;:]", style)
    while codes:
        code = codes.pop(0)
        if code in {"", "0", "49"}:
            ground = ""
        elif code in {"38", "48"}:
            taken = 2 if codes[:1] == ["5"] else 4
            if code == "48":
                ground = ";".join(codes[:taken])
            del codes[:taken]
        elif re.fullmatch(r"4[0-7]|10[0-7]", code):
            ground = code
    return ground


#: The reader's name before the parser sweep learned it by its `parse_` prefix; kept as an alias.
remote_panel = parse_remote_panel
