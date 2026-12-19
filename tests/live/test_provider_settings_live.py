"""Live drill: the real console's Settings draws each provider's declared rows (ARCH-10).

Headless, `tests/unit/adapters/tui/test_settings_screen.py` and the frontend contract prove
the screen draws `Backend.limits_sources` and `remote_control_defaults`. What they cannot show
is the real program composed the way production composes it -- `remote-agents tui` over a
real `config.toml` -- with every declared row present and the Claude limits row wired to the
file the selector reads.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). It touches nothing of the owner's: the private
tmux server is started with the throwaway `HOME` itself, so no pane it spawns can inherit
the owner's, and the test checks that the owner's `config.toml` is byte-identical afterwards.
It uses no bot token and starts no agent. The server is ended by its one session.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from pathlib import Path

import pytest

from remote_agents.domain.models import SessionId

_PYTHON = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "python3"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
#: Bold: what marks the highlighted option. Every row carries the screen's background code,
#: so a background match alone holds on all of them (the first draft of this drill pressed
#: the wrong row that way).
_BOLD = re.compile(r"\x1b\[(?:[0-9;]*;)?1m")

_ROWS = ("Claude Remote Control", "Claude limits source", "OpenCode limits", "Cursor limits")

_REGISTRY = """version: 1
projects:
  - path: {project}
    name: qualification
    area: infra
    enabled: true
    added: 2026-12-18
"""


def _throwaway_home(root: Path) -> Path:
    home = root / "home"
    project = home / "dev" / "infra" / "qualification"
    project.mkdir(parents=True)
    registry = home / "projects-registry.yaml"
    registry.write_text(_REGISTRY.format(project=project), encoding="utf-8")
    config = home / ".config" / "remote-agents"
    config.mkdir(parents=True)
    state = home / ".local" / "state" / "remote-agents"
    state.mkdir(parents=True)
    (config / "config.toml").write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\n'
        f'registry_path = "{registry}"\n'
        f'database_path = "{state / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    return home


async def _run(*argv: str, env: dict[str, str] | None = None) -> str:
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
    )
    out, err = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"{argv} failed: {err.decode()}")
    return out.decode()


async def _capture(socket: str, *, escapes: bool = False) -> list[str]:
    argv = ["tmux", "-L", socket, "capture-pane", "-p", "-t", "tui:"]
    if escapes:
        argv.insert(4, "-e")
    return (await _run(*argv)).splitlines()


async def _until(predicate, timeout: float, step: float = 0.5):
    deadline = time.monotonic() + timeout
    while True:
        result = await predicate()
        if result or time.monotonic() > deadline:
            return result
        await asyncio.sleep(step)


async def _key(socket: str, key: str) -> None:
    """One key, then settle: a batched send-keys drops keys during a Textual redraw."""
    await _run("tmux", "-L", socket, "send-keys", "-t", "tui:", key)
    await asyncio.sleep(0.6)


def _row(lines: list[str], title: str) -> str | None:
    return next((_ANSI.sub("", line) for line in lines if title in _ANSI.sub("", line)), None)


def _highlighted(lines: list[str], title: str) -> bool:
    return any(title in _ANSI.sub("", line) and _BOLD.search(line) for line in lines)


def _owner_config() -> bytes | None:
    path = Path.home() / ".config" / "remote-agents" / "config.toml"
    return path.read_bytes() if path.exists() else None


async def test_the_real_console_settings_draws_and_writes_the_declared_rows(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if shutil.which("tmux") is None:
        pytest.skip("BLOCKED: tmux is not installed")

    owner_before = _owner_config()
    home = _throwaway_home(tmp_path)
    config = home / ".config" / "remote-agents" / "config.toml"
    socket = f"remote-agents-test-{SessionId.new().value.hex}"
    server_env = {**os.environ, "HOME": str(home)}
    server_env.pop("TMUX", None)
    try:
        await _run(
            "tmux", "-L", socket, "new-session", "-d", "-s", "tui", "-x", "150", "-y", "50",
            "env", "-u", "TMUX", f"HOME={home}", str(_PYTHON), "-m", "remote_agents", "tui",
            env=server_env,
        )  # fmt: skip
        shown = (await _run("tmux", "-L", socket, "show-environment", "-g", "HOME")).strip()
        assert shown == f"HOME={home}", f"the private server runs with {shown!r}"

        async def dashboard() -> bool:
            return "─ Limits" in "\n".join(await _capture(socket))

        assert await _until(dashboard, 40.0), "\n".join(await _capture(socket))
        await asyncio.sleep(2.0)
        await _key(socket, ",")

        async def settings() -> list[str] | None:
            lines = await _capture(socket)
            return lines if all(_row(lines, title) for title in _ROWS) else None

        lines = await _until(settings, 20.0)
        assert lines, "\n".join(await _capture(socket))
        before = _row(lines, "Claude limits source")
        assert before is not None and "status line" in before, before
        assert "claude_limits_source" not in config.read_text(encoding="utf-8")

        # Walk the highlight onto the row and confirm it before Enter: a blind count would
        # press whatever row the list happened to start on.
        for _ in range(30):
            if _highlighted(await _capture(socket, escapes=True), "Claude limits source"):
                break
            await _key(socket, "Down")
        assert _highlighted(await _capture(socket, escapes=True), "Claude limits source")
        await _key(socket, "Enter")

        async def changed() -> str | None:
            row = _row(await _capture(socket), "Claude limits source")
            return row if row and "usage API" in row else None

        after = await _until(changed, 15.0)
        assert after, "\n".join(await _capture(socket))
        assert 'claude_limits_source = "usage-api"' in config.read_text(encoding="utf-8")

        # OpenCode's row walks three values since 0.86.0 (DEC-170): each press writes the next
        # and redraws its words, and the third press is off again. Under the throwaway HOME
        # `ollama-cloud` finds no login store, so it reads `no reading` and sends nothing.
        for _ in range(30):
            if _highlighted(await _capture(socket, escapes=True), "OpenCode limits"):
                break
            await _key(socket, "Down")
        assert _highlighted(await _capture(socket, escapes=True), "OpenCode limits")
        for value, words in (
            ("usage-api", "reads the OpenCode service"),
            ("ollama-cloud", "Ollama Cloud"),
            ("off", None),
        ):
            await _key(socket, "Enter")

            async def moved(words: str | None = words) -> str | None:
                # `OpenCode limits ·` is the row; the notice above the list names the title too.
                row = _row(await _capture(socket), "OpenCode limits ·")
                if row is None:
                    return None
                # The row sits in the list's frame, so its words are matched inside the line.
                if words is None:
                    return row if "OpenCode limits · off " in row else None
                return row if words in row else None

            assert await _until(moved, 15.0), "\n".join(await _capture(socket))
            assert f'opencode_limits_source = "{value}"' in config.read_text(encoding="utf-8")
    finally:
        await _run("tmux", "-L", socket, "kill-session", "-t", "tui")

    assert _owner_config() == owner_before, "the owner's config.toml changed"
