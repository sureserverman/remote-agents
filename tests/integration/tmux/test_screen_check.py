"""The screen check on a real tmux, with harmless fake agents standing in for the real ones.

The check starts an agent in a throwaway home on a tmux server of its own, reads its screens --
idle, a typed draft, a pasted `!` line on a second start -- and never presses `Enter`. These
drive it end to end: what a readable agent, an unreadable one and one that dies at once come out
as; that a tmux that fails or a stop learns nothing rather than failing the agent; and that
nothing is left behind and nothing of the owner's is touched.

Each test gives its checker a server prefix of its own, so what it asserts about servers and
sockets is about its own checks and never about another worker's running beside it.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from owned_sockets import owned_socket

from remote_agents.adapters.tmux import screen_check
from remote_agents.adapters.tmux.screen_check import TmuxScreenChecker
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import (
    ComposerScreen,
    OwnerDialog,
    ProviderDescriptor,
)
from remote_agents.ports.screen_check import (
    NOT_ON_THIS_PLATFORM,
    STOPPED,
    ScreenCheck,
    ScreenCheckOutcome,
)

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")

_FAKE = Path(__file__).resolve().parents[2] / "e2e" / "fake_agents" / "screen_check_agent.py"
_MARK = ".screen-check-fake"

#: Files a real login lives in; the check must leave every one as it found it. Not
#: `~/.claude.json`: it holds settings, not the token, and every running Claude Code rewrites it
#: (one did mid-run on 2026-12-06), so its mtime says nothing about the check.
_LOGINS = (
    Path.home() / ".codex" / "auth.json",
    Path.home() / ".claude" / ".credentials.json",
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
)


@pytest.fixture
def prefix(monkeypatch) -> str:
    """This test's own server prefix, under the one the sweep and the clean-up recognise."""
    mine = f"ra-screen-check-t{secrets.token_hex(3)}-"
    monkeypatch.setattr(screen_check, "_SERVER_PREFIX", mine)
    return mine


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
        screen_check=ScreenCheck(arguments=(str(_FAKE), mode), shell_mode=True),
    )


_SIGN_IN = OwnerDialog(r"CHOOSE A SIGN-IN METHOD", "the fake's sign-in screen")
_SIGNED_OUT = OwnerDialog(r"^SIGNED OUT:", "a signed-out fake")


def _signed_out_descriptor(
    mode: str, *, opening_keys=("Escape",), idle_dialog=_SIGNED_OUT
) -> ProviderDescriptor:
    """A fake that opens on a sign-in screen, as Grok Build does in a throwaway home."""
    return ProviderDescriptor(
        ProfileId("fake"),
        glyph="F",
        name="Fake",
        composer=ComposerScreen(
            composer=r"^> (?P<draft>[^\n]*)\n-- fake agent --\Z",
            placeholders=(r"Type here",),
            dialogs=(_SIGN_IN.marker, _SIGNED_OUT.marker),
            owner_dialogs=(_SIGN_IN, _SIGNED_OUT),
        ),
        screen_check=ScreenCheck(
            arguments=(str(_FAKE), mode),
            opening_keys=opening_keys,
            idle_dialog=idle_dialog,
        ),
    )


def _check_signed_out(root: Path, mode: str, **recipe):
    descriptor = _signed_out_descriptor(mode, **recipe)
    return _checker(root).check(descriptor, Path(sys.executable), "1.0")


def _checker(root: Path, **overrides) -> TmuxScreenChecker:
    """`platform="linux"` on every host: the platform guard is for the real agents' logins
    (the macOS Keychain, BL-150), and the fake agent reads none, so macOS CI runs these too."""
    defaults = {"idle_seconds": 6.0, "step_seconds": 4.0, "platform": "linux"}
    return TmuxScreenChecker(root, **(defaults | overrides))


def _tmux_folder() -> Path:
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"


def _sockets(prefix: str) -> list[str]:
    return sorted(path.name for path in _tmux_folder().glob(f"{prefix}*"))


def _sessions(*socket: str) -> str:
    completed = subprocess.run(
        ["tmux", *socket, "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        timeout=5,
        env={key: value for key, value in os.environ.items() if key != "TMUX"},
    )
    return completed.stdout


def _mtimes() -> dict[Path, int | None]:
    return {path: path.stat().st_mtime_ns if path.exists() else None for path in _LOGINS}


def _check(root: Path, mode: str, version: str = "1.0", **overrides):
    return _checker(root, **overrides).check(_descriptor(mode), Path(sys.executable), version)


def test_a_readable_agent_passes_and_leaves_nothing(tmp_path, prefix) -> None:
    result = _check(tmp_path, "readable")
    assert result.outcome is ScreenCheckOutcome.PASS, result
    assert result.captures is None
    assert _sockets(prefix) == []
    assert list(tmp_path.iterdir()) == []


def test_an_unreadable_agent_fails_at_the_idle_step_and_keeps_its_capture(tmp_path, prefix):
    result = _check(tmp_path, "unknown", "9.9")
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"
    assert result.captures == tmp_path / "fake-9.9"
    kept = "".join(path.read_text() for path in sorted(result.captures.glob("*.txt")))
    assert "A layout nothing reads." in kept
    assert "step: idle" in (result.captures / "result.txt").read_text()
    assert not any(tmp_path.glob("run-*"))
    assert _sockets(prefix) == []


def test_a_sign_in_screen_is_passed_by_its_opening_keys_to_a_signed_out_composer(
    tmp_path, prefix
) -> None:
    result = _check_signed_out(tmp_path, "signin")
    assert result.outcome is ScreenCheckOutcome.PASS, result
    assert _sockets(prefix) == []
    assert list(tmp_path.iterdir()) == []


def test_a_signed_out_notice_with_no_composer_fails_at_idle(tmp_path, prefix) -> None:
    result = _check_signed_out(tmp_path, "signin-stuck")
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"
    kept = "".join(path.read_text() for path in sorted(result.captures.glob("*.txt")))
    assert "nothing to type into" in kept


def test_a_signed_out_composer_that_shows_no_draft_fails_at_draft(tmp_path, prefix) -> None:
    result = _check_signed_out(tmp_path, "signin-nodraft")
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "draft"


def test_with_no_opening_keys_a_sign_in_screen_never_reads_idle(tmp_path, prefix) -> None:
    result = _check_signed_out(tmp_path, "signin", opening_keys=())
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"


def test_only_the_dialog_the_recipe_names_stands_in_for_idle(tmp_path, prefix) -> None:
    unnamed = _check_signed_out(tmp_path / "none", "signin", idle_dialog=None)
    assert unnamed.outcome is ScreenCheckOutcome.FAIL and unnamed.step == "idle", unnamed
    another = OwnerDialog(r"^A DIALOG NEVER DRAWN", "another dialog")
    other = _check_signed_out(tmp_path / "other", "signin", idle_dialog=another)
    assert other.outcome is ScreenCheckOutcome.FAIL and other.step == "idle", other


def test_a_pass_retires_the_captures_an_earlier_failure_kept(tmp_path, prefix) -> None:
    assert _check(tmp_path, "unknown", "9.9").outcome is ScreenCheckOutcome.FAIL
    assert _check(tmp_path, "readable", "9.9").outcome is ScreenCheckOutcome.PASS
    assert list(tmp_path.iterdir()) == []


def test_a_missing_shell_mode_fails_at_the_paste_on_a_second_server(tmp_path, prefix) -> None:
    result = _check(tmp_path, "noshell")
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "shell-paste"
    assert {path.stem for path in result.captures.glob("*.txt")} >= {
        "idle",
        "draft",
        "shell-start",
        "shell-paste",
    }
    assert _sockets(prefix) == []


def test_an_agent_that_exits_at_once_fails_without_waiting_out_the_bound(tmp_path, prefix):
    start = time.monotonic()
    result = _check(tmp_path, "exit", idle_seconds=60.0)
    assert time.monotonic() - start < 20
    assert result.outcome is ScreenCheckOutcome.FAIL, result
    assert result.step == "idle"
    assert "exited" in (result.reason or "")
    kept = "".join(path.read_text() for path in sorted(result.captures.glob("*.txt")))
    assert "refusing to start" in kept
    assert not any(tmp_path.glob("run-*"))


@pytest.mark.parametrize("tmux", ["false", "/nonexistent/tmux"])
def test_a_tmux_that_fails_learns_nothing_and_is_not_a_failure(tmp_path, prefix, tmux) -> None:
    result = _check(tmp_path, "readable", tmux=tmux)
    assert result.outcome is ScreenCheckOutcome.NOT_CHECKED, result
    assert "tmux new-session" in (result.reason or "")
    assert list(tmp_path.iterdir()) == []


def test_another_platform_is_not_checked(tmp_path, prefix) -> None:
    result = _check(tmp_path, "readable", platform="darwin")
    assert result == screen_check.ScreenCheckResult(
        ScreenCheckOutcome.NOT_CHECKED, NOT_ON_THIS_PLATFORM
    )
    assert list(tmp_path.iterdir()) == []


def test_a_stop_ends_a_running_check_and_cleans_up(tmp_path, prefix) -> None:
    checker = _checker(tmp_path, idle_seconds=60.0)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            checker.check(_descriptor("unknown"), Path(sys.executable), "1.0")
        )
    )
    worker.start()
    deadline = time.monotonic() + 10
    while not _sockets(prefix) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _sockets(prefix), "the check never started its server"
    started = time.monotonic()
    checker.cancel()
    worker.join(timeout=15)
    assert not worker.is_alive()
    assert time.monotonic() - started < 10
    assert results[0].outcome is ScreenCheckOutcome.NOT_CHECKED
    assert results[0].reason == STOPPED
    assert _sockets(prefix) == []
    assert list(tmp_path.iterdir()) == []
    assert checker.check(_descriptor("readable"), Path(sys.executable), "1.0").reason == STOPPED


def test_what_a_killed_check_left_is_removed_before_the_next(tmp_path, prefix) -> None:
    """A service killed past its stop budget leaves its run folder and server; the next check
    sweeps both, and only the servers that folder lists."""
    left = tmp_path / "run-leftover"
    left.mkdir()
    name = f"{prefix}left"
    subprocess.run(
        ["tmux", "-L", name, "-f", "/dev/null", "new-session", "-d", "-s", "check", "sleep", "300"],
        check=True,
        timeout=5,
        env={key: value for key, value in os.environ.items() if key != "TMUX"},
    )
    (left / "servers").write_text(name + "\n")
    try:
        assert _sessions("-L", name)
        assert _check(tmp_path, "readable").outcome is ScreenCheckOutcome.PASS
        assert _sessions("-L", name) == ""
        assert _sockets(prefix) == []
        assert list(tmp_path.iterdir()) == []
    finally:
        subprocess.run(
            ["tmux", "-L", name, "kill-session", "-t", "check"],
            capture_output=True,
            timeout=5,
            env={key: value for key, value in os.environ.items() if key != "TMUX"},
            check=False,
        )
        (_tmux_folder() / name).unlink(missing_ok=True)


def test_no_recipe_is_not_checked(tmp_path) -> None:
    descriptor = ProviderDescriptor(
        ProfileId("fake"), glyph="F", name="Fake", composer=_descriptor("x").composer
    )
    result = _checker(tmp_path).check(descriptor, Path(sys.executable), "1.0")
    assert result.outcome is ScreenCheckOutcome.NOT_CHECKED
    assert result.reason == "needs a login"
    assert list(tmp_path.iterdir()) == []


def test_the_owner_server_and_logins_are_untouched(tmp_path, prefix, monkeypatch) -> None:
    """Run as if from inside the owner's tmux: `TMUX` names a sentinel server, which the check
    must neither reach nor change. The agent writes into the home it was given, which must not
    be the owner's. The real `remote-agents` server's sessions and the login files stay as
    they were."""
    sentinel = owned_socket()
    environment = {key: value for key, value in os.environ.items() if key != "TMUX"}
    subprocess.run(
        ["tmux", "-L", sentinel, "-f", "/dev/null", "new-session", "-d", "-s", "owner"],
        check=True,
        timeout=5,
        env=environment,
    )
    try:
        socket = _tmux_folder() / sentinel
        monkeypatch.setenv("TMUX", f"{socket},1,0")
        owner, logins = _sessions("-L", "remote-agents"), _mtimes()
        for mode in ("readable", "unknown"):
            _check(tmp_path, mode)
        assert _sessions("-L", sentinel) == "owner\n"
        assert _sessions("-L", "remote-agents") == owner
        assert _mtimes() == logins
        assert not (Path.home() / _MARK).exists()
        assert _sockets(prefix) == []
    finally:
        subprocess.run(
            ["tmux", "-L", sentinel, "kill-server"], timeout=5, env=environment, check=False
        )
        (_tmux_folder() / sentinel).unlink(missing_ok=True)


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


# -- the agent is killed through its own handle; a run folder names its owner (Task 4.3) ----


def _running(pid: int) -> bool:
    """A zombie has exited: only its parent's wait is left."""
    stat = Path(f"/proc/{pid}/stat")
    if stat.parent.parent.is_dir() and Path("/proc/self").exists():
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_an_agent_that_ignores_the_hangup_is_killed_and_its_folder_removed(
    tmp_path, prefix
) -> None:
    root = tmp_path / "root"
    pidfile = tmp_path / "deaf.pid"
    descriptor = ProviderDescriptor(
        ProfileId("fake"),
        glyph="F",
        name="Fake",
        composer=_descriptor("readable").composer,
        screen_check=ScreenCheck(arguments=(str(_FAKE), "deaf", str(pidfile))),
    )
    pid = None
    try:
        result = _checker(root).check(descriptor, Path(sys.executable), "1.0")
        assert result.outcome is ScreenCheckOutcome.PASS, result
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 2.0
        while _running(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _running(pid), "the agent that ignored the hangup is still running"
        assert list(root.iterdir()) == []
        assert _sockets(prefix) == []
    finally:
        if pid is not None and _running(pid):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("mechanism", ["pidfd", "start time"])
def test_a_pid_since_reused_by_another_process_is_not_signalled(monkeypatch, mechanism) -> None:
    if mechanism == "pidfd" and screen_check._pidfd_open(os.getpid()) is None:
        pytest.skip("no pidfd on this platform")
    if mechanism == "start time":
        monkeypatch.setattr(screen_check, "_pidfd_open", lambda pid: None)
    first = subprocess.Popen(["sleep", "30"])
    handle = screen_check._AgentHandle.open(first.pid)
    assert handle is not None
    assert (handle._fd is not None) is (mechanism == "pidfd")
    first.kill()
    first.wait(timeout=5)
    # A number is reused only after the pid space wraps; a start time differs by far more than
    # the clock's step: 10 ms on Linux, a second from macOS's `ps`.
    time.sleep(0.05 if sys.platform.startswith("linux") else 1.1)
    second = subprocess.Popen(["sleep", "30"])
    try:
        # The number the handle was opened for now names another process.
        handle.pid = second.pid
        handle.kill()
        time.sleep(0.2)
        assert second.poll() is None, "a reused pid was signalled"
    finally:
        handle.close()
        second.kill()
        second.wait(timeout=5)


def test_a_sweep_leaves_a_run_folder_whose_owner_is_alive(tmp_path, prefix) -> None:
    owner = subprocess.Popen(["sleep", "30"])
    alive = tmp_path / "run-alive"
    gone = tmp_path / "run-gone"
    try:
        for run in (alive, gone):
            run.mkdir()
        screen_check._write_owner(alive, owner.pid)
        ended = subprocess.Popen(["true"])
        ended.wait(timeout=5)
        screen_check._write_owner(gone, ended.pid)

        assert _check(tmp_path, "readable").outcome is ScreenCheckOutcome.PASS

        assert alive.is_dir(), "a running check's folder was swept"
        assert not gone.exists()
    finally:
        owner.kill()
        owner.wait(timeout=5)


def test_a_run_folder_names_the_process_that_owns_it(tmp_path, prefix) -> None:
    seen = []
    real = screen_check._Server.start

    def start(self, argv, project):
        seen.append(json.loads((project.parent / "owner").read_text()))
        return real(self, argv, project)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(screen_check._Server, "start", start)
        assert _check(tmp_path, "readable").outcome is ScreenCheckOutcome.PASS
    assert seen and seen[0]["pid"] == os.getpid()
    assert seen[0]["started"] == screen_check._started(os.getpid())


def test_a_folder_this_process_left_behind_is_swept_by_its_next_check(tmp_path, prefix) -> None:
    """A run folder whose removal failed names this very process as its owner; the next check
    still sweeps it, because no check of this checker is running."""
    left = tmp_path / "run-mine"
    left.mkdir()
    screen_check._write_owner(left, os.getpid())

    assert _check(tmp_path, "readable").outcome is ScreenCheckOutcome.PASS

    assert not left.exists()


def test_a_deaf_agent_a_killed_service_left_is_killed_by_the_sweep(tmp_path, prefix) -> None:
    left = tmp_path / "run-killed"
    left.mkdir()
    deaf = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal,time; signal.signal(signal.SIGHUP, signal.SIG_IGN); time.sleep(300)",
        ]
    )
    stranger = subprocess.Popen(["sleep", "300"])
    try:
        screen_check._record_agent(left, deaf.pid)
        # A number recorded for a process that has since gone, now another's: never signalled.
        (left / "agents").open("a").write(f"{stranger.pid} not-its-start-time\n")

        assert _check(tmp_path, "readable").outcome is ScreenCheckOutcome.PASS

        assert deaf.wait(timeout=5) is not None
        assert stranger.poll() is None, "a process whose start time differs was signalled"
        assert not left.exists()
    finally:
        for process in (deaf, stranger):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_a_stat_line_that_is_not_utf_8_does_not_break_the_sweep(tmp_path, monkeypatch) -> None:
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == "stat" and self.parent.parent == Path("/proc"):
            if kwargs.get("errors") != "replace":
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    if not sys.platform.startswith("linux"):
        pytest.skip("reads /proc")
    assert screen_check._started(os.getpid()) is not None


def test_a_check_running_on_the_same_checker_is_not_swept_by_another(tmp_path, prefix) -> None:
    checker = _checker(tmp_path, idle_seconds=60.0)
    results = []
    worker = threading.Thread(
        target=lambda: results.append(
            checker.check(_descriptor("unknown"), Path(sys.executable), "1.0")
        )
    )
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not _sockets(prefix) and time.monotonic() < deadline:
            time.sleep(0.05)
        (running,) = list(tmp_path.glob("run-*"))

        assert checker.check(_descriptor("readable"), Path(sys.executable), "1.0").outcome is (
            ScreenCheckOutcome.PASS
        )

        assert running.is_dir(), "a check in progress on this checker was swept"
    finally:
        checker.cancel()
        worker.join(timeout=15)
