"""Which limit stops the composed service leaves to a rollover (DEC-109 as amended).

`compose_service` over a temporary home, with no tmux server and no agent program, and the real
rollover store: the lift pass's question is answered from the rows the rollover pass writes.
"""

from __future__ import annotations

import asyncio
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.database import (
    open_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.application.limit_resume import RESUMED, NotResumed, not_resumed
from remote_agents.composition import service, tui
from remote_agents.config import AppConfig
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.rollover import RolloverKind, RolloverState
from remote_agents.ports.agent_activity import LimitHit
from remote_agents.ports.limit_stop_outcomes import LIFTED, LimitStop
from remote_agents.ports.rollover_store import LIMIT_HOLD, TYPED_AGAIN, Rollover
from remote_agents.production import ProductionPaths

NOW = datetime(2026, 12, 29, 9, 56, tzinfo=UTC)
RESET = NOW + timedelta(hours=4)
SUCCESSOR = SessionId.parse("22222222-2222-4222-8222-222222222222")
S = RolloverState


class _SilentRunner:
    def __init__(self, *_args: object, **_kwargs: object) -> None: ...

    async def run(self, *_argv: str) -> str:
        return ""

    async def feed(self, _data: str, *_argv: str) -> str:
        return ""


class Composed:
    def __init__(self, home: Path) -> None:
        paths = ProductionPaths.for_home(home)
        paths.ensure_directories()
        (home / "dev").mkdir()
        self.config = paths.config_path
        self.connection = open_database(paths.database_path, migrations=MIGRATIONS)
        self.ui = open_ui_database(ui_database_path(paths.database_path))
        self.rollovers = SQLiteRolloverStore(self.connection)
        self.switch(on=True)
        config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
        composition = service.compose_service(
            config, self.connection, paths, ui_connection=self.ui, channels=()
        )
        assert composition.limit_lift_watcher is not None
        self.rollover_pass = composition.rollover_pass
        self.question = composition.limit_lift_watcher._resumed_elsewhere  # noqa: SLF001

    def switch(self, *, on: bool) -> None:
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(f"[rollover]\nauto_rollover = {str(on).lower()}\n")

    async def adopting(self, kind: RolloverKind = RolloverKind.WORKFLOW) -> Rollover:
        row = await self.rollovers.request(
            SessionId.new(),
            project_id=ProjectId("anon-pack"),
            profile_id=ProfileId("codex"),
            at=NOW,
            kind=kind,
        )
        assert row is not None
        for state in (S.HANDOFF_READY, S.SUCCESSOR_STARTING):
            await self.rollovers.advance(row.id, state, at=NOW)
        await self.rollovers.record_successor(row.id, SUCCESSOR, at=NOW)
        return await self.rollovers.advance(row.id, S.ADOPTING, at=NOW)

    async def left_to_its_rollover(self, *, stopped: datetime = NOW, session=SUCCESSOR) -> bool:
        assert self.question is not None, "the service wires no question at all"
        stop = LimitStop(str(session), stopped, LimitHit("5h", RESET), stopped.isoformat())
        return await self.question(stop)


@pytest.fixture
def composed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def no_process(*args: object, **_kwargs: object):
        raise AssertionError(f"the wiring test started a process: {args[:3]}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    monkeypatch.setattr(tui, "AsyncTmuxRunner", _SilentRunner)
    monkeypatch.setattr(tui, "_resolve_profile_executable", lambda executable, home: None)
    monkeypatch.setattr(service, "_resolve_profile_executable", lambda executable, home: None)
    built = Composed(tmp_path / "home")
    yield built
    built.connection.close()
    built.ui.close()


@pytest.mark.parametrize("kind", list(RolloverKind))
async def test_a_held_successor_s_stop_is_left_to_its_rollover(
    composed: Composed, kind: RolloverKind
) -> None:
    assert not await composed.left_to_its_rollover(), "no rollover is open"
    row = await composed.adopting(kind)
    await composed.rollovers.note(row.id, LIMIT_HOLD + RESET.isoformat(), at=NOW)

    assert await composed.left_to_its_rollover()
    assert not await composed.left_to_its_rollover(session=SessionId.new())
    assert await composed.left_to_its_rollover(session=row.predecessor_session_id), (
        "its handoff is written: resumed, it would work the plan beside its successor"
    )

    await composed.rollovers.advance(row.id, S.FAILED, at=NOW, failure_code="adoption-timeout")
    assert not await composed.left_to_its_rollover(), "a rollover that ended types nothing"
    assert not await composed.left_to_its_rollover(session=row.predecessor_session_id)


async def test_a_predecessor_whose_handoff_is_taken_is_never_nudged(composed: Composed) -> None:
    """Launched at the reset itself, the successor may never have been held: the predecessor's own
    stop lifts a minute later, and "carry on" would set it to the plan its successor has."""
    row = await composed.rollovers.request(
        SessionId.new(), project_id=ProjectId("anon-pack"), profile_id=ProfileId("codex"), at=NOW
    )
    assert row is not None
    predecessor = row.predecessor_session_id
    assert not await composed.left_to_its_rollover(session=predecessor), (
        "still writing its handoff: only the nudge restarts it"
    )
    for state in (S.HANDOFF_READY, S.SUCCESSOR_STARTING, S.ADOPTING, S.SUCCESSOR_ACCEPTED):
        if state is S.ADOPTING:
            await composed.rollovers.record_successor(row.id, SUCCESSOR, at=NOW)
        await composed.rollovers.advance(row.id, state, at=NOW)
        assert await composed.left_to_its_rollover(session=predecessor), state


async def test_a_stop_the_rollover_will_not_type_after_is_nudged(composed: Composed) -> None:
    """With no hold noted, or with its second message spent before this stop, the rollover types
    nothing: left to it, nothing at all would restart the successor."""
    row = await composed.adopting()
    assert not await composed.left_to_its_rollover()

    await composed.rollovers.note(row.id, LIMIT_HOLD + RESET.isoformat(), at=NOW)
    typed = RESET + timedelta(minutes=1)
    await composed.rollovers.note(row.id, TYPED_AGAIN, at=typed)
    assert await composed.left_to_its_rollover(), "the stop the typing answered"
    assert not await composed.left_to_its_rollover(stopped=typed + timedelta(minutes=1))


async def test_with_the_rollover_switch_off_only_a_note_rollover_keeps_its_stop(
    composed: Composed,
) -> None:
    """Off, the pass walks no workflow rollover, so none would type."""
    composed.switch(on=False)
    row = await composed.adopting()
    await composed.rollovers.note(row.id, LIMIT_HOLD + RESET.isoformat(), at=NOW)
    assert not await composed.left_to_its_rollover()

    await composed.rollovers.advance(row.id, S.FAILED, at=NOW, failure_code="adoption-timeout")
    note = await composed.adopting(RolloverKind.NOTE)
    await composed.rollovers.note(note.id, LIMIT_HOLD + RESET.isoformat(), at=NOW)
    assert await composed.left_to_its_rollover()


async def test_an_unreadable_store_is_no_answer(composed: Composed) -> None:
    composed.connection.close()
    with pytest.raises(Exception, match="closed"):
        await composed.left_to_its_rollover()


async def test_the_rollover_pass_reads_the_lift_pass_s_own_verdict(composed: Composed) -> None:
    """A hold ends ahead of its reset on what the lift pass decided: `lifted` for a successor,
    whose message is the rollover's, and a nudge or its refusal for a predecessor."""
    lifted_at = composed.rollover_pass._limit_lifted_at  # noqa: SLF001
    assert lifted_at is not None
    stops, session = SQLiteLimitStopStore(composed.connection), str(SUCCESSOR)

    def stop(minute: int) -> LimitStop:
        at = NOW + timedelta(minutes=minute)
        return LimitStop(session, at, LimitHit("5h", RESET), at.isoformat())

    assert await lifted_at(session) is None
    await stops.claim(stop(0), decided_at=NOW)
    assert await lifted_at(session) is None, "an intent is no decision"
    for hours, outcome in enumerate((RESUMED, LIFTED, not_resumed(NotResumed.DIALOG)), start=1):
        decided = NOW + timedelta(hours=hours)
        await stops.record(stop(hours), outcome, decided_at=decided)
        assert await lifted_at(session) == decided
    assert await lifted_at(str(SessionId.new())) is None
