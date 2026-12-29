"""End a Codex turn through the shared daemon, by the turn's own id.

Measured on 0.179.0 (`docs/acceptance-2026-12-21-codex-interrupt.md`): `thread/turns/list` names
the running turn of an active thread, and `turn/interrupt` answers once it has ended. The attached
pane draws `Conversation interrupted` and keeps its draft. Another turn's id is refused. No key is
sent, so a session off the daemon has nothing to end here.

The thread is the one the pane itself said it shows, else the conversation it resumed. While the
pane is still to be asked, nothing is addressed.
"""

from __future__ import annotations

from datetime import UTC, datetime

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
from remote_agents.domain.models import SessionId
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import InterruptOutcome, PresentConversation


class CodexTurnInterrupt:
    """`ports.turn_interrupt.TurnInterrupt`. The thread comes from `present_conversation`:
    the conversation the pane has proven, or none."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation

    async def running_turn(self, session_id: SessionId) -> datetime | None:
        running = await self._running(session_id)
        return None if running is None else running[2]

    async def interrupt_turn(self, session_id: SessionId, started: datetime) -> InterruptOutcome:
        running = await self._running(session_id)
        if running is None:
            return InterruptOutcome.ALREADY_DONE
        thread, turn, since = running
        if since != started:
            return InterruptOutcome.STALE
        try:
            await self._daemon.interrupt_turn(thread, turn)
        except ThreadPermissionsError:
            return InterruptOutcome.UNAVAILABLE
        return InterruptOutcome.INTERRUPTED

    async def _running(self, session_id: SessionId) -> tuple[str, str, datetime] | None:
        thread = await self._present_conversation(session_id)
        if thread is None:
            return None
        try:
            turn = await self._daemon.running_turn(thread)
        except ThreadPermissionsError as error:
            if error.not_loaded:
                return None
            raise
        if turn is None:
            return None
        identity, seconds = turn
        return thread, identity, datetime.fromtimestamp(seconds, UTC)
