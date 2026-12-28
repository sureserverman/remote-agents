"""Every agent declares live permission choices only where its own record allows them.

The four records were measured on the real programs; the descriptor is the declaration the
service reads. A record whose verdict is `saved to its settings` or `cannot be changed` allows
no live choice, and its vertical has no `mode_steps.py`; any other verdict measured a live change
and the vertical declares one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_DOCS = Path(__file__).resolve().parents[2] / "docs"
_RECORDS = {
    "opencode": _DOCS / "acceptance-opencode-live-permissions.md",
    "claude": _DOCS / "acceptance-claude-mode-steps.md",
    "cursor-agent": _DOCS / "acceptance-grok-mode-steps.md",
    "agy": _DOCS / "acceptance-agy-live-permissions.md",
}
_VERTICALS = {
    "opencode": "opencode",
    "claude": "claude",
    "cursor-agent": "cursor",
    "agy": "agy",
}
_NO_LIVE_VERDICTS = {"saved to its settings", "cannot be changed"}


def _verdicts(text: str) -> list[str]:
    return [line.strip() for line in re.findall(r"^Verdict: (.+)$", text, re.MULTILINE)]


@pytest.mark.parametrize("profile", list(_RECORDS), ids=str)
def test_each_agent_declares_live_choices_as_its_record_allows(profile: str) -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    text = _RECORDS[profile].read_text(encoding="utf-8")
    verdicts = _verdicts(text)
    assert verdicts, f"{_RECORDS[profile]} has no Verdict line"
    allows_live = not any(verdict in _NO_LIVE_VERDICTS for verdict in verdicts)
    (agent,) = (d for d in provider_descriptors() if str(d.profile_id) == profile)
    assert (agent.live_permissions is not None) is allows_live, (
        f"{profile}'s record says {verdicts!r}, so live_permissions must be "
        f"{'declared' if allows_live else 'None'}"
    )
    if not allows_live:
        vertical = (
            Path(__file__).resolve().parents[2] / "src" / "remote_agents" / "adapters" / "agents"
        )
        assert not (vertical / _VERTICALS[profile] / "mode_steps.py").exists(), (
            f"{profile} declares no live choice, so it has no mode stepper"
        )


def test_antigravity_declares_no_live_choices_over_its_saved_verdict() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    text = _RECORDS["agy"].read_text(encoding="utf-8")
    assert "Verdict: saved to its settings" in text
    (agent,) = (d for d in provider_descriptors() if str(d.profile_id) == "agy")
    assert agent.live_permissions is None
