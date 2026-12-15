"""The bot's answer to a pending permission request, for a provider whose server can be asked.

A pane-only agent gets no such row: it has no route for an answer from the chat, and the console
answers it in the pane it shows (DEC-047). This file pins the surface: the row appears only
while a request is pending, the command is named, one press answers exactly once, and a press
with nothing pending says so rather than answering the next ask.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from uuid import UUID

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer

OWNER = 7
CHAT = 11
_SESSION = SessionId(UUID(int=1))


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord, pending: PendingPermission | None) -> None:
        self.record = record
        self.pending = pending
        self.answers: list[tuple[str, PermissionAnswer]] = []

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def pending_permission(self, session_id):
        return self.pending

    async def answer_permission(self, session_id, request_id, answer):
        self.answers.append((request_id, answer))
        if self.pending is None:
            return False
        self.pending = None
        return True


def _record(profile: str = "opencode", state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        _SESSION,
        ProjectId("p" * 24),
        ProfileId(profile),
        SessionDisplayIdentity("Demo", profile.title(), "regular", 1),
        state,
        datetime(2026, 12, 14, tzinfo=UTC),
    )


def _boundary(sessions: _Sessions):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=replace(backend_for(sessions=sessions), sessions=sessions),
        profiles=(
            ProfileAvailability("opencode", True, None),
            ProfileAvailability("codex", True, None),
        ),
    )


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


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


def _pending() -> PendingPermission:
    return PendingPermission(request_id="per_1", action="shell", resource="echo proof")


async def test_a_pending_request_offers_its_three_answers_and_names_the_command() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), _pending()))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert "Allow once" in labels
    assert "Always allow" in labels
    assert "Reject" in labels
    assert "echo proof" in unescape(chat.messages[anchor].text)


async def test_nothing_pending_offers_no_answer_row() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), None))

    anchor = await _detail(chat, boundary)

    assert not any(
        label in {"Allow once", "Always allow", "Reject"}
        for label in _labels(chat.messages[anchor])
    )


async def test_allow_once_answers_that_request_and_says_so() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Allow once")), None)

    assert sessions.answers == [("per_1", PermissionAnswer.ONCE)]
    assert "Answered: Allow once" in unescape(chat.messages[anchor].text)


async def test_reject_answers_with_the_refusal() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Reject")), None)

    assert sessions.answers == [("per_1", PermissionAnswer.REJECT)]


async def test_a_press_with_nothing_pending_says_so_and_answers_nothing() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), _pending())
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)
    token = _token(chat.messages[anchor], "Allow once")
    sessions.pending = None

    await boundary.callback(chat.press(token), None)

    assert sessions.answers == []
    assert "Nothing is waiting" in unescape(chat.messages[anchor].text)
