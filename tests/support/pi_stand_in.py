"""A model for the real Pi that costs nothing: three scripted answers on 127.0.0.1.

Pi takes a provider from `models.json` in its agent folder, and `PI_CODING_AGENT_DIR` moves that
folder (0.85.1), so a drill runs whole turns with no login and never reads the owner's `~/.pi`.
What the prompt says chooses the answer: `RUN_A_COMMAND` gets one `bash` call and then the plain
answer, `TAKE_YOUR_TIME` an answer that takes ten seconds, and anything else the plain answer.

What Pi was seen to do on it is in `docs/acceptance-pi-screens.md` and
`docs/acceptance-pi-events.md`.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from loopback_http import ThreadingLoopbackServer

ANSWER = "The stand-in model answered."
RUN_A_COMMAND = "please run a command"
TAKE_YOUR_TIME = "please take your time"
COMMAND = "echo stand-in-command"
SLOW_SECONDS = 10.0
_SLOW_WORDS = 40

_PROVIDER = "stand-in"
_MODEL = "stand-in-model"
_PRICES = {"input": 2, "output": 30, "cacheRead": 0.5, "cacheWrite": 7}
"""Dollars for a million tokens: one answer, of 1200 in and 80 out, costs $0.0048."""


class StandInModel(ThreadingLoopbackServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Completions)
        self.prompts: list[str] = []
        """What each request's newest user message said, oldest request first."""
        self.conversations: list[list[str]] = []
        """Every user message each request carried, oldest request first."""
        self.address = f"http://127.0.0.1:{self.server_port}/v1"


class _Completions(BaseHTTPRequestHandler):
    server: StandInModel

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        newest = max(i for i, message in enumerate(messages) if message["role"] == "user")
        prompt = _text(messages[newest])
        ran = any(message["role"] == "tool" for message in messages[newest + 1 :])
        self.server.prompts.append(prompt)
        said = [_text(message) for message in messages if message["role"] == "user"]
        self.server.conversations.append(said)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        with contextlib.suppress(OSError):  # the turn was interrupted, and nobody reads on
            if RUN_A_COMMAND in prompt and not ran:
                arguments = json.dumps({"command": COMMAND})
                call = {"name": "bash", "arguments": arguments}
                tool = {"index": 0, "id": "stand-in-call", "type": "function", "function": call}
                self._chunk({"role": "assistant", "tool_calls": [tool]})
                self._finish("tool_calls")
                return
            if TAKE_YOUR_TIME in prompt:
                for number in range(_SLOW_WORDS):
                    self._chunk({"role": "assistant", "content": f"word{number} "})
                    time.sleep(SLOW_SECONDS / _SLOW_WORDS)
            self._chunk({"role": "assistant", "content": ANSWER})
            self._finish("stop")

    def _finish(self, reason: str) -> None:
        used = {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280}
        self._chunk({}, reason, usage=used)
        self.wfile.write(b"data: [DONE]\n\n")

    def _chunk(self, delta: Mapping[str, Any], reason: str | None = None, **more: Any) -> None:
        chunk = {
            "id": "chatcmpl-stand-in",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": _MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            **more,
        }
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.flush()


def _text(message: Mapping[str, Any]) -> str:
    content = message["content"]
    if isinstance(content, str):
        return content
    return " ".join(part.get("text", "") for part in content)


@contextlib.contextmanager
def stand_in_model() -> Iterator[StandInModel]:
    """A model that answers for as long as the block runs, on a port of its own."""
    model = StandInModel()
    serving = threading.Thread(target=model.serve_forever, daemon=True)
    serving.start()
    try:
        yield model
    finally:
        model.shutdown()
        model.server_close()
        serving.join()


def pi_agent_folder(root: Path, address: str) -> dict[str, str]:
    """Write a Pi agent folder at `root` whose one model is at `address`.

    Returns what a Pi process needs in its environment to use it, and to stay offline.
    """
    root.mkdir(mode=0o700, parents=True)
    provider = {
        "baseUrl": address,
        "api": "openai-completions",
        "apiKey": "not-a-key",
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False},
        "models": [
            {"id": _MODEL, "contextWindow": 128000, "maxTokens": 4096, "cost": _PRICES},
        ],
    }
    settings = {"defaultProvider": _PROVIDER, "defaultModel": _MODEL}
    (root / "models.json").write_text(json.dumps({"providers": {_PROVIDER: provider}}))
    (root / "settings.json").write_text(json.dumps(settings))
    return {"PI_CODING_AGENT_DIR": str(root), "PI_OFFLINE": "1"}
