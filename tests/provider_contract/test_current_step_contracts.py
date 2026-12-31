"""An agent that tells its steps declares where they come from, and one that declares it does.

What each agent says as it works was measured in docs/acceptance-codex-live-items.md,
docs/acceptance-opencode-live-steps.md, docs/acceptance-pi-live-steps.md and
docs/acceptance-claude-live-steps.md.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents import agy, claude, codex, cursor, opencode, pi
from remote_agents.adapters.agents.registry import profiles_telling_steps, provider_descriptors
from remote_agents.ports.provider_descriptor import ProviderDescriptor

#: Whoever writes a step names one of these: the store, the folder a generated file writes in, or
#: the events that a hook of its own hears for it.
_WRITERS = ("FileCurrentSteps", "STEPS_DIRECTORY", "CurrentStep(", "STEP_EVENTS")


def _package(descriptor: ProviderDescriptor) -> Path:
    (package,) = [
        Path(vertical.__file__).parent
        for vertical in (agy, claude, codex, cursor, opencode, pi)
        if vertical.descriptor().profile_id == descriptor.profile_id
    ]
    return package


def _writes_steps(package: Path) -> bool:
    return any(
        name in path.read_text(encoding="utf-8")
        for path in package.rglob("*.py")
        for name in _WRITERS
    )


def test_a_vertical_that_writes_steps_declares_its_source(descriptor: ProviderDescriptor) -> None:
    assert _writes_steps(_package(descriptor)) is bool(descriptor.step_source), (
        "`step_source` says in words what names this agent's steps; it is empty exactly for one "
        "whose package writes none"
    )


@pytest.mark.parametrize("name", _WRITERS)
def test_an_undeclared_writer_is_found(tmp_path: Path, name: str) -> None:
    (tmp_path / "deep").mkdir()
    (tmp_path / "deep" / "plugin.py").write_text(f"x = '{name}'\n", encoding="utf-8")
    assert _writes_steps(tmp_path)
    (tmp_path / "deep" / "plugin.py").write_text("x = 1\n", encoding="utf-8")
    assert not _writes_steps(tmp_path)


def test_only_a_declared_source_is_read() -> None:
    declared = {str(d.profile_id) for d in provider_descriptors() if d.step_source}
    assert profiles_telling_steps(provider_descriptors()) == declared
