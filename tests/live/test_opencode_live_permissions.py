"""Live drill: the service's own pass changes a running OpenCode session's rules.

Measured on real OpenCode 2.6.7 in a throwaway HOME, with a loopback stand-in model and no
login. The pane runs on `scripts/dev/drill_tmux.sh`'s private server. A session started on
Ask is moved to Full access through `build_permission_apply_pass` and its next shell tool runs
with no question; changed back to Ask, the next shell tool asks before it runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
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


def test_a_running_opencode_session_follows_a_live_permission_change(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1")
    for needed in ("opencode", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sockets = Path(tempfile.mkdtemp(prefix="ra-ocperm-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "OPENCODE_", "XDG_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [
                str(_ROOT / "scripts/dev/drill_tmux.sh"),
                "opencode-live-permissions",
                sys.executable,
                __file__,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


class _Model:
    def __init__(self) -> None:
        self.seen: list[str] = []
        self.lock = threading.Lock()

    def handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = body.get("messages", [])
                last_index = next(
                    (
                        i
                        for i in reversed(range(len(messages)))
                        if messages[i].get("role") == "user"
                    ),
                    -1,
                )
                last_user = messages[last_index] if last_index >= 0 else {"content": ""}
                text = json.dumps(last_user.get("content", ""))
                with model.lock:
                    if text not in model.seen:
                        model.seen.append(text)
                has_tool = any(m.get("role") == "tool" for m in messages[last_index + 1 :])
                tools = [tool["function"]["name"] for tool in body.get("tools", [])]
                delta: dict[str, object] = {"role": "assistant", "content": "done"}
                if tools and not has_tool:
                    match = re.search(r"touch [A-Za-z0-9_.-]+", text)
                    if match:
                        delta = {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "proof",
                                    "type": "function",
                                    "function": {
                                        "name": "shell",
                                        "arguments": json.dumps(
                                            {"command": match.group(0), "description": "Fixture"}
                                        ),
                                    },
                                }
                            ],
                        }
                finish = "tool_calls" if delta.get("tool_calls") else "stop"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece, reason in ((delta, None), ({}, finish)):
                    chunk = {
                        "id": "chatcmpl-proof",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": "proof",
                        "choices": [{"index": 0, "delta": piece, "finish_reason": reason}],
                    }
                    if reason:
                        chunk["usage"] = {
                            "prompt_tokens": 80,
                            "completion_tokens": 7,
                            "total_tokens": 87,
                        }
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(b"data: [DONE]\n\n")

        return Handler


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

    from remote_agents.adapters.agents.mode_changes import FileModeChanges
    from remote_agents.adapters.agents.opencode import descriptor as opencode_descriptor
    from remote_agents.adapters.agents.opencode.permissions import (
        RULES,
        OpenCodeSessionRules,
    )
    from remote_agents.adapters.agents.opencode.server import OpenCodeServer
    from remote_agents.adapters.agents.registry import program_table
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tmux.profiles import build_launch_profile
    from remote_agents.application.permission_presets import (
        PermissionSettings,
        SessionPermissions,
    )
    from remote_agents.composition.limits_source import ConfigPermissionSetting
    from remote_agents.composition.service import build_permission_apply_pass
    from remote_agents.domain.cli_generation import declare_programs
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.domain.profiles import (
        PermissionPreset,
        closed_profiles,
        opencode_session_id,
    )
    from remote_agents.ports.live_permissions import LivePermissionsContext

    declare_programs(program_table())
    opencode = ProfileId("opencode")
    exe = Path(shutil.which("opencode") or "").resolve()
    version = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, check=True, timeout=20
    ).stdout.strip()
    home = Path(os.environ["HOME"]).resolve()
    project = home / "project"
    project.mkdir(parents=True, exist_ok=True)
    state_dir = home / ".local/state/remote-agents"
    state_dir.mkdir(parents=True, exist_ok=True)
    spool = state_dir / "activity"
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)

    model = _Model()
    model_server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=model_server.serve_forever, daemon=True).start()
    settings = home / ".config/opencode/opencode.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "model": "proof/proof",
                "permissions": [{"action": "shell", "resource": "*", "effect": "ask"}],
                "provider": {
                    "proof": {
                        "name": "Proof",
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {
                            "baseURL": f"http://127.0.0.1:{model_server.server_port}/v1",
                            "apiKey": "local",
                        },
                        "models": {
                            "proof": {"name": "Proof", "limit": {"context": 32000, "output": 512}}
                        },
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (settings.parent / "service.json").write_text('{"disabled":true}', encoding="utf-8")

    server_env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
    }
    servers = OpenCodeServer(
        executable=exe,
        state_directory=state_dir,
        environment=server_env,
        activity_directory=spool,
    )
    session_id = SessionId.new()
    conversation = opencode_session_id(str(session_id))
    connection = open_database(state_dir / "sessions.sqlite3")
    stop_pass = asyncio.Event()
    pass_task: asyncio.Task | None = None
    api = None
    try:
        address = await servers.ensure(
            session_id,
            project,
            server_env | {"REMOTE_AGENTS_OPENCODE_SESSION": conversation},
        )
        assert address is not None, "the owned OpenCode server did not start"
        assert await OpenCodeSessionRules().set(
            address, conversation, project, PermissionPreset.ASK
        )
        from remote_agents.adapters.agents.opencode.api import OpenCodeApi

        api = OpenCodeApi(address)

        definition = next(p for p in closed_profiles() if p.profile_id == opencode)
        launch = build_launch_profile(
            definition, exe, session_id, server_env, version=version, server=address
        )

        def tmux(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )

        # The drill's server predates this launch, so its global environment is what a new
        # session inherits: put this launch's environment there (including the minted server
        # credential), rather than trusting a client's own environment to reach the pane.
        for key, value in launch.environment.items():
            changed = tmux("set-environment", "-g", key, value)
            assert changed.returncode == 0, changed.stderr
        started = tmux(
            "new-session",
            "-d",
            "-s",
            "liveperm",
            "-x",
            "140",
            "-y",
            "45",
            "-c",
            str(project),
            *launch.argv,
        )
        assert started.returncode == 0, started.stderr

        def capture() -> str:
            return tmux("capture-pane", "-p", "-t", "=liveperm:").stdout

        await _until(
            lambda: asyncio.sleep(
                0,
                result="Ask anything" in capture() or "Build ·" in capture(),
            ),
            timeout=30,
            why=(
                "the OpenCode pane never drew its composer:\n"
                f"{capture()}\n{tmux('list-windows', '-a').stdout}"
            ),
        )
        await asyncio.sleep(2.0)

        store = SQLiteSessionStore(connection)
        bindings = SQLitePermissionBindings(connection)
        record = SessionRecord(
            session_id,
            ProjectId("p" * 24),
            opencode,
            SessionDisplayIdentity("project", "OpenCode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        await store.save(record, permissions=PermissionPreset.ASK)

        descriptor = opencode_descriptor()
        changes = FileModeChanges(state_dir)
        live = descriptor.live_permissions(
            LivePermissionsContext(
                activity_directory=spool,
                pane=None,
                present_conversation=None,
                mode_changes=changes,
                servers={opencode: servers},
            )
        )
        permission_settings = PermissionSettings(
            ConfigPermissionSetting(state_dir / "config.toml"),
            profiles={opencode: descriptor.permission_presets},
            names={opencode: descriptor.name},
            live_permissions={opencode: live},
        )
        use_case = SessionPermissions(permission_settings, bindings, store)
        apply_pass = build_permission_apply_pass(
            store=store,
            descriptors=(descriptor,),
            activity_directory=spool,
            connection=connection,
            live_appliers={str(opencode): live},
            mode_changes=changes,
        )

        async def serve_pass() -> None:
            while not stop_pass.is_set():
                await apply_pass.run_once()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_pass.wait(), 0.2)

        pass_task = asyncio.create_task(serve_pass())

        async def applied(preset: PermissionPreset) -> None:
            async def current():
                state = await bindings.state(session_id)
                return state is not None and state.applied is preset and state.failure is None

            await _until(
                current,
                timeout=20,
                why=f"the permission pass did not apply {preset.value}: "
                f"{await bindings.state(session_id)}",
            )

        await applied(PermissionPreset.ASK)
        status, rules = await api.permission_rules(conversation)
        assert status == 200 and rules == RULES[PermissionPreset.ASK]

        change = await use_case.change(session_id, PermissionPreset.FULL_ACCESS)
        assert change.changed, change
        await applied(PermissionPreset.FULL_ACCESS)
        status, rules = await api.permission_rules(conversation)
        assert status == 200 and rules == RULES[PermissionPreset.FULL_ACCESS]

        def send(text: str) -> None:
            assert tmux("send-keys", "-t", "=liveperm:", "-l", text).returncode == 0
            assert tmux("send-keys", "-t", "=liveperm:", "Enter").returncode == 0

        send("please run `touch full-access-ran`")
        await _until(
            lambda: asyncio.sleep(0, result=(project / "full-access-ran").exists()),
            timeout=25,
            why="the shell tool did not run under Full access: "
            f"pending {await api.pending_permissions(conversation)}\n{capture()}",
        )
        assert await api.pending_permissions(conversation) == []

        change = await use_case.change(session_id, PermissionPreset.ASK)
        assert change.changed, change
        await applied(PermissionPreset.ASK)
        status, rules = await api.permission_rules(conversation)
        assert status == 200 and rules == RULES[PermissionPreset.ASK]

        send("please run `touch asked-again-ran`")

        async def pending_nonempty() -> bool:
            return bool(await api.pending_permissions(conversation))

        await _until(
            pending_nonempty,
            timeout=25,
            why=f"the second shell tool never asked for permission:\n{capture()}",
        )
        assert not (project / "asked-again-ran").exists(), "the second write ran unasked"
        await _until(
            lambda: asyncio.sleep(0, result="Permission required" in capture()),
            timeout=5,
            why=f"the pane did not draw the permission question:\n{capture()}",
        )
        row = (await api.pending_permissions(conversation))[0]
        assert await api.reply_permission(conversation, row["id"], "reject")

        async def no_pending() -> bool:
            return not await api.pending_permissions(conversation)

        await _until(
            no_pending,
            timeout=10,
            why=f"the rejected question stayed pending:\n{capture()}",
        )
        assert not (project / "asked-again-ran").exists()
    finally:
        stop_pass.set()
        if pass_task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(pass_task, 10)
        with contextlib.suppress(Exception):
            subprocess.run(
                ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], "kill-session", "-t", "=liveperm:"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        if api is not None:
            with contextlib.suppress(Exception):
                rows = await api.pending_permissions(conversation)
                if rows:
                    await api.reply_permission(conversation, rows[0]["id"], "reject")
            with contextlib.suppress(Exception):
                await api.interrupt_family(
                    conversation,
                    deadline_seconds=5.0,
                    require_confirmed_interrupts=False,
                )
        with contextlib.suppress(Exception):
            await servers.stop(session_id)
        connection.close()
        model_server.shutdown()
        model_server.server_close()


if __name__ == "__main__":
    asyncio.run(_drill_async())
