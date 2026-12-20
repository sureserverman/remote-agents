"""The one message saying an agent update changed a screen remote-agents can no longer read.

Sent apart from the live view, held until the bot attaches and retried each pass while Telegram
refuses it, like the unbound notice (`binding_notifications.py`). Remembered as an expiring
notice of kind `screen-check` with no deadline, whose subject is the check it reports:
`<profile>@<agent version>@<remote-agents version>`. The pass offers a standing failure again on
every pass, and one already remembered under its subject is not sent twice, so a notice a
restart lost before it was sent still reaches the owner and one that was sent is not repeated.
It goes when a later check of that agent reads PASS, or when a failure of another version
replaces it. **Escaped here, once** (DEC-014): the agent's version string is the agent's own words.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape

from telegram.constants import ParseMode

from remote_agents.adapters.telegram.expiring_notices import (
    ExpiringMessages,
    InMemoryExpiringNoticeStore,
)
from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.application.screen_checks import ScreenCheckAlert, screen_check_notice
from remote_agents.ports.expiring_notices import ExpiringNoticeStore

_LOG = logging.getLogger(__name__)

KIND = "screen-check"


def _subject(alert: ScreenCheckAlert) -> str:
    return f"{alert.profile}@{alert.version}@{alert.own_version}"


def _profile(subject: str) -> str:
    return subject.split("@", 1)[0]


class ScreenCheckNotifier:
    def __init__(
        self,
        *,
        view: object,
        notices: ExpiringNoticeStore | None = None,
        flood: FloodGate | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._view = view
        self._flood = flood if flood is not None else FloodGate()
        self._store = notices if notices is not None else InMemoryExpiringNoticeStore()
        self._messages = ExpiringMessages(
            view=view, kind=KIND, store=self._store, flood=self._flood
        )
        self._now = now
        self._bot: object | None = None
        self._pending: dict[str, ScreenCheckAlert] = {}
        #: The subjects whose messages are over: their agent read again, or failed anew.
        self._over: set[str] = set()
        self._resolved: set[str] = set()
        self._sending = asyncio.Lock()

    @property
    def pending(self) -> tuple[str, ...]:
        """The profiles whose alert is held, not yet sent."""
        return tuple(self._pending)

    def attach(self, bot: object) -> None:
        self._bot = bot

    async def notify(self, alert: ScreenCheckAlert) -> None:
        """Hold `alert` unless its check is already told, and send what can be sent.

        Offered on every pass for a standing failure; told once."""
        subject = _subject(alert)
        self._resolved.discard(alert.profile)
        self._over.discard(subject)
        try:
            standing = await self._store.standing(KIND)
        except Exception:
            # Nothing is known about what was already sent, so nothing is sent: the pass offers
            # a standing failure again next hour, and is told once the store reads.
            _LOG.warning("the screen-check notices could not be read; nothing sent this pass")
            return
        if any(notice.subject == subject for notice in standing):
            return
        for notice in standing:
            if _profile(notice.subject) == alert.profile:
                self._over.add(notice.subject)
        self._pending[alert.profile] = alert
        await self.pass_once()

    async def resolve(self, profile: str) -> None:
        """The agent reads again: drop its held alert, and delete its standing message."""
        self._pending.pop(profile, None)
        self._resolved.add(profile)
        await self.pass_once()

    async def _settled(self, subject: str) -> bool:
        return subject in self._over or _profile(subject) in self._resolved

    async def pass_once(self) -> None:
        """Delete messages that are over, then send what is held, stopping at a refusal.

        Never raises."""
        if self._bot is None:
            return
        async with self._sending:
            await self._messages.sweep(self._bot, self._now(), settled=self._settled)
            for profile, alert in tuple(self._pending.items()):
                if self._flood.held():
                    return
                try:
                    message_id = await self._view.send_apart(  # type: ignore[attr-defined]
                        self._bot,
                        {"text": escape(screen_check_notice(alert)), "parse_mode": ParseMode.HTML},
                    )
                except Exception:
                    _LOG.warning("the screen-check notice for %s was refused; held", profile)
                    return
                self._pending.pop(profile, None)
                await self._messages.sent(
                    self._bot,
                    message_id,
                    subject=_subject(alert),
                    expires_at=datetime.max.replace(tzinfo=UTC),
                )
