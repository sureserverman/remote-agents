"""Grok's Remote Control for this computer, switched through the panel it draws in a pane.

Measured on Grok Build 2.0.25 (`docs/acceptance-grok-remote-control.md`,
`tests/fixtures/grok_migration/remote_*_120.txt`). Grok has no command-line switch for the
computer: its switch is a row in a panel opened by `/remote`, and the panel's footer says
what each key does. So:

- **`status()` sends no key.** A surface reads status on every redraw and once a minute; each
  call opens nothing and answers with the last reading made on this computer, by the service
  or the console (`remote_reading.py`), with its age, or that it has not been read yet.
- **A change reads before every key.** It opens the panel on an idle, empty, verified Grok
  pane; presses Enter only when the selected row is the switch and the footer names the
  action that turns it toward the wanted state; reads the panel again; and closes the panel.
  Turning off is `x` then Enter on the remove confirmation, as measured; Enter alone only
  pauses a connected computer.
- **Anything else is reported and left alone.** A trust or sign-in screen is answered by
  nothing; a panel this project does not recognise gets no action key at all, and its words
  are never echoed.
- **Unknown from the first key.** Before a key that can change the switch the shared reading is
  made unknown, and only a panel read back afterwards makes it known again. So an error, a cancel
  or a killed process leaves "unknown", never the reading from before the key. A refusal before
  such a key keeps the last reading.
- **One change at a time, across processes.** The bot and the console are two processes with
  one computer between them, so a change holds a lock file from its first read to its last.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.cursor.grok_screens import GROK_COMPOSER, GROK_TRUST_DIALOG
from remote_agents.adapters.agents.cursor.mode_steps import _draft, _screen_refusal
from remote_agents.adapters.agents.cursor.remote_panel import (
    PanelAction,
    PanelRow,
    PanelSwitch,
    RemotePanel,
    parse_remote_panel,
)
from remote_agents.adapters.agents.cursor.remote_reading import Reading, RemoteReading, Unreadable
from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    PairingCode,
    RemoteControlState,
)
from remote_agents.ports.host_remote_control import HostRemoteControlSpec, RemoteControlPane
from remote_agents.ports.provider_errors import ProviderUnavailable

#: How long to let the panel redraw after `/remote`, a key or a confirmation.
SETTLE_SECONDS = 0.5
#: How long a freshly opened panel may show a transient state while Grok fetches its state.
PANEL_LOAD_SECONDS = 20.0
#: How often the panel is read again while it is loading, connecting or working.
PANEL_POLL_SECONDS = 0.25
#: How long a screen that is neither the panel nor the composer may stand before it is reported.
PANEL_FRAME_GRACE_SECONDS = 1.5
#: How many looks closing a panel may take: a few keys, a tmux error or two, a panel drawn late.
_CLOSE_LOOKS = 12
#: How many of those may press Escape for a `/remote` never run: its menu, then the draft.
_DRAFT_ESCAPES = 2
#: What Grok draws inside the panel while it is still fetching or applying the switch.
_PANEL_TRANSITIONS = ("Loading", "Connecting", "Working", "Disconnecting")
#: How long a change waits for the other surface's change before giving up.
LOCK_WAIT_SECONDS = 30.0
_LOCK_POLL_SECONDS = 0.02
_COMMAND = "/remote"

_ESCAPE = re.compile(r"\x1b(?:\[[0-9;:?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_PANEL_TITLE = re.compile(r"^ *┌─ Remote Control ─.*─┐ *$", re.MULTILINE)

_SWITCH_WORDS = {
    PanelSwitch.OFF: "off",
    PanelSwitch.CONNECTED: "connected",
    PanelSwitch.PAUSED: "paused",
    PanelSwitch.OTHER_WINDOW: "in another Grok window",
}

_LOG = logging.getLogger(__name__)

_OTHER_WINDOW_NOTE = "Grok's Remote Control is on in another Grok window."
_TEMPORARY_PANE_NOTE = "A Grok pane was opened and closed for it."
_POST_PRESS_UNREADABLE = (
    "Grok's Remote Control panel could not be read after the press; the switch may have "
    "changed. Check Grok's panel."
)
_DID_NOT_OPEN = "Grok's Remote Control panel did not open; nothing was changed."
_NOT_READ_BACK = (
    "A change to Grok's Remote Control was started and not read back; the switch may have "
    "changed. A press reads it again."
)


#: What is done with the panel once it is open and read, and the switch it leaves.
PanelAct = Callable[[RemoteControlPane, SessionId, RemotePanel], Awaitable[HostRemoteControlStatus]]


class _Refused(Exception):
    """Another change held the lock, or a file this change needs could not be used."""


def _plain(screen: str | None) -> str:
    return "" if screen is None else _ESCAPE.sub("", screen)


def _unknown(reason: str) -> HostRemoteControlStatus:
    return HostRemoteControlStatus.observed(
        HostConnection.UNREACHABLE, server_name=None, reason=reason
    )


def _status_from_panel(panel: RemotePanel) -> HostRemoteControlStatus:
    if panel.switch is PanelSwitch.OFF:
        return HostRemoteControlStatus.observed(HostConnection.DISABLED, server_name=None)
    if panel.switch is PanelSwitch.OTHER_WINDOW:
        return HostRemoteControlStatus.observed(
            HostConnection.CONNECTED, server_name=None, note=_OTHER_WINDOW_NOTE
        )
    if panel.switch in {PanelSwitch.CONNECTED, PanelSwitch.PAUSED}:
        return HostRemoteControlStatus.observed(HostConnection.CONNECTED, server_name=None)
    return _unknown("Grok's Remote Control panel did not show a switch state.")


def _parse_seen_screen(screen: str | None) -> str:
    """Why this screen is not the panel this service knows, in this project's words only."""
    plain = _plain(screen)
    if GROK_TRUST_DIALOG.question in plain or GROK_TRUST_DIALOG.identifies_by in plain:
        return "Grok asked whether to trust this folder. Answer it in its pane."
    if any(re.search(dialog.marker, plain, re.MULTILINE) for dialog in GROK_COMPOSER.owner_dialogs):
        return "Grok is signed out. Sign in to Grok in a terminal."
    if _PANEL_TITLE.search(plain):
        return "Grok's Remote Control panel changed; nothing was pressed."
    if not plain.strip():
        return "Grok's pane could not be read."
    return "Grok showed a screen other than its Remote Control panel; nothing was pressed."


def _idle_for_remote(screen: str) -> bool:
    """An idle, empty Grok composer, with no dialog or panel over it."""
    return parse_remote_panel(screen) is None and _screen_refusal(screen) is None


def _remote_menu_ready(screen: str) -> bool:
    """The command menu opened for `/remote`, with that one entry ready to run."""
    found = re.search(GROK_COMPOSER.command_menu, _plain(screen), re.MULTILINE)
    return found is not None and found.group("first") == _COMMAND


def _own_command_visible(screen: str) -> bool:
    """The composer holds exactly the `/remote` this change typed, with nothing over it.

    The same word in the conversation, in a longer draft or under a card is not ours to clear.
    """
    plain = _plain(screen)
    covered = (*GROK_COMPOSER.dialogs, *GROK_COMPOSER.busy)
    return _draft(plain) == _COMMAND and not any(
        re.search(mark, plain, re.MULTILINE) for mark in covered
    )


def _panel_frame_open(screen: str) -> bool:
    """A Remote Control panel frame this change opened, even if its body changed."""
    return _PANEL_TITLE.search(_plain(screen)) is not None


def _same_switch(original: RemotePanel) -> Callable[[str], bool]:
    """The exact switch row and footer action the panel was read to show."""

    def accepted(screen: str) -> bool:
        now = parse_remote_panel(screen)
        return (
            now is not None
            and now.switch is original.switch
            and now.selected is original.selected
            and now.enter is original.enter
            and now.remove_offered is original.remove_offered
        )

    return accepted


def _remove_confirmation(screen: str) -> bool:
    now = parse_remote_panel(screen)
    return (
        now is not None
        and now.switch is None
        and now.selected is PanelRow.REMOVE_CONFIRMATION
        and now.enter is PanelAction.REMOVE
    )


@asynccontextmanager
async def _turn(path: Path | None, patience: float) -> AsyncIterator[None]:
    """One change at a time: this process's lock when there is no file, and a flock too."""
    if path is None:
        yield
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # O_NOFOLLOW: a link planted at the lock's name is refused, not followed.
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        handle = os.fdopen(descriptor, "a+")
    except OSError as error:
        raise _Refused("The lock file could not be opened. Nothing was changed.") from error
    loop = asyncio.get_running_loop()
    deadline = loop.time() + patience
    try:
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if loop.time() >= deadline:
                    raise _Refused(
                        "Another change is still running. Nothing was changed."
                    ) from None
                await asyncio.sleep(_LOCK_POLL_SECONDS)
        yield
    finally:
        handle.close()


class GrokRemoteControl:
    """Read and switch Grok's Remote Control for this computer through its own panel."""

    def __init__(
        self,
        pane: RemoteControlPane | None = None,
        *,
        lock: Path | None = None,
        lock_wait: float = LOCK_WAIT_SECONDS,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._pane = pane
        self._lock = lock
        self._lock_wait = lock_wait
        self._clock = clock
        self._sleep = sleep
        self._local_turn = asyncio.Lock()
        self._shared: RemoteReading | None = None
        #: The reading of a control no composition gave a file to share it in.
        self._last: Reading | None = None
        #: Whether the change now running sent, or may have sent, a key that changes the switch.
        self._acted = False
        #: Whether `/remote` may stand unsent in the composer.
        self._drafted = False
        #: Whether `/remote` ran and its panel has not been seen yet. Nothing is typed then: a
        #: panel drawn late would take the letters as its own keys.
        self._opening = False

    def bind_pane(
        self, pane: RemoteControlPane, *, lock: Path | None = None, reading: Path | None = None
    ) -> None:
        """Bind the pane adapter, lock and shared reading the composition root builds once its
        runtime exists."""
        self._pane = pane
        if lock is not None:
            self._lock = lock
        if reading is not None:
            self._shared = RemoteReading(reading)

    async def status(self) -> HostRemoteControlStatus:
        """The last reading made on this computer, with its age; no key is sent."""
        last = self._last if self._shared is None else self._shared.read()
        if last is None:
            return _unknown("Not read yet.")
        if isinstance(last, Unreadable):
            return _unknown(
                "The last reading of Grok's Remote Control could not be read. "
                "A press reads it again."
            )
        return replace(last.status, age_seconds=max(0.0, self._clock() - last.at))

    async def set_state(self, desired: RemoteControlState) -> HostRemoteControlStatus:
        if desired not in {RemoteControlState.ACTIVE, RemoteControlState.INACTIVE}:
            raise ValueError(f"{desired!r} is not a direction to set")
        return await self.through_panel(partial(self._apply, desired))

    async def through_panel(self, act: PanelAct) -> HostRemoteControlStatus:
        """Open the panel on an idle pane, hand it to `act` once it is read, and close it. One
        caller at a time, across processes. A status with a reason is why `act` did not finish."""
        try:
            async with self._local_turn:
                async with _turn(self._lock, self._lock_wait):
                    return await self._settled(act)
        except _Refused as refused:
            # Not kept: the reading is the other change's to write while it holds the lock.
            return _unknown(str(refused))

    async def end_leftover(self) -> bool:
        """End a temporary pane that a killed process left, once no change runs. True if one was.

        A press in the console shows the same pane, so this waits for the change lock, and where
        it stays held the pane is left to the press that closes it."""
        pane = self._pane
        if pane is None or not pane.has_leftover():
            return False
        try:
            async with self._local_turn:
                async with _turn(self._lock, self._lock_wait):
                    return pane.has_leftover() and await pane.end_leftover()
        except _Refused:
            return False

    async def pair(self) -> PairingCode:
        raise ProviderUnavailable("Grok's Remote Control has no pairing code")

    async def _settled(self, act: PanelAct) -> HostRemoteControlStatus:
        """One change, and the reading it leaves; a refusal before any key leaves the last one."""
        self._acted = self._drafted = self._opening = False
        try:
            status = await self._change(act)
        except _Refused:
            raise
        except Exception:
            _LOG.exception("a change of Grok's Remote Control stopped")
            if not self._acted:
                return _unknown("Grok's pane could not be read or driven; nothing was changed.")
            status = _unknown(_POST_PRESS_UNREADABLE)
        if status.reason is not None and not self._acted:
            return status
        self._keep(Reading(status, self._clock()))
        return replace(status, age_seconds=0.0)

    def _keep(self, reading: Reading) -> bool:
        if self._shared is None:
            self._last = reading
            return True
        return self._shared.write(reading)

    async def _press_action(
        self,
        pane: RemoteControlPane,
        session: SessionId,
        key: str,
        allowed: Callable[[str], bool],
        shown: RemotePanel,
    ) -> bool:
        """Press a key that can change the switch, the reading made unknown before it is sent.

        False only when no key was sent, and then the reading is `shown`'s again. One that may
        have been sent raises.
        """
        read = Reading(_status_from_panel(shown), self._clock())
        if not self._keep(Reading(_unknown(_NOT_READ_BACK), self._clock())):
            raise _Refused("The reading could not be written down first. Nothing was changed.")
        accepted = False

        def judged(screen: str) -> bool:
            nonlocal accepted
            if not allowed(screen):
                return False
            accepted = self._acted = True
            return True

        try:
            pressed = await pane.press_when(session, key, judged)
        finally:
            if not self._acted:
                self._keep(read)
        if accepted and not pressed:
            raise RuntimeError(f"the pane may not have taken {key}")
        return pressed

    async def _change(self, act: PanelAct) -> HostRemoteControlStatus:
        pane = self._pane
        if pane is None:
            return _unknown("Grok's Remote Control is not wired on this host.")
        session = await pane.idle_session()
        if session is not None:
            return await self._change_in(pane, session, act, temporary=False)
        async with pane.temporary_session() as opened:
            if opened is None:
                return _unknown(
                    "No idle Grok session is open and a temporary Grok pane could not be started."
                )
            status = await self._change_in(pane, opened, act, temporary=True)
            if status.reason is not None:
                return status
            note = _TEMPORARY_PANE_NOTE
            if status.note is not None:
                note = f"{status.note} {note}"
            return replace(status, note=note)

    async def _change_in(
        self,
        pane: RemoteControlPane,
        session: SessionId,
        act: PanelAct,
        *,
        temporary: bool,
    ) -> HostRemoteControlStatus:
        if not await pane.pane_idle(session):
            screen = await pane.screen(session)
            panel = parse_remote_panel(screen) if screen is not None else None
            if panel is not None:
                return _unknown("Grok's Remote Control panel is already open; nothing was changed.")
            seen = _parse_seen_screen(screen)
            if "trust this folder" in seen:
                folder = pane.temporary_folder() if temporary else None
                where = f" ({folder})" if folder else ""
                return _unknown(
                    f"Grok asked whether to trust the folder of its temporary pane{where}; "
                    "the pane was closed. Trust that folder in Grok, then press again."
                )
            if "signed out" in seen or "panel changed" in seen:
                return _unknown(seen)
            return _unknown("Grok's pane is not idle with an empty composer.")
        try:
            if not await self._open(pane, session):
                screen = await pane.screen(session)
                screen = await self._clear_own_command(pane, session, screen)
                seen = _parse_seen_screen(screen)
                if any(
                    word in seen for word in ("trust this folder", "signed out", "panel changed")
                ):
                    return _unknown(seen)
                return _unknown(_DID_NOT_OPEN)
            await self._sleep(SETTLE_SECONDS)
            screen, panel = await self._read_panel(pane, session)
            if panel is None:
                return _unknown(_DID_NOT_OPEN if self._opening else _parse_seen_screen(screen))
            if panel.switch is not None:
                self._keep(Reading(_status_from_panel(panel), self._clock()))
            return await act(pane, session, panel)
        finally:
            await self._close(pane, session)

    async def _open(self, pane: RemoteControlPane, session: SessionId) -> bool:
        self._drafted = self._opening = True
        opened = await pane.open_command_menu(
            session, _COMMAND, _idle_for_remote, _remote_menu_ready
        )
        if opened:
            self._drafted = False
        else:
            self._opening = False
        return opened

    async def _apply(
        self,
        desired: RemoteControlState,
        pane: RemoteControlPane,
        session: SessionId,
        panel: RemotePanel,
    ) -> HostRemoteControlStatus:
        if desired is RemoteControlState.ACTIVE:
            return await self._turn_on(pane, session, panel)
        return await self._turn_off(pane, session, panel)

    async def _turn_on(
        self, pane: RemoteControlPane, session: SessionId, panel: RemotePanel
    ) -> HostRemoteControlStatus:
        if panel.selected is not PanelRow.REMOTE_CONTROL:
            return _unknown("Grok's panel was not on its Remote Control row.")
        if panel.switch is PanelSwitch.CONNECTED:
            return _status_from_panel(panel)
        if (panel.switch, panel.enter) in {
            (PanelSwitch.OFF, PanelAction.TURN_ON),
            (PanelSwitch.PAUSED, PanelAction.RESUME),
        }:
            return await self._press_enter_for(pane, session, panel, PanelSwitch.CONNECTED)
        if panel.switch is PanelSwitch.OTHER_WINDOW:
            return _status_from_panel(panel)
        return _unknown("Grok's panel did not offer the action that turns Remote Control on.")

    async def _turn_off(
        self, pane: RemoteControlPane, session: SessionId, panel: RemotePanel
    ) -> HostRemoteControlStatus:
        if panel.selected is not PanelRow.REMOTE_CONTROL:
            return _unknown("Grok's panel was not on its Remote Control row.")
        if panel.switch is PanelSwitch.OFF:
            return _status_from_panel(panel)
        if not panel.remove_offered:
            return _unknown(
                "Grok's panel did not offer removing this computer; nothing was changed."
            )
        if not await self._press_action(pane, session, "x", _same_switch(panel), panel):
            return _unknown("Grok's panel changed before x could be pressed; nothing was changed.")
        await self._sleep(SETTLE_SECONDS)
        screen, confirmation = await self._read_panel(pane, session)
        if confirmation is None:
            return _unknown(_POST_PRESS_UNREADABLE)
        if not _remove_confirmation_screen(confirmation):
            return _unknown(
                "Grok's panel did not ask to remove this computer; nothing else was pressed."
            )
        if not await self._press_action(pane, session, "Enter", _remove_confirmation, confirmation):
            return _unknown("Grok's confirmation changed before Enter; nothing was changed.")
        await self._sleep(SETTLE_SECONDS)
        screen, after = await self._after_enter_until(pane, session)
        if after is None:
            return _unknown(_POST_PRESS_UNREADABLE)
        if after.switch is PanelSwitch.OFF:
            return _status_from_panel(after)
        return _unknown(f"Grok's panel showed {_switch_word(after.switch)} after remove.")

    async def _press_enter_for(
        self,
        pane: RemoteControlPane,
        session: SessionId,
        panel: RemotePanel,
        expected: PanelSwitch,
    ) -> HostRemoteControlStatus:
        if not await self._press_action(pane, session, "Enter", _same_switch(panel), panel):
            return _unknown(
                "Grok's panel changed before Enter could be pressed; nothing was changed."
            )
        await self._sleep(SETTLE_SECONDS)
        screen, after = await self._after_enter_until(pane, session)
        if after is None:
            return _unknown(_POST_PRESS_UNREADABLE)
        if after.switch is expected and after.selected is PanelRow.REMOTE_CONTROL:
            return _status_from_panel(after)
        return _unknown(f"Grok's panel showed {_switch_word(after.switch)} after the press.")

    async def _after_enter_until(
        self, pane: RemoteControlPane, session: SessionId
    ) -> tuple[str | None, RemotePanel | None]:
        """The panel after an action, reopening it if Grok closed it to show a toast.

        Reopened only over a panel that was seen and has closed: one still being drawn is waited
        for. Every pass meets the deadline.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PANEL_LOAD_SECONDS
        while True:
            screen = await pane.screen(session)
            if screen is not None:
                panel = parse_remote_panel(screen)
                if panel is not None:
                    self._opening = False
                    return screen, panel
                if _panel_frame_open(screen):
                    self._opening = False
                    plain = _plain(screen)
                    if not any(word in plain for word in _PANEL_TRANSITIONS):
                        return screen, None
                elif not self._opening and not _idle_for_remote(screen):
                    return screen, None
            if loop.time() >= deadline:
                return screen, None
            if screen is None or self._opening or _panel_frame_open(screen):
                await self._sleep(PANEL_POLL_SECONDS)
                continue
            if not await self._open(pane, session):
                screen = await pane.screen(session)
                return await self._clear_own_command(pane, session, screen), None
            await self._sleep(SETTLE_SECONDS)

    async def _clear_own_command(
        self, pane: RemoteControlPane, session: SessionId, screen: str | None
    ) -> str | None:
        """Clear a `/remote` draft this control typed when the menu did not appear."""
        if screen is None or not _own_command_visible(screen):
            return screen
        if await pane.press_when(session, "Escape", _own_command_visible):
            await self._sleep(SETTLE_SECONDS)
            return await pane.screen(session)
        return screen

    async def _read_panel(
        self, pane: RemoteControlPane, session: SessionId
    ) -> tuple[str | None, RemotePanel | None]:
        """The whole panel, waiting while Grok draws a transient state in its frame."""
        loop = asyncio.get_running_loop()
        opened = loop.time()
        deadline = opened + PANEL_LOAD_SECONDS
        while True:
            screen = await pane.screen(session)
            if screen is not None:
                panel = parse_remote_panel(screen)
                if panel is not None:
                    self._opening = False
                    return screen, panel
                framed = _panel_frame_open(screen)
                if framed:
                    self._opening = False
                plain = _plain(screen)
                if any(word in plain for word in _PANEL_TRANSITIONS):
                    pass
                elif framed:
                    return screen, None
                elif self._opening and (_idle_for_remote(screen) or _remote_menu_ready(screen)):
                    pass  # The panel is still to be drawn.
                else:
                    seen = _parse_seen_screen(screen)
                    if (
                        "trust this folder" in seen
                        or "signed out" in seen
                        or loop.time() >= opened + PANEL_FRAME_GRACE_SECONDS
                    ):
                        self._opening = False
                        return screen, None
            if loop.time() >= deadline:
                return screen, None
            await self._sleep(PANEL_POLL_SECONDS)

    async def _close(self, pane: RemoteControlPane, session: SessionId) -> None:
        """Close what this change opened: a panel, its confirmation, or a `/remote` never run.

        Other screens get no key. A tmux error is looked past, and never replaces the answer.
        """
        escapes = 0
        for _ in range(_CLOSE_LOOKS):
            waited = PANEL_POLL_SECONDS
            try:
                screen = await pane.screen(session)
                if screen is not None:
                    if _panel_frame_open(screen):
                        ours = _panel_frame_open
                    elif self._drafted and _own_command_visible(screen):
                        if escapes == _DRAFT_ESCAPES:
                            return
                        ours = _own_command_visible
                    elif self._opening:
                        ours = None
                    else:
                        return
                    if ours is not None:
                        self._opening = False
                        pressed = await pane.press_when(session, "Escape", ours)
                        escapes += pressed and ours is _own_command_visible
                        waited = SETTLE_SECONDS
            except Exception:
                _LOG.warning("Grok's Remote Control panel could not be closed yet", exc_info=True)
            await self._sleep(waited)


def _remove_confirmation_screen(panel: RemotePanel) -> bool:
    return (
        panel.switch is None
        and panel.selected is PanelRow.REMOVE_CONFIRMATION
        and panel.enter is PanelAction.REMOVE
    )


def _switch_word(switch: PanelSwitch | None) -> str:
    if switch is None:
        return "a confirmation screen"
    return _SWITCH_WORDS[switch]


def host_remote_control() -> HostRemoteControlSpec:
    """Grok's switch for this computer, in the words both surfaces draw (DEC-167).

    The switch opens its panel in an idle Grok session, or in a short-lived one the composition
    opens and closes. A phone that asks to pair is answered in the same panel.
    """
    from remote_agents.adapters.agents.cursor.remote_pairing import GrokPairingRequests

    control = GrokRemoteControl()
    return HostRemoteControlSpec(
        control=control,
        requests=GrokPairingRequests(control),
        requests_title="Phones asking Grok to pair",
        requests_row="Grok · phones asking",
        requests_need=(
            "A phone can ask only while Grok is open on this computer, so open a Grok session "
            "first."
        ),
        title="Grok Remote Control",
        row="Grok · this computer",
        summary="Grok's Remote Control is switched in its own panel for this whole computer.",
        cautions=MappingProxyType(
            {
                RemoteControlState.ACTIVE: (
                    "Turning it on lets a phone signed in to your Grok account ask to control "
                    "this computer while Grok is open here. You approve each phone. It stays on "
                    "until you turn it off."
                ),
                RemoteControlState.INACTIVE: (
                    "Grok's panel says turning it off removes this computer from its Remote "
                    "Control and resets its pairing. A phone that is paired now has to ask again."
                ),
            }
        ),
        explanations=MappingProxyType(
            {
                HostConnection.CONNECTED: (
                    "Grok's Remote Control is on for this computer. A phone reaches it only while "
                    "Grok is open here. The reading comes from Grok's own panel."
                ),
                HostConnection.DISABLED: "Grok's Remote Control is off for this computer.",
                HostConnection.UNREACHABLE: (
                    "Grok's Remote Control could not be read; pressing opens its panel to check."
                ),
            }
        ),
    )
