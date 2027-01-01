"""An agent's last answer is read for a session that runs, cut to a surface's bounds from its end,
and each way there is none says which."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from remote_agents.application.last_answer import LastAnswers
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.last_answer import AnswerState, LastAnswer

_READS = ProfileId("codex")
_MARKER = "zq-answer-77"


def _record(profile: ProfileId = _READS, state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        SessionId.new(),
        ProjectId("project"),
        profile,
        SessionDisplayIdentity("project", str(profile), "regular", 1),
        state,
        datetime.now(UTC),
    )


class _Store:
    def __init__(self, *records: SessionRecord) -> None:
        self._records = {record.session_id: record for record in records}

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self._records.get(session_id)


class _Reader:
    def __init__(self, answer: LastAnswer | Exception | None = None) -> None:
        self.answer = answer
        self.asked: list[SessionId] = []

    async def read(self, session_id: SessionId) -> LastAnswer:
        self.asked.append(session_id)
        if self.answer is None:
            await asyncio.sleep(30)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def _read(answer, *, max_lines: int = 500, max_bytes: int = 128 * 1024, record=None, **more):
    record = record or _record()
    reader = _Reader(answer)
    answers = LastAnswers(_Store(record), {_READS: reader}, **more)
    shown = await answers.read(record.session_id, max_lines=max_lines, max_bytes=max_bytes)
    return shown, reader


async def test_an_answer_is_shown_whole_with_its_controls_removed() -> None:
    shown, _ = await _read(LastAnswer.of("Done.\n\x1b[31mred\x1b[0m\tcell\x07\nÜmlaut 日本\n"))
    assert shown.state is AnswerState.ANSWERED
    assert shown.text == "Done.\nred     cell\nÜmlaut 日本"
    assert shown.truncated is False


async def test_a_long_answer_keeps_its_end_by_lines() -> None:
    shown, _ = await _read(
        LastAnswer.of("\n".join(f"line {number}" for number in range(700))), max_lines=500
    )
    lines = shown.text.split("\n")
    assert (lines[0], lines[-1], len(lines)) == ("line 200", "line 699", 500)
    assert shown.truncated is True


async def test_a_long_answer_keeps_its_end_by_bytes_and_cuts_no_letter() -> None:
    shown, _ = await _read(LastAnswer.of("é" * 100 + "the end"), max_bytes=20)
    # 13 bytes are left for two-byte letters: six whole ones.
    assert shown.text == "é" * 6 + "the end"
    assert shown.truncated is True


async def test_an_answer_that_fills_the_bounds_exactly_is_not_cut() -> None:
    shown, _ = await _read(LastAnswer.of("one\ntwo\n"), max_lines=2)
    assert (shown.text, shown.truncated) == ("one\ntwo", False)


@pytest.mark.parametrize("separator", ["\u2028", "\x0c", "\r\n"])
async def test_a_line_break_of_another_kind_never_costs_the_end(separator: str) -> None:
    shown, _ = await _read(
        LastAnswer.of(separator.join(str(number) for number in range(9))), max_lines=3
    )
    assert shown.text == "6\n7\n8"


async def test_letters_no_encoder_carries_and_a_nul_do_not_lose_the_answer() -> None:
    shown, _ = await _read(LastAnswer.of("a\x00b \ud800 c"))
    assert shown.text == "ab � c"


@pytest.mark.parametrize("text", ["", " \n\t\n", "\x1b[0m"])
async def test_an_answer_with_no_word_is_none(text: str) -> None:
    shown, _ = await _read(LastAnswer.of(text))
    assert shown.state is AnswerState.NONE


@pytest.mark.parametrize("state", [AnswerState.NONE, AnswerState.UNREACHABLE, AnswerState.UNPROVEN])
async def test_each_reason_reaches_the_surface_as_it_is(state: AnswerState) -> None:
    shown, _ = await _read(LastAnswer.without(state))
    assert (shown.state, shown.text, shown.truncated) == (state, "", False)


async def test_a_reader_that_fails_is_unreachable_and_its_words_stay_out_of_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    shown, _ = await _read(RuntimeError(f"could not parse {_MARKER}"))
    assert shown.state is AnswerState.UNREACHABLE
    assert _MARKER not in caplog.text


async def test_a_reader_that_does_not_answer_is_unreachable_in_time() -> None:
    shown, _ = await _read(None, bound=0.05)
    assert shown.state is AnswerState.UNREACHABLE


async def test_only_a_running_session_is_read() -> None:
    """Of one that ended, no pane shows a conversation."""
    shown, reader = await _read(
        LastAnswer.of(_MARKER), record=_record(state=SessionState.PRESERVED)
    )
    assert shown.state is AnswerState.UNPROVEN
    assert reader.asked == []


async def test_a_session_that_is_gone_or_of_an_agent_without_a_reader_is_not_read() -> None:
    other = _record(ProfileId("claude"))
    reader = _Reader(LastAnswer.of(_MARKER))
    answers = LastAnswers(_Store(other), {_READS: reader})
    assert answers.reads(_READS) is True
    assert answers.reads(other.profile_id) is False
    for session in (other.session_id, SessionId.new()):
        shown = await answers.read(session, max_lines=5, max_bytes=50)
        assert shown.state is AnswerState.UNPROVEN
    assert reader.asked == []


async def test_neither_result_says_its_words_when_it_is_printed() -> None:
    shown, _ = await _read(LastAnswer.of(_MARKER))
    assert shown.text == _MARKER
    assert _MARKER not in repr(shown) + repr(LastAnswer.of(_MARKER))


def test_a_reason_is_never_an_answer() -> None:
    with pytest.raises(ValueError):
        LastAnswer.without(AnswerState.ANSWERED)
