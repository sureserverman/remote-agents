"""Reading each provider's own working files for what a session has spent.

The fixtures below are trimmed copies of records observed on a real host on 2026-08-27, not
shapes invented to match the parser. That distinction is the reason DEC-013 clause (4) exists:
the activity spool and its classifier were once fixtured against each other and agreed
perfectly about a field the agent had never sent. Every field asserted here — `usage`'s four
token classes, `last_token_usage.total_tokens`, `model_context_window`, `rate_limits.primary`
— was read out of a live transcript, rollout or cache first.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.agy.limits_source import AgyLimitsSource
from remote_agents.adapters.agents.agy.usage import AgyUsageReader
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.codex.usage import _ACCOUNT_ROLLOUT_DAYS, CodexUsageReader
from remote_agents.adapters.agents.cursor.usage import CursorUsageReader
from remote_agents.adapters.agents.opencode.usage import OpenCodeUsageReader
from remote_agents.adapters.agents.protocols import ProtocolError
from remote_agents.adapters.agents.registry import ProfileUsageReaders
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    SessionSpend,
    UsageQuery,
    UsageWindow,
)
from remote_agents.ports.provider_errors import ProviderUnavailable

LAUNCHED_AT = datetime(2026, 8, 27, 6, 0, tzinfo=UTC)


def _query(profile: str, workspace: Path, *, resume: str | None = None) -> UsageQuery:
    return UsageQuery(ProfileId(profile), workspace, LAUNCHED_AT, resume)


def _written(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
    return path


def _claude_turn(read: int, *, sidechain: bool = False) -> dict:
    return {
        "type": "assistant",
        "isSidechain": sidechain,
        "message": {
            "model": "claude-opus-5",
            "usage": {
                "input_tokens": 2,
                "cache_creation_input_tokens": 759,
                "cache_read_input_tokens": read,
                "output_tokens": 787,
            },
        },
    }


def _in(**offset: int) -> int:
    """A reset instant in Unix seconds, the way a rollout writes one."""
    return int((datetime.now(UTC) + timedelta(**offset)).timestamp())


def _iso_in(**offset: int) -> str:
    """A reset instant as the `...Z` ISO string the usage API's JSON writes.

    Relative for the same reason `_in` is. The first version of these fixtures used the
    literals captured off the real cache — `2026-08-27T10:10:00Z` and `09:00:00Z` — and they
    passed all morning and began failing at 10:10, because the lapsed-window rule under test
    had by then correctly dropped the very windows the assertion wanted. A fixture whose
    outcome depends on the wall clock tests the clock.
    """
    return ((datetime.now(UTC) + timedelta(**offset)).replace(microsecond=0).isoformat()).replace(
        "+00:00", "Z"
    )


def _codex_token_count(
    *,
    last: int,
    window: int,
    primary: float,
    secondary: float,
    base: datetime | None = None,
) -> dict:
    """One `token_count` record, with its reset instants relative to a stated clock.

    **`base` is the clock the *reader* will be given, and passing it is not optional for a
    test that fakes one.** The values are relative rather than the literals captured off a real
    rollout, because a window whose reset has passed is deliberately dropped and frozen
    literals would quietly turn every assertion here into that case — that is what the previous
    version of this comment recorded, and it was right as far as it went.

    What it missed is that "relative to now" is ambiguous once a test hands `CodexUsageReader`
    a `now` of its own. This fixture used the *real* clock while such a test's reader used a
    fake one, so the two drifted apart on their own schedule:
    `test_an_idle_host_still_reports_the_window_that_is_still_open` fakes `LAUNCHED_AT + 4 days`
    = 2026-08-31 06:00 UTC and asserts the 5h window has lapsed, which held only while the real
    UTC clock was before 02:00 on that date. It passed for four days and began failing at
    02:00 on the 31st, in the middle of an unrelated change — the exact failure this fixture's
    own docstring warns about, reintroduced along the one axis it did not consider.

    So: a test that fakes the reader's clock passes the same instant here. A test that lets the
    reader use the real clock passes nothing and gets it.
    """
    at = datetime.now(UTC) if base is None else base
    return {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "total_token_usage": {"total_tokens": last * 3},
                "last_token_usage": {"total_tokens": last},
                "model_context_window": window,
            },
            # Unix seconds, which is the shape a live rollout carries.
            "rate_limits": {
                "primary": {
                    "used_percent": primary,
                    "window_minutes": 300,
                    "resets_at": int((at + timedelta(hours=4)).timestamp()),
                },
                "secondary": {
                    "used_percent": secondary,
                    "window_minutes": 10080,
                    "resets_at": int((at + timedelta(days=5)).timestamp()),
                },
            },
        },
    }


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    directory = tmp_path / "dev" / "remote-agents"
    directory.mkdir(parents=True)
    return directory


# --- claude ------------------------------------------------------------------------------


def _claude_reader(tmp_path: Path, *, limits: Path | None = None) -> ClaudeUsageReader:
    return ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects",
        limits_path=limits if limits is not None else tmp_path / "absent-limits.json",
    )


STATUS_LINE_STDIN = (
    Path(__file__).resolve().parents[3]
    / "provider_contract"
    / "fixtures"
    / "claude"
    / "statusline_stdin"
    / "documented-example.json"
)


def _hop_file(
    tmp_path: Path,
    windows: dict | None = None,
    *,
    recorded_at: datetime | None = None,
) -> Path:
    """Write what the status-line hop writes: `rate_limits` as received plus `recorded_at`.

    The windows default to the hop's own idea of "recent" -- resets a few hours out, expressed
    as the epoch seconds Claude Code hands its status line -- and `recorded_at` to now, so a
    test about staleness sets it and no other test can be failed by the clock.
    """
    if windows is None:
        windows = {
            "five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)},
            "seven_day": {"used_percentage": 88, "resets_at": _epoch_in(days=2)},
        }
    moment = recorded_at if recorded_at is not None else datetime.now(UTC)
    return _written_json(
        tmp_path / "claude-limits.json",
        {"rate_limits": windows, "recorded_at": moment.timestamp()},
    )


def _epoch_in(**offset: int) -> int:
    """A reset instant as the epoch seconds the status line receives; relative, as `_iso_in` is."""
    return int((datetime.now(UTC) + timedelta(**offset)).timestamp())


def _transcript_dir(tmp_path: Path, workspace: Path) -> Path:
    # Claude's rule as measured (every non-alphanumeric as "-"), not the code's own spelling.
    name = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(workspace.resolve()))
    return tmp_path / "claude-projects" / name


def test_claude_context_is_the_sum_of_the_last_turns_four_token_classes(
    tmp_path: Path, workspace: Path
) -> None:
    """No single field is the context: `input_tokens` alone reads as 2 on a fully cached turn."""
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(631_972)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path).read(_query("claude", workspace))

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 2 + 759 + 631_972 + 787


def test_claude_states_no_context_ceiling_so_no_percentage_is_invented(
    tmp_path: Path, workspace: Path
) -> None:
    """The transcript records what a turn used and never the window it used it out of."""
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(1_000)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path).read(_query("claude", workspace))

    assert usage is not None
    assert usage.context is not None
    assert usage.context.limit_tokens is None
    assert usage.context.used_fraction is None


def test_a_sidechain_turn_is_not_the_sessions_context(tmp_path: Path, workspace: Path) -> None:
    """A sub-agent's window is not the session's, and reporting one is unreconcilable."""
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(500_000), _claude_turn(9_000, sidechain=True)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path).read(_query("claude", workspace))

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 2 + 759 + 500_000 + 787


def test_a_conversation_that_predates_the_session_is_never_attributed_to_it(
    tmp_path: Path, workspace: Path
) -> None:
    """Otherwise a freshly launched agent reports last week's context as its own."""
    stale = _written(
        _transcript_dir(tmp_path, workspace) / "22222222-2222-4222-8222-222222222222.jsonl",
        [_claude_turn(999_000)],
    )
    _touch(stale, LAUNCHED_AT - timedelta(days=7))

    assert _claude_reader(tmp_path).read(_query("claude", workspace)) is None


def test_a_resumed_session_names_its_transcript_and_no_search_happens(
    tmp_path: Path, workspace: Path
) -> None:
    """The resumed conversation keeps its filename, so the newest file must not win over it."""
    directory = _transcript_dir(tmp_path, workspace)
    resumed = _written(directory / "33333333-3333-4333-8333-333333333333.jsonl", [_claude_turn(11)])
    newer = _written(directory / "44444444-4444-4444-8444-444444444444.jsonl", [_claude_turn(88)])
    _touch(resumed, LAUNCHED_AT + timedelta(minutes=1))
    _touch(newer, LAUNCHED_AT + timedelta(minutes=9))

    usage = _claude_reader(tmp_path).read(
        _query("claude", workspace, resume="33333333-3333-4333-8333-333333333333")
    )

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 2 + 759 + 11 + 787


def test_claude_limits_come_from_the_hop_file_and_say_that_they_did(
    tmp_path: Path, workspace: Path
) -> None:
    """Recorded by this project's own status-line hop, and still stamped: the figure was
    written when Claude Code last drew a status line, not measured at this read."""
    hop = _hop_file(tmp_path)
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(1_000)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path, limits=hop).read(_query("claude", workspace))

    assert usage is not None
    assert usage.stale_source == "status line"
    assert [(window.label, window.used_percent) for window in usage.windows] == [
        ("5h", 2.0),
        ("week", 88.0),
    ]


def test_a_stale_hop_file_is_discarded_rather_than_shown(tmp_path: Path, workspace: Path) -> None:
    """A rate-limit window moves on its own, so an old copy may describe a window that reset."""
    # A *future* reset on purpose: this test is about the recording's age, and a lapsed
    # reset would empty the windows for the other reason and let the assertion pass
    # without exercising the staleness rule at all.
    hop = _hop_file(
        tmp_path,
        {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}},
        recorded_at=datetime.now(UTC) - timedelta(hours=6),
    )
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(1_000)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path, limits=hop).read(_query("claude", workspace))

    assert usage is not None
    assert usage.windows == ()
    assert usage.stale_source is None


# --- codex -------------------------------------------------------------------------------


def _rollout(tmp_path: Path, workspace: Path, name: str, records: list[dict]) -> Path:
    day = LAUNCHED_AT
    path = (
        tmp_path
        / "codex-sessions"
        / f"{day:%Y}"
        / f"{day:%m}"
        / f"{day:%d}"
        / f"rollout-2026-08-27T06-05-00-{name}.jsonl"
    )
    meta = {"type": "session_meta", "payload": {"cwd": str(workspace.resolve())}}
    written = _written(path, [meta, *records])
    _touch(written, LAUNCHED_AT + timedelta(minutes=10))
    return written


def test_codex_reports_its_context_against_the_window_it_states(
    tmp_path: Path, workspace: Path
) -> None:
    _rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=24_349, window=258_400, primary=2.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 24_349
    assert usage.context.limit_tokens == 258_400
    assert round(usage.context.used_fraction * 100) == 9


def test_codex_context_is_the_last_turn_and_not_the_running_total(
    tmp_path: Path, workspace: Path
) -> None:
    """`total_token_usage` accumulates and passes the window within a few turns."""
    _rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=24_349, window=258_400, primary=2.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens != 24_349 * 3


def test_codex_windows_are_named_by_the_duration_the_provider_states(
    tmp_path: Path, workspace: Path
) -> None:
    """`primary` and `secondary` are positions, not durations; `window_minutes` is the fact."""
    _rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=100, window=258_400, primary=2.0, secondary=41.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert [(window.label, window.used_percent) for window in usage.windows] == [
        ("5h", 2.0),
        ("week", 41.0),
    ]
    assert all(window.resets_at is not None for window in usage.windows)


def _rollout_on_day(
    tmp_path: Path, workspace: Path, name: str, day: datetime, records: list[dict]
) -> Path:
    """A rollout filed under an arbitrary day, which is what a resumed one always is.

    `_rollout` above files under `LAUNCHED_AT`'s day, because for a fresh session the
    conversation and the session begin together. A resumed session's conversation began
    earlier -- that is what resuming *is* -- so its rollout sits under an earlier directory,
    and no fixture could express that while the day was hard-coded.
    """
    path = (
        tmp_path
        / "codex-sessions"
        / f"{day:%Y}"
        / f"{day:%m}"
        / f"{day:%d}"
        / f"rollout-{day:%Y-%m-%dT%H-%M-%S}-{name}.jsonl"
    )
    meta = {"type": "session_meta", "payload": {"cwd": str(workspace.resolve())}}
    written = _written(path, [meta, *records])
    _touch(written, LAUNCHED_AT + timedelta(minutes=10))
    return written


def test_a_resumed_rollout_filed_under_an_earlier_day_is_still_found(
    tmp_path: Path, workspace: Path
) -> None:
    """The defect, stated as the test that would have caught it.

    A rollout is filed under the day its *conversation* began, and a resumed session's
    conversation began before the session did. Searching the two days around the session's own
    start therefore looked everywhere except where a resumed rollout can be, so every resumed
    Codex session reported no context for its whole life. Found on a live host: session started
    09-07, rollout filed under 09-06 and still being appended to.
    """
    _rollout_on_day(
        tmp_path,
        workspace,
        "bbbbbbbb-0000-4000-8000-000000000000",
        LAUNCHED_AT - timedelta(days=9),
        [_codex_token_count(last=173_484, window=258_400, primary=2.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace, resume="bbbbbbbb-0000-4000-8000-000000000000")
    )

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 173_484


def test_a_resumed_session_is_matched_by_its_id_and_not_by_its_workspace(
    tmp_path: Path, workspace: Path
) -> None:
    """Widening the search must not widen what counts as a match.

    The fresh-session path matches on workspace and takes the newest; this one matches one
    exact filename. A resumed session that now sweeps every day-directory would, under the
    other rule, happily attach itself to a newer conversation in the same folder -- so the
    rollout that answers must be the one whose id was asked for, and nothing else.
    """
    _rollout_on_day(
        tmp_path,
        workspace,
        "cccccccc-0000-4000-8000-000000000000",
        LAUNCHED_AT - timedelta(days=2),
        [_codex_token_count(last=11, window=258_400, primary=1.0, secondary=0.0)],
    )
    _rollout(
        tmp_path,
        workspace,
        "dddddddd-0000-4000-8000-000000000000",
        [_codex_token_count(last=99_999, window=258_400, primary=1.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace, resume="cccccccc-0000-4000-8000-000000000000")
    )

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 11


def test_a_resumed_session_whose_rollout_is_gone_answers_nothing(
    tmp_path: Path, workspace: Path
) -> None:
    """A wider search still has to be able to say no."""
    _rollout(
        tmp_path,
        workspace,
        "eeeeeeee-0000-4000-8000-000000000000",
        [_codex_token_count(last=42, window=258_400, primary=1.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace, resume="ffffffff-0000-4000-8000-000000000000")
    )

    assert usage is None


def test_a_rollout_from_another_workspace_is_never_matched(tmp_path: Path, workspace: Path) -> None:
    """The workspace is matched exactly, so one project's usage cannot land on another's."""
    other = tmp_path / "dev" / "elsewhere"
    other.mkdir(parents=True)
    _rollout(
        tmp_path,
        other,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=99_999, window=258_400, primary=90.0, secondary=90.0)],
    )

    assert (
        CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(_query("codex", workspace))
        is None
    )


def test_a_rollout_with_no_accounting_record_yet_is_matched_but_empty(
    tmp_path: Path, workspace: Path
) -> None:
    """Matched-and-silent is a different answer from unmatched, and the owner reads both."""
    _rollout(tmp_path, workspace, "aaaaaaaa-0000-4000-8000-000000000000", [])

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert usage.is_empty


def test_a_window_that_has_already_reset_is_dropped_rather_than_reported(
    tmp_path: Path, workspace: Path
) -> None:
    """Observed on a live host: a RUNNING codex session idle since its last turn five days back.

    Codex stamps `rate_limits` onto the `token_count` event of a turn and never rewrites it, so
    an idle session keeps serving the percentages from whenever it last spoke. The context from
    that record is still right — a conversation that took no turns did not grow — but the
    *window* the percentage counted against has since closed and reopened, and rendering it
    read `week 43% (resets in 0m)`.
    """
    lapsed = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {"total_tokens": 194_000},
                "model_context_window": 258_400,
            },
            "rate_limits": {
                "primary": {
                    "used_percent": 43.0,
                    "window_minutes": 10080,
                    "resets_at": 1787341653,
                },
                "secondary": None,
            },
        },
    }
    _rollout(tmp_path, workspace, "aaaaaaaa-0000-4000-8000-000000000000", [lapsed])

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert usage.windows == ()
    assert usage.context is not None
    assert usage.context.used_tokens == 194_000


def test_a_null_secondary_window_is_skipped_rather_than_mislabelled(
    tmp_path: Path, workspace: Path
) -> None:
    """A live rollout carried `primary` at 10080 minutes and `secondary: null`.

    Labelling by position would have called that weekly window `5h`, which is the whole reason
    `_window_label` reads `window_minutes` instead.
    """
    record = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"total_tokens": 100}},
            "rate_limits": {
                "primary": {
                    "used_percent": 43.0,
                    "window_minutes": 10080,
                    "resets_at": _in(days=2),
                },
                "secondary": None,
            },
        },
    }
    _rollout(tmp_path, workspace, "aaaaaaaa-0000-4000-8000-000000000000", [record])

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None
    assert [window.label for window in usage.windows] == ["week"]


def _codex_total(
    fresh: int, cached: int, written: int, *, last: dict | None = None, info: bool = True
) -> dict:
    """One `token_count` with the conversation's total, in the fields a real rollout has."""
    total = {
        "input_tokens": fresh + cached,
        "cached_input_tokens": cached,
        "output_tokens": written,
        "reasoning_output_tokens": written // 4,
        "total_tokens": fresh + cached + written,
    }
    stated = {"total_token_usage": total, "last_token_usage": last or total}
    payload = {"type": "token_count", "info": stated if info else None}
    return {"type": "event_msg", "payload": payload}


def _codex_thread(
    tmp_path: Path,
    workspace: Path,
    own: str,
    records: list[dict],
    *,
    root: str | None = None,
    source: object = "cli",
    day: datetime = LAUNCHED_AT,
) -> Path:
    """A rollout whose first line says whose conversation it is, as 0.180.0 writes it."""
    path = _rollout_on_day(tmp_path, workspace, own, day, records)
    meta = {"id": own, "session_id": root or own, "source": source, "cwd": str(workspace.resolve())}
    return _written(path, [{"type": "session_meta", "payload": meta}, *records])


_MAIN = "aaaaaaaa-0000-4000-8000-000000000000"
_SPAWNED = {"subagent": {"thread_spawn": {"parent_thread_id": _MAIN, "depth": 1}}}
_REVIEWER = {"subagent": {"other": "guardian"}}


def _codex_spend(reader: CodexUsageReader, workspace: Path) -> SessionSpend | None:
    usage = reader.read(_query("codex", workspace, resume=_MAIN))
    assert usage is not None
    return usage.spend


def test_codex_spend_is_the_newest_total_with_cached_input_left_out(
    tmp_path: Path, workspace: Path
) -> None:
    """The same total is written twice around a compaction, and the newest count may have none."""
    records = [
        _codex_total(1_000, 300, 200),
        _codex_total(2_800, 170_300, 900),
        _codex_total(2_800, 170_300, 900),
        _codex_total(0, 0, 0, info=False),
    ]
    _codex_thread(tmp_path, workspace, _MAIN, records)

    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions")

    assert _codex_spend(reader, workspace) == SessionSpend(2_800, 900)


def test_codex_spend_has_the_helpers_of_this_conversation_and_no_others(
    tmp_path: Path, workspace: Path
) -> None:
    later = LAUNCHED_AT + timedelta(days=2)
    _codex_thread(tmp_path, workspace, _MAIN, [_codex_total(1_000, 300, 200)])
    helper = _codex_thread(
        tmp_path,
        workspace,
        "bbbbbbbb-0000-4000-8000-000000000000",
        [_codex_total(50, 7, 5)],
        root=_MAIN,
        source=_SPAWNED,
        day=later,
    )
    _codex_thread(
        tmp_path,
        workspace,
        "cccccccc-0000-4000-8000-000000000000",
        [_codex_total(99_999, 0, 99_999)],
        root="dddddddd-0000-4000-8000-000000000000",
        source=_SPAWNED,
    )
    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions")
    assert _codex_spend(reader, workspace) == SessionSpend(1_050, 205)

    with helper.open("a", encoding="utf-8") as records:
        records.write(json.dumps(_codex_total(80, 9, 11)) + "\n")

    assert _codex_spend(reader, workspace) == SessionSpend(1_080, 211)


def test_a_total_a_codex_reviewer_copied_from_another_is_counted_once(
    tmp_path: Path, workspace: Path
) -> None:
    """Measured: a second reviewer's first count is the first one's newest, total and answer."""
    answer = {"total_tokens": 13}
    copied = _codex_total(400, 100, 40, last=answer)
    _codex_thread(tmp_path, workspace, _MAIN, [_codex_total(1_000, 0, 100)])
    for own, records in (
        ("bbbbbbbb", [_codex_total(300, 50, 30), copied]),
        ("cccccccc", [copied, _codex_total(460, 120, 47, last=answer)]),
    ):
        _codex_thread(
            tmp_path,
            workspace,
            f"{own}-0000-4000-8000-000000000000",
            records,
            root=_MAIN,
            source=_REVIEWER,
        )

    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions")

    assert _codex_spend(reader, workspace) == SessionSpend(1_460, 147)


def test_a_fresh_codex_session_is_never_matched_to_a_helpers_rollout(
    tmp_path: Path, workspace: Path
) -> None:
    """A helper writes in the same folder, and after the conversation that started it."""
    _touch(
        _codex_thread(tmp_path, workspace, _MAIN, [_codex_total(1_000, 0, 100)]),
        LAUNCHED_AT + timedelta(minutes=5),
    )
    _touch(
        _codex_thread(
            tmp_path,
            workspace,
            "bbbbbbbb-0000-4000-8000-000000000000",
            [_codex_total(7, 0, 3)],
            root=_MAIN,
            source=_SPAWNED,
        ),
        LAUNCHED_AT + timedelta(minutes=9),
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None and usage.context is not None
    assert usage.context.used_tokens == 1_100


def test_a_codex_rollout_guessed_by_its_folder_states_no_spend(
    tmp_path: Path, workspace: Path
) -> None:
    """Until its pane has named its thread, the folder's newest may be another session's."""
    _codex_thread(tmp_path, workspace, _MAIN, [_codex_total(1_000, 0, 100)])
    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions")

    guessed = reader.read(_query("codex", workspace))

    assert guessed is not None and guessed.context is not None and guessed.spend is None
    assert _codex_spend(reader, workspace) == SessionSpend(1_000, 100)


@pytest.mark.parametrize(
    "total",
    [None, {}, {"total_tokens": 90}, {"input_tokens": "9", "output_tokens": 9}],
    ids=["none", "empty", "a sum alone", "no number"],
)
def test_a_codex_rollout_with_no_totals_keeps_its_context(
    tmp_path: Path, workspace: Path, total: dict | None
) -> None:
    record = _codex_token_count(last=24_349, window=258_400, primary=2.0, secondary=0.0)
    record["payload"]["info"]["total_token_usage"] = total
    _codex_thread(tmp_path, workspace, _MAIN, [record])

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace, resume=_MAIN)
    )

    assert usage is not None and usage.context is not None
    assert usage.context.used_tokens == 24_349
    assert usage.spend is None


# --- opencode ----------------------------------------------------------------------------


def _opencode_database(tmp_path: Path, workspace: Path, *turns: dict | None) -> Path:
    """An OpenCode database holding one assistant message per `turns` entry, oldest first.

    Varargs rather than one `tokens` mapping, because the shape that broke this reader needs
    two rows to express: OpenCode fills an assistant row's `tokens` in as the turn runs, so the
    newest row is routinely a placeholder and the count lives on the one before it. `None`
    writes a row with no `tokens` key at all, which is the other shape a turn takes before it
    has counted anything.
    """
    path = tmp_path / "opencode.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT NOT NULL);"
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT NOT NULL,"
        " time_created INTEGER NOT NULL, data TEXT NOT NULL);"
    )
    connection.execute("INSERT INTO session VALUES (?, ?)", ("ses_1", str(workspace.resolve())))
    for index, tokens in enumerate(turns):
        document: dict = {"role": "assistant"}
        if tokens is not None:
            document["tokens"] = tokens
        connection.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            (
                f"msg_{index}",
                "ses_1",
                int((LAUNCHED_AT + timedelta(minutes=3 + index)).timestamp() * 1000),
                json.dumps(document),
            ),
        )
    connection.commit()
    connection.close()
    return path


def test_opencode_context_is_the_total_its_own_accounting_gives(
    tmp_path: Path, workspace: Path
) -> None:
    database = _opencode_database(
        tmp_path,
        workspace,
        {"total": 12_952, "input": 2_191, "output": 9, "cache": {"read": 10_752, "write": 0}},
    )

    usage = OpenCodeUsageReader(database=database).read(_query("opencode", workspace))

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 12_952


def test_opencode_v2_counts_all_token_classes_for_the_exact_root(tmp_path, workspace):
    database = tmp_path / "opencode.db"
    connection = sqlite3.connect(database)
    connection.executescript(
        "CREATE TABLE session_v2 (id TEXT, directory TEXT, parent_id TEXT);"
        "CREATE TABLE session_message (session_id TEXT, type TEXT, time_created INTEGER,"
        " seq INTEGER, data TEXT);"
    )
    root = "ses_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    for source in (root, "ses_neighbor"):
        connection.execute("INSERT INTO session_v2 VALUES (?, ?, NULL)", (source, str(workspace)))
    for seq, (source, tokens) in enumerate([(root, 5), (root, 0), ("ses_neighbor", 100)]):
        counts = dict.fromkeys(("input", "output", "reasoning"), tokens)
        counts["cache"] = {"read": tokens, "write": tokens}
        connection.execute(
            "INSERT INTO session_message VALUES (?, 'assistant', 1, ?, ?)",
            (source, seq, json.dumps({"tokens": counts})),
        )
    connection.commit()
    connection.close()
    reader = OpenCodeUsageReader(database=database)
    managed = UsageQuery(
        ProfileId("opencode"),
        workspace,
        LAUNCHED_AT,
        session_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    )
    for query in (managed, _query("opencode", workspace, resume=root)):
        usage = reader.read(query)
        assert usage.context.used_tokens == 25


def test_opencode_publishes_no_rate_limits_and_claims_none(tmp_path: Path, workspace: Path) -> None:
    database = _opencode_database(tmp_path, workspace, {"total": 100})

    usage = OpenCodeUsageReader(database=database).read(_query("opencode", workspace))

    assert usage is not None
    assert usage.windows == ()


def test_an_in_flight_turn_does_not_erase_the_count_the_last_one_made(
    tmp_path: Path, workspace: Path
) -> None:
    """The defect, stated as the test that would have caught it.

    OpenCode writes the assistant row as the turn opens and fills its `tokens` in as it runs,
    so the newest row is routinely all zeroes with no `total`. Reading only that row reported
    "not reported by this agent" for a session that had counted every turn it ever took -- and
    it did so while the agent was working, which is exactly when the owner looks.
    """
    database = _opencode_database(
        tmp_path,
        workspace,
        {"total": 10_285, "input": 2_553, "cache": {"read": 7_680, "write": 0}},
        {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
    )

    usage = OpenCodeUsageReader(database=database).read(_query("opencode", workspace))

    assert usage is not None
    assert usage.context is not None
    assert usage.context.used_tokens == 10_285


def test_a_conversation_that_has_never_counted_anything_is_empty_not_absent(
    tmp_path: Path, workspace: Path
) -> None:
    """Skipping uncounted turns must not turn "publishes nothing" into "no conversation".

    The two mean different things to the owner -- one is permanent and the other says *yet* --
    and scanning past the placeholder rows could have collapsed them by running out of rows.
    """
    database = _opencode_database(tmp_path, workspace, None, {"input": 0, "output": 0})

    usage = OpenCodeUsageReader(database=database).read(_query("opencode", workspace))

    assert usage is not None
    assert usage.is_empty


def test_a_workspace_with_no_assistant_message_answers_nothing_at_all(
    tmp_path: Path, workspace: Path
) -> None:
    """The third outcome, kept reachable: no assistant message is `None`, not an empty reading."""
    database = _opencode_database(tmp_path, workspace)

    usage = OpenCodeUsageReader(database=database).read(_query("opencode", workspace))

    assert usage is None


# --- cursor ------------------------------------------------------------------------------


def test_cursor_answers_that_it_publishes_nothing_rather_than_failing_to_answer(
    workspace: Path,
) -> None:
    """Its chat store holds the conversation and no accounting of any kind.

    Empty rather than `None` on purpose: `None` renders as "no conversation matched yet", which
    invites the owner to wait for a number cursor-agent is never going to write down.
    """
    usage = CursorUsageReader().read(_query("cursor-agent", workspace))

    assert usage.is_empty
    assert usage.context is None


# --- dispatch ----------------------------------------------------------------------------


def test_an_unknown_profile_answers_nothing_rather_than_raising(workspace: Path) -> None:
    assert ProfileUsageReaders(readers=()).read(_query("claude", workspace)) is None


def test_a_reader_that_fails_costs_one_usage_line_and_nothing_else(workspace: Path) -> None:
    """This decorates a screen whose real content is a session's state and its stop actions."""

    class Exploding:
        profiles = frozenset({ProfileId("claude")})

        def read(self, query: UsageQuery) -> None:
            raise OSError("the provider changed its layout under an upgrade")

    assert ProfileUsageReaders(readers=(Exploding(),)).read(_query("claude", workspace)) is None


def test_the_default_reader_set_covers_every_curated_profile() -> None:
    """Read from the closed profile set rather than a list here, so a new profile fails this.

    A curated profile with no reader answers `None` forever, and the bot renders that as "no
    conversation matched yet" — which tells the owner to wait for a number nothing will ever
    produce. Restating the names here would make this test agree with itself instead.
    """
    covered = ProfileUsageReaders().profiles

    assert {definition.profile_id for definition in closed_profiles()} <= covered


# --- the account-wide limits read --------------------------------------------------------


def _account_rollout(
    tmp_path: Path,
    cwd: Path,
    name: str,
    records: list[dict],
    *,
    at,
    started: datetime | None = None,
) -> Path:
    """A rollout, with its start day and its last-write time chosen independently.

    `started` picks the **day directory**, which Codex keys to when the session began; `at`
    picks the **mtime**, which is when it last wrote. Defaulting `started` to `LAUNCHED_AT`
    keeps the common case short, but the two being separate parameters is the point: the
    first version of this helper derived the directory from `LAUNCHED_AT` unconditionally, so
    every fixture had directory-day == write-day and could not express a long-running session
    — which is exactly the shape that broke the account read on a real host.
    """
    day = LAUNCHED_AT if started is None else started
    path = (
        tmp_path
        / "codex-sessions"
        / f"{day:%Y}"
        / f"{day:%m}"
        / f"{day:%d}"
        / f"rollout-{day:%Y-%m-%dT%H-%M-%S}-{name}.jsonl"
    )
    meta = {"type": "session_meta", "payload": {"cwd": str(cwd.resolve())}}
    written = _written(path, [meta, *records])
    _touch(written, at)
    return written


def test_claude_account_limits_are_read_from_what_the_hop_wrote(tmp_path: Path) -> None:
    """The documented stdin, through the hop's own writer, read back by this reader.

    Driven through `record_limits` rather than a hand-written file so the two ends of the
    hop cannot drift: what the hop writes is what the reader parses, by construction.
    """
    from remote_agents.statusline import record_limits

    frozen = datetime(2025, 2, 1, 12, 0, tzinfo=UTC)  # inside the documented resets
    record_limits(STATUS_LINE_STDIN.read_bytes(), tmp_path)
    hop = tmp_path / "claude-limits.json"
    recorded = json.loads(hop.read_text(encoding="utf-8"))
    recorded["recorded_at"] = frozen.timestamp()
    hop.write_text(json.dumps(recorded), encoding="utf-8")

    limits = ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects", limits_path=hop, now=lambda: frozen
    ).limits()

    assert limits.profile_id == ProfileId("claude")
    assert [(window.label, window.used_percent) for window in limits.windows] == [
        ("5h", 23.5),
        ("week", 41.2),
    ]
    assert [window.resets_at for window in limits.windows] == [
        datetime.fromtimestamp(1738425600, UTC),
        datetime.fromtimestamp(1738857600, UTC),
    ]
    assert limits.observed_at == frozen, "dated when the hop recorded it, not when it was read"
    assert limits.stale_source == "status line"
    assert limits.absence is None


def test_a_stale_hop_file_leaves_the_account_block_empty_rather_than_wrong(
    tmp_path: Path,
) -> None:
    """One minute past the bound, so the boundary is asserted rather than the region past it."""
    hop = _hop_file(
        tmp_path,
        {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}},
        recorded_at=datetime.now(UTC) - timedelta(minutes=31),
    )

    limits = _claude_reader(tmp_path, limits=hop).limits()

    assert limits.windows == ()
    assert limits.absence is LimitsAbsence.NO_READING
    assert limits.stale_source is None


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="absent"),
        pytest.param("", id="empty"),
        pytest.param("{not json", id="malformed"),
        pytest.param('{"rate_limits": {}, "recorded_at": "yesterday"}', id="no-instant"),
        pytest.param('{"recorded_at": 1738425600}', id="no-windows"),
    ],
)
def test_claude_limits_with_no_usable_hop_file_are_no_reading(
    tmp_path: Path, content: str | None
) -> None:
    hop = tmp_path / "claude-limits.json"
    if content is not None:
        hop.write_text(content, encoding="utf-8")

    limits = _claude_reader(tmp_path, limits=hop).limits()

    assert limits.windows == ()
    assert limits.absence is LimitsAbsence.NO_READING
    assert limits.stale_source is None


def test_codex_account_limits_come_from_the_newest_rollout_whatever_wrote_it(
    tmp_path: Path, workspace: Path
) -> None:
    """The account figure is in every rollout, so the newest one is the current one.

    The newer rollout is deliberately filed under a *different* workspace: a rate-limit
    window belongs to the plan rather than to a project, so an account read that filtered by
    workspace the way `read()` does would answer with the stale copy here.
    """
    elsewhere = tmp_path / "dev" / "other-project"
    elsewhere.mkdir(parents=True)
    _account_rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=1_000, window=258_400, primary=10.0, secondary=1.0)],
        at=LAUNCHED_AT + timedelta(minutes=5),
    )
    _account_rollout(
        tmp_path,
        elsewhere,
        "bbbbbbbb-0000-4000-8000-000000000000",
        [_codex_token_count(last=2_000, window=258_400, primary=77.0, secondary=3.0)],
        at=LAUNCHED_AT + timedelta(minutes=40),
    )

    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT)
    limits = reader.limits()

    assert limits.profile_id == ProfileId("codex")
    assert [window.used_percent for window in limits.windows] == [77.0, 3.0]
    assert limits.stale_source is None


def test_a_lapsed_account_window_is_dropped_exactly_as_a_session_one_is(
    tmp_path: Path, workspace: Path
) -> None:
    """An idle rollout keeps serving the percentages from whenever it last spoke (DEC-061)."""
    lapsed = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"last_token_usage": {"total_tokens": 1}, "model_context_window": 258_400},
            "rate_limits": {
                "primary": {
                    "used_percent": 43.0,
                    "window_minutes": 10080,
                    "resets_at": 1787341653,
                },
                "secondary": None,
            },
        },
    }
    _account_rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [lapsed],
        at=LAUNCHED_AT + timedelta(minutes=5),
    )

    assert (
        CodexUsageReader(sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT)
        .limits()
        .windows
        == ()
    )


def test_the_providers_that_publish_no_limits_say_so_rather_than_failing(tmp_path: Path) -> None:
    """ "Not reported by this agent" is the honest render; an absent entry would be a gap."""
    assert OpenCodeUsageReader(database=tmp_path / "absent.db").limits().windows == ()
    assert CursorUsageReader().limits().windows == ()
    assert CursorUsageReader().limits().profile_id == ProfileId("cursor-agent")


def test_each_reader_files_the_silence_it_actually_means(tmp_path: Path) -> None:
    """Which of DEC-061's three absences a reader files is the whole value of the field.

    Asserted per reader rather than "an absence is present", because the two readers that
    publish nothing and the two that merely found nothing are the pair a single grid cell used
    to conflate -- and swapping one for the other is a change no other test in this suite can
    see. `NOT_REPORTED` is permanent and complete; `NO_READING` may resolve on the provider's
    next turn, and telling the owner to wait for the first is the failure DEC-061 names.
    """
    absent_hop = tmp_path / "no-claude-limits.json"

    assert OpenCodeUsageReader(database=tmp_path / "absent.db").limits().absence is (
        LimitsAbsence.NOT_REPORTED
    ), "opencode publishes no limits at all; that is permanent, not pending"
    assert CursorUsageReader().limits().absence is LimitsAbsence.NOT_REPORTED, (
        "cursor publishes no limits at all; that is permanent, not pending"
    )
    assert _claude_reader(tmp_path, limits=absent_hop).limits().absence is (
        LimitsAbsence.NO_READING
    ), "claude does publish limits; no hop file is 'none found', not 'none published'"
    assert (
        CodexUsageReader(sessions_root=tmp_path / "no-codex-sessions", now=lambda: LAUNCHED_AT)
        .limits()
        .absence
        is LimitsAbsence.NO_READING
    ), "codex does publish limits; no rollout on disk is 'none found', not 'none published'"


def test_a_reader_that_answers_with_windows_names_no_absence(tmp_path: Path) -> None:
    """The mirror, and the half a positive test alone would leave open.

    A reader that filed an absence beside real windows would put a phrase and a gauge on one
    row, which is a contradiction the grid has no way to render.
    """
    hop = _hop_file(
        tmp_path, {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}}
    )
    answer = _claude_reader(tmp_path, limits=hop).limits()

    assert answer.windows and answer.absence is None


def test_the_claude_variants_share_one_account_and_so_one_entry(tmp_path: Path) -> None:
    """`claude` and `claude-remote` are the same executable under a different argv.

    `domain/profiles.py` curates both to the `claude` binary, differing only by
    `--remote-control`, so they draw on one plan and one pair of rate-limit windows. An entry
    each would render the same account twice and read as two budgets.
    """
    hop = _hop_file(
        tmp_path, {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}}
    )
    readers = ProfileUsageReaders(
        (
            _claude_reader(tmp_path, limits=hop),
            CodexUsageReader(sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT),
            OpenCodeUsageReader(database=tmp_path / "absent.db"),
            CursorUsageReader(),
        )
    )

    named = [str(limits.profile_id) for limits in readers.limits()]

    assert named == ["claude", "codex", "opencode", "cursor-agent"]
    assert "claude-remote" not in named


def test_an_unreadable_source_costs_one_entry_and_never_the_screen(tmp_path: Path) -> None:
    """Total by construction, exactly as `read()` is and for the same reason."""

    class _Exploding:
        profiles = frozenset({ProfileId("codex")})
        limits_profile = ProfileId("codex")

        def read(self, query: UsageQuery) -> None:  # noqa: ARG002 - never reached here
            return None

        def limits(self) -> AgentLimits:
            raise OSError("the rollout directory went away mid-read")

    entries = ProfileUsageReaders((_Exploding(),)).limits()

    assert [str(entry.profile_id) for entry in entries] == ["codex"]
    assert entries[0].windows == ()
    assert entries[0].absence is LimitsAbsence.UNREADABLE, (
        "a reader that raised must not be indistinguishable from a provider with nothing to "
        "say: this is the one absence that names a fault, and hiding it behind an ordinary "
        "silence is how a broken host reads as a quiet one (DEC-061)"
    )


# --- the async dispatch beside the sync one ----------------------------------------------


class _AsyncLimitsReader:
    """The shape Task 1.2's RPC-backed reader takes: it answers `limits_async`, not `limits`."""

    profiles = frozenset({ProfileId("codex")})
    limits_profile = ProfileId("codex")

    def __init__(self, answer: AgentLimits | Exception, log: list[str] | None = None) -> None:
        self._answer = answer
        self._log = [] if log is None else log

    def read(self, query: UsageQuery) -> None:  # noqa: ARG002 - never reached here
        return None

    async def limits_async(self) -> AgentLimits:
        self._log.append(f"async:{self.limits_profile}")
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


class _SyncLimitsReader:
    """A file-backed reader as they all are today: `limits()` alone, and it may block."""

    profiles = frozenset({ProfileId("opencode")})
    limits_profile = ProfileId("opencode")

    def __init__(self, answer: AgentLimits | Exception, log: list[str] | None = None) -> None:
        self._answer = answer
        self._log = [] if log is None else log
        self.answered_on: str | None = None

    def read(self, query: UsageQuery) -> None:  # noqa: ARG002 - never reached here
        return None

    def limits(self) -> AgentLimits:
        self._log.append(f"sync:{self.limits_profile}")
        self.answered_on = threading.current_thread().name
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


async def test_account_limits_awaits_async_readers_and_threads_sync_ones_in_composition_order() -> (
    None
):
    """One entry per reader, in the order they were composed, whichever way each one answers.

    The sync reader's `limits()` is a filesystem sweep, so it must run off the event loop the
    caller is rendering on -- the rule `_limits_reader` already states for the whole set. The
    async reader is awaited in place. Neither shape reorders the answer.
    """
    log: list[str] = []
    first = _AsyncLimitsReader(AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)), log)
    second = _SyncLimitsReader(AgentLimits(ProfileId("opencode")), log)
    third = _AsyncLimitsReader(AgentLimits(ProfileId("cursor-agent")), log)
    third.limits_profile = ProfileId("cursor-agent")

    entries = await ProfileUsageReaders((first, second, third)).account_limits()

    assert [str(entry.profile_id) for entry in entries] == ["codex", "opencode", "cursor-agent"]
    assert entries[0].windows == (UsageWindow("week", 61.0),)
    assert sorted(log) == ["async:codex", "async:cursor-agent", "sync:opencode"]
    assert second.answered_on is not None
    assert second.answered_on != threading.current_thread().name, (
        "a sync reader sweeps the disk; it must be threaded, not run on the event loop"
    )


async def test_account_limits_asks_every_reader_at_once() -> None:
    """Red if asked in turn: several that ask a program or a server would then outlast the 8 s
    the lift pass gives the whole read, and it would lose the reading that holds a stop."""
    everyone = threading.Barrier(3, timeout=5)

    class _Waits(_SyncLimitsReader):
        def limits(self) -> AgentLimits:
            everyone.wait()
            return super().limits()

    readers = tuple(_Waits(AgentLimits(ProfileId("opencode"))) for _ in range(3))
    entries = await ProfileUsageReaders(readers).account_limits()

    assert [entry.absence for entry in entries] == [None, None, None]


async def test_antigravity_s_failure_changes_no_other_row() -> None:
    codex = AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),))
    grok = AgentLimits(ProfileId("cursor-agent"), (UsageWindow("month", 5.0),))

    def fails(*_: object) -> tuple[int, bytes, bytes]:
        raise OSError("no such program")

    reader = AgyUsageReader(locate=lambda: "/agy", run=fails)
    last = _AsyncLimitsReader(grok)
    last.limits_profile = ProfileId("cursor-agent")
    entries = await ProfileUsageReaders(
        (_AsyncLimitsReader(codex), AgyLimitsSource(lambda: "usage-command", reader), last)
    ).account_limits()

    assert entries[0] == codex and entries[2] == grok
    assert (entries[1].profile_id, entries[1].absence) == (
        ProfileId("agy"),
        LimitsAbsence.UNREADABLE,
    )


async def test_account_limits_prefers_limits_async_when_a_reader_offers_both() -> None:
    """A reader that grew an async path is awaited on it; its sync path is not threaded too."""

    class _Both(_SyncLimitsReader):
        async def limits_async(self) -> AgentLimits:
            self._log.append("async:both")
            return AgentLimits(ProfileId("opencode"), (UsageWindow("5h", 3.0),))

    log: list[str] = []
    both = _Both(AgentLimits(ProfileId("opencode")), log)

    entries = await ProfileUsageReaders((both,)).account_limits()

    assert entries == (AgentLimits(ProfileId("opencode"), (UsageWindow("5h", 3.0),)),)
    assert log == ["async:both"]


@pytest.mark.parametrize(
    "error",
    [
        OSError("the rollout directory went away mid-read"),
        ValueError("a document whose shape changed under an upgrade"),
        ZeroDivisionError("a window of zero width"),
        sqlite3.OperationalError("database is locked"),
        TimeoutError("the provider did not answer in time"),
        ProviderUnavailable("the provider's boundary is unreachable"),
        ProtocolError("the provider answered something it cannot mean"),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_account_limits_files_an_async_reader_that_raises_as_unreadable(
    error: Exception,
) -> None:
    """Exactly one `UNREADABLE` entry for the reader that failed, and its neighbours answer.

    The set is the sync path's plus the two an RPC-backed reader can raise and a file-backed
    one cannot: a timeout, and the port-level "provider would not answer" category
    (`ProtocolError` is its adapter-side subclass). Each is a fault on this host, not a
    provider that publishes nothing, and DEC-061 wants those two kept apart on the screen.
    """
    before = _SyncLimitsReader(AgentLimits(ProfileId("opencode")))
    failing = _AsyncLimitsReader(error)
    after = _AsyncLimitsReader(AgentLimits(ProfileId("cursor-agent")))
    after.limits_profile = ProfileId("cursor-agent")

    entries = await ProfileUsageReaders((before, failing, after)).account_limits()

    assert [str(entry.profile_id) for entry in entries] == ["opencode", "codex", "cursor-agent"]
    assert entries[1] == AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE)
    assert entries[0].absence is None and entries[2].absence is None


async def test_account_limits_files_a_sync_reader_that_raises_as_unreadable_too() -> None:
    """The threaded leg keeps the sync path's guarantee; a raise in the worker is one entry."""
    entries = await ProfileUsageReaders(
        (_SyncLimitsReader(OSError("the database went away mid-read")),)
    ).account_limits()

    assert entries == (AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.UNREADABLE),)


async def test_account_limits_skips_a_reader_without_a_limits_profile() -> None:
    """The same guard as `limits()`: an unlabelled reader is skipped, not given a name."""

    class _Unlabelled:
        profiles = frozenset({ProfileId("codex")})

        def read(self, query: UsageQuery) -> None:  # noqa: ARG002 - never reached here
            return None

        async def limits_async(self) -> AgentLimits:
            raise AssertionError("an unlabelled reader must never be asked")

    labelled = _AsyncLimitsReader(AgentLimits(ProfileId("codex")))

    entries = await ProfileUsageReaders((_Unlabelled(), labelled)).account_limits()

    assert entries == (AgentLimits(ProfileId("codex")),)


async def test_account_limits_lets_a_bug_inside_a_reader_surface_as_the_sync_path_does() -> None:
    """Narrowed exactly as `limits()` is: an `AttributeError` raised *inside* a reader is a bug.

    The guard covers the label read alone. Widening it to the await would swallow a real
    defect and drop the entry -- the opposite of what the `UNREADABLE` clause promises.
    """

    class _Buggy(_AsyncLimitsReader):
        async def limits_async(self) -> AgentLimits:
            raise AttributeError("'NoneType' object has no attribute 'windows'")

    with pytest.raises(AttributeError, match="no attribute 'windows'"):
        await ProfileUsageReaders((_Buggy(AgentLimits(ProfileId("codex"))),)).account_limits()


async def test_account_limits_and_the_sync_limits_answer_identically(tmp_path: Path) -> None:
    """Two dispatches, one answer: both surfaces await this one; `limits()` stays for the kit.

    Driven on the real reader set (one of them reading the hop file, one of them failing) so
    that every clause of the sync path -- order, the per-reader label, the `UNREADABLE`
    entry -- is compared rather than restated.
    """
    hop = _hop_file(
        tmp_path, {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}}
    )
    # Claude stamps `observed_at` from its clock at read time, and the two dispatches read a
    # few microseconds apart; frozen so the comparison is about the dispatch, not the clock.
    frozen = datetime.now(UTC)
    readers = ProfileUsageReaders(
        (
            ClaudeUsageReader(
                sessions_root=tmp_path / "claude-projects",
                limits_path=hop,
                now=lambda: frozen,
            ),
            CodexUsageReader(sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT),
            _SyncLimitsReader(sqlite3.OperationalError("database is locked")),
            CursorUsageReader(),
        )
    )

    threaded = await readers.account_limits()

    assert threaded == readers.limits()
    assert [str(entry.profile_id) for entry in threaded] == [
        "claude",
        "codex",
        "opencode",
        "cursor-agent",
    ]
    assert threaded[2].absence is LimitsAbsence.UNREADABLE


# --- the account-wide limits type --------------------------------------------------------


def test_agent_limits_names_the_account_it_answers_for() -> None:
    """The profile is on the type because the answer is the agent's, not a session's.

    `AgentUsage` needs no such field: it is handed back to the caller that named a session,
    so the identity is already in the caller's hand. A limits read takes no query at all, so
    a set of them would otherwise be a tuple of unlabelled percentages.
    """
    limits = AgentLimits(
        ProfileId("claude"),
        (UsageWindow("5h", 2.0), UsageWindow("week", 88.0)),
        stale_source="status line",
    )

    assert limits.profile_id == ProfileId("claude")
    assert [window.label for window in limits.windows] == ["5h", "week"]
    assert limits.stale_source == "status line"


def test_agent_limits_reuses_the_window_type_rather_than_restating_it() -> None:
    """One window type for both reads, so a session line and an account line cannot drift."""
    window = UsageWindow("5h", 2.0, resets_at=datetime.now(UTC) + timedelta(hours=3))

    assert AgentLimits(ProfileId("codex"), (window,)).windows[0] is window


def test_agent_limits_is_frozen_like_every_other_reading() -> None:
    limits = AgentLimits(ProfileId("codex"), ())

    with pytest.raises(FrozenInstanceError):
        limits.stale_source = "invented"  # type: ignore[misc]


def test_an_account_that_published_no_windows_is_representable() -> None:
    """DEC-061: absent is a first-class answer. `opencode` and `cursor-agent` are always this.

    Refusing an empty tuple here would push every reader that publishes nothing into either
    returning `None` — which this project words as "could not match", a different claim — or
    inventing a window. Both are the failure the decision names.
    """
    limits = AgentLimits(ProfileId("cursor-agent"), ())

    assert limits.windows == ()
    assert limits.stale_source is None


def test_a_borrowed_stamp_is_optional_because_only_one_reader_borrows() -> None:
    """Claude's limits come from a file this project does not own; Codex's come from its own."""
    assert AgentLimits(ProfileId("codex"), (UsageWindow("5h", 1.0),)).stale_source is None


def _written_json(path: Path, document: dict) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _touch(path: Path, moment: datetime) -> None:
    stamp = moment.timestamp()
    os.utime(path, (stamp, stamp))


def test_a_long_running_session_is_still_the_newest_write(tmp_path: Path, workspace: Path) -> None:
    """The defect this test was written for, measured on a real host on 2026-08-29.

    Codex files a rollout under the day the session *started* and keeps appending to it for as
    long as the session lives. The account read asks a question about *write recency*, so
    filtering candidates by day-directory answers with the newest file among recently-*started*
    sessions — not the newest file. On the host this was found on, the genuinely newest rollout
    (written 19:55Z) sat in the 08/27 directory because that session began two days earlier, and
    the read returned `week 54%` from a stale file while the truth on disk was `5h 34%` and
    `week 61%`. A live window was omitted and the weekly figure was seven points low, with
    nothing marking it as old — a confidently wrong number, which is the one outcome DEC-061
    rules out entirely.

    25 of the 289 rollouts on that host (8.7%) had last been written on a day other than their
    directory's, with lags reaching eight days, so this is the ordinary case for a project whose
    whole purpose is long-lived managed agent sessions.
    """
    _account_rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=1_000, window=258_400, primary=87.0, secondary=54.0)],
        at=LAUNCHED_AT + timedelta(hours=1),
        started=LAUNCHED_AT,
    )
    # Started two days earlier, still being written an hour after the other one stopped.
    _account_rollout(
        tmp_path,
        workspace,
        "bbbbbbbb-0000-4000-8000-000000000000",
        [
            _codex_token_count(
                last=2_000, window=258_400, primary=34.0, secondary=61.0, base=LAUNCHED_AT
            )
        ],
        at=LAUNCHED_AT + timedelta(hours=2),
        started=LAUNCHED_AT - timedelta(days=2),
    )

    reader = CodexUsageReader(
        sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT + timedelta(hours=3)
    )

    assert [window.used_percent for window in reader.limits().windows] == [34.0, 61.0]


def test_an_idle_host_still_reports_the_window_that_is_still_open(
    tmp_path: Path, workspace: Path
) -> None:
    """Answering nothing would be indistinguishable from a provider that publishes nothing.

    `limit_lines` drops an agent with no windows, so a Codex gone quiet for a few days would
    vanish from the block exactly as `cursor-agent` permanently does — and DEC-061 requires
    those two stay apart. The weekly window is still open and its figure is still on disk.
    """
    # Written against `LAUNCHED_AT`, which is the clock the reader below is given — so the 5h
    # window resets four hours after the rollout was written and the reader looks four days
    # later. Both instants come from one clock, so the outcome cannot depend on when the suite
    # happens to run. See `_codex_token_count`.
    _account_rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [
            _codex_token_count(
                last=1_000, window=258_400, primary=5.0, secondary=61.0, base=LAUNCHED_AT
            )
        ],
        at=LAUNCHED_AT,
        started=LAUNCHED_AT,
    )

    reader = CodexUsageReader(
        sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT + timedelta(days=4)
    )

    assert [window.label for window in reader.limits().windows] == ["week"]


def test_an_account_reading_says_when_it_was_observed(tmp_path: Path, workspace: Path) -> None:
    """Taken from the record's own timestamp: the provider's statement, not the filesystem's.

    An mtime agrees with it today and is still a filesystem attribute that a copy, a restore or
    a backup tool can move. The record is what Codex itself wrote down.
    """
    record = _codex_token_count(
        last=1_000, window=258_400, primary=5.0, secondary=61.0, base=LAUNCHED_AT
    )
    record["timestamp"] = "2026-08-27T06:30:00.500Z"
    _account_rollout(
        tmp_path, workspace, "aaaaaaaa-0000-4000-8000-000000000000", [record], at=LAUNCHED_AT
    )

    limits = CodexUsageReader(
        sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT + timedelta(hours=2)
    ).limits()

    assert limits.observed_at == datetime(2026, 8, 27, 6, 30, 0, 500_000, tzinfo=UTC)


def test_a_rollout_with_no_accounting_record_answers_empty_for_the_account_too(
    tmp_path: Path, workspace: Path
) -> None:
    """A session that has opened its rollout but not yet taken a turn writes no `token_count`."""
    _account_rollout(
        tmp_path, workspace, "aaaaaaaa-0000-4000-8000-000000000000", [], at=LAUNCHED_AT
    )

    limits = CodexUsageReader(
        sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT
    ).limits()

    assert limits.windows == ()
    assert limits.observed_at is None


@pytest.mark.parametrize("poison", ["1e400", "-1e400"])
def test_an_infinite_number_in_a_provider_file_costs_no_screen(
    tmp_path: Path, workspace: Path, poison: str
) -> None:
    """`json.loads("1e400")` is `inf` — strictly valid JSON, and `int(inf)` is an OverflowError.

    `OverflowError` is an `ArithmeticError`, not a `ValueError`, so it escaped the catch set
    that makes these readers total. The account read calls *every* reader on every render of
    the limits block, so one poisoned file anywhere on the host took out the whole block rather
    than one session's line — which is why this is worth a guard at the conversion itself and
    not only a wider `except`.
    """
    raw = (
        '{"type":"event_msg","payload":{"type":"token_count",'
        '"info":{"last_token_usage":{"total_tokens":' + poison + "},"
        '"model_context_window":' + poison + "},"
        '"rate_limits":{"primary":{"used_percent":5.0,"window_minutes":' + poison + ","
        '"resets_at":1787341653}}}}'
    )
    path = (
        tmp_path
        / "codex-sessions"
        / f"{LAUNCHED_AT:%Y}"
        / f"{LAUNCHED_AT:%m}"
        / f"{LAUNCHED_AT:%d}"
        / "rollout-2026-08-27T06-05-00-aaaaaaaa-0000-4000-8000-000000000000.jsonl"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"type":"session_meta","payload":{"cwd":"'
        + str(workspace.resolve())
        + '"}}\n'
        + raw
        + "\n",
        encoding="utf-8",
    )

    reader = CodexUsageReader(sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT)

    assert reader.limits().windows == ()
    assert reader.read(_query("codex", workspace)) is not None


def test_a_reader_missing_its_profile_label_costs_no_screen_either() -> None:
    """`ProfileUsageReaders` takes `Iterable[object]` with no protocol, so this is reachable.

    The label used to be read *outside* the try that makes this total, so a reader without one
    raised straight through the boundary the docstring promises never raises.
    """

    class _Unlabelled:
        profiles = frozenset({ProfileId("codex")})

        def read(self, query: UsageQuery) -> None:  # noqa: ARG002 - never reached here
            return None

        def limits(self) -> AgentLimits:
            return AgentLimits(ProfileId("codex"))

    assert ProfileUsageReaders((_Unlabelled(),)).limits() == ()


def test_the_provenance_fields_must_be_named() -> None:
    """Positional construction is how a field inserted mid-dataclass silently miscompiles.

    Measured during this stage: `observed_at` was added between `windows` and `stale_source`,
    and one of the two callers still passing three positional arguments put the stale-source
    string into the timestamp field and left the provenance stamp `None` — so a figure this
    project cannot vouch for rendered as though it had been measured here. The payload stays
    positional because it is the answer; the two fields *about* the answer are keyword-only, so
    the next field added between them cannot shift anything.
    """
    with pytest.raises(TypeError):
        AgentLimits(ProfileId("claude"), (UsageWindow("5h", 2.0),), "status line")  # type: ignore[misc]


def test_a_session_running_since_the_measured_worst_case_is_still_reached(
    tmp_path: Path, workspace: Path
) -> None:
    """Eight days: the largest start-to-last-write gap across 289 rollouts on the real host.

    Deliberately a literal rather than `_ACCOUNT_ROLLOUT_DAYS - 1`. The first version of this
    test derived its fixture from the constant, so shrinking the bound shrank the fixture with
    it and the test stayed green against the exact mutation it was written to catch — a test
    that measures the code against itself. The eight comes from outside the code, which is the
    only place a bound's justification can come from.

    Nine directories, one per day, with the newest write in the oldest: a session begun eight
    days ago and still running, which is what a long-lived managed agent session is.
    """
    _account_rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [
            _codex_token_count(
                last=1_000, window=258_400, primary=34.0, secondary=61.0, base=LAUNCHED_AT
            )
        ],
        at=LAUNCHED_AT + timedelta(hours=2),
        started=LAUNCHED_AT - timedelta(days=8),
    )
    for offset in range(8):
        _account_rollout(
            tmp_path,
            workspace,
            f"bbbbbbbb-0000-4000-8000-{offset:012d}",
            [_codex_token_count(last=2_000, window=258_400, primary=87.0, secondary=54.0)],
            at=LAUNCHED_AT + timedelta(hours=1),
            started=LAUNCHED_AT - timedelta(days=offset),
        )

    reader = CodexUsageReader(
        sessions_root=tmp_path / "codex-sessions", now=lambda: LAUNCHED_AT + timedelta(hours=3)
    )

    assert [window.used_percent for window in reader.limits().windows] == [34.0, 61.0]


def test_the_directory_bound_is_wide_enough_for_the_measured_worst_case() -> None:
    """Eight days was the largest start-to-last-write gap across 289 real rollouts.

    Stated as a check rather than a comment because the bound's justification is a measurement,
    and a measurement that lives only in prose stops being checked the first time someone tunes
    the constant down to make a slow test faster.
    """
    assert _ACCOUNT_ROLLOUT_DAYS >= 8


def test_an_unmatched_claude_session_is_unmatched_even_when_the_account_answers(
    tmp_path: Path, workspace: Path
) -> None:
    """Account windows used to keep a sessionless reading alive, because the detail drew them.

    They render in their own block now, so a session whose transcript was not found has nothing
    session-shaped to say and the honest answer is `None` — which presentation words as "no
    conversation matched yet", the sentence that invites the owner to look again. Returning a
    reading carrying only account windows would instead have produced a session line with
    nothing in it.
    """
    hop = _hop_file(
        tmp_path, {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}}
    )

    assert _claude_reader(tmp_path, limits=hop).read(_query("claude", workspace)) is None
    # The account read is untouched by that: same hop file, still answering.
    assert _claude_reader(tmp_path, limits=hop).limits().windows != ()


def test_a_matched_transcript_with_no_turn_yet_is_not_reported_as_publishing_nothing(
    tmp_path: Path, workspace: Path
) -> None:
    """The most likely moment to open a session detail: launched, prompted, still thinking.

    A Claude transcript exists from the first message, but `_claude_context` finds no assistant
    turn to total until the agent answers. That state is *temporary* and resolves on the next
    turn, so it must not reach the sentence presentation reserves for a provider that publishes
    nothing at all -- which is what a reading carrying only account windows now does, because
    `usage_lines` no longer has a windows-shaped branch to catch it.
    """
    hop = _hop_file(
        tmp_path, {"five_hour": {"used_percentage": 2, "resets_at": _epoch_in(hours=3)}}
    )
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [{"type": "user", "message": {"role": "user", "content": "do the thing"}}],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    assert _claude_reader(tmp_path, limits=hop).read(_query("claude", workspace)) is None


# --- the declared Claude ceiling ----------------------------------------------------------


def test_a_declared_ceiling_turns_claudes_bare_count_into_a_share(
    tmp_path: Path, workspace: Path
) -> None:
    """The owner's number, carried into the reading -- never derived from anything on disk.

    `_claude_context` totals the four token classes and has no window to divide by, which is
    why Claude's line was a bare count. The ceiling arrives from `config`, where the owner
    stated it, and the reader applies it without inspecting a model name (DEC-061).
    """
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(248_449)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects",
        limits_path=tmp_path / "absent-limits.json",
        context_window=1_000_000,
        context_window_stated=True,
    ).read(_query("claude", workspace))

    assert usage is not None and usage.context is not None
    assert usage.context.limit_tokens == 1_000_000
    assert usage.context.used_fraction == pytest.approx(0.25, abs=0.01)
    # And it is marked as the owner's statement, not as something this service measured.
    assert usage.context.limit_declared is True


def test_a_reader_given_no_ceiling_still_answers_a_bare_count(
    tmp_path: Path, workspace: Path
) -> None:
    """Absent stays a first-class answer: no ceiling means no percentage, not a guessed one."""
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(1_000)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = _claude_reader(tmp_path).read(_query("claude", workspace))

    assert usage is not None and usage.context is not None
    assert usage.context.limit_tokens is None
    assert usage.context.used_fraction is None


def test_codex_still_takes_its_window_from_the_provider_not_the_config(
    tmp_path: Path, workspace: Path
) -> None:
    """Codex publishes its own window, so a declared ceiling has no business reaching it.

    The declaration exists because Claude publishes nothing. Applying it to a provider that
    does would replace a measured number with a stated one, which is the inversion of the rule
    it was added under.
    """
    _rollout(
        tmp_path,
        workspace,
        "aaaaaaaa-0000-4000-8000-000000000000",
        [_codex_token_count(last=24_349, window=258_400, primary=2.0, secondary=0.0)],
    )

    usage = CodexUsageReader(sessions_root=tmp_path / "codex-sessions").read(
        _query("codex", workspace)
    )

    assert usage is not None and usage.context is not None
    assert usage.context.limit_tokens == 258_400
    assert usage.context.limit_declared is False, "codex publishes its window; nothing declared it"


def test_the_default_reader_set_carries_the_ceiling_it_was_built_with() -> None:
    """Composed once per process, so the figure a screen renders is the one the config states."""
    readers = ProfileUsageReaders(context_window=123_456)

    claude = next(r for r in readers._readers if isinstance(r, ClaudeUsageReader))

    assert claude._context_window == 123_456


def test_a_defaulted_ceiling_is_not_credited_to_the_owner(tmp_path: Path, workspace: Path) -> None:
    """A host that stated nothing still gets a ceiling -- the project's, not the owner's.

    `bootstrap` passes `config.claude_context_window` unconditionally, and it is the module
    default when the config states no key. Marking that "declared" would credit the owner with a
    statement they never made, which is the same misattribution DEC-061 forbids from the other
    direction. The percentage is still shown -- it is the best available -- but it is not
    presented as anyone's assertion.
    """
    transcript = _written(
        _transcript_dir(tmp_path, workspace) / "11111111-1111-4111-8111-111111111111.jsonl",
        [_claude_turn(100_000)],
    )
    _touch(transcript, LAUNCHED_AT + timedelta(minutes=5))

    usage = ClaudeUsageReader(
        sessions_root=tmp_path / "claude-projects",
        limits_path=tmp_path / "absent-limits.json",
        context_window=1_000_000,
        context_window_stated=False,
    ).read(_query("claude", workspace))

    assert usage is not None and usage.context is not None
    assert usage.context.limit_tokens == 1_000_000
    assert usage.context.limit_declared is False


def test_the_default_reader_set_files_codex_under_the_account_reader() -> None:
    """Codex's member asks the app server (Task 1.2), with the rollout file behind it."""
    from remote_agents.adapters.agents.codex.account_limits import CodexAccountLimitsReader

    codex = [
        reader
        for reader in ProfileUsageReaders()._readers
        if ProfileId("codex") in reader.profiles  # type: ignore[attr-defined]
    ]
    assert len(codex) == 1
    assert isinstance(codex[0], CodexAccountLimitsReader)


async def test_closing_the_reader_set_reaches_every_reader_that_has_aclose_codex_included() -> None:
    """`aclose()` is total over readers that own nothing, and reaches every one that does."""

    class _Closable:
        profiles = frozenset({ProfileId("codex")})
        limits_profile = ProfileId("codex")
        closed = 0

        def limits(self) -> AgentLimits:
            return AgentLimits(self.limits_profile, absence=LimitsAbsence.NO_READING)

        async def aclose(self) -> None:
            self.closed += 1

    class _Plain:
        profiles = frozenset({ProfileId("claude")})
        limits_profile = ProfileId("claude")

        def limits(self) -> AgentLimits:
            return AgentLimits(self.limits_profile, absence=LimitsAbsence.NO_READING)

    closable = _Closable()
    await ProfileUsageReaders(readers=(_Plain(), closable, _Closable())).aclose()
    assert closable.closed == 1


@pytest.mark.parametrize(
    ("ahead", "readable"),
    [pytest.param(30, True, id="within-tolerance"), pytest.param(600, False, id="far-future")],
)
def test_claude_limits_recorded_in_the_future_are_read_only_within_a_tolerance(
    tmp_path: Path, ahead: int, readable: bool
) -> None:
    """A recording from the future is a wrong clock somewhere, and would otherwise stay fresh."""
    hop = _hop_file(tmp_path, recorded_at=datetime.now(UTC) + timedelta(seconds=ahead))

    limits = _claude_reader(tmp_path, limits=hop).limits()

    assert bool(limits.windows) is readable
    assert (limits.absence is None) is readable


# --- the Claude limits source: one switch, two readers (sub-plan 01, Task 3.3) --------------


class _StampedReader:
    """A limits reader answering one fixed stamp, counting how often it was asked."""

    profiles = frozenset({ProfileId("claude")})
    limits_profile = ProfileId("claude")

    def __init__(self, stamp: str | None) -> None:
        self.stamp = stamp
        self.calls = 0
        self.queries: list[UsageQuery] = []

    def limits(self) -> AgentLimits:
        self.calls += 1
        return AgentLimits(self.limits_profile, (UsageWindow("5h", 1.0),), stale_source=self.stamp)

    def read(self, query: UsageQuery) -> AgentUsage | None:
        self.queries.append(query)
        return AgentUsage(observed_at=LAUNCHED_AT)


def _limits_source(switch):
    from remote_agents.adapters.agents.claude.limits_source import ClaudeLimitsSource

    api = _StampedReader("usage API")
    hop = _StampedReader("status line")
    return ClaudeLimitsSource(switch, api, hop), api, hop


def test_claude_limits_source_routes_by_the_switch_on_every_read() -> None:
    """The file is consulted per read, so flipping it needs no restart and no recomposition."""
    value = ["status-line"]
    source, api, hop = _limits_source(lambda: value[0])

    assert source.limits().stale_source == "status line"
    value[0] = "usage-api"
    assert source.limits().stale_source == "usage API"
    value[0] = "status-line"
    assert source.limits().stale_source == "status line"
    assert (api.calls, hop.calls) == (1, 2)


def test_claude_limits_source_routes_to_the_hop_when_the_switch_cannot_be_read() -> None:
    """A switch that raises, or answers a value outside the set, is the default: the hop."""

    def broken() -> str:
        raise OSError("config unreadable")

    for switch in (broken, lambda: "something-else", lambda: ""):
        source, api, hop = _limits_source(switch)
        assert source.limits().stale_source == "status line"
        assert api.calls == 0


def test_claude_limits_source_delegates_session_reads_to_the_hop_reader(tmp_path: Path) -> None:
    source, api, hop = _limits_source(lambda: "usage-api")
    query = _query("claude", tmp_path)

    assert source.read(query) == AgentUsage(observed_at=LAUNCHED_AT)
    assert hop.queries == [query]
    assert api.queries == []


def test_claude_limits_source_is_filed_under_claude_like_the_readers_it_fronts() -> None:
    source, _api, _hop = _limits_source(lambda: "status-line")

    assert source.profiles == frozenset({ProfileId("claude")})
    assert source.limits_profile == ProfileId("claude")


def test_opencode_v2_one_malformed_row_does_not_lose_the_reading(tmp_path, workspace):
    """BL-159: the newest row is a placeholder often enough; a broken one must cost one row."""
    database = tmp_path / "opencode.db"
    connection = sqlite3.connect(database)
    connection.executescript(
        "CREATE TABLE session_v2 (id TEXT, directory TEXT, parent_id TEXT);"
        "CREATE TABLE session_message (session_id TEXT, type TEXT, time_created INTEGER,"
        " seq INTEGER, data TEXT);"
    )
    root = "ses_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    connection.execute("INSERT INTO session_v2 VALUES (?, ?, NULL)", (root, str(workspace)))
    counts = {"input": 7, "output": 3, "reasoning": 0, "cache": {"read": 0, "write": 0}}
    connection.execute(
        "INSERT INTO session_message VALUES (?, 'assistant', 2, 1, ?)",
        (root, json.dumps({"tokens": counts})),
    )
    connection.execute(
        "INSERT INTO session_message VALUES (?, 'assistant', 3, 0, ?)",
        (root, "{not json"),
    )
    connection.commit()
    connection.close()

    usage = OpenCodeUsageReader(database=database).read(
        UsageQuery(
            ProfileId("opencode"),
            workspace,
            LAUNCHED_AT,
            session_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        )
    )

    assert usage.context.used_tokens == 10
