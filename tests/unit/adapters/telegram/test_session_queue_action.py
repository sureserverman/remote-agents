"""The bot's view of the agent's own queue: listed apart, cancelled once, replaced in two steps.

The local deferred message and the agent's inbox are different queues and the screen says so:
the local one keeps its `Cancel queued message`, and the provider's items get their own block
with the provider's delivery word and one button each. A press cancels through the use case
(the double here records the item the surface bound), and a replacement is typed, never
inferred.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_queue import (
    QUEUE_DELIVERY,
    STEER_DELIVERY,
    QueueEntry,
    QueueMutation,
    QueueReceipt,
    queue_sentence,
)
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


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("p" * 24),
        ProfileId("opencode"),
        SessionDisplayIdentity("Demo", "OpenCode", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 12, 16, tzinfo=UTC),
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord, entries: tuple[QueueEntry, ...] = ()) -> None:
        self.record = record
        self.entries = entries
        self.cancels: list[QueueEntry] = []
        self.replacements: list[tuple[QueueEntry, str]] = []
        self.cancel_receipt: QueueReceipt | None = None
        self.replace_receipt: QueueReceipt | None = None
        #: Whether a turn is running; a replacement is offered only when it is not.
        self.working_value: bool | None = False

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def working(self, _session_id):
        return self.working_value

    async def queued(self, _session_id):
        return self.entries

    async def cancel_queued(self, _session_id, entry: QueueEntry) -> QueueReceipt:
        self.cancels.append(entry)
        receipt = self.cancel_receipt or QueueReceipt(QueueMutation.CANCELLED)
        if receipt.mutation is QueueMutation.CANCELLED:
            self.entries = tuple(item for item in self.entries if item.item_id != entry.item_id)
        return receipt

    async def replace_queued(self, _session_id, entry: QueueEntry, text: str) -> QueueReceipt:
        self.replacements.append((entry, text))
        receipt = self.replace_receipt or QueueReceipt(QueueMutation.REPLACED)
        if receipt.mutation is QueueMutation.REPLACED:
            self.entries = tuple(
                replace(item, text=text) if item.item_id == entry.item_id else item
                for item in self.entries
            )
        elif receipt.mutation is QueueMutation.REMOVED_NOT_REPLACED:
            self.entries = tuple(item for item in self.entries if item.item_id != entry.item_id)
        return receipt


def _boundary(sessions: _Sessions):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(sessions=sessions),  # type: ignore[arg-type]
        profiles=(ProfileAvailability("opencode", True, None),),
    )


def _labels(message) -> list[str]:
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


def _all_text(message) -> str:
    return unescape(message.text)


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


def _entry(text: str = "queued-one", *, item_id: str = "in_1", delivery=QUEUE_DELIVERY):
    return QueueEntry(item_id=item_id, delivery=delivery, text=text)


async def test_the_agents_queue_is_listed_with_its_delivery_word() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(
        _Sessions(
            _record(),
            (_entry("queued-one"), _entry("queued-two", item_id="in_2", delivery=STEER_DELIVERY)),
        )
    )

    anchor = await _detail(chat, boundary)

    said = _all_text(chat.messages[anchor])
    assert "Waiting in the agent's queue" in said
    assert "queued-one" in said and "(queue)" in said
    assert "queued-two" in said and "(steer)" in said
    labels = _labels(chat.messages[anchor])
    assert any(label.startswith("✕ queued-one") for label in labels)
    assert any(label.startswith("✕ queued-two") for label in labels)


async def test_the_local_queue_and_the_agents_queue_are_separate_rows() -> None:
    """The local relay's cancel keeps its own button; the provider's items get theirs."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    boundary = _boundary(sessions)
    boundary.message_relay = None

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert any(label.startswith("✕ queued-one") for label in labels)
    assert "✕ Cancel queued message" not in labels, "the local cancel is for the local queue"


async def test_pressing_a_queue_button_cancels_exactly_that_item_once() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry("first"), _entry("second", item_id="in_2")))
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✕ second")), None)

    assert [(entry.item_id, entry.text) for entry in sessions.cancels] == [("in_2", "second")]
    said = _all_text(chat.messages[anchor])
    assert queue_sentence(QueueReceipt(QueueMutation.CANCELLED)) in said
    assert [entry.text for entry in sessions.entries] == ["first"], (
        "the other queued message is untouched"
    )


async def test_a_message_the_agent_already_took_is_reported_as_gone() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    sessions.cancel_receipt = QueueReceipt(QueueMutation.GONE)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✕ queued-one")), None)

    said = _all_text(chat.messages[anchor])
    assert "already gone" in said
    assert "Cancelled" not in said


async def test_a_replacement_is_typed_and_sent_as_one_pair_of_steps() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✏️ Replace it")), None)
    await boundary.text(chat.message_update("the better message"), None)

    assert [(entry.text, text) for entry, text in sessions.replacements] == [
        ("queued-one", "the better message")
    ]
    said = _all_text(chat.messages[anchor])
    assert queue_sentence(QueueReceipt(QueueMutation.REPLACED)) in said


async def test_a_partial_replacement_keeps_the_owners_text_in_the_chat() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    sessions.replace_receipt = QueueReceipt(QueueMutation.REMOVED_NOT_REPLACED)
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✏️ Replace it")), None)
    await boundary.text(chat.message_update("the better message"), None)

    said = _all_text(chat.messages[anchor])
    assert "removed" in said and "not sent" in said
    assert "the better message" in said, "the owner's text stays available to send deliberately"


async def test_an_uncertain_replacement_keeps_the_text_and_claims_nothing_replaced() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    sessions.replace_receipt = QueueReceipt(
        QueueMutation.UNCERTAIN,
        "the replacement was withheld because OpenCode cannot confirm a cancellation.",
    )
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✏️ Replace it")), None)
    await boundary.text(chat.message_update("the better message"), None)

    said = _all_text(chat.messages[anchor])
    assert "could not be confirmed" in said
    assert "withheld" in said
    assert "the better message" in said
    assert "Replaced the queued message" not in said
    assert "Nothing was sent" not in said


async def test_an_uncertain_cancel_never_claims_cancelled_or_unsent() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    sessions.cancel_receipt = QueueReceipt(
        QueueMutation.UNCERTAIN,
        "the provider cannot confirm that the item was cancelled rather than already delivered.",
    )
    boundary = _boundary(sessions)
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "✕ queued-one")), None)

    said = _all_text(chat.messages[anchor])
    assert "could not be confirmed" in said
    assert "Cancelled that queued message" not in said
    assert "Nothing was sent" not in said


async def test_a_steer_message_offers_no_replace_button() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), (_entry(delivery=STEER_DELIVERY),)))

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert not any(label.startswith("✏️ Replace") for label in labels)
    assert any(label.startswith("✕ queued-one") for label in labels)


async def test_an_empty_queue_adds_no_block_and_no_button() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(), ()))

    anchor = await _detail(chat, boundary)

    said = _all_text(chat.messages[anchor])
    assert "Waiting in the agent's queue" not in said
    assert not any(label.startswith("✕ ") for label in _labels(chat.messages[anchor]))


async def test_a_replacement_is_not_offered_while_a_turn_is_running() -> None:
    """A removal while work runs cannot be told from a delivery; Cancel is still offered."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record(), (_entry(),))
    sessions.working_value = True
    boundary = _boundary(sessions)

    anchor = await _detail(chat, boundary)

    labels = _labels(chat.messages[anchor])
    assert not any(label.startswith("✏️ Replace") for label in labels)
    assert any(label.startswith("✕ queued-one") for label in labels)
