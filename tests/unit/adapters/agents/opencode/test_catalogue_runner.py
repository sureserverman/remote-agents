"""The catalogue command: private server, allow-listed environment, bounded in time.

BL-160 was a measurement, not a theory: an unqualified `session list` starts OpenCode's
machine-wide service on its fixed port and leaves it running, and in a private home it cannot
even start because the owner's service holds that port. BL-159 was the other half: the runner
handed the daemon's whole environment to a listing. Both are asserted here against the argv and
environment the runner actually passes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from remote_agents.adapters.agents import opencode
from remote_agents.adapters.agents.opencode import sessions as sessions_module
from remote_agents.adapters.agents.opencode.sessions import OpenCodeCliRunner


class FakeProcess:
    def __init__(self) -> None:
        self.returncode = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        return b"[]", b""

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode


def test_the_catalogue_runs_on_a_private_server_and_a_narrow_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, object] = {}

    async def fake_exec(*argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs.get("env")
        return FakeProcess()

    monkeypatch.setattr(sessions_module.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(
        sessions_module, "resolve_profile_executable", lambda _name, _home: Path("/tools/opencode")
    )
    monkeypatch.setenv("OPENCODE_SECRET", "planted")

    asyncio.run(OpenCodeCliRunner().list_sessions(5, tmp_path))

    argv = captured["argv"]
    assert isinstance(argv, tuple)
    assert "--standalone" in argv, "an unqualified list leaves the shared service running"
    assert argv[1] == "--standalone"
    environment = captured["env"]
    assert isinstance(environment, dict)
    assert "OPENCODE_SECRET" not in environment, "the daemon's environment is not the listing's"
    assert environment["PATH"].split(":")[0] == "/tools", "its own directory comes first"
