"""Turning what a hook spooled into activity the owner can be told about."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import profiles_watched_by_title
from remote_agents.application import activity as activity_module
from remote_agents.application.activity import (
    MAXIMUM_DRAIN,
    MAXIMUM_RECORD_BYTES,
    CodexApprovalWatcher,
    drain_activity,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    BackgroundWork,
)

_OBSERVED_AT = "2026-08-11T07:30:00+00:00"


def _spool(directory: Path, **fields: object) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "session_id": "a-session",
        "event": "Stop",
        "reason": None,
        "detail": None,
        "observed_at": _OBSERVED_AT,
        # What the hook writes from the licence since BL-131; a test about another meaning
        # names its own.
        "kind": "completed",
        "confidence": "reported",
        **fields,
    }
    path = directory / f"{record['session_id']}-{len(list(directory.iterdir()))}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_a_finished_turn_is_completed_and_carries_what_the_agent_last_said(
    tmp_path: Path,
) -> None:
    _spool(tmp_path, event="Stop", detail="Refactored the parser and all tests pass")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.COMPLETED
    assert activity.detail == "Refactored the parser and all tests pass"
    assert activity.session_id == "a-session"
    assert activity.observed_at == datetime(2026, 8, 11, 7, 30, tzinfo=UTC)
    assert activity.confidence is ActivityConfidence.REPORTED


def test_a_paused_stop_drains_as_a_pause_with_what_still_runs(tmp_path: Path) -> None:
    _spool(tmp_path, paused=True, background={"shells": 2, "helpers": 1, "other": 0})

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.PAUSED
    assert activity.background == BackgroundWork(shells=2, helpers=1)


@pytest.mark.parametrize(
    "counts",
    [
        None,
        3,
        "2 shells",
        {},
        {"shells": 1},
        {"shells": True, "helpers": 0, "other": 0},
        {"shells": -1, "helpers": 0, "other": 0},
        {"shells": "1", "helpers": 0, "other": 0},
    ],
)
def test_counts_that_are_not_three_numbers_are_a_pause_with_none_known(
    counts: object, tmp_path: Path
) -> None:
    """An older hook writes no counts, and the far end of the spool is bounded again here."""
    _spool(tmp_path, paused=True, background=counts)

    (activity,) = drain_activity(tmp_path)

    assert (activity.kind, activity.background) == (ActivityKind.PAUSED, None)


@pytest.mark.parametrize(
    ("fields", "ends"),
    [
        ({"ends_pause": True}, True),
        ({"ends_pause": 1}, False),
        ({}, False),
        ({"ends_pause": True, "kind": "interrupted"}, True),
        ({"ends_pause": True, "kind": "needs_answer"}, False),
        ({"ends_pause": True, "paused": True}, False),
    ],
)
def test_only_an_end_that_says_so_is_the_end_of_a_pause(
    fields: dict[str, object], ends: bool, tmp_path: Path
) -> None:
    _spool(tmp_path, **fields)

    (activity,) = drain_activity(tmp_path)

    assert activity.ends_pause is ends


@pytest.mark.parametrize(
    ("fields", "exact"),
    [
        ({}, None),
        ({"exact": True}, True),
        ({"exact": False}, False),
        ({"exact": "yes"}, None),
        ({"exact": 1}, None),
        ({"exact": None}, None),
    ],
)
def test_only_a_boolean_exact_mark_is_kept(
    fields: dict[str, object], exact: bool | None, tmp_path: Path
) -> None:
    """BL-169: a thread-filed record says whether its thread is the session's own; absent
    reads as not exact, and a value that is not a boolean is no claim at all."""
    _spool(tmp_path, event="Stop", **fields)

    (activity,) = drain_activity(tmp_path)

    assert activity.exact is exact


@pytest.mark.parametrize("fields", [{}, {"paused": "yes"}, {"paused": 1}, {"paused": False}])
def test_only_a_true_paused_mark_counts(fields: dict[str, object], tmp_path: Path) -> None:
    """A record from an older build has no mark, and anything but `True` is no mark."""
    _spool(tmp_path, event="Stop", background={"shells": 1, "helpers": 0, "other": 0}, **fields)

    (activity,) = drain_activity(tmp_path)

    assert (activity.kind, activity.background) == (ActivityKind.COMPLETED, None)


def test_a_paused_mark_on_anything_but_a_finished_turn_is_ignored(tmp_path: Path) -> None:
    _spool(tmp_path, event="StopFailure", reason="rate_limit", kind="limit_reached", paused=True)

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.LIMIT_REACHED


def test_a_rate_limit_is_a_limit_reached(tmp_path: Path) -> None:
    _spool(tmp_path, event="StopFailure", reason="rate_limit", kind="limit_reached")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.LIMIT_REACHED
    assert activity.confidence is ActivityConfidence.REPORTED


def test_an_exhausted_output_budget_is_not_reported_as_a_usage_limit(tmp_path: Path) -> None:
    """Two different facts with two different next moves, so two kinds.

    A rate limit is waited out or paid around and the work is untouched; a reply that hit its
    output ceiling is simply continued. Folded together under one "usage limit" sentence, the
    routine one arrived wearing the alarming one's words.
    """
    _spool(tmp_path, event="StopFailure", reason="max_output_tokens", kind="output_limit")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.OUTPUT_LIMIT
    assert activity.kind is not ActivityKind.LIMIT_REACHED


def test_a_permission_request_is_an_agent_that_needs_an_answer(tmp_path: Path) -> None:
    """Driven by the `PermissionRequest` event since DEC-098, which is what the name says.

    It used to reach `needs_answer` through a `permission_prompt` Notification, because that
    was the only route Claude had. That type is no longer mapped -- it was the wordless twin of
    an ask now reported directly -- so this drives the event it is actually named after.
    """
    _spool(
        tmp_path, event="PermissionRequest", detail="Allow Bash?", ask="Bash", kind="needs_answer"
    )

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.confidence is ActivityConfidence.REPORTED
    assert activity.detail == "Allow Bash?"


def test_an_agent_saying_it_needs_input_needs_an_answer(tmp_path: Path) -> None:
    _spool(tmp_path, event="Notification", reason="agent_needs_input", kind="needs_answer")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.confidence is ActivityConfidence.REPORTED


def test_an_idle_timer_is_dropped_rather_than_reported_as_a_need_for_an_answer(
    tmp_path: Path,
) -> None:
    """A sixty-second timer with recorded false positives is not an observation worth sending.

    It was carried for a while as an inferred `needs_answer`, on the argument that a weakened
    sentence makes a weak signal safe to send. It does not: a hedge changes how a message reads,
    not whether it was worth waking the owner for, and this one fires on an agent that is merely
    thinking. The two reported notifications say the same thing when it is actually true.

    Dropped means dropped the way every unmapped event is -- read, deleted, and returned as
    nothing -- rather than left on disk to be reconsidered on every later pass. Since BL-131 the
    hook writes no meaning for it (Claude's licence maps no `idle_prompt`), so the record reaching
    the drain has no `kind`, which is what this spools.
    """
    _spool(tmp_path, event="Notification", reason="idle_prompt", kind=None)

    assert drain_activity(tmp_path) == ()
    assert list(tmp_path.iterdir()) == []


def test_a_session_that_merely_ended_is_dropped_because_it_tells_the_owner_nothing(
    tmp_path: Path,
) -> None:
    """`SessionEnd` fires on the stop the owner just pressed, so it confirms their own action.

    Every notification this service sends is unprompted, which is the whole reason the bar is
    "worth acting on" rather than "true". An ending has nothing to act on: either the owner
    ended it, and they know, or the session is gone and the listing already says so.
    """
    _spool(tmp_path, event="SessionEnd", reason="logout", kind=None)

    assert drain_activity(tmp_path) == ()
    assert list(tmp_path.iterdir()) == []


def test_an_event_this_service_does_not_map_is_dropped_rather_than_guessed(
    tmp_path: Path,
) -> None:
    _spool(tmp_path, event="PreToolUse", kind=None)
    _spool(tmp_path, event="StopFailure", reason="authentication_failed", kind=None)
    _spool(tmp_path, event="Notification", reason="auth_success", kind=None)

    assert drain_activity(tmp_path) == ()


def test_every_drained_file_is_gone_so_a_restart_cannot_deliver_it_twice(
    tmp_path: Path,
) -> None:
    _spool(tmp_path, event="Stop", detail="done")
    _spool(tmp_path, event="PreToolUse", kind=None)

    assert len(drain_activity(tmp_path)) == 1
    assert list(tmp_path.iterdir()) == []
    assert drain_activity(tmp_path) == ()


def test_a_detail_line_is_bounded_and_single_lined(tmp_path: Path) -> None:
    _spool(tmp_path, event="Stop", detail="first line\nsecond line   with  gaps" + "x" * 500)

    (activity,) = drain_activity(tmp_path)

    assert activity.detail is not None
    assert "\n" not in activity.detail
    assert len(activity.detail) <= 240


def test_an_unreadable_record_is_dropped_without_stopping_the_drain(tmp_path: Path) -> None:
    """One bad file must not cost every other activity waiting beside it."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "wrong-shape.json").write_text('["a list"]', encoding="utf-8")
    _spool(tmp_path, event="Stop", detail="survived")

    (activity,) = drain_activity(tmp_path)

    assert activity.detail == "survived"
    assert list(tmp_path.iterdir()) == []


def test_activities_arrive_oldest_first(tmp_path: Path) -> None:
    _spool(tmp_path, event="Stop", detail="earlier", observed_at="2026-08-11T07:00:00+00:00")
    _spool(tmp_path, event="Stop", detail="later", observed_at="2026-08-11T09:00:00+00:00")
    _spool(tmp_path, event="Stop", detail="middle", observed_at="2026-08-11T08:00:00+00:00")

    assert [activity.detail for activity in drain_activity(tmp_path)] == [
        "earlier",
        "middle",
        "later",
    ]


def test_a_spool_that_does_not_exist_yet_drains_to_nothing(tmp_path: Path) -> None:
    assert drain_activity(tmp_path / "never-created") == ()


def test_a_timestamp_without_an_offset_costs_only_its_own_record(tmp_path: Path) -> None:
    """A naive timestamp used to take every record in the batch down with it.

    The records are deleted as they are read, so a comparison that raised while sorting them
    destroyed everything already unlinked -- and this module promises to drop what it cannot
    read rather than raise. One foreign writer's bad clock is worth one lost record, never
    every other agent's pending activity.
    """
    _spool(tmp_path, event="Stop", detail="aware", observed_at="2026-08-11T07:30:00+00:00")
    _spool(tmp_path, event="Stop", detail="naive", observed_at="2026-08-11T07:31:00")

    activities = drain_activity(tmp_path)

    assert [activity.detail for activity in activities] == ["aware"]
    assert list(tmp_path.iterdir()) == []


def _spool_as_the_hook_names_it(
    directory: Path, session_id: str, stamp: str, **fields: object
) -> Path:
    """Write a record under the name `_write_privately` actually produces.

    The other helper here names files by a counter, which is fine for tests that only care
    that a record round-trips -- and useless for one about ordering, because the real name is
    `{session_id}-{stamp}.json` and the session comes first.
    """
    directory.mkdir(parents=True, exist_ok=True)
    observed_at = (
        f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}+00:00"
    )
    record = {
        "session_id": session_id,
        "event": "Stop",
        "reason": None,
        "detail": None,
        "observed_at": observed_at,
        "kind": "completed",
        "confidence": "reported",
        **fields,
    }
    path = directory / f"{session_id}-{stamp}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_a_backlog_is_taken_oldest_first_rather_than_by_whichever_session_sorts_first(
    tmp_path: Path,
) -> None:
    """A bounded drain has to take the *oldest* records, not an arbitrary subset of them.

    The stamp is in the name so the drain can order what it finds, but the session id is in
    front of it, and a session id is a UUID -- so sorting the names sorts by session, and the
    bound then truncates whole sessions rather than the newest records. A session whose id
    happens to sort late would keep losing every pass while a busier one won, and the operator
    would never be told that agent is waiting. Ordering after truncating cannot fix this: by
    then the records that should have been taken are the ones left behind.
    """
    # The stamp is `%Y%m%dT%H%M%S%fZ`, so the varying part has to stay inside the six
    # microsecond digits; widening a field instead would just make an unparseable name.
    for index in range(MAXIMUM_DRAIN):
        _spool_as_the_hook_names_it(
            tmp_path, "aaaa", f"20260811T080000{index:06d}Z", detail=f"new {index}"
        )
    for index in range(5):
        _spool_as_the_hook_names_it(
            tmp_path, "zzzz", f"20260811T070000{index:06d}Z", detail=f"old {index}"
        )

    first = drain_activity(tmp_path)

    assert len(first) == MAXIMUM_DRAIN
    assert [activity.detail for activity in first[:5]] == [f"old {index}" for index in range(5)]
    # What is left behind is the newest, which is the half of the promise that makes the
    # remainder genuinely "the next pass takes it" rather than "that session never wins".
    assert {path.name.split("-")[0] for path in tmp_path.iterdir()} == {"aaaa"}


def test_a_drain_is_bounded_and_leaves_the_rest_for_the_next_pass(tmp_path: Path) -> None:
    """The drain runs on the service's event loop, so one pass cannot be unbounded work."""
    for index in range(MAXIMUM_DRAIN + 5):
        _spool(tmp_path, event="Stop", detail=f"record {index}")

    first = drain_activity(tmp_path)

    assert len(first) == MAXIMUM_DRAIN
    assert len(list(tmp_path.iterdir())) == 5

    assert len(drain_activity(tmp_path)) == 5
    assert list(tmp_path.iterdir()) == []


def test_a_record_that_cannot_be_parsed_at_all_costs_only_its_own_record(tmp_path: Path) -> None:
    """`ValueError` is not the only way `json.loads` refuses, and the batch is already deleted.

    Deeply nested JSON raises `RecursionError`, and a huge file raises `MemoryError`; neither
    is an `OSError` or a `ValueError`, so both escaped the guard, propagated out through the
    generator, and took down a pass whose earlier records had already been unlinked. The spool
    side of this boundary catches broad `Exception` for exactly this reason. The side that
    *deletes* had the narrower guard.
    """
    _spool(tmp_path, event="Stop", detail="before")
    # Deep enough to overflow the decoder's stack with margin. The exact depth that trips it
    # is an interpreter build detail, which is the reason to catch broadly rather than to
    # enumerate the exceptions a parser can raise.
    (tmp_path / "poison.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    _spool(tmp_path, event="Stop", detail="after")

    activities = drain_activity(tmp_path)

    assert sorted(activity.detail or "" for activity in activities) == ["after", "before"]
    assert list(tmp_path.iterdir()) == []


def test_an_oversized_record_costs_only_itself(tmp_path: Path) -> None:
    """The hook bounds what it writes; the drain reads whatever is on disk.

    A foreign writer is explicitly tolerated here, so the 32 KiB cap the hook applies to its
    input says nothing about the size of a file this reads back. Without a bound of its own
    the drain loads the whole thing and hands it to `bounded_detail_line`, whose
    `" ".join(value.split())` expands a large string into millions of objects -- and the
    resulting `MemoryError` escaped a guard that only covered read-and-parse, taking every
    already-unlinked record in the batch with it.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "oversized.json").write_text(
        json.dumps(
            {
                "session_id": "a-session",
                "event": "Stop",
                "reason": None,
                "detail": "x " * MAXIMUM_RECORD_BYTES,
                "observed_at": _OBSERVED_AT,
            }
        ),
        encoding="utf-8",
    )
    _spool(tmp_path, event="Stop", detail="modest")

    activities = drain_activity(tmp_path)

    assert [activity.detail for activity in activities] == ["modest"]
    assert list(tmp_path.iterdir()) == []


def test_a_record_that_fails_after_it_is_read_still_costs_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guarding read-and-parse is not the same as guarding the record.

    The mapping runs after the file is unlinked and used to sit outside the guard, so anything
    raising there destroyed the batch just as surely as a parse failure did -- the same class,
    two lines further down. Fixing the first without moving the boundary left the second.
    """
    _spool(tmp_path, event="Stop", detail="before")
    _spool(tmp_path, event="Stop", detail="explodes")
    _spool(tmp_path, event="Stop", detail="after")

    real = activity_module._activity

    def explode_on_one(record: dict):
        if record.get("detail") == "explodes":
            raise MemoryError("simulated")
        return real(record)

    monkeypatch.setattr(activity_module, "_activity", explode_on_one)

    activities = drain_activity(tmp_path)

    assert sorted(a.detail or "" for a in activities) == ["after", "before"]
    assert list(tmp_path.iterdir()) == []


def test_a_session_id_is_bounded_on_the_way_out_as_well_as_in(tmp_path: Path) -> None:
    """The spool constrains this value because it becomes a filename; the drain must too.

    A different process writes these files -- the module says so, and tolerating a foreign
    writer is the design -- so the shape the spool enforces proves nothing about what the
    drain reads back. `detail` is already re-bounded here for that exact reason. This is the
    same argument about the field that reaches the owner as a session's name.
    """
    # Written directly rather than through `_spool`, which names the file after the session
    # id -- these two ids are exactly the ones that cannot be a filename, which is the point.
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name, session_id in (
        ("huge", "s" * 4096),
        ("newline", "a-session\nInjected: text"),
    ):
        (tmp_path / f"foreign-{name}.json").write_text(
            json.dumps(
                {
                    "session_id": session_id,
                    "event": "Stop",
                    "reason": None,
                    "detail": name,
                    "observed_at": _OBSERVED_AT,
                }
            ),
            encoding="utf-8",
        )
    _spool(tmp_path, event="Stop", detail="fine", session_id="a-session")

    activities = drain_activity(tmp_path)

    assert [activity.detail for activity in activities] == ["fine"]


def test_a_partly_written_record_is_never_seen(tmp_path: Path) -> None:
    """A drain landing mid-write must not read, and then delete, a record still being written."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / ".pending-abc123.tmp").write_text('{"event": "St', encoding="utf-8")
    _spool(tmp_path, event="Stop", detail="complete")

    (activity,) = drain_activity(tmp_path)

    assert activity.detail == "complete"
    assert (tmp_path / ".pending-abc123.tmp").exists()


def test_an_abandoned_temporary_is_eventually_cleared_and_a_live_one_is_not(
    tmp_path: Path,
) -> None:
    """A hook killed between creating its temporary and linking it leaves the temporary behind.

    Nothing collected them: the drain globs `*.json`, and these are named to be invisible to
    exactly that glob so a half-written record is never read. So they accumulated in the
    owner's spool for the life of the machine, one per killed hook.

    The age threshold is what separates the two cases, because there is no other way to tell
    an abandoned temporary from one being written this instant -- and deleting the second
    would destroy the record the earlier test exists to protect.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    abandoned = tmp_path / ".pending-longgone.tmp"
    abandoned.write_text("half a record", encoding="utf-8")
    os.utime(abandoned, (0, 0))
    live = tmp_path / ".pending-rightnow.tmp"
    live.write_text("being written", encoding="utf-8")

    assert drain_activity(tmp_path) == ()

    assert not abandoned.exists()
    assert live.exists()


def test_a_file_with_no_stamp_drains_first_rather_than_waiting_behind_the_bound(
    tmp_path: Path,
) -> None:
    """The fallback's ordering guarantee, at the scale where it actually decides something.

    `_written_at` gives an unstamped name the empty string, which sorts before every real
    stamp, so a foreign file is always drained rather than accumulating behind a full backlog
    it could never get in front of. Below `MAXIMUM_DRAIN` nothing is being chosen between, so
    only a full backlog distinguishes this from a fallback that merely happens not to crash.
    """
    for index in range(MAXIMUM_DRAIN):
        _spool_as_the_hook_names_it(
            tmp_path, "aaaa", f"20260811T080000{index:06d}Z", detail=f"stamped {index}"
        )
    (tmp_path / "foreign-no-stamp.json").write_text(
        json.dumps(
            {
                "session_id": "a-session",
                "event": "Stop",
                "reason": None,
                "detail": "unstamped",
                "observed_at": _OBSERVED_AT,
                "kind": "completed",
                "confidence": "reported",
            }
        ),
        encoding="utf-8",
    )

    first = drain_activity(tmp_path)

    assert "unstamped" in [activity.detail for activity in first]
    # Exactly one stamped record is displaced, and it is the newest one -- not the foreign
    # file left behind to be reconsidered on every future pass.
    left = [path.name for path in tmp_path.iterdir()]
    assert left == [f"aaaa-20260811T080000{MAXIMUM_DRAIN - 1:06d}Z.json"]


def test_a_huge_record_is_refused_without_being_read_into_memory(tmp_path: Path) -> None:
    """Bounding after the read is not bounding. The file is already in memory by then.

    `read_bytes()` followed by a length check does reject the record, and the guard catches the
    MemoryError, so the spool self-heals in one pass -- while it has the headroom. A file large
    enough to get the process killed mid-read survives the kill, and the unit restarts on
    failure, so the next pass reads it again. `activity_spool` already has the shape this
    needs: read one byte past the limit and judge that.

    Asserted by watching the read rather than by allocating something huge, which would make
    the test as expensive as the bug.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b"[" + b"0," * MAXIMUM_RECORD_BYTES + b"0]")
    _spool(tmp_path, event="Stop", detail="modest")

    requested: list[int | None] = []
    real_open = Path.open

    def record_the_read(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        handle = real_open(self, *args, **kwargs)
        # The drain claims each record by rename before reading it, so every read the
        # drain makes opens a `.claim-*.tmp` — watching those watches them all, which is
        # a strictly wider claim than the original filter on one filename: no drain read,
        # oversized or modest, is ever unbounded.
        if self.name.startswith(".claim-"):
            real_read = handle.read

            def watched(size: int | None = -1, /):
                requested.append(size)
                return real_read(size)

            handle.read = watched  # type: ignore[method-assign]
        return handle

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "open", record_the_read)
        activities = drain_activity(tmp_path)

    assert [activity.detail for activity in activities] == ["modest"]
    assert list(tmp_path.iterdir()) == []
    # A bounded read asks for a bounded number of bytes. Reading to the end asks for -1 or None.
    assert requested, "the records were never read at all"
    assert all(size is not None and 0 < size <= MAXIMUM_RECORD_BYTES + 1 for size in requested), (
        f"the whole file was read before it was judged: {requested}"
    )


_POLLED_AT = datetime(2026, 8, 11, 9, 0, tzinfo=UTC)


def test_the_watcher_computes_no_digest_and_asks_for_no_pane_capture() -> None:
    """The pane-digest watch is gone, and its absence is structural rather than unused.

    `observe_quiet` hashed a pane capture on every poll for every hookless session. Retiring
    the `quiet` kind removes the only consumer of that hash, so what has to be proven is not
    that the report stopped firing but that the *reading* stopped happening: a watcher still
    holding a capture callable would go on pulling terminal text into this process once per
    poll and throwing it away, which is the retention `session_store` and `_append_event`
    already refuse elsewhere.
    """
    import inspect

    from remote_agents.application import activity as module

    assert not hasattr(module, "observe_quiet")
    assert not hasattr(module, "QuietWatch")
    assert not hasattr(module, "PaneQuietWatcher")
    assert "sha256" not in inspect.getsource(module)
    assert "capture" not in inspect.signature(CodexApprovalWatcher.__init__).parameters


async def test_the_narrowed_watcher_keeps_no_state_but_the_marker_edge() -> None:
    """One boolean per session, and a presence set -- never a title (DEC-063).

    The old watcher carried a digest map beside this. What survives has to be checkable, so
    this asserts on the instance's own state rather than on behaviour: a title that reached an
    attribute would be terminal-content retention no test of the emitted activity would catch.

    **It has to poll first, and the version of this written at Task 1.2 did not.** It built the
    watcher, the store and the title callable and then inspected `__dict__` without ever
    awaiting `poll()` -- so both assertions held trivially against any implementation, including
    one that stashed the title verbatim. Two independent reviewers found it on the same day, and
    both mutation-tested it: an added `self._leaked_titles[key] = title` inside `poll()` left it
    green. A retention test that never runs the code that could retain is not a weak test, it is
    not a test. Driven through the whole edge now -- a clear title, the marker, the marker again,
    a clear -- so every branch that could write state has run before the state is read.
    """
    marker = "[ ! ] Action Required | multitor"
    record = _title_record()
    titles = iter(("multitor", marker, marker, "multitor"))

    async def title(session_id: SessionId) -> str:
        return next(titles)

    watcher = CodexApprovalWatcher(
        _TitleStore(record), title, watched_profiles=profiles_watched_by_title()
    )
    for _ in range(4):
        await watcher.poll()

    state = watcher.__dict__
    assert marker not in repr(state), f"a title reached the watcher's state: {state}"
    assert "multitor" not in repr(state), "a project name off a title is still title content"
    # Positive half: it did not pass by holding nothing at all. The edge state exists and is
    # the shape DEC-063 allows -- booleans keyed by session id, and a set of session ids.
    assert watcher._action_required == {str(record.session_id): False}
    assert watcher._title_observed == {str(record.session_id)}


def _title_record() -> SessionRecord:
    return SessionRecord(
        SessionId("codex-marker-session"),
        ProjectId("marker-project"),
        ProfileId("codex"),
        SessionDisplayIdentity("marker-project", "codex", "regular", 1),
        SessionState.RUNNING,
        _POLLED_AT,
    )


class _TitleStore:
    def __init__(self, record: SessionRecord) -> None:
        self._record = record

    async def list(self, states: object) -> tuple[SessionRecord, ...]:
        assert states == (SessionState.RUNNING,)
        return (self._record,)


def test_agent_text_cannot_reorder_itself_on_the_owners_phone() -> None:
    """A character that survives every encoder and still lies to the reader.

    `encodable_text` drops lone surrogates and the whitespace collapse flattens newlines, and
    both were enough while the only question was "will this encode". This one is different: a
    `U+202E` RIGHT-TO-LEFT OVERRIDE encodes fine, escapes fine, and reverses the words after it
    wherever they are displayed. Escaping is not the same guard and does not substitute --
    `html.escape` makes markup inert and leaves a bidi override untouched, so a notification can
    be correctly escaped and still show its text in an order the agent chose.

    It matters here rather than anywhere because this string is an *agent's*, it arrives
    unprompted on a phone, and it arrives at the moment the owner is deciding whether to act on
    it. The project had already reached this conclusion once, for a version banner
    (`terminal_text.probe_version_line`), and `str.isprintable()` is the same filter reused.
    """
    from remote_agents.ports.agent_activity import bounded_detail_line

    hostile = "Deleted nothing‮ important​, all­ clear"

    line = bounded_detail_line(hostile)

    assert line is not None
    for character in ("‮", "​", "­"):
        assert character not in line, f"{character!r} reached a rendered line"
    assert "Deleted nothing important, all clear" == line


def test_the_filter_keeps_the_text_an_agent_legitimately_writes() -> None:
    """The other direction: a guard that stripped anything unusual would be worse than none.

    Emoji, accents and CJK are printable and must survive -- an agent reporting on a file named
    in Japanese is ordinary, and a detail line that silently lost it would be a quieter bug than
    the one above.
    """
    from remote_agents.ports.agent_activity import bounded_detail_line

    ordinary = "Ran 12 tests ✅ — updated café.txt and 設定ファイル"

    assert bounded_detail_line(ordinary) == ordinary


def test_a_shortened_line_says_it_was_shortened() -> None:
    """An unmarked cut reads as the agent having stopped mid-word, which is worse news than it is.

    A hard slice at the budget ended a Telegram detail like "...used for validation, formatt" --
    indistinguishable, to the owner, from an agent that broke off. That mattered little while
    Codex's detail was always `None` and Claude's lines were often short; it is the common case
    now that Codex `Stop` carries prose. Raised as Minor by the Stage 2 gate evaluator, whose own
    drill produced exactly that message.

    The marker is *inside* the bound rather than added to it, so no caller's arithmetic changes.
    """
    from remote_agents.ports.agent_activity import MAXIMUM_DETAIL_CHARACTERS, bounded_detail_line

    line = bounded_detail_line("word " * 400)

    assert line is not None
    assert len(line) <= MAXIMUM_DETAIL_CHARACTERS
    assert line.endswith("…")
    # And the other direction: something that fits is returned whole, unmarked.
    assert bounded_detail_line("short enough") == "short enough"


def test_a_claude_permission_prompt_notification_no_longer_becomes_a_notification(
    tmp_path: Path,
) -> None:
    """One ask, one notification (DEC-098).

    Measured on 2026-09-19: every `permission_prompt` Notification shares a `prompt_id` with a
    `PermissionRequest` for the same ask, 3 of 3, unmatched set empty
    (`docs/acceptance-2026-09-19-ask-payloads.md`). Now that `PermissionRequest` is installed
    for Claude, leaving `permission_prompt` mapped would send the owner a wordless twin of an
    ask they are already being told about, in the same pass.

    It is dropped rather than deduplicated downstream because the licence is where this project
    decides what an event MEANS (BL-131; the drain until then), and what this one means is now
    "something already reported": the hook writes no kind for it.
    """
    _spool(tmp_path, event="Notification", reason="permission_prompt", kind=None)

    assert drain_activity(tmp_path) == ()


def test_a_claude_needs_input_notification_still_becomes_a_needs_answer(tmp_path: Path) -> None:
    """`agent_needs_input` is untouched by DEC-098, and deliberately so.

    The 2026-09-19 drill idled 90 s and got `idle_prompt`, not this -- so this type remains what
    `test_claude_quirks` already calls it: a deduction, never measured, its fixture marked
    `"_measured": false`. A reversal that admitted new words elsewhere is not a licence to start
    claiming things about an event nobody has seen.
    """
    # Led by where it came from (owner, 2026-11-18; BL-132), by the hook since BL-131.
    _spool(
        tmp_path,
        event="Notification",
        reason="agent_needs_input",
        detail="from the agents view: Waiting on you",
        kind="needs_answer",
    )

    (activity,) = drain_activity(tmp_path)
    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.detail == "from the agents view: Waiting on you"


def test_a_needs_input_notice_with_no_message_still_says_where_it_came_from(
    tmp_path: Path,
) -> None:
    # The hook leads even an empty detail (BL-131); the drain delivers it unchanged.
    _spool(
        tmp_path,
        event="Notification",
        reason="agent_needs_input",
        detail="from the agents view",
        kind="needs_answer",
    )

    (activity,) = drain_activity(tmp_path)
    assert activity.detail == "from the agents view"


def test_a_cursor_stop_is_a_completion_the_agent_reported(tmp_path: Path) -> None:
    """Cursor's own lowercase name for a finished turn, kept as the provider spells it."""
    _spool(tmp_path, event="stop")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.COMPLETED
    assert activity.confidence is ActivityConfidence.REPORTED
    assert activity.detail is None


# --- the drain reads the meaning the hook wrote, never an event name (BL-131) ---------------


def test_a_record_means_what_its_kind_token_says_whatever_its_event(tmp_path: Path) -> None:
    _spool(tmp_path, event="SomethingNoProviderSpells", kind="needs_answer")

    (activity,) = drain_activity(tmp_path)

    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.confidence is ActivityConfidence.REPORTED


@pytest.mark.parametrize(
    "fields",
    [
        {"event": "Stop", "kind": None},
        {"event": "Stop", "kind": "finished-ish"},
        {"event": "Stop", "kind": 3},
        {"event": "Stop", "kind": "completed", "confidence": "certain"},
    ],
)
def test_a_record_with_no_known_kind_is_dropped_counted_and_the_batch_still_delivered(
    tmp_path: Path, fields: dict, caplog: pytest.LogCaptureFixture
) -> None:
    _spool(tmp_path, session_id="dropped", **fields)
    _spool(tmp_path, session_id="kept", event="Stop", kind="completed")

    with caplog.at_level("INFO", logger=activity_module.__name__):
        delivered = drain_activity(tmp_path)

    assert [activity.session_id for activity in delivered] == ["kept"]
    assert list(tmp_path.glob("*.json")) == []
    assert any("1 activity record" in message for message in caplog.messages), caplog.messages


def test_an_inferred_confidence_token_is_kept(tmp_path: Path) -> None:
    _spool(tmp_path, kind="needs_answer", confidence="inferred")

    (activity,) = drain_activity(tmp_path)

    assert activity.confidence is ActivityConfidence.INFERRED
