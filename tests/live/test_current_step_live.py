"""Live: while a real agent runs a command its session says so, and no longer once the turn is over.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Codex, OpenCode, Pi and Claude, each in a
private home with a stand-in model that asks for `sleep 5`: no login, no quota. Each tells of its
step by the way its owner installs: Codex through its daemon, OpenCode through our plugin, Pi
through our extension and Claude through our hook.

The line is read off the console's own page, drawn over the step file the agent left. Antigravity
is not here: it has no stand-in model, and its limit is spared.
"""

from __future__ import annotations

import asyncio
import base64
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
import urllib.request
from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / "tests" / each) for each in ("support", "live", "frontend_contract")]

_COMMAND = "sleep 5"
_SHOWN = {"step": ["command", _COMMAND], "left": False}


def _needs(*programs: str) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in programs:
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)


def _private_environment() -> dict[str, str]:
    """This process's, with nothing of a managed session, of an agent or of the owner's server."""
    ours = ("REMOTE_AGENTS_", "TMUX", "ANTHROPIC_", "CLAUDE", "OPENCODE", "CODEX_", "PI_", "XDG_")
    return {name: value for name, value in os.environ.items() if not name.startswith(ours)}


def _ran(argv: list[str], environment: dict[str, str], receipt: Path) -> dict[str, Any]:
    done = subprocess.run(
        argv, env=environment, capture_output=True, text=True, timeout=240, check=False
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    facts = json.loads(receipt.read_text(encoding="utf-8"))
    print(json.dumps(facts, indent=1))
    return facts


def _says_it(facts: dict[str, Any]) -> None:
    line = facts.pop("line")
    assert re.fullmatch(rf"Now: running `{_COMMAND}` \(\d+ s\)", line or ""), line
    assert facts == _SHOWN


def test_codex_says_what_it_runs(tmp_path: Path) -> None:
    from test_codex_message_route import run_drill

    _needs("codex", "tmux", "bwrap")
    _says_it(run_drill(Path(__file__), tmp_path, "codex"))


def test_opencode_says_what_it_runs(tmp_path: Path) -> None:
    _needs("opencode", "bwrap")
    (tmp_path / "tmp").mkdir()
    receipt = tmp_path / "facts.json"
    # Its own network and processes: a server of the owner's is out of its reach, and so is a login.
    sandbox = [
        "bwrap",
        "--unshare-net",
        "--unshare-pid",
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
    ]
    sandbox += ["--proc", "/proc", "--dev", "/dev", "--bind", str(tmp_path), str(tmp_path)]
    environment = _private_environment() | {
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path / "tmp"),
        "OPENCODE_PASSWORD": "drill",
    }
    argv = [*sandbox, sys.executable, __file__, "opencode", str(receipt)]
    _says_it(_ran(argv, environment, receipt))


async def test_pi_says_what_it_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pi_stand_in
    from pi_drill import PI, PROJECT, pi_drill

    from remote_agents.domain.models import SessionId

    monkeypatch.setattr(pi_stand_in, "COMMAND", _COMMAND)
    async with pi_drill(tmp_path) as drill:
        drill.report()
        session = SessionId.new()
        launched = await drill.terminal.launch(session, PROJECT, PI)
        assert launched.live, launched.detail
        await drill.screen(session, lambda _: True)
        await drill.terminal.send_prompt(session, pi_stand_in.RUN_A_COMMAND)
        _says_it(await _followed(drill.spool, session, "pi"))


def test_claude_says_what_it_runs_and_not_after_escape(tmp_path: Path) -> None:
    _needs("claude", "tmux")
    home, receipt = tmp_path / "home", tmp_path / "facts.json"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700)
    drill = [str(_ROOT / "scripts/dev/drill_tmux.sh"), "claude-step", sys.executable, __file__]
    environment = _private_environment() | {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        facts = _ran([*drill, "claude", str(receipt)], environment, receipt)
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert facts.pop("before_escape") == ["command", "sleep 60"]
    assert facts.pop("after_escape") is None
    _says_it(facts)


# --- the same for each agent -------------------------------------------------------------------


async def _until(what: str, check: Callable[[], Awaitable[Any]], seconds: float = 40.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := await check():
            return found
        await asyncio.sleep(0.1)
    raise AssertionError(f"never: {what}")


async def _console_line(session: Any, agent: str, read: Any, *, busy: bool) -> str | None:
    """The line the console's page of this session draws for its step, if it draws one."""
    from datetime import UTC, datetime

    from test_current_step_surfaces import _app, _drawn, _Sessions

    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionRecord,
        SessionState,
    )

    record = SessionRecord(
        session,
        ProjectId("drill"),
        ProfileId(agent),
        SessionDisplayIdentity("drill", agent, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )
    if read is None:
        return record  # type: ignore[return-value]
    app = _app(_Sessions(record, busy=busy), read)
    async with app.run_test(size=(200, 40)) as pilot:
        await app.show_detail(str(session))
        await pilot.pause()
        lines = [line.strip() for line in _drawn(app).splitlines()]
    return next((line for line in lines if line.startswith("Now:")), None)


async def _followed(
    activity: Path,
    session: Any,
    agent: str,
    *,
    read: Any = None,
    busy: Callable[[], Awaitable[bool]] | None = None,
    over: Callable[[], Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """What the session said while its command ran, and whether its file outlived the turn."""
    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
    from remote_agents.application.activity import drain_activity
    from remote_agents.composition.backend import current_work_reader
    from remote_agents.ports.agent_activity import ActivityKind

    steps, markers = FileCurrentSteps(activity), FileTurnMarkers(activity)
    if read is None:
        record = await _console_line(session, agent, None, busy=True)
        telling = frozenset(str(d.profile_id) for d in provider_descriptors() if d.step_source)

        async def found(_session: object) -> Any:
            return record

        async def no_end(_session: str) -> None:
            return None

        read = current_work_reader(SimpleNamespace(get=found), steps, no_end, telling)  # type: ignore[arg-type]

    async def turn_marked() -> bool:
        return markers.started_at(str(session)) is not None

    async def finished() -> bool:
        return any(each.kind is ActivityKind.COMPLETED for each in drain_activity(activity))

    async def named() -> Any:
        work = steps.read(str(session))
        return work and work.step

    step = await _until("the session names a step", named)
    assert (activity / "steps" / str(session)).exists()
    line = await _console_line(session, agent, read, busy=await (busy or turn_marked)())
    await _until("the turn ends", over or finished)
    await asyncio.sleep(1)
    left = (activity / "steps" / str(session)).exists()
    return {"step": [step.kind.value, step.text], "line": line, "left": left}


# --- run by the drills -------------------------------------------------------------------------


async def _codex() -> dict[str, Any]:
    from test_codex_message_route import _Model, _served
    from test_codex_present_conversation import _capture
    from test_codex_questions import _TOOLS_ON, _Asks, _call

    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import thread_watches
    from remote_agents.adapters.agents.turn_markers import FileFinishedTurns
    from remote_agents.application.codex_watch import CodexWatchPass
    from remote_agents.composition import service as composed
    from remote_agents.composition.backend import build_routed_conversation
    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.thread_watch import ThreadWatchContext

    model = _Model()
    model.RequestHandlerClass = _Asks
    threading.Thread(target=model.serve_forever, daemon=True).start()
    _Asks.calls["MARK_STEP"] = _call("exec_command", cmd=_COMMAND)
    try:
        async with _served(model, _TOOLS_ON, hooks=False) as service:
            watches = thread_watches(
                ThreadWatchContext(
                    build_routed_conversation(service.store, service.activity, service.connection)
                )
            )
            (watch,) = watches.values()
            interrupt = service.backend.sessions._interrupts[ProfileId("codex")]
            watch._daemon = service.daemon  # the private one, in place of this host's
            interrupt._daemon = service.daemon
            passes = CodexWatchPass(
                service.store,
                watches,
                FileFinishedTurns(service.activity).first,
                lambda: None,
                FileCurrentSteps(service.activity),
            )
            listening = asyncio.create_task(
                composed._listen_to_threads_periodically(SimpleNamespace(codex_watch=passes), 1.0)  # type: ignore[arg-type]
            )
            try:
                await asyncio.sleep(5)  # it listens
                await service.relay.submit(service.session, "MARK_STEP hello")

                async def answered() -> bool:
                    return "ANSWER MARK_STEP" in _capture(service.pane)

                async def runs() -> bool:  # as both pages ask it
                    sessions = service.backend.sessions
                    working = await sessions.working(service.session) is True
                    return working or await sessions.running_turn(service.session) is not None

                return await _followed(
                    service.activity,
                    service.session,
                    "codex",
                    read=service.backend.current_work,
                    busy=runs,
                    over=answered,
                )
            finally:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)
    finally:
        model.shutdown()
        model.server_close()


class _OpenCodeModel(BaseHTTPRequestHandler):
    """Asks for the command once, and then answers."""

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ran = any(message["role"] == "tool" for message in asked["messages"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if asked.get("tools") and not ran:
            given = json.dumps({"command": _COMMAND, "description": "wait"})
            call = {"name": "shell", "arguments": given}
            self._say(
                {"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": call}]}
            )
            self._say({}, "tool_calls")
        else:
            self._say({"content": "done"})
            self._say({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")

    def _say(self, delta: dict[str, Any], reason: str | None = None) -> None:
        choice = {"index": 0, "delta": {"role": "assistant"} | delta, "finish_reason": reason}
        usage = {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}
        body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "stand-in"}
        body |= {"choices": [choice]} | ({"usage": usage} if reason else {})
        self.wfile.write(f"data: {json.dumps(body)}\n\n".encode())
        self.wfile.flush()


async def _opencode() -> dict[str, Any]:
    from opencode_roster import put_on_roster

    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.domain.models import SessionId

    home, port = Path.home(), 41990
    activity, project = home / "activity", home / "project"
    settings = home / ".config" / "opencode" / "opencode.json"
    settings.parent.mkdir(parents=True)
    project.mkdir()
    activity.mkdir(mode=0o700)
    model = ThreadingHTTPServer(("127.0.0.1", 0), _OpenCodeModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    provider = {
        "name": "Stand-in",
        "npm": "@ai-sdk/openai-compatible",
        "options": {"baseURL": f"http://127.0.0.1:{model.server_port}/v1", "apiKey": "not-a-key"},
        "models": {"m": {"name": "Stand-in", "limit": {"context": 200_000, "output": 512}}},
    }
    written = {
        "model": "stand-in/m",
        "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
        "provider": {"stand-in": provider},
    }
    settings.write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")
    install_agent_hooks(
        settings, executable=Path(sys.executable), activity_directory=activity, provider="opencode"
    )

    def call(path: str, body: dict[str, Any] | None = None) -> Any:
        login = base64.b64encode(f"opencode:{os.environ['OPENCODE_PASSWORD']}".encode()).decode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Basic {login}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.loads(answer.read() or b"null")

    async def up() -> bool:
        with contextlib.suppress(OSError):
            return bool(call("/api/info"))
        return False

    with (home / "server.out").open("w") as out:
        server = subprocess.Popen(
            ["opencode", "serve", "--port", str(port)], cwd=project, stdout=out, stderr=out
        )
        try:
            await _until("OpenCode serves", up)
            made = call("/api/session", {"location": {"directory": str(project)}})
            conversation, session = made["data"]["id"], SessionId.new()
            put_on_roster(activity, project, {session: conversation})
            call(f"/api/session/{conversation}/prompt", {"text": "go"})
            return await _followed(activity, session, "opencode")
        except AssertionError as error:
            said = (home / "server.out").read_text(encoding="utf-8")[-3000:]
            raise AssertionError(f"{error}\n{said}") from error
        finally:
            server.terminate()
            server.wait(20)
            model.shutdown()


async def _claude() -> dict[str, Any]:
    import test_claude_helper_ask as rig

    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.domain.models import SessionId

    class Steps(rig._Handler):
        """A command for each prompt that names one, and then a plain answer."""

        def _decide(self, doc: dict) -> dict:
            command = None
            # Claude puts a new prompt in one message with the result before it: each block alone.
            for message in doc.get("messages", []):
                content = message["content"]
                for block in [content] if isinstance(content, str) else content:
                    said = json.dumps(block)
                    if "RUN_SHORT" in said:
                        command = _COMMAND
                    elif "RUN_LONG" in said:
                        command = "sleep 60"
                    elif '"tool_result"' in said:
                        command = None
            if command is None or not doc.get("tools"):
                return {"kind": "text", "text": "STEP_DONE"}
            use = {"id": f"toolu_{time.time_ns()}", "name": "Bash"}
            return {"kind": "tool", "blocks": [use | {"input": {"command": command}}]}

    home = Path.home()
    workspace, activity = home / "workspace", home / "activity"
    workspace.mkdir()
    activity.mkdir(mode=0o700)
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(mode=0o700)
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash"]}}, indent=2) + "\n")
    install_agent_hooks(
        settings, executable=Path(sys.executable), activity_directory=activity, provider="claude"
    )
    known = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "hasSeenAutoModeOutsideReadPrompt": True,
                "theme": "dark",
                "projects": {str(workspace): known},
            }
        )
    )
    model = rig._StandInModel()
    model.RequestHandlerClass = Steps
    threading.Thread(target=model.serve_forever, daemon=True).start()
    session, steps = SessionId.new(), FileCurrentSteps(activity)
    try:
        pane = await asyncio.to_thread(rig._open_pane, home, workspace, model.port, session)

        async def step() -> Any:
            work = steps.read(str(session))
            return work and work.step

        async def no_step() -> bool:
            return await step() is None

        try:
            await asyncio.to_thread(rig._prompt, pane, "RUN_SHORT")
            facts = await _followed(activity, session, "claude")
            await asyncio.to_thread(rig._prompt, pane, "RUN_LONG")
            long = await _until("the long command is named", step)
            await asyncio.sleep(1)
            rig._tmux("send-keys", "-t", pane, "Escape")
            with contextlib.suppress(AssertionError):
                await _until("Escape takes the step away", no_step, 10)
            after = await step()
        except AssertionError as error:
            raise AssertionError(f"{error}\n{rig._capture(pane)}") from error
        facts["before_escape"] = [long.kind.value, long.text]
        facts["after_escape"] = after and [after.kind.value, after.text]
        return facts
    finally:
        rig._tmux("kill-session", "-t", "=ra-claude-helper:")
        model.shutdown()
        model.server_close()


if __name__ == "__main__":
    from remote_agents.adapters.agents.registry import program_table
    from remote_agents.domain.cli_generation import declare_programs

    declare_programs(program_table())
    _drills = {"codex": _codex, "opencode": _opencode, "claude": _claude}
    _facts = asyncio.run(asyncio.wait_for(_drills[sys.argv[1]](), 200))
    Path(sys.argv[2]).write_text(json.dumps(_facts), encoding="utf-8")
