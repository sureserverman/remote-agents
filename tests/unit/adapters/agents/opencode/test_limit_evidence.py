"""OpenCode stop evidence stays honest: no measured screen, no terminal-failure claim.

The account route can name a full window when its own live reading says so; that is the only
OpenCode limit evidence admitted here. Retry text, an interruption, a quoted limit sentence or
an unmeasured screen never becomes an inferred quota stop.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.hooks import HOOK_LICENCE
from remote_agents.application.limit_stops import LimitScreenWatcher, classify
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.agent_activity import ActivityKind, LimitHit
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, UsageWindow

OPENCODE = ProfileId("opencode")
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
RESET = NOW + timedelta(hours=1)


def test_opencode_claims_no_inferred_limit_stop_and_has_no_measured_limit_screen() -> None:
    provider = descriptor()
    assert provider.limit_screen is None
    assert ActivityKind.LIMIT_REACHED not in HOOK_LICENCE.reports
    events = HOOK_LICENCE.events
    assert events["session.execution.failed"].kind is None
    assert events["session.execution.interrupted"].kind is ActivityKind.INTERRUPTED
    assert all(licence.kind is not ActivityKind.LIMIT_REACHED for licence in events.values())


def test_a_full_live_opencode_account_window_names_the_stop_and_its_reset() -> None:
    reading = AgentLimits(
        OPENCODE,
        (
            UsageWindow("rolling", 100.0, RESET),
            UsageWindow("weekly", 40.0, RESET + timedelta(days=2)),
        ),
        observed_at=NOW,
        stale_source="OpenCode API",
        live=True,
    )

    assert classify(reading, None, now=NOW) == LimitHit("rolling", RESET)


def test_a_near_full_stale_or_absent_opencode_reading_names_no_stop() -> None:
    near_full = AgentLimits(
        OPENCODE,
        (UsageWindow("rolling", 99.4, RESET),),
        observed_at=NOW,
        stale_source="OpenCode API",
        live=True,
    )
    stale = AgentLimits(
        OPENCODE,
        (UsageWindow("rolling", 100.0, RESET),),
        observed_at=NOW - timedelta(minutes=40),
        stale_source="OpenCode API",
        live=True,
    )
    absent = AgentLimits(OPENCODE, absence=LimitsAbsence.UNREADABLE)

    for reading in (near_full, stale, absent):
        assert classify(reading, None, now=NOW) == LimitHit(None, None)


async def test_quoted_limit_text_in_an_opencode_pane_never_creates_an_inferred_stop() -> None:
    from types import SimpleNamespace

    from remote_agents.adapters.agents.registry import profile_limit_screens
    from remote_agents.domain.models import SessionState

    record = SimpleNamespace(
        session_id=SessionId.new(),
        profile_id=OPENCODE,
        state=SessionState.RUNNING,
    )

    class Store:
        async def list(self, states):
            return [record] if SessionState.RUNNING in states else []

    async def capture(_session_id):
        raise AssertionError("OpenCode has no measured limit screen and must not be read")

    watcher = LimitScreenWatcher(
        Store(),  # type: ignore[arg-type]
        capture,
        profile_limit_screens(),
        reported={"opencode": HOOK_LICENCE.reports},
    )

    assert await watcher.poll() == ()


def test_the_local_reader_does_not_claim_plan_limits() -> None:
    from remote_agents.adapters.agents.opencode.usage import OpenCodeUsageReader

    assert OpenCodeUsageReader(database=None).limits().absence is LimitsAbsence.NOT_REPORTED
    assert ActivityKind.LIMIT_REACHED not in HOOK_LICENCE.reports
