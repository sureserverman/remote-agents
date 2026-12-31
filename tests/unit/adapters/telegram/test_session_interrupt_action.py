"""The bot's Interrupt button: offered only for a verified running turn, pressed once.

The row shares the stops' row and comes first, because an interrupt keeps the session. A
press calls the use case once and answers with the shared outcome sentence; nothing is
stopped.
"""

from __future__ import annotations

from datetime import UTC, datetime
from html import unescape

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_actions import InterruptOutcome, interrupt_sentence
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

OWNER = 7
CHAT = 11

#: What the running turn's marker says. The identity every interrupt is bound to.
TURN_STARTED = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("p" * 24),
        ProfileId("opencode"),
        SessionDisplayIdentity("Demo", "OpenCode", "regular", 1),
        state,
        datetime(2026, 12, 16, tzinfo=UTC),
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(
        self,
        record: SessionRecord | None = None,
        *,
        working: bool | None = True,
        outcome: InterruptOutcome = InterruptOutcome.INTERRUPTED,
    ) -> None:
        self.record = record or _record()
        self.working_value = working
        self.outcome = outcome
        self.interrupts: list[SessionId] = []
        self.bound_to: list[object | None] = []

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def working(self, _session_id):
        return self.working_value

    async def running_turn(self, _session_id):
        return TURN_STARTED if self.working_value is True else None

    async def interrupt(self, session_id, *, expected_started_at=None):
        self.interrupts.append(session_id)
        self.bound_to.append(expected_started_at)
        return self.outcome


def _boundary(sessions: _Sessions):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(sessions=sessions),  # type: ignore[arg-type]
        profiles=(ProfileAvailability("opencode", True, None),),
    )


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unmarked(unpadded(button.text)) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(f"no {label!r} button in {_labels(message)}")


async def _detail(chat: FakeChat, boundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Demo")), None)
    return anchor


async def _more(chat: FakeChat, boundary) -> int:
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "More")), None)
    return anchor


async def test_a_verified_running_turn_offers_interrupt_before_the_stops() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions())

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Interrupt" in labels
    stop = next(index for index, label in enumerate(labels) if "Stop and close" in label)
    assert labels.index("Interrupt") < stop, "an interrupt sits before the stop it is not"


async def test_an_idle_unknown_or_stopped_session_offers_no_interrupt() -> None:
    for sessions in (
        _Sessions(working=False),
        _Sessions(working=None),
        _Sessions(record=_record(SessionState.PRESERVED)),
    ):
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        anchor = await _detail(chat, _boundary(sessions))
        assert "Interrupt" not in _labels(chat.messages[anchor]), sessions
        assert sessions.interrupts == []


async def test_a_press_interrupts_once_and_says_what_the_provider_confirmed() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions()
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Interrupt")

    await boundary.callback(chat.press(token), None)

    assert sessions.interrupts == [sessions.record.session_id]
    assert sessions.bound_to == [TURN_STARTED], "the press carries the turn it showed"
    said = unescape(chat.messages[anchor].text)
    assert interrupt_sentence(InterruptOutcome.INTERRUPTED) in said
    assert sessions.record.state is SessionState.RUNNING, "an interrupt is not a stop"


async def test_an_unconfirmed_interrupt_is_not_reported_as_one() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(outcome=InterruptOutcome.UNAVAILABLE)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Interrupt")), None)

    said = unescape(chat.messages[anchor].text)
    assert interrupt_sentence(InterruptOutcome.UNAVAILABLE) in said
    assert sessions.interrupts, "the provider was asked"


async def test_a_second_press_cannot_interrupt_again_after_the_turn_ends() -> None:
    """A replayed token is claimed once; the next render simply has no row to press."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions()
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Interrupt")

    await boundary.callback(chat.press(token), None)
    sessions.working_value = False
    await boundary.callback(chat.press(_token(chat.messages[anchor], "#1 Demo")), None)

    assert "Interrupt" not in _labels(chat.messages[anchor])
    assert len(sessions.interrupts) == 1


# --- Interrupt all ---------------------------------------------------------------------------


def _family_sessions(
    *,
    working: bool | None = True,
    family: bool | None = True,
    count: int | None = 3,
    record: SessionRecord | None = None,
) -> _Sessions:
    sessions = _Sessions(record=record, working=working)
    sessions.family_work = family
    sessions.family_count = count
    sessions.family_calls = []
    sessions.family_expected = []
    return sessions


async def _with_family(sessions):
    async def at_work(_session_id):
        if sessions.family_work is True:
            return True
        return sessions.family_work

    async def family_at_work(_session_id):
        if sessions.family_work is True:
            return ("ses_family",)
        return () if sessions.family_work is False else None

    async def interrupt_all(session_id, *, expected=None):
        sessions.family_calls.append(session_id)
        sessions.family_expected.append(expected)
        return sessions.family_count

    sessions.at_work = at_work  # type: ignore[method-assign]
    sessions.family_at_work = family_at_work  # type: ignore[method-assign]
    sessions.interrupt_all = interrupt_all  # type: ignore[method-assign]
    return sessions


async def test_interrupt_all_is_offered_when_the_family_works_even_if_the_turn_ended() -> None:
    from remote_agents.application.session_actions import (
        INTERRUPT_ALL_LABEL,
        interrupt_all_sentence,
    )

    sessions = await _with_family(_family_sessions(working=False, family=True))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(sessions)
    anchor = await _more(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert INTERRUPT_ALL_LABEL in labels
    assert "Interrupt" not in labels, "the own turn ended, but Interrupt all is still offered"

    await boundary.callback(chat.press(_token(chat.messages[anchor], INTERRUPT_ALL_LABEL)), None)
    assert sessions.family_calls == [sessions.record.session_id]
    assert sessions.family_expected == [("ses_family",)]
    said = unescape(chat.messages[anchor].text)
    assert interrupt_all_sentence(3) in said
    assert "3" in said


async def test_interrupt_all_is_not_offered_without_family_work_or_a_running_record() -> None:
    from remote_agents.application.session_actions import INTERRUPT_ALL_LABEL

    for sessions in (
        await _with_family(_family_sessions(family=False)),
        await _with_family(_family_sessions(family=None)),
        await _with_family(_family_sessions(family=True, record=_record(SessionState.PRESERVED))),
    ):
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        anchor = await _more(chat, _boundary(sessions))
        assert INTERRUPT_ALL_LABEL not in _labels(chat.messages[anchor])
        assert sessions.family_calls == []


async def test_interrupt_all_when_nothing_is_running_says_so() -> None:
    from remote_agents.application.session_actions import INTERRUPT_ALL_LABEL

    sessions = await _with_family(_family_sessions(family=True, count=0))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(sessions)
    anchor = await _more(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], INTERRUPT_ALL_LABEL)), None)
    said = unescape(chat.messages[anchor].text)
    assert "Nothing was running" in said
    assert sessions.record.state is SessionState.RUNNING
