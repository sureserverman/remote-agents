"""Live drill: the service steps a real Grok session's mode with Shift+Tab.

Measured on Grok Build 2.0.25 in a throwaway `HOME` with a loopback stand-in model and no login,
on `scripts/dev/drill_tmux.sh`'s private server. A session started on Ask is moved to Approve
for me through `build_permission_apply_pass` and back; its border shows the mode asked for after
each, and the throwaway home's `config.toml` holds the last mode. A session started on Full
access is moved to Ask. Full access is not a listed live choice, and a draft in the composer
makes a change held without pressing a key. The owner's own `~/.grok/config.toml` is unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import stat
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


def _owner_config_bytes(path: Path, *, before: bool) -> bytes | None:
    """The owner's file bytes when it is absent or a readable regular file; fail otherwise."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    except OSError as error:
        pytest.fail(
            f"BLOCKED: the owner's {path} cannot be read ({error}); "
            "the live drill must prove it is unchanged",
            pytrace=False,
        )
    if not stat.S_ISREG(info.st_mode):
        pytest.fail(
            f"BLOCKED: the owner's {path} is not a regular file",
            pytrace=False,
        )
    try:
        return path.read_bytes()
    except OSError as error:
        which = "before" if before else "after"
        pytest.fail(
            f"BLOCKED: cannot read the owner's {path} {which} the drill ({error})",
            pytrace=False,
        )


def test_a_running_grok_session_follows_steps_and_the_owner_config_is_unchanged(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1")
    for needed in ("cursor-agent", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    owner_config = Path.home() / ".grok" / "config.toml"
    owner_before = _owner_config_bytes(owner_config, before=True)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sockets = Path(tempfile.mkdtemp(prefix="ra-grmode-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "XDG_", "GROK_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [
                str(_ROOT / "scripts/dev/drill_tmux.sh"),
                "grok-mode",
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
    owner_after = _owner_config_bytes(owner_config, before=False)
    assert owner_after == owner_before, "the owner's ~/.grok/config.toml changed"
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def _json(self, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        self._json(
            {
                "object": "list",
                "data": [{"id": "standin-model", "object": "model", "owned_by": "standin"}],
            }
        )

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        events = [
            {
                "id": "chatcmpl-standin",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "standin-model",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": "ok"},
                        "finish_reason": None,
                    }
                ],
            },
            {
                "id": "chatcmpl-standin",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "standin-model",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
        ]
        try:
            for event in events:
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass


class _StandInModel(ThreadingHTTPServer):
    pass


def _home_env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
        "GROK_CLAUDE_HOOKS_ENABLED": "0",
        "GROK_DISABLE_AUTOUPDATER": "1",
        "NO_OPEN_BROWSER": "1",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
    }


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

    from remote_agents.adapters.agents.cursor import descriptor as grok_descriptor
    from remote_agents.adapters.agents.cursor.mode_steps import GrokMode, read_mode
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

    grok = ProfileId("cursor-agent")
    home = Path(os.environ["HOME"]).resolve()
    workspace = home / "project"
    workspace.mkdir(parents=True)
    (home / ".grok").mkdir(mode=0o700, exist_ok=True)
    model = _StandInModel(("127.0.0.1", 0), _Handler)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    port = model.server_address[1]
    config_path = home / ".grok" / "config.toml"
    config_path.write_text(
        f"""[model.standin]
model = "standin-model"
base_url = "http://127.0.0.1:{port}/v1"
name = "Stand-in"
api_key = "sk-standin"
api_backend = "chat_completions"
context_window = 256000

[models]
default = "standin"

[features]
remote_fetch = false
telemetry = false

[cli]
auto_update = false
show_tips = false

[diagnostics]
error_reporting = false
""",
        encoding="utf-8",
    )
    (home / ".grok" / "trusted_folders.toml").write_text(
        f'[folders."{workspace}"]\ntrusted = true\ndecided_at = 1790000000\n',
        encoding="utf-8",
    )
    state_dir = home / ".local/state/remote-agents"
    spool = state_dir / "activity"
    spool.mkdir(mode=0o700, parents=True)
    socket = os.environ["RA_DRILL_SOCKET"]

    def tmux(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-L", socket, *args], capture_output=True, text=True, timeout=30, check=False
        )

    executable = shutil.which("cursor-agent")
    assert executable is not None
    descriptor = grok_descriptor()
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

    async def launch(session_id: SessionId, mode: str, expected: GrokMode) -> str:
        name = f"ra-{session_id}"
        env = _home_env(home)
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
            *[f"{key}={value}" for key, value in env.items()],
            executable,
            "--permission-mode",
            mode,
        )
        assert started.returncode == 0, started.stderr
        pane_id = tmux("list-panes", "-t", f"={name}:", "-F", "#{pane_id}").stdout.strip()
        assert pane_id, "no pane started"
        panes[session_id] = pane_id
        deadline = time.monotonic() + 90.0
        last = ""
        while time.monotonic() < deadline:
            last = tmux("capture-pane", "-p", "-t", pane_id).stdout
            if (
                read_mode(main_area(last, descriptor)) is expected
                and classify(last, descriptor) is PaneState.IDLE
                and "Signed in with API key" in last
            ):
                return pane_id
            await asyncio.sleep(0.4)
        raise AssertionError(f"Grok never reached {expected}: {last}")

    project = ProjectId("p" * 24)
    ask_id, full_id = SessionId.new(), SessionId.new()
    connection = open_database(state_dir / "sessions.sqlite3")
    stop_pass = asyncio.Event()
    pass_task: asyncio.Task | None = None
    try:
        ask_pane = await launch(ask_id, "default", GrokMode.AGENT)
        full_pane = await launch(full_id, "bypassPermissions", GrokMode.ALWAYS_APPROVE)
        store = SQLiteSessionStore(connection)
        bindings = SQLitePermissionBindings(connection)
        await store.save(
            SessionRecord(
                ask_id,
                project,
                grok,
                SessionDisplayIdentity("project", "Grok", "regular", 1),
                SessionState.RUNNING,
                datetime.now(UTC),
            ),
            permissions=PermissionPreset.ASK,
        )
        await store.save(
            SessionRecord(
                full_id,
                project,
                grok,
                SessionDisplayIdentity("project", "Grok", "regular", 2),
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
        assert live.note == "Grok keeps this as its default"
        settings = PermissionSettings(
            ConfigPermissionSetting(state_dir / "config.toml"),
            profiles={grok: descriptor.permission_presets},
            names={grok: descriptor.name},
            live_permissions={grok: live},
        )
        use_case = SessionPermissions(settings, bindings, store)
        apply_pass = build_permission_apply_pass(
            store=store,
            descriptors=(descriptor,),
            activity_directory=spool,
            connection=connection,
            live_appliers={str(grok): live},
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
                timeout=30,
                why=f"the pass did not confirm {preset.value} on {session_id}: "
                f"{await bindings.state(session_id)}",
            )

        def config_value() -> str:
            lines = [
                line
                for line in config_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("permission_mode = ")
            ]
            return lines[-1] if lines else ""

        def border(capture: str) -> str:
            for line in reversed(capture.splitlines()):
                if "╰" in line and "╯" in line and "Stand-in" in line:
                    return line
            raise AssertionError(f"no composer border:\n{capture}")

        await applied(ask_id, PermissionPreset.ASK)
        await applied(full_id, PermissionPreset.FULL_ACCESS)
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is GrokMode.AGENT
        assert "·" not in border(tmux("capture-pane", "-p", "-t", ask_pane).stdout)
        assert read_mode(
            main_area(tmux("capture-pane", "-p", "-t", full_pane).stdout, descriptor)
        ) is (GrokMode.ALWAYS_APPROVE)

        change = await use_case.change(ask_id, PermissionPreset.APPROVE_FOR_ME)
        assert change.changed, change
        await applied(ask_id, PermissionPreset.APPROVE_FOR_ME)
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is GrokMode.AUTO_REVIEW
        assert "auto-review" in border(tmux("capture-pane", "-p", "-t", ask_pane).stdout)
        assert config_value() == 'permission_mode = "auto"', config_path.read_text()

        change = await use_case.change(ask_id, PermissionPreset.ASK)
        assert change.changed, change
        await applied(ask_id, PermissionPreset.ASK)
        ask_screen = await drill_pane.screen(ask_id)
        assert ask_screen is not None and read_mode(ask_screen) is GrokMode.AGENT
        assert "·" not in border(tmux("capture-pane", "-p", "-t", ask_pane).stdout)
        assert config_value() == 'permission_mode = "ask"', config_path.read_text()

        change = await use_case.change(full_id, PermissionPreset.ASK)
        assert change.changed, change
        await applied(full_id, PermissionPreset.ASK)
        full_screen = await drill_pane.screen(full_id)
        assert full_screen is not None and read_mode(full_screen) is GrokMode.AGENT
        assert "always-approve" not in tmux("capture-pane", "-p", "-t", full_pane).stdout
        assert config_value() == 'permission_mode = "ask"', config_path.read_text()

        refused = await use_case.change(ask_id, PermissionPreset.FULL_ACCESS)
        assert not refused.changed
        assert "not offered for a running Grok session" in (refused.reason or "")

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
        assert ask_screen is not None and read_mode(ask_screen) is GrokMode.AGENT
        raw = tmux("capture-pane", "-p", "-t", ask_pane).stdout
        assert "keep this draft" in raw and "·" not in border(raw)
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
