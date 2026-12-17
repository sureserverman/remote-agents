"""Qualify what OpenCode 2's host pairing reaches: the shared service, not owned servers.

Measured on opencode v2.5.1 inside a private network namespace, a private HOME and a
loopback model. The live run starts two managed roots, each on the per-session server this
service owns, plus the machine-wide background service, and then redeems one host pairing
link as a second client.

The result is an explicit verdict per route, not a promise of phone parity:

* The shared-service route works on sessions that shared service owns: its redeemed token
  sees the pending ask, answers it once, and the original pane continues. The token keeps
  working across a service restart while the single-use link code does not.
* Host pairing against the managed owned roots is **host-only**. The shared service lists
  the same stored history because both servers use the same data directory, but its active
  map and pending asks are empty for those roots, and answering their live ask answers 404.
  A prompt sent through the shared service starts a separate engine on that conversation;
  its ask and continuation never appear in the original pane.
* The owned server has its own provider pairing route (`POST /api/pair` and its connect
  route), and that token scopes to and controls that server's root. That route is local to
  the owned loopback listener; host pairing does not bridge it and no provider tunnel is
  exposed for it.

The test never records a token, link, password or screen. It refuses fixed-port collisions
and contacts no owner service: bubblewrap creates the isolated network namespace and the
test fails closed when that isolation is unavailable.
"""

from __future__ import annotations

import asyncio
import base64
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
import urllib.parse
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from opencode_roster import put_on_roster

from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.application.activity import drain_activity
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import closed_profiles, opencode_session_id
from remote_agents.ports.agent_activity import ActivityKind

pytestmark = pytest.mark.live_acceptance

VERSION = "opencode v2.5.1"
FIXED_PORT = 49374
INNER_ARGUMENT = "--pairing-scope-inner"
REVOCATION_ARGUMENT = "--pairing-revocation-inner"


def test_host_pairing_reaches_only_the_shared_service(tmp_path: Path, request) -> None:
    """Qualify the boundary in a private network namespace; fail closed without one."""
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2")
    executable = Path(shutil.which("opencode") or "")
    version = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()
    if version != VERSION:
        pytest.skip(f"requires {VERSION}, found {version}")
    isolated = shutil.which("bwrap")
    if isolated is None:
        pytest.fail(
            "bubblewrap is required to isolate the OpenCode fixed port before live pairing "
            "scope; refusing to contact the host service"
        )
    result_path = tmp_path / "scope.json"
    wrapper = Path(__file__).resolve()
    command = [
        isolated,
        "--unshare-net",
        "--unshare-pid",
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
        "--bind",
        str(tmp_path),
        str(tmp_path),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        sys.executable,
        str(wrapper),
        INNER_ARGUMENT,
        str(result_path),
    ]
    environment = {
        key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ
    } | {
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "support"),
    }
    completed = subprocess.run(
        command,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(
            "isolated pairing scope probe failed without printing secrets:\n"
            + completed.stderr[-4000:]
        )
    summary = json.loads(result_path.read_text(encoding="utf-8"))
    from opencode_parity import report_measurement

    _assert_summary(summary)
    host = summary["routes"]["host_pair_to_owned_roots"]
    bridge = host["control_to_root"]
    access = host["granted_access"]
    direct = summary["routes"]["owned_server_direct_pair"]
    held = summary["routes"]["managed_phone_parity"]["verdict"] == "held"
    report_measurement(
        request,
        "host.verified_route_and_scope",
        {
            "host_only_scope": host["verdict"] == "host-only"
            and direct["token_rejected_by_shared_service"],
            "managed_phone_parity_held": held,
            "remote_exposure_withheld": direct["owned_info_urls_loopback_only"]
            and not direct["provider_supported_external_bridge"],
        },
        positive=access["token_after_restart_status"] == 200,
        negative=held and not bridge["shared_reconstructed_answer_settles_owned_root"],
    )
    assert access["five_minutes"] and access["link_single_use"]
    report_measurement(
        request,
        "host.protected_one_time_link",
        {
            "link_once_protected": access["link_single_use"]
            and access["used_link_after_restart_status"] == 401,
            "link_expires_five_minutes": access["five_minutes"],
            "secret_not_persisted_or_logged": access["redacted"],
        },
        positive=access["token_after_restart_status"] == 200,
        negative=access["link_single_use"],
    )
    report_measurement(
        request,
        "host.managed_root_negative_scope",
        {
            "reconstructed_read_only": bridge[
                "shared_reconstructed_answer_clears_reconstructed_ask"
            ]
            and (not bridge["shared_reconstructed_answer_settles_owned_root"]),
            "owned_ask_not_settled_by_shared": bridge["answer_owned_ask_status"] == 404,
            "shared_prompt_not_bridged": bridge["pending_input_starts_shared_turn"]
            and (not bridge["pending_input_visible_in_original_pane"]),
        },
        positive=bridge["pending_input_starts_shared_turn"],
        negative=not bridge["shared_reconstructed_answer_settles_owned_root"],
    )
    report_measurement(
        request,
        "host.no_effects_unrelated_sessions",
        {
            "unrelated_unaffected": bridge["owned_pane_keeps_own_turn"],
            "per_session_isolation": host["roots_isolated"],
        },
        positive=host["owned_continuation_visible_in_original_pane"],
        negative=not bridge["pending_input_marker_in_original_pane"],
    )


def test_revocation_procedure_works_in_isolation(tmp_path: Path, request) -> None:
    """Prove the provider-specific route disablement and client revocation in isolation."""
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2")
    executable = Path(shutil.which("opencode") or "")
    version = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()
    if version != VERSION:
        pytest.skip(f"requires {VERSION}, found {version}")
    isolated = shutil.which("bwrap")
    if isolated is None:
        pytest.fail(
            "bubblewrap is required to isolate the OpenCode fixed port before revocation "
            "qualification; refusing to contact the host service"
        )
    result_path = tmp_path / "revocation.json"
    command = [
        isolated,
        "--unshare-net",
        "--unshare-pid",
        "--die-with-parent",
        "--ro-bind",
        "/",
        "/",
        "--bind",
        str(tmp_path),
        str(tmp_path),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        sys.executable,
        str(Path(__file__).resolve()),
        REVOCATION_ARGUMENT,
        str(result_path),
    ]
    environment = {
        key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ
    } | {
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "support"),
    }
    completed = subprocess.run(
        command, env=environment, capture_output=True, text=True, timeout=120, check=False
    )
    if completed.returncode != 0:
        pytest.fail(
            "isolated revocation probe failed without printing secrets:\n"
            + completed.stderr[-4000:]
        )
    summary = json.loads(result_path.read_text(encoding="utf-8"))
    assert summary["measured_version"] == VERSION
    from opencode_parity import report_measurement

    for case, facts in summary["observations"].items():
        assert all(facts.values()), (case, facts)
        report_measurement(
            request,
            case,
            facts,
            positive=summary["enable_verified_serving"],
            negative=summary["old_token_after_revocation"] == 401,
        )
    assert summary["started_from_stopped"] is True
    assert summary["link_redacted"]
    assert summary["enable_verified_serving"] is True
    assert summary["granted_token_before_restart"] == 200
    assert summary["stop_does_not_revoke"] is True
    assert summary["route_disablement_verified"] is True
    assert summary["route_absent_after_disablement"] is True
    assert summary["route_disablement_keeps_service_serving"] is True
    assert summary["revoke_clients_verified"] is True
    assert summary["new_password_differs"] is True
    assert summary["old_token_after_revocation"] == 401
    assert summary["old_password_after_revocation"] == 401
    assert summary["new_password_after_revocation"] == 200
    report_measurement(
        request,
        "host.revoke_and_route_disable",
        {
            "route_disable_distinct": summary["route_absent_after_disablement"]
            and summary["route_disablement_keeps_service_serving"],
            "client_revoke_rotates": summary["revoke_clients_verified"]
            and summary["new_password_differs"],
            "old_credential_rejected": summary["old_token_after_revocation"] == 401
            and summary["old_password_after_revocation"] == 401,
            "stop_not_revoke": summary["stop_does_not_revoke"],
        },
        positive=summary["new_password_after_revocation"] == 200,
        negative=summary["old_token_after_revocation"] == 401,
    )


def _assert_summary(summary: dict[str, Any]) -> None:
    assert summary["measured_version"] == VERSION
    assert summary["isolation"] == {
        "network_namespace": "bwrap --unshare-net --unshare-pid",
        "fixed_port_free_before_start": True,
        "private_home": True,
    }
    routes = summary["routes"]
    shared = routes["host_pair_to_shared_service"]
    assert shared["verdict"] == "supported"
    assert shared["token_scoped_to_shared_service"] is True
    assert shared["pending_ask_visible_via_token"] is True
    assert shared["pending_ask_visible_in_original_pane"] is True
    assert shared["answer_via_token_status"] == 204
    assert shared["continuation_in_original_pane"] is True
    assert shared["after_restart"]["pending_ask_visible_via_token"] is True
    assert shared["after_restart"]["pending_ask_visible_in_original_pane"] is True
    assert shared["after_restart"]["answer_via_token_status"] == 204
    assert shared["after_restart"]["continuation_in_original_pane"] is True
    host = routes["host_pair_to_owned_roots"]
    assert host["verdict"] == "host-only"
    assert host["history_shared"] is True
    assert host["sessions_listed_via_token"] == 2
    assert host["root_to_control"] == {
        "history_listed": True,
        "active_listed": True,
        "pending_ask_listed": True,
        "listed_request_id_matches_owned": False,
    }
    assert host["control_to_root"]["answer_owned_ask_status"] == 404
    assert host["control_to_root"]["shared_reconstructed_answer_status"] == 204
    assert host["control_to_root"]["shared_reconstructed_answer_settles_owned_root"] is False
    assert host["control_to_root"]["shared_reconstructed_answer_clears_reconstructed_ask"] is True
    assert host["control_to_root"]["pending_input_starts_shared_turn"] is True
    assert host["control_to_root"]["shared_ask_visible_in_owned_api"] is False
    assert host["control_to_root"]["pending_input_marker_in_original_pane"] is False
    assert host["control_to_root"]["pending_input_ask_in_original_pane"] is False
    assert host["control_to_root"]["pending_input_visible_in_original_pane"] is False
    assert host["control_to_root"]["continuation_visible_in_original_pane"] is False
    assert host["control_to_root"]["owned_pane_keeps_own_turn"] is True
    assert host["before_restart"] == host["after_restart"]
    assert host["after_restart"] == {
        "history_listed": True,
        "active_listed": True,
        "pending_ask_listed": True,
        "answer_owned_ask_status": 404,
        "owned_roots_keep_their_asks": True,
    }
    assert host["granted_access"]["token_after_restart_status"] == 200
    assert host["granted_access"]["used_link_after_restart_status"] == 401
    assert host["granted_access"]["link_single_use"] is True
    assert 390 <= host["granted_access"]["token_lifetime_days"] <= 410
    assert host["owned_continuation_visible_in_original_pane"] is True
    assert host["roots_isolated"] is True
    assert host["plugin_attribution"] == {
        "observed": True,
        "all_managed_only": True,
        "both_roots_attributed": True,
    }
    owned = routes["owned_server_direct_pair"]
    assert owned["verdict"] == "supported-local-only"
    assert owned["provider_pair_route"] == "POST /api/pair"
    assert owned["token_authenticates_owned_server"] is True
    assert owned["token_rejected_by_shared_service"] is True
    assert owned["can_answer_owned_ask"] is True
    assert owned["continuation_in_original_pane"] is True
    assert owned["owned_info_urls_loopback_only"] is True
    assert owned["provider_supported_external_bridge"] is False
    assert routes["managed_phone_parity"] == {
        "verdict": "held",
        "reason": (
            "host pairing reaches the shared service only; no provider-supported bridge "
            "to owned per-session servers"
        ),
        "requires_reviewed_architecture_change": True,
    }


# --------------------------------------------------------------------------- inner probe


class _ScopeFailure(RuntimeError):
    """A probe step could not be completed without touching an unsafe path."""


class _LocalModel(BaseHTTPRequestHandler):
    """A loopback OpenAI-compatible model that asks for a shell approval on every turn."""

    requests: list[dict[str, Any]] = []

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request.get("messages", [])
        tools = [tool["function"]["name"] for tool in request.get("tools", [])]
        users = _user_texts(messages)
        last_user = max(
            (i for i, message in enumerate(messages) if message.get("role") == "user"),
            default=-1,
        )
        tool_after_last_user = any(
            message.get("role") == "tool" for message in messages[last_user + 1 :]
        )
        asks = "shell" in tools and not tool_after_last_user
        _LocalModel.requests.append(
            {
                "markers": sorted(set(re.findall(r"MARKER_[A-Z0-9_]+", " ".join(users)))),
                "asks": asks,
                "tool_after": tool_after_last_user,
            }
        )
        marker = ""
        for text in reversed(users):
            found = re.findall(r"MARKER_[A-Z0-9_]+", text)
            if found:
                marker = found[-1]
                break
        delta: dict[str, Any] = {"role": "assistant", "content": f"verified {marker}"}
        if asks:
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "proof",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": ('{"command":"echo proof","description":"Fixture"}'),
                        },
                    }
                ],
            }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        finish = "tool_calls" if asks else "stop"
        for content, reason in ((delta, None), ({}, finish)):
            chunk = {
                "id": "chatcmpl-proof",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "proof",
                "choices": [{"index": 0, "delta": content, "finish_reason": reason}],
            }
            if reason:
                chunk["usage"] = {
                    "prompt_tokens": 80,
                    "completion_tokens": 7,
                    "total_tokens": 87,
                }
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def _user_texts(messages: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            found.append(content)
        elif isinstance(content, list):
            found.append(
                " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
            )
    return found


def _basic(password: str) -> str:
    return "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()


def _http(
    url: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    *,
    password: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> tuple[int, Any]:
    request_headers = dict(headers or {})
    if password is not None:
        request_headers["Authorization"] = _basic(password)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as answer:
            raw = answer.read().decode("utf-8", "replace")
            return answer.status, _parsed(raw)
    except urllib.error.HTTPError as error:
        return error.code, _parsed(error.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError) as error:
        return 0, str(error)


def _parsed(raw: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _rows(status: int, document: Any) -> list[dict[str, Any]]:
    if status != 200 or not isinstance(document, dict):
        return []
    rows = document.get("data")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _wait_until(condition: Callable[[], bool], *, timeout: float = 15.0, step: float = 0.2) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(step)
    return False


async def _run_scope(root: Path) -> dict[str, Any]:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    home = root / "home"
    for folder in (home, root / "proj_a", root / "proj_b", root / "proj_shared"):
        folder.mkdir(parents=True, exist_ok=True)
    tmp = root / "tmp"
    tmp.mkdir()
    base_environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("REMOTE_AGENTS_", "OPENCODE_"))
        and key.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
    }
    base_environment |= {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(tmp),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
    }
    executable = Path(shutil.which("opencode") or "")
    if not executable:
        raise _ScopeFailure("opencode is not on PATH inside the isolated namespace")
    version = subprocess.run(
        [executable, "--version"],
        cwd=root,
        env=base_environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()
    if version != VERSION:
        raise _ScopeFailure(f"measured version changed inside isolation: {version}")

    fixed_port = socket.socket()
    try:
        fixed_port.bind(("127.0.0.1", FIXED_PORT))
    except OSError as error:
        raise _ScopeFailure(
            "fixed port 49374 is occupied inside the isolated namespace; refusing to "
            "contact an existing service"
        ) from error
    finally:
        fixed_port.close()

    _LocalModel.requests.clear()
    model = ThreadingHTTPServer(("127.0.0.1", 0), _LocalModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    settings = home / ".config" / "opencode" / "opencode.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "model": "proof/proof",
                "permissions": [{"action": "shell", "resource": "*", "effect": "ask"}],
                "provider": {
                    "proof": {
                        "name": "Proof",
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {
                            "baseURL": f"http://127.0.0.1:{model.server_port}/v1",
                            "apiKey": "local",
                        },
                        "models": {
                            "proof": {
                                "name": "Proof",
                                "limit": {"context": 32000, "output": 512},
                            }
                        },
                    }
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    spool = root / "activity"
    install_agent_hooks(
        settings,
        provider="opencode",
        executable=Path(sys.executable),
        activity_directory=spool,
    )

    servers = OpenCodeServer(executable, root / "servers", base_environment)
    sessions = {"a": SessionId.new(), "b": SessionId.new()}
    put_on_roster(spool, root, {item: opencode_session_id(str(item)) for item in sessions.values()})
    sockets: dict[str, Path] = {}
    panes: dict[str, dict[str, Any]] = {}
    secrets: set[str] = set()
    result: dict[str, Any] = {}

    def cli(
        *arguments: str,
        environment: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [executable, *arguments],
            cwd=root,
            env=base_environment | (environment or {}),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def tmux(
        key: str,
        *arguments: str,
        environment: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["tmux", "-S", str(sockets[key]), *arguments],
            env=base_environment | (environment or {}),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def capture(key: str) -> str:
        return tmux(key, "capture-pane", "-p", environment=panes[key]["env"]).stdout

    def pane_ask(key: str) -> bool:
        screen = capture(key)
        return "Permission required" in screen or "Allow once" in screen

    def pane_has(key: str, text: str) -> bool:
        return text in capture(key)

    def wait_pane_ready(key: str) -> None:
        ready = _wait_until(
            lambda: (
                "Ask anything" in capture(key)
                or tmux(key, "has-session", environment=panes[key]["env"]).returncode != 0
            ),
            timeout=15,
        )
        if not ready or "Ask anything" not in capture(key):
            raise _ScopeFailure(f"pane {key} did not reach the composer")
        # The composer is drawn before the model/provider list has finished loading; a
        # keystroke sent in that window is dropped. The existing live tests use the same
        # settle before typing.
        time.sleep(2.0)

    def send_prompt(key: str, marker: str) -> None:
        env = panes[key]["env"]
        sent = tmux(key, "send-keys", "-l", f"{marker} hello", environment=env)
        entered = tmux(key, "send-keys", "Enter", environment=env)
        if sent.returncode != 0 or entered.returncode != 0:
            raise _ScopeFailure(f"could not type into pane {key}")

    async def launch_owned(key: str) -> dict[str, Any]:
        definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
        session = sessions[key]
        project = root / f"proj_{key}"
        placeholder = build_launch_profile(
            definition, executable, session, base_environment, version=version
        )
        address = await servers.ensure(session, project, placeholder.environment)
        if address is None:
            raise _ScopeFailure(f"owned server for root {key} did not start")
        launch = build_launch_profile(
            definition,
            executable,
            session,
            base_environment,
            version=version,
            server=address,
        )
        socket_path = root / f"tmux-{key}.sock"
        sockets[key] = socket_path
        panes[key] = {"env": launch.environment}
        started = subprocess.run(
            [
                "tmux",
                "-S",
                str(socket_path),
                "new-session",
                "-d",
                "-x",
                "140",
                "-y",
                "45",
                "-c",
                str(project),
                *launch.argv,
            ],
            env=launch.environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if started.returncode != 0:
            raise _ScopeFailure(f"tmux could not launch root {key}")
        wait_pane_ready(key)
        secrets.add(address.password)
        return {
            "session": session,
            "conversation": launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"],
            "url": address.base_url,
            "password": address.password,
        }

    def launch_shared_pane(conversation: str) -> dict[str, str]:
        key = "shared"
        sockets[key] = root / "tmux-shared.sock"
        environment = base_environment | {
            "OPENCODE_PASSWORD": shared_password,
            "REMOTE_AGENTS_OPENCODE_SESSION": conversation,
        }
        panes[key] = {"env": environment}
        started = subprocess.run(
            [
                "tmux",
                "-S",
                str(sockets[key]),
                "new-session",
                "-d",
                "-x",
                "140",
                "-y",
                "45",
                "-c",
                str(root / "proj_shared"),
                str(executable),
                "--server",
                shared_url,
                "--session",
                conversation,
            ],
            env=environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if started.returncode != 0:
            raise _ScopeFailure("tmux could not launch the shared-service control pane")
        wait_pane_ready(key)
        return environment

    shared_url = f"http://127.0.0.1:{FIXED_PORT}"
    shared_password = ""

    try:
        # Two managed roots, each on the per-session server this service owns.
        roots = {
            "a": await launch_owned("a"),
            "b": await launch_owned("b"),
        }
        for key in ("a", "b"):
            send_prompt(key, f"MARKER_OWN{key.upper()}0")
        for key in ("a", "b"):
            root_info = roots[key]
            appeared = _wait_until(
                lambda root_info=root_info: bool(  # type: ignore[misc]
                    _rows(
                        *_http(
                            f"{root_info['url']}/api/session/{root_info['conversation']}"
                            "/permission",
                            password=root_info["password"],
                        )
                    )
                ),
                timeout=15,
            )
            if not appeared or not _wait_until(lambda key=key: pane_ask(key), timeout=15):
                raise _ScopeFailure(f"managed root {key} did not raise its pending ask")

        # The installed plugin attributes the managed roots' events to their managed ids.
        seen_events: list[Any] = []

        def collect_plugin_events() -> list[Any]:
            seen_events.extend(drain_activity(spool))
            return seen_events

        both_attributed = _wait_until(
            lambda: (
                {
                    event.session_id
                    for event in collect_plugin_events()
                    if event.kind is ActivityKind.NEEDS_ANSWER
                }
                >= {str(sessions["a"]), str(sessions["b"])}
            ),
            timeout=10,
        )
        managed_ids = {str(sessions["a"]), str(sessions["b"])}
        plugin_all_managed = bool(seen_events) and all(
            event.session_id in managed_ids for event in seen_events
        )

        # Shared service, host pairing link and the redeemed second-client token.
        if cli("service", "start").returncode != 0:
            raise _ScopeFailure("shared service did not start inside isolation")
        config_path = home / ".config" / "opencode" / "service.json"
        if not _wait_until(lambda: config_path.exists(), timeout=15):
            raise _ScopeFailure("shared service wrote no service settings")
        service_settings = json.loads(config_path.read_text(encoding="utf-8"))
        shared_password = service_settings["password"]
        secrets.add(shared_password)
        if not _wait_until(
            lambda: _http(f"{shared_url}/api/info", password=shared_password)[0] == 200,
            timeout=15,
        ):
            raise _ScopeFailure("shared service did not answer its health read")
        pair = cli("pair")
        if pair.returncode != 0:
            raise _ScopeFailure("opencode pair refused inside isolation")
        match = re.search(r"/auth/connect/([A-Za-z0-9._-]+)", pair.stdout)
        if match is None:
            raise _ScopeFailure("opencode pair printed no connect route")
        code = match.group(1)
        secrets.add(code)
        cli_expiry = "5 minutes" in pair.stdout
        if not cli_expiry:
            raise _ScopeFailure("CLI no longer reports five minutes")
        link = re.search(r"https?://[^\s]*/auth/connect/[^\s]+", pair.stdout)
        if link is None or "127.0.0.1" not in link.group(0) or str(FIXED_PORT) not in link.group(0):
            raise _ScopeFailure("host pair link was not the expected loopback link")
        secrets.add(link.group(0))
        redeem_status, redeemed = _http(
            f"{shared_url}/auth/connect/{code}", headers={"Accept": "application/json"}
        )
        if redeem_status != 200 or not isinstance(redeemed, dict):
            raise _ScopeFailure(f"pair link redemption answered {redeem_status}")
        token = redeemed.get("token")
        if not isinstance(token, str) or not token:
            raise _ScopeFailure("pair link redemption returned no token")
        secrets.add(token)
        token_lifetime_days = round(max(0, int(token.split(".", 1)[0]) - int(time.time())) / 86400)
        reused_status, _ = _http(
            f"{shared_url}/auth/connect/{code}", headers={"Accept": "application/json"}
        )
        token_on_shared = _http(f"{shared_url}/api/session", password=token)[0]
        token_on_owned = _http(f"{roots['a']['url']}/api/session", password=token)[0]

        def shared_ask_visible(conversation: str) -> bool:
            return bool(
                _rows(
                    *_http(
                        f"{shared_url}/api/session/{conversation}/permission",
                        password=token,
                    )
                )
            )

        def shared_answer(conversation: str) -> int:
            rows = _rows(
                *_http(
                    f"{shared_url}/api/session/{conversation}/permission",
                    password=token,
                )
            )
            if not rows:
                return 0
            return _http(
                f"{shared_url}/api/session/{conversation}/permission/{rows[0]['id']}/reply",
                method="POST",
                body={"decision": "once"},
                password=token,
            )[0]

        # Shared-service-owned session: the positive control for the pairing token before
        # the restart, and the same pane again afterwards.
        shared_conversation = opencode_session_id(str(SessionId.new()))
        launch_shared_pane(shared_conversation)
        send_prompt("shared", "MARKER_SHARED0")
        shared_ask_before = _wait_until(lambda: shared_ask_visible(shared_conversation), timeout=15)
        shared_pane_ask_before = _wait_until(lambda: pane_ask("shared"), timeout=15)
        shared_reply_before = shared_answer(shared_conversation) if shared_ask_before else 0
        shared_continuation_before = _wait_until(
            lambda: pane_has("shared", "verified MARKER_SHARED0"), timeout=15
        )

        def host_control_observations() -> dict[str, Any]:
            listed: set[str] = set()
            cursor: str | None = None
            for _ in range(10):
                query = {"cursor": cursor} if cursor else None
                suffix = f"?{urllib.parse.urlencode(query)}" if query else ""
                status, document = _http(f"{shared_url}/api/session{suffix}", password=token)
                if status != 200 or not isinstance(document, dict):
                    break
                listed |= {
                    row["id"]
                    for row in document.get("data", [])
                    if isinstance(row, dict) and isinstance(row.get("id"), str)
                }
                cursor = (document.get("cursor") or {}).get("next")
                if not cursor:
                    break
            _active_status, active = _http(f"{shared_url}/api/session/active", password=token)
            shared_active = active.get("data") if isinstance(active, dict) else None
            active_roots = sorted(
                key
                for key, info in roots.items()
                if isinstance(shared_active, dict) and info["conversation"] in shared_active
            )
            asks: dict[str, int] = {}
            request_ids: dict[str, str] = {}
            shared_ids: dict[str, str] = {}
            for key, info in roots.items():
                rows = _rows(
                    *_http(
                        f"{shared_url}/api/session/{info['conversation']}/permission",
                        password=token,
                    )
                )
                asks[key] = len(rows)
                if rows and isinstance(rows[0].get("id"), str):
                    shared_ids[key] = rows[0]["id"]
                owned_rows = _rows(
                    *_http(
                        f"{info['url']}/api/session/{info['conversation']}/permission",
                        password=info["password"],
                    )
                )
                if owned_rows and isinstance(owned_rows[0].get("id"), str):
                    request_ids[key] = owned_rows[0]["id"]
            reply_status, _ = _http(
                f"{shared_url}/api/session/{roots['a']['conversation']}/permission/"
                f"{request_ids.get('a', 'missing')}/reply",
                method="POST",
                body={"decision": "once"},
                password=token,
            )
            owned_asks: dict[str, int] = {}
            for key, info in roots.items():
                owned_asks[key] = len(
                    _rows(
                        *_http(
                            f"{info['url']}/api/session/{info['conversation']}/permission",
                            password=info["password"],
                        )
                    )
                )
            return {
                "listed_roots": sorted(
                    key for key, info in roots.items() if info["conversation"] in listed
                ),
                "active_roots": active_roots,
                "shared_asks": asks,
                "shared_ids": shared_ids,
                "owned_request_ids": request_ids,
                "reply_status": reply_status,
                "owned_asks_after_reply": owned_asks,
            }

        time.sleep(1.0)
        before_restart = host_control_observations()

        # Restart the shared service; owned roots keep their servers and asks.
        restart = cli("service", "restart", timeout=40)
        if restart.returncode != 0:
            raise _ScopeFailure("shared service restart failed")
        if not _wait_until(
            lambda: _http(f"{shared_url}/api/info", password=shared_password)[0] == 200,
            timeout=15,
        ):
            raise _ScopeFailure("shared service did not answer after restart")
        time.sleep(1.0)
        after_restart = host_control_observations()
        token_after_restart_status = _http(f"{shared_url}/api/session", password=token)[0]
        used_link_after_restart_status, _ = _http(
            f"{shared_url}/auth/connect/{code}", headers={"Accept": "application/json"}
        )

        # Answering the shared service's reconstructed copy of root A's ask returns 204 but
        # settles only that copy: the owned server still holds the live ask.
        reconstructed_status = 0
        reconstructed_clears = False
        reconstructed_settles = False
        reconstructed_shared_id = after_restart["shared_ids"].get("a")
        if rebuilt_id := reconstructed_shared_id:
            reconstructed_status = _http(
                f"{shared_url}/api/session/{roots['a']['conversation']}/permission/"
                f"{rebuilt_id}/reply",
                method="POST",
                body={"decision": "once"},
                password=token,
            )[0]
            time.sleep(1.0)
            reconstructed_clears = not _rows(
                *_http(
                    f"{shared_url}/api/session/{roots['a']['conversation']}/permission",
                    password=token,
                )
            )
            reconstructed_settles = not _rows(
                *_http(
                    f"{roots['a']['url']}/api/session/{roots['a']['conversation']}/permission",
                    password=roots["a"]["password"],
                )
            )

        # A second turn on the shared-service pane after restart proves the pane follows the
        # restarted service and the same token still controls it.
        send_prompt("shared", "MARKER_SHARED1")
        shared_ask_after = _wait_until(lambda: shared_ask_visible(shared_conversation), timeout=15)
        shared_pane_ask_after = _wait_until(lambda: pane_ask("shared"), timeout=15)
        shared_reply_after = shared_answer(shared_conversation) if shared_ask_after else 0
        shared_continuation_after = _wait_until(
            lambda: pane_has("shared", "verified MARKER_SHARED1"), timeout=15
        )

        # Owned roots answer through their own servers and their panes continue; the
        # other root's ask is untouched.
        owned_continuation = False
        isolated = True
        for key in ("a", "b"):
            info = roots[key]
            rows = _rows(
                *_http(
                    f"{info['url']}/api/session/{info['conversation']}/permission",
                    password=info["password"],
                )
            )
            if not rows:
                raise _ScopeFailure(f"owned root {key} lost its ask across the restart")
            reply = _http(
                f"{info['url']}/api/session/{info['conversation']}/permission/"
                f"{rows[0]['id']}/reply",
                method="POST",
                body={"decision": "once"},
                password=info["password"],
            )[0]
            if reply not in (200, 204):
                raise _ScopeFailure(f"owned root {key} ask reply answered {reply}")
            other = "b" if key == "a" else "a"
            if key == "a":
                other_rows = _rows(
                    *_http(
                        f"{roots[other]['url']}/api/session/"
                        f"{roots[other]['conversation']}/permission",
                        password=roots[other]["password"],
                    )
                )
                isolated = isolated and len(other_rows) == 1 and pane_ask(other)
            if not _wait_until(
                lambda key=key: (
                    pane_has(key, f"verified MARKER_OWN{key.upper()}0") and not pane_ask(key)
                ),
                timeout=15,
            ):
                raise _ScopeFailure(f"owned root {key} did not continue in its pane")
            if key == "a":
                owned_continuation = True

        # Clear any reconstructed copy of root B's old ask through the shared token before
        # asking the idle conversation from the shared control.
        for _ in range(4):
            stale = _rows(
                *_http(
                    f"{shared_url}/api/session/{roots['b']['conversation']}/permission",
                    password=token,
                )
            )
            if not stale:
                break
            _http(
                f"{shared_url}/api/session/{roots['b']['conversation']}/permission/"
                f"{stale[0]['id']}/reply",
                method="POST",
                body={"decision": "once"},
                password=token,
            )
            time.sleep(0.3)

        # Shared control prompt to an idle owned conversation: the shared process starts a
        # separate engine and ask, and neither reaches the original pane.
        control_model_start = len(_LocalModel.requests)
        control_prompt_status, control_body = _http(
            f"{shared_url}/api/session/{roots['b']['conversation']}/prompt",
            method="POST",
            body={"id": "msg_scopecontrol", "text": "MARKER_CONTROLB hello"},
            password=token,
        )
        if control_prompt_status != 200:
            raise _ScopeFailure(f"shared control prompt answered {control_prompt_status}")
        control_delivery = (
            control_body.get("data", {}).get("delivery")
            if isinstance(control_body, dict) and isinstance(control_body.get("data"), dict)
            else None
        )
        shared_model_turn = _wait_until(
            lambda: any(
                "MARKER_CONTROLB" in request["markers"] and request["asks"]
                for request in _LocalModel.requests[control_model_start:]
            ),
            timeout=15,
        )
        shared_ask_visible_after_prompt = _wait_until(
            lambda: bool(
                _rows(
                    *_http(
                        f"{shared_url}/api/session/{roots['b']['conversation']}/permission",
                        password=token,
                    )
                )
            ),
            timeout=10,
        )
        shared_turn_seen = shared_model_turn and shared_ask_visible_after_prompt
        shared_ask_rows = _rows(
            *_http(
                f"{shared_url}/api/session/{roots['b']['conversation']}/permission",
                password=token,
            )
        )
        owned_b_ask_during_shared = _rows(
            *_http(
                f"{roots['b']['url']}/api/session/{roots['b']['conversation']}/permission",
                password=roots["b"]["password"],
            )
        )
        time.sleep(0.5)
        control_marker_in_pane = pane_has("b", "MARKER_CONTROLB")
        control_ask_in_pane = pane_ask("b")
        control_in_pane = control_marker_in_pane or control_ask_in_pane
        if shared_ask_rows:
            shared_reply = _http(
                f"{shared_url}/api/session/{roots['b']['conversation']}/permission/"
                f"{shared_ask_rows[0]['id']}/reply",
                method="POST",
                body={"decision": "once"},
                password=token,
            )[0]
        else:
            shared_reply = 0
        if shared_reply not in (200, 204):
            raise _ScopeFailure(f"shared control ask reply answered {shared_reply}")
        _wait_until(
            lambda: any(
                "MARKER_CONTROLB" in request["markers"]
                and request["tool_after"]
                and not request["asks"]
                for request in _LocalModel.requests[control_model_start:]
            ),
            timeout=10,
        )
        time.sleep(1.0)
        control_continuation_in_pane = pane_has("b", "verified MARKER_CONTROLB")
        owned_pane_keeps_own_turn = pane_has("b", "verified MARKER_OWNB0")

        # Direct provider pairing on the owned server itself: local to that loopback
        # listener and scoped to it, with no provider tunnel on its info URL.
        owned_pair_status, owned_pair_body = _http(
            f"{roots['a']['url']}/api/pair",
            method="POST",
            password=roots["a"]["password"],
        )
        owned_pair_code = owned_pair_body.get("code") if isinstance(owned_pair_body, dict) else None
        owned_token = None
        owned_redeem_status = 0
        if isinstance(owned_pair_code, str) and owned_pair_code:
            secrets.add(owned_pair_code)
            owned_redeem_status, owned_redeemed = _http(
                f"{roots['a']['url']}/auth/connect/{owned_pair_code}",
                headers={"Accept": "application/json"},
            )
            if isinstance(owned_redeemed, dict) and isinstance(owned_redeemed.get("token"), str):
                owned_token = owned_redeemed["token"]
                secrets.add(owned_token)
        owned_token_on_owned = (
            _http(f"{roots['a']['url']}/api/session", password=owned_token)[0] if owned_token else 0
        )
        owned_token_on_shared = (
            _http(f"{shared_url}/api/session", password=owned_token)[0] if owned_token else 0
        )
        send_prompt("a", "MARKER_OWNEDTOKEN")
        owned_token_ask = _wait_until(
            lambda: bool(
                _rows(
                    *_http(
                        f"{roots['a']['url']}/api/session/{roots['a']['conversation']}/permission",
                        password=roots["a"]["password"],
                    )
                )
            ),
            timeout=15,
        )
        owned_token_rows = _rows(
            *_http(
                f"{roots['a']['url']}/api/session/{roots['a']['conversation']}/permission",
                password=roots["a"]["password"],
            )
        )
        owned_token_reply = (
            _http(
                f"{roots['a']['url']}/api/session/{roots['a']['conversation']}/"
                f"permission/{owned_token_rows[0]['id']}/reply",
                method="POST",
                body={"decision": "once"},
                password=owned_token,
            )[0]
            if owned_token and owned_token_rows
            else 0
        )
        owned_token_continuation = _wait_until(
            lambda: pane_has("a", "verified MARKER_OWNEDTOKEN"), timeout=15
        )
        info = _http(f"{roots['a']['url']}/api/info", password=roots["a"]["password"])[1]
        urls = info.get("urls") if isinstance(info, dict) else None
        loopback_only = (
            isinstance(urls, list)
            and bool(urls)
            and all(
                isinstance(url, str)
                and (url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:"))
                for url in urls
            )
        )

        # Final plugin sweep after all shared-service activity: no foreign attribution.
        collect_plugin_events()
        plugin_all_managed = plugin_all_managed and all(
            event.session_id in managed_ids for event in seen_events
        )

        result = {
            "measured_version": version,
            "isolation": {
                "network_namespace": "bwrap --unshare-net --unshare-pid",
                "fixed_port_free_before_start": True,
                "private_home": True,
            },
            "routes": {
                "host_pair_to_shared_service": {
                    "verdict": "supported",
                    "token_scoped_to_shared_service": token_on_shared == 200
                    and token_on_owned == 401,
                    "pending_ask_visible_via_token": shared_ask_before,
                    "pending_ask_visible_in_original_pane": shared_pane_ask_before,
                    "answer_via_token_status": shared_reply_before,
                    "continuation_in_original_pane": shared_continuation_before,
                    "after_restart": {
                        "pending_ask_visible_via_token": shared_ask_after,
                        "pending_ask_visible_in_original_pane": shared_pane_ask_after,
                        "answer_via_token_status": shared_reply_after,
                        "continuation_in_original_pane": shared_continuation_after,
                    },
                },
                "host_pair_to_owned_roots": {
                    "verdict": "host-only",
                    "history_shared": before_restart["listed_roots"] == ["a", "b"],
                    "sessions_listed_via_token": len(before_restart["listed_roots"]),
                    "root_to_control": {
                        "history_listed": before_restart["listed_roots"] == ["a", "b"],
                        "active_listed": before_restart["active_roots"] == ["a", "b"],
                        "pending_ask_listed": before_restart["shared_asks"] == {"a": 1, "b": 1},
                        "listed_request_id_matches_owned": any(
                            before_restart["shared_ids"].get(key)
                            == before_restart["owned_request_ids"].get(key)
                            for key in ("a", "b")
                        ),
                    },
                    "control_to_root": {
                        "answer_owned_ask_status": before_restart["reply_status"],
                        "shared_reconstructed_answer_status": reconstructed_status,
                        "shared_reconstructed_answer_settles_owned_root": reconstructed_settles,
                        "shared_reconstructed_answer_clears_reconstructed_ask": (
                            reconstructed_clears
                        ),
                        "pending_input_starts_shared_turn": control_prompt_status == 200
                        and control_delivery == "steer"
                        and shared_turn_seen,
                        "shared_ask_visible_in_owned_api": bool(owned_b_ask_during_shared),
                        "pending_input_marker_in_original_pane": control_marker_in_pane,
                        "pending_input_ask_in_original_pane": control_ask_in_pane,
                        "pending_input_visible_in_original_pane": control_in_pane,
                        "continuation_visible_in_original_pane": control_continuation_in_pane,
                        "owned_pane_keeps_own_turn": owned_pane_keeps_own_turn,
                    },
                    "before_restart": {
                        "history_listed": before_restart["listed_roots"] == ["a", "b"],
                        "active_listed": before_restart["active_roots"] == ["a", "b"],
                        "pending_ask_listed": before_restart["shared_asks"] == {"a": 1, "b": 1},
                        "answer_owned_ask_status": before_restart["reply_status"],
                        "owned_roots_keep_their_asks": before_restart["owned_asks_after_reply"]
                        == {"a": 1, "b": 1},
                    },
                    "after_restart": {
                        "history_listed": after_restart["listed_roots"] == ["a", "b"],
                        "active_listed": after_restart["active_roots"] == ["a", "b"],
                        "pending_ask_listed": after_restart["shared_asks"] == {"a": 1, "b": 1},
                        "answer_owned_ask_status": after_restart["reply_status"],
                        "owned_roots_keep_their_asks": after_restart["owned_asks_after_reply"]
                        == {"a": 1, "b": 1},
                    },
                    "granted_access": {
                        "token_after_restart_status": token_after_restart_status,
                        "used_link_after_restart_status": used_link_after_restart_status,
                        "link_single_use": reused_status == 401,
                        "five_minutes": cli_expiry,
                        "redacted": code not in json.dumps(before_restart)
                        and code not in json.dumps(after_restart)
                        and code not in str(collect_plugin_events()),
                        "token_lifetime_days": token_lifetime_days,
                    },
                    "owned_continuation_visible_in_original_pane": owned_continuation,
                    "roots_isolated": isolated,
                    "plugin_attribution": {
                        "observed": bool(seen_events),
                        "all_managed_only": plugin_all_managed,
                        "both_roots_attributed": both_attributed,
                    },
                },
                "owned_server_direct_pair": {
                    "verdict": "supported-local-only",
                    "provider_pair_route": "POST /api/pair",
                    "owned_pair_status": owned_pair_status,
                    "owned_redeem_status": owned_redeem_status,
                    "token_authenticates_owned_server": owned_token_on_owned == 200,
                    "token_rejected_by_shared_service": owned_token_on_shared == 401,
                    "can_answer_owned_ask": owned_token_ask and owned_token_reply == 204,
                    "continuation_in_original_pane": owned_token_continuation,
                    "owned_info_urls_loopback_only": loopback_only,
                    "provider_supported_external_bridge": False,
                },
                "managed_phone_parity": {
                    "verdict": "held",
                    "reason": (
                        "host pairing reaches the shared service only; no provider-supported "
                        "bridge to owned per-session servers"
                    ),
                    "requires_reviewed_architecture_change": True,
                },
            },
        }
        # Redaction guard: none of the credentials or the link may reach the receipt.
        serialized = json.dumps(result)
        leaked = [secret for secret in secrets if secret and secret in serialized]
        if leaked:
            raise _ScopeFailure(f"redaction guard caught {len(leaked)} secrets in the summary")
        return result
    finally:
        for key, socket_path in sockets.items():
            subprocess.run(
                ["tmux", "-S", str(socket_path), "kill-server"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        try:
            cli("service", "stop", timeout=15)
        except Exception:
            pass
        for session in sessions.values():
            try:
                await servers.stop(session)
            except Exception:
                pass
        model.shutdown()
        model.server_close()


async def _run_revocation(root: Path) -> dict[str, Any]:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    home = root / "home"
    project = root / "project"
    home.mkdir(parents=True)
    project.mkdir()
    tmp = root / "tmp"
    tmp.mkdir()
    base_environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("REMOTE_AGENTS_", "OPENCODE_"))
        and key.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
    }
    base_environment |= {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(tmp),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
    }
    executable = Path(shutil.which("opencode") or "")
    if not executable:
        raise _ScopeFailure("opencode is not on PATH inside the isolated namespace")
    version = subprocess.run(
        [executable, "--version"],
        cwd=root,
        env=base_environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout.strip()
    if version != VERSION:
        raise _ScopeFailure(f"measured version changed inside isolation: {version}")
    fixed_port = socket.socket()
    try:
        fixed_port.bind(("127.0.0.1", FIXED_PORT))
    except OSError as error:
        raise _ScopeFailure(
            "fixed port 49374 is occupied inside the isolated namespace; refusing to "
            "contact an existing service"
        ) from error
    finally:
        fixed_port.close()
    settings = home / ".config" / "opencode" / "service.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    (settings.parent / "opencode.json").write_text("{}\n", encoding="utf-8")
    pairing = OpenCodePairing(executable, settings, environment=base_environment)
    shared_url = f"http://127.0.0.1:{FIXED_PORT}"
    secrets: set[str] = set()
    try:
        from remote_agents.adapters.agents.opencode.usage import (
            OpenCodeAccountLimitsReader,
            OpenCodeLimitsSource,
        )
        from remote_agents.adapters.sqlite.database import open_database
        from remote_agents.adapters.sqlite.migrations import MIGRATIONS
        from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
        from remote_agents.application.host_remote_control import (
            HostPairingService,
            PairingAction,
            SharedServiceUse,
        )
        from remote_agents.application.reconcile import SessionLocks
        from remote_agents.config import read_opencode_limits_source
        from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote
        from remote_agents.ports.host_pairing import PairingFailure, PairingState

        database = open_database(root / "session.sqlite3", migrations=MIGRATIONS)
        store = SQLiteSessionStore(database)
        service = HostPairingService(
            pairing, store, SessionLocks(), use=SharedServiceUse(store, {}, {})
        )
        proposal = await service.propose(PairingAction.START_SERVICE)
        assert proposal.allowed
        changes = database.total_changes
        cancelled = await service.confirm(proposal, idempotency_key="cancel", confirmed=False)
        no_claim = (
            changes == database.total_changes and cancelled.refusal is PairingFailure.NOT_CONFIRMED
        )
        unchanged = await pairing.reading() == proposal.reading and not settings.exists()
        settings.write_text('{"disabled":true}')
        disabled = await pairing.reading()
        disabled_held = not await pairing.enable() and disabled.state is PairingState.DISABLED
        stale = await service.confirm(proposal, idempotency_key="stale", confirmed=True)
        settings.write_text("{")
        unreadable = await pairing.reading()
        settings.unlink()
        with socket.socket() as foreign_socket:
            foreign_socket.bind(("127.0.0.1", FIXED_PORT))
            foreign_socket.listen()
            foreign = await pairing.reading()
            foreign_held = (
                not foreign.identity_verified
                and not await pairing.enable()
                and await pairing.pair(remote=False) is None
            )
        reading = await pairing.reading()
        started_from_stopped = reading.state.value == "stopped"
        start = await service.confirm(proposal, idempotency_key="start", confirmed=True)
        enabled = start.succeeded
        after_enable = await pairing.reading()
        enable_verified = (
            enabled
            and after_enable.availability.value == "serving"
            and after_enable.identity_verified
        )
        assert enable_verified
        initial = settings.read_bytes()
        settings.write_text(json.dumps(dict(json.loads(initial), remote={})))
        broken = await pairing.reading()
        settings.write_bytes(initial)
        matrix = {
            row.state for row in (reading, disabled, unreadable, foreign, broken, after_enable)
        }
        assert not (await service.propose(PairingAction.PAIR_REMOTE)).allowed
        assert await pairing.pair(remote=True, confirmed=True) is None
        declined = []
        for action in PairingAction:
            candidate = await service.propose(action)
            before = database.total_changes
            outcome = await service.confirm(
                candidate, idempotency_key=action.value, confirmed=False
            )
            declined.append(
                outcome.refusal is PairingFailure.NOT_CONFIRMED
                and database.total_changes == before
                and settings.read_bytes() == initial
            )
        # Count the real disposable service reads. Neither client touches the owner's home.
        state_path = pairing._state_record_path()
        reads = []

        class Reader(OpenCodeAccountLimitsReader):
            def _fetch(self, address, path, timeout):
                reads.append(path)
                return super()._fetch(address, path, timeout)

        saved_record = state_path.read_bytes()
        reader = Reader(state_path=state_path)

        def switch():
            return read_opencode_limits_source(root / "defaults.toml")

        off = OpenCodeLimitsSource(switch, reader, None).limits()
        zero = not reads
        empty = reader.probe()
        count = len(reads)
        if count != 2 or empty.absence is not LimitsAbsence.NO_READING:
            raise _ScopeFailure(f"unexpected local reading: {count} {empty.absence}")
        approved = await service.confirm(
            await service.propose(PairingAction.PAIR_LOCAL), idempotency_key="link", confirmed=True
        )
        link = approved.link
        if link is None:
            raise _ScopeFailure("local pair returned no link after a verified serving read")
        secrets.add(link.url)
        redeem_status, redeemed = _http(link.url, headers={"Accept": "application/json"})
        if redeem_status != 200 or not isinstance(redeemed, dict):
            raise _ScopeFailure("pair link redemption failed")
        token = redeemed.get("token")
        if not isinstance(token, str) or not token:
            raise _ScopeFailure("pair link redemption returned no token")
        secrets.add(token)
        token_before = _http(f"{shared_url}/api/session", password=token)[0]
        link_redacted = (
            link.url not in repr(link)
            and link.url not in repr(approved)
            and link.url not in "".join(database.iterdump())
            and link.url not in settings.read_text()
        )
        stopped = (
            await service.confirm(
                await service.propose(PairingAction.STOP_SERVICE),
                idempotency_key="stop",
                confirmed=True,
            )
        ).succeeded
        # Replay the previously verified record after shutdown. A real connection fails.
        stale_path = root / "stale.json"
        stale_path.write_bytes(saved_record)
        failed = Reader(state_path=stale_path).probe()
        stale_path.unlink()
        reenabled = await pairing.enable()
        token_after_stop_restart = _http(f"{shared_url}/api/session", password=token)[0]
        stop_does_not_revoke = (
            stopped and reenabled and token_before == 200 and token_after_stop_restart == 200
        )
        # Route disablement: store a provider-shaped route, let the adapter clear it and
        # verify both the settings and the serving service came back.
        document = json.loads(settings.read_text(encoding="utf-8"))
        document["remote"] = {"route": "isolated-route"}
        settings.write_text(json.dumps(document), encoding="utf-8")
        route_disable_verified = (
            await service.confirm(
                await service.propose(PairingAction.DISABLE_ROUTE),
                idempotency_key="disable-route",
                confirmed=True,
            )
        ).succeeded
        after_route = await pairing.reading()
        route_absent = "remote" not in json.loads(settings.read_text(encoding="utf-8"))
        route_keeps_serving = (
            after_route.availability.value == "serving" and after_route.identity_verified
        )
        # Client revocation: rotate the password and verify old credentials fail, new works.
        before_revoke = json.loads(settings.read_text(encoding="utf-8"))
        old_password = before_revoke.get("password")
        if not isinstance(old_password, str) or not old_password:
            raise _ScopeFailure("serving service wrote no password to rotate")
        secrets.add(old_password)
        revoked = (
            await service.confirm(
                await service.propose(PairingAction.REVOKE_CLIENTS),
                idempotency_key="revoke",
                confirmed=True,
            )
        ).succeeded
        after_revoke = await pairing.reading()
        final = json.loads(settings.read_text(encoding="utf-8"))
        new_password = final.get("password")
        if isinstance(new_password, str) and new_password:
            secrets.add(new_password)
        new_differs = isinstance(new_password, str) and new_password != old_password
        old_token_status = _http(f"{shared_url}/api/session", password=token)[0]
        old_password_status = _http(f"{shared_url}/api/session", password=old_password)[0]
        new_password_status = (
            _http(f"{shared_url}/api/session", password=new_password)[0]
            if isinstance(new_password, str)
            else 0
        )
        summary = {
            "measured_version": version,
            "started_from_stopped": started_from_stopped,
            "observations": {
                "host.state_matrix": {
                    "states_distinct": len(matrix) == 6,
                    "unreadable_not_off": unreadable.state is PairingState.UNREADABLE,
                    "foreign_listener_detected": foreign.state is PairingState.FOREIGN_LISTENER,
                    "broken_route_detected": broken.state is PairingState.BROKEN_ROUTE,
                },
                "host.disabled_and_foreign": {
                    "disabled_start_refused": disabled_held,
                    "foreign_listener_not_trusted": foreign_held,
                },
                "host.confirmed_toggles": {
                    "confirm_each_action": all(declined)
                    and enabled
                    and approved.succeeded
                    and stopped
                    and route_disable_verified
                    and revoked,
                    "cancel_no_mutation": unchanged,
                    "stale_state_rejected": stale.refusal is PairingFailure.STALE_STATE,
                },
                "host.cancellation": {
                    "cancel_no_claim": no_claim,
                    "cancel_no_mutation": unchanged and all(declined),
                },
                "limits.off_makes_no_request": {
                    "off_default": switch() == "off",
                    "zero_account_requests": zero and count == 2,
                    "row_off_in_settings": off.note is LimitsNote.OFF,
                },
                "limits.null_and_failure": {
                    "null_no_reading_sign_in": empty.absence is LimitsAbsence.NO_READING
                    and empty.note is LimitsNote.SIGN_IN,
                    "failure_unreadable": failed.absence is LimitsAbsence.UNREADABLE,
                    "no_invented_reset": not empty.windows and not failed.windows,
                },
            },
            "link_redacted": link_redacted,
            "enable_verified_serving": enable_verified,
            "granted_token_before_restart": token_before,
            "stop_does_not_revoke": stop_does_not_revoke,
            "route_disablement_verified": route_disable_verified,
            "route_absent_after_disablement": route_absent,
            "route_disablement_keeps_service_serving": route_keeps_serving,
            "revoke_clients_verified": revoked
            and after_revoke.availability.value == "serving"
            and after_revoke.identity_verified,
            "new_password_differs": new_differs,
            "old_token_after_revocation": old_token_status,
            "old_password_after_revocation": old_password_status,
            "new_password_after_revocation": new_password_status,
        }
        serialized = json.dumps(summary)
        leaked = [secret for secret in secrets if secret and secret in serialized]
        if leaked:
            raise _ScopeFailure(f"redaction guard caught {len(leaked)} secrets in the summary")
        database.close()
        return summary
    finally:
        try:
            await pairing.disable()
        except Exception:
            pass


def _inner(result_path: Path) -> int:
    try:
        summary = asyncio.run(_run_scope(result_path.parent / "scope"))
    except Exception as error:  # noqa: BLE001 - top-level probe reports failure, no secrets
        print(f"pairing scope probe failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    result_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    return 0


def _inner_revocation(result_path: Path) -> int:
    try:
        summary = asyncio.run(_run_revocation(result_path.parent / "revocation"))
    except Exception as error:  # noqa: BLE001 - top-level probe reports failure, no secrets
        print(f"revocation probe failed: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    result_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == INNER_ARGUMENT:
        raise SystemExit(_inner(Path(sys.argv[2])))
    if len(sys.argv) == 3 and sys.argv[1] == REVOCATION_ARGUMENT:
        raise SystemExit(_inner_revocation(Path(sys.argv[2])))
    raise SystemExit("this module is run by pytest, not directly")
