"""The one rule for answering an agent's permission ask, for every agent and both surfaces.

An ask is answered only by the owner's press, only while it still waits, only as it was shown and
only once. An adapter reads an ask and carries an answer; whether to is decided here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256

from remote_agents.application.ask_text import ASK_TEXT_LIMIT, whole_request
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_control import AgentControl, PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import AskAnswers, AskDelivery, AskUnreadable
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


def shown_whole(ask: PendingPermission) -> str | None:
    """The ask's own text when a surface can show all of it, else None: then it is not answered."""
    if ask.touches:
        return None  # no words for them yet
    return whole_request(ask.resources, ASK_TEXT_LIMIT)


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

    async def read(self, session_id: SessionId) -> AskReading:
        """The ask that waits now. Read at call time, never kept: it ends with its answer."""
        agent = await self._agent(session_id)
        if agent is None:
            return AskReading(None)
        try:
            return await self._reading(session_id, agent)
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
            now = await self.read(session_id)
            if not now.readable or out_of_sight(now.pending, expected):
                return AskOutcome.UNREACHABLE
            if now.pending != expected:
                return AskOutcome.GONE
            # An opaque claim, shared by every surface and both answers, and kept even when the
            # agent's reply is lost: a second press must not settle what the first one did.
            key = sha256(
                repr((True, expected.generation, expected.request_id)).encode()
            ).hexdigest()
            try:
                if not await self._store.claim_idempotency_key("ask:" + key):
                    return AskOutcome.REPEATED
            except Exception:
                _LOG.exception("an answer for %s could not be claimed", session_id)
                return AskOutcome.UNREACHABLE
            try:
                sent = await agent.answer_permission(
                    session_id, expected.request_id, answer, expected=expected
                )
            except AskUnreadable:
                sent = AskDelivery.NOT_SENT
            except Exception:
                _LOG.warning("Could not confirm the decision for %s", session_id)
                return AskOutcome.UNCONFIRMED
            if sent is True or sent is AskDelivery.TAKEN:
                return AskOutcome.ANSWERED
            if sent is not AskDelivery.NOT_SENT:
                # A server control's False is any reply but a yes, a lost one included.
                return AskOutcome.UNCONFIRMED
            after = await self.read(session_id)
            settled = after.readable and after.pending != expected
            return AskOutcome.GONE if settled else AskOutcome.NOT_SENT

    async def _agent(self, session_id: SessionId) -> AgentControl | AskAnswers | None:
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return None
        return self._controls.get(record.profile_id) or self._asks.get(record.profile_id)

    async def _reading(self, session_id: SessionId, agent: AgentControl | AskAnswers) -> AskReading:
        pending = await agent.pending_permission(session_id)
        if pending is None and agent in self._controls.values():
            # A server control says None for "nothing" and for "could not be read" alike. True is
            # something else that waits: a form, or a subagent's ask, neither answered here.
            return AskReading(None, readable=await agent.asking(session_id) is not None)
        return AskReading(pending)
