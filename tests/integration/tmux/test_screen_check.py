"""The screen check on a real tmux, with harmless fake agents standing in for the real ones.

The check starts an agent in a throwaway home on a tmux server of its own, reads three
screens -- idle, a typed draft, a pasted `!` line -- and never presses `Enter`. These drive it
end to end: what a readable agent, an unreadable one and one that dies at once come out as,
and that nothing is left behind and nothing of the owner's is touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from remote_agents.adapters.tmux.screen_check import TmuxScreenChecker
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import ComposerScreen, ProviderDescriptor
from remote_agents.ports.screen_check import ScreenCheck, ScreenCheckOutcome

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")

_FAKE = Path(__file__).resolve().parents[2] / "e2e" / "fake_agents" / "screen_check_agent.py"

#: Files a real login lives in; the check must leave every one as it found it. Not
#: `~/.claude.json`: it holds settings, not the token, and every running Claude Code rewrites it
#: (one did mid-run on 2026-12-06), so its mtime says nothing about the check.
_LOGINS = (
    Path.home() / ".codex" / "auth.json",
    Path.home() / ".claude" / ".credentials.json",
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
)


def _descriptor(mode: str) -> ProviderDescriptor:
    return ProviderDescriptor(
        ProfileId("fake"),
        glyph="F",
        name="Fake",
        composer=ComposerScreen(
            composer=r"^> (?P<draft>[^\n]*)\n-- fake agent --\Z",
            placeholders=(r"Type here",),
            shell=r"^! [^\n]*\n-- shell --\Z",
        ),
        screen_check=ScreenCheck(arguments=(str(_FAKE), mode), shell=True),
    )


def _checker(root: Path) -> TmuxScreenChecker:
    return TmuxScreenChecker(root, idle_seconds=6.0, step_seconds=4.0)


def _sockets() -> set[str]:
    folder = Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
    return {path.name for path in folder.glob("ra-screen-check-*")}


def _owner_sessions() -> str:
    completed = subprocess.run(
        ["tmux", "-L", "remote-agents", "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return completed.stdout


def _mtimes() -> dict[Path, int | None]:
    return {path: path.stat().st_mtime_ns if path.exists() else None for path in _LOGINS}


def test_a_readable_agent_passes(tmp_path) -> None:
    before = _sockets()
    result = _checker(tmp_path).check(_descriptor("readable"), Path(sys.executable), "1.0")
    assert result.outcome is ScreenCheckOutcome.PASS, result
    assert result.captures is None
    assert _sockets() == before
    assert list(tmp_path.iterdir()) == [] or not any(tmp_path.glob("run-*"))


def test_an_unreadable_agent_fails_at_the_idle_step_and_keeps_its_capture(tmp_path) -> None:
    result = _checker(tmp_path).check(_descriptor("unknown"), Path(sys.executable), "9.9")
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"
    assert result.captures == tmp_path / "fake-9.9"
    kept = "".join(path.read_text() for path in sorted(result.captures.glob("*.txt")))
    assert "A layout nothing reads." in kept
    assert not any(tmp_path.glob("run-*"))


def test_an_agent_that_exits_at_once_fails_without_waiting_out_the_bound(tmp_path) -> None:
    checker = TmuxScreenChecker(tmp_path, idle_seconds=60.0, step_seconds=4.0)
    start = time.monotonic()
    result = checker.check(_descriptor("exit"), Path(sys.executable), "1.0")
    assert time.monotonic() - start < 20
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"
    assert "exited" in (result.reason or "")
    kept = "".join(path.read_text() for path in sorted(result.captures.glob("*.txt")))
    assert "refusing to start" in kept
    assert not any(tmp_path.glob("run-*"))


def test_no_recipe_is_not_checked(tmp_path) -> None:
    descriptor = ProviderDescriptor(
        ProfileId("fake"), glyph="F", name="Fake", composer=_descriptor("x").composer
    )
    result = _checker(tmp_path).check(descriptor, Path(sys.executable), "1.0")
    assert result.outcome is ScreenCheckOutcome.NOT_CHECKED
    assert result.reason == "needs a login"
    assert list(tmp_path.iterdir()) == []


def test_the_owner_server_and_logins_are_untouched(tmp_path) -> None:
    sessions, mtimes, sockets = _owner_sessions(), _mtimes(), _sockets()
    for mode in ("readable", "unknown"):
        _checker(tmp_path).check(_descriptor(mode), Path(sys.executable), "1.0")
    assert _owner_sessions() == sessions
    assert _mtimes() == mtimes
    assert _sockets() == sockets


@pytest.mark.parametrize(
    ("printed", "version"),
    [
        ("codex-cli 0.174.0", "0.174.0"),
        ("2.1.337 (Claude Code)", "2.1.337"),
        ("1.19.3", "1.19.3"),
        ("2026.12.04-3564be9", "2026.12.04-3564be9"),
    ],
)
def test_an_installed_agent_is_known_by_its_version_number(printed, version) -> None:
    """The alert says `Codex 0.175.0`, not `Codex codex-cli 0.175.0`."""
    from remote_agents.adapters.tmux.screen_check import installed_agents

    found = installed_agents(
        lambda name: Path(f"/bin/{name}"), run_version=lambda argv: printed + "\n"
    )
    assert {agent.version for agent in found.values()} == {version}
