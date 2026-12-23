"""What the owner reads when a graceful stop was not sent."""

from __future__ import annotations

import pytest

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.application.session_actions import _GRACEFUL_FAILURES
from remote_agents.ports.terminal import GENERATION_UNVERIFIED


@pytest.mark.parametrize("detail", sorted(set(_GRACEFUL_FAILURES) - {GENERATION_UNVERIFIED}))
def test_a_reason_any_agent_can_meet_names_none(detail: str) -> None:
    """An Antigravity page read "Grok Build's exit keys" (2026-12-23). Only a `cursor-agent`
    pane is ever unverified."""
    said = " ".join(_GRACEFUL_FAILURES[detail])
    assert [name for name in {*profile_names().values(), "Grok Build"} if name in said] == []
