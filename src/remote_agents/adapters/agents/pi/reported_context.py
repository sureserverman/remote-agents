"""How full a Pi session's context is and what the session used, as Pi itself says both.

This project's extension writes Pi's own numbers into the session's folder (`extension.py`).
Unlike the footer (`context.py`) they are exact, and they are there when the footer is cut off or
covered. A pane that runs an earlier extension leaves no totals, or no file at all, and then the
footer is read.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.adapters.agents.pi.extension import CONTEXT_FILE
from remote_agents.adapters.agents.pi.message_route import INBOX_DIRECTORY
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend
from remote_agents.ports.message_inbox import MessageInboxes

_FIGURE_BYTES = 256
"""More than five numbers take."""


class ReportedContext:
    """What each session's extension last left of its context and its use."""

    def __init__(self, activity_directory: Path) -> None:
        self._inboxes = MessageInboxes(activity_directory / INBOX_DIRECTORY)

    def read(self, session_id: SessionId) -> AgentUsage:
        """Either figure with when it was written, and empty when there is none to believe.

        However old it is: through the first step of a turn Pi itself still states the last count.
        After a compaction it states no context, and what the session used stands alone.
        """
        left = self._left(session_id)
        if left is None:
            return AgentUsage()
        text, written = left
        try:
            figures = json.loads(text)
        except (ValueError, RecursionError):
            return AgentUsage()
        if not isinstance(figures, dict):
            return AgentUsage()
        context, spend = _context(figures), _spend(figures)
        if context is None and spend is None:
            return AgentUsage()
        return AgentUsage(context, observed_at=written, spend=spend)

    def _left(self, session_id: SessionId) -> tuple[bytes, datetime] | None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with self._inboxes.opened(session_id) as inbox, contextlib.suppress(OSError):
            if inbox is None:
                return None
            file = os.open(CONTEXT_FILE, flags, dir_fd=inbox)
            try:
                about = os.fstat(file)
                private = stat.S_ISREG(about.st_mode) and stat.S_IMODE(about.st_mode) == 0o600
                if private and about.st_uid == os.getuid():
                    return os.read(file, _FIGURE_BYTES), datetime.fromtimestamp(about.st_mtime, UTC)
            finally:
                os.close(file)
        return None


def _context(figures: dict[str, object]) -> ContextWindow | None:
    tokens, window = figures.get("tokens"), figures.get("window")
    if type(tokens) is int and type(window) is int:
        with contextlib.suppress(ValueError):
            return ContextWindow(tokens, window)
    return None


def _spend(figures: dict[str, object]) -> SessionSpend | None:
    read, written, cost = (figures.get(key) for key in ("input", "output", "cost"))
    if type(read) is int and type(written) is int and type(cost) in (int, float) and read + written:
        with contextlib.suppress(ValueError, OverflowError):
            return SessionSpend(read, written, float(cost) or None)
    return None
