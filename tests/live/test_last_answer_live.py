"""Live: the last answer that is read from a real agent is the one its pane shows.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Codex and OpenCode, each in a private home
on a private tmux server, with a stand-in model: no login, no quota. Codex is asked through the
service's own composition (`test_codex_message_route.py`'s rig), OpenCode through a server of the
drill's own, without a network.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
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
sys.path[:0] = [str(_ROOT / "tests" / each) for each in ("support", "live")]

_BOUNDS = {"max_lines": 500, "max_bytes": 128 * 1024}
_TALK, _OUTPUT, _FINAL = "TALK on the way", "OUTPUT of a tool", "FINAL answer of the turn"


def test_codex_gives_the_answer_its_pane_shows(tmp_path: Path) -> None:
    from test_codex_message_route import run_drill

    facts = run_drill(Path(__file__), tmp_path, "codex")

    assert facts["before_any_turn"] == ["none", ""]
    assert facts["after_a_turn"] == ["answered", "ANSWER MARK_ONE"]
    assert facts["the_pane_shows_it"]
    assert facts["while_the_next_runs"] == ["answered", "ANSWER MARK_ONE"]
    assert facts["with_no_daemon"] == ["unreachable", ""]


def test_opencode_gives_the_answer_its_pane_shows() -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("opencode", "tmux", "bwrap"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    # Short: a tmux socket's path has 107 characters at most.
    home = Path(tempfile.mkdtemp(prefix="ra-oc-", dir="/tmp"))
    try:
        facts = _sandboxed(home)
    finally:
        shutil.rmtree(home, ignore_errors=True)

    assert facts["before_any_turn"] == ["none", ""]
    assert facts["while_the_first_runs"] == ["none", ""]
    assert facts["after_a_turn"] == ["answered", _FINAL]
    assert facts["the_pane_shows_it"]
    assert facts["with_no_server"] == ["unreachable", ""]


def _sandboxed(home: Path) -> dict[str, Any]:
    """Its own network and processes: a server of the owner's is out of reach, and so is a login."""
    for folder in ("tmp", "project", f"tmux-{os.getuid()}"):
        (home / folder).mkdir(mode=0o700)
    ours = ("REMOTE_AGENTS_", "TMUX", "ANTHROPIC_", "CLAUDE", "OPENCODE", "CODEX_", "PI_", "XDG_")
    environment = {name: each for name, each in os.environ.items() if not name.startswith(ours)}
    environment |= {
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "TMUX_TMPDIR": str(home),
        "OPENCODE_PASSWORD": "drill",
        "TERM": "xterm-256color",
    }
    sandbox = ["bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent"]
    sandbox += ["--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    sandbox += ["--bind", str(home), str(home)]
    drill, receipt = str(_ROOT / "scripts/dev/drill_tmux.sh"), home / "facts.json"
    done = subprocess.run(
        [*sandbox, drill, "last-answer", sys.executable, __file__, "opencode", str(receipt)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    facts = json.loads(receipt.read_text(encoding="utf-8"))
    print(json.dumps(facts, indent=1))
    return facts


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


async def _until(what: str, check: Callable[[], Awaitable[Any]], seconds: float = 40.0) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := await check():
            return found
        await asyncio.sleep(0.2)
    raise AssertionError(f"never: {what}")


async def _codex() -> dict[str, Any]:
    from test_codex_message_route import _Model, _served
    from test_codex_present_conversation import _AsyncRunner, _capture

    from remote_agents.domain.models import ProfileId

    model = _Model()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    facts: dict[str, Any] = {}
    try:
        async with _served(model) as service:
            answers = service.backend.last_answers
            # The composed reader, reaching the private daemon in place of this host's.
            answers._readers[ProfileId("codex")]._daemon = service.daemon

            async def read() -> list[str]:
                shown = await answers.read(service.session, **_BOUNDS)
                return [shown.state.value, shown.text]

            async def drawn() -> bool:
                return "ANSWER MARK_ONE" in _capture(service.pane)

            async def finished() -> list[str] | None:
                found = await read()
                return found if found[0] == "answered" else None

            facts["before_any_turn"] = await read()
            await service.relay.submit(service.session, "MARK_ONE hello")
            await _until("the pane shows the answer", drawn)
            facts["after_a_turn"] = await _until("the turn is over", finished)
            facts["the_pane_shows_it"] = facts["after_a_turn"][1] in _capture(service.pane)

            await service.relay.submit(service.session, "MARK_SLOW hello")

            async def asked() -> bool:
                return any(each and each[-1].startswith("MARK_SLOW") for each in model.asked)

            await _until("the next turn runs", asked)
            facts["while_the_next_runs"] = await read()

            stopped = await _AsyncRunner().run(
                (str(service.codex), "app-server", "daemon", "stop"), timeout=30
            )
            assert stopped.returncode == 0, stopped.stderr
            await asyncio.sleep(1)
            facts["with_no_daemon"] = await read()
    finally:
        model.shutdown()
        model.server_close()
    return facts


class _OpenCodeModel(BaseHTTPRequestHandler):
    """Says a word, asks for a command that takes 4 seconds, and then answers."""

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ran = any(message["role"] == "tool" for message in asked["messages"])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if not asked.get("tools"):
            self._say({"content": "A title"})
            self._say({}, "stop")
        elif not ran:
            given = json.dumps({"command": f"sleep 4; echo {_OUTPUT}", "description": "wait"})
            call = {"name": "shell", "arguments": given}
            self._say({"content": _TALK})
            self._say(
                {"tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": call}]}
            )
            self._say({}, "tool_calls")
        else:
            self._say({"content": _FINAL})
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
    from remote_agents.adapters.agents.opencode.control import OpenCodeControl
    from remote_agents.adapters.agents.opencode.last_answer import OpenCodeLastAnswer
    from remote_agents.application.last_answer import LastAnswers
    from remote_agents.domain.models import ProfileId, SessionId, SessionState
    from remote_agents.ports.agent_server import AgentServerAddress

    home, port, agent = Path.home(), 41991, ProfileId("opencode")
    project, server_at = home / "project", f"http://127.0.0.1:{port}"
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
    settings = home / ".config" / "opencode" / "opencode.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps(written), encoding="utf-8")

    def call(path: str, body: dict[str, Any] | None = None) -> Any:
        login = base64.b64encode(f"opencode:{os.environ['OPENCODE_PASSWORD']}".encode()).decode()
        request = urllib.request.Request(
            f"{server_at}{path}",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Basic {login}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=20) as answer:
            return json.loads(answer.read() or b"null")

    def tmux(*arguments: str) -> str:
        argv = ["tmux", "-L", os.environ["RA_DRILL_SOCKET"], *arguments]
        return subprocess.run(argv, capture_output=True, text=True, check=True).stdout

    async def up() -> bool:
        with contextlib.suppress(OSError):
            return bool(call("/api/info"))
        return False

    facts: dict[str, Any] = {}
    with (home / "server.out").open("w") as out:
        server = subprocess.Popen(
            ["opencode", "serve", "--port", str(port)], cwd=project, stdout=out, stderr=out
        )
        pane = ""
        try:
            await _until("OpenCode serves", up)
            made = call("/api/session", {"location": {"directory": str(project)}})
            conversation, session = made["data"]["id"], SessionId.new()
            argv = ["opencode", "--server", server_at, "--session", conversation]
            where = ["-t", "=drill:", "-c", str(project)]
            pane = tmux("new-window", "-d", "-P", "-F", "#{pane_id}", *where, *argv).strip()

            class Servers:
                async def address(self, _session: SessionId) -> AgentServerAddress:
                    return AgentServerAddress(server_at, os.environ["OPENCODE_PASSWORD"])

                async def conversation(self, _session: SessionId) -> str:
                    return conversation

            class Store:
                async def get(self, _session: SessionId) -> SimpleNamespace:
                    return SimpleNamespace(state=SessionState.RUNNING, profile_id=agent)

            async def title(_session: SessionId) -> str:
                return tmux("display-message", "-p", "-t", pane, "#{pane_title}").strip()

            reader = OpenCodeLastAnswer(OpenCodeControl(Servers()), title)  # type: ignore[arg-type]
            answers = LastAnswers(Store(), {agent: reader})  # type: ignore[arg-type]

            async def read() -> list[str]:
                shown = await answers.read(session, **_BOUNDS)
                return [shown.state.value, shown.text]

            async def shows(words: str) -> bool:
                return words in tmux("capture-pane", "-p", "-t", pane)

            async def finished() -> list[str] | None:
                found = await read()
                return found if found[0] == "answered" else None

            await _until("the pane is drawn", lambda: shows("Stand-in"))
            facts["before_any_turn"] = await read()
            call(f"/api/session/{conversation}/prompt", {"text": "go"})
            await _until("the first turn runs", lambda: shows(_TALK))
            facts["while_the_first_runs"] = await read()
            await _until("the pane shows the answer", lambda: shows(_FINAL))
            facts["after_a_turn"] = await _until("the turn is over", finished)
            facts["the_pane_shows_it"] = await shows(facts["after_a_turn"][1])
            server.terminate()
            server.wait(20)
            facts["with_no_server"] = await read()
        except AssertionError as error:
            screen = tmux("capture-pane", "-p", "-t", pane) if pane else ""
            told = (home / "server.out").read_text(encoding="utf-8")[-2000:]
            raise AssertionError(f"{error}; {facts}\n{screen}\n{told}") from error
        finally:
            server.terminate()
            server.wait(20)
            model.shutdown()
            model.server_close()
    return facts


if __name__ == "__main__":
    sys.path[:0] = [str(_ROOT)]
    found = asyncio.run(
        asyncio.wait_for({"codex": _codex, "opencode": _opencode}[sys.argv[1]](), 220)
    )
    Path(sys.argv[2]).write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
