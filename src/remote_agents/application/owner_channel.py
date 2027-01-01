"""What `serve` asks of an owner-facing frontend that runs inside it (ARCH-08).

The engine's passes -- schedules, rollovers, the restart resume, thread binding, permissions,
screen checks, the prompt relay -- each have news for the owner. They hand it to
`OwnerChannels.notice` as a report, never as a sentence (DEC-043): each channel words it in
its own surface's voice. The fan-out holds nothing (DEC-026); a channel that cannot send keeps
its own held list in memory and resends it on `flush`.

A pass a channel owns outright -- one that reads state and decides on its own what to tell,
like Telegram's trust question (DEC-047) or its early-reset news (DEC-097) -- is a
`ChannelWatch`: the engine only puts it on a clock.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from remote_agents.application.interrupted_resume import ResumeReport
from remote_agents.application.rollover import RolloverReport
from remote_agents.application.schedules import FireReport
from remote_agents.application.screen_checks import ScreenCheckAlert
from remote_agents.domain.models import SessionRecord
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.agent_control import PendingPermission
from remote_agents.ports.message_relay import RelayResult

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BindingNotice:
    """A fresh session's thread could not be bound."""

    record: SessionRecord


@dataclass(frozen=True, slots=True)
class PermissionNotice:
    """A launched session's permission preset could not be applied, and why."""

    record: SessionRecord
    reason: str


@dataclass(frozen=True, slots=True)
class RestartNotice:
    """What the restart resume pass did, and how many sessions it could not judge."""

    reports: tuple[ResumeReport, ...]
    unchecked: int


@dataclass(frozen=True, slots=True)
class ScreenCheckResolved:
    """A profile whose screen check alerted earlier now passes."""

    profile: str


@dataclass(frozen=True, slots=True)
class RelayNotice:
    """What became of a message the owner left waiting for a session."""

    session_id: str
    result: RelayResult


OwnerNotice = (
    FireReport
    | RolloverReport
    | ScreenCheckAlert
    | BindingNotice
    | PermissionNotice
    | RestartNotice
    | ScreenCheckResolved
    | RelayNotice
)
"""Every kind of news a pass hands the owner's channels."""


@dataclass(frozen=True, slots=True)
class ChannelWatch:
    """A pass a channel owns and the engine only clocks: `tick` every `interval` seconds."""

    name: str
    interval: float
    tick: Callable[[], Awaitable[None]]


@runtime_checkable
class OwnerChannel(Protocol):
    """An owner-facing frontend that runs inside `serve`."""

    name: str

    async def run(self) -> None:
        """Serve the owner until stopped; `serve` ends when this returns."""

    async def refresh_catalogue(self) -> None:
        """Re-read what the channel offers to launch, before the first screen is drawn."""

    async def store_changed(self) -> None:
        """The watched store changed: redraw whatever is on screen and follows it."""

    async def deliver(self, activities: Sequence[AgentActivity]) -> None:
        """One activity pass's observations, and a chance to resend what an earlier one held."""

    async def notice(self, notice: OwnerNotice) -> None:
        """One pass's news, to be worded and sent (or held) by the channel."""

    async def flush(self) -> None:
        """Resend whatever the channel holds from a send that failed."""

    def watches(self) -> Sequence[ChannelWatch]:
        """The passes this channel owns, for the engine to put on their clocks."""

    def holding(self) -> bool:
        """Whether a notice the startup loop should keep flushing is still held.

        The engine flushes once a second while this answers True, so count only a notice that
        gives up on its own (Telegram's restart notice); one held with no deadline would keep
        that loop retrying for a whole outage. The activity pass flushes every held notice."""

    async def retire_line(
        self,
        session_id: str,
        kind: ActivityKind,
        *,
        observed_at: datetime,
        note: str | None = None,
    ) -> bool:
        """Take the line `deliver` drew for one observation out of what the owner sees, with
        `note` in its place when one is given. Answers whether the line is done with: retired,
        or carried by nothing. A channel that draws no such lines answers True."""

    async def line_settled(
        self, session_id: str, kind: ActivityKind, *, observed_at: datetime
    ) -> bool:
        """Whether that line has reached the owner and can still be changed. A channel that
        draws no such lines answers True."""

    def can_answer(self, ask: PendingPermission) -> bool:
        """Whether this channel would show that ask whole, with its answers. An agent is only
        asked to wait for an answer that somebody can give (BL-207)."""


class OwnerChannels:
    """Every wired channel, called in order.

    A call that raises in one channel is logged, naming it, and the next channel is still
    called. A channel that is slow to answer delays the ones after it: the calls are awaited
    one at a time, in wiring order. `run` is the exception, and says why in its own docstring.
    """

    name = "channels"

    def __init__(self, channels: Sequence[OwnerChannel] = ()) -> None:
        self._channels = tuple(channels)

    @property
    def channels(self) -> tuple[OwnerChannel, ...]:
        return self._channels

    async def _each(self, what: str, call: Callable[[OwnerChannel], Awaitable[None]]) -> None:
        for channel in self._channels:
            try:
                await call(channel)
            except Exception:
                _LOG.exception("the %s channel failed to take %s", channel.name, what)

    async def run(self) -> None:
        """Run every channel together, until the first one returns or raises.

        A channel's `run` returning is a request to stop (the bot's long-poll returns on
        SIGTERM), so `serve` ends with it, and the other channels are cancelled. A channel whose
        `run` raises stops the rest the same way and its failure propagates, so a crashed
        frontend ends `serve` with an error rather than a clean exit a supervisor would not
        restart. Among runs that ended together, the first wired one decides. Cancelling this
        cancels every channel. With no channel wired it returns at once.
        """
        if not self._channels:
            return
        tasks = [asyncio.ensure_future(channel.run()) for channel in self._channels]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        ended = next((task for task in tasks if task.done() and not task.cancelled()), None)
        if ended is not None:
            ended.result()

    async def refresh_catalogue(self) -> None:
        await self._each("a catalogue refresh", lambda channel: channel.refresh_catalogue())

    async def store_changed(self) -> None:
        await self._each("a store change", lambda channel: channel.store_changed())

    async def deliver(self, activities: Sequence[AgentActivity]) -> None:
        await self._each("an activity delivery", lambda channel: channel.deliver(activities))

    async def notice(self, notice: OwnerNotice) -> None:
        await self._each(type(notice).__name__, lambda channel: channel.notice(notice))

    async def flush(self) -> None:
        await self._each("a flush", lambda channel: channel.flush())

    def watches(self) -> tuple[ChannelWatch, ...]:
        return tuple(watch for channel in self._channels for watch in channel.watches())

    async def retire_line(
        self,
        session_id: str,
        kind: ActivityKind,
        *,
        observed_at: datetime,
        note: str | None = None,
    ) -> bool:
        """Retire the line in every channel; done only when every channel answers done. A
        channel that raises is logged and counts as not done, so the pass asks again."""
        return await self._all(
            "a line retirement",
            lambda channel: channel.retire_line(
                session_id, kind, observed_at=observed_at, note=note
            ),
        )

    async def line_settled(
        self, session_id: str, kind: ActivityKind, *, observed_at: datetime
    ) -> bool:
        """Settled only when every channel answers settled; a channel that raises is not."""
        return await self._all(
            "a settled-line question",
            lambda channel: channel.line_settled(session_id, kind, observed_at=observed_at),
        )

    async def _all(self, what: str, ask: Callable[[OwnerChannel], Awaitable[bool]]) -> bool:
        answer = True
        for channel in self._channels:
            try:
                if not await ask(channel):
                    answer = False
            except Exception as error:
                # One line, no traceback: "no bot yet" is expected each pass until the bot
                # attaches, and the pass asks again.
                _LOG.warning("the %s channel failed to take %s: %s", channel.name, what, error)
                answer = False
        return answer

    def can_answer(self, ask: PendingPermission) -> bool:
        """Whether any channel would. One that raises is logged and would not, so the ask is
        left to its pane."""
        for channel in self._channels:
            try:
                if channel.can_answer(ask):
                    return True
            except Exception as error:  # by its type alone: its words may hold the request's
                _LOG.warning(
                    "the %s channel could not say whether it answers an ask: %s",
                    channel.name,
                    type(error).__name__,
                )
        return False

    def holding(self) -> bool:
        """Whether any channel still holds a notice. A channel that raises is logged and counts
        as holding nothing, so a loop that waits on this still ends."""
        for channel in self._channels:
            try:
                if channel.holding():
                    return True
            except Exception:
                _LOG.exception("the %s channel failed to say what it holds", channel.name)
        return False
