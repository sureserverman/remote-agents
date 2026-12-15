"""An answer survives the production callback store, and a second press settles nothing.

The unit tests drive the in-memory double. This one uses the durable store the service wires,
because the properties that matter here are the store's: a callback row is claimed once across
processes, and two competing presses of one drawn answer reach at most one decision.

It also pins the pairing-link delivery against the same store: the link is a `sendMessage` with
`protect_content`, never an edit, so a menu move cannot duplicate it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from uuid import UUID

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
from remote_agents.adapters.sqlite.database import open_ui_database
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
from remote_agents.ports.host_pairing import PairingLink, PairingReading, PairingState

OWNER = 7
CHAT = 11
_SESSION = SessionId(UUID(int=1))


class _Sessions(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.pending = PendingPermission(
            request_id="per_1", action="shell", resources=("echo proof",), save=("echo *",)
        )
        self.answers: list[PermissionAnswer] = []

    async def list_sessions(self):
        return [_record()]

    async def refresh_readiness(self) -> None:
        return None

    async def pending_permission(self, session_id):
        return self.pending

    async def pending_form(self, session_id):
        return None

    async def answer_permission(self, session_id, request_id, answer):
        self.answers.append(answer)
        self.pending = None
        return True


def _record() -> SessionRecord:
    return SessionRecord(
        _SESSION,
        ProjectId("p" * 24),
        ProfileId("opencode"),
        SessionDisplayIdentity("Demo", "Opencode", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 12, 15, tzinfo=UTC),
    )


def _store(tmp_path):
    return SQLiteCallbackStateStore(open_ui_database(tmp_path / "ui.sqlite3"))


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if label in unpadded(button.text):
                return button.callback_data
    raise AssertionError(label)


async def test_one_drawn_answer_is_claimed_once_by_the_durable_store(tmp_path) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions()
    boundary = build_private_bot(
        OWNER,
        CHAT,
        callbacks=_store(tmp_path),
        backend=replace(backend_for(sessions=sessions), sessions=sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Demo")), None)
    token = _token(chat.messages[anchor], "Always allow")

    await boundary.callback(chat.press(token), None)
    await boundary.callback(chat.press(token), None)

    assert sessions.answers == [PermissionAnswer.ALWAYS], "one press, one decision"
    said = " ".join(unescape(message.text) for message in chat.messages.values())
    assert said.count("Answered: Always allow.") == 1, "the answer is said once"


async def test_a_pairing_link_goes_out_protected_and_is_never_edited(tmp_path) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sent: list[dict] = []

    class Pairing:
        async def reading(self):
            return PairingReading(PairingState.SERVING, remote_route=False)

        async def pair(self, *, remote):
            return PairingLink("http://127.0.0.1:49374/auth/connect/redacted")

        async def enable(self):
            return True

        async def disable(self):
            return True

    boundary = build_private_bot(
        OWNER,
        CHAT,
        callbacks=_store(tmp_path),
        backend=replace(backend_for(), host_pairing=Pairing()),
    )

    async def send_apart(_bot, arguments):
        sent.append(arguments)
        return 901

    boundary.view.send_apart = send_apart
    await boundary.pair_command(chat.message_update("/pair"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Pair a phone")), None)

    links = [item for item in sent if "auth/connect" in item["text"]]
    assert len(links) == 1
    assert links[0]["protect_content"] is True
    assert "auth/connect" not in unescape(chat.messages[anchor].text)
