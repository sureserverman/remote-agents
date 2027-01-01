from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_screens import card_buttons, named
from fake_telegram import FakeChat

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.inspection import inspect_capture
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.last_answer import (
    LAST_ANSWER_LABEL,
    READ_FROM_SCREEN,
    LastAnswers,
    no_answer_sentence,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.last_answer import AnswerState, LastAnswer


def test_clean_bounded_text_is_returned_inline_with_redaction_notice() -> None:
    result = inspect_capture(b"hello secret-token\n", redactions=("secret-token",))

    assert result.kind == "text"
    assert result.text == "hello [REDACTED]"
    assert result.redacted is True


def test_oversized_utf8_text_becomes_a_text_attachment() -> None:
    result = inspect_capture(("x" * 30).encode(), telegram_limit=20)

    assert result.kind == "attachment"
    assert result.attachment == b"x" * 30
    assert result.filename == "session-output.txt"


def test_truncation_notice_never_pushes_inline_text_beyond_telegram_limit() -> None:
    # The first 500 sanitized lines contain exactly 4,096 UTF-16 code units. A
    # 501st line makes the output truncated, so its notice must not overflow an
    # otherwise full Telegram message.
    raw = ("x" * 104 + "\n" + ("x" * 7 + "\n") * 498 + "x" * 7 + "\nignored").encode()

    result = inspect_capture(raw)

    assert result.truncated is True
    assert result.kind == "attachment"
    assert result.text == "Output is attached as UTF-8 text. Output was truncated."


def test_binary_output_is_refused_without_an_attachment() -> None:
    result = inspect_capture(b"safe\x00binary")

    assert result.kind == "refused"
    assert result.attachment is None
    assert "binary" in result.text


def test_tab_separated_output_keeps_its_columns_on_this_surface_too() -> None:
    """The sanitizer fix is shared, so the bot gained it without a change of its own.

    Asserted here rather than only at the port, because "both surfaces" is the claim and a
    port-level test cannot show that this adapter still routes through the shared function.
    """
    result = inspect_capture(b"col1\tcol2\nname\tvalue")

    assert result.kind == "text"
    assert result.text == "col1    col2\nname    value"


def test_output_that_its_markup_makes_too_long_is_attached() -> None:
    """Telegram is sent `<` as four characters, and refuses the message whole."""
    result = inspect_capture(b'<"' * 1000)

    assert result.kind == "attachment"
    assert result.attachment == b'<"' * 1000


# --- Last answer ------------------------------------------------------------------------------

_SCREEN = "what the pane shows"
_AGENTS = [str(each.profile_id) for each in provider_descriptors()]
_ASKED = [str(each.profile_id) for each in provider_descriptors() if each.last_answer]


class _Sessions(SessionUseCaseDouble):
    def __init__(self, agent: str, state: SessionState = SessionState.RUNNING) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("editor"),
            ProfileId(agent),
            SessionDisplayIdentity("Editor", agent, "regular", 1),
            state,
            datetime.now(UTC),
        )

    async def get(self, _session_id) -> SessionRecord:
        return self.record

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)


class _Reader:
    def __init__(self, answer: LastAnswer) -> None:
        self.answer, self.asked = answer, 0

    async def read(self, _session_id) -> LastAnswer:
        self.asked += 1
        return self.answer


async def _card(
    sessions: _Sessions, reader: _Reader | None, screen: str = _SCREEN
) -> tuple[FakeChat, PrivateBotBoundary, int]:
    async def capture(_session_id) -> str:
        return screen

    readers = {} if reader is None else {sessions.record.profile_id: reader}
    backend = backend_for(
        sessions=sessions,
        capture=capture,
        last_answers=LastAnswers(sessions, readers),  # type: ignore[arg-type]
    )
    chat = FakeChat()
    boundary = build_private_bot(chat.owner_id, chat.chat_id, backend=backend)
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    detail = next(data for label, data in named(chat.messages[anchor]).items() if "Editor" in label)
    await boundary.callback(chat.press(detail), None)
    return chat, boundary, anchor


async def _pressed(sessions: _Sessions, reader: _Reader | None, screen: str = _SCREEN):
    """The chat after one press of Last answer, the message it drew and the words of it."""
    chat, boundary, anchor = await _card(sessions, reader, screen)
    buttons = await card_buttons(chat, boundary, anchor)
    await boundary.callback(chat.press(buttons[LAST_ANSWER_LABEL]), None)
    drawn = chat.messages[anchor]
    return chat, boundary, drawn, html.unescape(re.sub(r"<[^>]+>", "", drawn.text))


@pytest.mark.parametrize("agent", _AGENTS)
async def test_last_answer_is_behind_more_for_every_agent_and_not_on_the_card(agent: str) -> None:
    chat, boundary, anchor = await _card(_Sessions(agent), None)
    assert LAST_ANSWER_LABEL not in named(chat.messages[anchor])

    await card_buttons(chat, boundary, anchor)

    assert LAST_ANSWER_LABEL in named(chat.messages[anchor])


async def test_a_session_that_does_not_run_offers_no_last_answer() -> None:
    chat, boundary, anchor = await _card(_Sessions("codex", SessionState.PRESERVED), None)

    assert LAST_ANSWER_LABEL not in await card_buttons(chat, boundary, anchor)


async def test_a_press_after_the_session_stopped_shows_the_card_as_it_is_now() -> None:
    sessions, reader = _Sessions("codex"), _Reader(LastAnswer.of("said"))
    chat, boundary, anchor = await _card(sessions, reader)
    buttons = await card_buttons(chat, boundary, anchor)
    sessions.record = replace(sessions.record, state=SessionState.PRESERVED)

    await boundary.callback(chat.press(buttons[LAST_ANSWER_LABEL]), None)

    assert reader.asked == 0
    assert html.escape(STALE) in chat.messages[anchor].text or STALE in chat.messages[anchor].text


@pytest.mark.parametrize("agent", _ASKED)
async def test_one_press_sends_the_answer_escaped_and_with_a_way_back(agent: str) -> None:
    reader = _Reader(LastAnswer.of("Use `a < b` & <b>this</b>."))

    chat, _boundary, drawn, words = await _pressed(_Sessions(agent), reader)

    assert reader.asked == 1
    assert "<pre>Use `a &lt; b` &amp; &lt;b&gt;this&lt;/b&gt;.</pre>" in drawn.text
    assert "Last answer · #1 Editor" in words
    assert _SCREEN not in words
    assert list(named(drawn)) == ["#1 Editor"]
    assert not [sent for sent in chat.messages.values() if sent.document]


async def test_an_answer_past_the_message_is_attached_with_its_end_and_says_it_is_cut() -> None:
    lines = [f"line {number} of the answer" for number in range(1, 601)]
    reader = _Reader(LastAnswer.of("\n".join(lines)))

    chat, boundary, drawn, words = await _pressed(_Sessions("codex"), reader)

    assert "attached" in words and "The beginning of this answer is cut." in words
    (sent,) = [each for each in chat.messages.values() if each.document]
    said, *kept = sent.document.decode().splitlines()
    assert said == "[The beginning of this answer is cut.]"
    assert kept == lines[-500:]
    assert sent.filename == "last-answer.txt" and sent.protect_content

    await boundary.sessions_command(chat.message_update("/sessions"), None)
    await boundary.callback(chat.press(next(iter(named(drawn).values()))), None)
    await boundary.callback(chat.press(named(drawn)["Sessions"]), None)
    assert not [each for each in chat.messages.values() if each.document]


async def test_an_answer_cut_short_enough_for_the_message_says_so_above_its_end() -> None:
    reader = _Reader(LastAnswer.of("\n".join(["first", *["x"] * 499, "last"])))

    _chat, _boundary, drawn, words = await _pressed(_Sessions("codex"), reader)

    assert "<pre>[The beginning of this answer is cut.]\nx\n" in drawn.text
    assert words.rstrip().endswith("last") and "first" not in words


@pytest.mark.parametrize("agent", sorted(set(_AGENTS) - set(_ASKED)))
async def test_an_agent_that_cannot_be_asked_shows_its_screen_and_says_so(agent: str) -> None:
    _chat, _boundary, drawn, words = await _pressed(_Sessions(agent), None)

    assert words.splitlines() == ["💬 Last answer · #1 Editor", READ_FROM_SCREEN, _SCREEN]
    assert f"<pre>{_SCREEN}</pre>" in drawn.text


async def test_a_long_screen_is_attached_and_the_message_still_says_what_it_is() -> None:
    chat, _boundary, _drawn, words = await _pressed(_Sessions("claude"), None, "<" * 2000)

    assert READ_FROM_SCREEN in words and "attached" in words
    (sent,) = [each for each in chat.messages.values() if each.document]
    assert sent.document == b"<" * 2000 and sent.filename == "session-output.txt"


@pytest.mark.parametrize("state", [AnswerState.NONE, AnswerState.UNREACHABLE, AnswerState.UNPROVEN])
async def test_each_reason_for_no_answer_has_its_own_words(state: AnswerState) -> None:
    reader = _Reader(LastAnswer.without(state))

    chat, boundary, drawn, words = await _pressed(_Sessions("codex"), reader)

    assert words.splitlines()[1:] == [no_answer_sentence(state)]
    buttons = named(drawn)
    assert ("Inspect" in buttons) is (state is not AnswerState.NONE)
    if state is not AnswerState.NONE:
        await boundary.callback(chat.press(buttons["Inspect"]), None)
        assert _SCREEN in drawn.text


async def test_the_answer_is_not_sent_again_when_the_screen_moves_down() -> None:
    """It goes to Telegram on a press alone."""
    chat, boundary, drawn, _words = await _pressed(
        _Sessions("codex"), _Reader(LastAnswer.of("said"))
    )

    await boundary.view.move_to_bottom(chat.bot)

    assert [each.message_id for each in chat.messages.values() if "said" in each.text] == [
        drawn.message_id
    ]
