"""`ModeChanges` in memory, for a test that needs no second process to see a hold."""

from __future__ import annotations

from remote_agents.domain.models import SessionId
from remote_agents.ports.mode_changes import ModeChange


class HeldModes:
    def __init__(self) -> None:
        self.changes: dict[SessionId, ModeChange] = {}

    def held(self, session_id: SessionId) -> bool:
        return session_id in self.changes

    def read(self, session_id: SessionId) -> ModeChange | None:
        return self.changes.get(session_id)

    def begin(self, session_id: SessionId, change: ModeChange) -> bool:
        self.changes.setdefault(session_id, change)
        return True

    def replace(self, session_id: SessionId, change: ModeChange) -> bool:
        self.changes[session_id] = change
        return True

    def end(self, session_id: SessionId) -> bool:
        self.changes.pop(session_id, None)
        return True

    def sessions(self) -> tuple[SessionId, ...]:
        return tuple(self.changes)
