"""A Grok pane that draws the recorded `/remote` panel, for the tests that need two processes.

The pane moves only on a guarded key, as the real one does. Run as a program it makes one change
through a real `GrokRemoteControl` on a lock and a reading file its caller names, so a test can
read what another process left behind:

    python grok_panel_pane.py LOCK READING on|off [killed]

With `killed` the process ends as the switch takes the key, before anything is read back.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import RemoteControlState

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration"


def _capture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


IDLE = _capture("signed_in_idle_100.txt")
MENU = _capture("remote_menu_120.txt")
OFF = _capture("remote_off_120.txt")
CONNECTED = _capture("remote_connected_120.txt")
REMOVE_CONFIRM = _capture("remote_remove_confirm_120.txt")


class PanelPane:
    """One idle Grok pane over a switch that is on or off."""

    def __init__(self, *, on: bool = False) -> None:
        self.on = on
        self.shown = IDLE
        self.keys: list[str] = []
        self.session = SessionId.new()

    async def idle_session(self) -> SessionId | None:
        return self.session

    @asynccontextmanager
    async def temporary_session(self):
        yield None

    def temporary_folder(self) -> str | None:
        return None

    async def screen(self, _session: SessionId) -> str | None:
        return self.shown

    async def pane_idle(self, _session: SessionId) -> bool:
        return self.shown == IDLE

    async def open_command_menu(
        self,
        _session: SessionId,
        command: str,
        allowed: Callable[[str], bool],
        between: Callable[[str], bool],
    ) -> bool:
        if not allowed(self.shown) or not between(MENU):
            return False
        self.keys += [command, "Enter"]
        self.shown = self._panel()
        return True

    async def press_when(
        self, _session: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool:
        if not allowed(self.shown):
            return False
        self.keys.append(key)
        if key == "x":
            self.shown = REMOVE_CONFIRM
        elif key == "Escape":
            self.shown = self._panel() if self.shown == REMOVE_CONFIRM else IDLE
        elif key == "Enter":
            self.on = self.shown != REMOVE_CONFIRM
            self.shown = self._panel()
        return True

    def _panel(self) -> str:
        return CONNECTED if self.on else OFF


class KilledPane(PanelPane):
    async def press_when(self, session, key, allowed) -> bool:
        was = self.on
        pressed = await super().press_when(session, key, allowed)
        if self.on is not was:
            os.kill(os.getpid(), signal.SIGKILL)
        return pressed


async def no_wait(_seconds: float) -> None:
    return None


async def _change(lock: Path, reading: Path, direction: str, *killed: str) -> None:
    turn_on = direction == "on"
    pane = KilledPane if killed else PanelPane
    control = GrokRemoteControl(sleep=no_wait)
    control.bind_pane(pane(on=not turn_on), lock=lock, reading=reading)
    status = await control.set_state(
        RemoteControlState.ACTIVE if turn_on else RemoteControlState.INACTIVE
    )
    print(status.connection.value)


if __name__ == "__main__":
    asyncio.run(_change(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]))
