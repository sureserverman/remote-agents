"""Live drill: a real Claude helper's permission question is answered through its hook.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). One real Claude 2.1.358 in a throwaway `HOME` with
the service's generated hooks and a local stand-in model (no login, no quota). The pane runs on
`scripts/dev/drill_tmux.sh` with a throwaway `HOME` and `TMUX_TMPDIR`. An answered helper ask is
answered through the answer file and its command runs; an acknowledged but unanswered ask waits
`HELPER_WAIT_SECONDS` and then draws its question in the pane.
"""

from __future__ import annotations

import json
import os
import re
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


def test_a_real_claude_helpers_question_is_answered_through_the_answer_file(
    tmp_path: Path,
) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("claude", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home = tmp_path / "home"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700, exist_ok=True)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "ANTHROPIC_"))
    }
    env |= {"HOME": str(home), "TMUX_TMPDIR": str(sockets)}
    try:
        done = subprocess.run(
            [
                str(_ROOT / "scripts/dev/drill_tmux.sh"),
                "claude-helper-ask",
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
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"


# --- run by the drill, with its server in $RA_DRILL_SOCKET -----------------------------------


def _sse(wfile, event: dict) -> None:
    wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
    wfile.flush()


class _StandInModel(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.port = self.server_port
        self.lock = threading.Lock()
        self.turn = 0

    def next_turn(self) -> int:
        with self.lock:
            index = self.turn
            self.turn += 1
            return index


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = {}
        if "count_tokens" in self.path:
            out = json.dumps({"input_tokens": 10}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return
        decision = self._decide(doc)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self._emit(decision)
        except OSError:
            pass  # the pane closed or interrupted the stream

    def _texts(self, doc: dict) -> list[str]:
        found = []
        for message in doc.get("messages", []):
            content = message.get("content")
            if isinstance(content, str):
                found.append(content)
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        found.append(str(block.get("text", "")))
        return found

    def _results(self, doc: dict) -> list[str]:
        messages = doc.get("messages", [])
        if not messages:
            return []
        content = messages[-1].get("content")
        if not isinstance(content, list):
            return []
        return [
            str(block.get("tool_use_id"))
            for block in content
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]

    def _decide(self, doc: dict) -> dict:
        server: _StandInModel = self.server  # type: ignore[assignment]
        messages = doc.get("messages", [])
        results = self._results(doc)
        texts = self._texts(doc)
        all_text = "\n".join(texts)
        has_assistant = any(message.get("role") == "assistant" for message in messages)
        if any(str(result).startswith("toolu_bash_") for result in results):
            return {"kind": "text", "text": "HELPER_DONE"}
        if any(str(result).startswith("toolu_agent_") for result in results):
            return {"kind": "text", "text": "MAIN_DONE"}
        helper = re.search(r"HELPER_TASK_DOCOPY number (\d+)", all_text)
        if not has_assistant and helper:
            turn = helper.group(1)
            target = "made.txt" if turn == "0" else f"made-{turn}.txt"
            return {
                "kind": "tool",
                "blocks": [
                    {
                        "id": f"toolu_bash_{server.next_turn()}",
                        "name": "Bash",
                        "input": {
                            "command": f"cp /etc/hostname {target}",
                            "description": "Copy a file",
                        },
                    }
                ],
            }
        if "predominant language of the session" in all_text:
            return {"kind": "text", "text": "Helper ask test"}
        if "BEGIN_MAIN" in all_text:
            turn = server.next_turn()
            return {
                "kind": "tool",
                "blocks": [
                    {
                        "id": f"toolu_agent_{turn + index}",
                        "name": "Agent",
                        "input": {
                            "description": f"helper {turn + index}",
                            "subagent_type": "general-purpose",
                            "prompt": (
                                f"HELPER_TASK_DOCOPY number {turn + index}: "
                                "run the shell command with Bash."
                            ),
                        },
                    }
                    for index in range(2)
                ],
            }
        return {"kind": "text", "text": "MAIN_DONE"}

    def _emit(self, decision: dict) -> None:
        if decision["kind"] == "text":
            text = decision["text"]
            self._write(
                [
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
                        "delta": {"type": "text_delta", "text": text},
                    },
                    {"type": "content_block_stop", "index": 0},
                    {
                        "type": "message_delta",
                        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                        "usage": {"output_tokens": 5},
                    },
                    {"type": "message_stop"},
                ]
            )
            return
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
            }
        ]
        for index, block in enumerate(decision["blocks"]):
            events += [
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {
                        "type": "tool_use",
                        "id": block["id"],
                        "name": block["name"],
                        "input": {},
                    },
                },
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {
                        "type": "input_json_delta",
                        "partial_json": json.dumps(block["input"]),
                    },
                },
                {"type": "content_block_stop", "index": index},
            ]
        events += [
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 10},
            },
            {"type": "message_stop"},
        ]
        self._write(events)

    def _write(self, events: list[dict]) -> None:
        for event in events:
            _sse(self.wfile, event)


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


def _open_pane(home: Path, workspace: Path, port: int, session_id: object) -> str:
    target = "ra-claude-helper"
    made = _tmux(
        "new-session",
        "-d",
        "-s",
        target,
        "-x",
        "200",
        "-y",
        "50",
        "-c",
        str(workspace),
        "env",
        f"HOME={home}",
        f"REMOTE_AGENTS_SESSION_ID={session_id}",
        f"ANTHROPIC_BASE_URL=http://127.0.0.1:{port}",
        "ANTHROPIC_API_KEY=sk-ant-standin",
        "ANTHROPIC_AUTH_TOKEN=standin",
        "ANTHROPIC_MODEL=standin-model",
        "DISABLE_TELEMETRY=1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "TERM=xterm-256color",
        "claude",
        "--permission-mode",
        "default",
        "--model",
        "standin-model",
    )
    assert made.returncode == 0, made.stderr
    pane = _tmux("list-panes", "-t", f"={target}:", "-F", "#{pane_id}").stdout.strip()
    assert pane, "no pane started"
    deadline = time.monotonic() + 90.0
    while time.monotonic() < deadline:
        text = _capture(pane)
        if "Make auto mode your default permission mode" in text:
            _tmux("send-keys", "-t", pane, "Down")
            time.sleep(0.3)
            _tmux("send-keys", "-t", pane, "Enter")
            time.sleep(2.0)
            continue
        if "Do you want to use this API key" in text:
            _tmux("send-keys", "-t", pane, "Up")
            time.sleep(0.3)
            _tmux("send-keys", "-t", pane, "Enter")
            time.sleep(2.0)
            continue
        if "manual mode on" in text:
            time.sleep(1.0)
            return pane
        time.sleep(0.4)
    raise AssertionError(f"Claude never reached its composer:\n{_capture(pane)}")


def _prompt(pane: str, text: str) -> None:
    _tmux("send-keys", "-t", pane, "-l", text)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and text not in _capture(pane):
        time.sleep(0.1)
    assert text in _capture(pane), f"the prompt was not typed:\n{_capture(pane)}"
    time.sleep(0.4)
    _tmux("send-keys", "-t", pane, "Enter")


async def _drill_async() -> None:
    from remote_agents.adapters.agents.claude.ask_answer import ClaudeAskAnswers
    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.domain.models import SessionId
    from remote_agents.ports.agent_control import PermissionAnswer
    from remote_agents.ports.ask_answer import AskDelivery
    from remote_agents.ports.ask_spool import HELPER_WAIT_SECONDS, acknowledge_helper_asks

    class _Pane:
        async def shows_dialog(self, _session_id) -> bool:
            return False

        async def screen(self, _session_id) -> str | None:
            return None

        async def press_when(self, *_args) -> bool:
            raise AssertionError("Claude is answered through its hook, never by a key")

        async def settle_turn(self, _session_id) -> None:
            return None

    home = Path(os.environ["HOME"])
    workspace = home / "workspace"
    workspace.mkdir()
    activity = home / "activity"
    activity.mkdir(mode=0o700)
    (home / ".claude").mkdir(mode=0o700)
    install_agent_hooks(
        home / ".claude" / "settings.json",
        executable=Path(sys.executable),
        activity_directory=activity,
        provider="claude",
    )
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

    model = _StandInModel()
    thread = threading.Thread(target=model.serve_forever, daemon=True)
    thread.start()
    session_id = SessionId.new()
    try:
        pane = _open_pane(home, workspace, model.port, session_id)
        _prompt(pane, "BEGIN_MAIN")
        asks: list[Path] = []
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            asks = (
                sorted((activity / "asks").glob(f"{session_id}.*.ask"))
                if (activity / "asks").exists()
                else []
            )
            if len(asks) >= 2:
                break
            time.sleep(0.05)
        assert len(asks) == 2, f"two helper ask files never appeared:\n{_capture(pane)}"
        started = time.monotonic()
        acknowledged = acknowledge_helper_asks(activity)
        assert len(acknowledged) == 2, "the service acknowledged no helper ask"
        service = ClaudeAskAnswers(activity, _Pane(), closed_within=5.0, taken_within=3.0)
        ask = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ask = await service.pending_permission(session_id)
            if ask is not None:
                break
            await __import__("asyncio").sleep(0.05)
        assert ask is not None and ask.asker is not None, (
            f"the helper ask was not read:\n{_capture(pane)}"
        )
        answered_target = ask.resources[0].rsplit(" ", 1)[-1]
        unanswered_target = "made-1.txt" if answered_target == "made.txt" else "made.txt"
        assert answered_target in ("made.txt", "made-1.txt"), ask.resources
        said = await service.answer_permission(
            session_id, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        assert said is AskDelivery.TAKEN, said
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not (workspace / answered_target).exists():
            time.sleep(0.1)
        assert (workspace / answered_target).exists(), f"the command never ran:\n{_capture(pane)}"

        # The other helper was acknowledged and never answered. Its hook waits its full stated
        # time, then Claude draws the question in the pane.
        time.sleep(5.0)
        assert "from the general-purpose agent" not in _capture(pane), "the question drew early"
        deadline = time.monotonic() + HELPER_WAIT_SECONDS + 15.0
        while time.monotonic() < deadline:
            if "from the general-purpose agent" in _capture(pane):
                break
            time.sleep(0.3)
        waited = time.monotonic() - started
        screen = _capture(pane)
        assert "from the general-purpose agent" in screen, (
            f"the question never drew after the wait:\n{screen}"
        )
        assert unanswered_target in screen, screen
        assert waited >= HELPER_WAIT_SECONDS - 4.0, f"the question drew after only {waited:.1f} s"
        assert not (workspace / unanswered_target).exists(), "an unanswered command ran"
    finally:
        import contextlib

        with contextlib.suppress(Exception):
            _tmux("kill-session", "-t", "=ra-claude-helper:")
        with contextlib.suppress(Exception):
            model.shutdown()
            model.server_close()
            thread.join(timeout=5)


def _drill() -> None:
    import asyncio

    asyncio.run(_drill_async())


if __name__ == "__main__":
    _drill()
