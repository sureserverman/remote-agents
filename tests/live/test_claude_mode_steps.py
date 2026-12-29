"""Live drill: the service steps a real Claude session's permission mode with Shift+Tab.

Measured on Claude Code 2.1.358 in a throwaway `HOME` with a loopback stand-in model and no
login, on `scripts/dev/drill_tmux.sh`'s private server. A session started on Ask is moved to
Approve for me through `build_permission_apply_pass` and back; its mode line shows the mode
asked for after each. A session started on Full access is moved to Ask. Full access is not a
listed live choice, and a draft in the composer makes a change held without pressing a key.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.live_acceptance

_ROOT = Path(__file__).resolve().parents[2]


def test_a_running_claude_session_follows_steps_without_full_access_live(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1")
    for needed in ("claude", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sockets = Path(tempfile.mkdtemp(prefix="ra-clmode-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "ANTHROPIC_", "XDG_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [
                str(_ROOT / "scripts/dev/drill_tmux.sh"),
                "claude-mode",
                sys.executable,
                __file__,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


def _sse(wfile, event: dict) -> None:
    wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
    wfile.flush()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        if "count_tokens" in self.path:
            out = json.dumps({"input_tokens": 10}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        events = [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": "standin-model",
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ok"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 5},
            },
            {"type": "message_stop"},
        ]
        try:
            for event in events:
                _sse(self.wfile, event)
        except OSError:
            pass


class _StandInModel(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)


async def _until(predicate, *, timeout: float, why: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = await predicate()
        if value:
            return value
        await asyncio.sleep(0.25)
    raise AssertionError(why)


async def _drill_async() -> None:
    sys.path.insert(0, str(_ROOT))
    sys.path.insert(0, str(_ROOT / "tests" / "support"))

    from remote_agents.adapters.agents.claude import descriptor as claude_descriptor
    from remote_agents.adapters.agents.claude.mode_steps import ClaudeMode, read_mode
    from remote_agents.adapters.agents.mode_changes import FileModeChanges
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tmux.composer import PaneState, classify, main_area
    from remote_agents.application.permission_presets import (
        PermissionSettings,
        SessionPermissions,
    )
    from remote_agents.composition.limits_source import ConfigPermissionSetting
    from remote_agents.composition.service import build_permission_apply_pass
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.ports.live_permissions import LivePermissionsContext

    claude = ProfileId("claude")
    home = Path(os.environ["HOME"]).resolve()
    workspace = home / "project"
    workspace.mkdir(parents=True)
    (home / ".claude").mkdir(mode=0o700, exist_ok=True)
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "hasSeenAutoModeOutsideReadPrompt": True,
                "theme": "dark",
                "projects": {
                    str(workspace): {
                        "hasTrustDialogAccepted": True,
                        "hasCompletedProjectOnboarding": True,
                    }
                },
            }
        )
    )
    state_dir = home / ".local/state/remote-agents"
    spool = state_dir / "activity"
    spool.mkdir(mode=0o700, parents=True)
    model = _StandInModel()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    socket = os.environ["RA_DRILL_SOCKET"]

    def tmux(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-L", socket, *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    executable = shutil.which("claude")
    assert executable is not None
    descriptor = claude_descriptor()
    panes: dict[SessionId, str] = {}
    pressed: list[str] = []

    class _Pane:
        """The drill pane as `AskPane`, reading and pressing through the real tmux client."""

        def _capture(self, session_id: SessionId) -> str | None:
            pane = panes.get(session_id)
            if pane is None:
                return None
            done = tmux("capture-pane", "-p", "-e", "-t", pane)
            return done.stdout if done.returncode == 0 else None

        async def shows_dialog(self, session_id: SessionId) -> bool | None:
            capture = self._capture(session_id)
            return None if capture is None else classify(capture, descriptor) is PaneState.DIALOG

        async def screen(self, session_id: SessionId) -> str | None:
            capture = self._capture(session_id)
            return None if capture is None else main_area(capture, descriptor)

        async def pane_idle(self, session_id: SessionId) -> bool:
            capture = self._capture(session_id)
            return capture is not None and classify(capture, descriptor) is PaneState.IDLE

        async def press_when(self, session_id: SessionId, key: str, allowed) -> bool:
            capture = self._capture(session_id)
            if capture is None or not allowed(main_area(capture, descriptor)):
                return False
            pane = panes[session_id]
            sent = tmux("send-keys", "-t", pane, key)
            if sent.returncode != 0:
                return False
            pressed.append(key)
            return True

    drill_pane = _Pane()

    async def launch(
        session_id: SessionId, mode: str, expected: ClaudeMode, *, accept_warning: bool = True
    ) -> str:
        name = f"ra-{session_id}"
        started = tmux(
            "new-session",
            "-d",
            "-s",
            name,
            "-x",
            "200",
            "-y",
            "50",
            "-c",
            str(workspace),
            "env",
            f"HOME={home}",
            f"ANTHROPIC_BASE_URL=http://127.0.0.1:{model.server_port}",
            "ANTHROPIC_API_KEY=sk-ant-standin",
            "ANTHROPIC_MODEL=standin-model",
            "DISABLE_TELEMETRY=1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
            "TERM=xterm-256color",
            executable,
            "--permission-mode",
            mode,
            "--model",
            "standin-model",
        )
        assert started.returncode == 0, started.stderr
        pane_id = tmux("list-panes", "-t", f"={name}:", "-F", "#{pane_id}").stdout.strip()
        assert pane_id, "no pane started"
        panes[session_id] = pane_id
        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            text = tmux("capture-pane", "-p", "-t", pane_id).stdout
            if "Bypass Permissions mode" in text and "Yes, I accept" in text:
                if not accept_warning:
                    return pane_id
                tmux("send-keys", "-t", pane_id, "Down")
                await asyncio.sleep(0.4)
                tmux("send-keys", "-t", pane_id, "Enter")
                await asyncio.sleep(2.0)
                continue
            if "Do you want to use this API key" in text:
                tmux("send-keys", "-t", pane_id, "Up")
                await asyncio.sleep(0.3)
                tmux("send-keys", "-t", pane_id, "Enter")
                await asyncio.sleep(2.0)
                continue
            if "Trust this folder" in text:
                tmux("send-keys", "-t", pane_id, "Down")
                await asyncio.sleep(0.3)
                tmux("send-keys", "-t", pane_id, "Enter")
                await asyncio.sleep(2.0)
                continue
            if "Make auto mode your default permission mode" in text:
                tmux("send-keys", "-t", pane_id, "Down")
                await asyncio.sleep(0.3)
                tmux("send-keys", "-t", pane_id, "Enter")
                await asyncio.sleep(2.0)
                continue
            if read_mode(text) is expected and await drill_pane.pane_idle(session_id):
                return pane_id
            await asyncio.sleep(0.4)
        raise AssertionError(f"Claude never reached {expected}: {text}")

    project = ProjectId("p" * 24)
    ask_id, full_id = SessionId.new(), SessionId.new()
    connection = open_database(state_dir / "sessions.sqlite3")
    stop_pass = asyncio.Event()
    pass_task: asyncio.Task | None = None
    try:
        ask_pane = await launch(ask_id, "default", ClaudeMode.MANUAL)
        full_pane = await launch(
            full_id, "bypassPermissions", ClaudeMode.BYPASS, accept_warning=False
        )
        store = SQLiteSessionStore(connection)
        bindings = SQLitePermissionBindings(connection)
        await store.save(
            SessionRecord(
                ask_id,
                project,
                claude,
                SessionDisplayIdentity("project", "Claude", "regular", 1),
                SessionState.RUNNING,
                datetime.now(UTC),
            ),
            permissions=PermissionPreset.ASK,
        )
        await store.save(
            SessionRecord(
                full_id,
                project,
                claude,
                SessionDisplayIdentity("project", "Claude", "regular", 2),
                SessionState.RUNNING,
                datetime.now(UTC),
            ),
            permissions=PermissionPreset.FULL_ACCESS,
        )
        changes = FileModeChanges(state_dir)
        live = descriptor.live_permissions(
            LivePermissionsContext(
                activity_directory=spool,
                pane=drill_pane,
                present_conversation=None,
                mode_changes=changes,
                servers=None,
            )
        )
        assert tuple(live.choices) == (
            PermissionPreset.ASK,
            PermissionPreset.APPROVE_FOR_ME,
        )
        settings = PermissionSettings(
            ConfigPermissionSetting(state_dir / "config.toml"),
            profiles={claude: descriptor.permission_presets},
            names={claude: descriptor.name},
            live_permissions={claude: live},
        )
        use_case = SessionPermissions(settings, bindings, store)
        apply_pass = build_permission_apply_pass(
            store=store,
            descriptors=(descriptor,),
            activity_directory=spool,
            connection=connection,
            live_appliers={str(claude): live},
            mode_changes=changes,
        )

        async def serve_pass() -> None:
            while not stop_pass.is_set():
                await apply_pass.run_once()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_pass.wait(), 0.2)

        pass_task = asyncio.create_task(serve_pass())

        async def applied(session_id: SessionId, preset: PermissionPreset) -> None:
            async def current():
                state = await bindings.state(session_id)
                return state is not None and state.applied is preset and state.failure is None

            await _until(
                current,
                timeout=20,
                why=f"the pass did not confirm {preset.value} on {session_id}: "
                f"{await bindings.state(session_id)}",
            )

        await applied(ask_id, PermissionPreset.ASK)

        async def held_before_accept() -> bool:
            state = await bindings.state(full_id)
            return state is not None and state.applied is None and state.failure is not None

        await _until(
            held_before_accept,
            timeout=10,
            why=f"the pass did not hold {await bindings.state(full_id)}",
        )
        held_state = await bindings.state(full_id)
        failure = "" if held_state is None else held_state.failure or ""
        assert "mode line" in failure or "dialog" in failure

        async def accept_full_warning() -> None:
            tmux("send-keys", "-t", full_pane, "Down")
            await asyncio.sleep(0.4)
            tmux("send-keys", "-t", full_pane, "Enter")
            await asyncio.sleep(2.0)
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                text = tmux("capture-pane", "-p", "-t", full_pane).stdout
                if "Do you want to use this API key" in text:
                    tmux("send-keys", "-t", full_pane, "Up")
                    await asyncio.sleep(0.3)
                    tmux("send-keys", "-t", full_pane, "Enter")
                    await asyncio.sleep(2.0)
                    continue
                if "Trust this folder" in text:
                    tmux("send-keys", "-t", full_pane, "Down")
                    await asyncio.sleep(0.3)
                    tmux("send-keys", "-t", full_pane, "Enter")
                    await asyncio.sleep(2.0)
                    continue
                if "Make auto mode your default permission mode" in text:
                    tmux("send-keys", "-t", full_pane, "Down")
                    await asyncio.sleep(0.3)
                    tmux("send-keys", "-t", full_pane, "Enter")
                    await asyncio.sleep(2.0)
                    continue
                if read_mode(text) is ClaudeMode.BYPASS and await drill_pane.pane_idle(full_id):
                    return
                await asyncio.sleep(0.4)
            raise AssertionError(
                f"Full access never reached its composer: "
                f"{tmux('capture-pane', '-p', '-t', full_pane).stdout}"
            )

        await accept_full_warning()
        await applied(full_id, PermissionPreset.FULL_ACCESS)
        full_state = await bindings.state(full_id)
        assert full_state is not None and full_state.failure is None

        change = await use_case.change(ask_id, PermissionPreset.APPROVE_FOR_ME)
        assert change.changed, change
        await applied(ask_id, PermissionPreset.APPROVE_FOR_ME)
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is ClaudeMode.AUTO
        assert "auto mode on" in tmux("capture-pane", "-p", "-t", ask_pane).stdout

        change = await use_case.change(ask_id, PermissionPreset.ASK)
        assert change.changed, change
        await applied(ask_id, PermissionPreset.ASK)
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is ClaudeMode.MANUAL
        assert "manual mode on" in tmux("capture-pane", "-p", "-t", ask_pane).stdout

        change = await use_case.change(full_id, PermissionPreset.ASK)
        assert change.changed, change
        await applied(full_id, PermissionPreset.ASK)
        full_screen = await drill_pane.screen(full_id)
        assert full_screen is not None and read_mode(full_screen) is ClaudeMode.MANUAL
        assert "bypass permissions on" not in tmux("capture-pane", "-p", "-t", full_pane).stdout

        refused = await use_case.change(ask_id, PermissionPreset.FULL_ACCESS)
        assert not refused.changed
        assert "not offered for a running Claude session" in (refused.reason or "")

        assert tmux("send-keys", "-t", ask_pane, "-l", "keep this draft").returncode == 0

        async def draft_drawn() -> bool:
            return "keep this draft" in tmux("capture-pane", "-p", "-t", ask_pane).stdout

        await _until(draft_drawn, timeout=5, why="the draft was not drawn")
        await asyncio.sleep(0.5)
        before_draft = len(pressed)
        held = await use_case.change(ask_id, PermissionPreset.APPROVE_FOR_ME)
        assert not held.changed and "draft" in (held.reason or ""), held
        assert len(pressed) == before_draft, "a key was pressed with a draft in the input"
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is ClaudeMode.MANUAL
        raw = tmux("capture-pane", "-p", "-t", ask_pane).stdout
        assert "keep this draft" in raw and "manual mode on" in raw
        state = await bindings.state(ask_id)
        assert state is not None and state.failure is not None and "draft" in state.failure
    finally:
        stop_pass.set()
        if pass_task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(pass_task, 10)
        for session_id in (ask_id, full_id):
            with contextlib.suppress(Exception):
                tmux("kill-session", "-t", f"=ra-{session_id}:")
        connection.close()
        model.shutdown()
        model.server_close()


if __name__ == "__main__":
    asyncio.run(_drill_async())
