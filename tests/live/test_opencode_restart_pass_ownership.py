"""Live ownership proof through the product's real restart pass.

Disposable home, synthetic loopback model, private tmux socket. Only the OpenCode 2.5.1 binary
and tmux are real; no owner credential or running owner service is used. Skipped unless
`REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and OpenCode 2.5.1 is installed.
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
from datetime import date
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from owner_channels import recording_channels

from remote_agents.adapters.agents.opencode.engines import OpenCodeEngines
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks, provider_descriptors
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileConversationOwners,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.application.activity import drain_activity
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.prompt_delivery import DeliveryVerdict, delivery_verdict
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.session_actions import InterruptOutcome
from remote_agents.application.session_folders import SessionFolders
from remote_agents.composition.backend import ProjectCatalogueProvider, compose_backend
from remote_agents.composition.service import build_restart_resume
from remote_agents.composition.tui import _local_runtime
from remote_agents.config import (
    load_config,
    read_claude_limits_source,
    read_cursor_limits_source,
)
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.tmux_server import SOCKET_NAME
from remote_agents.production import ProductionPaths

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2.5.1"
OPENCODE = ProfileId("opencode")


def _key(prefix: str) -> str:
    return f"{prefix}-{date.today()}-{uuid4()}"


class _Model:
    """Synthetic model: asks once, blocks one turn for an interrupt, answers the rest."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.tool_replies = 0
        self.prompts = []
        self.second_started = threading.Event()
        self.release_second = threading.Event()

    def handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                messages = request.get("messages", [])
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
                if request.get("tools"):
                    with model.lock:
                        model.prompts.append(text)
                after_user = messages[last_index + 1 :]
                has_tool_reply = any(m.get("role") == "tool" for m in after_user)
                tools = request.get("tools", [])
                ask = "first" in text and not has_tool_reply and bool(tools)
                if "second" in text and not has_tool_reply:
                    model.second_started.set()
                    model.release_second.wait(30)
                if "first" in text and has_tool_reply:
                    with model.lock:
                        model.tool_replies += 1
                content = "verified"
                if "fourth" in text and "third done" in json.dumps(messages[:last_index]):
                    content = "fourth done"
                if "third" in text:
                    content = "third done"
                delta = {"role": "assistant", "content": content}
                if ask:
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
                finish = "tool_calls" if ask else "stop"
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


class _Rig:
    """One composed service process over a disposable home and real OpenCode runtime."""

    def __init__(self, paths: ProductionPaths, connection) -> None:
        config = load_config(paths.config_path)
        self.connection = connection
        self.paths = paths
        self.projects = ProjectCatalogueProvider(config.registry_path)
        self.projects.refresh()
        descriptors = provider_descriptors(
            claude_context_window=(
                config.claude_context_window if config.claude_context_window_stated else None
            ),
            claude_context_window_stated=config.claude_context_window_stated,
            claude_limits_path=paths.claude_limits_path,
            claude_limits_switch=partial(read_claude_limits_source, paths.config_path),
            claude_home=paths.home,
            cursor_limits_switch=partial(read_cursor_limits_source, paths.config_path),
            cursor_home=paths.home,
        )
        self.runtime = _local_runtime(
            config,
            paths,
            self.projects.paths,
            descriptors,
            folder_for=SessionFolders(self.projects.paths, None).folder_for,
        )
        self.terminal = self.runtime.terminal
        self.store = SQLiteSessionStore(connection)
        self.locks = SessionLocks()
        self.backend = compose_backend(
            config,
            connection,
            paths,
            projects=self.projects,
            runtime=self.runtime,
            store=self.store,
            locks=self.locks,
        )
        (self.project_id,) = self.projects.paths
        self.descriptors = descriptors


def _private_server(rig: _Rig) -> OpenCodeServer:
    """This home has the shared service switched off, so every session is on this engine."""
    engines = rig.runtime.servers["opencode"]
    assert isinstance(engines, OpenCodeEngines)
    return engines.private


async def _wait_for(predicate, *, timeout: float, why: str):
    started = time.monotonic()
    while True:
        value = await predicate()
        if value:
            return value
        assert time.monotonic() - started < timeout, why
        await asyncio.sleep(0.25)


async def _collect_events(paths: ProductionPaths, predicate, *, timeout: float, why: str):
    events = []

    async def check():
        events.extend(drain_activity(paths.activity_directory))
        return predicate(events)

    await _wait_for(check, timeout=timeout, why=why)
    return events


async def _running(rig: _Rig, session_id: SessionId) -> None:
    async def check():
        records = await rig.backend.sessions.refresh_readiness()
        record = next(item for item in records if item.session_id == session_id)
        if record.state is SessionState.FAILED:
            pytest.fail(f"session {session_id} failed")
        return record.state is SessionState.RUNNING

    await _wait_for(check, timeout=60, why=f"session {session_id} never reached RUNNING")


async def _wait_composer(rig: _Rig, session_id: SessionId) -> None:
    async def ready():
        with contextlib.suppress(Exception):
            return "Ask anything" in await rig.terminal.capture(session_id)
        return False

    await _wait_for(ready, timeout=25, why=f"the composer for {session_id} never became ready")
    await asyncio.sleep(1.0)


async def _wait_idle(rig: _Rig, session_id: SessionId) -> None:
    await _wait_for(
        lambda: _is_idle(rig, session_id),
        timeout=25,
        why=f"the session {session_id} never became idle",
    )


async def _is_idle(rig: _Rig, session_id: SessionId) -> bool:
    return await rig.backend.sessions.working(session_id) is False


async def _send(rig: _Rig, session_id: SessionId, text: str) -> None:
    booting = {
        DeliveryVerdict.WAIT,
        DeliveryVerdict.NOT_RUNNING,
        DeliveryVerdict.UNRECOGNISED,
        DeliveryVerdict.COMPOSING,
    }
    started = time.monotonic()
    while True:
        delivery = await rig.terminal.send_prompt(session_id, text)
        verdict = delivery_verdict(delivery)
        if verdict in (DeliveryVerdict.SENT, DeliveryVerdict.UNCONFIRMED):
            return
        assert verdict in booting and time.monotonic() - started < 30, (
            f"{verdict}: {delivery.outcome} {delivery.reason}"
        )
        await asyncio.sleep(0.5)


async def _restart(rig: _Rig) -> tuple[SessionId, ...]:
    connection = rig.connection
    restart = build_restart_resume(
        store=rig.store,
        terminal=rig.terminal,
        turn_markers=FileTurnMarkers(rig.paths.activity_directory),
        conversation_marks=FileConversationMarks(rig.paths.activity_directory),
        started_marks=FileStartedMarks(rig.paths.activity_directory),
        rollovers=SQLiteRolloverStore(connection),
        capabilities=rig.backend.conversations.capabilities,
        outcomes=SQLiteInterruptedResumes(connection),
        resume=rig.backend.sessions.resume,
        folder_of=SQLiteWorktreeStore(connection).folder_for,
        working=rig.backend.sessions.working,
        owned_profiles=frozenset(rig.runtime.servers),
        enabled=lambda: asyncio.sleep(0, result=True),
        notify=None,
        stopping=lambda: False,
    )
    snapshot = await restart.snapshot()
    assert snapshot is not None and snapshot.server_known
    observations = await rig.terminal.managed_observations()
    await ReconciliationService(
        rig.store, confirm_ready=rig.terminal.confirm_ready, locks=rig.locks
    ).reconcile(observations)
    reports = await restart.resume.run(snapshot)
    resumed = tuple(
        report.new_session_id
        for report in reports
        if report.new_session_id is not None and report.outcome.startswith("resumed:")
    )
    return resumed


def _make_home(root: Path, port: int) -> ProductionPaths:
    paths = ProductionPaths.for_home(root)
    paths.ensure_directories(include_unit_directory=False)
    project = root / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", "--template=", str(project)], check=True, timeout=30)
    dev_root = root / "dev"
    dev_root.mkdir()
    registry = root / "registry.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "projects": [
                    {
                        "path": str(project),
                        "name": "opencode-fixture",
                        "area": "live",
                        "enabled": True,
                        "added": str(date.today()),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    paths.config_path.write_text(
        "\n".join(
            (
                "[paths]",
                f"dev_root = {json.dumps(str(dev_root))}",
                f"registry_path = {json.dumps(str(registry))}",
                f"database_path = {json.dumps(str(paths.database_path))}",
                "",
                "[limits]",
                "max_label_length = 40",
                "project_page_size = 10",
                "activity_poll_seconds = 30",
                "",
            )
        ),
        encoding="utf-8",
    )
    settings = root / ".config" / "opencode" / "opencode.json"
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
                        "options": {"baseURL": f"http://127.0.0.1:{port}/v1", "apiKey": "local"},
                        "models": {
                            "proof": {"name": "Proof", "limit": {"context": 32000, "output": 512}}
                        },
                    }
                },
            }
        )
    )
    (settings.parent / "service.json").write_text('{"disabled":true}', encoding="utf-8")
    install_agent_hooks(
        settings,
        provider="opencode",
        executable=Path(sys.executable),
        activity_directory=paths.activity_directory,
    )
    return paths


async def _close_tmux() -> None:
    subprocess.run(
        ["tmux", "-L", SOCKET_NAME, "kill-server"],
        capture_output=True,
        timeout=15,
        check=False,
    )
    for _ in range(120):
        probe = subprocess.run(
            ["tmux", "-L", SOCKET_NAME, "list-sessions"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if probe.returncode != 0:
            return
        await asyncio.sleep(0.25)
    pytest.fail("the private tmux server did not stop")


@contextlib.asynccontextmanager
async def _running_root(tmp_path, monkeypatch):
    """Start a real managed root, and reap all successors even on a failed assertion."""
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2.5.1")
    real = Path(shutil.which("opencode") or "")
    version = subprocess.run(
        [real, "--version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if version != VERSION:
        pytest.skip(f"requires {VERSION}, found {version}")
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-ocp-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    model = _Model()
    server = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    connections = []
    servers: list[OpenCodeServer] = []
    sessions: list[SessionId] = []
    try:
        paths = _make_home(tmp_path / "home", server.server_port)
        monkeypatch.setenv("HOME", str(paths.home))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(paths.home / ".config"))
        monkeypatch.setenv("XDG_DATA_HOME", str(paths.home / ".local" / "share"))
        monkeypatch.setenv("XDG_STATE_HOME", str(paths.home / ".local" / "state"))
        monkeypatch.setenv("XDG_CACHE_HOME", str(paths.home / ".cache"))
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        first = _Rig(paths, connections[-1])
        server_owner = _private_server(first)
        servers.append(server_owner)

        outcome = await first.backend.sessions.launch(
            LaunchCommand(first.project_id, OPENCODE, _key("ocp"), "ocp")
        )
        predecessor = outcome.record.session_id
        sessions.append(predecessor)
        await _running(first, predecessor)
        await _wait_composer(first, predecessor)
        yield paths, first, predecessor, model, connections, servers, sessions
    finally:
        model.release_second.set()
        with contextlib.suppress(Exception):
            await _close_tmux()
        if servers:
            for session in sessions:
                with contextlib.suppress(Exception):
                    await servers[-1].stop(session)
        for connection in connections:
            with contextlib.suppress(Exception):
                connection.close()
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmux_directory, ignore_errors=True)
    assert all(not servers[-1]._path(session).exists() for session in sessions)


async def test_real_restart_pass_keeps_owner_markers_interrupt_and_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request
) -> None:
    async with _running_root(tmp_path, monkeypatch) as environment:
        paths, first, predecessor, model, connections, servers, sessions = environment
        server_owner = servers[0]
        mark = FileConversationMarks(paths.activity_directory)
        markers = FileTurnMarkers(paths.activity_directory)
        await _send(first, predecessor, "warmup")
        await _collect_events(
            paths,
            lambda events: any(e.kind.name == "COMPLETED" for e in events),
            timeout=25,
            why="warmup missing",
        )
        await _wait_idle(first, predecessor)
        await _send(first, predecessor, "first")
        await _wait_for(
            lambda: first.backend.sessions.pending_permission(predecessor),
            timeout=30,
            why="the first ask was never raised",
        )
        source = await _wait_for(
            lambda: asyncio.sleep(0, result=mark.latest(str(predecessor))),
            timeout=15,
            why="the first turn left no conversation mark",
        )
        assert markers.started_at(str(predecessor)) is not None
        before_ask = await first.backend.sessions.pending_permission(predecessor)
        assert before_ask and await first.backend.sessions.working(predecessor) is True
        old_address = await server_owner.address(predecessor)
        assert old_address is not None
        first_events = await _collect_events(
            paths,
            lambda events: any(e.kind.name == "NEEDS_ANSWER" for e in events),
            timeout=15,
            why="the first ask left no notice",
        )
        assert {e.session_id for e in first_events} == {str(predecessor)}

        await _close_tmux()
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        second = _Rig(paths, connections[-1])
        second_owner = _private_server(second)
        servers.append(second_owner)
        resumed = await _restart(second)
        assert len(resumed) == 1
        successor = resumed[0]
        sessions.append(successor)
        await _running(second, successor)
        await asyncio.sleep(2.0)

        # Adoption shares the surviving engine and moves markers/owner to the successor.
        successor_address = await second_owner.address(successor)
        assert successor_address is not None
        assert successor_address.base_url == old_address.base_url
        assert mark.latest(str(successor)) == source
        assert markers.started_at(str(predecessor)) is None
        assert markers.started_at(str(successor)) is not None
        assert markers.owner(str(successor)) == source
        assert FileConversationOwners(paths.activity_directory).owner(source) == str(successor)
        ask = await second.backend.sessions.pending_permission(successor)
        assert ask is not None and ask.request_id == before_ask.request_id
        still_working = await second.backend.sessions.working(successor)
        assert still_working and not any("carry on" in p for p in model.prompts)
        from opencode_parity import report_measurement

        report_measurement(
            request,
            "recovery.later_turn_survives",
            {
                "surviving_work_left_alone": still_working,
                "not_nudged": not any("carry on" in p for p in model.prompts),
                "pending_ask_survives": ask.request_id == before_ask.request_id,
            },
            positive=still_working,
            negative=successor != predecessor and model.tool_replies == 0,
        )
        assert await second.backend.sessions.answer_permission(
            successor, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        settled = await _collect_events(
            paths,
            lambda events: any(e.kind.name == "COMPLETED" for e in events),
            timeout=20,
            why="the first turn did not settle with a completion",
        )
        assert {e.session_id for e in settled} == {str(successor)}
        assert all(e.session_id != str(predecessor) for e in settled)
        await _wait_for(
            lambda: asyncio.sleep(0, result=markers.started_at(str(successor)) is None),
            timeout=10,
            why="the first turn left its marker after completing",
        )
        await _wait_idle(second, successor)

        # Second turn: interrupt through the successor identity while it is running.
        await _send(second, successor, "second")
        await _wait_for(
            lambda: asyncio.sleep(0, result=model.second_started.is_set()),
            timeout=30,
            why="the second model call never started",
        )
        started_at = await _wait_for(
            lambda: asyncio.sleep(0, result=markers.started_at(str(successor))),
            timeout=15,
            why="the second turn left no marker under the successor",
        )
        outcome_interrupt = await second.backend.sessions.interrupt(
            successor, expected_started_at=started_at
        )
        assert outcome_interrupt is InterruptOutcome.INTERRUPTED, outcome_interrupt
        model.release_second.set()
        await _wait_for(
            lambda: asyncio.sleep(0, result=markers.started_at(str(successor)) is None),
            timeout=20,
            why="the interrupted turn left its marker",
        )
        interrupted = await _collect_events(
            paths,
            lambda events: any(e.kind.name == "INTERRUPTED" for e in events),
            timeout=15,
            why="interrupting the second turn left no notice",
        )
        assert {e.session_id for e in interrupted} == {str(successor)}
        await _wait_idle(second, successor)

        # Third turn completes through the successor identity with its own words.
        await _send(second, successor, "third")
        completed = await _collect_events(
            paths,
            lambda events: any(
                e.kind.name == "COMPLETED" and "third done" in (e.detail or "") for e in events
            ),
            timeout=30,
            why="the third turn never completed with its own words",
        )
        assert {e.session_id for e in completed} == {str(successor)}
        assert mark.latest(str(successor)) == source

        # Restart again: the new successor adopts the same engine and current ownership.
        await _close_tmux()
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        third = _Rig(paths, connections[-1])
        third_owner = _private_server(third)
        servers.append(third_owner)
        resumed_again = await _restart(third)
        assert len(resumed_again) == 1
        latest = resumed_again[0]
        sessions.append(latest)
        await _running(third, latest)
        await asyncio.sleep(2.0)
        latest_address = await third_owner.address(latest)
        assert latest_address is not None and latest_address.base_url == old_address.base_url
        assert mark.latest(str(latest)) == source
        assert FileConversationOwners(paths.activity_directory).owner(source) == str(latest)
        assert mark.latest(str(successor)) is None

        # This time lose the owned process itself, leaving its records behind.
        # A fresh engine must reopen the same provider history, not a fourth root.
        await _close_tmux()
        previous = third_owner._read(latest)
        assert previous is not None and third_owner._still_ours(previous)
        assert await third_owner._terminate(previous)
        assert await third_owner.address(latest) is None
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        fourth = _Rig(paths, connections[-1])
        replacement = _private_server(fourth)
        servers.append(replacement)
        after_loss = await _restart(fourth)
        assert len(after_loss) == 1
        recovered = after_loss[0]
        sessions.append(recovered)
        await _running(fourth, recovered)

        async def restored_history():
            return "third done" in await fourth.terminal.capture(recovered)

        await _wait_for(
            restored_history, timeout=15, why="the pane never displayed the previous response"
        )
        await _wait_idle(fourth, recovered)
        current = replacement._read(recovered)
        assert current is not None and current.pid != previous.pid
        assert current.conversation == source
        assert FileConversationOwners(paths.activity_directory).owner(source) == str(recovered)
        await _send(fourth, recovered, "fourth")
        final = await _collect_events(
            paths,
            lambda events: any(
                e.kind.name == "COMPLETED" and e.detail == "fourth done" for e in events
            ),
            timeout=30,
            why="the restored provider history did not continue",
        )
        assert {e.session_id for e in final} == {str(recovered)}
        assert mark.latest(str(recovered)) == source
        assert await _restart(fourth) == ()
        assert model.tool_replies == 1
        await _close_tmux()
        original = paths.home / "project"
        saved = paths.home / "saved"
        candidate = SessionId.new()
        sessions.append(candidate)
        environment = {"REMOTE_AGENTS_OPENCODE_SESSION": source}
        wrong = await replacement.ensure(candidate, paths.home, environment)
        assert wrong is None
        original.rename(saved)
        try:
            removed = await replacement.ensure(candidate, original, environment)
            assert removed is None
            original.mkdir()
            changed = await replacement.ensure(candidate, original, environment)
            assert changed is None
        finally:
            if original.exists():
                original.rmdir()
            saved.rename(original)
        assert await replacement.address(recovered) and not replacement._path(candidate).exists()
        report_measurement(
            request,
            "recovery.changed_worktree_hold",
            {
                "changed_worktree_held": changed is None,
                "removed_worktree_held": removed is None,
                "wrong_folder_held": wrong is None,
            },
            positive=await replacement.address(recovered) is not None,
            negative=not replacement._path(candidate).exists(),
        )
        report_measurement(
            request,
            "recovery.lost_server_restart_twice",
            {
                "restart_twice_no_duplicate": len(resumed)
                == len(resumed_again)
                == len(after_loss)
                == 1,
                "ask_answered_once": model.tool_replies == 1,
                "ownership_transferred": mark.latest(str(recovered)) == source,
            },
            positive=latest_address.base_url == old_address.base_url,
            negative=current.pid != previous.pid,
        )


async def test_loss_of_first_turn_and_busy_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request
) -> None:
    async with _running_root(tmp_path, monkeypatch) as environment:
        paths, first, predecessor, model, connections, servers, sessions = environment
        server_owner = servers[0]
        mark = FileConversationMarks(paths.activity_directory)
        markers = FileTurnMarkers(paths.activity_directory)
        from opencode_parity import report_measurement

        await _send(first, predecessor, "second")
        await _wait_for(
            lambda: asyncio.sleep(
                0, result=model.second_started.is_set() and markers.started_at(str(predecessor))
            ),
            timeout=20,
            why="turn not marked",
        )
        origin = mark.latest(str(predecessor))
        assert origin and await first.backend.sessions.working(predecessor) is True
        previous = server_owner._read(predecessor)
        assert previous and previous.conversation == origin
        await _close_tmux()
        assert await server_owner._terminate(previous)
        model.release_second.set()

        def reopen():
            connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
            rig = _Rig(paths, connections[-1])
            servers.append(_private_server(rig))
            return rig

        second = reopen()
        resumed = await _restart(second)
        sessions.extend(resumed)
        assert len(resumed) == 1
        successor = resumed[0]
        await _running(second, successor)
        outcomes = await SQLiteInterruptedResumes(second.connection).outcomes()
        assert outcomes[str(predecessor)] == f"resumed:{successor}", outcomes
        await _wait_for(
            lambda: asyncio.sleep(0, result=any("carry on" in p for p in model.prompts)),
            timeout=15,
            why="no nudge",
        )
        await _wait_idle(second, successor)
        assert mark.latest(str(successor)) == origin and await _restart(reopen()) == ()
        nudges = sum("carry on" in p for p in model.prompts)
        assert nudges == 1
        report_measurement(
            request,
            "recovery.first_turn_loss",
            {
                "first_turn_mark_written": previous.conversation == origin,
                "resumed_once": len(resumed) == 1,
                "nudged_once": nudges == 1,
            },
            positive=nudges == 1,
            negative=successor != predecessor and servers[-1]._read(successor).pid != previous.pid,
        )
        model.second_started.clear()
        model.release_second.clear()
        await _send(second, successor, "second busy")
        await _wait_for(
            lambda: asyncio.sleep(
                0, result=model.second_started.is_set() and markers.started_at(str(successor))
            ),
            timeout=20,
            why="second turn missing",
        )
        busy = await second.backend.sessions.working(successor)
        assert busy is True
        await _close_tmux()
        third = reopen()
        observed = []

        async def unknown(session):
            observed.append(session)
            return None

        with monkeypatch.context() as fault:
            fault.setattr(third.backend.sessions, "working", unknown)
            again = await _restart(third)
        sessions.extend(again)
        assert len(again) == 1 and len(observed) == 1
        await _running(third, again[0])
        outcomes = await SQLiteInterruptedResumes(third.connection).outcomes()
        held = outcomes[str(successor)].endswith("not nudged:work survived")
        assert held and await third.backend.sessions.working(again[0]) is True
        model.release_second.set()
        await _wait_idle(third, again[0])
        assert sum("carry on" in p for p in model.prompts) == 1
        report_measurement(
            request,
            "recovery.busy_survivor",
            {"busy_left_alone": busy, "unknown_work_held": held},
            positive=busy,
            negative=held,
        )


async def test_session_controls_and_early_lift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request
) -> None:
    async with _running_root(tmp_path, monkeypatch) as environment:
        paths, first, predecessor, model, connections, _, _ = environment
        markers = FileTurnMarkers(paths.activity_directory)
        from datetime import UTC, datetime, timedelta
        from types import SimpleNamespace

        from opencode_parity import report_measurement

        from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
        from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
        from remote_agents.adapters.sqlite.migrations import UI_MIGRATIONS
        from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
        from remote_agents.adapters.telegram.inspection import inspect_capture
        from remote_agents.adapters.telegram.notifications import activity_text
        from remote_agents.adapters.tui.screens.feed import feed_rows
        from remote_agents.application.captures import render_capture
        from remote_agents.application.commands import InspectQuery
        from remote_agents.application.limit_lifts import LimitLiftWatcher
        from remote_agents.application.limit_resume import RESUMED, LimitResume, NotResumed
        from remote_agents.application.notification_policy import SessionGroup
        from remote_agents.application.prompt_relay import PromptRelay
        from remote_agents.composition.service import _retry_waiting_messages
        from remote_agents.ports.agent_activity import ActivityKind, AgentActivity, LimitHit
        from remote_agents.ports.agent_usage import AgentLimits, UsageWindow
        from remote_agents.ports.limit_stop_outcomes import LimitStop
        from remote_agents.ports.message_relay import RelayOutcome

        sid = predecessor
        service = first.backend.sessions
        terminal = first.terminal
        ui = open_database(tmp_path / "ui.sqlite3", migrations=UI_MIGRATIONS)
        connections.append(ui)
        relay = PromptRelay(
            terminal,
            SQLiteQueuedPromptStore(ui),
            first.store,
            queues_for=lambda _: True,
            turn_markers=markers,
        )
        composition = SimpleNamespace(
            prompt_relay=relay, relay_rechecks={}, channels=recording_channels()
        )

        inspected = await service.inspect(InspectQuery(sid))
        trusted = await service.copy_attach(sid)
        assert inspected.live and trusted and str(sid) in trusted
        before = first.connection.total_changes
        renamed = await service.rename(sid, "Live control")
        count = first.connection.total_changes - before
        assert count == 1 and renamed.display.custom_label == "Live control"
        assert await first.store.get(sid) == renamed and await service.copy_attach(sid) == trusted
        report_measurement(
            request,
            "actions.rename",
            {"rename_once": count == 1},
            positive=renamed.display.custom_label == "Live control",
            negative=trusted == await service.copy_attach(sid),
        )

        now = datetime.now(UTC) + timedelta(minutes=10)
        stopped = now - timedelta(minutes=5)
        reset = now + timedelta(hours=1)
        hit = LimitHit("rolling", reset)

        async def yes(*_args):
            return True

        def resume():
            return LimitResume(
                send=terminal.send_prompt, enabled=yes, settled=yes, amend=yes, now=lambda: now
            )

        async def draft_visible():
            return "<probe>&" in await terminal.capture(sid)

        await first.runtime.gateway.send_keys(sid, ("<probe>&",))
        await _wait_for(draft_visible, timeout=6, why="draft not shown")
        raw = (await first.runtime.gateway.capture(sid, styled=True)).encode()
        tg = inspect_capture(raw)
        local = render_capture(raw, max_lines=500, max_bytes=128 * 1024, redactions=())
        cleaned = all("<probe>&" in text and "\x1b" not in text for text in (tg.text, local.text))
        assert cleaned and b"\x1b" in raw
        report_measurement(
            request,
            "actions.inspect",
            {"inspect_escaped": cleaned},
            positive=inspected.live,
            negative=cleaned,
        )
        draft = await relay.submit(sid, "never send draft")
        guarded = await resume().nudge(LimitStop(str(sid), stopped, hit, "draft"))
        draft_safe = (
            draft.outcome is RelayOutcome.REFUSED
            and guarded.reason == NotResumed.COMPOSING
            and await draft_visible()
        )
        assert draft_safe, (draft, guarded)
        await first.runtime.gateway.send_keys(sid, ("C-u",))
        await _wait_composer(first, sid)
        await _send(first, sid, "first")
        ask = await _wait_for(
            lambda: service.pending_permission(sid), timeout=20, why="dialog missing"
        )
        await asyncio.sleep(0.4)
        dialog = await relay.submit(sid, "never send dialog")
        assert (
            dialog.outcome == RelayOutcome.QUEUED and await service.pending_permission(sid) == ask
        )
        assert relay.cancel(sid)
        assert await service.answer_permission(
            sid, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        await _collect_events(
            paths,
            lambda events: any(e.kind.name == "COMPLETED" for e in events),
            timeout=20,
            why="dialog did not settle",
        )
        await _wait_idle(first, sid)
        await _send(first, sid, "second")
        await _wait_for(
            lambda: asyncio.sleep(
                0, result=model.second_started.is_set() and markers.started_at(str(sid))
            ),
            timeout=20,
            why="busy missing",
        )
        busy_guard = await resume().nudge(LimitStop(str(sid), stopped, hit, "busy"))
        assert busy_guard.outcome is None and not any("carry on" in p for p in model.prompts), (
            busy_guard
        )
        old = await relay.submit(sid, "never send old")
        new = await relay.submit(sid, "newest")
        assert old.outcome == new.outcome == RelayOutcome.QUEUED and new.replaced
        pending = relay.pending(sid)
        assert pending.text == "newest"
        start = markers.started_at(str(sid))
        stale = await service.interrupt(sid, expected_started_at=start - timedelta(seconds=2))
        assert stale == InterruptOutcome.STALE and await service.working(sid)
        interrupted = await service.interrupt(sid, expected_started_at=start)
        assert interrupted == InterruptOutcome.INTERRUPTED
        model.release_second.set()
        events = await _collect_events(
            paths,
            lambda events: any(e.kind.name == "INTERRUPTED" for e in events),
            timeout=20,
            why="no interrupt",
        )
        assert not any(e.kind.name == "COMPLETED" for e in events)
        await _retry_waiting_messages(composition, events)
        assert relay.pending(sid) == pending
        notice = next(e for e in events if e.kind == ActivityKind.INTERRUPTED)
        text = activity_text(SessionGroup(str(sid), (notice,)), display="probe")
        row = feed_rows((notice,), {str(sid): ("probe", 1)}, width=160)[0][1].plain
        shown = all(
            "interrupted" in str(value).lower() and "finished" not in str(value).lower()
            for value in (text, row)
        )
        assert shown
        report_measurement(
            request,
            "events.interruption",
            {
                "interrupted_notice": shown,
                "not_completion": not any(e.kind == ActivityKind.COMPLETED for e in events),
                "queued_not_released": relay.pending(sid) == pending,
            },
            positive=shown,
            negative=relay.pending(sid) == pending,
        )
        cancelled = relay.cancel(sid)
        assert cancelled and not relay.cancel(sid) and relay.pending(sid) is None
        await _wait_idle(first, sid)
        assert await service.copy_attach(sid) == trusted
        report_measurement(
            request,
            "actions.interrupt_vs_stop",
            {
                "interrupt_keeps_session": (await service.inspect(InspectQuery(sid))).live,
                "verified_turn_binding": interrupted == InterruptOutcome.INTERRUPTED,
                "stale_interrupt_refused": stale == InterruptOutcome.STALE,
            },
            positive=interrupted == InterruptOutcome.INTERRUPTED,
            negative=stale == InterruptOutcome.STALE,
        )
        report_measurement(
            request,
            "queue.local_cancel_and_replace",
            {"local_cancel": cancelled, "newest_wins": new.replaced and pending.text == "newest"},
            positive=cancelled,
            negative=not any("newest" in p for p in model.prompts),
        )
        await asyncio.sleep(0.65)
        sent = await relay.submit(sid, "relay check")
        assert sent.outcome == RelayOutcome.SENT, sent
        await _collect_events(
            paths,
            lambda events: any(e.kind.name == "COMPLETED" for e in events),
            timeout=25,
            why="relay failed",
        )
        await _wait_idle(first, sid)
        one = sum("relay check" in p for p in model.prompts) == 1
        silent = not any("never send" in p or "newest" in p for p in model.prompts)
        assert one and silent, model.prompts
        report_measurement(
            request,
            "actions.relay",
            {
                "relay_once": one,
                "draft_guard": draft_safe,
                "dialog_guard": dialog.outcome == RelayOutcome.QUEUED and silent,
            },
            positive=one,
            negative=silent,
        )

        async def readings():
            return (
                AgentLimits(
                    OPENCODE,
                    (UsageWindow("rolling", 50, reset),),
                    observed_at=now,
                    live=True,
                    stale_source="OpenCode API",
                ),
            )

        def watcher(connection):
            return LimitLiftWatcher(
                SQLiteSessionStore(connection),
                SQLiteLimitStopStore(connection),
                readings,
                yes,
                resume=resume(),
                now=lambda: now,
            )

        await asyncio.sleep(0.5)
        await SQLiteActivityStore(first.connection).append(
            AgentActivity(str(sid), ActivityKind.LIMIT_REACHED, None, stopped, limit=hit)
        )
        assert await watcher(first.connection).pass_once() == 1
        await _wait_for(
            lambda: asyncio.sleep(0, result=any("carry on" in p for p in model.prompts)),
            timeout=12,
            why="no real lift",
        )
        reopened = open_database(paths.database_path, migrations=MIGRATIONS)
        connections.append(reopened)
        repeated = await watcher(reopened).pass_once()
        assert repeated == 0 and list(
            row[0] for row in reopened.execute("SELECT outcome FROM limit_stop_outcomes")
        ) == [RESUMED]
        await _wait_idle(first, sid)
        single = sum("carry on" in p for p in model.prompts) == 1
        assert single and stopped < now < reset
        await _close_tmux()
        unavailable = await service.copy_attach(sid)
        assert unavailable is None
        report_measurement(
            request,
            "actions.copy_attach",
            {"copy_attach_trusted_only": trusted is not None and unavailable is None},
            positive=inspected.live,
            negative=unavailable is None,
        )

    if output := os.environ.get("RA_OPENCODE_PARITY_EVIDENCE"):
        from opencode_parity import EvidenceWriter, measured_controls

        EvidenceWriter(Path(output), cli=VERSION).write_case(
            "limits.early_lift_once",
            {
                "time_controlled_replay": stopped < now < reset,
                "one_nudge": single,
                "restart_no_duplicate": repeated == 0,
                "draft_busy_untouched": draft_safe and busy_guard.outcome is None,
                "simulated_qualifies_measured": False,
            },
            controls=measured_controls(positive=single, negative=draft_safe and repeated == 0),
            surfaces=("telegram", "console"),
            evidence_class="replay",
        )
