"""Opt-in: a message held during a real Pi turn is typed within seconds of the turn's end.

BL-185. Before this change the fast check woke nothing, so a message queued behind a turn waited
for the 30 s activity pass to drain the stop record. The fast check now wakes that pass for an
unmarked session whose own record is waiting in the spool.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from owner_channels import recording_channels
from pi_drill import PI, PROJECT, Drill, pi_drill
from pi_stand_in import TAKE_YOUR_TIME

from remote_agents.adapters.agents.registry import profiles_with_finished_events
from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.composition.service import (
    _FAST_CHECK_SECONDS,
    ServiceComposition,
    _check_waiting_turns_periodically,
    _watch_activity_periodically,
)
from remote_agents.domain.models import (
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.message_relay import RelayOutcome

pytestmark = pytest.mark.live_acceptance


async def _open(drill: Drill) -> SessionId:
    session_id = SessionId.new()
    launched = await drill.terminal.launch(session_id, PROJECT, PI)
    assert launched.live, launched.detail
    await drill.screen(session_id, lambda _: True)
    return session_id


async def test_a_held_message_is_typed_within_six_seconds_of_the_pi_turns_end(
    tmp_path: Path,
) -> None:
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

        finishing = profiles_with_finished_events()
        connection = open_ui_database(tmp_path / "ui.sqlite3")
        activity = fast = None
        try:
            relay = PromptRelay(
                drill.terminal,
                SQLiteQueuedPromptStore(connection),
                OneSession(),  # type: ignore[arg-type]
                queues_for=lambda profile: str(profile) in finishing,
                turn_markers=drill.markers,
                busy_outside_a_turn=lambda profile: str(profile) == str(PI),
            )
            composition = ServiceComposition(
                recording_channels(),
                drill.terminal,
                SimpleNamespace(),  # type: ignore[arg-type]
                activity_directory=drill.spool,
                prompt_relay=relay,
                turn_markers=drill.markers,
            )
            activity = asyncio.create_task(_watch_activity_periodically(composition, 30.0))
            fast = asyncio.create_task(
                _check_waiting_turns_periodically(composition, _FAST_CHECK_SECONDS)
            )
            await asyncio.sleep(0)

            started = await relay.submit(session_id, TAKE_YOUR_TIME)
            assert started.outcome is RelayOutcome.SENT
            for _ in range(2000):
                if drill.markers.started_at(str(session_id)) is not None:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("Pi never marked its turn as started")

            sent_at = time.time()
            sent_clock = datetime.now(UTC).strftime("%H:%M:%S")
            held = await relay.submit(session_id, "held until then")
            assert held.outcome is RelayOutcome.QUEUED
            assert relay.pending(session_id) is not None

            for _ in range(4000):
                if drill.markers.started_at(str(session_id)) is None:
                    break
                await asyncio.sleep(0.005)
            else:
                raise AssertionError("Pi never marked its turn as over")
            ended_at = time.time()
            end_clock = datetime.now(UTC).strftime("%H:%M:%S")

            deadline = ended_at + 6.0
            while relay.pending(session_id) is not None and time.time() < deadline:
                await asyncio.sleep(0.01)
            typed_at = time.time()
            typed_clock = datetime.now(UTC).strftime("%H:%M:%S")
            elapsed = typed_at - ended_at
            print(
                f"held-message-wait: sent {sent_clock} ({sent_at:.3f}) at turn end "
                f"{end_clock} ({ended_at:.3f}), typed {typed_clock} ({typed_at:.3f}), "
                f"{elapsed:.2f} s after the turn ended"
            )

            assert relay.pending(session_id) is None, (
                f"the queued message still waited {elapsed:.2f} s after the turn ended "
                "(the 30 s activity pass has not yet run)"
            )
            assert elapsed <= 6.0, f"the queued message took {elapsed:.2f} s after the turn ended"
            for _ in range(500):
                if "held until then" in drill.model.prompts:
                    break
                await asyncio.sleep(0.01)
            assert "held until then" in drill.model.prompts
        finally:
            for task in (fast, activity):
                if task is not None:
                    task.cancel()
            for task in (fast, activity):
                if task is not None:
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            connection.close()
