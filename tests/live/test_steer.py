"""Live: a message the owner sends to a working agent reaches its model once, inside that turn.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed OpenCode, Codex and Pi, each in the
throwaway home of its own message-route drill, against a stand-in model that holds a turn open.
The relay, its queue and the chooser are the composed ones. Nothing here reaches a provider.

Two cases for each agent: a message sent in the middle of a turn, and several sent around the end
of one, where the turn may be over before the message is. Each must arrive once, in the old turn
or as a new one.

This file is also the drill itself, for the two agents that run in a sandbox: `opencode` or
`codex`, then the file that receives the facts.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.live_acceptance

AROUND_THE_END = (0.0, 0.1, 0.2, 0.3, 0.45, 0.6, 0.8, 1.1)
"""Seconds between the start of a short turn, or its last answer, and the message after it."""

STEERED = {
    "outcome": "steered",
    "held": False,
    "sent_by_a_finished_event": None,
    "times": 1,
    "ends": 1,
    "pastes": 0,
}


def _once_each(facts: dict[str, Any]) -> None:
    print(json.dumps(facts, indent=1))
    assert facts["inside_the_turn"] == STEERED
    around = facts["around_the_end"]
    assert len(around) == len(AROUND_THE_END)
    assert [each["times"] for each in around] == [1] * len(around), around
    assert {each["outcome"] for each in around} <= {"steered", "sent", "queued"}, around
    assert facts["the_queue_afterwards"] == {"pending": False, "retried_again": None}
    assert facts["pastes"] == 0


@pytest.mark.parametrize("kind", ["shared", "private"])
def test_opencode_reads_it_once_inside_the_turn(kind: str, tmp_path: Path) -> None:
    from opencode_shared import run_isolated

    from .test_opencode_message_route import unavailable

    if reason := unavailable():
        pytest.skip(reason)
    _once_each(run_isolated(Path(__file__).resolve(), kind, tmp_path, timeout=200))


def test_codex_reads_it_once_inside_the_turn(tmp_path: Path) -> None:
    from .test_codex_message_route import run_drill

    _once_each(run_drill(Path(__file__).resolve(), tmp_path, "codex"))


async def test_pi_reads_it_once_inside_the_turn(tmp_path: Path) -> None:
    from pi_drill import pi_drill
    from pi_stand_in import TAKE_YOUR_TIME

    from .test_pi_message_route import _owner

    async with pi_drill(tmp_path) as drill:
        drill.report()
        async with _owner(drill, tmp_path) as owner:

            async def works() -> bool:
                return drill.markers.started_at(str(owner.session_id)) is not None

            facts = await _facts(
                owner.relay,
                owner.session_id,
                spool=drill.spool,
                pastes=owner.pastes,
                slow=TAKE_YOUR_TIME,
                works=works,
                heard=lambda text: _in_the_last(drill.model.conversations, text),
            )
    _once_each(facts)


# ------------------------------------------------------------------------- the drill


def _in_the_last(conversations: list[list[str]], text: str) -> int:
    """How often the model's last request carries `text`: it holds the whole conversation."""
    return conversations[-1].count(text) if conversations else 0


async def _soon(condition: Callable[[], Awaitable[Any]], what: str, seconds: float = 40.0) -> Any:
    deadline = asyncio.get_running_loop().time() + seconds
    while not (value := await condition()):
        assert asyncio.get_running_loop().time() < deadline, f"never: {what}"
        await asyncio.sleep(0.05)
    return value


async def _nothing() -> None:
    return None


async def _facts(
    relay: Any,
    session: Any,
    *,
    spool: Path,
    pastes: list[str],
    slow: str,
    works: Callable[[], Awaitable[Any]],
    heard: Callable[[str], int],
    answer: Callable[[], Awaitable[Any]] = _nothing,
    prefix: str = "",
) -> dict[str, Any]:
    """Both cases, on a session that is idle. `heard` counts a message in what the model was sent.
    `answer` settles the question an agent asks in every turn, if it asks one now."""
    from remote_agents.application.activity import drain_activity
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.message_relay import RelayOutcome

    ends = 0

    def ended() -> int:
        nonlocal ends
        ends += sum(event.kind is ActivityKind.COMPLETED for event in drain_activity(spool))
        return ends

    async def rests(text: str) -> Any:
        """Wait until the model has `text` and nothing runs, and do on every "finished" event what
        `serve` does. The result of the retry that delivered something, if one did."""
        delivered, seen, quiet = None, 0, 0

        async def settled() -> bool:
            nonlocal delivered, seen, quiet
            await answer()
            if ended() > seen:
                seen, quiet = ends, 0
                result = await relay.retry(session)
                if result is not None and result.outcome is not RelayOutcome.QUEUED:
                    delivered = result.outcome.value
            quiet = 0 if await works() or not heard(text) else quiet + 1
            return quiet > 30

        await _soon(settled, f"{text!r} was read and the agent rests")
        return delivered

    ended()
    ends = 0
    started = await relay.submit(session, slow)
    assert started.outcome is RelayOutcome.SENT, started
    await _soon(works, "the slow turn runs")
    await asyncio.sleep(1.5)
    text, before = f"{prefix}INSIDE hello", len(pastes)
    result = await relay.submit(session, text)
    held = relay.pending(session) is not None
    delivered = await rests(text)
    facts: dict[str, Any] = {
        "inside_the_turn": {
            "outcome": result.outcome.value,
            "held": held,
            "sent_by_a_finished_event": delivered,
            "times": heard(text),
            "ends": ended(),
            "pastes": len(pastes) - before,
        },
        "around_the_end": [],
    }
    for number, pause in enumerate(AROUND_THE_END):
        ends = 0
        short, text = f"{prefix}SHORT{number} hello", f"{prefix}AFTER{number} hello"
        started = await relay.submit(session, short)
        assert started.outcome is RelayOutcome.SENT, started
        await _answer_once(answer)
        await asyncio.sleep(pause)
        result = await relay.submit(session, text)
        delivered = await rests(text)
        facts["around_the_end"].append(
            {
                "after": pause,
                "outcome": result.outcome.value,
                "reason": result.reason and result.reason.value,
                "sent_by_a_finished_event": delivered,
                "times": heard(text),
            }
        )
    facts["the_queue_afterwards"] = {
        "pending": relay.pending(session) is not None,
        "retried_again": await relay.retry(session),
    }
    facts["pastes"] = len(pastes)
    return facts


async def _answer_once(answer: Callable[[], Awaitable[Any]]) -> None:
    """Settle the question of a turn that asks one, so that its end is near."""
    if answer is not _nothing:
        await _soon(answer, "the short turn asks its question")


async def _opencode(kind: str, root: Path) -> str:
    from test_opencode_message_route import relayed

    from remote_agents.ports.agent_control import PermissionAnswer

    async with relayed(kind, root) as up:
        use, session = up.rig.backend.sessions, up.launched.record.session_id

        async def works() -> bool:
            return await use.working(session) is not False

        async def answer() -> bool:
            asked = await use.pending_permission(session)
            return asked is not None and await use.answer_permission(
                session, asked.request_id, PermissionAnswer.ONCE, expected=asked
            )

        # OpenCode creates the conversation at its first message, so that one is typed.
        await up.relay.submit(session, "MARKER_FIRST hello")
        await _soon(answer, "the first turn asks its question")

        async def idle() -> bool:
            return not await works()

        await _soon(idle, "the first turn ends")
        await asyncio.sleep(2)
        up.pastes.clear()
        facts = await _facts(
            up.relay,
            session,
            spool=up.paths.activity_directory,
            pastes=up.pastes,
            slow="MARKER_SLOW hello",
            works=works,
            heard=lambda text: up.lab.continuations(text.split()[0]),
            answer=answer,
            prefix="MARKER_",
        )
        return up.lab.receipt(facts)


async def _codex() -> str:
    from test_codex_message_route import _Model, _served

    model = _Model()
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        async with _served(model) as up:
            facts = await _facts(
                up.relay,
                up.session,
                spool=up.activity,
                pastes=up.pastes,
                slow="MARK_SLOW hello",
                works=partial(up.daemon.running_turn, up.thread),
                heard=lambda text: _in_the_last([each for each in model.asked if each], text),
                prefix="MARK_",
            )
    finally:
        model.shutdown()
        model.server_close()
    return json.dumps(facts)


def _main(agent: str, receipt: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "tests" / "support"), str(root / "tests" / "live")]
    drill = _codex() if agent == "codex" else _opencode(agent, Path(os.environ["HOME"]))
    receipt.write_text(asyncio.run(drill), encoding="utf-8")


if __name__ == "__main__":
    _main(sys.argv[1], Path(sys.argv[2]))
