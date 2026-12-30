"""What asking an agent to compact its conversation can come to."""

from __future__ import annotations

import pytest

from remote_agents.ports.session_compact import CompactOutcome, CompactResult


def test_only_one_that_could_not_be_asked_says_why() -> None:
    assert CompactResult.unavailable("no_daemon") == CompactResult(
        CompactOutcome.UNAVAILABLE, "no_daemon"
    )
    for outcome in CompactOutcome:
        with pytest.raises(ValueError):
            CompactResult(outcome, None if outcome is CompactOutcome.UNAVAILABLE else "why")


def test_the_outcomes_are_these_four() -> None:
    """Each has its own sentence for the owner (`application.session_actions`)."""
    assert {each.name for each in CompactOutcome} == {
        "STARTED",
        "BUSY",
        "UNAVAILABLE",
        "UNCONFIRMED",
    }
