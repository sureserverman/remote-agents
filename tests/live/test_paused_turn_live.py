"""Live: a turn that leaves its own work running is told as a pause, and as finished once, later.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Claude and the installed OpenCode,
each in a throwaway home with this project's own hooks or plugin and a stand-in model on 127.0.0.1:
no login, no provider and no quota. What they report goes through the service's own two loops into
a real store. Claude's pane is on `scripts/dev/drill_tmux.sh`'s server; OpenCode's shared service
runs in `opencode_shared.run_isolated`'s private network.

This file is also both drills: each sandbox runs it as a script.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.live_acceptance

_ROOT = Path(__file__).resolve().parents[2]
_SUPPORT = _ROOT / "tests" / "support"

#: What the work of each case is while it runs, as the pause has to count it.
_CASES = {
    "shell": {"shells": 1, "helpers": 0, "other": 0},
    "helper": {"shells": 0, "helpers": 1, "other": 0},
    # The second shell ends while the turn that the first one woke still runs. That turn's end
    # lists nothing, and is no finish: the second one's wake follows it.
    "overlap": {"shells": 2, "helpers": 0, "other": 0},
}
_OVERLAP_SECONDS = (15, 18)
_OVERLAP_ANSWER_SECONDS = 5
_WORKS_SECONDS = 40
"""How long the work outlives the turn that started it."""
_SETTLES_SECONDS = 8.0
"""How long a second "finished" is waited for after the first."""


def _checked(facts: dict[str, Any], case: str) -> None:
    print(json.dumps(facts, indent=1))
    kinds = [row["kind"] for row in facts["rows"]]
    assert kinds == ["paused", "completed"], facts
    paused, finished = facts["rows"]
    assert paused["background"] == _CASES[case]
    assert facts["told"] == kinds, "what is told is what is stored"
    assert paused["at"] < facts["work_ended"] <= finished["at"], facts


# ---------------------------------------------------------------------------------- the outside


@pytest.mark.parametrize("case", sorted(_CASES))
def test_a_claude_turn_pauses_on_its_work_and_finishes_once(case: str, tmp_path: Path) -> None:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    for needed in ("claude", "tmux"):
        if shutil.which(needed) is None:
            pytest.fail(f"BLOCKED: executable_missing: {needed}", pytrace=False)
    home, result = tmp_path / "home", tmp_path / "facts.json"
    home.mkdir()
    sockets = Path(tempfile.mkdtemp(prefix="ra-tmux-", dir="/tmp"))
    (sockets / f"tmux-{os.getuid()}").mkdir(mode=0o700)
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("REMOTE_AGENTS_", "TMUX", "ANTHROPIC_", "CLAUDE"))
    } | {"HOME": str(home), "TMUX_TMPDIR": str(sockets), "PYTHONPATH": str(_SUPPORT)}
    drill = [str(_ROOT / "scripts/dev/drill_tmux.sh"), "paused-turn", sys.executable, __file__]
    try:
        done = subprocess.run(
            [*drill, f"claude-{case}", str(result)],
            env=environment,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    _checked(json.loads(result.read_text(encoding="utf-8")), case)


@pytest.mark.parametrize("case", [*sorted(_CASES), "helpers_shell", "quiet_cancel"])
def test_an_opencode_turn_pauses_on_its_work_and_finishes_once(case: str, tmp_path: Path) -> None:
    """Two cases more, for what no later turn of the session's own says by itself: a helper that
    leaves a shell of its own running, and work that is cancelled without a word."""
    from opencode_shared import run_isolated

    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip("BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled")
    if shutil.which("opencode") is None:
        pytest.fail("BLOCKED: executable_missing: opencode", pytrace=False)
    facts = run_isolated(Path(__file__).resolve(), f"opencode-{case}", tmp_path, timeout=300)
    if case != "helpers_shell":
        _checked(facts, "shell" if case == "quiet_cancel" else case)
        return
    # The session wakes when its helper reports and again when the helper's shell ends.
    print(json.dumps(facts, indent=1))
    kinds = [row["kind"] for row in facts["rows"]]
    assert kinds[0] == "paused" and kinds[-1] == "completed", facts
    assert kinds.count("completed") == 1, facts
    assert facts["work_ended"] <= facts["rows"][-1]["at"], facts


# ----------------------------------------------------------------------------- the service's half


async def _served(
    activity: Path, database: Path, session_id: str, work: Callable[[], Awaitable[None]]
) -> dict[str, Any]:
    """What `work` made the service store and tell, by the loops `serve` runs."""
    from owner_channels import channels_over

    from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition import service

    told: list[str] = []

    class Notifier:
        async def deliver(self, activities: Any) -> None:
            told.extend(each.kind.value for each in activities if each.session_id == session_id)

    connection = open_database(database)
    store = SQLiteActivityStore(connection)
    composition = service.ServiceComposition(
        channels_over(SimpleNamespace(notifier=Notifier())),
        None,
        None,
        activity_directory=activity,
        activity_store=store,
        turn_markers=FileTurnMarkers(activity),
    )
    loops = [
        asyncio.create_task(service._watch_activity_periodically(composition, 0.5)),
        asyncio.create_task(service._check_waiting_turns_periodically(composition, 0.5)),
    ]
    try:
        await work()
        deadline = time.monotonic() + _WORKS_SECONDS + 60
        while "completed" not in told and time.monotonic() < deadline:
            await asyncio.sleep(0.2)
        await asyncio.sleep(_SETTLES_SECONDS)
        rows = [
            {
                "kind": row.kind.value,
                "at": row.observed_at.timestamp(),
                "background": None if row.background is None else row.background.counts(),
            }
            for row in reversed(await store.recent(limit=50))
            if row.session_id == session_id
        ]
    finally:
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        connection.close()
    return {"rows": rows, "told": told}


def _ended(mark: Path) -> float:
    """When the work wrote its mark, its last act."""
    assert mark.exists(), "the background work never ended"
    return mark.stat().st_mtime


# --------------------------------------------------------------------------------- Claude's half


def _claude_model(mark: Path) -> ThreadingHTTPServer:
    from test_claude_helper_ask import _Handler

    class Model(_Handler):
        def _decide(self, doc: dict) -> dict:
            messages = doc.get("messages", [])
            texts = "\n".join(self._texts(doc))
            # The prompt need not be the last message: Claude sends its own reminders after it.
            answered = [i for i, each in enumerate(messages) if each.get("role") == "assistant"]
            since = messages[answered[-1] + 1 if answered else 0 :]
            newest = "\n".join(self._texts({"messages": since}))
            used = any(self._results({"messages": [each]}) for each in since)
            if not doc.get("tools"):
                return {"kind": "text", "text": "A title"}
            if "HELPER_TASK" in texts and "BEGIN_" not in texts:
                time.sleep(_WORKS_SECONDS)
                mark.touch()
                return {"kind": "text", "text": "HELPER_DONE"}
            if "<task-notification>" in newest and "BEGIN_overlap" in texts:
                time.sleep(_OVERLAP_ANSWER_SECONDS)
            if "<task-notification>" in newest or used:
                return {"kind": "text", "text": "TURN_DONE"}
            if "BEGIN_overlap" in newest:
                return {
                    "kind": "tool",
                    "blocks": [
                        {
                            "id": f"toolu_{time.time_ns()}_{seconds}",
                            "name": "Bash",
                            "input": {
                                "command": f"sleep {seconds}; touch {mark}",
                                "description": "Wait",
                                "run_in_background": True,
                            },
                        }
                        for seconds in _OVERLAP_SECONDS
                    ],
                }
            if "BEGIN_shell" in newest:
                call = {
                    "name": "Bash",
                    "input": {
                        "command": f"sleep {_WORKS_SECONDS}; touch {mark}",
                        "description": "Wait",
                        "run_in_background": True,
                    },
                }
            elif "BEGIN_helper" in newest:
                call = {
                    "name": "Agent",
                    "input": {
                        "description": "Wait",
                        "subagent_type": "general-purpose",
                        "prompt": "HELPER_TASK: wait",
                        "run_in_background": True,
                    },
                }
            else:
                return {"kind": "text", "text": "OK"}
            return {"kind": "tool", "blocks": [{"id": f"toolu_{time.time_ns()}", **call}]}

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def _claude(case: str) -> dict[str, Any]:
    from test_claude_helper_ask import _open_pane, _prompt

    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.domain.models import SessionId

    home = Path(os.environ["HOME"])
    workspace, activity, settings = home / "ws", home / "activity", home / ".claude/settings.json"
    workspace.mkdir()
    activity.mkdir(mode=0o700)
    settings.parent.mkdir(mode=0o700)
    install_agent_hooks(
        settings, executable=Path(sys.executable), activity_directory=activity, provider="claude"
    )
    written = json.loads(settings.read_text(encoding="utf-8"))
    settings.write_text(json.dumps(written | {"permissions": {"allow": ["Bash", "Agent"]}}))
    trusted = {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}
    (home / ".claude.json").write_text(
        json.dumps(
            {
                "hasCompletedOnboarding": True,
                "hasSeenAutoModeOutsideReadPrompt": True,
                "theme": "dark",
                "projects": {str(workspace): trusted},
            }
        )
    )
    mark, session = home / "work-ended", SessionId.new()
    model = _claude_model(mark)
    pane = await asyncio.to_thread(_open_pane, home, workspace, model.server_port, session)

    async def work() -> None:
        await asyncio.to_thread(_prompt, pane, f"BEGIN_{case}")

    try:
        facts = await _served(activity, home / "state.sqlite3", str(session), work)
        return facts | {"work_ended": _ended(mark)}
    finally:
        model.shutdown()


# ------------------------------------------------------------------------------- OpenCode's half


def _opencode_model(mark: Path) -> type:
    from opencode_shared import _Model

    def shell(command: str) -> tuple[str, dict[str, Any]]:
        return "shell", {"command": command, "description": "Wait", "background": True}

    def helper(prompt: str) -> tuple[str, dict[str, Any]]:
        return "subagent", {"description": "Wait", "prompt": prompt, "agent": "general"}

    wait = f"sleep {_WORKS_SECONDS}; touch {mark}"
    #: The one tool each prompt gets, before the answer that ends its turn.
    calls = {
        "PLAN_overlap": shell(f"sleep {_OVERLAP_SECONDS[0]}; touch {mark}"),
        "PLAN_shell": shell(wait),
        "PLAN_quiet_cancel": shell("sleep 600"),
        "PLAN_helper": helper("HELPER_waits"),
        "PLAN_helpers_shell": helper("HELPER_leaves"),
        "HELPER_waits": ("shell", {"command": wait, "description": "Wait", "timeout": 120_000}),
        "HELPER_leaves": shell(wait),
    }

    class Model(_Model):
        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = request.get("messages", [])
            prompts = [i for i, each in enumerate(messages) if each.get("role") == "user"]
            asked = json.dumps(messages[prompts[-1]].get("content")) if prompts else ""
            plan = re.search(r"(?:PLAN|HELPER)_[a-z_]+", asked)
            used = any(each.get("role") == "tool" for each in messages[prompts[-1] :])
            overlaps = "PLAN_overlap" in json.dumps(messages)
            if overlaps and not plan and request.get("tools"):
                time.sleep(_OVERLAP_ANSWER_SECONDS)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if plan and request.get("tools") and not used:
                wanted = [calls[plan[0]]]
                if overlaps:
                    wanted.append(shell(f"sleep {_OVERLAP_SECONDS[1]}; touch {mark}"))
                made = [
                    {
                        "index": index,
                        "id": f"call_{time.time_ns()}_{index}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                    for index, (name, arguments) in enumerate(wanted)
                ]
                self._chunk({"role": "assistant", "tool_calls": made}, None)
                self._chunk({}, "tool_calls")
            else:
                self._chunk({"role": "assistant", "content": "done"}, None)
                self._chunk({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")

    return Model


async def _opencode(case: str, root: Path) -> dict[str, Any]:
    from opencode_roster import put_on_roster
    from opencode_shared import LabFailure, SharedServiceLab, http, wait_until

    from remote_agents.adapters.agents.registry import install_agent_hooks
    from remote_agents.domain.models import SessionId

    mark, activity = root / "work-ended", root / "activity"
    activity.mkdir(mode=0o700)
    with SharedServiceLab(root / "lab") as lab:
        lab._model.RequestHandlerClass = _opencode_model(mark)
        configuration = lab.settings_path.parent / "opencode.json"
        everything = {"action": "*", "resource": "*", "effect": "allow"}
        written = json.loads(configuration.read_text(encoding="utf-8"))
        configuration.write_text(json.dumps(written | {"permissions": [everything]}))
        install_agent_hooks(
            configuration,
            provider="opencode",
            executable=Path(sys.executable),
            activity_directory=activity,
        )
        lab.cli("service", "start")
        running = wait_until(lab.service, timeout=30)
        if not running:
            raise LabFailure("the shared service did not start")

        def call(path: str, method: str = "GET", body: dict[str, Any] | None = None) -> Any:
            status, answer = http(path, method, body, password=running["password"])
            if status not in (200, 204):
                raise LabFailure(f"{method} {path.partition('?')[0]} answered {status}")
            return answer

        wait_until(lambda: http("/api/info", password=running["password"])[0] == 200, timeout=30)
        made = call("/api/session", "POST", {"location": {"directory": str(lab.project)}})
        conversation, session = made["data"]["id"], SessionId.new()
        put_on_roster(activity, lab.project, {session: conversation})

        async def work() -> None:
            prompt = {"text": f"PLAN_{case} go"}
            await asyncio.to_thread(call, f"/api/session/{conversation}/prompt", "POST", prompt)
            if case != "quiet_cancel":
                return
            jobs: list[dict[str, Any]] = []
            for _ in range(100):
                await asyncio.sleep(0.1)
                listed = await asyncio.to_thread(
                    call, f"/api/experimental/job?sessionID={conversation}"
                )
                jobs = listed["data"]
                if jobs:
                    break
            await asyncio.sleep(5)
            (job,) = jobs
            mark.touch()
            cancel = f"/api/experimental/job/{job['id']}/cancel?quiet=true"
            await asyncio.to_thread(call, cancel, "POST", {})

        facts = await _served(activity, root / "state.sqlite3", str(session), work)
    return facts | {"work_ended": _ended(mark)}


def _main(scenario: str, receipt: str) -> None:
    agent, _, case = scenario.partition("-")
    result = Path(receipt)
    drill = _claude(case) if agent == "claude" else _opencode(case, result.parent)
    result.write_text(json.dumps(asyncio.run(asyncio.wait_for(drill, 280))), encoding="utf-8")


if __name__ == "__main__":
    _main(*sys.argv[1:])
