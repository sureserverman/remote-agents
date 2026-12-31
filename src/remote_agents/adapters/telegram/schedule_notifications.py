"""The one message a schedule's fire sends: what happened, and why in words (DEC-010).

`⏰ <b>Scheduled run started</b>`, the subject -- and, where it did not, the reason: skipped for a
limit or a run still working, missed while the service was down, started with its message not
typed. (The word for what is typed is `message` in this package, DEC-075.) One message per
fire (DEC-031 as amended); whether a fire is told at all is
`notification_policy.schedule_told`, decided once.

**Escaped here, once** (DEC-014): the project's name and the agent's id reach a surface that
parses HTML, and the schedule's own fields are stored raw.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape

from telegram.constants import ParseMode

from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.adapters.telegram.grammar import notice
from remote_agents.adapters.telegram.labels import MARKS, AgentIcons
from remote_agents.adapters.telegram.notifications import (
    attach_open,
    session_subject,
    unnumbered_subject,
)
from remote_agents.application.notification_policy import schedule_told
from remote_agents.application.permission_apply import PERMISSIONS_HELD
from remote_agents.application.relative_time import span
from remote_agents.application.schedules import STARTUP_PATIENCE, FireOutcome, FireReport
from remote_agents.domain.cli_generation import launch_token
from remote_agents.domain.models import SessionRecord
from remote_agents.ports.callback_state import CallbackStatePort

_LOG = logging.getLogger(__name__)

#: How long a refused notice is tried again before it is given up. By time rather than by count,
#: since a fire is never detected twice: three refusals would be ninety seconds of outage at
#: this tick, and the notice would be gone for good.
_GIVE_UP_AFTER = timedelta(minutes=10)

_NOT_TYPED = {
    "dialog": "a dialog is open on the new session",
    "composing": "its composer already held text",
    "unconfirmed": "it may have arrived and was not seen to land; check it before sending again",
    "not_ready": f"the agent was not ready within {int(STARTUP_PATIENCE.total_seconds())} seconds",
    "unrecognised": "the new session's screen was not recognised",
    "shell": "it would run as a shell command",
    "no_composer": "this agent's composer cannot be read",
    "menu": "this agent's command menu cannot be read, so the / command was not typed",
    "empty": "it is empty",
    PERMISSIONS_HELD: "the new session's permissions could not be applied",
}
_NOT_STARTED = {
    "not_ready": "the agent did not become ready",
    "launch_error": "the launch failed",
    "folder_unavailable": "its project folder is unavailable",
    "server_permissions": "its server did not take the chosen permissions",
    "server_foreign_listener": "another program is using the port its shared service needs",
    "server_unreadable": "its server could not be started or verified",
    "server_state_unreadable": "the state or settings of its shared service could not be read",
    "server_conflict": "its conversation may still be running somewhere else",
}


def _sentence(why: str) -> str:
    """A reason's own words as a sentence: only its first letter and its final stop change."""
    return f"{why[:1].upper()}{why[1:]}" + ("" if why.endswith(".") else ".")


#: The outcomes that leave a session of this fire behind, which the notice names and opens.
_LEFT_A_SESSION = (FireOutcome.STARTED, FireOutcome.NOT_TYPED)


def schedule_message(
    report: FireReport,
    *,
    project_name: str,
    icons: AgentIcons = AgentIcons(),
    record: SessionRecord | None = None,
) -> str:
    """The notice for one fire, or nothing for a fire the policy does not tell.

    `record` is the session the fire started, while it is still one."""
    if not schedule_told(report.outcome):
        return ""
    profile = report.schedule.profile_id
    agent = escape(launch_token(str(profile)))
    about = (
        unnumbered_subject(icons, profile, project_name, agent)
        if record is None
        else session_subject(icons, record, project_name)
    )
    headline, why = _outcome_words(report, agent)
    return notice(
        MARKS["schedule"].glyph,
        f"Scheduled run {headline}",
        about,
        _sentence(why) if why else "",
    )


def _outcome_words(report: FireReport, agent: str) -> tuple[str, str]:
    """What the headline says became of the run, and why, as markup."""
    outcome = report.outcome
    if outcome is FireOutcome.STARTED:
        return "started", ""
    if outcome is FireOutcome.NOT_TYPED:
        if report.reason == "not_running":
            return "started", "its session ended before its message could be typed"
        why = _NOT_TYPED.get(report.reason or "", "it could not be typed")
        return "started", f"its message was not typed — {why}; the session is open"
    if outcome is FireOutcome.LAUNCH_FAILED:
        why = _NOT_STARTED.get(report.reason or "", "the launch failed")
        if report.detail:
            why = f"{why}: {escape(report.detail)}"
        return "did not start", why
    if outcome is FireOutcome.MISSED:
        late = span(int(report.late_by.total_seconds())) if report.late_by else "too"
        return "missed", f"the service was down at its time ({late} late)"
    if outcome is FireOutcome.SKIPPED_LIMIT:
        return "skipped", f"{agent} is at its usage limit"
    if outcome is FireOutcome.SKIPPED_PREVIOUS:
        return "skipped", "its previous run is still working"
    if outcome is FireOutcome.DUPLICATE:
        return (
            "may have started",
            "it may have started before a restart, and its message was not typed — "
            "check its sessions",
        )
    raise AssertionError(f"no wording for {outcome!r}")


@dataclass
class _Held:
    text: str
    record: SessionRecord | None = None
    """The session its `↗ Open #n` leads to."""
    refused_since: datetime | None = None


class ScheduleNotifier:
    """Send each fire's message apart from the live view, holding one a refusal kept back.

    The limit-reset notifier's shape: a message that could not be sent is held and tried again
    on the next pass, and given up, with one journal line, once it has been refused for
    `_GIVE_UP_AFTER`. **One sender at a time**: fires typed side by side finish together, and
    two drains reading the same head would send one message twice and drop the next.
    """

    def __init__(
        self,
        *,
        view: object,
        project_name: Callable[[str], str],
        flood: FloodGate | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        icons: AgentIcons = AgentIcons(),
        session: Callable[[str], Awaitable[SessionRecord | None]] | None = None,
        callbacks: CallbackStatePort | None = None,
        owner_user_id: int = 0,
    ) -> None:
        self._view = view
        self._icons = icons
        #: The session by id while it is still one, and what mints its Open button.
        self._session = session
        self._callbacks = callbacks
        self._owner_user_id = owner_user_id
        self._project_name = project_name
        self._flood = flood if flood is not None else FloodGate()
        self._now = now
        self._bot: object | None = None
        #: Messages not yet delivered, oldest first.
        self._pending: list[_Held] = []
        self._sending = asyncio.Lock()

    @property
    def pending(self) -> tuple[str, ...]:
        return tuple(held.text for held in self._pending)

    def attach(self, bot: object) -> None:
        self._bot = bot

    async def notify(self, report: FireReport) -> None:
        """Queue the fire's message and send what is outstanding. Never raises."""
        record = await self._started(report)
        text = schedule_message(
            report,
            project_name=self._project_name(str(report.schedule.project_id)),
            icons=self._icons,
            record=record,
        )
        if text:
            self._pending.append(_Held(text, record))
        await self.pass_once()

    async def pass_once(self) -> None:
        """Send what is outstanding, oldest first, stopping at a flood hold or a refusal."""
        if self._bot is None:
            return
        async with self._sending:
            while self._pending:
                if self._flood.held():
                    return
                held = self._pending[0]
                try:
                    message_id = await self._view.send_apart(  # type: ignore[attr-defined]
                        self._bot, {"text": held.text, "parse_mode": ParseMode.HTML}
                    )
                except Exception:
                    now = self._now()
                    held.refused_since = held.refused_since or now
                    if now - held.refused_since >= _GIVE_UP_AFTER:
                        _LOG.warning("a schedule notice was refused for 10 minutes; dropped")
                        self._pending.remove(held)
                    return
                self._pending.remove(held)
                await self._offer_open(held.record, message_id)

    async def _started(self, report: FireReport) -> SessionRecord | None:
        if (
            report.outcome not in _LEFT_A_SESSION
            or report.session_id is None
            or self._session is None
        ):
            return None
        try:
            return await self._session(report.session_id)
        except Exception:
            _LOG.warning("a schedule notice could not name its session")
            return None

    async def _offer_open(self, record: SessionRecord | None, message_id: int) -> None:
        if record is None or self._callbacks is None:
            return
        await attach_open(
            self._bot,
            self._callbacks,
            owner_user_id=self._owner_user_id,
            chat_id=self._view.chat_id,  # type: ignore[attr-defined]
            session_id=str(record.session_id),
            number=record.display.sequence,
            message_id=message_id,
        )
