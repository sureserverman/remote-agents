"""Live drill: a real Codex pane's `/new` moves the thread its controls address.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). One real Codex 0.180.0 in a short private
`CODEX_HOME` with the service's generated hooks and a local stand-in model (no login, no
quota). The pane runs on `scripts/dev/drill_tmux.sh`'s private server with a throwaway HOME and
`TMUX_TMPDIR`; the root resumes the session to its first thread, then `/new` opens a second
one, and both the conversation mark and `CodexTurnInterrupt` address that second thread.
"""

from __future__ import annotations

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

_ROOT = Path(__file__).resolve().parents[2]


def test_codex_present_conversation_follows_a_mark_written_by_the_real_pane(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("codex", "tmux", "bwrap"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "CODEX_", "PI_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [str(_ROOT / "scripts/dev/drill_tmux.sh"), "codex-present", sys.executable, __file__],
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


class _StandInModel(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.port = self.server_port


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        slow = b"SLOW_TURN" in body
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        events = [
            (
                "response.created",
                {
                    "type": "response.created",
                    "response": {
                        "id": "resp_1",
                        "object": "response",
                        "created_at": int(time.time()),
                        "status": "in_progress",
                        "model": "stand-in-model",
                        "output": [],
                        "usage": None,
                    },
                },
            ),
            (
                "response.in_progress",
                {
                    "type": "response.in_progress",
                    "response": {
                        "id": "resp_1",
                        "object": "response",
                        "created_at": int(time.time()),
                        "status": "in_progress",
                        "model": "stand-in-model",
                        "output": [],
                        "usage": None,
                    },
                },
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "status": "in_progress",
                        "content": [],
                    },
                },
            ),
            (
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    "item_id": "msg_1",
                    "output_index": 0,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            ),
        ]
        try:
            for name, payload in events:
                self.wfile.write(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()
            if slow:
                for word in range(30):
                    delta = ("working " if word % 2 else "still ").encode()
                    event = {
                        "type": "response.output_text.delta",
                        "item_id": "msg_1",
                        "output_index": 0,
                        "content_index": 0,
                        "delta": delta.decode(),
                    }
                    self.wfile.write(
                        b"event: response.output_text.delta\ndata: "
                        + json.dumps(event).encode()
                        + b"\n\n"
                    )
                    self.wfile.flush()
                    time.sleep(0.5)
            text = "STAND_IN_OK"
            for name, payload in (
                (
                    "response.output_text.delta",
                    {
                        "type": "response.output_text.delta",
                        "item_id": "msg_1",
                        "output_index": 0,
                        "content_index": 0,
                        "delta": text,
                    },
                ),
                (
                    "response.output_text.done",
                    {
                        "type": "response.output_text.done",
                        "item_id": "msg_1",
                        "output_index": 0,
                        "content_index": 0,
                        "text": text,
                    },
                ),
                (
                    "response.content_part.done",
                    {
                        "type": "response.content_part.done",
                        "item_id": "msg_1",
                        "output_index": 0,
                        "content_index": 0,
                        "part": {"type": "output_text", "text": text, "annotations": []},
                    },
                ),
                (
                    "response.output_item.done",
                    {
                        "type": "response.output_item.done",
                        "output_index": 0,
                        "item": {
                            "id": "msg_1",
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": text, "annotations": []}],
                        },
                    },
                ),
                (
                    "response.completed",
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "resp_1",
                            "object": "response",
                            "created_at": int(time.time()),
                            "status": "completed",
                            "model": "stand-in-model",
                            "output": [
                                {
                                    "id": "msg_1",
                                    "type": "message",
                                    "role": "assistant",
                                    "status": "completed",
                                    "content": [
                                        {"type": "output_text", "text": text, "annotations": []}
                                    ],
                                }
                            ],
                            "usage": {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11},
                        },
                    },
                ),
            ):
                self.wfile.write(f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            # The interrupt closes the stream.
            pass


class _HostSocketWrapper:
    """Runs codex inside the drill confinement and maps the daemon socket to the host."""

    def __init__(self, wrapper: Path, codex_home: Path) -> None:
        self._wrapper = str(wrapper)
        self._runner = _AsyncRunner()
        self._codex_home = codex_home

    async def run(self, argv, *, timeout):
        assert argv[0] == "codex", argv
        result = await self._runner.run((self._wrapper, *argv[1:]), timeout=timeout)
        if argv[1:] != ("app-server", "daemon", "version") or result.returncode != 0:
            return result
        try:
            payload = json.loads(result.stdout)
            if not isinstance(payload, dict) or not isinstance(payload.get("socketPath"), str):
                return result
            target = Path(os.readlink(payload["socketPath"]))
            if target.parent != Path("/tmp") / f"codex-daemon-{os.getuid()}":
                return result
            payload["socketPath"] = str(self._codex_home / ".native-daemon-locks" / target.name)
            return _CommandResult(result.returncode, json.dumps(payload), result.stderr)
        except Exception:
            return result


class _CommandResult:
    def __init__(self, returncode: int, stdout: str, stderr: str) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _AsyncRunner:
    async def run(self, argv, *, timeout):
        import asyncio

        process = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError:
            process.kill()
            raise
        return _CommandResult(
            process.returncode or 0,
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )


def _tmux(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _capture(pane: str) -> str:
    return _tmux("capture-pane", "-p", "-t", pane).stdout


def _select(text: str, choice: str, pane: str) -> bool:
    import re

    lines = text.splitlines()
    option = re.compile(r"^\s*(?:[›❯]\s+)?\d+\.\s+(.*)$")
    rows = [i for i, line in enumerate(lines) if option.match(line)]
    if not rows:
        return False
    cursor = next((i for i in rows if lines[i].lstrip().startswith(("›", "❯"))), None)
    if cursor is None:
        return False
    block = [
        i
        for i in rows
        if abs(i - cursor) <= len(rows)
        and all(j in rows for j in range(min(i, cursor), max(i, cursor) + 1))
    ]
    target = next((i for i in block if choice in option.match(lines[i]).group(1)), None)
    if target is None:
        return False
    steps = block.index(target) - block.index(cursor)
    for _ in range(abs(steps)):
        _tmux("send-keys", "-t", pane, "Down" if steps > 0 else "Up")
        time.sleep(0.2)
    _tmux("send-keys", "-t", pane, "Enter")
    time.sleep(0.4)
    return True


def _open_pane(workspace: Path, wrapper: Path) -> str:
    from agent_panes import CODEX_READY

    target = "ra-codex-present"
    made = _tmux(
        "new-session",
        "-d",
        "-s",
        target,
        "-x",
        "220",
        "-y",
        "55",
        "-c",
        str(workspace),
        str(wrapper),
    )
    assert made.returncode == 0, made.stderr
    pane = _tmux("list-panes", "-t", f"={target}:", "-F", "#{pane_id}").stdout.strip()
    assert pane, "no pane started"

    def title() -> str:
        return _tmux("display-message", "-p", "-t", pane, "#{pane_title}").stdout.rstrip("\n")

    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        text = _capture(pane)
        if "Hooks need review" in text:
            assert _select(text, "Trust all and continue", pane), text
            time.sleep(1.5)
        elif "Trust this folder?" in text:
            assert _select(text, "Trust and continue", pane), text
            time.sleep(1.5)
        elif CODEX_READY(text, title()):
            return pane
        time.sleep(0.5)
    raise AssertionError(f"Codex never reached its composer:\n{_capture(pane)}")


def _prompt(pane: str, text: str) -> None:
    _tmux("send-keys", "-t", pane, "-l", text)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and text not in _capture(pane):
        time.sleep(0.1)
    assert text in _capture(pane), f"the prompt was not typed:\n{_capture(pane)}"
    time.sleep(0.5)
    _tmux("send-keys", "-t", pane, "Enter")


def _new_conversation(pane: str) -> None:
    from agent_panes import CODEX_READY

    def title() -> str:
        return _tmux("display-message", "-p", "-t", pane, "#{pane_title}").stdout.rstrip("\n")

    _tmux("send-keys", "-t", pane, "-l", "/new")
    time.sleep(0.3)
    _tmux("send-keys", "-t", pane, "Enter")
    pressed = False
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        text = _capture(pane)
        if "Where should the new conversation run?" in text and not pressed:
            _tmux("send-keys", "-t", pane, "Enter")
            pressed = True
            time.sleep(1.5)
            continue
        if (
            not pressed
            and "STAND_IN_OK" not in text
            and "Ask Codex to do anything" in text
            and CODEX_READY(text, title())
        ):
            # A host without the picker opens the new conversation at once.
            return
        if (
            pressed
            and "Where should the new conversation run?" not in text
            and "STAND_IN_OK" not in text
            and "Ask Codex to do anything" in text
            and CODEX_READY(text, title())
        ):
            time.sleep(1.0)
            return
        time.sleep(0.3)
    raise AssertionError(f"Codex did not open a new conversation:\n{_capture(pane)}")


async def _drill_async() -> None:
    sys.path.insert(0, str(_ROOT))
    sys.path.insert(0, str(_ROOT / "tests" / "support"))
    from codex_home import retire_codex_home, short_codex_home
    from native_isolation import confined_command, sharing_daemon

    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.agents.hook_identity import (
        RosterEntry,
        roster_path,
        write_roster,
    )
    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.ports.turn_interrupt import InterruptOutcome
    from remote_agents.production import ProductionPaths

    home = Path(os.environ["HOME"])
    workspace = home / "workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=workspace, check=True, timeout=30)
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories(include_unit_directory=False)
    paths.activity_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    registry = home / "registry.yaml"
    registry.write_text(
        f"version: 1\nprojects:\n  - path: {workspace}\n    name: workspace\n"
        "    area: infra\n    enabled: true\n    added: 2026-12-27\n",
        encoding="utf-8",
    )
    config_path = home / "config.toml"
    config_path.write_text(
        f'[paths]\ndev_root = "{home}"\nregistry_path = "{registry}"\n'
        f'database_path = "{paths.database_path}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\n",
        encoding="utf-8",
    )
    connection = open_database(paths.database_path)
    model = _StandInModel()
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    codex_home = short_codex_home()
    try:
        codex = Path(shutil.which("codex"))
        base = home / "worker"
        base.mkdir(mode=0o700)
        native_home = base / "native-home"
        native_home.mkdir(mode=0o700)
        confined = confined_command(
            codex,
            home=native_home,
            writable=(home, workspace),
            credentials=(),
            codex_home=codex_home,
        )
        argv = sharing_daemon((*confined[:5], "--tmpfs", "/tmp", *confined[5:]))
        wrapper = base / "codex"
        wrapper.write_text(
            "#!/bin/sh\nexport STAND_IN_API_KEY=not-a-key\nexec "
            + __import__("shlex").join(argv)
            + ' "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        (codex_home / "config.toml").write_text(
            f"""model = "stand-in-model"
model_provider = "stand-in"
approval_policy = "on-request"
sandbox_mode = "read-only"
approvals_reviewer = "user"
cli_auth_credentials_store = "file"
[model_providers.stand-in]
name = "Stand-in"
base_url = "http://127.0.0.1:{model.port}/v1"
env_key = "STAND_IN_API_KEY"
wire_api = "responses"
requires_openai_auth = false
[notice]
hide_rate_limit_model_nudge = true
""",
            encoding="utf-8",
        )
        install_agent_hooks(
            codex_home / "hooks.json",
            executable=Path(sys.executable),
            activity_directory=paths.activity_directory,
            provider="codex",
        )
        config = load_config(config_path)
        backend = compose_backend(config, connection, paths)
        project = ProjectId(
            next(item.opaque_id for item in backend.catalogue if item.name == "workspace")
        )
        session_id = SessionId.new()
        created_at = datetime.now(UTC)
        record = SessionRecord(
            session_id,
            project,
            ProfileId("codex"),
            SessionDisplayIdentity("workspace", "codex", "regular", 1),
            SessionState.RUNNING,
            created_at,
        )
        await backend.sessions._store.save(record)
        write_roster(
            roster_path(paths.activity_directory, "codex"),
            [RosterEntry(str(session_id), str(workspace.resolve()), created_at)],
        )
        marks = FileConversationMarks(paths.activity_directory)
        present = backend.sessions._interrupts[ProfileId("codex")]._present_conversation
        interrupt = backend.sessions._interrupts[ProfileId("codex")]
        interrupt._daemon = CodexThreadPermissions(
            _HostSocketWrapper(wrapper, codex_home), timeout=5.0
        )

        pane = _open_pane(workspace, wrapper)
        _prompt(pane, "Reply OK")
        deadline = time.monotonic() + 60.0
        first: str | None = None
        while time.monotonic() < deadline:
            first = marks.latest(str(session_id))
            if first is not None:
                break
            time.sleep(0.5)
        assert first is not None, f"no mark written:\n{_capture(pane)}"
        assert await present(session_id) == first
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and "STAND_IN_OK" not in _capture(pane):
            time.sleep(0.4)
        assert "STAND_IN_OK" in _capture(pane), f"first turn did not finish:\n{_capture(pane)}"

        # The session resumed its first thread: a /new thread must win over that resumed id.
        connection.execute(
            "UPDATE sessions SET resume_profile_id = ?, resume_source_id = ? WHERE session_id = ?",
            ("codex", first, str(session_id)),
        )
        connection.commit()
        assert await present(session_id) == first

        _new_conversation(pane)
        assert marks.latest(str(session_id)) == first, "mark changed before the new turn"
        _prompt(pane, "SLOW_TURN Reply eventually")
        second: str | None = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            second = marks.latest(str(session_id))
            if second is not None and second != first:
                break
            time.sleep(0.4)
        assert second is not None and second != first, f"mark did not move:\n{_capture(pane)}"
        assert await present(session_id) == second

        started = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            started = await interrupt.running_turn(session_id)
            if started is not None:
                break
            time.sleep(0.4)
        assert started is not None, f"no turn found in the marked thread:\n{_capture(pane)}"
        said = await interrupt.interrupt_turn(session_id, started)
        assert said is InterruptOutcome.INTERRUPTED
    finally:
        with contextlib.suppress(Exception):
            _tmux("kill-session", "-t", "=ra-codex-present:")
        with contextlib.suppress(Exception):
            model.shutdown()
            model.server_close()
            thread.join(timeout=5)
        with contextlib.suppress(Exception):
            connection.close()
        retire_codex_home(codex_home)


def _drill() -> None:
    import asyncio

    asyncio.run(_drill_async())


if __name__ == "__main__":
    _drill()
