"""Live: the owner's relay hands a real Codex pane each message once, through its shared daemon.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Codex in a short private `CODEX_HOME`,
with the service's generated hooks and a local stand-in model: no login, no quota. The session is
launched through the service's own composition, whose relay and chooser send the messages. The rig
is `test_codex_present_conversation.py`'s, on `scripts/dev/drill_tmux.sh`'s private server.

What the model was sent is read from its last request, which carries the whole conversation: a
message that went twice is in it twice.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_DRAFT = "half a thought"
_SLOW_SECONDS = 12.0


def test_the_relay_hands_a_real_codex_pane_each_message_once(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("codex", "tmux", "bwrap"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home, receipt = tmp_path / "home", tmp_path / "facts.json"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "CODEX_", "PI_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    drill = str(_ROOT / "scripts/dev/drill_tmux.sh")
    try:
        done = subprocess.run(
            [drill, "codex-route", sys.executable, __file__, str(receipt)],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    facts = json.loads(receipt.read_text(encoding="utf-8"))
    print(json.dumps(facts, indent=1))

    assert facts["the_page_says"] == "through its daemon"
    routed = {"outcome": "sent", "pastes": 0, "drawn": True}
    assert facts["idle"] == routed
    assert facts["over_a_draft"] == routed | {"the_draft_is_still_there": True}
    assert facts["beside_one_started_by_hand"] == routed | {"drawn_by_hand": False}
    assert facts["during_a_turn"] == ["queued", "turn_running"]
    assert facts["held"] == routed
    assert facts["the_queue_afterwards"] == {"pending": False, "retried_again": None}
    assert facts["a_command"]["pastes"] == 1, "only the pane reads a command"
    assert facts["the_model_was_sent"] == [
        "MARK_IDLE hello\nand a second line",
        "MARK_DRAFT hello",
        "MARK_BESIDE hello",
        "MARK_SLOW hello",
        "MARK_HELD hello",
        "MARK_LAST hello",
    ]
    assert facts["the_one_by_hand_was_sent"] == ["BY_HAND hello"]
    assert facts["the_daemon_says_it_takes_them"] is True
    assert facts["it_says_so_of_a_method_it_lacks"] is False
    # Codex keeps the pane up and tries to reach its daemon, so the message waits in the input.
    assert facts["with_no_daemon"]["pastes"] == 1 and facts["with_no_daemon"]["typed"]
    assert facts["the_page_says_with_no_daemon"] == "typed into its pane"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


class _Model(ThreadingHTTPServer):
    """Answers at once, or after `_SLOW_SECONDS` when the last message says MARK_SLOW."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.asked: list[list[str]] = []
        """The owner's messages in each request, oldest first."""


def _text(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content or ())


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        said = [_text(item) for item in body.get("input", ()) if item.get("role") == "user"]
        messages = [text for text in said if text.startswith(("MARK_", "BY_HAND"))]
        self.server.asked.append(messages)  # type: ignore[attr-defined]
        last = said[-1] if said else ""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        answer = {
            "type": "message",
            "id": "msg_1",
            "role": "assistant",
            "status": "completed",
            "content": [
                {"type": "output_text", "text": f"ANSWER {last.split()[0]}", "annotations": []}
            ],
        }
        response = {
            "id": "resp_1",
            "object": "response",
            "created_at": int(time.time()),
            "model": "stand-in-model",
        }
        usage = {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11}
        with contextlib.suppress(OSError):
            self._say("response.created", response=response | {"status": "in_progress"})
            if last.startswith("MARK_SLOW"):
                time.sleep(_SLOW_SECONDS)
            self._say("response.output_item.done", output_index=0, item=answer)
            self._say(
                "response.completed",
                response=response | {"status": "completed", "output": [answer], "usage": usage},
            )

    def _say(self, kind: str, **fields: object) -> None:
        event = json.dumps({"type": kind} | fields)
        self.wfile.write(f"event: {kind}\ndata: {event}\n\n".encode())
        self.wfile.flush()


@dataclass
class _Service:
    """What the drill reaches of the composed service, and its one session's pane."""

    backend: Any
    terminal: Any
    relay: Any
    daemon: Any
    session: Any
    pane: str
    thread: str
    workspace: Path
    codex: Path
    activity: Path
    pastes: list[str] = field(default_factory=list)


async def _until(what: str, check: Callable[[], Awaitable[Any]], seconds: float = 25.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := await check():
            return found
        await asyncio.sleep(0.3)
    raise AssertionError(f"never: {what}")


@contextlib.asynccontextmanager
async def _served(model: _Model) -> AsyncIterator[_Service]:
    """The service's own composition over a private Codex, with one session up, its conversation
    proven and its preset applied. The passes run once a second, as `serve` runs them."""
    from codex_home import retire_codex_home, short_codex_home
    from native_isolation import confined_command, sharing_daemon
    from owned_sockets import owned_socket
    from test_codex_present_conversation import _capture, _HostSocketWrapper, _select, _tmux

    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.agents.registry import install_agent_hooks, provider_descriptors
    from remote_agents.adapters.sqlite.database import (
        open_database,
        open_ui_database,
        ui_database_path,
    )
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.commands import AnswerTrustCommand, LaunchCommand
    from remote_agents.application.prompt_relay import PromptRelay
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
    from remote_agents.production import ProductionPaths

    codex_id = ProfileId("codex")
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
        "    area: infra\n    enabled: true\n    added: 2026-12-30\n",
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
    codex_home = short_codex_home()
    connection = open_database(paths.database_path)
    queue = open_ui_database(ui_database_path(paths.database_path))
    # The service acts only on a server named for it, so the drill opens a second one beside its
    # own, under the same throwaway `TMUX_TMPDIR`, and ends it below.
    os.environ["RA_DRILL_SOCKET"] = owned_socket()
    stop = asyncio.Event()
    passes: asyncio.Task | None = None
    errors: list[str] = []
    try:
        native_home = home / "native-home"
        native_home.mkdir(mode=0o700)
        confined = confined_command(
            Path(shutil.which("codex") or "codex"),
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
        (codex_home / "config.toml").write_text(
            f"""model = "stand-in-model"
model_provider = "stand-in"
approval_policy = "on-request"
sandbox_mode = "read-only"
cli_auth_credentials_store = "file"
[model_providers.stand-in]
name = "Stand-in"
base_url = "http://127.0.0.1:{model.server_port}/v1"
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
            _HostSocketWrapper(wrapper, codex_home), home=codex_home, timeout=4.0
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
        # The composed route, reaching the private daemon in place of this host's.
        backend.message_delivery._routes[codex_id]._daemon = daemon
        common = {
            "store": store,
            "descriptors": descriptors,
            "activity_directory": paths.activity_directory,
            "connection": connection,
        }
        binder = build_thread_binder(terminal=terminal, **common)
        prover = build_conversation_prover(
            binder, terminal=terminal, folder_for=folders.folder_for, **common
        )
        applier = build_permission_apply_pass(binder=binder, **common)

        async def serve() -> None:
            while not stop.is_set():
                for step in (binder, prover, applier):
                    try:
                        await step.run_once()
                    except Exception as error:
                        errors.append(repr(error))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), 1.0)

        passes = asyncio.create_task(serve())
        (project,) = projects.paths
        launched = await backend.sessions.launch(
            LaunchCommand(project, codex_id, "drill", permissions=PermissionPreset.ASK)
        )
        session = launched.record.session_id
        names = _tmux("list-sessions", "-F", "#{session_name}").stdout.split()
        (name,) = [each for each in names if str(session) in each]
        pane = _tmux("list-panes", "-t", f"={name}:", "-F", "#{pane_id}").stdout.strip()

        async def running() -> bool:
            text = _capture(pane)
            if "Hooks need review" in text:
                await asyncio.to_thread(_select, text, "Trust all and continue", pane)
                return False
            seen = {each.session_id: each for each in await backend.sessions.refresh_readiness()}
            if session in seen and seen[session].state is SessionState.UNTRUSTED:
                command = AnswerTrustCommand(session, f"trust-{time.time()}")
                await backend.sessions.answer_trust(command)
            return (await store.get(session)).state is SessionState.RUNNING

        resolve = build_conversation_resolution(store, paths.activity_directory)
        states = SQLitePermissionBindings(connection)

        async def applied() -> str | None:
            thread = (await resolve(session)).addressable
            state = await states.state(session)
            return thread if state.applied is PermissionPreset.ASK else None

        service = _Service(
            backend=backend,
            terminal=terminal,
            relay=None,
            daemon=daemon,
            session=session,
            pane=pane,
            thread="",
            workspace=workspace,
            codex=wrapper,
            activity=paths.activity_directory,
        )
        paste = terminal.send_prompt

        async def counted(session_id, text):
            service.pastes.append(text)
            return await paste(session_id, text)

        terminal.send_prompt = counted
        service.relay = PromptRelay(
            terminal,
            SQLiteQueuedPromptStore(queue),
            store,
            queues_for=lambda profile: True,
            stuck=backend.pane_reconnect.stale,
            turn_running=backend.sessions.working,
            delivery=backend.message_delivery,
        )
        try:
            await _until("the session runs", running, 120.0)
            service.thread = await _until("its preset is on a proven conversation", applied)
            yield service
        except AssertionError as error:
            raise AssertionError(f"{error}; passes {errors[-3:]}\n{_capture(pane)}") from error
        assert errors == []
    finally:
        stop.set()
        if passes is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(passes, 30)
        with contextlib.suppress(Exception):
            for each in _tmux("list-sessions", "-F", "#{session_id}").stdout.split():
                _tmux("kill-session", "-t", each)
        connection.close()
        queue.close()
        retire_codex_home(codex_home)


async def _drill(model: _Model) -> dict[str, Any]:
    from test_codex_present_conversation import (
        _AsyncRunner,
        _capture,
        _open_pane,
        _prompt,
        _tmux,
    )

    from remote_agents.adapters.agents.codex import message_route
    from remote_agents.application.activity import drain_activity
    from remote_agents.application.session_views import message_line
    from remote_agents.ports.agent_activity import ActivityKind

    facts: dict[str, Any] = {}
    async with _served(model) as service:
        session, pane, relay = service.session, service.pane, service.relay

        async def page() -> str | None:
            (record,) = await service.backend.sessions.refresh_readiness()
            return await message_line(service.backend.message_delivery, record)

        facts["the_page_says"] = await page()

        async def shows(words: str, where: str = pane) -> bool:
            return words in _capture(where)

        async def finished() -> bool:
            events = drain_activity(service.activity)
            return any(event.kind is ActivityKind.COMPLETED for event in events)

        async def settled(mark: str, result: Any, before: int) -> dict[str, Any]:
            """What became of one message, once a paste after it would have shown."""
            with contextlib.suppress(AssertionError):
                await _until("the answer is drawn", lambda: shows(f"ANSWER {mark}"))
            drawn = await shows(f"{mark} hello") and await shows(f"ANSWER {mark}")
            await _until("the turn ends", finished)
            await asyncio.sleep(1.5)
            return {
                "outcome": result.outcome.value,
                "pastes": len(service.pastes) - before,
                "drawn": drawn,
            }

        async def message(mark: str, rest: str = " hello") -> dict[str, Any]:
            before = len(service.pastes)
            return await settled(mark, await relay.submit(session, mark + rest), before)

        facts["idle"] = await message("MARK_IDLE", " hello\nand a second line")

        _tmux("send-keys", "-t", pane, "-l", _DRAFT)
        await _until("the draft is drawn", lambda: shows(_DRAFT))
        facts["over_a_draft"] = await message("MARK_DRAFT")
        facts["over_a_draft"]["the_draft_is_still_there"] = await shows(_DRAFT)
        for _ in _DRAFT:
            _tmux("send-keys", "-t", pane, "BSpace")

        by_hand = await asyncio.to_thread(_open_pane, service.workspace, service.codex)
        await asyncio.to_thread(_prompt, by_hand, "BY_HAND hello")
        await _until("the one started by hand answers", lambda: shows("ANSWER BY_HAND", by_hand))
        await asyncio.sleep(5)  # the prover looks at the daemon again, and may ask the pane
        drain_activity(service.activity)
        facts["beside_one_started_by_hand"] = await message("MARK_BESIDE")
        facts["beside_one_started_by_hand"]["drawn_by_hand"] = await shows("MARK_", by_hand)

        slow = await relay.submit(session, "MARK_SLOW hello")
        assert slow.outcome.value == "sent", slow
        await _until("the slow turn runs", lambda: service.daemon.running_turn(service.thread))
        held = await relay.submit(session, "MARK_HELD hello")
        facts["during_a_turn"] = [held.outcome.value, held.reason and held.reason.value]
        # `serve` tries the waiting message on the turn's own "finished" event.
        await _until("the slow turn ends", finished, _SLOW_SECONDS + 15)
        before, sent = len(service.pastes), await relay.retry(session)
        assert sent is not None, "the held message was gone before its retry"
        facts["held"] = await settled("MARK_HELD", sent, before)
        facts["the_queue_afterwards"] = {
            "pending": relay.pending(session) is not None,
            "retried_again": await relay.retry(session),
        }

        before, typed = len(service.pastes), await relay.submit(session, "/status")
        facts["a_command"] = {
            "outcome": typed.outcome.value,
            "pastes": len(service.pastes) - before,
        }
        await _until("the command ran", lambda: shows("Session status"))
        _tmux("send-keys", "-t", pane, "Escape")  # its panel covers the input

        await message("MARK_LAST")
        whole = [asked for asked in model.asked if asked and asked[-1].startswith("MARK_LAST")]
        facts["the_model_was_sent"] = whole[-1]
        mine = [asked for asked in model.asked if any("BY_HAND" in each for each in asked)]
        facts["the_one_by_hand_was_sent"] = mine[-1]

        # What `doctor` asks. It starts nothing: the last conversation above is still the last.
        asked = len(model.asked)
        facts["the_daemon_says_it_takes_them"] = await message_route.takes_messages(service.daemon)
        has, message_route._METHOD = message_route._METHOD, "turn/nosuch"
        try:
            lacks = await message_route.takes_messages(service.daemon)
        finally:
            message_route._METHOD = has
        facts["it_says_so_of_a_method_it_lacks"] = lacks
        await asyncio.sleep(1)
        assert len(model.asked) == asked, "asking ran a turn"

        stopped = await _AsyncRunner().run(
            (str(service.codex), "app-server", "daemon", "stop"), timeout=30
        )
        assert stopped.returncode == 0, stopped.stderr
        await asyncio.sleep(3)
        facts["the_page_says_with_no_daemon"] = await page()
        before, gone = len(service.pastes), await relay.submit(session, "MARK_GONE hello")
        facts["with_no_daemon"] = {
            "outcome": gone.outcome.value,
            "pastes": len(service.pastes) - before,
            "typed": await shows("› MARK_GONE hello"),
        }
    return facts


def _main(receipt: Path) -> None:
    sys.path[:0] = [str(_ROOT), str(_ROOT / "tests" / "support"), str(_ROOT / "tests" / "live")]
    model = _Model()
    serving = threading.Thread(target=model.serve_forever, daemon=True)
    serving.start()
    try:
        facts = asyncio.run(asyncio.wait_for(_drill(model), 270))
    finally:
        model.shutdown()
        model.server_close()
    receipt.write_text(json.dumps(facts, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    _main(Path(sys.argv[1]))
