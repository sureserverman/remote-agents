"""Claude's reader prefers the figure Claude itself reported, while it is fresh (BL-118).

The status-line hop keeps `{"used_percentage", "context_window_size", "recorded_at"}` per
managed session under `<state>/claude-context/<id>.json` (DEC-146). The reader uses it when it
is under ten minutes old and well formed, and the transcript estimate otherwise; a record is
removed once its session has ended.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.claude import usage as usage_module
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.registry import ProfileUsageReaders
from remote_agents.application.session_views import context_gauge, session_row
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import ContextWindow, SessionSpend, UsageQuery

LAUNCHED_AT = datetime(2026, 11, 20, 6, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
SESSION = "0eaa3b3e-d567-4349-9809-d1b04e1ce23b"
TRANSCRIPT_TOKENS = 2 + 759 + 631_972 + 787


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def _transcript(tmp_path: Path, workspace: Path) -> Path:
    name = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(workspace.resolve()))
    path = tmp_path / "claude-projects" / name / "11111111-1111-4111-8111-111111111111.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    turn = {
        "type": "assistant",
        "isSidechain": False,
        "message": {
            "model": "claude-opus-5",
            "usage": {
                "input_tokens": 2,
                "cache_creation_input_tokens": 759,
                "cache_read_input_tokens": 631_972,
                "output_tokens": 787,
            },
        },
    }
    path.write_text(json.dumps(turn) + "\n", encoding="utf-8")
    moment = (LAUNCHED_AT + timedelta(minutes=5)).timestamp()
    os.utime(path, (moment, moment))
    return path


def _record(
    directory: Path,
    *,
    age: timedelta = timedelta(minutes=2),
    percentage: object = 41.5,
    size: object = 1_000_000,
    session: str = SESSION,
    **more: object,
) -> Path:
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{session}.json"
    path.write_text(
        json.dumps(
            {
                "used_percentage": percentage,
                "context_window_size": size,
                "recorded_at": (NOW - age).timestamp(),
            }
            | more
        ),
        encoding="utf-8",
    )
    return path


def _reader(tmp_path: Path) -> ClaudeUsageReader:
    return ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects",
        limits_path=tmp_path / "absent-limits.json",
        context_window=1_000_000,
        context_window_stated=True,
        context_directory=tmp_path / "claude-context",
        now=lambda: NOW,
    )


def _query(workspace: Path, session: str | None = SESSION) -> UsageQuery:
    return UsageQuery(ProfileId("claude"), workspace, LAUNCHED_AT, None, session_id=session)


def _context(tmp_path: Path, workspace: Path, session: str | None = SESSION) -> ContextWindow:
    usage = _reader(tmp_path).read(_query(workspace, session))
    assert usage is not None and usage.context is not None
    return usage.context


# --- which figure -----------------------------------------------------------------------------


def test_a_fresh_record_gives_claude_s_own_figure_with_no_declared_hedge(
    tmp_path: Path, workspace: Path
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context")

    context = _context(tmp_path, workspace)

    assert context.provider_reported
    assert context.reported_percent == 41.5
    assert context.limit_tokens == 1_000_000
    assert not context.limit_declared
    # One rounding rule for every percentage (`whole_percent`): 41.5 rounds to the even 42.
    assert context_gauge(context).endswith(" 42%")


def test_a_record_eleven_minutes_old_gives_the_transcript_estimate_with_its_hedge(
    tmp_path: Path, workspace: Path
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context", age=timedelta(minutes=11))

    context = _context(tmp_path, workspace)

    assert not context.provider_reported
    assert context.used_tokens == TRANSCRIPT_TOKENS
    assert context.limit_declared


def test_a_record_dated_in_the_future_is_a_wrong_clock_not_a_reading(
    tmp_path: Path, workspace: Path
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context", age=-timedelta(minutes=5))

    assert not _context(tmp_path, workspace).provider_reported


def test_a_fresh_record_answers_before_the_transcript_has_a_turn(
    tmp_path: Path, workspace: Path
) -> None:
    _record(tmp_path / "claude-context", percentage=3)

    context = _context(tmp_path, workspace)

    assert context.reported_percent == 3


def test_a_query_with_no_session_id_reads_the_transcript(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context")

    assert not _context(tmp_path, workspace, session=None).provider_reported


def test_another_session_s_record_is_never_this_session_s(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context", session="another-session")

    assert not _context(tmp_path, workspace).provider_reported


def test_a_reader_built_without_a_context_directory_reads_the_transcript(
    tmp_path: Path, workspace: Path
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context")
    reader = ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects",
        limits_path=tmp_path / "absent-limits.json",
        now=lambda: NOW,
    )

    usage = reader.read(_query(workspace))

    assert usage is not None and usage.context is not None
    assert not usage.context.provider_reported


# --- what is not a record ---------------------------------------------------------------------


def test_a_record_that_is_a_link_is_ignored(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    real = _record(tmp_path / "elsewhere")
    directory = tmp_path / "claude-context"
    directory.mkdir()
    (directory / f"{SESSION}.json").symlink_to(real)

    assert not _context(tmp_path, workspace).provider_reported


def test_a_context_directory_that_is_a_link_is_ignored(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "elsewhere")
    (tmp_path / "claude-context").symlink_to(tmp_path / "elsewhere")

    assert not _context(tmp_path, workspace).provider_reported


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 0000 file")
def test_an_unreadable_record_is_ignored(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    path = _record(tmp_path / "claude-context")
    path.chmod(0)
    try:
        assert not _context(tmp_path, workspace).provider_reported
    finally:
        path.chmod(0o600)


def test_a_record_over_four_kib_is_ignored(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    path = _record(tmp_path / "claude-context")
    document = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**document, "padding": "x" * 4096}), encoding="utf-8")

    assert not _context(tmp_path, workspace).provider_reported


@pytest.mark.parametrize(
    ("percentage", "size"),
    [
        (None, 1_000_000),
        ("41.5", 1_000_000),
        (True, 1_000_000),
        (101, 1_000_000),
        (-1, 1_000_000),
        (41.5, None),
        (41.5, 0),
        (41.5, "1000000"),
    ],
    ids=["null", "string", "bool", "over-100", "negative", "no-size", "zero-size", "text-size"],
)
def test_a_malformed_record_is_ignored(
    tmp_path: Path, workspace: Path, percentage: object, size: object
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context", percentage=percentage, size=size)

    assert not _context(tmp_path, workspace).provider_reported


def test_a_record_that_is_not_json_is_ignored(tmp_path: Path, workspace: Path) -> None:
    _transcript(tmp_path, workspace)
    path = _record(tmp_path / "claude-context")
    path.write_bytes(b"{not json")

    assert not _context(tmp_path, workspace).provider_reported


# --- the row ----------------------------------------------------------------------------------


def test_the_row_draws_claude_s_own_figure_and_the_detail_does_not_say_declared() -> None:
    from remote_agents.application.session_views import _context_phrase

    reported = ContextWindow(415_000, 1_000_000, limit_declared=False, reported_percent=41.5)
    estimated = ContextWindow(415_000, 1_000_000, limit_declared=True)

    assert context_gauge(reported).endswith(" 42%")
    assert "declared" not in _context_phrase(reported)
    assert _context_phrase(estimated).endswith(" declared")
    assert session_row is not None


# --- ending a session removes its record ------------------------------------------------------


def test_forget_except_removes_every_record_but_the_kept_sessions(tmp_path: Path) -> None:
    directory = tmp_path / "claude-context"
    kept = _record(directory, session="live-one")
    ended = _record(directory, session="ended-one")
    stray = directory / "notes.txt"
    stray.write_text("not a record", encoding="utf-8")
    temporary = directory / ".live-one.json.cafef00d0000.tmp"
    temporary.write_text("{", encoding="utf-8")

    _reader(tmp_path).forget_except(frozenset({"live-one"}))

    assert kept.exists()
    assert not ended.exists()
    # Only `<id>.json` is this reader's to remove; the hop's temporaries are the hop's.
    assert stray.exists()
    assert temporary.exists()


def test_forget_except_never_follows_a_linked_directory(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    victim = _record(elsewhere, session="ended-one")
    (tmp_path / "claude-context").symlink_to(elsewhere)

    _reader(tmp_path).forget_except(frozenset())

    assert victim.exists()


def test_forget_except_is_quiet_with_no_directory(tmp_path: Path) -> None:
    _reader(tmp_path).forget_except(frozenset())
    ClaudeUsageReader(sessions_root=tmp_path).forget_except(frozenset())


def test_the_reader_set_forwards_forget_except_to_readers_that_keep_records(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "claude-context"
    ended = _record(directory, session="ended-one")

    class _NoRecords:
        profiles = frozenset({ProfileId("codex")})

    readers = ProfileUsageReaders([_reader(tmp_path), _NoRecords()])
    readers.forget_except(frozenset({"live-one"}))

    assert not ended.exists()


def test_the_production_descriptor_forwards_forget_except_through_the_limits_switch(
    tmp_path: Path,
) -> None:
    """With a switch, the registered capability wraps the hop reader; the sweep must reach it."""
    from remote_agents.adapters.agents.registry import provider_descriptors, usage_readers

    directory = tmp_path / "claude-context"
    ended = _record(directory, session="ended-one")
    kept = _record(directory, session="live-one")
    descriptors = provider_descriptors(
        claude_limits_path=tmp_path / "absent-limits.json",
        claude_context_directory=directory,
        limits_switch_for=lambda spec: lambda: spec.default,
        claude_home=tmp_path,
    )

    usage_readers(descriptors).forget_except(frozenset({"live-one"}))

    assert not ended.exists()
    assert kept.exists()


def test_the_production_descriptor_reads_the_record_through_the_limits_switch(
    tmp_path: Path, workspace: Path
) -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors, usage_readers

    directory = tmp_path / "claude-context"
    directory.mkdir(mode=0o700)
    (directory / f"{SESSION}.json").write_text(
        json.dumps(
            {
                "used_percentage": 41.5,
                "context_window_size": 1_000_000,
                "recorded_at": datetime.now(UTC).timestamp() - 30,
            }
        ),
        encoding="utf-8",
    )
    descriptors = provider_descriptors(
        claude_limits_path=tmp_path / "absent-limits.json",
        claude_context_directory=directory,
        limits_switch_for=lambda spec: lambda: spec.default,
        claude_home=tmp_path,
    )
    query = UsageQuery(ProfileId("claude"), workspace, LAUNCHED_AT, None, session_id=SESSION)

    usage = usage_readers(descriptors).read(query)

    assert usage is not None and usage.context is not None
    assert usage.context.reported_percent == 41.5


# --- Stage 1 gate, round 1: never a blocking open, never another user's file --------------------


def _within(seconds: float, call):
    """Run `call` on a thread and fail, rather than hang, if it has not returned in time."""
    import threading

    answer: list[object] = []
    worker = threading.Thread(target=lambda: answer.append(call()), daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), "the read blocked"
    return answer[0]


def test_a_record_that_is_a_fifo_is_refused_without_blocking(
    tmp_path: Path, workspace: Path
) -> None:
    _transcript(tmp_path, workspace)
    directory = tmp_path / "claude-context"
    directory.mkdir()
    os.mkfifo(directory / f"{SESSION}.json")

    context = _within(5, lambda: _context(tmp_path, workspace))

    assert not context.provider_reported


def test_a_limits_file_that_is_a_fifo_is_refused_without_blocking(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "absent-limits.json")

    limits = _within(5, lambda: _reader(tmp_path).limits())

    assert limits.windows == ()


def test_a_record_another_user_owns_is_refused(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _transcript(tmp_path, workspace)
    _record(tmp_path / "claude-context")
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 1)

    assert not _context(tmp_path, workspace).provider_reported


@pytest.mark.parametrize("session", ["../escape", "-rf", "a\x00b", "a" * 200])
def test_a_session_id_the_hop_would_refuse_is_never_a_file_name(
    tmp_path: Path, workspace: Path, session: str
) -> None:
    _transcript(tmp_path, workspace)

    assert not _context(tmp_path, workspace, session=session).provider_reported


def test_forget_except_collects_an_ended_session_s_abandoned_temporary(tmp_path: Path) -> None:
    import time

    directory = tmp_path / "claude-context"
    directory.mkdir()
    old = directory / ".ended-one.json.deadbeef0000.tmp"
    fresh = directory / ".live-one.json.cafef00d0000.tmp"
    for path in (old, fresh):
        path.write_text("{", encoding="utf-8")
    stale = time.time() - 2 * 3600
    os.utime(old, (stale, stale))

    _reader(tmp_path).forget_except(frozenset({"live-one"}))

    assert not old.exists()
    # Young enough to belong to a hop still writing: left for that hop.
    assert fresh.exists()


# --- what the session used (docs/acceptance-session-spend.md) -----------------------------------


def _answer(name: str | None, *, fresh: int = 10, cached: int = 100, out: int = 5) -> dict:
    """One line of an answer. Claude writes one per block, each with the answer's id and usage."""
    usage = {
        "input_tokens": fresh,
        "cache_creation_input_tokens": cached,
        "cache_read_input_tokens": 50_000,
        "output_tokens": out,
    }
    message = {"role": "assistant", "usage": usage} | ({} if name is None else {"id": name})
    return {"type": "assistant", "isSidechain": False, "message": message}


def _add(path: Path, *records: dict, end: str = "\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as lines:
        lines.write("\n".join(map(json.dumps, records)) + end)
    return path


def _emptied(tmp_path: Path, workspace: Path) -> Path:
    path = _transcript(tmp_path, workspace)
    path.write_text("", encoding="utf-8")
    return path


def _named(workspace: Path) -> UsageQuery:
    """The session with the conversation its hook named: `_transcript`'s."""
    return replace(_query(workspace), resume_source_id="11111111-1111-4111-8111-111111111111")


def _spend(reader: ClaudeUsageReader, workspace: Path) -> SessionSpend | None:
    usage = reader.read(_named(workspace))
    assert usage is not None and usage.context is not None
    return usage.spend


def test_the_cost_is_an_estimate_beside_the_tokens_of_the_transcript(
    tmp_path: Path, workspace: Path
) -> None:
    """Three lines of one answer are one answer, and what the cache gave is not new input."""
    _add(_emptied(tmp_path, workspace), *[_answer("msg_1")] * 3, {"type": "user"}, _answer("msg_2"))
    _record(tmp_path / "claude-context", cost_usd=1.84)

    assert _spend(_reader(tmp_path), workspace) == SessionSpend(220, 10, 1.84, cost_estimated=True)


def test_the_helpers_tokens_are_counted_as_their_cost_is(tmp_path: Path, workspace: Path) -> None:
    transcript = _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    helpers = transcript.with_suffix("") / "subagents"
    _add(helpers / "agent-a.jsonl", _answer("msg_2"), _answer("msg_1"))
    _add(helpers / "workflows" / "run" / "agent-b.jsonl", _answer("msg_3"))
    _record(tmp_path / "claude-context")

    assert _spend(_reader(tmp_path), workspace) == SessionSpend(330, 15)


def test_only_what_was_added_is_read_again(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transcript reaches 89 MB, and the page is drawn often."""
    transcript = _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    _record(tmp_path / "claude-context")
    reader = _reader(tmp_path)
    assert _spend(reader, workspace) == SessionSpend(110, 5)
    parsed: list[object] = []
    real = usage_module._loads
    monkeypatch.setattr(usage_module, "_loads", lambda text: parsed.append(text) or real(text))

    _add(transcript, _answer("msg_1"), _answer("msg_2"))

    assert _spend(reader, workspace) == SessionSpend(220, 10)
    assert len([text for text in parsed if isinstance(text, bytes)]) == 2


def test_a_line_still_being_written_is_counted_once_it_is_whole(
    tmp_path: Path, workspace: Path
) -> None:
    transcript = _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    half, rest = (text := json.dumps(_answer("msg_2")))[:40], text[40:]
    _record(tmp_path / "claude-context")
    reader = _reader(tmp_path)
    with transcript.open("a", encoding="utf-8") as lines:
        lines.write(half)
    assert _spend(reader, workspace) == SessionSpend(110, 5)

    with transcript.open("a", encoding="utf-8") as lines:
        lines.write(rest + "\n")

    assert _spend(reader, workspace) == SessionSpend(220, 10)


def test_a_transcript_that_became_shorter_is_read_from_its_start(
    tmp_path: Path, workspace: Path
) -> None:
    transcript = _add(_emptied(tmp_path, workspace), _answer("msg_1"), _answer("msg_2"))
    _record(tmp_path / "claude-context")
    reader = _reader(tmp_path)
    assert _spend(reader, workspace) == SessionSpend(220, 10)

    transcript.write_text(json.dumps(_answer("msg_3", fresh=1, cached=2, out=3)) + "\n")

    assert _spend(reader, workspace) == SessionSpend(3, 3)


@pytest.mark.parametrize("cost", [None, "1.84", True, -1, 0, float("nan"), float("inf"), 10**400])
def test_a_recorded_cost_that_is_no_amount_leaves_the_tokens_alone(
    tmp_path: Path, workspace: Path, cost: object
) -> None:
    _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    _record(tmp_path / "claude-context", cost_usd=cost)

    assert _spend(_reader(tmp_path), workspace) == SessionSpend(110, 5)


def test_an_idle_sessions_cost_is_still_its_cost(tmp_path: Path, workspace: Path) -> None:
    """The share of the context falls back to an estimate after ten minutes. A sum stands."""
    _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    _record(tmp_path / "claude-context", age=timedelta(hours=3), cost_usd=1.84)

    usage = _reader(tmp_path).read(_named(workspace))

    assert usage is not None and usage.context is not None
    assert not usage.context.provider_reported
    assert usage.spend == SessionSpend(110, 5, 1.84, cost_estimated=True)


def test_a_cost_with_no_tokens_yet_costs_the_spend_and_not_the_context(
    tmp_path: Path, workspace: Path
) -> None:
    _emptied(tmp_path, workspace)
    _record(tmp_path / "claude-context", cost_usd=0.01)

    usage = _reader(tmp_path).read(_named(workspace))

    assert usage is not None and usage.context is not None
    assert usage.context.reported_percent == 41.5
    assert usage.spend is None


@pytest.mark.parametrize("age", [timedelta(0), timedelta(hours=3)], ids=["reported", "estimated"])
def test_a_transcript_guessed_by_its_folder_states_no_spend(
    tmp_path: Path, workspace: Path, age: timedelta
) -> None:
    """Claude's hook names the conversation at its first prompt. Before that the folder's newest
    transcript is another session's, and its tokens beside this one's cost are nobody's."""
    _add(_emptied(tmp_path, workspace), _answer("msg_1"))
    _record(tmp_path / "claude-context", age=age, cost_usd=1.84)

    usage = _reader(tmp_path).read(_query(workspace))

    assert usage is not None and usage.context is not None
    assert usage.spend is None
