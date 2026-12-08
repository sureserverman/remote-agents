"""Opt-in native hook discovery on the explicitly selected Grok executable, without a model."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import (
    agent_event_command,
    default_settings_path,
    install_agent_hooks,
    remove_agent_hooks,
)

pytestmark = pytest.mark.live_acceptance


@pytest.mark.parametrize("override", [False, True])
def test_native_inspector_discovers_one_owned_hook_alongside_foreign_configs(tmp_path, override):
    selected = os.environ.get("REMOTE_AGENTS_GROK_BINARY")
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not selected:
        pytest.skip("requires live acceptance and an explicitly selected Grok binary")
    binary = Path(selected)
    assert binary.is_absolute() and binary.is_file()
    home = tmp_path / "empty home"
    workspace = tmp_path / "empty workspace"
    workspace.mkdir()
    env = {"HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8"}
    if override:
        env["GROK_HOME"] = str(tmp_path / "alternate grok home")
    for provider in ("cursor", "claude", "grok"):
        path = default_settings_path(home, provider=provider, environment=env)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        install_agent_hooks(path, provider=provider)
    legacy = default_settings_path(home, provider="cursor")
    claude = default_settings_path(home, provider="claude")
    before = [p.read_bytes() for p in (legacy, claude)]
    native = default_settings_path(home, provider="grok", environment=env)
    expected = agent_event_command(Path(sys.executable), provider="grok")

    def entries():
        result = subprocess.run(
            [binary, "inspect", "--json"],
            cwd=workspace,
            env=env,
            capture_output=True,
            timeout=20,
            check=True,
        )
        return json.loads(result.stdout)["hooks"]

    install_agent_hooks(native, provider="grok")
    hooks = entries()
    found = [h for h in hooks if h["target"] == expected]
    # One entry per event Grok's licence reads, in Grok's own spelling.
    assert sorted(h["event"] for h in found) == [
        "session_start",
        "stop",
        "stop_cancelled",
        "user_prompt_submit",
    ]
    assert {h["hookType"] for h in found} == {"command"}
    assert {Path(h["source"]["path"]) for h in found} == {native.parent}
    assert any(h.get("vendor") == "claude" for h in hooks)
    remove_agent_hooks(native, provider="grok")
    assert all(h["target"] != expected for h in entries())
    assert [p.read_bytes() for p in (legacy, claude)] == before
