"""The application's one rule for answering an ask, over a store that holds one session."""

from __future__ import annotations

from datetime import UTC, datetime

from remote_agents.application.ask_answers import AskAnswering
from remote_agents.application.reconcile import SessionLocks
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionRecord,
    SessionState,
)

AGENT = ProfileId("some-agent")


class AskStore:
    def __init__(self, state: SessionState = SessionState.RUNNING) -> None:
        self.state = state
        self.claimed: set[str] = set()

    async def get(self, session_id):
        return SessionRecord(
            session_id,
            ProjectId("p" * 24),
            AGENT,
            SessionDisplayIdentity("Demo", "Agent", "regular", 1),
            self.state,
            datetime(2026, 12, 23, tzinfo=UTC),
        )

    async def claim_idempotency_key(self, key: str) -> bool:
        if key in self.claimed:
            return False
        self.claimed.add(key)
        return True


def ask_rule(agent: object | None, store: AskStore | None = None) -> AskAnswering:
    asks = {} if agent is None else {AGENT: agent}
    return AskAnswering(store or AskStore(), SessionLocks(), {}, asks)
