"""Antigravity has no live mode stepper: its permission pages save to its own settings."""

from __future__ import annotations

from pathlib import Path

from remote_agents.application.permission_apply import permission_inspection_fact
from remote_agents.domain.profiles import PermissionPreset


def test_antigravity_has_no_mode_steps_module_or_live_declaration() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    (agent,) = (d for d in provider_descriptors() if str(d.profile_id) == "agy")
    assert agent.live_permissions is None
    vertical = Path(__file__).resolve().parents[5] / "src/remote_agents/adapters/agents/agy"
    assert not (vertical / "mode_steps.py").exists()


def test_antigravitys_session_page_says_to_change_it_in_the_pane() -> None:
    fact = permission_inspection_fact(
        PermissionPreset.ASK,
        None,
        changes_live=False,
        agent_label="Antigravity",
    )
    assert fact == ("Launch permissions: Ask me (requested at launch); change it in the pane")
    unknown = permission_inspection_fact(
        None,
        None,
        changes_live=False,
        agent_label="Antigravity",
    )
    assert unknown == "Launch permissions: not known until changed; change it in the pane"
