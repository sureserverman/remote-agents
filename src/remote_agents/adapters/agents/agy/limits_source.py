"""Antigravity's limits, read only while the owner's switch says so.

The read starts the owner's own program, which calls Google with the owner's login, so it is
opt-in (DEC-061). The switch is asked on every account read, so turning it needs no restart. Only
the one value below reaches the program: any other, or a switch that cannot be read, is off, and
off starts nothing.

The switch is a callable the composition root hands in (DEC-046): an adapter may not import
`remote_agents.config`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from remote_agents.adapters.agents.agy.usage import PROFILE
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    LimitsNote,
    UsageQuery,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

#: The value that turns the read on; `config.AGY_LIMITS_SOURCES` holds the closed set.
USAGE_COMMAND = "usage-command"

#: One press moves it and asks nothing (DEC-169), so the label says what it runs and calls.
LIMITS_SOURCE = LimitsSourceSpec(
    title="Antigravity limits",
    labels={
        "off": "off",
        USAGE_COMMAND: "on (reads `agy usage`, which calls Google with your login)",
    },
    cycle=("off", USAGE_COMMAND),
    config_key="agy_limits_source",
    default="off",
    report={
        "off": "off",
        USAGE_COMMAND: "on (reads `agy usage`, which calls Google with your login)",
    },
)


class UsageReader(Protocol):
    def read(self, query: UsageQuery) -> AgentUsage: ...

    def limits(self) -> AgentLimits: ...


class AgyLimitsSource:
    """Route the account read by the switch; a session's read is not a question it bears on."""

    profiles = frozenset({PROFILE})

    limits_profile = PROFILE

    def __init__(self, read_switch: Callable[[], str] | None, reader: UsageReader) -> None:
        self._read_switch = read_switch
        self._reader = reader

    def read(self, query: UsageQuery) -> AgentUsage:
        return self._reader.read(query)

    def limits(self) -> AgentLimits:
        if self._chosen() == USAGE_COMMAND:
            return self._reader.limits()
        # With no switch wired there is nothing the owner could turn on.
        note = None if self._read_switch is None else LimitsNote.OFF
        return AgentLimits(PROFILE, absence=LimitsAbsence.NOT_REPORTED, note=note)

    def _chosen(self) -> str | None:
        if self._read_switch is None:
            return None
        try:
            return self._read_switch()
        except Exception:  # noqa: BLE001 -- a switch that cannot be read is off
            return None
