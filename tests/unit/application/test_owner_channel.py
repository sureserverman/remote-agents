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
from datetime import UTC, datetime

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
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_control import PendingPermission


@dataclass
class _Recording:
    name: str
    raises: bool = False
    own_watches: tuple[ChannelWatch, ...] = ()
    calls: list[tuple[str, object]] = field(default_factory=list)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    run_for: float | None = 0.0
    holds: bool = False
    done: bool = True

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

    def holding(self) -> bool:
        self._maybe_raise()
        return self.holds

    def can_answer(self, ask) -> bool:
        self._maybe_raise()
        return self.holds

    async def retire_line(self, session_id, kind, *, observed_at, note=None) -> bool:
        self.calls.append(("retire_line", (session_id, kind, observed_at, note)))
        self._maybe_raise()
        return self.done

    async def line_settled(self, session_id, kind, *, observed_at) -> bool:
        self.calls.append(("line_settled", (session_id, kind, observed_at)))
        self._maybe_raise()
        return self.done


def _notice() -> OwnerNotice:
    return ScreenCheckResolved("codex")


def test_a_recording_channel_meets_the_protocol() -> None:
    assert isinstance(_Recording("a"), OwnerChannel)


@pytest.mark.parametrize(
    ("holds", "expected"), [((False, False), False), ((False, True), True), ((True, False), True)]
)
def test_the_channels_hold_something_when_any_one_does(
    holds: tuple[bool, bool], expected: bool
) -> None:
    channels = OwnerChannels(tuple(_Recording(str(i), holds=h) for i, h in enumerate(holds)))
    assert channels.holding() is expected


def test_a_channel_that_raises_when_asked_what_it_holds_counts_as_holding_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A loop that waits on `holding` must still end when one channel cannot answer."""
    channels = OwnerChannels((_Recording("first", raises=True), _Recording("second")))

    with caplog.at_level(logging.ERROR, logger="remote_agents.application.owner_channel"):
        assert channels.holding() is False

    lines = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert len(lines) == 1 and "first" in lines[0].getMessage()


@pytest.mark.parametrize(
    ("holds", "expected"), [((False, False), False), ((False, True), True), ((True, False), True)]
)
def test_an_ask_can_be_answered_when_any_channel_can(holds, expected) -> None:
    channels = OwnerChannels(tuple(_Recording(str(i), holds=h) for i, h in enumerate(holds)))
    assert channels.can_answer(PendingPermission("", "Bash", ("ls",))) is expected


def test_a_channel_that_raises_answers_no_ask_and_its_words_are_not_logged(caplog) -> None:
    channels = OwnerChannels((_Recording("first", raises=True),))
    with caplog.at_level(logging.DEBUG, logger="remote_agents.application.owner_channel"):
        assert channels.can_answer(PendingPermission("", "Bash", ("ls",))) is False
    assert "RuntimeError" in caplog.text and "refused" not in caplog.text


_AT = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("ask", ["retire_line", "line_settled"])
@pytest.mark.parametrize(
    ("done", "expected"), [((True, True), True), ((True, False), False), ((False, True), False)]
)
def test_a_line_is_done_only_when_every_channel_says_so(
    ask: str, done: tuple[bool, bool], expected: bool
) -> None:
    channels = tuple(_Recording(str(i), done=d) for i, d in enumerate(done))
    answer = asyncio.run(
        getattr(OwnerChannels(channels), ask)("s1", ActivityKind.LIMIT_REACHED, observed_at=_AT)
    )
    assert answer is expected
    assert all(channel.calls for channel in channels), "a channel was not asked"


def test_a_line_retirement_reaches_every_channel_with_its_note() -> None:
    first, second = _Recording("first"), _Recording("second")
    asyncio.run(
        OwnerChannels((first, second)).retire_line(
            "s1", ActivityKind.LIMIT_REACHED, observed_at=_AT, note="busy"
        )
    )
    expected = [("retire_line", ("s1", ActivityKind.LIMIT_REACHED, _AT, "busy"))]
    assert first.calls == expected and second.calls == expected


@pytest.mark.parametrize("ask", ["retire_line", "line_settled"])
def test_a_channel_that_raises_on_a_line_is_not_done_and_the_next_is_still_asked(
    ask: str, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = _Recording("first", raises=True), _Recording("second")
    with caplog.at_level(logging.WARNING, logger="remote_agents.application.owner_channel"):
        answer = asyncio.run(
            getattr(OwnerChannels((first, second)), ask)(
                "s1", ActivityKind.LIMIT_REACHED, observed_at=_AT
            )
        )
    assert answer is False
    assert second.calls, "the second channel was not asked"
    lines = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert all(record.exc_info is None for record in lines), "a traceback on every pass"
    assert len(lines) == 1 and "first" in lines[0].getMessage()


@pytest.mark.parametrize("ask", ["retire_line", "line_settled"])
def test_with_no_channel_a_line_is_done(ask: str) -> None:
    """Nothing draws the line, so nothing keeps the stop from being recorded as lifted."""
    answer = asyncio.run(
        getattr(OwnerChannels(()), ask)("s1", ActivityKind.LIMIT_REACHED, observed_at=_AT)
    )
    assert answer is True


def test_no_channels_hold_nothing() -> None:
    assert OwnerChannels(()).holding() is False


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


class _Forever:
    """A channel whose `run` never returns, and which records being cancelled."""

    name = "forever"

    def __init__(self) -> None:
        self.cancelled = False

    async def run(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class _Crashing:
    """A channel whose `run` raises once it has started."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def run(self) -> None:
        await asyncio.sleep(0)
        raise RuntimeError(f"{self.name} crashed")


def test_run_returns_when_the_first_channel_returns_and_cancels_the_rest() -> None:
    quick, forever = _Recording("quick", run_for=0.0), _Forever()

    async def scenario() -> None:
        await asyncio.wait_for(OwnerChannels((quick, forever)).run(), timeout=2)  # type: ignore[arg-type]

    asyncio.run(scenario())
    assert quick.finished.is_set()
    assert forever.cancelled


def test_a_channel_whose_run_raises_stops_the_rest_and_the_failure_propagates() -> None:
    forever = _Forever()

    async def scenario() -> None:
        await OwnerChannels((forever, _Crashing("broken"))).run()  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="broken crashed"):
        asyncio.run(scenario())
    assert forever.cancelled


def test_when_two_runs_end_together_the_first_wired_failure_is_raised() -> None:
    async def scenario() -> None:
        await OwnerChannels((_Crashing("first"), _Crashing("second"))).run()  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="first crashed"):
        asyncio.run(scenario())


def test_cancelling_run_cancels_every_channel() -> None:
    one, two = _Forever(), _Forever()

    async def scenario() -> None:
        task = asyncio.ensure_future(OwnerChannels((one, two)).run())  # type: ignore[arg-type]
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert one.cancelled and two.cancelled


def test_the_notice_types_carry_reports_not_sentences() -> None:
    record = object()
    assert BindingNotice(record).record is record  # type: ignore[arg-type]
    assert PermissionNotice(record, "refused").reason == "refused"  # type: ignore[arg-type]
    assert RestartNotice((), 2).unchecked == 2
    assert ScreenCheckResolved("codex").profile == "codex"
    assert RelayNotice("s-1", object()).session_id == "s-1"  # type: ignore[arg-type]
