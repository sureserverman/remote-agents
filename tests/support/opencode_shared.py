"""A disposable OpenCode 2 shared service, its panes and a paired client, for the live drills.

OpenCode's shared service listens on one fixed port for the whole machine, so a drill that
starts one outside a private network namespace would reach the owner's. `run_isolated` is the
only way in: it wraps a drill script in bubblewrap with its own network and process namespaces
and a throwaway home, and `SharedServiceLab` refuses to start anywhere else.

Nothing here prints or returns a credential. `SharedServiceLab.receipt` is the only way out for
a result, and it refuses one that contains a password, link or token the lab has seen.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from loopback_http import ThreadingLoopbackServer

VERSION = "opencode v2.5.1"
FIXED_PORT = 49374
SERVICE_URL = f"http://127.0.0.1:{FIXED_PORT}"

#: Names the host's network namespace, so the lab can tell that it is not in it.
_HOST_NETWORK = "RA_DRILL_HOST_NETWORK"
_MARKER = re.compile(r"MARKER_[A-Z0-9]+")


class LabFailure(RuntimeError):
    """The lab could not do something safely, or a step did not happen in time."""


# ------------------------------------------------------------------------ the outside


def unavailable() -> str | None:
    """Why the shared-service drills cannot run here, or None."""
    executable = shutil.which("opencode")
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or executable is None:
        return "requires live acceptance and installed OpenCode 2"
    found = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()
    return None if found == VERSION else f"requires {VERSION}, found {found}"


def run_isolated(script: Path, scenario: str, folder: Path, *, timeout: float) -> dict[str, Any]:
    """Run `script scenario <result>` in private namespaces and return what it recorded."""
    isolated = shutil.which("bwrap")
    if isolated is None:
        raise LabFailure("bubblewrap is required; refusing to reach the host's fixed port")
    result = folder / f"{scenario}.json"
    environment = {
        key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ
    } | {
        "HOME": str(folder),
        "TMPDIR": str(folder),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parent),
        _HOST_NETWORK: os.readlink("/proc/self/ns/net"),
    }
    completed = subprocess.run(
        [
            isolated,
            "--unshare-net",
            "--unshare-pid",
            "--die-with-parent",
            *("--ro-bind", "/", "/"),
            *("--bind", str(folder), str(folder)),
            *("--proc", "/proc"),
            *("--dev", "/dev"),
            sys.executable,
            str(script),
            scenario,
            str(result),
        ],
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise LabFailure(f"the isolated {scenario} drill failed:\n{completed.stderr[-4000:]}")
    return json.loads(result.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------- the inside


def wait_until(condition: Callable[[], Any], *, timeout: float = 15.0, step: float = 0.2) -> Any:
    """The first truthy answer, or the last falsy one once the time is up."""
    deadline = time.monotonic() + timeout
    while True:
        found = condition()
        if found or time.monotonic() >= deadline:
            return found
        time.sleep(step)


def http(
    path: str, method: str = "GET", body: dict[str, Any] | None = None, *, password: str | None
) -> tuple[int, Any]:
    """One request to the shared service. A connection that fails answers status 0."""
    headers = {"Accept": "application/json"}
    if password is not None:
        token = base64.b64encode(f"opencode:{password}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(SERVICE_URL + path, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as answer:
            return answer.status, _parsed(answer.read())
    except urllib.error.HTTPError as error:
        return error.code, _parsed(error.read())
    except (urllib.error.URLError, OSError, ValueError):
        return 0, None


def _parsed(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _markers(message: Mapping[str, Any]) -> list[str]:
    content = message.get("content")
    if isinstance(content, list):
        content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return _MARKER.findall(content) if isinstance(content, str) else []


SLOW = "MARKER_SLOW"
"""A prompt whose answer is fifteen seconds of text with no approval in it."""

DELEGATE = "MARKER_DELEGATE"
"""A prompt handed to a subagent, which then waits on an approval of its own."""


class _Model(BaseHTTPRequestHandler):
    """A loopback model: one shell approval per turn, then `verified <the prompt's marker>`."""

    server: _ModelServer

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request.get("messages", [])
        prompts = [i for i, message in enumerate(messages) if message.get("role") == "user"]
        after = messages[prompts[-1] + 1 :] if prompts else []
        approved = any(message.get("role") == "tool" for message in after)
        marker = next((m[-1] for i in reversed(prompts) if (m := _markers(messages[i]))), "")
        asks = not approved and any(
            tool["function"]["name"] == "shell" for tool in request.get("tools", [])
        )
        if marker == SLOW and request.get("tools"):
            self._write_slowly()
            return
        if marker == DELEGATE and asks:
            self._delegate()
            return
        if approved:
            self.server.continued.append(marker)
        # A request with neither is the title the client asks for. It must not carry the
        # marker, or the pane would show it before the turn it names had finished.
        delta: dict[str, Any] = {
            "role": "assistant",
            "content": f"verified {marker}" if approved else "fixture title",
        }
        if asks:
            call = {"name": "shell", "arguments": '{"command":"echo proof","description":"Drill"}'}
            delta = {
                "role": "assistant",
                "tool_calls": [{"index": 0, "id": "drill", "type": "function", "function": call}],
            }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for content, reason in ((delta, None), ({}, "tool_calls" if asks else "stop")):
            chunk: dict[str, Any] = {
                "id": "chatcmpl-drill",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "drill",
                "choices": [{"index": 0, "delta": content, "finish_reason": reason}],
            }
            if reason:
                chunk["usage"] = {"prompt_tokens": 80, "completion_tokens": 7, "total_tokens": 87}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _delegate(self) -> None:
        task = {"description": "Drill", "prompt": "MARKER_CHILD hello", "agent": "general"}
        call = {"name": "subagent", "arguments": json.dumps(task)}
        tool = {"index": 0, "id": "delegate", "type": "function", "function": call}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self._chunk({"role": "assistant", "tool_calls": [tool]}, None)
        self._chunk({}, "tool_calls")
        self.wfile.write(b"data: [DONE]\n\n")

    def _write_slowly(self) -> None:
        self.server.slow_answers += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        with contextlib.suppress(OSError):  # the service that asked was stopped mid-answer
            for number in range(60):
                self._chunk({"role": "assistant", "content": f"word{number} "}, None)
                self.wfile.flush()
                time.sleep(0.25)
            self._chunk({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")

    def _chunk(self, delta: dict[str, Any], reason: str | None) -> None:
        choice = {"index": 0, "delta": delta, "finish_reason": reason}
        chunk = {"id": "chatcmpl-slow", "object": "chat.completion.chunk", "created": 1}
        self.wfile.write(
            f"data: {json.dumps(chunk | {'model': 'drill', 'choices': [choice]})}\n\n".encode()
        )


class _ModelServer(ThreadingLoopbackServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Model)
        self.continued: list[str] = []
        """The marker of every turn that went on after its approval, in order."""
        self.slow_answers = 0


class SharedServiceLab:
    """One throwaway home with a loopback model, for a drill running inside `run_isolated`."""

    def __init__(self, root: Path) -> None:
        host = os.environ.get(_HOST_NETWORK)
        if not host or host == os.readlink("/proc/self/ns/net"):
            raise LabFailure("not in a private network namespace; refusing the fixed port")
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", FIXED_PORT))
            except OSError as error:
                raise LabFailure("the fixed port is taken inside the namespace") from error
        self.root = root
        self.home = root / "home"
        self.project = root / "project"
        for folder in (self.home, self.project, root / "tmp"):
            folder.mkdir(parents=True)
        self.executable = Path(shutil.which("opencode") or "")
        self.environment = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local" / "share"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "TMPDIR": str(root / "tmp"),
            "PATH": os.environ["PATH"],
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
        }
        self.settings_path = self.home / ".config" / "opencode" / "service.json"
        self.state_path = self.home / ".local" / "state" / "opencode" / "service.json"
        self.token = ""
        self._secrets: set[str] = set()
        self._panes: dict[str, Path] = {}
        self._model = _ModelServer()
        threading.Thread(target=self._model.serve_forever, daemon=True).start()
        self._write_configuration()

    def __enter__(self) -> SharedServiceLab:
        return self

    def __exit__(self, *_exception: object) -> None:
        for key in list(self._panes):
            self.close_pane(key)
        self.cli("service", "stop")
        self._model.shutdown()
        self._model.server_close()

    def _write_configuration(self) -> None:
        provider = {
            "name": "Drill",
            "npm": "@ai-sdk/openai-compatible",
            "options": {
                "baseURL": f"http://127.0.0.1:{self._model.server_port}/v1",
                "apiKey": "local",
            },
            "models": {
                "drill": {"name": "Drill", "limit": {"context": 32000, "output": 512}},
            },
        }
        self.settings_path.parent.mkdir(parents=True)
        (self.settings_path.parent / "opencode.json").write_text(
            json.dumps(
                {
                    "model": "drill/drill",
                    "permissions": [{"action": "shell", "resource": "*", "effect": "ask"}],
                    "provider": {"drill": provider},
                }
            ),
            encoding="utf-8",
        )

    def cli(self, *arguments: str) -> int:
        """One OpenCode command's status. Its output can carry a link, so it is not returned."""
        return self._command(*arguments).returncode

    def _command(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.executable, *arguments],
            cwd=self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )

    # -- the service ------------------------------------------------------

    def service(self) -> dict[str, Any] | None:
        """The running service's own record, or None while no recorded process is alive."""
        try:
            record = json.loads(self.state_path.read_text(encoding="utf-8"))
            os.kill(record["pid"], 0)
        except (OSError, ValueError, KeyError):
            return None
        self._secrets.add(record["password"])
        return record

    def service_after(self, pid: int) -> dict[str, Any] | None:
        """The service that replaced `pid`, or None when nothing did within 20 seconds."""

        def replacement() -> dict[str, Any] | None:
            record = self.service()
            return record if record is not None and record["pid"] != pid else None

        return wait_until(replacement, timeout=20)

    def identity_names(self, pid: int) -> list[str]:
        """Which of this project's variables a process carries. Names only, never a value."""
        raw = Path(f"/proc/{pid}/environ").read_bytes()
        names = {entry.split(b"=", 1)[0].decode() for entry in raw.split(b"\0") if entry}
        return sorted(name for name in names if name.startswith("REMOTE_AGENTS_"))

    def pair(self) -> None:
        """Redeem one pairing link, as a phone would, and keep its token for this client."""
        link = re.search(r"/auth/connect/([A-Za-z0-9._-]+)", self._command("pair").stdout)
        if link is None:
            raise LabFailure("`opencode pair` printed no connect link")
        self.redeem(link.group(0))

    def redeem(self, link: str) -> None:
        """Open one pairing link, whoever minted it, and keep the token it grants."""
        path = link[link.index("/auth/connect/") :]
        self._secrets |= {path, path.rpartition("/")[2]}
        status, answer = http(path, password=None)
        if status != 200 or not isinstance(answer, dict) or not answer.get("token"):
            raise LabFailure(f"redeeming the pairing link answered {status}")
        self.token = answer["token"]
        self._secrets.add(self.token)

    def asks(self, conversation: str) -> list[str]:
        """The conversation's pending approvals, as the paired client lists them."""
        return self.listing(conversation)[1]

    def listing(self, conversation: str) -> tuple[int, list[str]]:
        """The status of that listing beside it, so "none" can be told from "not answered"."""
        status, answer = http(f"/api/session/{conversation}/permission", password=self.token)
        rows = answer.get("data") if status == 200 and isinstance(answer, dict) else None
        return status, [row["id"] for row in rows or []]

    def reply(self, conversation: str, request: str) -> int:
        """Approve one request once, as the paired client."""
        return http(
            f"/api/session/{conversation}/permission/{request}/reply",
            "POST",
            {"decision": "once"},
            password=self.token,
        )[0]

    def prompt(self, conversation: str, text: str) -> int:
        """Send one prompt, as the paired client."""
        return http(
            f"/api/session/{conversation}/prompt",
            "POST",
            {"text": text},
            password=self.token,
        )[0]

    def continuations(self, marker: str) -> int:
        """How many times the model went on with this prompt after its approval."""
        return self._model.continued.count(marker)

    @property
    def slow_answers(self) -> int:
        """How many times the model was asked to write the slow answer."""
        return self._model.slow_answers

    # -- the panes --------------------------------------------------------

    def _tmux(self, key: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-S", str(self._panes[key]), *arguments],
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def open_pane(self, key: str, argv: tuple[str, ...], environment: Mapping[str, str]) -> None:
        """Start an agent pane on its own tmux server and wait for its composer."""
        self._panes[key] = self.root / f"{key}.sock"
        started = subprocess.run(
            [
                *("tmux", "-S", str(self._panes[key]), "new-session", "-d"),
                *("-x", "140", "-y", "45", "-c", str(self.project)),
                *argv,
            ],
            env=dict(environment),
            capture_output=True,
            timeout=10,
            check=False,
        )
        if started.returncode != 0:
            raise LabFailure(f"tmux could not start pane {key}")
        if not wait_until(lambda: "Ask anything" in self.screen(key), timeout=20):
            raise LabFailure(f"pane {key} did not reach its composer")
        # The composer is drawn before the model list has loaded, and a key sent before that is
        # dropped. No screen change marks the end of it (measured on 2.5.1).
        time.sleep(2)

    def close_pane(self, key: str) -> None:
        self._tmux(key, "kill-session")
        del self._panes[key]

    def screen(self, key: str) -> str:
        return self._tmux(key, "capture-pane", "-p").stdout

    def pane_asks(self, key: str) -> bool:
        return "Allow once" in self.screen(key)

    def send(self, key: str, marker: str) -> None:
        for arguments in (("-l", f"{marker} hello"), ("Enter",)):
            if self._tmux(key, "send-keys", *arguments).returncode != 0:
                raise LabFailure(f"could not type into pane {key}")

    def pending(self, key: str, conversation: str) -> str:
        """The one approval this conversation waits on, once the pane draws it too."""
        found = wait_until(lambda: self.pane_asks(key) and self.asks(conversation))
        if not found or len(found) != 1:
            raise LabFailure(f"pane {key} did not reach exactly one approval")
        return found[0]

    def continued(self, key: str, conversation: str, marker: str) -> bool:
        """Whether the pane drew the rest of its turn, with nothing left to approve."""
        return bool(
            wait_until(
                lambda: (
                    f"verified {marker}" in self.screen(key)
                    and not self.pane_asks(key)
                    and not self.asks(conversation)
                )
            )
        )

    # -- the result -------------------------------------------------------

    def receipt(self, facts: dict[str, Any]) -> str:
        """The facts as JSON, or a refusal when one of them contains a credential."""
        written = json.dumps(facts, indent=2, sort_keys=True)
        if any(secret in written for secret in self._secrets):
            raise LabFailure("a credential reached the receipt; nothing was written")
        return written
