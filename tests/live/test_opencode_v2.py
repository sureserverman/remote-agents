"""Drive installed OpenCode 2 through a tool approval and a completed turn on loopback."""

import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from opencode_roster import put_on_roster

from remote_agents.adapters.agents.opencode import descriptor
from remote_agents.adapters.agents.opencode.sessions import (
    OpenCodeCliRunner,
    OpenCodeSessionCatalogue,
)
from remote_agents.adapters.agents.opencode.usage import OpenCodeUsageReader
from remote_agents.adapters.agents.registry import install_agent_hooks, remove_agent_hooks
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.adapters.tmux.profiles import build_launch_profile, build_resume_profile
from remote_agents.adapters.tmux.screen_check import TmuxScreenChecker
from remote_agents.application.activity import drain_activity
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_activity import ActivityKind, AskClass, ask_class
from remote_agents.ports.agent_usage import UsageQuery
from remote_agents.ports.screen_check import ScreenCheckOutcome

pytestmark = pytest.mark.live_acceptance


class LocalModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        # Title requests have no tools. On the actual turn request a shell call once,
        # then answer the rejection. The CLI itself evaluates the permission rule.
        tools = [tool["function"]["name"] for tool in request.get("tools", [])]
        ask = "shell" in tools and not any(m["role"] == "tool" for m in request["messages"])
        delta = {"role": "assistant", "content": "verified"}
        if ask:
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "proof",
                        "type": "function",
                        "function": {
                            "name": "shell",
                            "arguments": '{"command":"echo proof","description":"Fixture"}',
                        },
                    }
                ],
            }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for content, reason in [(delta, None), ({}, "tool_calls" if ask else "stop")]:
            chunk = {
                "id": "chatcmpl-proof",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "proof",
                "choices": [{"index": 0, "delta": content, "finish_reason": reason}],
            }
            if reason:
                chunk["usage"] = {"prompt_tokens": 80, "completion_tokens": 7, "total_tokens": 87}
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.mark.asyncio
async def test_managed_v2_approval_completion_catalogue_resume_and_usage(tmp_path, monkeypatch):
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires live acceptance and installed OpenCode 2")
    exe = Path(shutil.which("opencode"))
    project = tmp_path / "project"
    project.mkdir()
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}

    def cli(argv, environment):
        return subprocess.run(
            argv,
            cwd=project,
            env=environment,
            capture_output=True,
            text=True,
            timeout=45,
            check=True,
        ).stdout

    version = cli([exe, "--version"], env).strip()
    if not version.startswith("opencode v2."):
        pytest.skip(f"requires OpenCode 2, found {version}")
    # Even distinct homes default to the same system-wide TCP port for the daemon.
    # Keep catalogue commands private too, so a running owner service cannot interfere.
    cli([exe, "service", "set", "disabled", "true"], env)
    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings = tmp_path / ".config/opencode/opencode.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps(
            {
                "permissions": [{"action": "shell", "resource": "*", "effect": "ask"}],
                "provider": {
                    "proof": {
                        "name": "Proof",
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {
                            "baseURL": f"http://127.0.0.1:{server.server_port}/v1",
                            "apiKey": "local",
                        },
                        "models": {
                            "proof": {"name": "Proof", "limit": {"context": 32000, "output": 512}}
                        },
                    }
                },
            },
            indent=2,
        )
        + "\n"
    )
    before = settings.read_bytes()
    spool = tmp_path / "activity"
    install_agent_hooks(
        settings, provider="opencode", executable=Path(sys.executable), activity_directory=spool
    )
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    managed = SessionId.new()
    launch = build_launch_profile(definition, exe, managed, env, version=version)
    source = launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"]
    put_on_roster(spool, project, {managed: source})
    try:
        cli([exe, "run", *launch.argv[1:], "--model", "proof/proof", "hello"], launch.environment)
        events = drain_activity(spool)
        assert [event.kind for event in events].count(ActivityKind.COMPLETED) == 1
        assert any(
            event.kind is ActivityKind.NEEDS_ANSWER and ask_class(event.ask) is AskClass.SHELL
            for event in events
        )
        # Every record belongs to the managed session, the ask carries exactly the command it
        # is about, and the completion carries no words of its own -- independently, so a
        # widening in one place cannot be hidden by a narrow assertion in another.
        assert all(event.session_id == str(managed) for event in events)
        completed = [event for event in events if event.kind is ActivityKind.COMPLETED]
        asked = [event for event in events if event.kind is ActivityKind.NEEDS_ANSWER]
        assert len(completed) == 1, [event.event for event in events]
        assert completed[0].detail == "verified", (
            "the completion carries the exact final text the local model answered"
        )
        assert len(asked) == 1, [event.event for event in events]
        assert asked[0].detail == "echo proof", asked[0].detail
        # The record reaches the drain with exactly the fields this project keeps, so a field
        # added upstream (a command pattern, a request id) fails here rather than in a renderer.
        from dataclasses import fields

        assert {field.name for field in fields(asked[0])} == {
            "session_id",
            "kind",
            "detail",
            "observed_at",
            "confidence",
            "ask",
            "limit",
            "paused",
        }
        assert FileConversationMarks(spool).latest(str(managed)) == source
        # Keep both the catalogue's service and its executable probe in the disposable home.
        with monkeypatch.context() as patch:
            for name in list(os.environ):
                if name not in env:
                    patch.delenv(name)
            for key, value in env.items():
                patch.setenv(key, value)
            catalogue = OpenCodeSessionCatalogue({ProjectId("proof"): project}, OpenCodeCliRunner())
            page = await catalogue.list_conversations(
                profile_id=definition.profile_id, project_id=None, page=1, page_size=5
            )
            (row,) = page.conversations
            resolved = await catalogue.resolve_conversation(row.reference)
            assert resolved.provider_conversation_id.value == source
            usage = OpenCodeUsageReader().read(
                UsageQuery(
                    definition.profile_id, project, datetime.now(UTC), session_id=str(managed)
                )
            )
            assert usage.context.used_tokens == 87
        resumed = build_resume_profile(
            definition, exe, managed, resolved.provider_conversation_id, env, version=version
        )
        assert resumed.argv == launch.argv
        cli([exe, "run", *resumed.argv[1:], "--model", "proof/proof", "again"], resumed.environment)
        assert any(e.kind is ActivityKind.COMPLETED for e in drain_activity(spool))
        # An unmanaged private server must ignore the installed plugin.
        cli([exe, "run", "--standalone", "--model", "proof/proof", "unmanaged"], env)
        assert not drain_activity(spool)
        if sys.platform.startswith("linux"):
            result = TmuxScreenChecker(tmp_path / "screens").check(descriptor(), exe, version)
            assert result.outcome is ScreenCheckOutcome.PASS, result
    finally:
        server.shutdown()
        server.server_close()
        remove_agent_hooks(settings, provider="opencode")
    assert settings.read_bytes() == before
