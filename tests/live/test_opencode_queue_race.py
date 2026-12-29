"""Live race: a queued item delivered around replacement must not become a duplicate prompt.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`), disposable home, loopback synthetic model and
private tmux socket. OpenCode's DELETE inbox route answers 204 for an unavailable item, so
the service cannot distinguish a cancellation from a delivery; replacement must be withheld as
uncertain and the synthetic replacement must never reach the model.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
from fake_tmux import FakeTerminal
from opencode_parity import report_measurement
from opencode_roster import put_on_roster

from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.application.services import SessionService
from remote_agents.application.session_queue import QueueMutation
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles, opencode_session_id

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2."
"""Whichever OpenCode 2 is installed. Pinned to 2.5.1 until 2026-12-29, when it could only skip."""
OPENCODE = ProfileId("opencode")


class _RaceModel:
    def __init__(self) -> None:
        self.release_first = threading.Event()
        self.queued_seen = threading.Event()
        self.seen: list[str] = []
        self.lock = threading.Lock()

    def handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                document = json.loads(raw)
                messages = document.get("messages", [])
                last_user = next(
                    (m for m in reversed(messages) if m.get("role") == "user"),
                    {"content": ""},
                )
                text = json.dumps(last_user.get("content", ""))
                with model.lock:
                    for marker in ("hello", "demo queued", "synthetic replacement"):
                        if marker in text and marker not in model.seen:
                            model.seen.append(marker)
                if "demo queued" in text:
                    model.queued_seen.set()
                if "hello" in text and not model.release_first.is_set():
                    model.release_first.wait(20)
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for content, reason in (
                        ({"role": "assistant", "content": "verified"}, None),
                        ({}, "stop"),
                    ):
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


async def test_a_delivery_racing_replacement_never_receives_the_synthetic_prompt(
    tmp_path: Path,
    request,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2")
    exe = Path(shutil.which("opencode") or "")
    version = subprocess.run(
        [exe, "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if not version.startswith(VERSION):
        pytest.skip(f"requires OpenCode 2, found {version}")
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "TERM": "xterm-256color",
    }
    project = tmp_path / "project"
    project.mkdir()
    settings = tmp_path / ".config/opencode/opencode.json"
    settings.parent.mkdir(parents=True)
    model = _RaceModel()
    server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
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
                            "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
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
    (settings.parent / "service.json").write_text('{"disabled":true}', encoding="utf-8")
    spool = tmp_path / "activity"
    install_agent_hooks(
        settings,
        provider="opencode",
        executable=Path(sys.executable),
        activity_directory=spool,
    )
    definition = next(p for p in closed_profiles() if p.profile_id == OPENCODE)
    servers = OpenCodeServer(exe, tmp_path, environment)
    session = SessionId.new()
    connection = open_database(tmp_path / "sessions.sqlite3", migrations=MIGRATIONS)
    store = SQLiteSessionStore(connection)
    try:

        def profile(address):  # noqa: ANN001 - test helper
            return build_launch_profile(
                definition, exe, session, environment, version=version, server=address
            )

        put_on_roster(spool, project, {session: opencode_session_id(str(session))})
        address = await servers.ensure(session, project, profile(None).environment)
        assert address is not None
        launch = profile(address)
        source = launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"]

        def tmux(*args):
            return subprocess.run(
                ["tmux", "-S", str(tmp_path / "test.sock"), *args],
                cwd=project,
                env=launch.environment,
                capture_output=True,
                timeout=8,
            )

        assert tmux("new-session", "-d", "-x", "100", "-y", "30", *launch.argv).returncode == 0
        await asyncio.sleep(2.0)
        record = SessionRecord(
            session,
            ProjectId("p" * 24),
            OPENCODE,
            SessionDisplayIdentity("Demo", "OpenCode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        await store.save(record)
        control = OpenCodeControl(servers, spool)
        service = SessionService(store, FakeTerminal(), control={OPENCODE: control})

        tmux("send-keys", "hello", "Enter")
        for _ in range(80):
            await asyncio.sleep(0.1)
            if "hello" in model.seen:
                break
        assert "hello" in model.seen, "the first turn never reached the model"
        assert await control.enqueue(session, "demo queued", token=uuid4().hex, delivery="queue")
        entries = await service.queued(session)
        assert entries is not None and len(entries) == 1, entries
        assert FileConversationMarks(spool).latest(str(session)) == source

        original_queued = control.queued
        raced = {"done": False}

        async def racy_queued(session_id):  # noqa: ANN001 - wraps the real read
            items = await original_queued(session_id)
            if items and not raced["done"]:
                raced["done"] = True
                # Let the provider finish the first turn and deliver the queued prompt right
                # after this read matched it and before any mutation could act on it.
                model.release_first.set()
                for _ in range(200):
                    await asyncio.sleep(0.1)
                    if model.queued_seen.is_set() and await original_queued(session_id) == ():
                        break
            return items

        control.queued = racy_queued  # type: ignore[method-assign]
        receipt = await service.replace_queued(session, entries[0], "synthetic replacement")
        await asyncio.sleep(1.5)

        assert raced["done"]
        assert receipt.mutation is QueueMutation.UNCERTAIN, receipt
        assert "kept" in (receipt.reason or "")
        assert "demo queued" in model.seen
        assert "synthetic replacement" not in model.seen
        assert "synthetic replacement" not in json.dumps([await original_queued(session)])
        assert control.affirmative_cancellation is False
        report_measurement(
            request,
            "queue.delivery_race",
            {
                "old_item_delivered_only": "demo queued" in model.seen
                and "synthetic replacement" not in model.seen,
                "synthetic_replacement_never_reached_model": "synthetic replacement"
                not in model.seen,
            },
            positive="demo queued" in model.seen,
            negative="synthetic replacement" not in model.seen,
        )
    finally:
        model.release_first.set()
        with contextlib.suppress(Exception):
            subprocess.run(
                ["tmux", "-S", str(tmp_path / "test.sock"), "kill-server"],
                capture_output=True,
                timeout=8,
            )
        with contextlib.suppress(Exception):
            await servers.stop(session)
        connection.close()
        server.shutdown()
        server.server_close()
        assert await servers.address(session) is None
        assert not servers._path(session).exists()
