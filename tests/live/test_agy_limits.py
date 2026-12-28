"""Opt-in: the real `agy usage` answers through the switch that the Settings row writes.

It spends no quota and starts no session. The switch is turned on in a throwaway config, never in
the owner's.
"""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from agy_drill import QuotaLow, share_left

from remote_agents.adapters.agents.agy import descriptor
from remote_agents.adapters.agents.agy.limits_source import LIMITS_SOURCE
from remote_agents.composition.limits_source import limits_switch_from_config
from remote_agents.ports.agent_usage import LimitsNote

pytestmark = pytest.mark.live_acceptance

LOGS = Path.home() / ".gemini" / "antigravity-cli" / "log"


def test_the_real_program_says_what_is_spent_and_when_it_resets(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if shutil.which("agy") is None:
        pytest.skip("BLOCKED: agy is not installed")
    try:
        left = share_left()
    except QuotaLow as low:
        pytest.skip(f"BLOCKED: {low}")
    config = tmp_path / "config.toml"
    config.write_text("[limits]\n", encoding="utf-8")
    usage = descriptor(limits_switch=limits_switch_from_config(config)(LIMITS_SOURCE)).usage
    assert usage.limits().note is LimitsNote.OFF

    config.write_text('[limits]\nagy_limits_source = "usage-command"\n', encoding="utf-8")
    logs = set(LOGS.iterdir())
    answer = usage.limits()

    assert answer.absence is None, f"no reading: {answer.absence}, {answer.note}"
    (week,) = answer.windows
    assert week.label == "week" and abs(week.used_percent - (1 - left) * 100) < 1
    assert week.resets_at is not None and week.resets_at > datetime.now(UTC)
    assert set(LOGS.iterdir()) == logs, "a read every minute must leave nothing behind"
