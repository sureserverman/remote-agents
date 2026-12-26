"""Antigravity's limits, read only while the owner's switch says so.

The read starts the owner's own program, which calls Google with the owner's login, so it is
opt-in (DEC-061). The switch is asked on every account read, so turning it needs no restart. Only
the one value below reaches the program: any other is off. A switch that cannot be read starts
nothing either, and reads `unreadable`: "off" would state what nobody read.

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
    row="Antigravity",
    labels={
        "off": "off",
        USAGE_COMMAND: "on (reads `agy usage`, which calls Google with your login)",
    },
    short={"off": "off", USAGE_COMMAND: "usage command"},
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
        if self._read_switch is None:
            # Nothing the owner could turn on.
            return AgentLimits(PROFILE, absence=LimitsAbsence.NOT_REPORTED)
        try:
            chosen = self._read_switch()
        except Exception:  # noqa: BLE001 -- a reader never takes a screen down
            return AgentLimits(PROFILE, absence=LimitsAbsence.UNREADABLE)
        if chosen == USAGE_COMMAND:
            return self._reader.limits()
        return AgentLimits(PROFILE, absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF)
