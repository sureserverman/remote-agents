"""Pi's usage read: a constant, honest "not reported"."""

from __future__ import annotations

from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, AgentUsage, LimitsAbsence, UsageQuery


class PiUsageReader:
    """Answer that Pi publishes no account limit, and keeps no context figure in a file.

    Pi signs in to whichever provider its owner chose, and says nothing of that account's plan. How
    full a running session is it draws in its footer (`context.py`). A real reader and not an
    omission: with none, both would read as a figure still to come (DEC-061).
    """

    profiles = frozenset({ProfileId("pi")})

    limits_profile = ProfileId("pi")

    def read(self, query: UsageQuery) -> AgentUsage:  # noqa: ARG002 - the answer is constant
        return AgentUsage()

    def limits(self) -> AgentLimits:
        return AgentLimits(self.limits_profile, absence=LimitsAbsence.NOT_REPORTED)
