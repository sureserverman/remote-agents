"""Relay an owner's message into a session: typed now, queued for later, or refused (DEC-099).

The owner's rulings, in order:
- **Typed now if the agent is idle.** The terminal decides that, from a fresh capture, and types
  only into an empty idle composer (`TerminalPort.send_prompt`).
- **Sent into the running turn if the agent is working and has a way to take it**
  (`MessageDelivery.steer`), and then not queued. A turn that ends in that moment took nothing, so
  the message is sent once more as a new one. Only a message the owner has just sent is steered: a
  waiting one was written for an earlier turn, and an automatic one waits for an idle session.
- **Queued if it is working without that way, or asking a question -- one message per session, the
  newest replacing an older one** -- and delivered after that session's next "finished" event, when
  the idle check runs again. Only those two are queued, because only they end in a "finished" event:
  a composer holding text, a screen not recognised, or another sender holding the keys can sit
  on an idle agent indefinitely, and a message queued behind one would fire hours later, out of
  context, on whatever turn next finished. Those are refused with their reason.
- **Queued too while the pane's permission mode is being changed**, for every agent that has one:
  the end of that change delivers it, so no "finished" event is needed.
- **Given back, not queued, when the session's permissions did not come back in time** after the
  agent's server restarted (BL-222). The message has waited for them already (`MessageDelivery`),
  and no "finished" event would send it later.
- **An agent with no "finished" event this project drains refuses rather than queues**, because
  nothing would ever deliver the message. Which agents those are is the composition's to say
  (`queues_for`), read off what each provider installs -- never a provider's name here.
- **An agent whose screen also reads busy over work that is no turn** -- a command of the owner's,
  a compaction -- queues only while a turn of its is on record (`busy_outside_a_turn`): that work
  ends in no "finished" event, so the message would wait for some later, unrelated turn.
- An unconfirmed delivery is never retried: a double submit is worse than an unconfirmed one. A
  retry interrupted mid-delivery -- the service stopping -- counts as unconfirmed, and so drops
  the message rather than leaving its claim to be taken again after a restart.
- A cancel or a newer message cannot stop a delivery already typing. The result says so
  (`overtaken`), so a surface never reports a cancelled message as simply sent.
- A question nothing is behind (`application.pane_reconnect`) is refused, not waited out: no
  turn runs there, so no "finished" event would deliver the message.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace

from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_control import TurnRunning, guarded_send
from remote_agents.ports.message_relay import RelayOutcome, RelayResult
from remote_agents.ports.queued_prompts import QueuedPrompt, QueuedPromptStore
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason, TerminalPort
from remote_agents.ports.turn_markers import TurnMarkers

_LOG = logging.getLogger(__name__)

WAITABLE: frozenset[PromptReason] = frozenset(
    {
        PromptReason.BUSY,
        PromptReason.BUSY_ON_SCREEN,
        PromptReason.TURN_RUNNING,
        PromptReason.DIALOG,
        PromptReason.MODE_CHANGING,
    }
)
"""The refusals a later event resolves -- the only ones worth queueing for: "finished", or for
`MODE_CHANGING` the end of the change, which the service tries the waiting message on."""

_WORKING: frozenset[PromptReason] = frozenset(
    {PromptReason.BUSY, PromptReason.BUSY_ON_SCREEN, PromptReason.TURN_RUNNING}
)
"""The refusals that a message for the running turn may answer. A question is none: the text would
be read beside its answer."""


class PromptRelay:
    """Send, queue or refuse an owner's message; deliver the waiting one on "finished"."""

    def __init__(
        self,
        terminal: TerminalPort,
        queue: QueuedPromptStore,
        sessions: SessionStore,
        *,
        queues_for: Callable[[ProfileId], bool],
        turn_markers: TurnMarkers | None = None,
        stuck: Callable[[SessionId], Awaitable[bool]] | None = None,
        turn_running: TurnRunning | None = None,
        busy_outside_a_turn: Callable[[ProfileId], bool] | None = None,
        delivery: MessageDelivery | None = None,
    ) -> None:
        self._terminal = terminal
        # With none given, a chooser with no routes: every message is pasted.
        self._delivery = MessageDelivery(terminal) if delivery is None else delivery
        self._queue = queue
        self._sessions = sessions
        self._queues_for = queues_for
        self._turn_markers = turn_markers
        self._stuck = stuck
        self._turn_running = turn_running
        self._busy_outside_a_turn = busy_outside_a_turn

    async def submit(self, session_id: SessionId, text: str) -> RelayResult:
        record = await self._sessions.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            self._queue.clear(str(session_id))
            return RelayResult(RelayOutcome.REFUSED, PromptReason.NOT_RUNNING)
        delivery = await self._send(session_id, text)
        if delivery.outcome is PromptOutcome.REFUSED and delivery.reason in _WORKING:
            steered = await self._delivery.steer(session_id, text)
            if steered.outcome is PromptOutcome.SENT:
                replaced = self._queue.cancel(str(session_id))
                return RelayResult(RelayOutcome.STEERED, replaced=replaced)
            if steered.reason is PromptReason.NO_TURN:
                delivery = await self._send(session_id, text)
            elif steered.outcome is PromptOutcome.UNCONFIRMED or steered.reason in (
                PromptReason.DIALOG,
                PromptReason.MODE_CHANGING,
            ):
                delivery = await self._unless_stuck(session_id, steered)
        if delivery.outcome is PromptOutcome.REFUSED:
            if delivery.reason is PromptReason.MODE_CHANGING or (
                delivery.reason in WAITABLE and self._will_finish(session_id, record.profile_id)
            ):
                replaced = self._queue.queue(str(session_id), text)
                return RelayResult(RelayOutcome.QUEUED, delivery.reason, replaced=replaced)
            return RelayResult(RelayOutcome.REFUSED, delivery.reason)
        # Sent, or pasted and unconfirmed: either way this newer message went to the pane, so
        # an older one still waiting must not fire after it (newest wins). The owner was told that
        # one would be sent, so the result says that it will not.
        replaced = self._queue.cancel(str(session_id))
        return replace(_result(delivery), replaced=replaced)

    def _will_finish(self, session_id: SessionId, profile_id: ProfileId) -> bool:
        """Whether a "finished" event is coming, for a message to go out on."""
        if not self._queues_for(profile_id):
            return False
        if self._busy_outside_a_turn is None or not self._busy_outside_a_turn(profile_id):
            return True
        markers = self._turn_markers
        return markers is not None and markers.started_at(str(session_id)) is not None

    async def retry(self, session_id: SessionId) -> RelayResult | None:
        prompt = self._queue.claim(str(session_id))
        if prompt is None:
            return None
        record = await self._sessions.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            self._queue.settle(prompt)
            return RelayResult(RelayOutcome.REFUSED, PromptReason.NOT_RUNNING)
        try:
            # Not waited for here: this runs inside the service's passes, which try again. The pass
            # can take a minute, and this message was promised (BL-222).
            delivery = (
                PromptDelivery(PromptOutcome.REFUSED, PromptReason.PRESET_PENDING)
                if await self._delivery.preset_pending(session_id)
                else await self._send(session_id, prompt.text)
            )
        except BaseException:
            # Cancelled mid-delivery (the service stopping on a deploy) or failed: it may have
            # been typed. Left claimed, it would be claimed again after `CLAIM_ABANDONED_AFTER`
            # and typed a second time -- and a double submit is worse than a lost one.
            self._queue.settle(prompt)
            raise
        if delivery.outcome is PromptOutcome.REFUSED and (
            delivery.reason in WAITABLE or delivery.reason is PromptReason.PRESET_PENDING
        ):
            # Still not idle: wait for the next "finished" -- unless the owner cancelled or
            # replaced it meanwhile, which `restore` answers by declining.
            self._queue.restore(prompt)
            return RelayResult(RelayOutcome.QUEUED, delivery.reason)
        settled = self._queue.settle(prompt)
        result = _result(delivery)
        if delivery.outcome is PromptOutcome.REFUSED:
            return result
        # Typed, and the row was no longer this claim's: the owner cancelled or replaced it
        # while it was being typed, too late to stop it.
        return replace(result, overtaken=not settled)

    async def _send(self, session_id: SessionId, text: str) -> PromptDelivery:
        if self._turn_running is not None:
            # Busy by the provider's own word while the screen reads idle (BL-166): waited out
            # like a busy screen, and typed on the turn's "finished". A screen that does not
            # read idle keeps its own refusal -- a dialog, a gone pane -- below.
            guarded = guarded_send(
                self._delivery.send, self._turn_running, self._terminal.pane_idle
            )
            delivery = await guarded(session_id, text)
        else:
            delivery = await self._delivery.send(session_id, text)
        return await self._unless_stuck(session_id, delivery)

    async def _unless_stuck(
        self, session_id: SessionId, delivery: PromptDelivery
    ) -> PromptDelivery:
        if (
            delivery.outcome is PromptOutcome.REFUSED
            and delivery.reason is PromptReason.DIALOG
            and await self._is_stuck(session_id)
        ):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.STUCK_PANE)
        return delivery

    async def _is_stuck(self, session_id: SessionId) -> bool:
        if self._stuck is None:
            return False
        try:
            return await self._stuck(session_id)
        except Exception:
            _LOG.exception("could not read whether the pane of %s is stuck", session_id)
            return False

    def cancel(self, session_id: SessionId) -> bool:
        return self._queue.cancel(str(session_id))

    def pending(self, session_id: SessionId) -> QueuedPrompt | None:
        return self._queue.pending(str(session_id))

    def waiting_sessions(self) -> tuple[SessionId, ...]:
        """Every session with a waiting message, for the fast check's activity wake (BL-185).
        A malformed stored row is skipped rather than failing every session's wake."""
        sessions: list[SessionId] = []
        for waiting in self._queue.waiting():
            try:
                sessions.append(SessionId.parse(waiting.session_id))
            except ValueError:
                continue
        return tuple(sessions)

    async def sweep(self) -> None:
        """Drop every waiting message, and every turn marker, whose session stopped, ended or is
        gone -- a marker left behind would only ever read a later session busy (DEC-104)."""
        for waiting in self._queue.waiting():
            try:
                session = SessionId.parse(waiting.session_id)
            except ValueError:
                continue
            record = await self._sessions.get(session)
            if record is None or record.state is not SessionState.RUNNING:
                self._queue.clear(waiting.session_id)
        if self._turn_markers is None:
            return
        for marked in self._turn_markers.sessions():
            try:
                record = await self._sessions.get(SessionId.parse(marked))
            except ValueError:
                record = None
            if record is None or record.state is not SessionState.RUNNING:
                self._turn_markers.end(marked)


def _result(delivery: PromptDelivery) -> RelayResult:
    outcome = {
        PromptOutcome.SENT: RelayOutcome.SENT,
        PromptOutcome.REFUSED: RelayOutcome.REFUSED,
        PromptOutcome.UNCONFIRMED: RelayOutcome.UNCONFIRMED,
    }[delivery.outcome]
    return RelayResult(outcome, delivery.reason)
