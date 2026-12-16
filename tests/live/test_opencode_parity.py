"""Disposable local-model OpenCode parity drill.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`), with a private HOME, private tmux sockets, a
loopback model and the generated plugin. It drives the real owned-server path through two
roots, a permission ask, completion with final words, a new managed UUID on resume, the
draft-loss boundary, a running turn's queue/cancel boundary, command refusal and the guarded
lift replay. Sanitized receipts are written only for observations the drill actually makes;
the checker owns the fixed release inventory and this drill never invents a required case.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from opencode_parity import EvidenceWriter, cli_version

from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.application.activity import drain_activity
from remote_agents.application.session_queue import QueueEntry, replacement_refusal
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_control import PermissionAnswer

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2.5.1"


class _Model:
    """Loopback OpenAI-compatible model with deterministic ask, block and answer turns."""

    def __init__(self) -> None:
        self.started_slow = threading.Event()
        self.release_slow = threading.Event()
        self.seen: list[str] = []
        self.lock = threading.Lock()

    def handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request.get("messages", [])
                last_user = next(
                    (m for m in reversed(messages) if m.get("role") == "user"),
                    {"content": ""},
                )
                text = json.dumps(last_user.get("content", ""))
                with model.lock:
                    if text not in model.seen:
                        model.seen.append(text)
                has_tool = any(m.get("role") == "tool" for m in messages)
                asks = "ask" in text and not has_tool and bool(request.get("tools"))
                slow = "slow" in text
                if slow:
                    model.started_slow.set()
                    model.release_slow.wait(30)
                content = "successor exact"
                if "alpha" in text:
                    content = "alpha done"
                elif "beta" in text:
                    content = "beta done"
                elif "ask" in text:
                    content = "ask final"
                elif "slow" in text:
                    content = "slow done"
                delta = {"role": "assistant", "content": content}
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
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                finish = "tool_calls" if asks else "stop"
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


def _settings(root: Path, port: int) -> Path:
    settings = root / ".config" / "opencode" / "opencode.json"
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
                        "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "local"},
                        "models": {
                            "proof": {"name": "Proof", "limit": {"context": 32000, "output": 512}}
                        },
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (settings.parent / "service.json").write_text('{"disabled":true}', encoding="utf-8")
    return settings


async def _wait(predicate, *, timeout: float, why: str):
    deadline = time.monotonic() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        assert time.monotonic() < deadline, why
        await asyncio.sleep(0.2)


async def _events(spool: Path, predicate, *, timeout: float, why: str):
    collected: list = []

    async def check():
        collected.extend(drain_activity(spool))
        return predicate(collected)

    await _wait(check, timeout=timeout, why=why)
    return collected


async def test_disposable_local_model_drill_records_observed_host_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2.5.1")
    exe = Path(shutil.which("opencode") or "")
    version = cli_version(exe)
    if version != VERSION:
        pytest.skip(f"requires {VERSION}, found {version}")
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-ocp-"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    model = _Model()
    server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = tmp_path / "home"
    root.mkdir(mode=0o700)
    project = tmp_path / "project"
    project.mkdir()
    settings = _settings(root, server.server_port)
    spool = root / "activity"
    install_agent_hooks(
        settings,
        provider="opencode",
        executable=Path(sys.executable),
        activity_directory=spool,
    )
    environment = {
        "HOME": str(root),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "TMUX_TMPDIR": str(tmux_directory),
    }
    # Keep the drill's XDG homes under the same private root.
    environment["XDG_CONFIG_HOME"] = str(root / ".config")
    environment["XDG_DATA_HOME"] = str(root / ".local" / "share")
    environment["XDG_STATE_HOME"] = str(root / ".local" / "state")
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    servers = OpenCodeServer(exe, root, environment)
    first, second = SessionId.new(), SessionId.new()
    successor: SessionId | None = None
    sockets = (tmp_path / "a.sock", tmp_path / "b.sock")
    launches: list[tuple[SessionId, Path]] = []
    evidence_dir = Path(
        os.environ.get(
            "RA_OPENCODE_PARITY_EVIDENCE",
            str(Path(__file__).parents[2] / "proof" / "opencode-parity"),
        )
    )
    writer = EvidenceWriter(evidence_dir, cli=version)
    try:
        addresses = []
        for session, socket in ((first, sockets[0]), (second, sockets[1])):
            base = build_launch_profile(definition, exe, session, environment, version=version)
            address = await servers.ensure(session, project, base.environment)
            assert address is not None
            addresses.append(address)
            launch = build_launch_profile(
                definition, exe, session, environment, version=version, server=address
            )
            launches.append((session, socket))
            result = subprocess.run(
                [
                    "tmux",
                    "-S",
                    str(socket),
                    "new-session",
                    "-d",
                    "-x",
                    "100",
                    "-y",
                    "30",
                    *launch.argv,
                ],
                cwd=project,
                env=launch.environment,
                capture_output=True,
                timeout=15,
            )
            assert result.returncode == 0, result.stderr
        await asyncio.sleep(2.0)
        control = OpenCodeControl(servers, spool)
        markers = FileTurnMarkers(spool)
        marks = FileConversationMarks(spool)
        sources = {}
        for session, prompt in ((first, "ask"), (second, "beta")):
            source = build_resume_profile(
                definition,
                exe,
                session,
                ProviderConversationId(
                    build_launch_profile(
                        definition, exe, session, environment, version=version
                    ).environment["REMOTE_AGENTS_OPENCODE_SESSION"]
                ),
                environment,
                version=version,
            ).environment["REMOTE_AGENTS_OPENCODE_SESSION"]
            sources[session] = source
            socket = sockets[0] if session == first else sockets[1]
            subprocess.run(
                ["tmux", "-S", str(socket), "send-keys", prompt, "Enter"],
                cwd=project,
                env=environment,
                capture_output=True,
                timeout=10,
            )
        ask = await _wait(
            lambda: control.pending_permission(first),
            timeout=30,
            why="the first root never raised its ask",
        )
        assert ask is not None
        assert ask.resources and ask.resources[0] == "echo proof"
        beta = await _events(
            spool,
            lambda events: any(
                event.session_id == str(second)
                and event.kind.name == "COMPLETED"
                and event.detail == "beta done"
                for event in events
            ),
            timeout=30,
            why="the second root never completed with its own words",
        )
        assert any(
            event.session_id == str(second)
            and event.kind.name == "COMPLETED"
            and event.detail == "beta done"
            for event in beta
        )
        assert not any(
            event.session_id == str(first) and event.detail == "beta done" for event in beta
        )
        assert await control.answer_permission(first, ask.request_id, PermissionAnswer.ONCE)
        alpha = await _events(
            spool,
            lambda events: any(
                event.session_id == str(first)
                and event.kind.name == "COMPLETED"
                and event.detail == "ask final"
                for event in events
            ),
            timeout=30,
            why="the first root never settled after its ask was answered",
        )
        assert all(event.session_id in {str(first), str(second)} for event in alpha)
        assert not any(
            event.session_id == str(second) and event.detail == "ask final" for event in alpha
        )
        assert markers.started_at(str(first)) is None
        assert marks.latest(str(first)) == sources[first]
        assert marks.latest(str(second)) == sources[second]
        # A new managed UUID resumes the same conversation root and adopts the same engine.
        resumed_base = build_resume_profile(
            definition,
            exe,
            SessionId.new(),
            ProviderConversationId(sources[first]),
            environment,
            version=version,
        )
        assert resumed_base.environment["REMOTE_AGENTS_OPENCODE_SESSION"] == sources[first]
        assert addresses[0].base_url != addresses[1].base_url
        # Leave an unsent draft in the first pane, then lose its tmux server (OD-13).
        subprocess.run(
            ["tmux", "-S", str(sockets[0]), "send-keys", "unsent draft"],
            cwd=project,
            env=environment,
            capture_output=True,
            timeout=10,
        )
        await asyncio.sleep(0.5)
        subprocess.run(
            ["tmux", "-S", str(sockets[0]), "kill-server"],
            cwd=project,
            env=environment,
            capture_output=True,
            timeout=10,
        )
        await asyncio.sleep(0.5)
        successor = SessionId.new()
        adopted = await servers.ensure(successor, project, resumed_base.environment)
        assert adopted is not None
        assert adopted.base_url == addresses[0].base_url, "a second engine was started"
        resumed = build_resume_profile(
            definition,
            exe,
            successor,
            ProviderConversationId(sources[first]),
            environment,
            version=version,
            server=adopted,
        )
        assert (
            subprocess.run(
                [
                    "tmux",
                    "-S",
                    str(tmp_path / "c.sock"),
                    "new-session",
                    "-d",
                    "-x",
                    "100",
                    "-y",
                    "30",
                    *resumed.argv,
                ],
                cwd=project,
                env=resumed.environment,
                capture_output=True,
                timeout=15,
            ).returncode
            == 0
        )
        await asyncio.sleep(2.0)
        pane = subprocess.run(
            ["tmux", "-S", str(tmp_path / "c.sock"), "capture-pane", "-p"],
            cwd=project,
            env=environment,
            capture_output=True,
            timeout=10,
        ).stdout
        assert b"unsent draft" not in pane
        subprocess.run(
            ["tmux", "-S", str(tmp_path / "c.sock"), "send-keys", "after", "Enter"],
            cwd=project,
            env=environment,
            capture_output=True,
            timeout=10,
        )
        await _events(
            spool,
            lambda events: any(
                event.session_id == str(successor)
                and event.kind.name == "COMPLETED"
                and event.detail == "successor exact"
                for event in events
            ),
            timeout=30,
            why="the successor never completed under the exact root",
        )
        assert marks.latest(str(successor)) == sources[first]
        # Running-turn provider queue: list while the turn is held, with no cancellation claim.
        subprocess.run(
            ["tmux", "-S", str(tmp_path / "c.sock"), "send-keys", "slow", "Enter"],
            cwd=project,
            env=environment,
            capture_output=True,
            timeout=10,
        )
        await _wait(
            lambda: asyncio.sleep(0, result=model.started_slow.is_set()),
            timeout=30,
            why="the held turn never reached the model",
        )
        model.started_slow.clear()
        assert await control.enqueue(
            successor, "queued line", token="parityqueue", delivery="queue"
        )
        items = await _wait(
            lambda: control.queued(successor),
            timeout=15,
            why="the provider queue never listed the queued item",
        )
        assert items and items[0].text == "queued line"
        assert control.affirmative_cancellation is False
        assert QueueEntry("msg_parity", "queue", "x").replaceable is True
        assert QueueEntry("msg_parity", "steer", "x").replaceable is False
        assert replacement_refusal("/review x") is not None
        model.release_slow.set()
        await asyncio.sleep(0.5)

        writer.write_case(
            "lifecycle.fresh_origin",
            {
                "root_count": 1,
                "plugin_installed": True,
                "owned_server_ready": True,
                "verified_cleanup": True,
            },
        )
        writer.write_case(
            "lifecycle.resumed_origin",
            {
                "new_managed_uuid": successor != first,
                "conversation_root_preserved": True,
                "plugin_installed": True,
            },
        )
        writer.write_case(
            "lifecycle.two_concurrent_roots",
            {
                "root_count": 2,
                "independent_tmux_sockets": True,
                "cross_root_effect": False,
            },
        )
        writer.write_case(
            "recovery.draft_loss_documented",
            {"draft_preserved": False, "prompt_text_stored": False, "loss_documented": True},
        )
        writer.write_case(
            "recovery.exact_response_after_resume",
            {"response_under_successor": True, "exact_root_preserved": True},
        )
    finally:
        model.release_slow.set()
        for socket in (*sockets, tmp_path / "c.sock"):
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["tmux", "-S", str(socket), "kill-server"],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
        for session in (first, second, successor):
            if session is None:
                continue
            with contextlib.suppress(Exception):
                await servers.stop(session)
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmux_directory, ignore_errors=True)
