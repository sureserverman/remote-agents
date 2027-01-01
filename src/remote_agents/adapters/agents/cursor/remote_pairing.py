"""Answering a phone that asks to pair with this computer, through Grok's own panel (BL-173).

Measured on Grok Build 2.0.31 (`docs/acceptance-grok-pairing.md`). A phone that asks is a row of
the `/remote` panel with a code under it. On that row Enter approves and x rejects, both at once.
On other rows the same keys pause the switch, rename the computer or remove it. So:

- **Only the phone that was shown.** An answer names one look. The panel is opened again and must
  show one phone that asks with that name and that code.
- **The panel is read before every key.** Down goes only onto a panel that still shows that phone,
  and the answer only while its row is selected and the footer offers approve and reject.
- **Told as done only when read back.** A key that was sent, and whose effect was not seen, is told
  as not confirmed.
- **The code lives in memory**, from the look to the answer, and in no message of this module.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace
from secrets import token_urlsafe

from remote_agents.adapters.agents.cursor import remote_control as switch
from remote_agents.adapters.agents.cursor.remote_panel import (
    DevicesPanel,
    DeviceState,
    PanelDevice,
    RemotePanel,
    parse_remote_devices,
)
from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import (
    HostRemoteControlStatus,
    PairingAnswer,
    PairingLook,
    PairingRequest,
)
from remote_agents.ports.host_remote_control import RemoteControlPane

#: The rows above the phones are three; the rest is room for several phones and a late redraw.
_MOST_MOVES = 16

_LOG = logging.getLogger(__name__)

_UNREAD = "Grok's panel did not show its phones."
_NOT_ALL_READ = (
    "Grok's panel lists a phone that could not be read whole. Answer it in Grok's own panel."
)
_NOT_KNOWN = "That request is not known here any more. Look again."
_NOT_ASKING = "That phone no longer asks as it was shown. Nothing was pressed. Look again."
_NOT_SELECTED = "Grok's panel did not offer an answer for that phone. Nothing was pressed."
_UNCONFIRMED = "The answer was not read back. Check Grok's panel."


class GrokPairingRequests:
    """`HostRemoteControlRequests` over the switch's own panel, lock and pane."""

    def __init__(self, control: switch.GrokRemoteControl) -> None:
        self._control = control
        self._shown: dict[str, PanelDevice] = {}

    async def waiting(self) -> PairingLook:
        listed: DevicesPanel | None = None

        async def look(
            pane: RemoteControlPane, session: SessionId, panel: RemotePanel
        ) -> HostRemoteControlStatus:
            nonlocal listed
            listed = await self._until(pane, session, lambda read: read.settled)
            return switch._status_from_panel(panel)

        status = await self._control.through_panel(look)
        if listed is None:
            return PairingLook(problem=status.reason or _UNREAD)
        asking = [one for one in listed.devices if one.state is DeviceState.ASKING]
        self._shown = {token_urlsafe(9): one for one in asking if one.code is not None}
        return PairingLook(
            tuple(
                PairingRequest(key, _shown_name(one), one.code or "")
                for key, one in self._shown.items()
            ),
            _NOT_ALL_READ if listed.unread or len(self._shown) < len(asking) else None,
        )

    async def approve(self, key: str) -> PairingAnswer:
        return await self._answer(key, "Enter")

    async def refuse(self, key: str) -> PairingAnswer:
        return await self._answer(key, "x")

    async def _answer(self, key: str, press: str) -> PairingAnswer:
        shown = self._shown.get(key)
        if shown is None:
            return PairingAnswer(False, _NOT_KNOWN)
        answer: PairingAnswer | None = None

        async def act(
            pane: RemoteControlPane, session: SessionId, panel: RemotePanel
        ) -> HostRemoteControlStatus:
            nonlocal answer
            answer = await self._answer_in(pane, session, key, shown, press)
            return switch._status_from_panel(panel)

        status = await self._control.through_panel(act)
        answer = answer or PairingAnswer(False, status.reason or _UNREAD)
        return replace(answer, device=_shown_name(shown))

    async def _answer_in(
        self, pane: RemoteControlPane, session: SessionId, key: str, shown: PanelDevice, press: str
    ) -> PairingAnswer:
        before = await self._until(pane, session, lambda read: read.settled)
        if before is None or _asking(before, shown) is None:
            return PairingAnswer(False, _NOT_ASKING)
        for _ in range(_MOST_MOVES):
            screen = await pane.screen(session)
            if screen is not None and _offers(screen, shown):
                break
            await pane.press_when(session, "Down", lambda now: _may_move(now, shown))
            await self._control._sleep(switch.SETTLE_SECONDS)
        else:
            return PairingAnswer(False, _NOT_SELECTED)

        sent = False

        def judged(screen: str) -> bool:
            nonlocal sent
            sent = _offers(screen, shown)
            return sent

        try:
            pressed = await pane.press_when(session, press, judged)
            if not sent:
                return PairingAnswer(False, _NOT_ASKING)
            self._shown.pop(key, None)
            if not pressed:
                return PairingAnswer(False, _UNCONFIRMED)
            return await self._read_back(pane, session, before, shown, press)
        except Exception as error:
            # The type only: what tmux said may quote the screen, and the code is on it.
            _LOG.warning("an answer to a phone was not confirmed: %s", type(error).__name__)
            if sent:
                self._shown.pop(key, None)
            return PairingAnswer(False, _UNCONFIRMED)

    async def _read_back(
        self,
        pane: RemoteControlPane,
        session: SessionId,
        before: DevicesPanel,
        shown: PanelDevice,
        press: str,
    ) -> PairingAnswer:
        def named(read: DevicesPanel, state: DeviceState) -> int:
            return sum(one.state is state and one.name == shown.name for one in read.devices)

        def settled(read: DevicesPanel) -> bool:
            # Gone, and not only redrawn with another code or as a row this reader does not know.
            if not read.settled or read.unread > before.unread:
                return False
            if named(read, DeviceState.ASKING) >= named(before, DeviceState.ASKING):
                return False
            paired = named(read, DeviceState.PAIRED) > named(before, DeviceState.PAIRED)
            return paired or press == "x"

        after = await self._until(pane, session, settled)
        return PairingAnswer(True) if after is not None else PairingAnswer(False, _UNCONFIRMED)

    async def _until(
        self, pane: RemoteControlPane, session: SessionId, ready: Callable[[DevicesPanel], bool]
    ) -> DevicesPanel | None:
        """The first look at the phones that is `ready`, or None once the panel's time is up."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + switch.PANEL_LOAD_SECONDS
        while True:
            screen = await pane.screen(session)
            read = None if screen is None else parse_remote_devices(screen)
            if read is not None and ready(read):
                return read
            if loop.time() >= deadline:
                return None
            await self._control._sleep(switch.PANEL_POLL_SECONDS)


def _shown_name(one: PanelDevice) -> str:
    """The phone's own name without a character that could turn the text around it."""
    return "".join(character for character in one.name if character.isprintable())


def _same(one: PanelDevice, shown: PanelDevice) -> bool:
    return (one.state, one.name, one.code) == (DeviceState.ASKING, shown.name, shown.code)


def _asking(read: DevicesPanel, shown: PanelDevice) -> PanelDevice | None:
    """The one phone that asks exactly as shown; two alike are none."""
    found = [one for one in read.devices if _same(one, shown)]
    return found[0] if len(found) == 1 else None


def _offers(screen: str, shown: PanelDevice) -> bool:
    """Whether Enter and x on this screen answer this very phone."""
    read = parse_remote_devices(screen)
    if read is None or not read.settled or not read.answers_offered:
        return False
    one = _asking(read, shown)
    return one is not None and [each for each in read.devices if each.selected] == [one]


def _may_move(screen: str, shown: PanelDevice) -> bool:
    read = parse_remote_devices(screen)
    return (
        read is not None
        and read.settled
        and _asking(read, shown) is not None
        and not _offers(screen, shown)
    )
