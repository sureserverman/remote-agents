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

    asyncio.run(OpenCodeCliRunner("opencode v2.5.1").list_sessions(5, tmp_path))

    argv = captured["argv"]
    assert isinstance(argv, tuple)
    assert "--standalone" in argv, "an unqualified list leaves the shared service running"
    assert argv[1] == "--standalone"
    environment = captured["env"]
    assert isinstance(environment, dict)
    assert "OPENCODE_SECRET" not in environment, "the daemon's environment is not the listing's"
    assert environment["PATH"].split(":")[0] == "/tools", "its own directory comes first"


class _HangingRunner:
    """A runner that never answers: the budget, not each folder, is what must bound it."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.calls = 0

    async def list_sessions(self, limit: int, directory: Path, *, timeout: float | None = None):
        self.calls += 1
        await asyncio.wait_for(asyncio.sleep(self.delay), timeout)
        return "[]"


def test_ten_hanging_folders_cost_one_budget(tmp_path: Path) -> None:
    from remote_agents.adapters.agents.opencode.sessions import OpenCodeSessionCatalogue
    from remote_agents.domain.models import ProjectId

    projects = {ProjectId(f"p{index}") for index in range(10)}
    paths = {}
    for index, project in enumerate(projects):
        folder = tmp_path / f"p{index}"
        folder.mkdir()
        paths[project] = folder
    runner = _HangingRunner(delay=1.0)
    catalogue = OpenCodeSessionCatalogue(paths, runner, budget_seconds=0.3)  # type: ignore[arg-type]

    started = __import__("time").monotonic()
    page = asyncio.run(
        catalogue.list_conversations(profile_id=None, project_id=None, page=1, page_size=5)
    )
    elapsed = __import__("time").monotonic() - started

    assert elapsed < 3.0, f"the read took {elapsed:.1f}s for one budget"
    assert page.unavailable_reason == "catalogue_unavailable"
    assert runner.calls < len(projects), "the budget stops the loop rather than each folder"


def test_v1_keeps_its_argv_and_an_unknown_generation_does_not_gain_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag belongs to v2. v1 has no such switch, and a version nobody probed is v1."""
    captured: list[tuple] = []

    async def fake_exec(*argv, **kwargs):
        captured.append(argv)
        return FakeProcess()

    monkeypatch.setattr(sessions_module.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(
        sessions_module, "resolve_profile_executable", lambda _name, _home: Path("/tools/opencode")
    )

    for version in ("opencode v1.18.32", None):
        asyncio.run(OpenCodeCliRunner(version).list_sessions(5, tmp_path))

    assert all("--standalone" not in argv for argv in captured), captured
