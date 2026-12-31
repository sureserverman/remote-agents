"""A turn that ends with its own work still running is told as paused, and never as finished.

The owner, 2026-12-31: "too many notifications that session has stopped even though it still
works". The pause is one stored row at once. "Finished" comes from the agent only: a later turn's
end with nothing running, or the end of the work itself. Time releases one thing alone, the
owner's waiting message, 120 quiet seconds after the pause, as it did before.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from owner_channels import channels_over

from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.composition.service import (
    _PAUSED_QUIET_SECONDS,
    ServiceComposition,
    _check_waiting_turns_once,
    _follow_pauses,
    _watch_activity_once,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity, BackgroundWork

_SESSION = "0b6f2c1e-5d7a-4c3b-9e8f-1a2b3c4d5e6f"
_OTHER = "1c7a3d2f-6e8b-4d4c-8f9a-2b3c4d5e6f70"
_PAUSED_AT = datetime(2026, 12, 31, 19, 11, tzinfo=UTC)
_WORK = BackgroundWork(shells=2, helpers=1)


def _activity(
    kind: ActivityKind = ActivityKind.COMPLETED,
    *,
    session: str = _SESSION,
    after: float = 0.0,
    detail: str | None = "The shell is running.",
    ends_pause: bool = False,
) -> AgentActivity:
    return AgentActivity(
        session,
        kind,
        detail,
        _PAUSED_AT + timedelta(seconds=after),
        background=_WORK if kind is ActivityKind.PAUSED else None,
        ends_pause=ends_pause,
    )


_PAUSE = _activity(ActivityKind.PAUSED)
_WORK_ENDED = _activity(after=60, detail=None, ends_pause=True)


class _Markers:
    def __init__(self, started: dict[str, datetime] | None = None) -> None:
        self.started = started or {}

    def started_at(self, session_id: str) -> datetime | None:
        return self.started.get(session_id)

    def sessions(self) -> tuple[str, ...]:
        return tuple(self.started)


class _Relay:
    def __init__(self) -> None:
        self.retried: list[str] = []

    def waiting_sessions(self):
        return (SessionId.parse(_SESSION),)

    def pending(self, _session_id):
        return None

    async def retry(self, session_id):
        self.retried.append(str(session_id))

    async def sweep(self) -> None:
        return None


class _Notifier:
    def __init__(self) -> None:
        self.delivered: list[AgentActivity] = []

    async def deliver(self, activities) -> None:
        self.delivered.extend(activities)


def _composition(markers: _Markers | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        paused_turns={}, turn_markers=markers, activity_store=None, wakes_unseen=None
    )


@pytest.fixture
def store(tmp_path):
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    yield SQLiteActivityStore(connection)
    connection.close()


class _Service:
    """The service's own pass over a spool, a store, a relay and a notifier."""

    def __init__(self, tmp_path, store, **parts) -> None:
        self.spool = tmp_path / "activity"
        self.spool.mkdir(exist_ok=True)
        self.store = store
        self.notifier = _Notifier()
        self.relay = _Relay()
        self.markers = _Markers()
        self._written = 0
        self.composition = ServiceComposition(
            channels_over(SimpleNamespace(notifier=self.notifier)),
            None,
            None,
            activity_directory=self.spool,
            activity_store=store,
            prompt_relay=self.relay,
            turn_markers=self.markers,
            **parts,
        )

    def hook(self, *, after: float = 0.0, **fields: object) -> None:
        self._written += 1
        name = f"{_SESSION}-20261231T1911{self._written:08d}Z.json"
        record = {
            "session_id": _SESSION,
            "event": "Stop",
            "reason": None,
            "detail": "The shell is running.",
            "observed_at": (_PAUSED_AT + timedelta(seconds=after)).isoformat(),
            "ask": None,
            "paused": False,
            "kind": "completed",
            "confidence": "reported",
            **fields,
        }
        (self.spool / name).write_text(json.dumps(record), encoding="utf-8")

    def pause(self, **fields: object) -> None:
        self.hook(paused=True, background={"shells": 2, "helpers": 1, "other": 0}, **fields)

    def wait(self, seconds: float) -> None:
        for held in self.composition.paused_turns.values():
            held.quiet_since -= seconds

    async def look(self) -> list[AgentActivity]:
        """What one pass tells the owner's channels."""
        self.notifier.delivered.clear()
        await _watch_activity_once(self.composition)
        return list(self.notifier.delivered)

    async def kinds(self) -> list[ActivityKind]:
        """The feed, oldest first."""
        return [row.kind for row in reversed(await self.store.recent(limit=20))]


async def test_a_pause_is_one_row_at_once_with_what_still_runs(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.pause()

    (told,) = await service.look()

    assert (told.kind, told.background) == (ActivityKind.PAUSED, _WORK)
    (row,) = await store.recent(limit=5)
    assert (row.kind, row.background, row.detail) == (
        ActivityKind.PAUSED,
        _WORK,
        "The shell is running.",
    )


async def test_no_finish_comes_of_time_however_long_the_work_runs(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()

    for _ in range(5):
        service.wait(_PAUSED_QUIET_SECONDS * 10)
        assert await service.look() == []

    assert await service.kinds() == [ActivityKind.PAUSED]


async def test_the_turn_that_ends_with_nothing_running_is_told_as_finished_once(
    tmp_path, store
) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    service.hook(after=300)

    (told,) = await service.look()
    service.wait(_PAUSED_QUIET_SECONDS * 2)

    assert told.kind is ActivityKind.COMPLETED and told.background is None
    assert await service.look() == []
    assert await service.kinds() == [ActivityKind.PAUSED, ActivityKind.COMPLETED]


async def test_a_wake_makes_the_pause_old_news_and_tells_nothing(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    assert service.composition.paused_turns
    service.markers.started[_SESSION] = _PAUSED_AT + timedelta(seconds=40)
    service.wait(_PAUSED_QUIET_SECONDS)

    assert await service.look() == []

    assert service.composition.paused_turns == {}
    assert service.relay.retried == [], "the woken turn runs, so nothing is typed into it"


async def test_a_waiting_message_is_still_typed_after_the_quiet_spell_and_once(
    tmp_path, store
) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    service.wait(_PAUSED_QUIET_SECONDS - 5)
    await service.look()
    assert service.relay.retried == []

    service.wait(5)
    await service.look()
    await service.look()

    assert service.relay.retried == [_SESSION]
    assert await service.kinds() == [ActivityKind.PAUSED]


async def test_the_pause_survives_a_restart_of_the_service(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()

    restarted = _Service(tmp_path, store)
    assert await restarted.look() == []

    pause = await store.standing_pause(_SESSION)
    assert pause is not None and pause.background == _WORK
    restarted.hook(after=60, detail=None, ends_pause=True)
    (told,) = await restarted.look()
    assert told.kind is ActivityKind.COMPLETED


async def test_a_session_closed_while_paused_gets_no_row_and_no_message(tmp_path, store) -> None:
    """The store's own gate (DEC-031). The bot declines it at send time too (`_display_for`;
    `test_live_service.py`'s
    `test_a_session_that_stops_while_its_notification_waits_is_not_notified`)."""

    async def closed(_session_id: str) -> bool:
        return False

    service = _Service(tmp_path, store, live_session=closed)
    service.pause()
    await service.look()
    service.wait(_PAUSED_QUIET_SECONDS)
    assert await service.look() == []

    assert await service.kinds() == []


async def test_the_end_of_the_work_itself_finishes_a_paused_session(tmp_path, store) -> None:
    """Codex never wakes, and a job cancelled quietly in OpenCode or Antigravity's subagent is
    followed by no turn of the main conversation (docs/acceptance-paused-turns-others.md,
    docs/acceptance-paused-turns-opencode.md). The words are the paused turn's own."""
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    service.hook(after=60, detail=None, ends_pause=True)

    (told,) = await service.look()

    assert (told.kind, told.detail) == (ActivityKind.COMPLETED, "The shell is running.")
    service.hook(after=61, detail=None, ends_pause=True)
    assert await service.look() == [], "a second end of work finds no pause"
    assert await service.kinds() == [ActivityKind.PAUSED, ActivityKind.COMPLETED]


async def test_a_failed_wake_ends_the_pause_as_a_stopped_turn(tmp_path, store) -> None:
    """The woken turn may fail, on an error of the model's for one. Nothing runs then and no later
    turn comes, so the row would say "paused" for ever. It has not finished, and says no words."""
    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    service.hook(kind="interrupted", after=60, detail=None, ends_pause=True)

    (told,) = await service.look()

    assert (told.kind, told.detail) == (ActivityKind.INTERRUPTED, None)
    service.hook(kind="interrupted", after=61, detail=None, ends_pause=True)
    assert await service.look() == [], "a failed turn of a session that is not paused is not told"


@pytest.mark.parametrize("before", [(), (_activity(),), (_PAUSE, _activity(after=30))])
async def test_the_end_of_work_of_a_session_that_is_not_paused_is_not_told(before) -> None:
    told, _quiet = await _follow_pauses(_composition(), [*before, _WORK_ENDED])

    assert told == list(before)


async def test_the_end_of_work_inside_a_woken_turn_is_not_told() -> None:
    markers = _Markers({_SESSION: _PAUSED_AT + timedelta(seconds=40)})

    told, _quiet = await _follow_pauses(_composition(markers), [_PAUSE, _WORK_ENDED])

    assert told == [_PAUSE]


# Work that ends while the woken turn still runs. That turn's `Stop` lists nothing, and the next
# wake follows it: after 0.03 s in Claude, with a submit; in Grok at once, with nothing but a busy
# pane (docs/acceptance-paused-turns-claude.md, docs/acceptance-paused-turns-others.md).


async def _paused(tmp_path, store, **parts) -> _Service:
    service = _Service(tmp_path, store, **parts)
    service.pause()
    await service.look()
    return service


async def test_an_end_that_the_next_wake_follows_is_no_finish(tmp_path, store) -> None:
    service = await _paused(tmp_path, store)
    service.hook(after=60)
    service.markers.started[_SESSION] = _PAUSED_AT + timedelta(seconds=60.03)
    assert await service.look() == []
    assert service.relay.retried == []

    service.markers.started.clear()
    service.hook(after=70, detail="All of it ended.")
    (told,) = await service.look()

    assert (told.kind, told.detail) == (ActivityKind.COMPLETED, "All of it ended.")
    assert await service.kinds() == [ActivityKind.PAUSED, ActivityKind.COMPLETED]


@pytest.mark.parametrize("last", ("completed", "paused", "interrupted"))
async def test_of_two_ends_read_together_the_last_one_counts(tmp_path, store, last) -> None:
    service = await _paused(tmp_path, store)
    service.hook(after=60)
    if last == "paused":
        service.pause(after=60.3)
    else:
        service.hook(after=60.3, kind=last, ends_pause=last == "interrupted")

    assert [one.kind.value for one in await service.look()] == [last]


async def test_a_prompt_of_the_owners_after_the_finish_does_not_hide_it(tmp_path, store) -> None:
    service = await _paused(tmp_path, store)
    service.hook(after=60)
    service.markers.started[_SESSION] = _PAUSED_AT + timedelta(seconds=65)

    assert [one.kind for one in await service.look()] == [ActivityKind.COMPLETED]


@pytest.mark.parametrize("busy", (True, False))
async def test_an_agent_that_wakes_without_a_word_is_looked_at(tmp_path, store, busy) -> None:
    async def goes_on(session_id: str) -> bool:
        assert session_id == _SESSION
        return busy

    service = await _paused(tmp_path, store, wakes_unseen=goes_on)
    service.hook(after=60)

    assert [one.kind for one in await service.look()] == ([] if busy else [ActivityKind.COMPLETED])


async def test_an_end_of_a_session_that_is_not_paused_is_told_as_ever(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.hook()
    service.markers.started[_SESSION] = _PAUSED_AT + timedelta(seconds=0.03)

    assert [one.kind for one in await service.look()] == [ActivityKind.COMPLETED]


async def test_an_end_just_reported_stays_on_disk_until_a_wake_would_have_come(
    tmp_path, store
) -> None:
    """So a pass between the end and its wake tells nothing, and a restart then loses nothing."""
    service = await _paused(tmp_path, store)
    now = datetime.now(UTC)
    young = f"{_SESSION}-{now:%Y%m%dT%H%M%S%f}Z.json"
    service.hook(observed_at=now.isoformat())
    (written,) = service.spool.glob("*.json")
    written.rename(service.spool / young)

    assert await service.look() == []
    assert (service.spool / young).exists()
    await asyncio.wait_for(service.composition.activity_wake.wait(), 5)

    assert [one.kind for one in await service.look()] == [ActivityKind.COMPLETED]


async def test_a_helpers_question_does_not_end_the_pause(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.pause()
    service.hook(after=10, event="PermissionRequest", kind="needs_answer", detail="May I?")
    await service.look()
    service.hook(after=60, detail=None, ends_pause=True)

    (told,) = await service.look()

    assert told.kind is ActivityKind.COMPLETED


async def test_a_marker_from_before_the_pause_does_not_count_as_waking() -> None:
    composition = _composition(_Markers({_SESSION: _PAUSED_AT - timedelta(seconds=40)}))
    await _follow_pauses(composition, [_PAUSE], now=0.0)

    assert await _follow_pauses(composition, [], now=_PAUSED_QUIET_SECONDS) == ([], (_SESSION,))


@pytest.mark.parametrize(
    "later", [_activity(after=5), _activity(ActivityKind.NEEDS_ANSWER, after=5)]
)
async def test_whatever_the_session_does_next_stops_the_wait_for_quiet(later) -> None:
    composition = _composition()
    await _follow_pauses(composition, [_PAUSE], now=0.0)

    assert await _follow_pauses(composition, [later], now=5.0) == ([later], ())
    assert await _follow_pauses(composition, [], now=_PAUSED_QUIET_SECONDS * 2) == ([], ())


async def test_a_model_change_does_not_wake_a_paused_session() -> None:
    composition = _composition()
    await _follow_pauses(composition, [_PAUSE], now=0.0)
    change = _activity(ActivityKind.MODEL_CHANGED, after=1)

    assert await _follow_pauses(composition, [change], now=1.0) == ([change], ())
    assert _SESSION in composition.paused_turns


async def test_one_sessions_pause_leaves_the_others_activity_alone() -> None:
    composition = _composition()
    other = _activity(session=_OTHER)

    told, _quiet = await _follow_pauses(composition, [_PAUSE, other], now=0.0)

    assert told == [_PAUSE, other]
    assert list(composition.paused_turns) == [_SESSION]


async def test_a_waiting_session_is_not_quiet() -> None:
    """A subagent's question outlives the main turn: nothing is typed beside it, and the two
    minutes start again when it is answered."""
    composition = _composition()
    await _follow_pauses(composition, [_PAUSE], now=0.0)
    late = _PAUSED_QUIET_SECONDS * 3

    assert await _follow_pauses(composition, [], now=late, waiting={_SESSION}) == ([], ())
    soon = late + _PAUSED_QUIET_SECONDS
    assert await _follow_pauses(composition, [], now=soon - 1) == ([], ())
    assert await _follow_pauses(composition, [], now=soon) == ([], (_SESSION,))


async def test_a_session_whose_news_follows_later_in_the_pass_is_not_judged_yet() -> None:
    """Its reported question is still being looked for. If it was none, the two minutes stand."""
    composition = _composition()
    await _follow_pauses(composition, [_PAUSE], now=0.0)
    late = _PAUSED_QUIET_SECONDS

    assert await _follow_pauses(composition, [], now=late, later={_SESSION}) == ([], ())
    assert await _follow_pauses(composition, [], now=late) == ([], (_SESSION,))


async def test_a_question_seen_as_the_quiet_runs_out_holds_the_message(tmp_path, store) -> None:
    """The title is read before the quiet is judged, so the pass that first sees the question does
    not also type the owner's message."""
    ask = _activity(ActivityKind.NEEDS_ANSWER, after=130)

    class Watcher:
        def mark_needs_answer_reported(self, _sessions) -> None: ...

        async def poll(self) -> tuple[AgentActivity, ...]:
            return (ask,)

        def waiting(self) -> frozenset[str]:
            return frozenset({_SESSION})

    service = _Service(tmp_path, store)
    service.pause()
    await service.look()
    service.wait(_PAUSED_QUIET_SECONDS)
    object.__setattr__(service.composition, "approval_watcher", Watcher())

    assert await service.look() == [ask]
    assert service.relay.retried == []


async def test_a_paused_record_wakes_the_activity_pass_and_nothing_is_typed(
    tmp_path, store
) -> None:
    """BL-185: a paused Stop is a record of its own, so the fast check asks for the pass to
    drain it, and no message is typed on this tick."""
    service = _Service(tmp_path, store)
    service.pause()

    await _check_waiting_turns_once(service.composition)

    assert service.composition.activity_wake.is_set()
    await service.look()
    assert service.relay.retried == []


async def test_a_record_of_an_older_hook_is_a_pause_with_no_counts(tmp_path, store) -> None:
    service = _Service(tmp_path, store)
    service.hook(paused=True)

    (told,) = await service.look()

    assert (told.kind, told.background) == (ActivityKind.PAUSED, None)


async def test_a_pause_that_cannot_be_followed_is_still_told_as_a_pause(
    tmp_path, store, monkeypatch
) -> None:
    async def broken(*_args, **_kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr("remote_agents.composition.service._follow_pauses", broken)
    service = _Service(tmp_path, store)
    service.pause()

    assert [told.kind for told in await service.look()] == [ActivityKind.PAUSED]


async def test_a_rollover_counts_a_pause_as_a_turns_end_after_the_same_quiet(store) -> None:
    """What it did before: the held finish was stored after two quiet minutes."""
    await store.append(_PAUSE)
    young, old = _PAUSED_AT - timedelta(seconds=1), _PAUSED_AT + timedelta(seconds=1)

    assert await store.newest_finished_turn(_SESSION, quiet_before=young) is None
    assert not await store.finished_turn_since(_SESSION, _PAUSED_AT, quiet_before=young)
    assert await store.newest_finished_turn(_SESSION, quiet_before=old) == _PAUSED_AT
    assert await store.finished_turn_since(_SESSION, _PAUSED_AT, quiet_before=old)
    assert await store.newest_finished_turn(_SESSION) is None

    await store.append(_activity(ActivityKind.PAUSED, after=10))
    between = _PAUSED_AT + timedelta(seconds=5)
    assert await store.newest_finished_turn(_SESSION, quiet_before=between) is None, (
        "the session woke from the older pause"
    )


async def test_a_model_change_is_stored_for_the_feed_and_not_sent_to_the_owner(
    tmp_path, store
) -> None:
    """It is one line in the Feed (BL-200). The phone is for what waits on the owner."""
    service = _Service(tmp_path, store)
    service.hook(
        event="session.model.selected", kind="model_changed", detail="deepseek \u2192 kimi"
    )

    assert await service.look() == []

    (row,) = await store.recent(limit=5)
    assert (row.kind, row.detail) == (ActivityKind.MODEL_CHANGED, "deepseek \u2192 kimi")
