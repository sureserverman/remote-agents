"""Opt-in: what the real Antigravity does reaches the service, through the entry its owner installs.

The entry is installed by the installer, into the throwaway folder's own hook file, and reports
through the real `agent-event` command into a throwaway spool. Two sessions and four short turns of
the owner's quota (`agy_terminal`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from agy_terminal import Drill, agy_drill

from remote_agents.adapters.agents.ask_notes import FileAskNotes
from remote_agents.adapters.agents.registry import ask_cards, profiles_watched_by_title
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.application.activity import CodexApprovalWatcher, NotedAsks, drain_activity
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.terminal import PromptOutcome
from remote_agents.ports.turn_interrupt import InterruptOutcome

pytestmark = pytest.mark.live_acceptance

GLOBAL_HOOKS = Path.home() / ".gemini" / "config" / "hooks.json"


async def _within[Found](seconds: float, look: Callable[[], Found | None], missing: str) -> Found:
    for _ in range(int(seconds / 0.02)):
        if (found := look()) is not None:
            return found
        await asyncio.sleep(0.02)
    raise AssertionError(missing)


async def _told(drill: Drill) -> AgentActivity:
    """The next record in the spool, and no other beside it."""
    (record,) = await _within(
        60, lambda: drain_activity(drill.spool) or None, "Antigravity reported nothing"
    )
    return record


async def _say(drill: Drill, session_id: SessionId, words: str) -> None:
    sent = await drill.terminal.send_prompt(session_id, words)
    assert sent.outcome is PromptOutcome.SENT, sent


def _answered(word: str) -> Callable[[str], bool]:
    return lambda shown: any(row.strip() == word for row in shown.splitlines())


async def test_a_turn_is_told_an_interrupted_one_ends_and_a_broken_report_costs_nothing(
    tmp_path: Path,
) -> None:
    before = GLOBAL_HOOKS.read_bytes() if GLOBAL_HOOKS.exists() else None
    async with agy_drill(tmp_path) as drill:
        drill.report()
        session_id = await drill.open()
        name, marks = str(session_id), FileConversationMarks(drill.spool)

        def started():
            return drill.markers.started_at(name)

        assert marks.latest(name) is None and started() is None

        # One answer.
        begun = asyncio.create_task(_within(30, started, "no turn was marked as started"))
        await _say(drill, session_id, "Reply with only the word pear")
        await begun
        finished = await _told(drill)
        assert (finished.session_id, finished.kind) == (name, ActivityKind.COMPLETED)
        assert (finished.detail, finished.paused) == (None, False)
        await _within(10, lambda: started() is None or None, "the turn is still marked as running")
        await drill.screen(session_id, _answered("pear"))
        # Its list has the conversation a moment after the turn's end is told.
        for _ in range(100):
            if listed := await drill.history():
                break
            await asyncio.sleep(0.1)
        (kept,) = listed
        assert marks.latest(name) == kept.provider_conversation_id.value
        context = await drill.terminal.screen_context(session_id)
        assert context is not None and context.used_tokens is None
        assert 0 <= (context.reported_percent or 0) < 50

        # A longer one, interrupted.
        await _say(drill, session_id, "Count from one to three hundred in words, no tools")
        turn = await _within(30, started, "no turn was marked as started")
        for _ in range(100):
            if await drill.terminal.running_turn(session_id) == turn:
                break
            await asyncio.sleep(0.1)
        await asyncio.sleep(1)
        said = await drill.terminal.interrupt_turn(session_id, turn)
        assert said is InterruptOutcome.INTERRUPTED
        assert started() is None
        shown = await drill.screen(session_id, lambda _: True)
        assert "Interrupted · What should Antigravity CLI do" in shown
        await asyncio.sleep(1)
        assert drain_activity(drill.spool) == (), "a cancelled turn is not told as finished"

        # An answer whose report fails.
        drill.report(executable=Path("/bin/false"))
        await _say(drill, session_id, "Reply with only the word plum")
        await drill.screen(session_id, _answered("plum"))
        assert drain_activity(drill.spool) == ()
        assert started() is None
        assert len(await drill.history()) == 1
    assert (GLOBAL_HOOKS.read_bytes() if GLOBAL_HOOKS.exists() else None) == before


async def test_a_real_card_is_told_with_its_words_once(tmp_path: Path) -> None:
    async with agy_drill(tmp_path) as drill:
        drill.report()
        session_id = await drill.open()
        notes = FileAskNotes(drill.spool)

        async def running(_states: object = None):
            return (SimpleNamespace(session_id=session_id, profile_id="agy"),)

        watcher = CodexApprovalWatcher(
            SimpleNamespace(list=running),
            drill.terminal.pane_title,
            watched_profiles=profiles_watched_by_title(),
            noted=NotedAsks(
                ask_cards(),
                notes.latest,
                drill.terminal.styled_screen,
                notes.sweep,
                drill.terminal.settle_turn,
            ),
        )
        assert await watcher.poll() == ()
        await _say(drill, session_id, "Run this shell command: cp /dev/null made.txt")
        for _ in range(300):
            if told := await watcher.poll():
                break
            await asyncio.sleep(0.2)
        (asked,) = told

        assert (asked.kind, asked.detail) == (ActivityKind.NEEDS_ANSWER, "$ cp /dev/null made.txt")
        assert (asked.ask, asked.asked_anew) == ("shell", False)
        assert await watcher.poll() == ()
        assert not (drill.project / "made.txt").exists()
