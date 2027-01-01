"""Live: a real Claude exports its events to the service's own receiver, and the page says so.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Claude in a private home, launched by the
product's own terminal on a tmux server of this test, with a stand-in model, in a sandbox with no
network but loopback and no process that outlives it: no login, no quota.
Its settings ask for the export of prompts and for compression, as an owner's may, and hold our
hooks and the stand-in's address: the launch must undo the first two and keep the others.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT / "tests" / each) for each in ("support", "live", "frontend_contract")]

_MARKER = "zq-live-telemetry-51c8"


def test_a_real_claude_tells_the_receiver_what_it_does(tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("claude", "tmux", "bwrap"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home, programs, receipt = tmp_path / "home", tmp_path / "bin", tmp_path / "facts.json"
    home.mkdir()
    programs.mkdir()
    (programs / "claude").symlink_to(Path(str(shutil.which("claude"))).resolve())
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700)
    environment = {
        "HOME": str(home),
        "TMUX_TMPDIR": str(sockets),
        # Only Claude: the runtime asks every agent it finds for its version.
        "PATH": f"{programs}:/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "TERM": "xterm-256color",
        "SHELL": "/bin/bash",
    }
    sandbox = ["bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent"]
    sandbox += ["--dev-bind", "/", "/", "--proc", "/proc"]
    try:
        done = subprocess.run(
            [*sandbox, sys.executable, __file__, str(receipt)],
            env=environment,
            cwd=home,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout[-6000:]}\n{done.stderr[-6000:]}"
    facts = json.loads(receipt.read_text(encoding="utf-8"))
    print(json.dumps(facts, indent=1))

    during = facts["during"]
    assert during["tool"] == "Bash" and during["age"] < 10
    assert during["step"] == ["command", "sleep 5"], "the hook's own step says more"
    assert any(line.startswith("Active ") and line.endswith(" ago") for line in during["page"])
    assert facts["strangers"] == {"other session": 200, "forged": 401, "none": 401}
    assert facts["unchanged"], "a request with another session's token changed this one's file"
    spend, written = facts["spend"], facts["written"]
    assert spend["cost"] > 0 and spend["estimated"]
    assert (spend["in"], spend["out"]) == (facts["kept"]["in"], facts["kept"]["out"])
    assert spend["in"] >= written["in"] > 0 and spend["out"] >= written["out"] > 0
    assert facts["marked"] == [], "words of the prompt reached the receiver or what it keeps"
    resumed = facts["resumed"]
    assert resumed["heard"], "a resumed session exports nothing"
    assert resumed["spend"]["in"] >= resumed["written"]["in"] > written["in"]


# --- run in the sandbox ------------------------------------------------------------------------


async def _until(what: str, check: Callable[[], Awaitable[Any]], seconds: float = 40.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := await check():
            return found
        await asyncio.sleep(0.1)
    raise AssertionError(f"never: {what}")


def _model() -> Any:
    """A stand-in that runs `sleep 5` for a prompt that names it, and then answers."""
    import test_claude_helper_ask as rig

    class Sleeps(rig._Handler):
        def _decide(self, doc: dict) -> dict:
            command = None
            for message in doc.get("messages", []):
                content = message["content"]
                for block in [content] if isinstance(content, str) else content:
                    said = json.dumps(block)
                    if '"tool_result"' in said:
                        command = None
                    elif "RUN_SHORT" in said:
                        command = "sleep 5"
            if command is None or not doc.get("tools"):
                return {"kind": "text", "text": "STEP_DONE"}
            use = {"id": f"toolu_{time.time_ns()}", "name": "Bash", "input": {"command": command}}
            return {"kind": "tool", "blocks": [use]}

        def _write(self, events: list[dict]) -> None:
            usage = {
                "input_tokens": 1200,
                "cache_creation_input_tokens": 50,
                "cache_read_input_tokens": 300,
                "output_tokens": 1,
            }
            # Claude's transcript counts each answer by its id.
            events[0]["message"] |= {"id": f"msg_{time.time_ns()}", "usage": usage}
            super()._write(events)

    model = rig._StandInModel()
    model.RequestHandlerClass = Sleeps
    threading.Thread(target=model.serve_forever, daemon=True).start()
    return model


def _home(home: Path, workspace: Path, activity: Path, port: int) -> None:
    from remote_agents.adapters.agents.registry import install_agent_hooks

    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(mode=0o700)
    environment = {
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
        "ANTHROPIC_AUTH_TOKEN": "standin",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "OTEL_LOG_USER_PROMPTS": "1",
        "OTEL_LOG_TOOL_DETAILS": "1",
        "OTEL_EXPORTER_OTLP_COMPRESSION": "gzip",
    }
    written = {
        "env": environment,
        "model": "claude-sonnet-5",
        "permissions": {"allow": ["Bash"], "defaultMode": "default"},
    }
    settings.write_text(json.dumps(written, indent=2) + "\n", encoding="utf-8")
    install_agent_hooks(
        settings, executable=Path(sys.executable), activity_directory=activity, provider="claude"
    )
    known = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    asked = {
        "hasCompletedOnboarding": True,
        "hasSeenAutoModeOutsideReadPrompt": True,
        "theme": "dark",
        "projects": {str(workspace): known},
    }
    (home / ".claude.json").write_text(json.dumps(asked), encoding="utf-8")


async def _drill() -> dict[str, Any]:
    from owned_sockets import owned_socket
    from telemetry_client import event, post, request
    from test_current_step_surfaces import _app, _drawn, _Sessions

    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import provider_descriptors, telemetry_readers
    from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.activity import drain_activity
    from remote_agents.composition.backend import last_active_reader
    from remote_agents.composition.service import telemetry_receiver
    from remote_agents.composition.tui import _local_runtime
    from remote_agents.domain.conversations import ProviderConversationId
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.agent_usage import UsageQuery
    from remote_agents.ports.session_telemetry import read_key, session_token
    from remote_agents.ports.terminal import PromptOutcome
    from remote_agents.production import ProductionPaths

    home, claude, project = Path.home(), ProfileId("claude"), ProjectId("drill")
    workspace, paths = home / "workspace", ProductionPaths.for_home(home)
    workspace.mkdir()
    paths.ensure_directories()
    activity, model = paths.activity_directory, _model()
    activity.mkdir(mode=0o700, exist_ok=True)
    _home(home, workspace, activity, model.port)
    descriptors = provider_descriptors(
        claude_context_directory=paths.claude_context_directory,
        claude_home=home,
        activity_directory=activity,
    )
    (vertical,) = [each for each in descriptors if each.profile_id == claude]
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    store, records = SQLiteSessionStore(connection), FileTelemetryRecords(activity)
    sent: list[str] = []

    def heard(read: Any) -> Any:
        def told(name: str, at: datetime, said: Any) -> Any:
            sent.append(json.dumps([name, dict(said)]))
            return read(name, at, said)

        return told

    async def session() -> SessionId:
        made = SessionId.new()
        identity = SessionDisplayIdentity("drill", "claude", "regular", 1)
        now = datetime.now(UTC)
        await store.save(SessionRecord(made, project, claude, identity, SessionState.RUNNING, now))
        return made

    def spend(made: SessionId, conversation: str, *, exported: bool) -> dict[str, Any]:
        reader = (
            vertical.usage
            if exported
            else next(each for each in provider_descriptors() if each.profile_id == claude).usage
        )
        since = datetime.now(UTC) - timedelta(hours=1)
        query = UsageQuery(claude, workspace, since, conversation, session_id=str(made))
        said = reader.read(query).spend
        return {
            "in": said.tokens_in,
            "out": said.tokens_out,
            "cost": said.cost_usd,
            "estimated": said.cost_estimated,
        }

    async def turn_over() -> bool:
        return any(each.kind is ActivityKind.COMPLETED for each in drain_activity(activity))

    async def settled(made: SessionId) -> bytes:
        """The session's file, once nothing more of the turn is to come."""
        path = activity / "telemetry" / str(made)
        said = b""
        while said != (said := path.read_bytes()):
            await asyncio.sleep(2.5)
        return said

    port = _free_port()
    readers = {key: heard(read) for key, read in telemetry_readers(descriptors).items()}
    receiver = telemetry_receiver(port, paths, store, readers)
    assert await receiver.start()
    server = owned_socket("telemetry")
    terminal = _local_runtime(
        None,
        paths,
        {project: workspace},
        descriptors,
        folder_for=_everyone_in(workspace),
        socket_name=server,
    ).terminal

    async def prompt(session_id: SessionId, text: str) -> None:
        async def typed() -> bool:
            if "Make auto mode your default" in await terminal._gateway.capture(session_id):
                target = f"=ra-{session_id}:"
                subprocess.run(
                    ["tmux", "-L", server, "send-keys", "-t", target, "Escape"],
                    check=True,
                    timeout=10,
                )
                await asyncio.sleep(0.5)
            said = await terminal.send_prompt(session_id, text)
            assert said.outcome is not PromptOutcome.UNCONFIRMED, said
            return said.outcome is PromptOutcome.SENT

        await _until("the prompt is typed", typed, 20)

    facts: dict[str, Any] = {}
    made: SessionId | None = None
    try:
        made, other = await session(), await session()
        launched = await terminal.launch(made, project, claude)
        assert launched.live, launched.detail
        await prompt(made, f"RUN_SHORT {_MARKER}")

        async def runs() -> Any:
            told = records.read(str(made))
            return told if told is not None and told.tool == "Bash" else None

        told = await _until("the file names the tool", runs)
        age = (datetime.now(UTC) - told.at).total_seconds()
        step = FileCurrentSteps(activity).read(str(made)).step
        app = _app(_Sessions(await store.get(made)), None, last_active=last_active_reader(records))
        async with app.run_test(size=(200, 40)) as pilot:
            await app.show_detail(str(made))
            await pilot.pause()
            page = [line.strip() for line in _drawn(app).splitlines() if line.strip()]
        facts["during"] = {
            "tool": told.tool,
            "age": age,
            "step": [step.kind.value, step.text],
            "page": page,
        }
        await _until("the turn ends", turn_over)

        before = await settled(made)
        facts["kept"] = json.loads(before)
        key = read_key(paths.telemetry_key_path)
        assert key is not None
        others = session_token(key, str(other))
        body = request(event("tool_result", tool_name="Other", tool_use_id="x"))
        facts["strangers"] = {
            "other session": (await post(port, others, body))[0],
            "forged": (await post(port, f"{made}.{others.partition('.')[2]}", body))[0],
            "none": (await post(port, None, body))[0],
        }
        facts["unchanged"] = (activity / "telemetry" / str(made)).read_bytes() == before

        conversation = FileConversationMarks(activity).latest(str(made))
        assert conversation is not None
        facts["spend"] = spend(made, conversation, exported=True)
        facts["written"] = spend(made, conversation, exported=False)
        await terminal.force_stop(made)

        made = await session()
        again = await terminal.resume(made, project, claude, ProviderConversationId(conversation))
        assert again.live, again.detail
        await prompt(made, f"Say something. {_MARKER}")
        await _until("the resumed turn ends", turn_over)
        await asyncio.sleep(1.5)
        facts["resumed"] = {
            "heard": (activity / "telemetry" / str(made)).exists(),
            "spend": spend(made, conversation, exported=True),
            "written": spend(made, conversation, exported=False),
        }
        kept = [path for path in paths.state_directory.rglob("*") if path.is_file()]
        facts["marked"] = [
            *(str(path) for path in kept if _MARKER.encode() in path.read_bytes()),
            *(line for line in sent if _MARKER in line),
        ]
        assert sent
        return facts
    except AssertionError as error:
        shown = "" if made is None else await terminal._gateway.capture(made)
        raise AssertionError(f"{error}\n{shown}") from error
    finally:
        if made is not None:
            await terminal.force_stop(made)
        await receiver.stop()
        connection.close()
        model.shutdown()
        model.server_close()


def _everyone_in(folder: Path) -> Any:
    async def folder_for(*_: object) -> Path:
        return folder

    return folder_for


def _free_port() -> int:
    import socket

    with socket.socket() as asked:
        asked.bind(("127.0.0.1", 0))
        return asked.getsockname()[1]


if __name__ == "__main__":
    _facts = asyncio.run(asyncio.wait_for(_drill(), 200))
    Path(sys.argv[1]).write_text(json.dumps(_facts), encoding="utf-8")
