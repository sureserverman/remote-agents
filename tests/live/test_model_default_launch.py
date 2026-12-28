"""Live drill: the real Claude starts on the default model and effort set for it.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). On Claude Code in a throwaway `HOME` with a
loopback stand-in model, no login and no account quota, the service's own launch path reads
`[models] claude` and `[efforts] claude` from `config.toml` and puts each word on the launch
line. The startup screen shows the model and the low effort beside it. Runs on
`scripts/dev/drill_tmux.sh`'s private server and leaves nothing behind.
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

pytestmark = pytest.mark.live_acceptance

_ROOT = Path(__file__).resolve().parents[2]


def test_the_real_claude_starts_on_the_stored_default_model_and_effort(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("requires REMOTE_AGENTS_LIVE_ACCEPTANCE=1")
    for needed in ("claude", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    sockets = Path(tempfile.mkdtemp(prefix="ra-model-default-", dir="/tmp"))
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
                "model-default",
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
    reap = subprocess.run(
        [sys.executable, "scripts/dev/reap_drill_leftovers.py", "--check"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    ours = ("ra-drill-", "remote-agents-test-")
    assert not any(prefix in reap.stdout for prefix in ours), reap.stdout + reap.stderr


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
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
        except OSError:
            pass


class _StandInModel(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)


def _tmux(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _answer_prompts(seen: set[str]) -> None:
    for line in _tmux("list-panes", "-a", "-F", "#{session_name}\t#{pane_id}").stdout.splitlines():
        session, _, pane = line.partition("\t")
        if not session.startswith("ra-") or not pane or pane in seen:
            continue
        text = _tmux("capture-pane", "-p", "-t", pane).stdout
        if "Do you want to use this API key" in text:
            _tmux("send-keys", "-t", pane, "Up")
            time.sleep(0.2)
            _tmux("send-keys", "-t", pane, "Enter")
            seen.add(pane)
        elif "Trust this folder" in text:
            _tmux("send-keys", "-t", pane, "Down")
            time.sleep(0.2)
            _tmux("send-keys", "-t", pane, "Enter")
            seen.add(pane)
        elif "Make auto mode your default permission mode" in text:
            _tmux("send-keys", "-t", pane, "Down")
            time.sleep(0.2)
            _tmux("send-keys", "-t", pane, "Enter")
            seen.add(pane)


async def _drill_async() -> None:
    sys.path.insert(0, str(_ROOT))
    sys.path.insert(0, str(_ROOT / "tests" / "support"))

    from owned_sockets import owned_socket

    from remote_agents.adapters.agents.registry import (
        launch_permissions,
        profile_trust_dialogs,
        program_table,
        provider_descriptors,
    )
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tmux.gateway import TmuxGateway
    from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.model_defaults import model_default
    from remote_agents.application.services import SessionService
    from remote_agents.composition.tui import _profile_factory
    from remote_agents.config import read_model_default
    from remote_agents.domain.cli_generation import declare_programs
    from remote_agents.domain.models import ProfileId, ProjectId
    from remote_agents.domain.profiles import closed_profiles

    home = Path(os.environ["HOME"]).resolve()
    workspace = home / "project"
    workspace.mkdir(mode=0o700)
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
    socketsdir = home / ".local/state/remote-agents"
    socketsdir.mkdir(parents=True, mode=0o700)
    config = socketsdir / "config.toml"
    config.write_text(
        '[limits]\n\n[models]\nclaude = "standin-model"\n\n[efforts]\nclaude = "low"\n',
        encoding="utf-8",
    )
    model = _StandInModel()
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    descriptor = next(
        descriptor
        for descriptor in provider_descriptors()
        if descriptor.profile_id == ProfileId("claude")
    )
    declaration = descriptor.model_defaults

    async def defaults(profile_id: ProfileId):
        stored_model, stored_effort = read_model_default(config, str(profile_id))
        return model_default(
            declaration if profile_id == descriptor.profile_id else None,
            stored_model,
            stored_effort,
        )

    declare_programs(program_table(provider_descriptors()))
    executable = shutil.which("claude")
    assert executable is not None
    environment = {
        key: os.environ[key] for key in ("HOME", "PATH", "TERM", "LANG") if key in os.environ
    }
    environment |= {
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{model.server_port}",
        "ANTHROPIC_API_KEY": "sk-ant-standin",
        "ANTHROPIC_MODEL": "standin-model",
        "DISABLE_TELEMETRY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    definition = next(
        profile for profile in closed_profiles() if profile.profile_id == descriptor.profile_id
    )
    os.environ["RA_DRILL_SOCKET"] = owned_socket()
    gateway = TmuxGateway(
        os.environ["RA_DRILL_SOCKET"],
        AsyncTmuxRunner(),
        intent_directory=socketsdir / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("fixture-project"): workspace},
        {},
        startup_timeout=60.0,
        profile_factories={
            descriptor.profile_id: _profile_factory(definition, Path(executable), environment)
        },
        trust_dialogs=profile_trust_dialogs(provider_descriptors()),
        launch_permissions=launch_permissions(provider_descriptors()),
    )
    connection = open_database(socketsdir / "sessions.sqlite3")
    service = SessionService(
        SQLiteSessionStore(connection),
        terminal,
        model_defaults=defaults,
        project_paths={ProjectId("fixture-project"): workspace},
    )
    seen: set[str] = set()
    session_id = None
    task = asyncio.create_task(
        service.launch(LaunchCommand(ProjectId("fixture-project"), descriptor.profile_id, "live"))
    )
    try:
        while not task.done():
            _answer_prompts(seen)
            await asyncio.sleep(0.25)
        outcome = await task
        session_id = outcome.record.session_id
        assert outcome.record.profile_id == descriptor.profile_id
        assert outcome.record.state.value == "running", outcome
        deadline = time.monotonic() + 20.0
        screen = ""
        while time.monotonic() < deadline:
            _answer_prompts(seen)
            screen = await terminal.capture(session_id)
            if "standin-model" in screen and "low" in screen:
                break
            await asyncio.sleep(0.25)
        assert "standin-model" in screen, screen
        assert "low" in screen, screen
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(Exception):
                await task
        if session_id is not None:
            with contextlib.suppress(Exception):
                await terminal.force_stop(session_id)
        connection.close()
        model.shutdown()
        model.server_close()


def _drill() -> None:
    asyncio.run(_drill_async())


if __name__ == "__main__":
    _drill()
