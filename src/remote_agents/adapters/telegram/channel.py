"""The Telegram bot as an owner channel of `serve` (ARCH-08).

A wrapper, and only a wrapper. Each notice goes to the notifier that took the same call before
channels existed, with the same arguments; each notifier keeps its held list, its flood gate
and its wording (DEC-044), and `ActivityNotifier` is reached through `deliver` unchanged
(DEC-049). The trust question (DEC-047) and the early-reset news (DEC-097) are passes this
channel owns, so they are handed to the engine as watches to be clocked, not as notices.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime

from remote_agents.adapters.telegram.ask_notice import request_markup
from remote_agents.adapters.telegram.service import PrivateBotBoundary, run_private_bot
from remote_agents.application.owner_channel import (
    BindingNotice,
    ChannelWatch,
    OwnerNotice,
    PermissionNotice,
    RelayNotice,
    RestartNotice,
    ScreenCheckResolved,
)
from remote_agents.application.rollover import RolloverReport
from remote_agents.application.schedules import FireReport
from remote_agents.application.screen_checks import ScreenCheckAlert
from remote_agents.config import TelegramSecrets
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.agent_control import PendingPermission

_LOG = logging.getLogger(__name__)

#: How often the folder-trust question is looked for. Six times the activity cadence, and the
#: difference is what the two passes are waiting on. An activity report is news about work that
#: has already happened, so half a minute late is half a minute late. A trust question is a
#: session standing still until the owner answers it, and the owner asked for it to appear
#: "immediately" -- neither the 30 s activity poll nor the 60 s reconcile is that. The pass is
#: cheap: it reads the records it already has and touches Telegram only when something changed.
TRUST_POLL_SECONDS = 5.0
#: How often each provider is asked what its plan's windows now read. Sixty times the trust
#: cadence, and the gap is what the two are waiting on. A trust question is a session standing
#: still until the owner answers it. An early limits reset is not waiting on anybody: nothing
#: the owner does changes it, and the figures are already on the limits screen for whoever
#: looks. What the message buys is *knowing without looking*, and five minutes is soon enough for
#: that while costing one bounded read per provider per tick against a rate-limit endpoint.
#:
#: It is deliberately *not* compared to `EARLY_RESET_GRACE` here. An earlier version of this
#: comment called the period "comfortably wider" than that grace while the grace's own comment
#: claimed the reverse, and the two values are both five minutes, so neither statement was
#: true. The two numbers answer unrelated questions: this one is how often the figures are
#: asked for, and the grace is how far ahead of its published instant a wipe must be to count
#: as early. A scheduled rollover is silent whatever either of them is set to.
LIMITS_POLL_SECONDS = 300.0
#: How often the permission asks on standing notices are looked at. `AskBook` looks at one that
#: has waited long less often than this.
ASK_POLL_SECONDS = 5.0
#: How long the open sessions page may say a session waits after its question was answered.
WAITING_PAGE_SECONDS = 10.0

#: The notifiers whose pass also deletes the messages that are over, each with the clock the
#: engine's loop gave that pass before channels existed: the binding loop's three seconds, the
#: rollover loop's thirty, the screen check's hour. A flush runs a pass only when it holds
#: something, so these watches are what keeps the deletes on their own clocks.
_SWEEPS = (
    ("binding sweep", "binding_notifier", 3.0),
    ("rollover sweep", "rollover_notifier", 30.0),
    ("screen-check sweep", "screen_check_notifier", 3600.0),
)

#: The notifiers that hold a notice a send refused, in the order `flush` resends them.
_HOLDING = (
    "schedule_notifier",
    "rollover_notifier",
    "binding_notifier",
    "screen_check_notifier",
    "restart_notifier",
)


class TelegramChannel:
    """The owner's Telegram chat, as `serve` speaks to it."""

    name = "telegram"

    def __init__(
        self,
        boundary: PrivateBotBoundary,
        secrets: TelegramSecrets,
        *,
        runner: Callable[[TelegramSecrets, PrivateBotBoundary], Awaitable[None]] = run_private_bot,
        trust_interval: float = TRUST_POLL_SECONDS,
        limits_interval: float = LIMITS_POLL_SECONDS,
    ) -> None:
        self.boundary = boundary
        self._secrets = secrets
        self._runner = runner
        self._trust_interval = trust_interval
        self._limits_interval = limits_interval

    async def run(self) -> None:
        await self._runner(self._secrets, self.boundary)

    async def refresh_catalogue(self) -> None:
        await self.boundary.refresh_catalogue()

    async def store_changed(self) -> None:
        """Redraw the open sessions page, settling an owed redraw, then the schedules list.

        Nobody asked for these edits, so each half's failure is logged and costs the other half
        nothing -- as it did when the engine drew them itself.
        """
        try:
            if not await self.boundary.redraw_sessions_if_open():
                # A change the edit floor suppressed is owed rather than dropped, and paid here.
                await self.boundary.settle_owed_redraw()
        except Exception:
            _LOG.warning(
                "the sessions page could not be redrawn after a store change", exc_info=True
            )
        try:
            await self.boundary.redraw_schedules_if_open()
        except Exception:
            _LOG.warning(
                "the schedules list could not be redrawn after a store change", exc_info=True
            )

    async def deliver(self, activities: Sequence[AgentActivity]) -> None:
        await self.boundary.notifier.deliver(activities)

    async def notice(self, notice: OwnerNotice) -> None:
        boundary = self.boundary
        match notice:
            case FireReport():
                if (notifier := self._wired("schedule_notifier", notice)) is not None:
                    await notifier.notify(notice)
            case RolloverReport():
                if (notifier := self._wired("rollover_notifier", notice)) is not None:
                    await notifier.notify(notice)
            case ScreenCheckAlert():
                if (notifier := self._wired("screen_check_notifier", notice)) is not None:
                    await notifier.notify(notice)
            case ScreenCheckResolved(profile=profile):
                if (notifier := self._wired("screen_check_notifier", notice)) is not None:
                    await notifier.resolve(profile)
            case BindingNotice(record=record):
                if (notifier := self._wired("binding_notifier", notice)) is not None:
                    await notifier.notify(record)
            case PermissionNotice(record=record, reason=reason):
                if (notifier := self._wired("binding_notifier", notice)) is not None:
                    await notifier.notify_permissions(record, reason)
            case RestartNotice(reports=reports, unchecked=unchecked):
                if (notifier := self._wired("restart_notifier", notice)) is not None:
                    await notifier.notify(reports, unchecked)
            case RelayNotice(session_id=session_id, result=result):
                await boundary.announce_relayed(session_id, result)
            case _:
                _LOG.debug("the telegram channel takes no %s notice", type(notice).__name__)

    async def flush(self) -> None:
        """Resend what each notifier holds, and the queued-message notices a flood hold kept.

        A notifier holding nothing is left alone: its pass also deletes messages that are over,
        and that runs on its own clock (`_SWEEPS`), not on every loop that flushes."""
        for name in _HOLDING:
            notifier = self._notifier(name)
            if notifier is None or not notifier.pending:
                continue
            try:
                await notifier.pass_once()
            except Exception:
                _LOG.exception(
                    "a held %s notice could not be resent", name.removesuffix("_notifier")
                )
        try:
            await self.boundary.flush_relay_notices()
        except Exception:
            _LOG.exception("sending held queued-message notices failed")

    def watches(self) -> Sequence[ChannelWatch]:
        watches = [ChannelWatch("asks", ASK_POLL_SECONDS, self.boundary.notifier.refresh_asks)]
        if (trust := self._notifier("trust_notifier")) is not None:
            watches.append(ChannelWatch("trust", self._trust_interval, trust.pass_once))
        if (limits := self._notifier("limit_reset_notifier")) is not None:
            watches.append(ChannelWatch("early reset", self._limits_interval, limits.pass_once))
        watches.append(
            ChannelWatch("waiting page", WAITING_PAGE_SECONDS, self.boundary.redraw_while_waiting)
        )
        for watch_name, name, interval in _SWEEPS:
            if (notifier := self._notifier(name)) is not None:
                watches.append(ChannelWatch(watch_name, interval, notifier.pass_once))
        return tuple(watches)

    async def retire_line(
        self,
        session_id: str,
        kind: ActivityKind,
        *,
        observed_at: datetime,
        note: str | None = None,
    ) -> bool:
        """The activity notifier's own retirement of a standing-message line, unchanged."""
        return await self.boundary.notifier.retire_line(
            session_id, kind, observed_at=observed_at, note=note
        )

    async def line_settled(
        self, session_id: str, kind: ActivityKind, *, observed_at: datetime
    ) -> bool:
        return await self.boundary.notifier.line_settled(session_id, kind, observed_at=observed_at)

    def can_answer(self, ask: PendingPermission) -> bool:
        """Only what a message holds whole has buttons, on the notice and on the page."""
        return request_markup(ask) is not None

    def holding(self) -> bool:
        """Whether the restart notice is still held -- the one notice the engine's startup loop
        keeps flushing once a second until it is sent.

        Only that notice counts: it gives up after ten minutes, so the loop ends. A screen-check
        or queued-message notice never gives up, and every held notice is flushed by the
        activity pass anyway; counting them would retry once a second for a whole outage."""
        notifier = self._notifier("restart_notifier")
        return notifier is not None and bool(notifier.pending)

    def _notifier(self, name: str):
        """One of the boundary's optional notifiers, or None where this boundary has none."""
        return getattr(self.boundary, name, None)

    def _wired(self, name: str, notice: OwnerNotice):
        """The notifier that takes `notice`, or None -- and a debug line saying it was dropped."""
        notifier = self._notifier(name)
        if notifier is None:
            _LOG.debug("no %s is wired; the %s is dropped", name, type(notice).__name__)
        return notifier
