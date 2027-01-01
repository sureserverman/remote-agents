"""One owner channel for tests that used to pass a notifier straight to `ServiceComposition`.

Before ARCH-08 a test wired `relay_announcer=`, `relay_notice_flush=`, `schedule_notifier=`
and their siblings one by one. The serve loop now speaks only to `OwnerChannels`, so such a
test hands over `recording_channels(...)`: each argument is the callable the old field held,
and the channel routes the matching notice to it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from remote_agents.application.owner_channel import (
    BindingNotice,
    ChannelWatch,
    OwnerChannels,
    OwnerNotice,
    PermissionNotice,
    RelayNotice,
    RestartNotice,
    ScreenCheckResolved,
)


class RecordingChannel:
    """Routes notices to the callables it was given, records every call, and holds what `holding`
    answers (nothing, unless given)."""

    name = "recording"

    def __init__(
        self,
        *,
        announce: Callable[[str, Any], Awaitable[None]] | None = None,
        flush: Callable[[], Awaitable[None]] | None = None,
        notify: Callable[[OwnerNotice], Awaitable[None]] | None = None,
        deliver: Callable[[Sequence[Any]], Awaitable[None]] | None = None,
        watches: Sequence[ChannelWatch] = (),
        holding: Callable[[], bool] | None = None,
        name: str = "recording",
    ) -> None:
        self.name = name
        self._announce = announce
        self._flush = flush
        self._notify = notify
        self._deliver = deliver
        self._watches = tuple(watches)
        self._holding = holding
        self.notices: list[OwnerNotice] = []
        self.flushes = 0
        self.store_changes = 0
        self.catalogue_refreshes = 0
        self.retired: list[tuple] = []
        self.settled: list[tuple] = []

    async def run(self) -> None:
        return None

    async def refresh_catalogue(self) -> None:
        self.catalogue_refreshes += 1

    async def store_changed(self) -> None:
        self.store_changes += 1

    async def deliver(self, activities: Sequence[Any]) -> None:
        if self._deliver is not None:
            await self._deliver(activities)

    async def notice(self, notice: OwnerNotice) -> None:
        self.notices.append(notice)
        if isinstance(notice, RelayNotice) and self._announce is not None:
            await self._announce(notice.session_id, notice.result)
        if self._notify is not None:
            await self._notify(notice)

    async def flush(self) -> None:
        self.flushes += 1
        if self._flush is not None:
            await self._flush()

    def watches(self) -> Sequence[ChannelWatch]:
        return self._watches

    def holding(self) -> bool:
        return self._holding() if self._holding is not None else False

    async def retire_line(self, session_id, kind, *, observed_at, note=None) -> bool:
        self.retired.append((session_id, kind, observed_at, note))
        return True

    async def line_settled(self, session_id, kind, *, observed_at) -> bool:
        self.settled.append((session_id, kind, observed_at))
        return True

    def can_answer(self, ask) -> bool:
        return True


def recording_channels(**routes: Any) -> OwnerChannels:
    """`OwnerChannels` over one `RecordingChannel` built from `routes`."""
    return OwnerChannels((RecordingChannel(**routes),))


async def _no_runner(secrets: object, boundary: object) -> None:
    """The runner of a channel built for a test that never serves: returns at once."""
    return None


_TEST_SECRETS = None


def _secrets():
    from remote_agents.config import TelegramSecrets

    global _TEST_SECRETS
    if _TEST_SECRETS is None:
        _TEST_SECRETS = TelegramSecrets(bot_token="test-token", owner_user_id=7, owner_chat_id=11)
    return _TEST_SECRETS


def channels_over(
    boundary: object,
    runner: Callable[[Any, Any], Awaitable[None]] | None = None,
    *,
    secrets: object | None = None,
    **intervals: float,
) -> OwnerChannels:
    """The real `TelegramChannel` over a test's boundary, real or fake, as the only channel.

    For a test that used to put a boundary first in `ServiceComposition` and hand `serve` a
    runner: the runner is the channel's now, as are the trust and limits clocks (`intervals`:
    `trust_interval`, `limits_interval`).
    """
    from remote_agents.adapters.telegram.channel import TelegramChannel

    return OwnerChannels(
        (
            TelegramChannel(
                boundary,  # type: ignore[arg-type]
                secrets or _secrets(),  # type: ignore[arg-type]
                runner=runner or _no_runner,
                **intervals,
            ),
        )
    )


def bot_boundary(composition: Any) -> Any:
    """The bot boundary inside a composition's one Telegram channel."""
    return composition.channels.channels[0].boundary


def served(
    composition: Any,
    runner: Callable[[Any, Any], Awaitable[None]],
    *,
    secrets: object | None = None,
    **intervals: float,
) -> Any:
    """`composition` with its Telegram channel rebuilt around `runner`, ready for `serve`."""
    from dataclasses import replace

    return replace(
        composition,
        channels=channels_over(bot_boundary(composition), runner, secrets=secrets, **intervals),
    )


__all__ = [
    "BindingNotice",
    "PermissionNotice",
    "RecordingChannel",
    "RestartNotice",
    "ScreenCheckResolved",
    "bot_boundary",
    "channels_over",
    "recording_channels",
    "served",
]
