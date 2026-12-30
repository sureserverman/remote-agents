"""Whether an agent's activity can reach the service at all, told from its own settings."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import (
    default_settings_path,
    hooks_missing,
    install_agent_hooks,
    profiles_busy_outside_a_turn,
    profiles_marked_unreported,
    profiles_with_finished_events,
)


@pytest.fixture(autouse=True)
def _the_agents_own_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PI_CODING_AGENT_DIR", "CODEX_HOME", "GROK_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.mark.parametrize("profile", sorted(profiles_with_finished_events()))
def test_an_agent_with_none_of_our_hooks_reports_nothing(tmp_path: Path, profile: str) -> None:
    assert hooks_missing(profile, tmp_path)


def test_the_extension_put_in_place_ends_it_and_an_old_one_still_reports(tmp_path: Path) -> None:
    path = default_settings_path(tmp_path, provider="pi")
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    install_agent_hooks(path, provider="pi", activity_directory=spool)
    assert not hooks_missing("pi", tmp_path)

    path.write_text(path.read_text(encoding="utf-8") + "\n// older\n", encoding="utf-8")
    assert not hooks_missing("pi", tmp_path)


def test_an_antigravity_entry_that_runs_nothing_of_ours_reports_nothing(tmp_path: Path) -> None:
    path = default_settings_path(tmp_path, provider="agy")
    path.parent.mkdir(parents=True)
    install_agent_hooks(path, provider="agy")
    ours = json.loads(path.read_text("utf-8"))
    assert not hooks_missing("agy", tmp_path)
    changed = {**ours["remote-agents"], "PostToolUse": []}
    beside = {"remote-agents": {}, "mine": ours["remote-agents"]}
    for still in ({"remote-agents": changed}, beside):
        path.write_text(json.dumps(still), "utf-8")
        assert not hooks_missing("agy", tmp_path), still

    off = {**ours["remote-agents"], "enabled": False}
    for held in ({}, off, {"Stop": [{"type": "command", "command": "sh mine.sh"}]}, None):
        path.write_text(json.dumps({"remote-agents": held}), "utf-8")
        assert hooks_missing("agy", tmp_path), held
    path.write_text('{"remote-agents": ', "utf-8")
    assert hooks_missing("agy", tmp_path), "not JSON, so Antigravity runs none of it"
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert not hooks_missing("agy", tmp_path), "nobody looked"


def test_what_cannot_be_read_is_not_called_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", "relative/folder")
    assert not hooks_missing("pi", tmp_path)
    assert not hooks_missing("no-such-agent", tmp_path)


def test_which_agents_are_busy_over_more_than_a_turn_and_say_when_unreported() -> None:
    assert profiles_busy_outside_a_turn() == {"pi", "codex"}
    assert profiles_marked_unreported() == {"pi", "agy"}
