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
- **A message waits for the session's permissions** where a restarted server forgot them
  (`permission_apply.PresetInPlace`), before either way is tried and with no lock held. Not back
  in time, nothing is sent (BL-222).

`MessageDelivery.steer` is for the owner's relay alone: it puts a message into the turn that runs,
by a route that can, and never pastes. An unattended sender waits for an idle session instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Protocol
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

ALSO_MID_TURN = ", also while it works"
"""Said after a route's own words when it can put a message into the turn that runs."""

_CANNOT_STEER = PromptDelivery(PromptOutcome.REFUSED, PromptReason.CANNOT_STEER)
_KEYS_BUSY = PromptDelivery(PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
_MODE_CHANGING = PromptDelivery(PromptOutcome.REFUSED, PromptReason.MODE_CHANGING)


class _Send(Protocol):
    """`MessageRoute.send` or `.steer`."""

    def __call__(
        self, session_id: SessionId, text: str, *, token: str
    ) -> Awaitable[PromptDelivery]: ...


class _PresetMissing(Protocol):
    """`permission_apply.PresetInPlace`: why a message may not go yet, or None."""

    async def __call__(self, session_id: SessionId) -> PromptReason | None: ...

    async def now(self, session_id: SessionId) -> PromptReason | None: ...


class MessageDelivery:
    """Chooses between an agent's route and the paste. One instance serves every sender."""

    def __init__(
        self,
        terminal: TerminalPort,
        routes: Mapping[ProfileId, MessageRoute] | None = None,
        *,
        mode_changing: Callable[[SessionId], bool] | None = None,
        preset_missing: _PresetMissing | None = None,
        ready_bound: float = READY_BOUND,
        send_bound: float = SEND_BOUND,
        turn_bound: float = TURN_BOUND,
    ) -> None:
        self._terminal = terminal
        self._routes = dict(routes or {})
        self._mode_changing = mode_changing
        self._preset_missing = preset_missing
        self._ready_bound = ready_bound
        self._send_bound = send_bound
        self._turn_bound = turn_bound
        self._turns: dict[SessionId, asyncio.Lock] = {}

    async def send(self, session_id: SessionId, text: str) -> PromptDelivery:
        """Deliver one message, once. The signature and answers are `TerminalPort.send_prompt`'s."""
        if self._preset_missing is not None and text_refusal(text) is None:
            missing = await self._preset_missing(session_id)
            if missing is not None:
                return PromptDelivery(PromptOutcome.REFUSED, missing)
        if not self._routes:
            return await self._terminal.send_prompt(session_id, text)
        route = await self._route_of(session_id)
        if route is None:
            return await self._terminal.send_prompt(session_id, text)
        refusal = text_refusal(text)
        if refusal is not None:
            return PromptDelivery(PromptOutcome.REFUSED, refusal)
        cleaned = prompt_text(text)
        async with self.turn_of(session_id) as mine:
            if not mine:
                return _KEYS_BUSY
            if cleaned.startswith("/") or not await self._is_ready(route, session_id):
                return await self._terminal.send_prompt(session_id, text)
            if self._mode_is_changing(session_id):
                return _MODE_CHANGING
            try:
                return await self._send_by(route.send, session_id, cleaned)
            except RouteUnusable as closed:
                _LOG.info("the message to %s is typed: its route closed (%s)", session_id, closed)
                return await self._terminal.send_prompt(session_id, text)

    async def preset_pending(self, session_id: SessionId) -> bool:
        """Whether `send` would wait for the session's permissions now. Asked once, unwaited."""
        if self._preset_missing is None:
            return False
        return await self._preset_missing.now(session_id) is PromptReason.PRESET_PENDING

    async def steer(self, session_id: SessionId, text: str) -> PromptDelivery:
        """Put one message into the turn that runs, once, by the agent's route or not at all.

        `CANNOT_STEER` for every way there is none. `NO_TURN` when the turn is over: the message
        can then be sent as a new one."""
        refusal = text_refusal(text)
        if refusal is not None:
            return PromptDelivery(PromptOutcome.REFUSED, refusal)
        cleaned = prompt_text(text)
        route = await self._route_of(session_id) if self._routes else None
        if route is None or not route.steers or cleaned.startswith("/"):
            return _CANNOT_STEER
        async with self.turn_of(session_id) as mine:
            if not mine:
                return _KEYS_BUSY
            closed = await self._closed(route, session_id)
            if closed is None and self._mode_is_changing(session_id):
                return _MODE_CHANGING
            if closed is None:
                try:
                    return await self._send_by(route.steer, session_id, cleaned)
                except RouteUnusable as reason:
                    closed = str(reason)
            _LOG.info("the message to %s is not steered: its route is %s", session_id, closed)
            return _CANNOT_STEER

    @contextlib.asynccontextmanager
    async def turn_of(self, session_id: SessionId) -> AsyncIterator[bool]:
        """One message at a time, as the pane's key lock has it for the paste. Two senders at once
        would both find the session idle, and the second message would land in the turn the first
        one starts. False when the one before took too long.

        A compact takes its turn here too: it would end the turn a message starts (BL-226). Taken
        before a session's lock, never while holding one."""
        turn = self._turns.setdefault(session_id, asyncio.Lock())
        try:
            await asyncio.wait_for(turn.acquire(), self._turn_bound)
        except TimeoutError:
            yield False
            return
        try:
            yield True
        finally:
            turn.release()

    def _mode_is_changing(self, session_id: SessionId) -> bool:
        return self._mode_changing is not None and self._mode_changing(session_id)

    async def route_words(self, session_id: SessionId) -> str | None:
        """How the agent's own route carries a message, in the route's words; None when it is not
        ready. A menu open over the input is not seen: only a send meets it."""
        route = await self._route_of(session_id)
        if route is None or await self._closed(route, session_id) is not None:
            return None
        return f"{route.words}{ALSO_MID_TURN}" if route.steers else route.words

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

    async def _send_by(self, ask: _Send, session_id: SessionId, text: str) -> PromptDelivery:
        try:
            delivery = await asyncio.wait_for(
                ask(session_id, text, token=uuid4().hex), self._send_bound
            )
        except RouteUnusable:
            raise
        except Exception:
            _LOG.exception("the message route of %s did not say what became of it", session_id)
            return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
        if delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.TURN_RUNNING)
        return delivery
