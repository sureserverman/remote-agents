"""A resume keeps the engine that holds the surviving ask, and settles it once through it.

Measured 2026-12-16, and the reason Task 2.3 was reopened: after the pane was lost the
predecessor's OpenCode server still held the running turn and its pending permission request,
while a successor started on its own server under the same root held neither. The repair is
that a session which resumes a conversation adopts the live server already serving it, so the
successor's controls address that conversation and can settle the ask exactly once — with one
engine, not two.

Skipped unless `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and OpenCode 2 is installed. It starts a
disposable home, a local loopback model and a private tmux socket, and cleans all three up.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_control import PermissionAnswer

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2.5.1"


def _handler():
    from http.server import BaseHTTPRequestHandler

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asks = "shell" in [tool["function"]["name"] for tool in request.get("tools", [])]
            asks = asks and not any(m["role"] == "tool" for m in request["messages"])
            delta = {"role": "assistant", "content": "verified"}
            if asks:
                delta = {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "proof",
                            "type": "function",
                            "function": {
                                "name": "shell",
                                "arguments": '{"command":"echo proof","description":"Fixture"}',
                            },
                        }
                    ],
                }
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            finish = "tool_calls" if asks else "stop"
            for content, reason in ((delta, None), ({}, finish)):
                chunk = {
                    "id": "chatcmpl-proof",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "proof",
                    "choices": [{"index": 0, "delta": content, "finish_reason": reason}],
                }
                if reason:
                    chunk["usage"] = {
                        "prompt_tokens": 80,
                        "completion_tokens": 7,
                        "total_tokens": 87,
                    }
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")

    return Handler


async def _wait_for_ask(api: OpenCodeApi, conversation: str, deadline: float) -> list[dict]:
    import asyncio

    while True:
        rows = await api.pending_permissions(conversation)
        if rows:
            return rows
        if deadline <= 0:
            return []
        await asyncio.sleep(0.2)
        deadline -= 0.2


async def test_a_resumed_pane_shares_the_engine_and_settles_the_ask_once(tmp_path: Path) -> None:
    import asyncio

    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2")
    exe = Path(shutil.which("opencode"))
    project = tmp_path / "project"
    project.mkdir()
    environment = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "TERM": "xterm-256color"}
    model = ThreadingHTTPServer(("127.0.0.1", 0), _handler())
    threading.Thread(target=model.serve_forever, daemon=True).start()

    settings = tmp_path / ".config/opencode/opencode.json"
    settings.parent.mkdir(parents=True)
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
                            "baseURL": f"http://127.0.0.1:{model.server_port}/v1",
                            "apiKey": "local",
                        },
                        "models": {
                            "proof": {"name": "Proof", "limit": {"context": 32000, "output": 512}}
                        },
                    }
                },
            }
        )
    )
    (settings.parent / "service.json").write_text('{"disabled":true}')
    version = subprocess.run(
        [exe, "--version"], cwd=project, env=environment, capture_output=True, text=True, check=True
    ).stdout.strip()
    if version != VERSION:
        pytest.skip(f"requires {VERSION}, found {version}")
    spool = tmp_path / "activity"
    install_agent_hooks(
        settings,
        provider="opencode",
        executable=Path(sys.executable),
        activity_directory=spool,
    )

    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    servers = OpenCodeServer(exe, tmp_path, environment)
    session, successor = SessionId.new(), SessionId.new()
    socket = tmp_path / "tmux.sock"

    def profile(address):
        return build_launch_profile(
            definition, exe, session, environment, version=version, server=address
        )

    def resume(address):
        return build_resume_profile(
            definition,
            exe,
            successor,
            ProviderConversationId(launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"]),
            environment,
            version=version,
            server=address,
        )

    def tmux(*args):
        return subprocess.run(
            ["tmux", "-S", str(socket), *args],
            cwd=project,
            env=launch.environment,
            capture_output=True,
            timeout=10,
        )

    launch = profile(None)
    try:
        address = await servers.ensure(session, project, launch.environment)
        assert address is not None
        launch = profile(address)
        conversation = launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"]
        api = OpenCodeApi(address)
        assert tmux("new-session", "-d", "-x", "100", "-y", "30", *launch.argv).returncode == 0
        await asyncio.sleep(2.0)
        tmux("send-keys", "hello", "Enter")
        assert await _wait_for_ask(api, conversation, deadline=12.0), "no ask was raised"
        tmux("kill-server")
        await asyncio.sleep(0.8)

        adopted = await servers.ensure(successor, project, resume(None).environment)
        assert adopted is not None
        assert adopted.base_url == address.base_url, "a second engine was started"
        resumed = resume(adopted)
        assert tmux("new-session", "-d", "-x", "100", "-y", "30", *resumed.argv).returncode == 0
        await asyncio.sleep(2.0)
        assert b"Allow once" in tmux("capture-pane", "-p").stdout, "the ask is not in the pane"

        control = OpenCodeControl(servers, spool)
        ask = await control.pending_permission(successor)
        assert ask is not None, "the successor's controls cannot see the surviving ask"
        assert await control.answer_permission(
            successor, ask.request_id, PermissionAnswer.REJECT, expected=ask
        )
        await asyncio.sleep(0.8)
        assert await control.pending_permission(successor) is None
        assert await control.pending_permission(session) is None, "the ask was settled once"
    finally:
        tmux("kill-server")
        await servers.stop(successor)
        await servers.stop(session)
        model.shutdown()
        model.server_close()
        assert await servers.address(session) is None
