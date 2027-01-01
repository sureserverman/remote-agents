"""Opt-in: what the real Pi does reaches the service, through the extension its owner installs.

The extension is installed by the installer, into the throwaway home of `pi_drill`, and reports
through the real `agent-event` command into a throwaway spool.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pi_drill import PI, PROJECT, Drill, pi_drill
from pi_stand_in import ANSWER, TAKE_YOUR_TIME

from remote_agents.adapters.agents.registry import (
    profiles_with_finished_events,
    provider_descriptors,
)
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.application.activity import drain_activity
from remote_agents.application.prompt_relay import PromptRelay, RelayOutcome
from remote_agents.domain.models import (
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.agent_usage import ContextWindow, SessionSpend
from remote_agents.ports.terminal import PromptOutcome
from remote_agents.ports.turn_interrupt import InterruptOutcome

pytestmark = pytest.mark.live_acceptance


async def _open(drill: Drill) -> SessionId:
    session_id = SessionId.new()
    launched = await drill.terminal.launch(session_id, PROJECT, PI)
    assert launched.live, launched.detail
    await drill.screen(session_id, lambda _: True)
    return session_id


async def _told(drill: Drill) -> AgentActivity:
    """The next record in the spool, within twenty seconds, and no other beside it."""
    for _ in range(400):
        if found := tuple(drain_activity(drill.spool)):
            (record,) = found
            return record
        await asyncio.sleep(0.05)
    raise AssertionError("Pi reported nothing")


async def _turn_marked(drill: Drill, session_id: SessionId) -> datetime:
    for _ in range(2000):
        if (started := drill.markers.started_at(str(session_id))) is not None:
            return started
        await asyncio.sleep(0.01)
    raise AssertionError("no turn was marked as started")


async def _turn_over(drill: Drill, session_id: SessionId) -> None:
    for _ in range(200):
        if drill.markers.started_at(str(session_id)) is None:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the turn is still marked as running")


async def test_a_turn_is_told_as_started_and_finished_and_new_moves_the_conversation(
    tmp_path: Path,
) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        session_id = await _open(drill)
        marks = FileConversationMarks(drill.spool)
        assert marks.latest(str(session_id)) is None, "nothing can be resumed yet"

        started = asyncio.create_task(_turn_marked(drill, session_id))
        await asyncio.sleep(0)
        assert (await drill.terminal.send_prompt(session_id, "hello")).outcome is PromptOutcome.SENT
        await started
        finished = await _told(drill)

        assert finished.session_id == str(session_id)
        assert finished.kind is ActivityKind.COMPLETED
        assert finished.detail == ANSWER
        await _turn_over(drill, session_id)
        (first,) = await drill.history()
        assert marks.latest(str(session_id)) == first.provider_conversation_id.value
        await drill.screen(session_id, lambda shown: ANSWER in shown)
        assert await drill.terminal.screen_context(session_id) == ContextWindow(1_280, 128_000)
        assert drill.reported_context(session_id) == ContextWindow(1_280, 128_000)
        assert drill.reported_spend(session_id) == SessionSpend(1_200, 80, 0.0048)

        await drill.terminal.send_prompt(session_id, "/new")
        await drill.screen(session_id, lambda shown: ANSWER not in shown)
        assert drill.reported_context(session_id) == ContextWindow(0, 128_000)
        assert drill.reported_spend(session_id) is None, "the new conversation used nothing yet"
        await drill.terminal.send_prompt(session_id, "hello again")
        assert (await _told(drill)).kind is ActivityKind.COMPLETED

        both = {row.provider_conversation_id.value for row in await drill.history()}
        assert len(both) == 2
        assert {marks.latest(str(session_id))} == both - {first.provider_conversation_id.value}


async def test_interrupt_ends_the_turn_and_pi_says_it_was_interrupted(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        session_id = await _open(drill)
        await drill.terminal.send_prompt(session_id, TAKE_YOUR_TIME)
        started = await _turn_marked(drill, session_id)
        await asyncio.sleep(1)
        assert await drill.terminal.running_turn(session_id) == started

        said = await drill.terminal.interrupt_turn(session_id, started)

        assert said is InterruptOutcome.INTERRUPTED
        assert (await _told(drill)).kind is ActivityKind.INTERRUPTED
        shown = await drill.screen(session_id, lambda _: True)
        assert "Operation aborted" in shown and ANSWER not in shown
        assert await drill.terminal.running_turn(session_id) is None
        assert (await drill.terminal.send_prompt(session_id, "go on")).outcome is PromptOutcome.SENT
        assert (await _told(drill)).kind is ActivityKind.COMPLETED


async def test_the_context_is_known_where_the_footer_is_cut_off_and_not_after_a_compaction(
    tmp_path: Path,
) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.keep_little_when_compacting()
        drill.report()
        session_id = await _open(drill)
        for text in ("one " * 400, "two " * 400):
            await drill.terminal.send_prompt(session_id, text)
            assert (await _told(drill)).kind is ActivityKind.COMPLETED
        await _turn_over(drill, session_id)
        await drill.resize(session_id, 20)
        for _ in range(100):
            if await drill.terminal.screen_context(session_id) is None:
                break
            await asyncio.sleep(0.05)
        assert await drill.terminal.screen_context(session_id) is None, "the footer is cut off"
        assert drill.reported_context(session_id) == ContextWindow(1_280, 128_000)

        await drill.resize(session_id, 100)
        await drill.screen(session_id, lambda shown: "/128k" in shown)
        await drill.terminal.send_prompt(session_id, "/compact")
        await drill.screen(session_id, lambda shown: "?/128k" in shown)
        assert drill.reported_context(session_id) is None
        spend = drill.reported_spend(session_id)
        assert spend is not None and spend.tokens_in > 2 * 1_200, "two turns and the summary"


async def test_interrupt_sends_nothing_while_a_list_is_open_under_the_box(tmp_path: Path) -> None:
    """The key would close the list and leave the turn running."""
    async with pi_drill(tmp_path) as drill:
        drill.report()
        session_id = await _open(drill)
        await drill.terminal.send_prompt(session_id, TAKE_YOUR_TIME)
        started = await _turn_marked(drill, session_id)
        await drill.gateway.send_keys(session_id, ("/",))
        for _ in range(50):
            shown = await drill.gateway.capture(session_id)
            if "Open settings menu" in shown:
                break
            await asyncio.sleep(0.1)

        assert await drill.terminal.interrupt_turn(session_id, started) is InterruptOutcome.ASKING

        still = await drill.gateway.capture(session_id)
        assert "Open settings menu" in still and "Working" in still, still
        assert (await _told(drill)).kind is ActivityKind.COMPLETED


async def test_a_message_sent_into_a_turn_is_held_and_sent_when_it_ends(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        session_id = await _open(drill)
        record = SessionRecord(
            session_id,
            PROJECT,
            PI,
            SessionDisplayIdentity("Pi", "pi", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

        class OneSession:
            async def get(self, _session_id: SessionId) -> SessionRecord:
                return record

        finishing = profiles_with_finished_events(provider_descriptors())
        connection = open_ui_database(tmp_path / "ui.sqlite3")
        try:
            relay = PromptRelay(
                drill.terminal,
                SQLiteQueuedPromptStore(connection),
                OneSession(),  # type: ignore[arg-type]
                queues_for=lambda profile: str(profile) in finishing,
                turn_markers=drill.markers,
                busy_outside_a_turn=lambda profile: str(profile) == str(PI),
            )
            await relay.submit(session_id, TAKE_YOUR_TIME)
            await _turn_marked(drill, session_id)

            held = await relay.submit(session_id, "held until then")
            assert held.outcome is RelayOutcome.QUEUED
            assert drill.model.prompts == [TAKE_YOUR_TIME]

            assert (await _told(drill)).kind is ActivityKind.COMPLETED
            sent = await relay.retry(session_id)
            assert sent is not None and sent.outcome is RelayOutcome.SENT
            assert (await _told(drill)).kind is ActivityKind.COMPLETED
            assert drill.model.prompts == [TAKE_YOUR_TIME, "held until then"]
        finally:
            connection.close()


async def test_a_reporting_command_that_fails_costs_pi_nothing(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report(executable=Path("/bin/false"))
        session_id = await _open(drill)

        await drill.terminal.send_prompt(session_id, "hello")
        shown = await drill.screen(session_id, lambda shown: ANSWER in shown)

        assert "rror" not in shown.replace(ANSWER, "")
        assert tuple(drain_activity(drill.spool)) == ()
        assert (await drill.terminal.send_prompt(session_id, "again")).outcome is PromptOutcome.SENT
        await drill.screen(session_id, lambda shown: shown.count(ANSWER) == 2)
