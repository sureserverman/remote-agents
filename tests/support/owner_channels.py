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
    """Routes notices to the callables it was given, records every call, and holds nothing."""

    name = "recording"

    def __init__(
        self,
        *,
        announce: Callable[[str, Any], Awaitable[None]] | None = None,
        flush: Callable[[], Awaitable[None]] | None = None,
        notify: Callable[[OwnerNotice], Awaitable[None]] | None = None,
        deliver: Callable[[Sequence[Any]], Awaitable[None]] | None = None,
        watches: Sequence[ChannelWatch] = (),
    ) -> None:
        self._announce = announce
        self._flush = flush
        self._notify = notify
        self._deliver = deliver
        self._watches = tuple(watches)
        self.notices: list[OwnerNotice] = []
        self.flushes = 0
        self.store_changes = 0
        self.catalogue_refreshes = 0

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


def recording_channels(**routes: Any) -> OwnerChannels:
    """`OwnerChannels` over one `RecordingChannel` built from `routes`."""
    return OwnerChannels((RecordingChannel(**routes),))


__all__ = [
    "BindingNotice",
    "PermissionNotice",
    "RecordingChannel",
    "RestartNotice",
    "ScreenCheckResolved",
    "recording_channels",
]
