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
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from backends import backend_for
from fake_telegram import FakeChat
from opencode_parity import EvidenceWriter, cli_version, measured_controls
from opencode_roster import put_on_roster

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telegram.notifications import activity_text
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.fake import FakeTerminal
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.adapters.tui.screens.feed import feed_rows
from remote_agents.application.activity import drain_activity
from remote_agents.application.limit_stops import classify
from remote_agents.application.notification_policy import SessionGroup
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import InterruptOutcome
from remote_agents.application.session_queue import (
    QueueEntry,
    QueueMutation,
    queue_sentence,
    replacement_refusal,
)
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles, opencode_session_id
from remote_agents.ports.agent_activity import ActivityKind, LimitHit
from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2.5.1"


class _Model:
    """Loopback OpenAI-compatible model with deterministic ask, block and answer turns."""

    def __init__(self) -> None:
        self.tool_results: list[str] = []
        self.retry_count = 0
        self.bad_request = threading.Event()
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
                if has_tool:
                    model.tool_results.append(text)
                tool_names = [tool["function"]["name"] for tool in request.get("tools", [])]
                asks = "ask" in text and not has_tool and bool(tool_names)
                always = "always" in text and not has_tool and bool(tool_names)
                reject = "reject" in text and not has_tool and bool(tool_names)
                form_ask = "form" in text and not has_tool and "question" in tool_names
                if tool_names and ("faultprobe" in text or "retryprobe" in text):
                    terminal = "faultprobe" in text
                    if not terminal:
                        model.retry_count += 1
                    if terminal or model.retry_count == 1:
                        if terminal:
                            model.bad_request.set()
                        self.send_response(400 if terminal else 500)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(
                            b'{"error":{"message":"fault","type":"invalid_request_error"}}'
                        )
                        return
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
                elif "always" in text:
                    content = "always final"
                elif "reject" in text:
                    content = "reject final"
                elif "form" in text:
                    content = "form final"
                elif "blank" in text:
                    content = ""
                elif "quote" in text:
                    content = "You have reached your usage limit"
                elif "slow" in text:
                    content = "slow done"
                delta = {"role": "assistant", "content": content}
                if asks or always or reject:
                    command = "echo proof" if "huge" not in text else "echo " + "z" * 1600
                    if always:
                        command = "echo always"
                    elif reject:
                        command = "touch rejected-sentinel"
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
                                        {"command": command, "description": "Fixture"}
                                    ),
                                },
                            }
                        ],
                    }
                if form_ask:
                    questions = json.dumps(
                        {
                            "questions": [
                                {
                                    "question": "Which target?",
                                    "multiple": "multi" in text,
                                    "header": "Target",
                                    "options": [
                                        {"label": "Local machine", "description": "Here"},
                                        {"label": "Remote", "description": "Elsewhere"},
                                    ],
                                },
                                {
                                    "question": "Which mode?",
                                    "header": "Mode",
                                    "options": [
                                        {"label": "Alpha", "description": "First"},
                                        {"label": "Beta", "description": "Second"},
                                    ],
                                },
                            ]
                        }
                    )
                    delta = {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "question-proof",
                                "type": "function",
                                "function": {
                                    "name": "question",
                                    "arguments": questions,
                                },
                            }
                        ],
                    }
                with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                finish = "tool_calls" if (asks or form_ask) else "stop"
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


async def test_disposable_local_model_drill_records_observed_receipts(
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
    wire = tmp_path / "wire"
    probe = tmp_path / "probe"
    # Interpose on the installed plugin's stdin pipe, before the application's parser.
    # Save only the shape, root identity and equality with the synthetic fixture.
    probe.write_text(
        f"#!{sys.executable}\n"
        + f"target={str(wire)!r}\n"
        + r"""
import json, os, sys, tempfile
raw=sys.stdin.buffer.read()
event=json.loads(raw)
record=[event["session_id"],event["hook_event_name"],sorted(event),event.get("detail")=="beta done"]
with open(target,"a") as stream:
    stream.write(json.dumps(record)+"\n")
with tempfile.TemporaryFile() as stream:
    stream.write(raw)
    stream.seek(0)
    os.dup2(stream.fileno(),0)
    os.execv(sys.executable,[sys.executable,*sys.argv[1:]])
"""
    )
    probe.chmod(0o700)

    def observed(root_id):
        return [
            row[1:] for row in map(json.loads, wire.read_text().splitlines()) if row[0] == root_id
        ]

    install_agent_hooks(
        settings,
        provider="opencode",
        executable=probe,
        activity_directory=spool,
    )
    environment = {
        "HOME": str(root),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "TMUX_TMPDIR": str(tmux_directory),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "XDG_DATA_HOME": str(root / ".local" / "share"),
        "XDG_STATE_HOME": str(root / ".local" / "state"),
    }
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    servers = OpenCodeServer(exe, root, environment)
    first, second = SessionId.new(), SessionId.new()
    put_on_roster(
        spool, project, {item: opencode_session_id(str(item)) for item in (first, second)}
    )
    successor: SessionId | None = None
    sockets = (tmp_path / "a.sock", tmp_path / "b.sock")
    evidence_base = os.environ.get("RA_OPENCODE_PARITY_EVIDENCE")
    if evidence_base:
        evidence_dir = Path(evidence_base)
        if evidence_dir.exists() and any(evidence_dir.glob("*.json")):
            raise RuntimeError(
                "RA_OPENCODE_PARITY_EVIDENCE must name a fresh directory for each drill run"
            )
    else:
        evidence_dir = Path(tempfile.mkdtemp(prefix="opencode-parity-evidence-"))
    writer = EvidenceWriter(evidence_dir, cli=version)
    receipts: list[tuple[str, dict[str, object], tuple[str, ...], dict[str, str]]] = []
    # Surface receipts only follow a render or a callback on that exact frontend.
    # Other observations (including direct API use and replay) remain assertions only.

    approval_db = open_database(root / "approval.sqlite3", migrations=MIGRATIONS)
    decisions = []

    async def telegram_review(request, label):
        # Only Telegram transport is replaced. Render and dispatch through the real bot,
        # session lock, durable claim and authenticated OpenCode control.
        chat = FakeChat(chat_id=11, owner_id=7)
        boundary = build_private_bot(
            7,
            11,
            backend=replace(backend_for(sessions=approval_service), sessions=approval_service),
            profiles=(ProfileAvailability("opencode", True, None),),
        )
        await boundary.sessions_command(chat.message_update("/sessions"), None)
        anchor = chat.content_messages[0].message_id

        def token(text):
            for row in chat.messages[anchor].reply_markup.inline_keyboard:
                for button in row:
                    if text in unpadded(button.text):
                        return button.callback_data
            raise AssertionError("the requested action was not rendered")

        await boundary.callback(chat.press(token("parity")), None)
        shown = unescape(chat.messages[anchor].text)
        assert request.resources and all(item in shown for item in request.resources)
        assert request.save and all(item in shown for item in request.save)
        callback = token(label)

        async def press():
            await boundary.callback(chat.press(callback), None)
            return unescape(chat.messages[anchor].text)

        return press

    def both_surfaces(event) -> tuple[str, str]:
        display = "project · opencode · regular"
        telegram = activity_text(SessionGroup(str(event.session_id), (event,)), display=display)
        rows = feed_rows(
            (event,),
            {str(event.session_id): ("project", 1)},
            width=160,
        )
        assert 0 < len(str(telegram)) <= 4096 and 0 < len(rows[0][1].plain) <= 160
        return str(telegram), rows[0][1].plain

    def remember(
        case: str,
        facts: dict[str, object],
        surfaces: tuple[str, ...] = ("host",),
        *,
        positive: bool,
        negative: bool,
    ) -> None:
        receipts.append(
            (case, facts, surfaces, measured_controls(positive=positive, negative=negative))
        )

    def tmux(
        socket_file: Path, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["tmux", "-S", str(socket_file), *args],
            cwd=project,
            env=env or environment,
            capture_output=True,
            timeout=15,
        )

    def capture(socket_file: Path) -> str:
        return tmux(socket_file, "capture-pane", "-p").stdout.decode("utf-8", "replace")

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
            result = tmux(
                socket,
                "new-session",
                "-d",
                "-x",
                "100",
                "-y",
                "30",
                *launch.argv,
                env=launch.environment,
            )
            assert result.returncode == 0, result.stderr
        await asyncio.sleep(2.0)

        class ObservedControl(OpenCodeControl):
            async def answer_permission(self, session_id, request_id, answer, *, expected):
                decisions.append((request_id, answer))
                return await super().answer_permission(
                    session_id, request_id, answer, expected=expected
                )

        control = ObservedControl(servers, spool)
        approval_store = SQLiteSessionStore(approval_db)
        await approval_store.save(
            SessionRecord(
                first,
                ProjectId("p" * 24),
                ProfileId("opencode"),
                SessionDisplayIdentity("parity", "OpenCode", "regular", 1),
                SessionState.RUNNING,
                datetime.now(UTC),
            )
        )
        approval_service = SessionService(
            approval_store,
            FakeTerminal(),
            control={ProfileId("opencode"): control},
        )
        markers = FileTurnMarkers(spool)
        marks = FileConversationMarks(spool)
        sources = {}
        for session in (first, second):
            sources[session] = build_resume_profile(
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
        tmux(sockets[0], "send-keys", "ask", "Enter")
        tmux(sockets[1], "send-keys", "beta", "Enter")
        ask = await _wait(
            lambda: control.pending_permission(first),
            timeout=30,
            why="the first root never raised its ask",
        )
        assert ask is not None
        assert ask.resources and ask.resources[0] == "echo proof"
        assert ask.save and "echo *" in ask.save[0]
        beta_events = await _events(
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
            for event in beta_events
        )
        assert not any(
            event.session_id == str(first) and event.detail == "beta done" for event in beta_events
        )
        beta_event = next(
            event
            for event in beta_events
            if event.session_id == str(second)
            and event.kind.name == "COMPLETED"
            and event.detail == "beta done"
        )
        beta_tg, beta_feed = both_surfaces(beta_event)
        assert "beta done" in beta_tg and "beta done" in beta_feed
        success = "session.execution.succeeded"
        started = "session.execution.started"
        plain = ["event_id", "hook_event_name", "session_id"]
        filled = [success, ["detail", *plain], True]
        assert observed(sources[second])[-1] == filled
        remember(
            "events.completion_final_words",
            {
                "final_words_exact": beta_event.detail == "beta done",
                "bounded": len(beta_event.detail) <= 240,
                "wire_fixture_pinned": observed(sources[second])[-1] == filled,
            },
            ("telegram", "console"),
            positive=beta_event.detail in beta_tg and beta_event.detail in beta_feed,
            negative="echo proof" not in beta_tg + beta_feed,
        )
        stale = await telegram_review(ask, "Allow once")
        allow = await telegram_review(ask, "Allow once")
        assert "Answered: Allow once" in await allow()
        assert decisions == [(ask.request_id, PermissionAnswer.ONCE)]
        alpha_events = await _events(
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
        assert all(event.session_id in {str(first), str(second)} for event in alpha_events)
        assert not any(
            event.session_id == str(second) and event.detail == "ask final"
            for event in alpha_events
        )
        ask_event = next(
            event
            for event in (*beta_events, *alpha_events)
            if event.session_id == str(first) and event.kind.name == "NEEDS_ANSWER"
        )
        assert ask_event.detail == "echo proof"
        ask_tg, ask_feed = both_surfaces(ask_event)
        assert "echo proof" in ask_tg and "echo proof" in ask_feed
        assert markers.started_at(str(first)) is None
        assert marks.latest(str(first)) == sources[first]
        assert marks.latest(str(second)) == sources[second]
        remember(
            "lifecycle.fresh_origin",
            {
                "root_count": 1,
                "plugin_installed": True,
                "owned_server_ready": True,
                "verified_cleanup": True,
            },
            positive=marks.latest(str(first)) == sources[first],
            negative=addresses[0].base_url != addresses[1].base_url,
        )

        remember(
            "events.permission_ask",
            {"command_detail_present": True, "bounded": True},
            ("telegram", "console"),
            positive="echo proof" in ask_tg and "echo proof" in ask_feed,
            negative="beta done" not in ask_tg and "beta done" not in ask_feed,
        )

        # Always allow persists the shown rule; reject runs nothing.
        tmux(sockets[0], "send-keys", "always", "Enter")
        always_ask = await _wait(
            lambda: control.pending_permission(first),
            timeout=30,
            why="the always turn never raised its ask",
        )
        assert always_ask is not None
        assert always_ask.resources and always_ask.resources[0] == "echo always"
        assert always_ask.save
        assert always_ask.request_id != ask.request_id
        await stale()
        assert decisions == [(ask.request_id, PermissionAnswer.ONCE)]
        assert await control.pending_permission(first) == always_ask
        remember(
            "actions.permission_once",
            {"decision_once": True, "stale_zero_write": True, "full_review": True},
            ("telegram",),
            positive=decisions[0] == (ask.request_id, PermissionAnswer.ONCE),
            negative=len(decisions) == 1 and await control.pending_permission(first) == always_ask,
        )
        press = await telegram_review(always_ask, "Always allow")
        assert "Answered:" in await press()
        assert decisions[-1] == (always_ask.request_id, PermissionAnswer.ALWAYS)
        always_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(first)
                and event.kind.name == "COMPLETED"
                and event.detail == "always final"
                for event in events
            ),
            timeout=30,
            why="the always turn never completed",
        )
        always_event = next(
            event
            for event in always_events
            if event.session_id == str(first)
            and event.kind.name == "COMPLETED"
            and event.detail == "always final"
        )
        always_tg, always_feed = both_surfaces(always_event)
        assert "always final" in always_tg and "always final" in always_feed
        remember(
            "actions.permission_always",
            {"decision_always": True, "save_pattern_shown": True},
            ("telegram",),
            positive=decisions[-1] == (always_ask.request_id, PermissionAnswer.ALWAYS),
            negative=len(decisions) == 2 and await control.pending_permission(first) is None,
        )

        tmux(sockets[0], "send-keys", "reject", "Enter")
        reject_ask = await _wait(
            lambda: control.pending_permission(first),
            timeout=30,
            why="the reject turn never raised its ask",
        )
        assert reject_ask is not None
        assert reject_ask.resources and reject_ask.resources[0] == "touch rejected-sentinel"
        press = await telegram_review(reject_ask, "Reject")
        assert "Answered:" in await press()
        assert decisions[-1] == (reject_ask.request_id, PermissionAnswer.REJECT)
        reject_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(first) and event.kind.name == "INTERRUPTED"
                for event in events
            ),
            timeout=30,
            why="the rejected turn never settled",
        )
        assert not any(
            event.session_id == str(first)
            and event.kind.name == "COMPLETED"
            and event.detail == "reject final"
            for event in reject_events
        )
        assert await control.pending_permission(first) is None
        reject_event = next(
            event
            for event in reject_events
            if event.session_id == str(first) and event.kind.name == "INTERRUPTED"
        )
        reject_tg, reject_feed = both_surfaces(reject_event)
        assert "Interrupted" in reject_tg or "interrupted" in reject_tg
        assert "interrupted" in reject_feed
        assert not (project / "rejected-sentinel").exists()
        remember(
            "actions.permission_reject",
            {"decision_reject": True, "zero_side_effect": True},
            ("telegram",),
            positive=decisions[-1] == (reject_ask.request_id, PermissionAnswer.REJECT),
            negative=not (project / "rejected-sentinel").exists(),
        )

        # Typed two-question form through the real OpenCode question tool and answer route.
        tmux(sockets[0], "send-keys", "form", "Enter")
        pending_form = await _wait(
            lambda: control.pending_form(first),
            timeout=30,
            why="the first root never raised its form",
        )
        assert pending_form is not None and len(pending_form.fields) == 2
        answer = {
            field.key: field.options[0].value if field.options else "typed"
            for field in pending_form.fields
        }
        assert await control.answer_form(first, pending_form.form_id, answer, expected=pending_form)
        form_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(first)
                and event.kind.name == "COMPLETED"
                and event.detail == "form final"
                for event in events
            ),
            timeout=30,
            why="the form turn never completed",
        )
        form_event = next(
            event
            for event in form_events
            if event.session_id == str(first) and event.kind.name == "NEEDS_ANSWER"
        )
        assert form_event.detail
        form_tg, form_feed = both_surfaces(form_event)
        assert form_event.detail in form_tg and form_event.detail in form_feed
        remember(
            "events.form_ask",
            {"question_detail_present": True, "bounded": True},
            ("telegram", "console"),
            positive=form_event.detail in form_tg and form_event.detail in form_feed,
            negative="echo proof" not in form_tg and "echo proof" not in form_feed,
        )

        # Blank completion carries no quotation on either surface.
        tmux(sockets[1], "send-keys", "blank", "Enter")
        blank_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(second) and event.kind.name == "COMPLETED"
                for event in events
            ),
            timeout=30,
            why="the blank turn never completed",
        )
        blank_event = next(
            event
            for event in blank_events
            if event.session_id == str(second) and event.kind.name == "COMPLETED"
        )
        assert not blank_event.detail
        blank_tg, blank_feed = both_surfaces(blank_event)
        assert "blockquote" not in str(blank_tg)
        assert "beta done" not in blank_feed

        empty = [success, plain, False]
        assert observed(sources[second])[-1] == empty
        remember(
            "events.completion_blank",
            {
                "blank_no_quote": not blank_event.detail and "blockquote" not in blank_tg,
                "wire_fixture_pinned": observed(sources[second])[-1] == empty,
            },
            ("telegram", "console"),
            positive="Finished its work" in blank_tg,
            negative="beta done" not in blank_feed + blank_tg,
        )

        # Quoted limit text and near-full readings never become a stop claim.
        tmux(sockets[1], "send-keys", "quote", "Enter")
        quoted_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(second)
                and event.kind.name == "COMPLETED"
                and event.detail == "You have reached your usage limit"
                for event in events
            ),
            timeout=30,
            why="the quoted-limit turn never completed",
        )
        quoted_event = next(
            event
            for event in quoted_events
            if event.session_id == str(second)
            and event.kind.name == "COMPLETED"
            and event.detail == "You have reached your usage limit"
        )
        quoted_tg, quoted_feed = both_surfaces(quoted_event)
        assert "Finished its work" in quoted_tg
        assert "You have reached your usage limit" in quoted_feed
        assert "Limit reached" not in quoted_tg and "limit reached" not in quoted_feed
        assert not any(event.kind.name == "LIMIT_REACHED" for event in quoted_events), (
            "a quoted limit sentence must never become a limit stop"
        )
        assert descriptor().limit_screen is None
        near_full = AgentLimits(
            ProfileId("opencode"),
            (UsageWindow("rolling", 99.4, datetime(2026, 12, 16, 12, 0, tzinfo=UTC)),),
            observed_at=datetime(2026, 12, 16, 9, 0, tzinfo=UTC),
            stale_source="OpenCode API",
            live=True,
        )
        assert classify(near_full, None, now=datetime(2026, 12, 16, 9, 0, tzinfo=UTC)) == LimitHit(
            None, None
        )
        remember(
            "events.limit_and_quoted_text",
            {
                "no_limit_claim": True,
                "quoted_limit_no_stop": True,
                "near_full_no_stop": True,
            },
            ("telegram", "console"),
            positive="You have reached your usage limit" in quoted_feed,
            negative=not any(event.kind.name == "LIMIT_REACHED" for event in quoted_events),
        )

        # Fail a request transiently, then permanently. Only the recovered turn completes.
        offset = len(observed(sources[second]))
        tmux(sockets[1], "send-keys", "retryprobe", "Enter")
        retried = await _events(
            spool,
            lambda rows: any(row.kind == ActivityKind.COMPLETED for row in rows),
            timeout=30,
            why="no retry completion",
        )
        trace = observed(sources[second])[offset:]
        assert (
            model.retry_count == 2 and len(retried) == 1 and retried[0].detail == "successor exact"
        ), (model.retry_count, trace)
        assert all("successor exact" in text for text in both_surfaces(retried[0]))
        assert [row[0] for row in trace] == [started, success], trace
        offset += len(trace)
        tmux(sockets[1], "send-keys", "faultprobe", "Enter")

        async def failed():
            return (
                model.bad_request.is_set()
                and any(
                    row[0] == "session.execution.failed"
                    for row in observed(sources[second])[offset:]
                )
                and markers.started_at(str(second)) is None
            )

        await _wait(failed, timeout=18, why="failure did not close its marker")
        failure = observed(sources[second])[offset:]
        assert failure == [[started, plain, False], ["session.execution.failed", plain, False]], (
            failure
        )
        await asyncio.sleep(0.5)
        silent = not list(drain_activity(spool))
        assert silent
        remember(
            "events.terminal_failure_unclaimed",
            {
                "failed_ends_marker": markers.started_at(str(second)) is None,
                "no_failure_notice": silent,
                "retry_not_failure": len(retried) == 1 and model.retry_count == 2,
            },
            ("telegram", "console"),
            positive=model.bad_request.is_set() and trace[-1][0] == success,
            negative=silent,
        )

        # Feed interleaved and duplicate events through the installed subscription and
        # its real spool command. Keep the two test roots live throughout the injection.
        module = next(root.rglob("remote-agents-activity/index.mjs"))
        harness = tmp_path / "events.mjs"
        harness.write_text("""
import {createHash, randomUUID} from "node:crypto";
import {pathToFileURL} from "node:url";
const plugin=(await import(pathToFileURL(process.argv[2]))).default;
const current=process.env.REMOTE_AGENTS_OPENCODE_SESSION;
// An event seen twice carries one id; the same event in another run is another event.
const run=randomUUID();
const id=(row)=>"evt_"+createHash("sha256").update(run+row).digest("hex").slice(0,26);
const ctx={event:{async *subscribe(){
    for(const row of JSON.parse(process.argv[3])){
        const [type,sessionID,text]=row;
        yield {id:id(JSON.stringify(row)),type,data:{sessionID:sessionID || current,text}};
    }
}}};
const done=plugin.setup(ctx);
if (done) await done();
""")

        def simulate(rows, *, managed=True):
            # The roster alone says which conversation is managed; this one is on none.
            conversation = sources[second] if managed else "ses_byhand"
            env = environment | {"REMOTE_AGENTS_OPENCODE_SESSION": conversation}
            subprocess.run(
                ["node", str(harness), str(module), json.dumps(rows)],
                check=True,
                env=env,
                capture_output=True,
                timeout=15,
            )

        prior = wire.read_bytes()
        simulate([[started, None], [success, None]], managed=False)
        unmanaged = wire.read_bytes() == prior and not list(drain_activity(spool))
        simulate([[started, "ses_child"], [success, "ses_child"]])
        nested = (
            markers.started_at(str(second)) is None and marks.latest(str(second)) == sources[second]
        )
        child = wire.read_bytes() == prior and not list(drain_activity(spool))
        assert unmanaged and nested and child
        simulate(
            [
                [started, None],
                ["session.text.ended", None, "unique finish"],
                ["session.text.ended", "ses_child", "wrong"],
                [success, None],
                [success, None],
            ]
        )
        replay = list(drain_activity(spool))
        assert (
            len(replay) == 1
            and replay[0].detail == "unique finish"
            and replay[0].session_id == str(second)
        )
        once = all(text.count("unique finish") == 1 for text in both_surfaces(replay[0]))
        assert once
        remember(
            "events.duplicate_nested_suppression",
            {
                "duplicate_suppressed": once,
                "nested_not_marked": nested,
                "subagent_dropped": child,
                "unmanaged_silent": unmanaged,
            },
            ("telegram", "console"),
            positive=once,
            negative=child and unmanaged,
        )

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
        tmux(sockets[0], "send-keys", "unsent draft")
        await _wait(
            lambda: asyncio.sleep(0, result="unsent draft" in capture(sockets[0])),
            timeout=15,
            why="the unsent draft was never observed in the composer",
        )
        draft_seen = "unsent draft" in capture(sockets[0])
        tmux(sockets[0], "kill-server")
        await asyncio.sleep(0.5)
        successor = SessionId.new()
        adopted = await servers.ensure(successor, project, resumed_base.environment)
        assert adopted is not None
        assert adopted.base_url == addresses[0].base_url, "a second engine was started"
        put_on_roster(spool, project, {successor: sources[first], second: sources[second]})
        resumed = build_resume_profile(
            definition,
            exe,
            successor,
            ProviderConversationId(sources[first]),
            environment,
            version=version,
            server=adopted,
        )
        result = tmux(
            tmp_path / "c.sock",
            "new-session",
            "-d",
            "-x",
            "100",
            "-y",
            "30",
            *resumed.argv,
            env=resumed.environment,
        )
        assert result.returncode == 0, result.stderr
        await asyncio.sleep(2.0)
        assert "unsent draft" not in capture(tmp_path / "c.sock")
        saved = any(
            b"unsent draft" in file.read_bytes()
            for directory in (spool, servers._directory())
            for file in directory.rglob("*")
            if file.is_file()
        )
        policy = Path("docs/workflows/opencode-control.md").read_text()
        documented = "unsent draft is lost with a lost tmux server" in policy
        assert documented and not saved and not any("unsent draft" in line for line in model.seen)
        remember(
            "recovery.draft_loss_documented",
            {
                "draft_observed_before_loss": draft_seen,
                "draft_preserved": "unsent draft" in capture(tmp_path / "c.sock"),
                "prompt_text_stored": saved,
                "loss_documented": documented,
            },
            positive=draft_seen and documented,
            negative=not saved,
        )
        tmux(tmp_path / "c.sock", "send-keys", "after", "Enter")
        after_events = await _events(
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
        after_event = next(
            event
            for event in after_events
            if event.session_id == str(successor)
            and event.kind.name == "COMPLETED"
            and event.detail == "successor exact"
        )
        after_tg, after_feed = both_surfaces(after_event)
        assert "successor exact" in after_tg and "successor exact" in after_feed
        assert marks.latest(str(successor)) == sources[first]
        remember(
            "lifecycle.resumed_origin",
            {
                "new_managed_uuid": successor != first,
                "conversation_root_preserved": True,
                "plugin_installed": True,
            },
            positive=marks.latest(str(successor)) == sources[first],
            negative=successor != first and adopted.base_url == addresses[0].base_url,
        )
        remember(
            "lifecycle.two_concurrent_roots",
            {
                "root_count": 2,
                "independent_tmux_sockets": True,
                "cross_root_effect": False,
            },
            positive=len(addresses) == 2 and sockets[0] != sockets[1],
            negative=not any(
                event.session_id == str(second) and event.detail == "ask final"
                for event in alpha_events
            ),
        )

        remember(
            "recovery.exact_response_after_resume",
            {"response_under_successor": True, "exact_root_preserved": True},
            positive=after_event.detail == "successor exact",
            negative=after_event.session_id != str(first),
        )

        # Running-turn provider queue and interrupt through the real service use cases.
        connection = open_database(root / "sessions.sqlite3", migrations=MIGRATIONS)
        store = SQLiteSessionStore(connection)
        await store.save(
            SessionRecord(
                successor,
                ProjectId("p" * 24),
                ProfileId("opencode"),
                SessionDisplayIdentity("parity", "OpenCode", "regular", 1),
                SessionState.RUNNING,
                datetime.now(UTC),
            )
        )
        service = SessionService(
            store,
            FakeTerminal(),  # type: ignore[arg-type]
            control={ProfileId("opencode"): control},
        )
        model.release_slow.clear()
        model.started_slow.clear()
        tmux(tmp_path / "c.sock", "send-keys", "slow", "Enter")
        await _wait(
            lambda: asyncio.sleep(0, result=model.started_slow.is_set()),
            timeout=30,
            why="the held turn never reached the model",
        )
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
        queued_entry = QueueEntry(items[0].item_id, items[0].delivery, items[0].text)
        replace_receipt = await service.replace_queued(successor, queued_entry, "replacement")
        assert replace_receipt.mutation is QueueMutation.UNCERTAIN
        cancel_receipt = await service.cancel_queued(successor, queued_entry)
        assert cancel_receipt.mutation in {QueueMutation.UNCERTAIN, QueueMutation.GONE}
        sentence = queue_sentence(replace_receipt)
        assert "could not be confirmed" in sentence and "kept" in sentence
        from remote_agents.adapters.telegram import sessions as telegram_sessions
        from remote_agents.adapters.tui.screens import sessions as tui_sessions

        assert telegram_sessions.queue_sentence is queue_sentence
        assert tui_sessions.queue_sentence is queue_sentence
        assert QueueEntry("msg_parity", "queue", "x").replaceable is True
        assert QueueEntry("msg_parity", "steer", "x").replaceable is False
        assert replacement_refusal("/review x") is not None
        started_at = markers.started_at(str(successor))
        assert started_at is not None
        outcome = await service.interrupt(successor, expected_started_at=started_at)
        assert outcome is InterruptOutcome.INTERRUPTED
        model.release_slow.set()
        interrupted_events = await _events(
            spool,
            lambda events: any(
                event.session_id == str(successor) and event.kind.name == "INTERRUPTED"
                for event in events
            ),
            timeout=30,
            why="the interrupted turn left no notice",
        )
        interrupted_event = next(
            event
            for event in interrupted_events
            if event.session_id == str(successor) and event.kind.name == "INTERRUPTED"
        )
        interrupt_tg, interrupt_feed = both_surfaces(interrupted_event)
        assert "Interrupted" in interrupt_tg or "interrupted" in interrupt_tg
        assert "interrupted" in interrupt_feed
        connection.close()

        # A slash replacement is refused before mutation and leaves the composer draft intact.
        tmux(tmp_path / "c.sock", "send-keys", "kept draft")
        await _wait(
            lambda: asyncio.sleep(0, result="kept draft" in capture(tmp_path / "c.sock")),
            timeout=15,
            why="the unsent draft was never observed in the composer",
        )
        refused_replacement = await service.replace_queued(successor, queued_entry, "/review x")
        assert refused_replacement.mutation is QueueMutation.REFUSED
        assert refused_replacement.reason
        assert "kept draft" in capture(tmp_path / "c.sock")

        # The actual early-lift replay uses the production terminal and durable store
        # in test_session_controls_and_early_lift.
        cleanup_sessions = [first, second, successor]
        cleanup_ok = False
    finally:
        approval_db.close()
        cleanup_sessions = [
            session for session in (first, second, successor) if session is not None
        ]
        model.release_slow.set()
        for socket in (*sockets, tmp_path / "c.sock"):
            with contextlib.suppress(Exception):
                tmux(socket, "kill-server")
        for session in cleanup_sessions:
            with contextlib.suppress(Exception):
                await servers.stop(session)
        server.shutdown()
        server.server_close()
        for socket in (*sockets, tmp_path / "c.sock"):
            probe = subprocess.run(
                ["tmux", "-S", str(socket), "list-sessions"],
                capture_output=True,
                timeout=10,
                check=False,
            )
            assert probe.returncode != 0, f"tmux server left behind at {socket}"
        for session in cleanup_sessions:
            assert await servers.address(session) is None
        records = root / "opencode-servers"
        assert not (list(records.glob("*.json")) if records.exists() else [])
        shutil.rmtree(tmux_directory, ignore_errors=True)
        cleanup_ok = True
    assert cleanup_ok
    for case, facts, surfaces, controls in receipts:
        writer.write_case(
            case,
            facts,
            controls=controls,
            surfaces=surfaces,
            evidence_class="live_local",
        )
