"""Live drill: a real Codex pane's `/new` keeps its permissions, and one started by hand gets none.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). Real Codex 0.180.0 in a short private `CODEX_HOME` with
the service's generated hooks and a local stand-in model (no login, no quota). The sessions are
launched through the service's own composition, and the binder, the conversation prover and the
permission pass run once a second as `serve` runs them, on `scripts/dev/drill_tmux.sh`'s private
server with a throwaway HOME and `TMUX_TMPDIR`. What each turn ran with is read from Codex's own
record of it (`turn_context`).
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def test_only_the_conversation_a_real_pane_has_proven_is_addressed(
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
    import asyncio
    import shlex
    from dataclasses import replace

    sys.path[:0] = [str(_ROOT), str(_ROOT / "tests" / "support"), str(_ROOT / "tests" / "live")]
    from codex_home import retire_codex_home, short_codex_home
    from native_isolation import confined_command, sharing_daemon
    from owned_sockets import owned_socket
    from test_codex_rebinding import _turn, _turn_contexts

    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.agents.registry import install_agent_hooks, provider_descriptors
    from remote_agents.adapters.agents.thread_binding import FileThreadBindings
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.commands import AnswerTrustCommand, LaunchCommand
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.composition.backend import (
        ProjectCatalogueProvider,
        build_conversation_resolution,
        compose_backend,
    )
    from remote_agents.composition.service import (
        build_conversation_prover,
        build_permission_apply_pass,
        build_thread_binder,
    )
    from remote_agents.composition.tui import _local_runtime
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId, SessionState
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.ports.terminal import PromptOutcome
    from remote_agents.ports.turn_interrupt import CONVERSATION_PENDING, InterruptOutcome
    from remote_agents.production import ProductionPaths

    codex_id = ProfileId("codex")
    full, ask = PermissionPreset.FULL_ACCESS, PermissionPreset.ASK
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
    model = _StandInModel()
    serving = threading.Thread(target=model.serve_forever, daemon=True)
    serving.start()
    codex_home = short_codex_home()
    connection = open_database(paths.database_path)
    # The service acts only on a server named for it, so the drill opens a second one beside its
    # own, under the same throwaway `TMUX_TMPDIR`, and ends it below.
    os.environ["RA_DRILL_SOCKET"] = owned_socket()
    stop, go = asyncio.Event(), asyncio.Event()
    go.set()
    passes: asyncio.Task | None = None
    errors: list[str] = []
    try:
        native_home = home / "native-home"
        native_home.mkdir(mode=0o700)
        confined = confined_command(
            Path(shutil.which("codex")),
            home=native_home,
            writable=(home, workspace),
            credentials=(),
            codex_home=codex_home,
        )
        argv = sharing_daemon((*confined[:5], "--tmpfs", "/tmp", *confined[5:]))
        # Where the service looks for the program it launches.
        wrapper = home / ".local" / "bin" / "codex"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text(
            f'#!/bin/sh\nexport STAND_IN_API_KEY=not-a-key\nexec {shlex.join(argv)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        # Unlike every preset, so a turn that was given none shows it.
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
        projects = ProjectCatalogueProvider(config.registry_path)
        projects.refresh()
        daemon = CodexThreadPermissions(
            _HostSocketWrapper(wrapper, codex_home), home=codex_home, timeout=5.0
        )
        descriptors = tuple(
            replace(found, thread_permissions=daemon, loaded_threads=daemon)
            if found.profile_id == codex_id
            else found
            for found in provider_descriptors()
        )
        folders = SessionFolders(projects.paths, None)
        runtime = _local_runtime(
            config,
            paths,
            projects.paths,
            descriptors,
            folder_for=folders.folder_for,
            socket_name=os.environ["RA_DRILL_SOCKET"],
        )
        terminal = runtime.terminal
        lines: list[object] = []
        types = terminal.send_binding_line

        async def counted(session_id, line):
            delivery = await types(session_id, line)
            if delivery.outcome is not PromptOutcome.REFUSED:
                lines.append(session_id)
            return delivery

        terminal.send_binding_line = counted
        store = SQLiteSessionStore(connection)
        backend = compose_backend(
            config,
            connection,
            paths,
            projects=projects,
            runtime=runtime,
            store=store,
            locks=SessionLocks(),
        )
        interrupt = backend.sessions._interrupts[codex_id]
        interrupt._daemon = daemon
        common = {
            "store": store,
            "descriptors": descriptors,
            "activity_directory": paths.activity_directory,
            "connection": connection,
        }
        binder = build_thread_binder(terminal=terminal, **common)
        steps = (
            binder,
            build_conversation_prover(
                binder, terminal=terminal, folder_for=folders.folder_for, **common
            ),
            build_permission_apply_pass(binder=binder, **common),
        )
        resolve = build_conversation_resolution(store, paths.activity_directory)
        states = SQLitePermissionBindings(connection)
        (project,) = projects.paths

        async def serve() -> None:
            while not stop.is_set():
                await go.wait()
                for step in steps:
                    try:
                        await step.run_once()
                    except Exception as error:
                        errors.append(repr(error))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), 1.0)

        async def until(what: str, check, pane: str, seconds: float = 25.0):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if found := await check():
                    return found
                await asyncio.sleep(0.3)
            raise AssertionError(f"never: {what}; pass errors {errors[-3:]}\n{_capture(pane)}")

        async def helped(work, *args):
            """The pane helpers sleep, and the passes must go on meanwhile."""
            return await asyncio.to_thread(work, *args)

        async def launch(preset: PermissionPreset) -> tuple[object, str]:
            launched = await backend.sessions.launch(
                LaunchCommand(project, codex_id, f"drill-{time.time()}", permissions=preset)
            )
            session = launched.record.session_id
            pane = _tmux(
                "list-panes", "-t", f"={terminal_name(session)}:", "-F", "#{pane_id}"
            ).stdout.strip()
            assert pane, "the service opened no pane"

            async def running() -> bool:
                text = _capture(pane)
                if "Hooks need review" in text:
                    await helped(_select, text, "Trust all and continue", pane)
                    return False
                seen = {r.session_id: r for r in await backend.sessions.refresh_readiness()}
                if session in seen and seen[session].state is SessionState.UNTRUSTED:
                    await backend.sessions.answer_trust(
                        AnswerTrustCommand(session, f"trust-{time.time()}")
                    )
                record = await store.get(session)
                return record.state is SessionState.RUNNING

            await until("the session runs", running, pane, 120.0)
            return session, pane

        def terminal_name(session) -> str:
            names = _tmux("list-sessions", "-F", "#{session_name}").stdout.split()
            (name,) = [name for name in names if str(session) in name]
            return name

        async def shown(session, pane: str, preset: PermissionPreset, *, not_: str | None = None):
            """The conversation that is proven the pane's and has its preset."""

            async def check() -> str | None:
                thread = (await resolve(session)).addressable
                state = await states.state(session)
                given = steps[2]._applied_threads.get(str(session))
                ready = state.applied is preset and state.failure is None and given == thread
                return thread if thread not in (None, not_) and ready else None

            return await until(f"{preset.value} on a proven conversation", check, pane)

        def policy(context: dict) -> tuple[object, object]:
            return context.get("approval_policy"), context.get("sandbox")

        full_policy, own_policy = ("never", "danger-full-access"), ("on-request", "read-only")
        ask_policy = ("on-request", "workspace-write")

        async def ran(expected: tuple[str, str], turn, pane: str, *args) -> None:
            context = await helped(turn, pane, *args)
            assert policy(context) == expected, f"{context}\n{_capture(pane)}"

        # The service reaches a fresh daemon before any pane does, and every thread then carries
        # the service's name. With the pane first the order is the easy one.
        started = await _AsyncRunner().run(
            (str(wrapper), "app-server", "daemon", "start"), timeout=30
        )
        assert started.returncode == 0, started.stderr
        assert await daemon.loaded_threads() == frozenset()

        passes = asyncio.create_task(serve())
        session, pane = await launch(full)
        first = await shown(session, pane, full)
        await ran(full_policy, _turn, pane, "Reply OK", codex_home, first)

        await asyncio.sleep(3.0)
        assert lines == [session], "one line for the launch, and none for a turn"

        # `/new`, with a draft left in the box at once: the page waits and it is kept.
        go.clear()
        await asyncio.sleep(1.5)
        await helped(_new_conversation, pane)
        _tmux("send-keys", "-t", pane, "-l", "half a thought")
        await asyncio.sleep(0.5)
        go.set()

        async def waits() -> bool:
            page = await backend.sessions.permission_state(session)
            return page.awaiting == CONVERSATION_PENDING

        await until("the page says what it waits for", waits, pane)
        assert (await resolve(session)).addressable is None
        await asyncio.sleep(3.0)
        assert "half a thought" in _capture(pane), "the draft is the owner's"
        for _ in "half a thought":
            _tmux("send-keys", "-t", pane, "BSpace")

        second = await shown(session, pane, full, not_=first)
        assert not _turn_contexts(codex_home, second), "given before its first turn"
        await ran(full_policy, _turn, pane, "Reply OK", codex_home, second)

        # Interrupt ends the turn of the conversation the pane shows.
        await helped(_prompt, pane, "SLOW_TURN Reply eventually")
        started = await until(
            "a turn to interrupt", lambda: interrupt.running_turn(session), pane, 30.0
        )
        said = await interrupt.interrupt_turn(session, started)
        assert said is InterruptOutcome.INTERRUPTED

        # A Codex started by hand in the same folder: its own settings, and nobody's to end.
        known = await daemon.loaded_threads()
        by_hand_pane = await helped(_open_pane, workspace, wrapper)
        (by_hand,) = await until(
            "the daemon lists the one started by hand",
            lambda: _others(daemon, known),
            by_hand_pane,
        )
        bindings = FileThreadBindings(paths.activity_directory)

        async def foreign() -> bool:
            return bindings.aside(by_hand) == "foreign"

        await until("the pane says it is not its own", foreign, pane)
        context = await helped(_turn, by_hand_pane, "Reply OK", codex_home, by_hand)
        assert policy(context) == own_policy, "it was given the session's permissions"
        await helped(_prompt, by_hand_pane, "SLOW_TURN Reply eventually")
        await asyncio.sleep(3.0)
        assert await daemon.running_turn(by_hand) is not None
        assert await interrupt.running_turn(session) is None
        assert (await resolve(session)).addressable == second
        assert (await states.state(session)).failure is None

        # A second managed session in the folder: each keeps its own.
        other, other_pane = await launch(ask)
        third = await shown(other, other_pane, ask)
        assert await shown(session, pane, full) == second
        await ran(ask_policy, _turn, other_pane, "Reply OK", codex_home, third)
        await ran(full_policy, _turn, pane, "Reply OK", codex_home, second)
        assert await shown(other, other_pane, ask) == third
        # Its launch, its `/new` and the one started by hand; and the second one's launch.
        assert (lines.count(session), lines.count(other)) == (3, 1), lines
        assert errors == []
    finally:
        stop.set()
        go.set()
        if passes is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(passes, 30)
        with contextlib.suppress(Exception):
            for name in _tmux("list-sessions", "-F", "#{session_id}").stdout.split():
                _tmux("kill-session", "-t", name)
        with contextlib.suppress(Exception):
            model.shutdown()
            model.server_close()
            serving.join(timeout=5)
        with contextlib.suppress(Exception):
            connection.close()
        retire_codex_home(codex_home)


async def _others(daemon, known: frozenset[str]) -> list[str]:
    return sorted(await daemon.loaded_threads() - known)


def _drill() -> None:
    import asyncio

    asyncio.run(asyncio.wait_for(_drill_async(), 270))


if __name__ == "__main__":
    _drill()
