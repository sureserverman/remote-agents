"""A pane stuck on a question that is gone, and reopening it in the same conversation.

An agent whose turns run in a server can lose a question its pane still draws: measured on
OpenCode 2.5.1, interrupting a turn that waits on an approval ends the turn and the request, and
the approval stays on screen for good. No key is safe there. A key may answer what the owner
cannot see, or start something new. So nothing is ever typed into such a pane. The way out is to
close it and open the same conversation again, which keeps everything but an unsent draft.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from enum import StrEnum

from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import ProfileId, SessionId, SessionRecord, SessionState
from remote_agents.ports.agent_control import AgentControl
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.terminal import (
    FOLDER_UNAVAILABLE,
    INVALID_INTENT,
    SERVER_UNAVAILABLE,
    WORKTREE_REMOVED,
    TerminalPort,
)

_LOG = logging.getLogger(__name__)

BETWEEN_LOOKS_SECONDS = 2.0
"""A pane draws an answered question for a moment longer, so one look proves nothing."""

#: The terminal's answers that mean it refused before it touched the pane.
_UNTOUCHED = frozenset({FOLDER_UNAVAILABLE, INVALID_INTENT, SERVER_UNAVAILABLE, WORKTREE_REMOVED})

STUCK_PANE = (
    "This pane is stuck: it shows a question that is no longer waiting, and no turn is running. "
    "Nothing can be typed into it. Reconnect closes the pane and opens the same conversation again."
)
"""What a surface says beside the Reconnect row."""

RECONNECT_WARNING = (
    "The pane closes and reopens in the same conversation. Any text typed there but not sent is "
    "lost."
)
"""What the owner agrees to."""


class ReconnectOutcome(StrEnum):
    """What came of one confirmed Reconnect."""

    RECONNECTED = "reconnected"
    NOT_RUNNING = "not-running"
    NOT_STUCK = "not-stuck"
    UNKNOWN = "unknown"
    NOT_CLOSED = "not-closed"
    FAILED = "failed"


_SENTENCES = {
    ReconnectOutcome.RECONNECTED: "Reconnected. The pane is open in the same conversation.",
    ReconnectOutcome.NOT_RUNNING: "The session is not running, so its pane was left as it is.",
    ReconnectOutcome.NOT_STUCK: (
        "The pane is not stuck any more: a question is waiting, a turn is running, or the screen "
        "moved on. It was left as it is. Refresh the session to see it."
    ),
    ReconnectOutcome.UNKNOWN: (
        "Whether the pane is stuck could not be read, so it was left as it is."
    ),
    ReconnectOutcome.NOT_CLOSED: (
        "The conversation could not be reopened, so the pane was left as it is. Its folder or its "
        "agent's server may be unavailable."
    ),
    ReconnectOutcome.FAILED: (
        "The agent was started again, but its pane did not become ready. The conversation is kept. "
        "Refresh the session; if its pane is gone, resume the conversation from the resume list."
    ),
}


def reconnect_sentence(outcome: ReconnectOutcome) -> str:
    """The shared outcome sentence, so both surfaces report a press the same way."""
    return _SENTENCES[outcome]


def pane_is_stale(dialog: bool | None, asking: bool | None, working: bool | None) -> bool | None:
    """Whether a screen shows a question nothing is behind. None when that cannot be told.

    Any one plain answer against it settles it, whatever else could not be read.
    """
    if dialog is False or asking is True or working is True:
        return False
    if dialog is None or asking is None or working is None:
        return None
    return True


async def reconnect_offered(reconnect: object | None, record: SessionRecord) -> bool:
    """Whether a surface may offer Reconnect now. Total: a failed read never costs the detail."""
    if reconnect is None or record.state is not SessionState.RUNNING:
        return False
    try:
        return await reconnect.stale(record.session_id) is True
    except Exception:
        _LOG.debug("whether the pane is stuck could not be read", exc_info=True)
        return False


class PaneReconnect:
    """Tell a stuck pane from a waiting one, and reopen it when the owner asks."""

    def __init__(
        self,
        sessions: SessionStore,
        terminal: TerminalPort,
        locks: SessionLocks,
        controls: Mapping[ProfileId, AgentControl],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._sessions = sessions
        self._terminal = terminal
        self._locks = locks
        self._controls = controls
        self._sleep = sleep

    async def stale(self, session_id: SessionId) -> bool:
        """Whether this session's pane is stuck. False on any doubt, which offers nothing."""
        record = await self._sessions.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return False
        return await self._verdict(record) is True

    async def reconnect(self, session_id: SessionId) -> ReconnectOutcome:
        """Close this one pane and open its conversation again, if it is still stuck.

        Checked again under the session's lock: the offer is older than the press. The session
        keeps its record, its name, its server and its conversation.
        """
        async with self._locks.operation(), self._locks.for_session(session_id):
            record = await self._sessions.get(session_id)
            if record is None or record.state is not SessionState.RUNNING:
                return ReconnectOutcome.NOT_RUNNING
            verdict = await self._verdict(record)
            if verdict is not True:
                return ReconnectOutcome.UNKNOWN if verdict is None else ReconnectOutcome.NOT_STUCK
            try:
                return await self._reopen(record)
            except Exception:
                _LOG.exception("reopening the pane of %s failed", session_id)
                return ReconnectOutcome.FAILED

    async def _reopen(self, record: SessionRecord) -> ReconnectOutcome:
        session_id = record.session_id
        opened = await self._terminal.reopen(session_id, record.project_id, record.profile_id)
        if opened.live:
            return ReconnectOutcome.RECONNECTED
        if opened.detail in _UNTOUCHED:
            return ReconnectOutcome.NOT_CLOSED
        if opened.detail == "launch_failed":
            left = await self._terminal.inspect(session_id)
            if left is not None and left.live:
                return ReconnectOutcome.NOT_CLOSED
        return ReconnectOutcome.FAILED

    async def _verdict(self, record: SessionRecord) -> bool | None:
        first = await self._look(record)
        if first is not True:
            return first
        await self._sleep(BETWEEN_LOOKS_SECONDS)
        return await self._look(record)

    async def _look(self, record: SessionRecord) -> bool | None:
        control = self._controls.get(record.profile_id)
        if control is None:
            return None
        session_id = record.session_id
        try:
            # The screen first: a request that arrives after it can only make this say "waiting".
            dialog = await self._terminal.shows_dialog(session_id)
            if dialog is False:
                return False
            asking, working = await control.asking(session_id), await control.working(session_id)
        except Exception:
            _LOG.exception("could not read whether the pane of %s is stuck", session_id)
            return None
        return pane_is_stale(dialog, asking, working)
