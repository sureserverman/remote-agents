"""Live drill: which conversation a real Codex pane's `!` line names after `/new` and `/resume`.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). One real Codex 0.180.0 in a short private `CODEX_HOME`
with the service's generated hooks and a local stand-in model (no login, no quota), on
`scripts/dev/drill_tmux.sh`'s private server with a throwaway HOME and `TMUX_TMPDIR`.

It measures what a second binding relies on: the thread a `!` line sees, what first shows the
service that the pane opened another conversation, and whether a preset set before a
conversation's first turn holds for that turn. The readings go to `RA_REBINDING_OUT` when set, and
the record is `docs/acceptance-codex-rebinding.md`.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def test_a_line_in_the_pane_names_its_present_conversation(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("codex", "tmux", "bwrap"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "CODEX_", "PI_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [str(_ROOT / "scripts/dev/drill_tmux.sh"), "codex-rebind", sys.executable, __file__],
            env=env,
            capture_output=True,
            text=True,
            timeout=400,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


def _named_by_a_line(pane: str, out: Path) -> str:
    """The thread a `!` line in `pane` sees, pasted as the service pastes its own."""
    from test_codex_present_conversation import _capture, _tmux

    line = f'printf "%s" "$CODEX_THREAD_ID" > {out}'
    _tmux("set-buffer", "-b", "rebind", "--", f"!{line}")
    _tmux("paste-buffer", "-d", "-p", "-r", "-b", "rebind", "-t", pane)
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and "".join(line.split()) not in "".join(
        _capture(pane).split()
    ):
        time.sleep(0.2)
    screen = _capture(pane)
    assert "".join(line.split()) in "".join(screen.split()), f"line not whole:\n{screen}"
    time.sleep(0.5)
    _tmux("send-keys", "-t", pane, "Enter")
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if out.is_file() and (named := out.read_text(encoding="utf-8")):
            time.sleep(1.0)
            return named
        time.sleep(0.2)
    raise AssertionError(f"the line wrote no thread:\n{_capture(pane)}")


def _resume(pane: str, thread: str, shows: str) -> None:
    from test_codex_present_conversation import _capture, _tmux

    _tmux("send-keys", "-t", pane, "-l", f"/resume {thread}")
    time.sleep(1.0)
    _tmux("send-keys", "-t", pane, "Enter")
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if shows in _capture(pane):
            time.sleep(1.5)
            return
        time.sleep(0.3)
    raise AssertionError(f"Codex did not resume the conversation:\n{_capture(pane)}")


def _turn(pane: str, text: str, codex_home: Path, thread: str) -> dict[str, object]:
    """Run one turn in the pane's conversation; the settings Codex recorded for it."""
    from test_codex_present_conversation import _capture, _prompt

    before = len(_turn_contexts(codex_home, thread))
    _prompt(pane, text)
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        contexts = _turn_contexts(codex_home, thread)
        if len(contexts) > before and "esc to interrupt" not in _capture(pane):
            time.sleep(1.0)
            return contexts[-1]
        time.sleep(0.3)
    raise AssertionError(f"no turn ran in {thread}:\n{_capture(pane)}")


def _turn_contexts(codex_home: Path, thread: str) -> list[dict[str, object]]:
    found = []
    for path in (codex_home / "sessions").glob(f"*/*/*/rollout-*{thread}.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if record.get("type") == "turn_context":
                    said = record["payload"]
                    found.append(
                        {
                            "approval_policy": said.get("approval_policy"),
                            "sandbox": (said.get("sandbox_policy") or {}).get("type"),
                            "approvals_reviewer": said.get("approvals_reviewer"),
                        }
                    )
    return found


async def _drill_async() -> None:
    import asyncio

    sys.path.insert(0, str(_ROOT))
    sys.path.insert(0, str(_ROOT / "tests" / "support"))
    from codex_home import retire_codex_home, short_codex_home
    from native_isolation import confined_command, sharing_daemon
    from test_codex_present_conversation import (
        _capture,
        _HostSocketWrapper,
        _new_conversation,
        _open_pane,
        _StandInModel,
        _tmux,
    )

    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.agents.hook_identity import (
        RosterEntry,
        roster_path,
        write_roster,
    )
    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.domain.models import SessionId
    from remote_agents.domain.profiles import PermissionPreset

    home = Path(os.environ["HOME"])
    workspace = home / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True, timeout=30)
    activity = home / "activity"
    activity.mkdir(mode=0o700)
    seen: dict[str, object] = {}

    def keep(name: str, value: object) -> None:
        seen[name] = value
        print(json.dumps({name: value}), flush=True)
        if out := os.environ.get("RA_REBINDING_OUT"):
            Path(out).write_text(json.dumps(seen, indent=2), encoding="utf-8")

    model = _StandInModel()
    serving = threading.Thread(target=model.serve_forever, daemon=True)
    serving.start()
    codex_home = short_codex_home()
    try:
        base = home / "worker"
        base.mkdir(mode=0o700)
        native_home = base / "native-home"
        native_home.mkdir(mode=0o700)
        confined = confined_command(
            Path(shutil.which("codex")),
            home=native_home,
            writable=(home, workspace),
            credentials=(),
            codex_home=codex_home,
        )
        argv = sharing_daemon((*confined[:5], "--tmpfs", "/tmp", *confined[5:]))
        wrapper = base / "codex"
        wrapper.write_text(
            f'#!/bin/sh\nexport STAND_IN_API_KEY=not-a-key\nexec {shlex.join(argv)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        (codex_home / "config.toml").write_text(
            f"""model = "stand-in-model"
model_provider = "stand-in"
approval_policy = "on-request"
sandbox_mode = "read-only"
approvals_reviewer = "user"
cli_auth_credentials_store = "file"
[model_providers.stand-in]
name = "Stand-in"
base_url = "http://127.0.0.1:{model.port}/v1"
env_key = "STAND_IN_API_KEY"
wire_api = "responses"
requires_openai_auth = false
[notice]
hide_rate_limit_model_nudge = true
""",
            encoding="utf-8",
        )
        install_agent_hooks(
            codex_home / "hooks.json",
            executable=Path(sys.executable),
            activity_directory=activity,
            provider="codex",
        )
        session = str(SessionId.new())
        write_roster(
            roster_path(activity, "codex"),
            [RosterEntry(session, str(workspace.resolve()), datetime.now(UTC))],
        )
        marks = FileConversationMarks(activity)
        daemon = CodexThreadPermissions(_HostSocketWrapper(wrapper, codex_home), timeout=5.0)

        async def new_in_list(known: frozenset[str], seconds: float) -> tuple[list[str], float]:
            started = time.monotonic()
            while time.monotonic() - started < seconds:
                fresh = sorted(await daemon.loaded_threads() - known)
                if fresh:
                    return fresh, round(time.monotonic() - started, 1)
                await asyncio.sleep(0.3)
            return [], seconds

        async def about(thread: str) -> dict[str, object]:
            """What the daemon says of `thread` that could tell a pane's from a sub-agent's."""
            async with daemon.connected(thread) as line:
                said = await line.call("thread/read", {"threadId": thread, "includeTurns": False})
            read = said["thread"]
            return {
                name: read.get(name)
                for name in ("originator", "source", "parentThreadId", "forkedFromId", "status")
            }

        pane = _open_pane(workspace, wrapper)
        _tmux("rename-session", "-t", "=ra-codex-present", "managed")
        keep("listed at launch", (await new_in_list(frozenset(), 5.0))[0])
        first = _named_by_a_line(pane, home / "first.txt")
        keep("line in a fresh pane", first)
        keep("mark after the line", marks.latest(session))
        keep("the daemon on the fresh thread", await about(first))
        await daemon.apply(first, PermissionPreset.FULL_ACCESS)
        keep("first turn", _turn(pane, "FIRST_PROMPT reply", codex_home, first))
        assert marks.latest(session) == first

        known = await daemon.loaded_threads()
        _new_conversation(pane)
        listed, after = await new_in_list(known, 10.0)
        keep("listed after /new, before any line", {"threads": listed, "seconds": after})
        keep("mark after /new", marks.latest(session))
        second = _named_by_a_line(pane, home / "second.txt")
        keep("line after /new", second)
        keep("mark after the line in /new", marks.latest(session))
        assert second != first, "the line named the old conversation after /new"
        assert listed == [second], "the daemon's list did not show the /new thread"
        assert await daemon.thread_folder(second) == workspace.resolve()
        keep("the daemon on the /new thread", await about(second))
        keep("the daemon on the old thread", await about(first))

        await daemon.apply(second, PermissionPreset.FULL_ACCESS)
        settled = _turn(pane, "SECOND_PROMPT reply", codex_home, second)
        keep("first turn in the /new thread, preset set before it", settled)
        assert settled["approval_policy"] == "never"
        assert settled["sandbox"] == "danger-full-access"
        assert marks.latest(session) == second

        known = await daemon.loaded_threads()
        keep("old thread still listed", first in known)
        _resume(pane, first, "FIRST_PROMPT")
        listed, after = await new_in_list(known, 5.0)
        keep("listed after /resume, before any line", {"threads": listed, "seconds": after})
        keep("mark after /resume", marks.latest(session))
        third = _named_by_a_line(pane, home / "third.txt")
        keep("line after /resume", third)
        assert third == first, "the line did not name the resumed conversation"
        keep("turn after /resume", _turn(pane, "THIRD_PROMPT reply", codex_home, first))
        assert marks.latest(session) == first

        # A Codex started by hand in the same folder: what the service would see of it.
        started = time.monotonic()
        known = await daemon.loaded_threads()
        keep("seconds one listing takes", round(time.monotonic() - started, 2))
        by_hand = _open_pane(workspace, wrapper)
        listed, after = await new_in_list(known, 10.0)
        keep("listed after a start by hand", {"threads": listed, "seconds": after})
        fourth = _named_by_a_line(by_hand, home / "fourth.txt")
        keep("line in the pane started by hand", fourth)
        assert fourth not in (first, second)
        keep("the daemon on the thread started by hand", await about(fourth))
        keep("first turn by hand", _turn(by_hand, "HAND_PROMPT reply", codex_home, fourth))
        keep("mark after the turn by hand", marks.latest(session))
    except BaseException:
        print(_capture("=managed:") or _capture("=ra-codex-present:"), file=sys.stderr)
        raise
    finally:
        for name in ("managed", "ra-codex-present"):
            with contextlib.suppress(Exception):
                _tmux("kill-session", "-t", f"={name}:")
        with contextlib.suppress(Exception):
            model.shutdown()
            model.server_close()
            serving.join(timeout=5)
        retire_codex_home(codex_home)


if __name__ == "__main__":
    import asyncio

    asyncio.run(_drill_async())
