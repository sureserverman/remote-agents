"""How full a Pi session's context is, as Pi itself says it.

This project's extension writes Pi's own two numbers into the session's folder (`extension.py`).
Unlike the footer (`context.py`) they are exact, and they are there when the footer is cut off or
covered. A pane that runs an earlier extension has no such file, and there the footer is read.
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
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_usage import ContextWindow
from remote_agents.ports.message_inbox import MessageInboxes

_FIGURE_BYTES = 256
"""More than two numbers take."""


class ReportedContext:
    """What each session's extension last left of its context."""

    def __init__(self, activity_directory: Path) -> None:
        self._inboxes = MessageInboxes(activity_directory / INBOX_DIRECTORY)
        self._markers = FileTurnMarkers(activity_directory)

    def read(self, session_id: SessionId) -> tuple[ContextWindow, datetime] | None:
        """The figure and when it was written, or None when there is none to believe.

        One from before the running turn began is not: the turn has added to it since. Each step
        of the turn writes a new one.
        """
        left = self._left(session_id)
        if left is None:
            return None
        text, written = left
        began = self._markers.started_at(str(session_id))
        if began is not None and written < began:
            return None
        with contextlib.suppress(ValueError, TypeError, KeyError):
            figure = json.loads(text)
            tokens, window = figure["tokens"], figure["window"]
            if type(tokens) is int and type(window) is int:
                return ContextWindow(tokens, window), written
        return None

    def _left(self, session_id: SessionId) -> tuple[bytes, datetime] | None:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with self._inboxes.opened(session_id) as inbox, contextlib.suppress(OSError):
            if inbox is None:
                return None
            with os.fdopen(os.open(CONTEXT_FILE, flags, dir_fd=inbox), "rb") as file:
                about = os.fstat(file.fileno())
                private = stat.S_ISREG(about.st_mode) and stat.S_IMODE(about.st_mode) == 0o600
                if private and about.st_uid == os.getuid():
                    text = file.read(_FIGURE_BYTES)
                    return text, datetime.fromtimestamp(about.st_mtime, UTC)
        return None
