"""Telegram as an owner channel (ARCH-08): the real bot boundary, wrapped.

`TelegramChannel` adds no rule (DEC-044). Each notice reaches the notifier method that took
it before the channel existed, with the same arguments; each notifier keeps its held list,
its flood gate and its wording. These tests build the real boundary with `build_private_bot`
and swap its notifiers for recorders, so what is proven is the routing inside this process --
nothing about Telegram's servers.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import pytest
from backends import backend_for

from remote_agents.adapters.telegram.channel import TelegramChannel
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.interrupted_resume import ResumeReport
from remote_agents.application.owner_channel import (
    BindingNotice,
    OwnerChannel,
    PermissionNotice,
    RelayNotice,
    RestartNotice,
    ScreenCheckResolved,
)
from remote_agents.application.rollover import RolloverReport
from remote_agents.application.schedules import FireReport
from remote_agents.application.screen_checks import ScreenCheckAlert
from remote_agents.config import TelegramSecrets
from remote_agents.ports.message_relay import RelayOutcome, RelayResult

OWNER = 7
CHAT = 11
SECRETS = TelegramSecrets(bot_token="token", owner_user_id=OWNER, owner_chat_id=CHAT)


def _bare(cls: type) -> Any:
    """An instance of a report type, unfilled: routing reads its type and nothing else."""
    return object.__new__(cls)


@dataclass
class _Recorder:
    log: list[tuple[str, tuple]]
    label: str
    raises: bool = False
    pending: list = field(default_factory=list)

    def _note(self, method: str, *args: object) -> None:
        self.log.append((f"{self.label}.{method}", args))
        if self.raises:
            raise RuntimeError(f"{self.label} refused")

    async def notify(self, *args: object) -> None:
        self._note("notify", *args)

    async def notify_permissions(self, *args: object) -> None:
        self._note("notify_permissions", *args)

    async def resolve(self, *args: object) -> None:
        self._note("resolve", *args)

    async def pass_once(self) -> None:
        self._note("pass_once")

    async def deliver(self, *args: object) -> None:
        self._note("deliver", *args)

    async def refresh_asks(self) -> None:
        self._note("refresh_asks")

    async def retire_line(self, *args: object, **kwargs: object) -> bool:
        self._note("retire_line", *args, *sorted(kwargs.items()))
        return True

    async def line_settled(self, *args: object, **kwargs: object) -> bool:
        self._note("line_settled", *args, *sorted(kwargs.items()))
        return False


_NOTIFIERS = (
    "schedule_notifier",
    "rollover_notifier",
    "restart_notifier",
    "binding_notifier",
    "screen_check_notifier",
    "trust_notifier",
    "limit_reset_notifier",
)


_MONKEYPATCH: pytest.MonkeyPatch | None = None


@pytest.fixture(autouse=True)
def _patcher(monkeypatch: pytest.MonkeyPatch) -> None:
    """The boundary is a slots dataclass: its methods are replaced on the class, per test."""
    global _MONKEYPATCH
    _MONKEYPATCH = monkeypatch


def _method(name: str, function: Any) -> None:
    assert _MONKEYPATCH is not None
    _MONKEYPATCH.setattr(PrivateBotBoundary, name, lambda self, *args: function(*args))


def _boundary(
    log: list,
    *,
    without: tuple[str, ...] = (),
    raising: str = "",
    holding: tuple[str, ...] = (),
) -> PrivateBotBoundary:
    boundary = build_private_bot(OWNER, CHAT, backend=backend_for())
    for name in _NOTIFIERS:
        pending = ["held"] if name in holding else []
        value = (
            None
            if name in without
            else _Recorder(log, name, raises=name == raising, pending=pending)
        )
        object.__setattr__(boundary, name, value)
    object.__setattr__(boundary, "notifier", _Recorder(log, "notifier"))

    async def announce_relayed(session: str, result: RelayResult) -> None:
        log.append(("announce_relayed", (session, result)))

    async def flush_relay_notices() -> None:
        log.append(("flush_relay_notices", ()))
        if raising == "flush_relay_notices":
            raise RuntimeError("relay flush refused")

    _method("announce_relayed", announce_relayed)
    _method("flush_relay_notices", flush_relay_notices)
    return boundary


def test_the_channel_meets_the_owner_channel_protocol() -> None:
    channel = TelegramChannel(_boundary([]), SECRETS)
    assert isinstance(channel, OwnerChannel)
    assert channel.name == "telegram"


@pytest.mark.parametrize(
    ("notice", "method", "arguments"),
    [
        (fire := _bare(FireReport), "schedule_notifier.notify", (fire,)),
        (roll := _bare(RolloverReport), "rollover_notifier.notify", (roll,)),
        (alert := _bare(ScreenCheckAlert), "screen_check_notifier.notify", (alert,)),
        (ScreenCheckResolved("codex"), "screen_check_notifier.resolve", ("codex",)),
        (BindingNotice(record := object()), "binding_notifier.notify", (record,)),  # type: ignore[arg-type]
        (
            PermissionNotice(record, "refused"),  # type: ignore[arg-type]
            "binding_notifier.notify_permissions",
            (record, "refused"),
        ),
        (
            RestartNotice((report := _bare(ResumeReport),), 2),
            "restart_notifier.notify",
            ((report,), 2),
        ),
        (
            RelayNotice("s-1", relayed := RelayResult(RelayOutcome.REFUSED)),
            "announce_relayed",
            ("s-1", relayed),
        ),
    ],
)
def test_each_notice_kind_reaches_the_notifier_that_takes_it(
    notice: object, method: str, arguments: tuple
) -> None:
    log: list = []
    asyncio.run(TelegramChannel(_boundary(log), SECRETS).notice(notice))  # type: ignore[arg-type]
    assert log == [(method, arguments)]


def test_a_notice_whose_notifier_is_not_wired_is_dropped_quietly() -> None:
    log: list = []
    channel = TelegramChannel(_boundary(log, without=("schedule_notifier",)), SECRETS)
    asyncio.run(channel.notice(_bare(FireReport)))
    assert log == []


def test_a_notice_kind_the_channel_does_not_know_is_ignored() -> None:
    log: list = []
    asyncio.run(TelegramChannel(_boundary(log), SECRETS).notice(object()))  # type: ignore[arg-type]
    assert log == []


_SENDERS = (
    "schedule_notifier",
    "rollover_notifier",
    "restart_notifier",
    "binding_notifier",
    "screen_check_notifier",
)


def test_flush_resends_every_notifier_that_holds_something_even_when_one_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    log: list = []
    boundary = _boundary(log, raising="schedule_notifier", holding=_SENDERS)
    channel = TelegramChannel(boundary, SECRETS)

    with caplog.at_level(logging.ERROR):
        asyncio.run(channel.flush())

    assert sorted(name for name, _ in log) == sorted(
        [f"{name}.pass_once" for name in _SENDERS] + ["flush_relay_notices"]
    )
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


def test_flush_leaves_a_notifier_that_holds_nothing_alone() -> None:
    """A flush is a resend, not a sweep. The binding loop flushes every three seconds, and a
    rollover or screen-check pass also deletes the messages that are over: run from every flush,
    those deletes would come ten times (rollover) and twelve hundred times (screen check) as
    often as their own clocks ask. Red if `flush` passes every notifier."""
    log: list = []
    asyncio.run(TelegramChannel(_boundary(log, holding=("binding_notifier",)), SECRETS).flush())
    assert sorted(name for name, _ in log) == ["binding_notifier.pass_once", "flush_relay_notices"]


def test_flush_skips_notifiers_the_boundary_does_not_have() -> None:
    log: list = []
    without = ("schedule_notifier", "rollover_notifier", "restart_notifier", "binding_notifier")
    channel = TelegramChannel(_boundary(log, without=without, holding=_SENDERS), SECRETS)
    asyncio.run(channel.flush())
    assert sorted(name for name, _ in log) == [
        "flush_relay_notices",
        "screen_check_notifier.pass_once",
    ]


def test_the_channel_holds_something_while_the_restart_notice_waits() -> None:
    holding = ("restart_notifier",)
    assert TelegramChannel(_boundary([], holding=holding), SECRETS).holding() is True


@pytest.mark.parametrize("holder", [name for name in _SENDERS if name != "restart_notifier"])
def test_another_held_notice_does_not_keep_the_startup_loop_flushing(holder: str) -> None:
    """Only the restart notice gives the 1 s startup loop a reason to go on: it gives up after
    ten minutes, so the loop ends. A screen-check notice never gives up, and every held notice is
    flushed by the activity pass anyway; counting them would retry once a second, unbounded."""
    assert TelegramChannel(_boundary([], holding=(holder,)), SECRETS).holding() is False


def test_a_queued_message_notice_does_not_keep_the_startup_loop_flushing() -> None:
    boundary = _boundary([])
    boundary.held_relay_notices.append("held")
    assert TelegramChannel(boundary, SECRETS).holding() is False


def test_the_channel_holds_nothing_when_nothing_waits() -> None:
    assert TelegramChannel(_boundary([]), SECRETS).holding() is False


_WATCHES = {
    "trust": ("trust_notifier", 5.0),
    "early reset": ("limit_reset_notifier", 300.0),
    "binding sweep": ("binding_notifier", 3.0),
    "rollover sweep": ("rollover_notifier", 30.0),
    "screen-check sweep": ("screen_check_notifier", 3600.0),
}


def test_watches_are_the_channels_own_passes_on_their_own_clocks() -> None:
    """The trust and early-reset passes, and the three passes that delete messages that are
    over, each on the clock the engine's loop gave it before channels existed."""
    log: list = []
    channel = TelegramChannel(_boundary(log), SECRETS, trust_interval=5.0, limits_interval=300.0)
    watches = {watch.name: watch for watch in channel.watches()}
    asks = watches.pop("asks")
    assert asks.interval == 5.0 and asks.tick == channel.boundary.notifier.refresh_asks
    page = watches.pop("waiting page")
    assert page.interval == 10.0 and page.tick == channel.boundary.redraw_while_waiting
    assert {name: watch.interval for name, watch in watches.items()} == {
        name: interval for name, (_, interval) in _WATCHES.items()
    }

    async def tick_all() -> None:
        for watch in watches.values():
            await watch.tick()

    asyncio.run(tick_all())
    assert [name for name, _ in log] == [
        f"{notifier}.pass_once" for notifier, _ in _WATCHES.values()
    ]


@pytest.mark.parametrize("missing", list(_WATCHES))
def test_a_watch_exists_only_where_the_boundary_has_its_notifier(missing: str) -> None:
    channel = TelegramChannel(_boundary([], without=(_WATCHES[missing][0],)), SECRETS)
    always = ("asks", "waiting page")
    names = [watch.name for watch in channel.watches() if watch.name not in always]
    assert names == [n for n in _WATCHES if n != missing]


def test_deliver_hands_the_activities_to_the_activity_notifier() -> None:
    log: list = []
    activities = ("one", "two")
    asyncio.run(TelegramChannel(_boundary(log), SECRETS).deliver(activities))  # type: ignore[arg-type]
    assert log == [("notifier.deliver", (activities,))]


def _redraws(boundary: PrivateBotBoundary, log: list, *, drew: bool, fail: str = "") -> None:
    async def sessions(bot: object = None) -> bool:
        log.append("redraw_sessions_if_open")
        if fail == "sessions":
            raise RuntimeError("sessions redraw refused")
        return drew

    async def settle(bot: object = None) -> bool:
        log.append("settle_owed_redraw")
        return True

    async def schedules(bot: object = None) -> bool:
        log.append("redraw_schedules_if_open")
        return True

    _method("redraw_sessions_if_open", sessions)
    _method("settle_owed_redraw", settle)
    _method("redraw_schedules_if_open", schedules)


@pytest.mark.parametrize(
    ("drew", "expected"),
    [
        (True, ["redraw_sessions_if_open", "redraw_schedules_if_open"]),
        (False, ["redraw_sessions_if_open", "settle_owed_redraw", "redraw_schedules_if_open"]),
    ],
)
def test_a_store_change_redraws_sessions_settles_an_owed_redraw_then_schedules(
    drew: bool, expected: list[str]
) -> None:
    log: list = []
    boundary = _boundary([])
    _redraws(boundary, log, drew=drew)
    asyncio.run(TelegramChannel(boundary, SECRETS).store_changed())
    assert log == expected


def test_a_failed_sessions_redraw_still_redraws_the_schedules() -> None:
    log: list = []
    boundary = _boundary([])
    _redraws(boundary, log, drew=True, fail="sessions")
    asyncio.run(TelegramChannel(boundary, SECRETS).store_changed())
    assert log == ["redraw_sessions_if_open", "redraw_schedules_if_open"]


def test_refresh_catalogue_asks_the_boundary() -> None:
    log: list = []
    boundary = _boundary([])

    async def refresh() -> None:
        log.append("refresh_catalogue")

    _method("refresh_catalogue", refresh)
    asyncio.run(TelegramChannel(boundary, SECRETS).refresh_catalogue())
    assert log == ["refresh_catalogue"]


def test_run_calls_the_runner_it_was_given_with_the_secrets_and_the_boundary() -> None:
    seen: list = []
    boundary = _boundary([])

    async def runner(secrets: TelegramSecrets, given: PrivateBotBoundary) -> None:
        seen.append((secrets, given))

    asyncio.run(TelegramChannel(boundary, SECRETS, runner=runner).run())
    assert seen == [(SECRETS, boundary)]


def test_a_line_retirement_and_its_question_reach_the_activity_notifier_unchanged() -> None:
    from datetime import UTC, datetime

    from remote_agents.ports.agent_activity import ActivityKind

    log: list = []
    channel = TelegramChannel(_boundary(log), SECRETS)
    at = datetime(2026, 12, 18, tzinfo=UTC)
    kind = ActivityKind.LIMIT_REACHED

    async def both() -> tuple[bool, bool]:
        retired = await channel.retire_line("s1", kind, observed_at=at, note="busy")
        settled = await channel.line_settled("s1", kind, observed_at=at)
        return retired, settled

    assert asyncio.run(both()) == (True, False)
    assert log == [
        ("notifier.retire_line", ("s1", kind, ("note", "busy"), ("observed_at", at))),
        ("notifier.line_settled", ("s1", kind, ("observed_at", at))),
    ]
