"""Live drill: when a new OpenCode conversation can take the stored default model.

Measured on real OpenCode in a throwaway HOME, with a loopback stand-in model and no login. The
panes run on `scripts/dev/drill_tmux.sh`'s private server. OpenCode makes a conversation at its
first prompt, so two are compared: one the service creates before the pane opens, with a model and
no permission rules, and one left to the first prompt. The record is
`docs/acceptance-opencode-first-prompt-model.md`.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.live_acceptance

_ROOT = Path(__file__).resolve().parents[2]


def test_a_conversation_created_at_launch_answers_its_first_prompt_on_the_default_model(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1")
    for needed in ("opencode", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sockets = Path(tempfile.mkdtemp(prefix="ra-ocmodel-", dir="/tmp"))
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
                "opencode-first-prompt-model",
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
    print(done.stdout)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


class _Model:
    """A stand-in provider that runs `touch NAME` when a prompt asks, and keeps each request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.lock = threading.Lock()

    def first_for(self, marker: str) -> str | None:
        """The model the first tool-carrying request about `marker` named."""
        with self.lock:
            return next((model for model, text in self.requests if marker in text), None)

    def handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = body.get("messages", [])
                last = max(
                    (i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1
                )
                text = json.dumps(messages[last].get("content", "")) if last >= 0 else ""
                tools = body.get("tools") or []
                if tools:  # a title request carries none and may use another model
                    with model.lock:
                        model.requests.append((str(body.get("model")), text))
                ran = any(m.get("role") == "tool" for m in messages[last + 1 :])
                match = re.search(r"touch [A-Za-z0-9_.-]+", text)
                delta: dict[str, object] = {"role": "assistant", "content": "done"}
                finish = "stop"
                if tools and match and not ran:
                    arguments = json.dumps({"command": match.group(0), "description": "Fixture"})
                    call = {
                        "index": 0,
                        "id": "proof",
                        "type": "function",
                        "function": {"name": "shell", "arguments": arguments},
                    }
                    delta = {"role": "assistant", "tool_calls": [call]}
                    finish = "tool_calls"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                usage = {"prompt_tokens": 80, "completion_tokens": 7, "total_tokens": 87}
                for piece, reason in ((delta, None), ({}, finish)):
                    chunk = {
                        "id": "chatcmpl-proof",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": body.get("model"),
                        "choices": [{"index": 0, "delta": piece, "finish_reason": reason}],
                    } | ({"usage": usage} if reason else {})
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.wfile.write(b"data: [DONE]\n\n")

        return Handler


async def _until(predicate, *, timeout: float, why):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = await predicate()
        if value:
            return value
        await asyncio.sleep(0.25)
    raise AssertionError(why())


async def _drill_async() -> None:
    sys.path.insert(0, str(_ROOT))

    from remote_agents.adapters.agents.opencode.api import OpenCodeApi
    from remote_agents.adapters.agents.opencode.server import OpenCodeServer
    from remote_agents.adapters.agents.registry import program_table
    from remote_agents.adapters.tmux.profiles import build_launch_profile
    from remote_agents.domain.cli_generation import declare_programs
    from remote_agents.domain.models import ProfileId, SessionId
    from remote_agents.domain.profiles import closed_profiles, opencode_session_id

    declare_programs(program_table())
    exe = Path(shutil.which("opencode") or "").resolve()
    version = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, check=True, timeout=20
    ).stdout.strip()
    print(f"version: {version}")
    home = Path(os.environ["HOME"]).resolve()
    project = home / "project"
    project.mkdir()
    state_dir = home / ".local/state/remote-agents"
    spool = state_dir / "activity"
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)

    model = _Model()
    model_server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=model_server.serve_forever, daemon=True).start()
    limit = {"context": 32000, "output": 512}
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
                            "proof": {"name": "Proof", "limit": limit},
                            "second": {"name": "Second", "limit": limit},
                        },
                    }
                },
            }
        ),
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
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))

    def tmux(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *args],
            capture_output=True,
            text=True,
            timeout=15,
        )

    async def drive(name: str, *, create: bool) -> str | None:
        """Open one pane, prompt it, and answer with the model its first request named."""
        session_id = SessionId.new()
        conversation = opencode_session_id(str(session_id))
        address = await servers.ensure(
            session_id, project, server_env | {"REMOTE_AGENTS_OPENCODE_SESSION": conversation}
        )
        assert address is not None, "the owned OpenCode server did not start"
        api = OpenCodeApi(address)

        def capture() -> str:
            return tmux("capture-pane", "-p", "-t", f"={name}:").stdout

        try:
            assert await api.session_status(conversation) == 404
            if create:
                status, _ = await api._request(
                    "POST",
                    "/api/session",
                    {"id": conversation, "location": {"directory": str(project)}},
                )
                print(f"{name}: create without rules -> {status}")
                assert status == 200
                status = await api.set_model(conversation, "second", "proof")
                print(f"{name}: model before the pane -> {status}")
                assert status == 204
                status, rules = await api.permission_rules(conversation)
                print(f"{name}: rules after the create -> {status} {rules}")
                assert status == 200 and not rules
            launch = build_launch_profile(
                definition, exe, session_id, server_env, version=version, server=address
            )
            for key, value in launch.environment.items():
                assert tmux("set-environment", "-g", key, value).returncode == 0
            opened = tmux(
                *("new-session", "-d", "-s", name, "-x", "140", "-y", "45"),
                *("-c", str(project), *launch.argv),
            )
            assert opened.returncode == 0, opened.stderr
            await _until(
                lambda: asyncio.sleep(
                    0, result="Ask anything" in capture() or "Build ·" in capture()
                ),
                timeout=30,
                why=lambda: f"the pane never drew its composer:\n{capture()}",
            )
            await asyncio.sleep(2.0)
            line = next((row.strip() for row in capture().splitlines() if "Build ·" in row), "")
            print(f"{name}: composer line -> {line}")
            if not create:
                assert await api.session_status(conversation) == 404, (
                    "the open pane created its conversation before a prompt"
                )
            marker = f"{name}-ran"
            assert (
                tmux("send-keys", "-t", f"={name}:", "-l", f"run `touch {marker}`").returncode == 0
            )
            assert tmux("send-keys", "-t", f"={name}:", "Enter").returncode == 0

            async def asked() -> list:
                return await api.pending_permissions(conversation)

            rows = await _until(
                asked, timeout=30, why=lambda: f"the shell tool never asked:\n{capture()}"
            )
            assert not (project / marker).exists(), "the owner's own ask rule was lost"
            print(f"{name}: the owner's shell rule asked -> {rows[0].get('action')}")
            assert await api.reply_permission(conversation, rows[0]["id"], "reject")
            return model.first_for(marker)
        finally:
            tmux("kill-session", "-t", f"={name}:")
            with contextlib.suppress(Exception):
                await servers.stop(session_id)

    try:
        created = await drive("created", create=True)
        print(f"created: first request's model -> {created}")
        left = await drive("left", create=False)
        print(f"left: first request's model -> {left}")
    finally:
        model_server.shutdown()
        model_server.server_close()
    assert left == "proof", "a conversation left to its first prompt should start on the agent's"
    assert created == "second", "the first request named another model than the default"


if __name__ == "__main__":
    asyncio.run(_drill_async())
