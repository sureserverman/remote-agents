"""Pi's usage read: the context and the use its extension reported, and no account limits."""

from __future__ import annotations

from remote_agents.adapters.agents.pi.reported_context import ReportedContext
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.agent_usage import AgentLimits, AgentUsage, LimitsAbsence, UsageQuery


class PiUsageReader:
    """Answer what this project's extension left of a session, and that Pi publishes no limits.

    Pi signs in to whichever provider its owner chose, and says nothing of that account's plan. A
    session with no context to believe answers without one, and its footer is read instead
    (`context.py`). A real reader and not an omission: with none, both would read as a figure still
    to come (DEC-061).
    """

    profiles = frozenset({ProfileId("pi")})

    limits_profile = ProfileId("pi")

    def __init__(self, reported: ReportedContext | None = None) -> None:
        self._reported = reported

    def read(self, query: UsageQuery) -> AgentUsage:
        if self._reported is None or query.session_id is None:
            return AgentUsage()
        return self._reported.read(SessionId.parse(query.session_id))

    def limits(self) -> AgentLimits:
        return AgentLimits(self.limits_profile, absence=LimitsAbsence.NOT_REPORTED)
