"""The owner-channel contract and its fan-out (ARCH-08).

`OwnerChannels` is what `serve`'s passes speak to. It holds nothing of its own (DEC-026): a
channel that cannot send keeps its own held list. What it owes is isolation -- one channel's
failure must cost that channel alone, and leave one log line naming it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from remote_agents.application.owner_channel import (
    BindingNotice,
    ChannelWatch,
    OwnerChannel,
    OwnerChannels,
    OwnerNotice,
    PermissionNotice,
    RelayNotice,
    RestartNotice,
    ScreenCheckResolved,
)


@dataclass
class _Recording:
    name: str
    raises: bool = False
    own_watches: tuple[ChannelWatch, ...] = ()
    calls: list[tuple[str, object]] = field(default_factory=list)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    run_for: float | None = 0.0

    def _maybe_raise(self) -> None:
        if self.raises:
            raise RuntimeError(f"{self.name} refused")

    async def run(self) -> None:
        self.calls.append(("run", None))
        if self.run_for is None:
            await asyncio.Event().wait()
        await asyncio.sleep(self.run_for)
        self.finished.set()

    async def refresh_catalogue(self) -> None:
        self.calls.append(("refresh_catalogue", None))
        self._maybe_raise()

    async def store_changed(self) -> None:
        self.calls.append(("store_changed", None))
        self._maybe_raise()

    async def deliver(self, activities: Sequence[object]) -> None:
        self.calls.append(("deliver", tuple(activities)))
        self._maybe_raise()

    async def notice(self, notice: OwnerNotice) -> None:
        self.calls.append(("notice", notice))
        self._maybe_raise()

    async def flush(self) -> None:
        self.calls.append(("flush", None))
        self._maybe_raise()

    def watches(self) -> Sequence[ChannelWatch]:
        return self.own_watches


def _notice() -> OwnerNotice:
    return ScreenCheckResolved("codex")


def test_a_recording_channel_meets_the_protocol() -> None:
    assert isinstance(_Recording("a"), OwnerChannel)


def test_two_channels_both_receive_one_notice() -> None:
    first, second = _Recording("first"), _Recording("second")
    notice = _notice()

    asyncio.run(OwnerChannels((first, second)).notice(notice))

    assert first.calls == [("notice", notice)]
    assert second.calls == [("notice", notice)]


def test_a_channel_that_raises_on_a_notice_does_not_stop_the_other(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _Recording("first", raises=True), _Recording("second")
    notice = _notice()

    with caplog.at_level(logging.ERROR, logger="remote_agents.application.owner_channel"):
        asyncio.run(OwnerChannels((first, second)).notice(notice))

    assert second.calls == [("notice", notice)]
    lines = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert len(lines) == 1
    assert "first" in lines[0].getMessage()


@pytest.mark.parametrize("method", ["flush", "store_changed", "refresh_catalogue"])
def test_every_fanned_call_is_isolated_per_channel(
    method: str, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = _Recording("first", raises=True), _Recording("second")

    with caplog.at_level(logging.ERROR, logger="remote_agents.application.owner_channel"):
        asyncio.run(getattr(OwnerChannels((first, second)), method)())

    assert second.calls == [(method, None)]
    lines = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert len(lines) == 1
    assert "first" in lines[0].getMessage()


def test_deliver_is_isolated_and_hands_each_channel_the_same_activities(
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, second = _Recording("first", raises=True), _Recording("second")
    activities = ("one", "two")

    with caplog.at_level(logging.ERROR, logger="remote_agents.application.owner_channel"):
        asyncio.run(OwnerChannels((first, second)).deliver(activities))  # type: ignore[arg-type]

    assert first.calls == [("deliver", activities)]
    assert second.calls == [("deliver", activities)]
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


def test_no_channels_is_a_no_op_that_does_not_raise() -> None:
    channels = OwnerChannels(())

    async def every_call() -> None:
        await channels.notice(_notice())
        await channels.flush()
        await channels.store_changed()
        await channels.refresh_catalogue()
        await channels.deliver(())
        await channels.run()

    asyncio.run(every_call())
    assert channels.watches() == ()


def test_watches_returns_every_channels_watches_in_order() -> None:
    async def tick() -> None:
        return None

    one, two, three = (ChannelWatch(name, 1.0, tick) for name in ("one", "two", "three"))
    first = _Recording("first", own_watches=(one,))
    second = _Recording("second", own_watches=(two, three))

    assert tuple(OwnerChannels((first, second)).watches()) == (one, two, three)


def test_run_returns_when_the_first_channel_returns() -> None:
    quick, forever = _Recording("quick", run_for=0.0), _Recording("forever", run_for=None)

    async def scenario() -> None:
        await asyncio.wait_for(OwnerChannels((quick, forever)).run(), timeout=2)

    asyncio.run(scenario())
    assert quick.finished.is_set()
    assert ("run", None) in forever.calls


def test_the_notice_types_carry_reports_not_sentences() -> None:
    record = object()
    assert BindingNotice(record).record is record  # type: ignore[arg-type]
    assert PermissionNotice(record, "refused").reason == "refused"  # type: ignore[arg-type]
    assert RestartNotice((), 2).unchecked == 2
    assert ScreenCheckResolved("codex").profile == "codex"
    assert RelayNotice("s-1", object()).session_id == "s-1"  # type: ignore[arg-type]
