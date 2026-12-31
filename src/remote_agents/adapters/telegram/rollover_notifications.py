"""The one message a failed rollover sends: which session, why in words, and that it was kept.

`🔁 <b>Rollover failed</b> · 6m`, the subject, then `The successor did not take over within 30
minutes. Predecessor preserved.` -- naming a successor left open where the failure left one, and,
for a stop that did not go through, that the successor has taken over and the stop is the owner's
to finish (force stop stays theirs, DEC-007). "Preserved" is said only where it is known. It ends
in `↗ Open #n` while the predecessor is still a session.

**At most once, never twice.** The pass tells at the terminal move, which the store makes once,
and the queue is in memory: a `serve` restart while a refused notice is held drops it, with no
journal line. The row's note ("rollover failed · predecessor preserved") is the standing
record. Only these two ends
are told (`notification_policy.rollover_told`, DEC-031): every other move, a completed rollover
above all, is the row's redraw (DEC-090).

The schedule notices' shape (`schedule_notifications.py`): a refused message is held and tried
again on the next tick, and given up with one journal line after `_GIVE_UP_AFTER`.

**A sent message deletes itself** once its rollover is resolved -- the session it names has
stopped, or a newer rollover of that session has opened -- or `NOTICE_LIFETIME` after it was
sent, whichever comes first. The row's note stays the standing record. **Escaped
here, once** (DEC-014): the project's name reaches a surface that parses HTML.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape

from telegram.constants import ParseMode

from remote_agents.adapters.telegram.expiring_notices import ExpiringMessages
from remote_agents.adapters.telegram.flood import FloodGate
from remote_agents.adapters.telegram.grammar import notice
from remote_agents.adapters.telegram.labels import MARKS, AgentIcons
from remote_agents.adapters.telegram.notifications import (
    attach_open,
    session_subject,
    unnumbered_subject,
)
from remote_agents.application.notification_policy import rollover_told
from remote_agents.application.relative_time import age_short
from remote_agents.application.rollover import (
    ADOPTION_PATIENCE,
    NOT_IDLE_PATIENCE,
    NOTE_PATIENCE,
    REQUEST_PATIENCE,
    STALE_NOTE_DETAIL,
    SUCCESSOR_LEFT_OPEN,
    TRUST_PATIENCE,
    RolloverReport,
)
from remote_agents.domain.cli_generation import launch_token
from remote_agents.domain.models import SessionRecord
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.callback_state import CallbackStatePort
from remote_agents.ports.expiring_notices import ExpiringNoticeStore
from remote_agents.ports.rollover_store import TRUST_UNANSWERED

_LOG = logging.getLogger(__name__)

#: How long a refused notice is tried again before it is given up, as the schedules' are.
_GIVE_UP_AFTER = timedelta(minutes=10)

#: How long a sent notice stays at most; the owner's choice, 2026-10-18.
NOTICE_LIFETIME = timedelta(hours=1)

#: The kind its sent messages are remembered under (`ports.expiring_notices`).
NOTICE_KIND = "rollover-failed"

_MINUTES_IDLE = int(NOT_IDLE_PATIENCE.total_seconds() // 60)
_MINUTES_ADOPT = int(ADOPTION_PATIENCE.total_seconds() // 60)
_HOURS_ASKED = int(REQUEST_PATIENCE.total_seconds() // 3600)
_HOURS_TRUST = int(TRUST_PATIENCE.total_seconds() // 3600)
_MINUTES_NOTE = int(NOTE_PATIENCE.total_seconds() // 60)


def _stale(detail: str | None) -> str:
    """`request-stale`'s words, naming the wait of its own case: a note found past its
    patience (its stored detail starts with `STALE_NOTE_DETAIL`) waited `NOTE_PATIENCE`; a
    press too old to type, or a row stored without a detail, waited `NOT_IDLE_PATIENCE`."""
    note = (detail or "").startswith(STALE_NOTE_DETAIL)
    minutes = int((NOTE_PATIENCE if note else NOT_IDLE_PATIENCE).total_seconds() // 60)
    return (
        f"the press, or the note the session wrote, was not acted on within {minutes}"
        " minutes, so no fresh session was started"
    )


#: Why a rollover failed, in words. A code missing here is shown as itself.
_WHY = {
    "predecessor-not-idle": f"the session was not idle for {_MINUTES_IDLE} minutes",
    "predecessor-gone": "the session stopped before its successor was up",
    "launch-failed": "the successor's launch failed, perhaps part-way; check its sessions",
    "successor-unknown": "a successor may have started unrecorded; check its sessions",
    "successor-untrusted": f"the successor was not trusted within {_HOURS_TRUST} hours",
    "successor-failed": "the successor failed or went away",
    "not-typed": "the handoff command was not typed into the successor",
    "binding-failed": "the successor's thread could not be bound, so its handoff would refuse",
    "permissions-failed": (
        "the successor's permissions could not be applied, so its work was not started"
    ),
    "adoption-timeout": f"the successor did not take over within {_MINUTES_ADOPT} minutes",
    "id-mismatch": "the successor was handed the wrong handoff",
    "no-ready": "the successor found no handoff to take over",
    "cwd-mismatch": "the successor started in another directory",
    "branch-mismatch": "the successor found the checkout on another branch",
    "plan-missing": "the successor could not find the plan",
    # Every other refusal the planning writer publishes, at either envelope version (R6).
    "manual-continuation": (
        "the successor's planning tools cannot take this handoff over; continue it by hand"
    ),
    "destination-metadata": "the handoff's destination could not be read",
    "destination-unavailable": "the destination checkout could not be opened",
    "destination-root": "the destination folder is not the top of its checkout",
    "master-metadata": "the master plan's details could not be read",
    "pending-master-gate": "a master plan gate is still open before the next sub-plan",
    "pending-subplan": "an earlier sub-plan is not finished yet",
    "ambiguous-destination": "more than one sub-plan could come next",
    "not-executable": "the chosen sub-plan cannot run now",
    "no-executable-work": "the plan has no work left to hand over",
    "run-not-runnable": "the plan's run is blocked, cancelled or failed",
    "plan-unreadable": "the plan file could not be read",
    "locator-mismatch": "the next task the handoff names is not an open task",
    "current-subplan": "the handoff named the wrong current sub-plan",
    "plan-metadata": "the plan's task details could not be read",
    "plan-mismatch": "the handoff names a different plan",
    "state-ownership": "the successor could not take over the plan's run",
    "stale-destination": "the handoff or its destination changed after it was written",
    "oversized-envelope": "the handoff file was too large to read",
    "session-mismatch": "the handoff was taken by the session that wrote it",
    "not-rollable": "this session cannot roll over",
    "no-handoff-root": "the project is not in a git checkout",
    "request-unwritten": "the request could not be handed to the workflow",
    "request-lost": "the request was gone before the workflow answered it",
    "request-unanswered": f"the workflow did not answer the request within {_HOURS_ASKED} hours",
    "note-unwritten": f"the session wrote no handoff note within {_MINUTES_NOTE} minutes",
    "note-refused": "what the session left as its handoff note is not a plain note file",
    # Two cases share the code: a press never typed, and a note written but first found past
    # its patience. Neither starts a session; only the first means nothing was typed. Each
    # names its own wait: `_stale` reads it from the stored detail when the notice is built.
    "request-stale": _stale(None),
}


#: A note rollover's own words where its step differs from a workflow's (BL-119): its request
#: is typed into the session itself, before any successor exists. Used only before then.
_WHY_NOTE = {
    "not-typed": "the request for a handoff note was not confirmed typed into the session",
    "no-handoff-root": "the note's folder could not be made in the session's folder",
    "predecessor-not-idle": (
        f"the session was not idle for {_MINUTES_IDLE} minutes, before or after its note"
    ),
}

#: Why the stop of a rollover's predecessor did not go through. No duration: the not-idle
#: refusal may be an instant one, judged under the stop's own key lock.
_WHY_STOP = {
    "predecessor-not-idle": "it was not idle when the stop was due",
    "not_idle": "it was not idle when the stop was due",
    "stop-unconfirmed": "the stop could not be confirmed; check the session",
    "graceful_timeout": "it did not exit in time",
    "composer_holds_text": "its input held text",
    "keys_busy": "something else was typing into it",
    "generation_unverified": "it was not verified that it runs Grok",
    "turn_running": "a turn was running",
    "agent_asking": "it was asking a question",
    "unknown_session": "its pane could not be found",
}

#: FAILED codes that end with the predecessor no longer running: "preserved" would be false.
_PREDECESSOR_NOT_KEPT = frozenset({"predecessor-gone"})

#: STOP_FAILED codes where the stop may have landed: the predecessor's fate is not known.
_STOP_MAY_HAVE_LANDED = frozenset({"stop-unconfirmed", "unknown_session"})


def _adds(detail: str | None, code: str) -> bool:
    """Whether a stored detail says more than its code's words: one naming only the code (a
    stop refused `graceful_timeout`) does not."""
    return bool(detail) and code not in (detail or "")


def _dialog(detail: str | None) -> bool:
    """Whether a `successor-untrusted` detail names a dialog only the owner may answer, rather
    than folder trust left unanswered (BL-146)."""
    return bool(detail) and detail != TRUST_UNANSWERED


def _sentence(why: str) -> str:
    """A reason's own words as a sentence: only its first letter and its final stop change."""
    return f"{why[:1].upper()}{why[1:]}" + ("" if why.endswith(".") else ".")


def rollover_message(
    report: RolloverReport, *, project_name: str, icons: AgentIcons = AgentIcons()
) -> str:
    """The notice for one ended rollover, or nothing for an end the policy does not tell."""
    rollover = report.rollover
    if not rollover_told(rollover.state):
        return ""
    if report.predecessor is None:
        # A session no longer stored has only its profile, and no number.
        agent = escape(launch_token(str(rollover.profile_id)))
        about = unnumbered_subject(icons, rollover.profile_id, project_name, agent)
    else:
        about = session_subject(icons, report.predecessor, project_name)
    mark = MARKS["session.rollover"].glyph
    age = age_short(rollover.updated_at)
    code = rollover.failure_code or ""
    if rollover.state is RolloverState.STOP_FAILED:
        why = _WHY_STOP.get(code, escape(code) or "the stop was not confirmed")
        if _adds(rollover.failure_detail, code):
            # What the pass saw, stored with the ending (R12).
            why = f"{why} ({escape(rollover.failure_detail or '')})"
        kept = "" if code in _STOP_MAY_HAVE_LANDED else " Predecessor preserved."
        words = (
            f"{_sentence(why)}{kept} Its successor has taken over: "
            "stop this session when it is done, or force stop it."
        )
        return notice(mark, "Rollover stop failed", about, words, age=age)
    # Only before a successor exists: from its launch on, a note rollover fails as a workflow's.
    asking = rollover.kind is RolloverKind.NOTE and rollover.successor_session_id is None
    words = _WHY_NOTE.get(code) if asking else None
    why = words or _WHY.get(code, escape(code) or "it did not complete")
    if code == "request-stale":
        why = _stale(rollover.failure_detail)
    if code != "successor-untrusted" and _adds(rollover.failure_detail, code):
        # What the pass saw, stored with the ending (R12): the code's words say what kind of
        # failure, the detail which one.
        why = f"{why} ({escape(rollover.failure_detail)})"
    if code == "successor-untrusted" and _dialog(rollover.failure_detail):
        # Held on a dialog only the owner may answer, which the detail names (BL-146).
        # The rollover has ended, so answering resumes nothing; say what is left to do, in the
        # runbook's words (Stage 3 gate).
        why = (
            f"the successor still waited on {escape(rollover.failure_detail)} "
            f"{_HOURS_TRUST} hours after it was first held; answer it in its pane or stop it, "
            "then ask again"
        )
    text = _sentence(why)
    if code not in _PREDECESSOR_NOT_KEPT:
        text = f"{text} Predecessor preserved."
    if code in SUCCESSOR_LEFT_OPEN and rollover.successor_session_id is not None:
        number = "" if report.successor is None else f" #{report.successor.display.sequence}"
        text = f"{text} Its successor{number} is still open: stop it if it is not needed."
    return notice(mark, "Rollover failed", about, text, age=age)


@dataclass
class _Held:
    report: RolloverReport
    """Worded at each try, so that the age it says is the one at sending."""
    rollover_id: str
    refused_since: datetime | None = None


class RolloverNotifier:
    """Send each failed rollover's message apart from the live view, holding a refused one.

    `ScheduleNotifier`'s shape, and the same one-sender rule: two drains reading the same head
    would send one message twice and drop the next.
    """

    def __init__(
        self,
        *,
        view: object,
        project_name: Callable[[str], str],
        flood: FloodGate | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        notices: ExpiringNoticeStore | None = None,
        settled: Callable[[str], Awaitable[bool]] | None = None,
        icons: AgentIcons = AgentIcons(),
        session: Callable[[str], Awaitable[SessionRecord | None]] | None = None,
        callbacks: CallbackStatePort | None = None,
        owner_user_id: int = 0,
    ) -> None:
        self._view = view
        self._icons = icons
        #: The session by id while it is still one, and what mints its Open button. Either one
        #: left out sends the notice without the button.
        self._session = session
        self._callbacks = callbacks
        self._owner_user_id = owner_user_id
        self._project_name = project_name
        self._flood = flood if flood is not None else FloodGate()
        self._messages = ExpiringMessages(
            view=view, kind=NOTICE_KIND, store=notices, flood=self._flood
        )
        #: Whether a rollover's notice is over before its lifetime, by rollover id
        #: (`application.rollover.rollover_notice_settled`). None removes by time alone.
        self._settled = settled
        self._now = now
        self._bot: object | None = None
        #: Messages not yet delivered, oldest first.
        self._pending: list[_Held] = []
        self._sending = asyncio.Lock()

    @property
    def pending(self) -> tuple[str, ...]:
        return tuple(self._text(held.report) for held in self._pending)

    def _text(self, report: RolloverReport) -> str:
        return rollover_message(
            report,
            project_name=self._project_name(str(report.rollover.project_id)),
            icons=self._icons,
        )

    def attach(self, bot: object) -> None:
        self._bot = bot

    async def notify(self, report: RolloverReport) -> None:
        """Queue the rollover's message and send what is outstanding. Never raises."""
        if self._text(report):
            self._pending.append(_Held(report, report.rollover.id))
        await self.pass_once()

    async def pass_once(self) -> None:
        """Send what is outstanding, oldest first, stopping at a flood hold or a refusal; then
        delete the sent notices that are resolved or due."""
        if self._bot is None:
            return
        async with self._sending:
            await self._send_pending()
            await self._messages.sweep(self._bot, self._now(), settled=self._settled)

    async def _send_pending(self) -> None:
        while self._pending:
            if self._flood.held():
                return
            held = self._pending[0]
            if self._settled is not None:
                try:
                    if await self._settled(held.rollover_id):
                        self._pending.remove(held)
                        continue
                except Exception:
                    _LOG.warning("holding a rollover notice until its subject can be checked")
                    return
            try:
                message_id = await self._view.send_apart(  # type: ignore[attr-defined]
                    self._bot, {"text": self._text(held.report), "parse_mode": ParseMode.HTML}
                )
            except Exception:
                now = self._now()
                held.refused_since = held.refused_since or now
                if now - held.refused_since >= _GIVE_UP_AFTER:
                    _LOG.warning("a rollover notice was refused for 10 minutes; dropped")
                    self._pending.remove(held)
                return
            self._pending.remove(held)
            await self._offer_open(held.report, message_id)
            await self._messages.sent(
                self._bot,
                message_id,
                subject=held.rollover_id,
                expires_at=self._now() + NOTICE_LIFETIME,
            )

    async def _offer_open(self, report: RolloverReport, message_id: int) -> None:
        predecessor = report.predecessor
        if predecessor is None or self._session is None or self._callbacks is None:
            return
        session_id = str(predecessor.session_id)
        try:
            if await self._session(session_id) is None:
                return
        except Exception:
            _LOG.warning("a rollover notice was sent without its Open session button")
            return
        await attach_open(
            self._bot,
            self._callbacks,
            owner_user_id=self._owner_user_id,
            chat_id=self._view.chat_id,  # type: ignore[attr-defined]
            session_id=session_id,
            number=predecessor.display.sequence,
            message_id=message_id,
        )
