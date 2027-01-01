"""A Grok pane whose `/remote` panel lists phones, drawn from the screens recorded on 2027-01-01.

It moves, approves and rejects as the recorded panel did (`docs/acceptance-grok-pairing.md`): the
phone rows follow Remote Control, Computer name and Target, the selected row has a background of
its own, and the footer says what Enter and x do on that row. A key pressed on another row does
what it does there, so a test can see a press that went astray.
"""

from __future__ import annotations

import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from remote_agents.domain.models import SessionId

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration"
RECORDED_NAME = "example phone one"
RECORDED_CODE = "####-####"


def recorded(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


IDLE = recorded("signed_in_idle_100.txt")
MENU = recorded("remote_menu_120.txt")
ASKING = recorded("remote_phone_asking_120.ansi")
SELECTED = recorded("remote_phone_asking_selected_120.ansi")
WORKING = recorded("remote_phone_working_120.ansi")
REFUSED = recorded("remote_phone_refused_120.ansi")

_FIRST_ROWS = 3
_FOOTERS = (
    "↑↓ move  |  Enter pause  |  x remove  |  r refresh  |  Esc close",
    "↑↓ move  |  Enter rename  |  r refresh  |  Esc close",
    "↑↓ move  |  r refresh  |  Esc close",
)
_ASKING_FOOTER = "↑↓ move  |  Enter approve  |  x reject  |  r refresh  |  Esc close"
_PAIRED_FOOTER = "↑↓ move  |  x remove  |  r refresh  |  Esc close"
_INSIDE = 70
_SGR = re.compile(r"\x1b\[[0-9;:]*[A-Za-z]")


@dataclass
class Phone:
    name: str
    code: str
    paired: bool = False


def _row(text: str, chosen: bool) -> str:
    edge, ground = "\x1b[38;5;244m│\x1b[38;5;254m", "\x1b[48;5;233m"
    room = _INSIDE - 3 - len(text) - 3
    assert room >= 0, text
    return (
        f"{' ' * 24}{ground}{edge}   {'\x1b[48;5;235m' if chosen else ''}{text}{' ' * room}"
        f"{ground}   {edge}\x1b[39m"
    )


def draw(phones: list[Phone], selected: int = 0, switch: str = "Connected") -> str:
    """The recorded frame with these rows and this one selected."""
    lines = REFUSED.split("\n")
    heading = next(at for at, line in enumerate(lines) if "Controlling this computer" in line)
    first = next(at for at, line in enumerate(lines) if "Remote Control    " in line)
    lines[first] = _row(f"Remote Control    {switch}", selected == 0)
    lines[first + 1] = _row("Computer name     a-computer", selected == 1)
    lines[first + 2] = _row("Target            xxxxxxxx", selected == 2)
    rows = []
    for at, phone in enumerate(phones, _FIRST_ROWS):
        state = "paired · last used 0d ago" if phone.paired else "asking"
        rows.append(_row(f"● {phone.name} {state}", selected == at))
        if not phone.paired:
            rows.append(_row(f"  Code {phone.code}", selected == at))
    if rows:
        end = heading + 1
        lines[end : end + max(2, len(rows))] = rows + [_row("", False)] * (2 - len(rows))
    footer = next(at for at, line in enumerate(lines) if "↑↓ move" in _SGR.sub("", line))
    if switch == "Working…":
        said = "↑↓ move  |  Esc close"
    elif selected < _FIRST_ROWS:
        said = _FOOTERS[selected]
    else:
        said = _PAIRED_FOOTER if phones[selected - _FIRST_ROWS].paired else _ASKING_FOOTER
    lines[footer] = f"{' ' * 24}│ {said.ljust(_INSIDE - 2)} │"
    return "\n".join(lines)


class PhonePane:
    """One idle Grok pane with Remote Control on, and the phones it lists."""

    def __init__(self, *phones: Phone, working: int = 2) -> None:
        self.phones = list(phones)
        self.selected = 0
        self.opened = False
        self.working = working
        self._left = 0
        self.keys: list[str] = []
        self.astray: list[str] = []
        self.session = SessionId.new()
        #: Called before each key is judged: what may change between a look and the press.
        self.before_key = lambda _pane, _key: None

    def shown(self) -> str:
        if not self.opened:
            return IDLE
        return draw(self.phones, self.selected, "Working…" if self._left else "Connected")

    async def idle_session(self) -> SessionId | None:
        return self.session

    @asynccontextmanager
    async def temporary_session(self):
        yield None

    def temporary_folder(self) -> str | None:
        return None

    def has_leftover(self) -> bool:
        return False

    async def end_leftover(self) -> bool:
        return False

    async def screen(self, _session: SessionId) -> str | None:
        shown = self.shown()
        if self._left:
            self._left -= 1
        return shown

    async def pane_idle(self, _session: SessionId) -> bool:
        return not self.opened

    async def open_command_menu(self, _session, command, allowed, between) -> bool:
        if not allowed(self.shown()) or not between(MENU):
            return False
        self.keys += [command, "Enter"]
        self.opened, self.selected = True, 0
        return True

    async def press_when(self, _session, key, allowed) -> bool:
        self.before_key(self, key)
        if not allowed(self.shown()):
            return False
        self.keys.append(key)
        phone = self.selected - _FIRST_ROWS
        if key == "Escape":
            self.opened = False
        elif key == "Down":
            self.selected = min(self.selected + 1, _FIRST_ROWS + len(self.phones) - 1)
        elif phone < 0 or self.phones[phone].paired:
            self.astray.append(key)
        elif key == "Enter":
            self.phones[phone].paired, self._left = True, self.working
        elif key == "x":
            del self.phones[phone]
            self.selected = 1
        return True
