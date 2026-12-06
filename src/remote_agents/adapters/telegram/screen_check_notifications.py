"""The one message saying an agent update changed a screen remote-agents can no longer read.

Sent apart from the live view, held until the bot attaches and retried each pass while Telegram
refuses it, like the unbound notice (`binding_notifications.py`). Remembered as an expiring
notice of kind `screen-check` whose subject is the agent's profile, with no deadline: it goes
when a later check of that agent reads PASS, or when a newer failure of it replaces it.
**Escaped here, once** (DEC-014): the agent's version string is the agent's own words.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape

from telegram.constants import ParseMode

from remote_agents.adapters.telegram.expiring_notices import ExpiringMessages
from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.application.screen_checks import ScreenCheckAlert, screen_check_notice
from remote_agents.ports.expiring_notices import ExpiringNoticeStore

_LOG = logging.getLogger(__name__)

KIND = "screen-check"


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
        self._messages = ExpiringMessages(view=view, kind=KIND, store=notices, flood=self._flood)
        self._now = now
        self._bot: object | None = None
        self._pending: dict[str, ScreenCheckAlert] = {}
        self._resolved: set[str] = set()
        self._sending = asyncio.Lock()

    def attach(self, bot: object) -> None:
        self._bot = bot

    async def notify(self, alert: ScreenCheckAlert) -> None:
        """Hold `alert` for its agent, replacing one still held, and send what can be sent."""
        self._resolved.discard(alert.profile)
        self._pending[alert.profile] = alert
        await self.pass_once()

    async def resolve(self, profile: str) -> None:
        """The agent reads again: drop its held alert, and delete its standing message."""
        self._pending.pop(profile, None)
        self._resolved.add(profile)
        await self.pass_once()

    async def _settled(self, profile: str) -> bool:
        return profile in self._resolved

    async def pass_once(self) -> None:
        """Delete resolved messages, then send what is held, stopping at a refusal. Never raises."""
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
                    subject=profile,
                    expires_at=datetime.max.replace(tzinfo=UTC),
                )
