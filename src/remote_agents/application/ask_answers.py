"""The one rule for answering an agent's ask, for every agent and both surfaces.

An ask is answered only by the owner's press, only while it still waits, only as it was shown and
only once. An adapter reads an ask and carries an answer; whether to is decided here.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256

from remote_agents.application.ask_text import ASK_TEXT_LIMIT, ask_words, whole_request
from remote_agents.application.reconcile import SessionLocks
from remote_agents.application.session_form import takes_answer
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_control import (
    AgentControl,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
)
from remote_agents.ports.ask_answer import (
    AskAnswers,
    AskDelivery,
    AskUnreadable,
    SeveralAsks,
)
from remote_agents.ports.session_store import SessionStore

_LOG = logging.getLogger(__name__)


class AskOutcome(StrEnum):
    """What came of one press."""

    ANSWERED = "answered"
    GONE = "gone"
    """The ask was answered elsewhere, ended, or was replaced by another. Nothing was sent."""
    REPEATED = "repeated"
    """An answer to this ask was already tried from here. Nothing was sent now."""
    UNREACHABLE = "unreachable"
    """The agent could not be asked. Nothing was sent; the ask may be tried again."""
    NOT_SENT = "not-sent"
    """The one try did not reach the agent. The ask still waits, and only the pane answers it."""
    UNCONFIRMED = "unconfirmed"
    """The answer went out and the agent was not seen to take it. It may have."""
    REFUSED = "refused"
    """The ask cannot be shown whole, so it is not answered from here."""


@dataclass(frozen=True, slots=True)
class AskReading:
    """What a session waits on now. `readable` False means that could not be told."""

    pending: PendingPermission | None
    readable: bool = True
    question: PendingForm | None = None
    """The agent's own question, where it was looked for and no permission is asked."""


def shown_whole(ask: PendingPermission) -> str | None:
    """The ask's own text when a surface can show all of it, else None: then it is not answered."""
    words = ask_words(ask)
    return words.text if words is not None and words.whole else None


def out_of_sight(now: PendingPermission | None, shown: PendingPermission | None) -> bool:
    """Whether the ask that waits is the one that was shown, no longer to be read whole: its card
    does not fit a pane that was made smaller."""
    return (
        now is not None
        and shown is not None
        and now != shown
        and bool(now.generation)
        and (now.generation, now.request_id) == (shown.generation, shown.request_id)
        and not (now.resources or now.touches)
    )


class AskAnswering:
    """Reads and answers asks for the sessions whose agent declares a way to."""

    def __init__(
        self,
        store: SessionStore,
        locks: SessionLocks,
        controls: Mapping[ProfileId, AgentControl],
        asks: Mapping[ProfileId, AskAnswers],
    ) -> None:
        self._store = store
        self._locks = locks
        self._controls = controls
        self._asks = asks

    async def look(
        self, session_id: SessionId, *, shown: PendingPermission | None = None
    ) -> AskReading:
        """The ask that waits now, or the agent's own question when there is none. `shown` as in
        `read`."""
        reading = await self.read(session_id, shown=shown)
        if reading.pending is not None or not reading.readable:
            return reading
        try:
            return replace(reading, question=await self._form(session_id))
        except Exception:
            return replace(reading, readable=False)

    async def read(
        self,
        session_id: SessionId,
        *,
        served: bool = False,
        shown: PendingPermission | None = None,
    ) -> AskReading:
        """The ask that waits now. Read at call time, never kept: it ends with its answer.
        `served` leaves out an ask that lives in its pane alone. `shown` is the ask the owner
        pressed: while it waits it is the one that is read, whatever was asked since."""
        agent = await self._agent(session_id)
        if agent is None or (served and agent not in self._controls.values() and not agent.served):
            return AskReading(None)
        try:
            return await self._reading(session_id, agent, shown)
        except AskUnreadable:
            return AskReading(None, readable=False)
        except Exception as error:  # by its type alone: its words may hold the request's
            _LOG.warning(
                "reading the pending permission for %s failed: %s",
                session_id,
                type(error).__name__,
            )
            return AskReading(None, readable=False)

    async def answer(
        self, session_id: SessionId, expected: PendingPermission, answer: PermissionAnswer
    ) -> AskOutcome:
        """Give `expected`, the ask as it was shown, one answer. Never retried."""
        if (
            not expected.generation
            or shown_whole(expected) is None
            or (
                answer is PermissionAnswer.ALWAYS
                and whole_request(expected.save, ASK_TEXT_LIMIT) is None
            )
        ):
            return AskOutcome.REFUSED
        async with self._locks.for_session(session_id):
            agent = await self._agent(session_id)
            if agent is None:
                return AskOutcome.GONE
            now = await self.read(session_id, shown=expected)
            if not now.readable or out_of_sight(now.pending, expected):
                return AskOutcome.UNREACHABLE
            if now.pending != expected:
                return AskOutcome.GONE
            sent = await self._send_once(
                session_id,
                (True, expected.generation, expected.request_id),
                lambda: agent.answer_permission(
                    session_id, expected.request_id, answer, expected=expected
                ),
            )
            if sent is not AskOutcome.NOT_SENT:
                return sent
            after = await self.read(session_id, shown=expected)
            settled = after.readable and after.pending != expected
            return AskOutcome.GONE if settled else AskOutcome.NOT_SENT

    async def read_form(self, session_id: SessionId) -> PendingForm | None:
        """The agent's own question that waits now. None for one that could not be read, too."""
        try:
            return await self._form(session_id)
        except Exception:
            return None

    async def look_for_form(self, session_id: SessionId) -> AskReading:
        """`read_form` for a form that was shown, and whether it could be read at all."""
        try:
            agent = await self._agent(session_id)
            form = None if agent is None else await self._form_still(agent, session_id)
        except Exception as error:
            _LOG.warning(
                "reading the shown form for %s failed: %s", session_id, type(error).__name__
            )
            return AskReading(None, readable=False)
        return AskReading(None, question=form)

    async def _form_still(
        self, agent: AgentControl | AskAnswers, session_id: SessionId
    ) -> PendingForm | None:
        """The form that waits, by an agent that was seen to wait on one. A server control says
        None for "nothing" and for "could not be read" alike, so it is asked which: one lost
        request must not pass for the end of a question."""
        form = await agent.pending_form(session_id)
        if form is None and agent in self._controls.values():
            waits = await agent.asking(session_id)
            if waits is None:
                raise AskUnreadable("the server did not say whether a question waits")
            if waits:
                form = await agent.pending_form(session_id)
        return form

    async def _form(self, session_id: SessionId) -> PendingForm | None:
        try:
            agent = await self._agent(session_id)
            return None if agent is None else await agent.pending_form(session_id)
        except Exception as error:  # by its type alone: its words may hold the question's
            _LOG.warning(
                "reading the pending form for %s failed: %s", session_id, type(error).__name__
            )
            raise

    async def answer_form(
        self, session_id: SessionId, expected: PendingForm, answer: Mapping[str, str] | None
    ) -> AskOutcome:
        """Give `expected`, the form as it was shown, one answer; None dismisses it."""
        if not expected.generation or (answer is not None and not takes_answer(expected, answer)):
            return AskOutcome.REFUSED
        async with self._locks.for_session(session_id):
            agent = await self._agent(session_id)
            if agent is None:
                return AskOutcome.GONE
            try:
                if await self._form_still(agent, session_id) != expected:
                    return AskOutcome.GONE
            except Exception as error:
                _LOG.warning(
                    "the form of %s could not be read: %s", session_id, type(error).__name__
                )
                return AskOutcome.UNREACHABLE
            sent = await self._send_once(
                session_id,
                (False, expected.generation, expected.form_id),
                lambda: self._give(agent, session_id, expected, answer),
            )
            if sent is not AskOutcome.NOT_SENT:
                return sent
            try:
                settled = await agent.pending_form(session_id) != expected
            except Exception:
                settled = False
            return AskOutcome.GONE if settled else AskOutcome.NOT_SENT

    async def _give(
        self,
        agent: AgentControl | AskAnswers,
        session_id: SessionId,
        form: PendingForm,
        answer: Mapping[str, str] | None,
    ) -> bool | AskDelivery:
        if answer is None and agent in self._controls.values():
            return await agent.cancel_form(session_id, form.form_id, expected=form)
        return await agent.answer_form(session_id, form.form_id, answer, expected=form)

    async def _send_once(
        self,
        session_id: SessionId,
        claim: tuple[bool, str, str],
        send: Callable[[], Awaitable[bool | AskDelivery]],
    ) -> AskOutcome:
        """What came of the one try. The claim is opaque, shared by every surface and every answer,
        and kept even when the agent's reply is lost: a second press must not settle what the first
        one did."""
        key = sha256(repr(claim).encode()).hexdigest()
        try:
            if not await self._store.claim_idempotency_key("ask:" + key):
                return AskOutcome.REPEATED
        except Exception:
            _LOG.exception("an answer for %s could not be claimed", session_id)
            return AskOutcome.UNREACHABLE
        try:
            sent = await send()
        except AskUnreadable:
            return AskOutcome.NOT_SENT
        except Exception:
            _LOG.warning("Could not confirm the decision for %s", session_id)
            return AskOutcome.UNCONFIRMED
        if sent is True or sent is AskDelivery.TAKEN:
            return AskOutcome.ANSWERED
        # A server control's False is any reply but a yes, a lost one included.
        return AskOutcome.NOT_SENT if sent is AskDelivery.NOT_SENT else AskOutcome.UNCONFIRMED

    async def _agent(self, session_id: SessionId) -> AgentControl | AskAnswers | None:
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        return self._controls.get(record.profile_id) or self._asks.get(record.profile_id)

    async def _reading(
        self,
        session_id: SessionId,
        agent: AgentControl | AskAnswers,
        shown: PendingPermission | None,
    ) -> AskReading:
        if shown is not None and isinstance(agent, SeveralAsks):
            still = await agent.waiting_permission(session_id, shown)
            if still is not None:
                return AskReading(still)
        pending = await agent.pending_permission(session_id)
        if pending is None and agent in self._controls.values():
            # A server control says None for "nothing" and for "could not be read" alike. True is
            # something else that waits: a form, or a subagent's ask, neither answered here.
            return AskReading(None, readable=await agent.asking(session_id) is not None)
        return AskReading(pending)
