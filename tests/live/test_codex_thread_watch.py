"""Live: the end of a real Codex turn, and each wait of it, reach the feed once.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Codex on its shared daemon in a private
home, with a stand-in model: no login, no quota. The rig is `test_codex_message_route.py`'s, and
the passes are the service's own two loops: the one that listens and the one that tells. The owner
answers in the pane, by key, as if nobody listened.

Told by the daemon with no hooks installed, by both with them, and by the hooks and the title when
the daemon cannot be reached.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT), str(_ROOT / "tests" / "support"), str(_ROOT / "tests" / "live")]

from test_codex_message_route import _Model, _served, _until, run_drill  # noqa: E402
from test_codex_questions import _QUESTIONS, _TOOLS_ON, _Asks, _call  # noqa: E402

_LOOKS_SECONDS = 2.0
#: Long enough for three more looks at the spool and the title after a notice.
_SETTLES_SECONDS = 7.0


@pytest.fixture(scope="module", params=["none", "installed"])
def facts(request, tmp_path_factory) -> dict[str, Any]:
    folder = tmp_path_factory.mktemp(f"watch-{request.param}")
    return run_drill(Path(__file__), folder, request.param) | {"hooks": request.param}


def test_each_turn_and_wait_is_told_once(facts: dict[str, Any]) -> None:
    said = "ANSWER {}" if facts["hooks"] == "installed" else None

    def finished(mark: str) -> list[object]:
        return ["completed", said and said.format(mark), None]

    assert facts["a turn"]["told"] == [finished("MARK_TURN")]
    command = facts["a command"]
    asked = "$ touch .git/asked" if facts["hooks"] == "installed" else None
    ((kind, words, ask),) = command["told_waiting"]
    assert (kind, ask) == ("needs_answer", "Bash" if asked else "shell")
    assert (words is None) if asked is None else (asked in words)
    assert command["told_after"] == [finished("MARK_COMMAND")]
    question = facts["a question"]
    assert question["told_waiting"] == [["needs_answer", None, "question"]]
    assert question["told_after"] == [finished("MARK_QUESTION")]


def test_the_pane_asks_and_is_answered_as_it_is_alone(facts: dict[str, Any]) -> None:
    command, question = facts["a command"], facts["a question"]

    assert command["the_pane_asked"] and command["the_command_ran"] and command["went_on"]
    assert question["the_pane_asked"] and question["went_on"]
    assert "Red" in question["the_model_got"]


def test_doctor_asks_the_daemon_and_starts_nothing(facts: dict[str, Any]) -> None:
    assert facts["the_daemon_tells_a_listener"] is True
    assert facts["it_says_so_of_a_method_it_lacks"] is False
    assert facts["asking_ran_a_turn"] is False


def test_with_the_daemon_out_of_reach_the_hooks_and_the_title_tell(facts: dict[str, Any]) -> None:
    alone = facts["out_of_reach"]
    if facts["hooks"] == "installed":
        assert alone["a turn"] == [["completed", "ANSWER MARK_ALONE", None]]
    else:
        assert alone["a turn"] == [], "nothing else could tell of it"
    assert alone["a question"] == [["needs_answer", None, None]], "the title, which names no kind"


# --- run by the drill ------------------------------------------------------------------------


class _NoDaemon:
    """Runs `codex app-server daemon version` where no daemon runs."""

    async def run(self, _argv: object, *, timeout: float) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stdout="", stderr="")


async def _drill(model: _Model, hooks: bool) -> dict[str, Any]:
    from test_codex_present_conversation import _capture, _tmux

    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.agents.codex.thread_watch import RESUME
    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import profiles_watched_by_title, thread_watches
    from remote_agents.adapters.agents.turn_markers import FileFinishedTurns
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.application.activity import CodexApprovalWatcher
    from remote_agents.application.codex_watch import CodexWatchPass
    from remote_agents.composition import service as composed
    from remote_agents.composition.backend import build_routed_conversation
    from remote_agents.ports.thread_watch import ThreadWatchContext

    facts: dict[str, Any] = {}
    async with _served(model, _TOOLS_ON, hooks=hooks) as service:
        session, pane = service.session, service.pane
        feed = SQLiteActivityStore(service.connection)
        conversation = build_routed_conversation(
            service.store, service.activity, service.connection
        )
        watches = thread_watches(ThreadWatchContext(conversation))
        (watch,) = watches.values()
        watch._daemon = service.daemon  # the private one, in place of this host's
        wake = asyncio.Event()

        async def deliver(_activities: object) -> None:
            pass

        composition = composed.ServiceComposition(
            SimpleNamespace(deliver=deliver),
            service.terminal,
            SimpleNamespace(),
            CodexApprovalWatcher(
                service.store,
                service.terminal.pane_title,
                watched_profiles=profiles_watched_by_title(),
            ),
            service.activity,
            feed,
            activity_wake=wake,
            codex_watch=CodexWatchPass(
                service.store,
                watches,
                FileFinishedTurns(service.activity).first,
                wake.set,
                FileCurrentSteps(service.activity),
            ),
        )
        read = 0

        async def told() -> list[list[str | None]]:
            """What reached the feed since the last time, once nothing more could follow."""
            nonlocal read
            await asyncio.sleep(_SETTLES_SECONDS)
            rows = list(reversed(await feed.recent(limit=200)))
            new, read = rows[read:], len(rows)
            return [[each.kind.value, each.detail, each.ask] for each in new]

        async def shows(words: str) -> bool:
            return words in _capture(pane)

        async def answered(mark: str) -> bool:
            with contextlib.suppress(AssertionError):
                await _until(f"{mark} is answered", lambda: shows(f"ANSWER {mark}"))
            return await shows(f"ANSWER {mark}")

        async def ask(mark: str, call: dict[str, Any], drawn: str) -> bool:
            _Asks.calls[mark] = call
            await service.relay.submit(session, f"{mark} hello")
            with contextlib.suppress(AssertionError):
                await _until(f"{mark} is asked", lambda: shows(drawn))
            return await shows(drawn)

        async def keys(*names: str) -> None:
            for name in names:
                _tmux("send-keys", "-t", pane, name)
                await asyncio.sleep(0.5)

        listening = asyncio.create_task(composed._listen_to_threads_periodically(composition, 1.0))
        telling = asyncio.create_task(
            composed._watch_activity_periodically(composition, _LOOKS_SECONDS)
        )
        try:
            await told()  # it listens, and the title was seen clear
            await service.relay.submit(session, "MARK_TURN hello")
            await answered("MARK_TURN")
            facts["a turn"] = {"told": await told()}

            touch = _call(
                "exec_command",
                cmd="touch .git/asked",
                sandbox_permissions="require_escalated",
                justification="Need it",
            )
            asked = await ask("MARK_COMMAND", touch, "Would you like to run")
            waiting = await told()
            await keys("y")
            went_on = await answered("MARK_COMMAND")
            facts["a command"] = {
                "the_pane_asked": asked,
                "told_waiting": waiting,
                "went_on": went_on,
                "the_command_ran": (service.workspace / ".git" / "asked").exists(),
                "told_after": await told(),
            }

            form = _call("request_user_input", "message_user", questions=_QUESTIONS)
            asked = await ask("MARK_QUESTION", form, "Which colour?")
            waiting = await told()
            await keys("1", "1", "Enter")
            went_on = await answered("MARK_QUESTION")
            facts["a question"] = {
                "the_pane_asked": asked,
                "told_waiting": waiting,
                "went_on": went_on,
                "the_model_got": _Asks.results.get("MARK_QUESTION", ""),
                "told_after": await told(),
            }

            before = len(model.asked)
            facts["the_daemon_tells_a_listener"] = await service.daemon.offers(RESUME)
            facts["it_says_so_of_a_method_it_lacks"] = await service.daemon.offers("thread/nosuch")
            await asyncio.sleep(1)
            facts["asking_ran_a_turn"] = len(model.asked) != before

            # Out of this service's reach, and still there for the pane.
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)
            watch._daemon = CodexThreadPermissions(_NoDaemon(), timeout=4.0)
            listening = asyncio.create_task(
                composed._listen_to_threads_periodically(composition, 1.0)
            )
            await service.relay.submit(session, "MARK_ALONE hello")
            await answered("MARK_ALONE")
            facts["out_of_reach"] = {"a turn": await told()}
            await ask("MARK_LAST", form, "Which colour?")
            facts["out_of_reach"]["a question"] = await told()
        finally:
            for task in (listening, telling):
                task.cancel()
            await asyncio.gather(listening, telling, return_exceptions=True)
    return facts


def _main(hooks: str, receipt: str) -> None:
    model = _Model()
    model.RequestHandlerClass = _Asks
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        facts = asyncio.run(asyncio.wait_for(_drill(model, hooks == "installed"), 270))
    finally:
        model.shutdown()
        model.server_close()
    Path(receipt).write_text(json.dumps(facts), encoding="utf-8")


if __name__ == "__main__":
    _main(*sys.argv[1:])
