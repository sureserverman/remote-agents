"""The one way a message reaches an agent: its declared route, and the pane's paste otherwise.

Every sender calls `MessageDelivery.send` -- the owner's relay, the nudges after a restart and a
lifted limit, a rollover successor's first line, a schedule's first prompt -- and none chooses.

- **An agent that declares no route is pasted into**, exactly as before (DEC-099).
- **A route that is not ready is known to be unusable before anything is sent**, so the message is
  pasted, with every guard the paste has.
- **Once the route was asked to send, the paste is tried only on the route's own word that nothing
  left** (`RouteUnusable`). A send that raises anything else, or does not answer in time, may have
  arrived, so it is UNCONFIRMED: a double submit is worse than a lost message.
- **A `/` message is always pasted.** Only the pane reads it as a command. A `!` message is
  refused, as the paste refuses it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from uuid import uuid4

from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.message_route import MessageRoute, RouteUnusable
from remote_agents.ports.prompt_rules import prompt_text, text_refusal
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason, TerminalPort

_LOG = logging.getLogger(__name__)

READY_BOUND = 5.0
"""Seconds a route has to say whether it can be used."""
SEND_BOUND = 15.0
"""Seconds a route has to answer a send. With `READY_BOUND` no longer than one paste, and far
inside `CLAIM_ABANDONED_AFTER`."""
TURN_BOUND = READY_BOUND + SEND_BOUND
"""Seconds a second sender waits for the one before it: as long as a route can take to answer."""


class MessageDelivery:
    """Chooses between an agent's route and the paste. One instance serves every sender."""

    def __init__(
        self,
        terminal: TerminalPort,
        routes: Mapping[ProfileId, MessageRoute] | None = None,
        *,
        mode_changing: Callable[[SessionId], bool] | None = None,
        ready_bound: float = READY_BOUND,
        send_bound: float = SEND_BOUND,
        turn_bound: float = TURN_BOUND,
    ) -> None:
        self._terminal = terminal
        self._routes = dict(routes or {})
        self._mode_changing = mode_changing
        self._ready_bound = ready_bound
        self._send_bound = send_bound
        self._turn_bound = turn_bound
        self._turns: dict[SessionId, asyncio.Lock] = {}

    async def send(self, session_id: SessionId, text: str) -> PromptDelivery:
        """Deliver one message, once. The signature and answers are `TerminalPort.send_prompt`'s."""
        if not self._routes:
            return await self._terminal.send_prompt(session_id, text)
        route = await self._route_of(session_id)
        if route is None:
            return await self._terminal.send_prompt(session_id, text)
        refusal = text_refusal(text)
        if refusal is not None:
            return PromptDelivery(PromptOutcome.REFUSED, refusal)
        cleaned = prompt_text(text)
        turn = self._turns.setdefault(session_id, asyncio.Lock())
        try:
            await asyncio.wait_for(turn.acquire(), self._turn_bound)
        except TimeoutError:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
        try:
            # One message at a time, as the pane's key lock has it for the paste. Two senders at
            # once would both find the session idle, and the second message would land in the turn
            # the first one starts.
            if cleaned.startswith("/") or not await self._is_ready(route, session_id):
                return await self._terminal.send_prompt(session_id, text)
            if self._mode_changing is not None and self._mode_changing(session_id):
                return PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)
            try:
                return await self._send_by(route, session_id, cleaned)
            except RouteUnusable as closed:
                _LOG.info("the message to %s is typed: its route closed (%s)", session_id, closed)
                return await self._terminal.send_prompt(session_id, text)
        finally:
            turn.release()

    async def route_words(self, session_id: SessionId) -> str | None:
        """How the agent's own route carries a message, in the route's words; None when it is not
        ready. A menu open over the input is not seen: only a send meets it."""
        route = await self._route_of(session_id)
        if route is None or await self._closed(route, session_id) is not None:
            return None
        return route.words

    async def _route_of(self, session_id: SessionId) -> MessageRoute | None:
        """The route of the agent in this session's live pane, or None.

        A server can outlive the pane: a turn started there would run where nobody sees it. So a
        session with no live pane has no route, and the paste refuses it with its own reason.
        """
        observation = await self._terminal.inspect(session_id)
        if observation is None or not observation.live or observation.profile_id is None:
            return None
        return self._routes.get(observation.profile_id)

    async def _is_ready(self, route: MessageRoute, session_id: SessionId) -> bool:
        closed = await self._closed(route, session_id)
        if closed is not None:
            _LOG.info("the message to %s is typed: its route is %s", session_id, closed)
        return closed is None

    async def _closed(self, route: MessageRoute, session_id: SessionId) -> str | None:
        """Why the route cannot be used now, or None when it is ready."""
        try:
            state = await asyncio.wait_for(route.ready(session_id), self._ready_bound)
        except Exception:
            _LOG.exception("could not ask %s's message route whether it is ready", session_id)
            return "unreadable"
        return state.reason

    async def _send_by(
        self, route: MessageRoute, session_id: SessionId, text: str
    ) -> PromptDelivery:
        try:
            delivery = await asyncio.wait_for(
                route.send(session_id, text, token=uuid4().hex), self._send_bound
            )
        except RouteUnusable:
            raise
        except Exception:
            _LOG.exception("the message route of %s did not say what became of it", session_id)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
        if delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TURN_RUNNING)
        return delivery
