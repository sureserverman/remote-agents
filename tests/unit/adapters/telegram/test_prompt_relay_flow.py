"""The bot's Send message flow: from a session's screen, one message typed into its agent.

DEC-099. The owner taps Send message, answers in the chat, and the message goes to the relay:
sent now if the agent is idle, queued (one per session, newest wins) if it is busy or at a dialog,
refused with a reason otherwise. A queued message shows on the session's screen with a Cancel,
and its later delivery is announced. The relay itself is doubled here -- its rules are pinned in
`tests/unit/application/test_prompt_relay.py` -- so what this file pins is the surface.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html import unescape
from uuid import UUID

import pytest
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
from remote_agents.ports.message_relay import RelayOutcome, RelayResult
from remote_agents.ports.queued_prompts import QueuedPrompt
from remote_agents.ports.terminal import PromptReason

OWNER = 7
CHAT = 11
_SESSION = SessionId(UUID(int=1))


class _Launcher(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None


def _record(profile: str = "claude", state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        _SESSION,
        ProjectId("p" * 24),
        ProfileId(profile),
        SessionDisplayIdentity("Demo", "Claude", "regular", 1),
        state,
        datetime(2026, 9, 23, tzinfo=UTC),
    )


class _Relay:
    def __init__(self, *results: RelayResult) -> None:
        self.results = list(results)
        self.submitted: list[tuple[SessionId, str]] = []
        self.cancelled: list[SessionId] = []
        self.waiting: QueuedPrompt | None = None

    async def submit(self, session_id, text):
        self.submitted.append((session_id, text))
        result = self.results.pop(0) if self.results else RelayResult(RelayOutcome.SENT)
        if result.outcome is RelayOutcome.QUEUED:
            self.waiting = QueuedPrompt(str(session_id), text, datetime.now(UTC))
        return result

    async def retry(self, session_id):
        return None

    def cancel(self, session_id) -> bool:
        self.cancelled.append(session_id)
        had = self.waiting is not None
        self.waiting = None
        return had

    def pending(self, session_id):
        return self.waiting

    async def sweep(self) -> None:
        return None


def _boundary(relay=None, *, record=None, relayable=frozenset({"claude"})):
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend_for(sessions=_Launcher(record or _record())),
        profiles=(ProfileAvailability("claude", True, None),),
        message_relay=relay,
        relayable=relayable,
    )


def _labels(message) -> list[str]:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", ())
    return [unpadded(button.text) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if unpadded(button.text).endswith(label):
                return button.callback_data
    raise AssertionError(f"no {label!r} button in {_labels(message)}")


def _beside(chat: FakeChat, anchor: int) -> list[object]:
    """What the chat holds beside the live view and the navigation keyboard."""
    return [message for message in chat.content_messages if message.message_id != anchor]


async def _detail(chat: FakeChat, boundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = boundary.view.anchor()
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Demo")), None)
    return anchor


async def _send(chat: FakeChat, boundary, text: str) -> int:
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Send message")), None)
    await boundary.text(chat.message_update(text), None)
    return anchor


@pytest.mark.asyncio
async def test_a_running_relayable_session_offers_send_message() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    anchor = await _detail(chat, _boundary(_Relay()))

    assert any(label.endswith("Send message") for label in _labels(chat.messages[anchor]))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wiring",
    [
        {"relay": None},
        {"relayable": frozenset()},
        {"record": _record(state=SessionState.UNTRUSTED)},
    ],
    ids=["no-relay", "agent-declares-no-composer", "not-running"],
)
async def test_send_message_is_not_offered_where_it_cannot_work(wiring) -> None:
    relay = wiring.pop("relay", _Relay())
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    anchor = await _detail(chat, _boundary(relay, **wiring))

    assert not any(label.endswith("Send message") for label in _labels(chat.messages[anchor]))


@pytest.mark.asyncio
async def test_tapping_send_message_asks_in_the_live_view() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    anchor = await _detail(chat, boundary)

    await boundary.callback(chat.press(_token(chat.messages[anchor], "Send message")), None)

    assert _beside(chat, anchor) == [], chat.transcript()
    assert chat.messages[anchor].text.startswith("✉️ <b>Send message</b> · #1 Demo\n")


@pytest.mark.asyncio
async def test_the_reply_reaches_the_relay_and_the_step_closes() -> None:
    relay = _Relay()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    boundary = _boundary(relay)

    anchor = await _send(chat, boundary, "Please run the tests")

    assert relay.submitted == [(_SESSION, "Please run the tests")]
    assert boundary._awaiting_text == {} and _beside(chat, anchor) == []
    assert "Sent" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_a_command_to_a_codex_session_is_relayed_and_one_it_did_not_take_is_said() -> None:
    held = RelayResult(RelayOutcome.UNCONFIRMED, PromptReason.MENU)
    for text, result, said in (
        ("/status", RelayResult(RelayOutcome.SENT), "Sent"),
        ("/zzz", held, "command menu couldn't confirm that / command"),
    ):
        relay = _Relay(result)
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        codex = _boundary(relay, record=_record("codex"), relayable=frozenset({"codex"}))
        anchor = await _send(chat, codex, text)
        assert relay.submitted == [(_SESSION, text)]
        assert said in unescape(chat.messages[anchor].text)


@pytest.mark.asyncio
async def test_a_reply_from_anyone_but_the_owner_is_dropped() -> None:
    relay = _Relay()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Send message")), None)

    stranger = chat.message_update("rm everything")
    stranger.effective_user.id = OWNER + 1
    await boundary.text(stranger, None)

    assert relay.submitted == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "words"),
    [
        (RelayResult(RelayOutcome.SENT), "Sent"),
        (RelayResult(RelayOutcome.REFUSED, PromptReason.SHELL), "Not sent"),
        (RelayResult(RelayOutcome.REFUSED, PromptReason.NOT_RUNNING), "isn't running"),
        (RelayResult(RelayOutcome.UNCONFIRMED, PromptReason.DRAFT_NOT_SEEN), "Not confirmed"),
        (RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY), "Queued"),
    ],
    ids=["sent", "refused", "not-running", "unconfirmed", "queued"],
)
async def test_each_outcome_is_said_in_its_own_words(result, words) -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    anchor = await _send(chat, _boundary(_Relay(result)), "hello")

    assert words in unescape(chat.messages[anchor].text), chat.messages[anchor].text
    # An agent with a route of its own is not typed to; only a draft that was typed may say so.
    drafted = result.reason is PromptReason.DRAFT_NOT_SEEN
    assert ("typed" in chat.messages[anchor].text) is drafted


@pytest.mark.asyncio
async def test_a_queued_reply_carries_a_cancel_that_works() -> None:
    relay = _Relay(RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    anchor = await _send(chat, boundary, "hello")

    await boundary.callback(
        chat.press(_token(chat.messages[anchor], "Cancel queued message")), None
    )

    assert relay.cancelled == [_SESSION]
    assert relay.waiting is None


@pytest.mark.asyncio
async def test_the_session_screen_shows_the_waiting_message() -> None:
    relay = _Relay()
    relay.waiting = QueuedPrompt(str(_SESSION), "Run the migration\nthen report", datetime.now(UTC))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    anchor = await _detail(chat, _boundary(relay))

    text = chat.messages[anchor].text
    assert "Run the migration" in text and "then report" not in text
    assert any(label.endswith("Cancel queued message") for label in _labels(chat.messages[anchor]))


@pytest.mark.asyncio
async def test_a_second_message_replacing_the_waiting_one_says_so() -> None:
    relay = _Relay(RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY, replaced=True))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    anchor = await _send(chat, _boundary(relay), "newer")

    assert "replaced" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_a_delivered_waiting_message_is_announced() -> None:
    relay = _Relay()
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    boundary.attach_bot(chat.bot)
    await _detail(chat, boundary)
    before = len(chat.bot_messages)

    await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.SENT))

    assert len(chat.bot_messages) == before + 1
    assert "Queued message sent" in chat.bot_messages[-1].text


@pytest.mark.asyncio
async def test_a_message_still_waiting_after_a_retry_is_not_news() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)
    before = len(chat.bot_messages)

    await boundary.announce_relayed(
        str(_SESSION), RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY)
    )

    assert len(chat.bot_messages) == before


@pytest.mark.asyncio
async def test_a_relay_that_raises_closes_the_step_and_says_to_look() -> None:
    """Raising mid-step would leave the step open and every later reply raising again."""

    class _Broken(_Relay):
        async def submit(self, session_id, text):
            raise RuntimeError("database is locked")

    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    boundary = _boundary(_Broken())

    anchor = await _send(chat, boundary, "hello")

    assert boundary._awaiting_text == {} and _beside(chat, anchor) == []
    assert "Check the session" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_an_unreadable_queue_costs_the_queued_line_not_the_session_screen() -> None:
    class _Unreadable(_Relay):
        def pending(self, session_id):
            raise RuntimeError("database is locked")

    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    anchor = await _detail(chat, _boundary(_Unreadable()))

    labels = _labels(chat.messages[anchor])
    assert any(label.endswith("Send message") for label in labels)
    assert not any(label.endswith("Cancel queued message") for label in labels)


@pytest.mark.asyncio
async def test_a_waiting_message_on_a_session_that_stopped_running_keeps_only_its_cancel() -> None:
    relay = _Relay()
    relay.waiting = QueuedPrompt(str(_SESSION), "later", datetime.now(UTC))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)

    anchor = await _detail(
        chat, _boundary(relay, record=_record(state=SessionState.STOP_REQUESTED))
    )

    labels = _labels(chat.messages[anchor])
    assert any(label.endswith("Cancel queued message") for label in labels)
    assert not any(label.endswith("Send message") for label in labels)


@pytest.mark.asyncio
async def test_an_unconfirmed_reply_never_opens_with_sent() -> None:
    """`Enter` may never have been pressed; "Sent" would contradict the reason beside it."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    relay = _Relay(RelayResult(RelayOutcome.UNCONFIRMED, PromptReason.DRAFT_NOT_SEEN))

    anchor = await _send(chat, _boundary(relay), "hello")

    text = unescape(chat.messages[anchor].text)
    assert "Sent" not in text and "may still be in the agent's input" in text


@pytest.mark.asyncio
async def test_an_unconfirmed_message_no_one_typed_is_not_said_to_be_in_the_input() -> None:
    """Handed over by the agent's own route: the owner would find an empty input and send it
    again, and the agent may hold the first one."""
    result = RelayResult(RelayOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay(result))
    boundary.attach_bot(chat.bot)

    anchor = await _send(chat, boundary, "hello")
    reply = chat.messages[anchor].text
    await boundary.announce_relayed(str(_SESSION), result)

    for text in (reply, chat.bot_messages[-1].text):
        assert "not confirmed" in text.lower() and "check the session" in text.lower()
        assert "input" not in text and "yped" not in text


@pytest.mark.asyncio
async def test_cancelling_a_message_already_being_typed_says_it_may_still_arrive() -> None:
    relay = _Relay()
    relay.waiting = QueuedPrompt(
        str(_SESSION), "hello", datetime.now(UTC), claimed_at=datetime.now(UTC)
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    anchor = await _detail(chat, boundary)

    await boundary.callback(
        chat.press(_token(chat.messages[anchor], "Cancel queued message")), None
    )

    assert relay.cancelled == [_SESSION]
    assert "may still arrive" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_cancelling_a_message_not_yet_being_typed_says_cancelled() -> None:
    relay = _Relay()
    relay.waiting = QueuedPrompt(str(_SESSION), "hello", datetime.now(UTC))
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    anchor = await _detail(chat, boundary)

    await boundary.callback(
        chat.press(_token(chat.messages[anchor], "Cancel queued message")), None
    )

    assert "✅ <b>Queued message cancelled</b>" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_a_delivery_that_overtook_a_cancel_says_so() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)

    await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.SENT, overtaken=True))

    assert "already being sent when you cancelled" in chat.bot_messages[-1].text


@pytest.mark.parametrize("reason", list(PromptReason))
def test_every_reason_has_words_for_the_owner(reason) -> None:
    from remote_agents.adapters.telegram.service import _RELAY_REASON_WORDS

    assert _RELAY_REASON_WORDS.get(reason), f"{reason} would reach the chat with no words"


def test_nothing_in_the_flow_puts_the_word_the_scanner_forbids_in_the_adapter() -> None:
    """DEC-075: the action is `message` in this package; `check_telegram_actions` enforces it."""
    import importlib.util
    import pathlib

    script = (
        pathlib.Path(__file__).resolve().parents[4] / "tests/architecture/check_telegram_actions.py"
    )
    spec = importlib.util.spec_from_file_location("check_telegram_actions", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0


@pytest.mark.asyncio
async def test_a_relay_notice_held_by_the_flood_hold_is_sent_once_the_hold_clears() -> None:
    """BL-107 (1): a notice the hold stopped is kept, not dropped, so "You'll be told" holds."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)
    await _detail(chat, boundary)
    before = len(chat.bot_messages)
    boundary.flood.hold_off(60)

    await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.SENT, overtaken=True))
    await boundary.flush_relay_notices()
    assert len(chat.bot_messages) == before, "a notice went out under the flood hold"

    boundary.flood._until = 0.0  # the hold runs out
    await boundary.flush_relay_notices()

    assert len(chat.bot_messages) == before + 1
    assert "already being sent" in chat.bot_messages[-1].text
    await boundary.flush_relay_notices()
    assert len(chat.bot_messages) == before + 1, "a held notice was sent twice"


@pytest.mark.asyncio
async def test_a_message_dropped_for_no_stated_reason_is_announced_cleanly() -> None:
    """BL-107 (2): a failed delivery the service cannot explain, worded with no dangling dash."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)
    await _detail(chat, boundary)

    await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.REFUSED))

    text = chat.bot_messages[-1].text
    assert "<b>Queued message not confirmed</b>\n" in text
    assert "—" not in text and text.rstrip().endswith(".")


@pytest.mark.asyncio
async def test_cancelling_a_message_whose_claim_was_abandoned_says_cancelled() -> None:
    """BL-107 (3): a claim older than the abandonment threshold is nobody typing."""
    from remote_agents.ports.queued_prompts import CLAIM_ABANDONED_AFTER

    relay = _Relay()
    stale = datetime.now(UTC) - CLAIM_ABANDONED_AFTER - timedelta(minutes=1)
    relay.waiting = QueuedPrompt(str(_SESSION), "hello", stale, claimed_at=stale)
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(relay)
    anchor = await _detail(chat, boundary)

    await boundary.callback(
        chat.press(_token(chat.messages[anchor], "Cancel queued message")), None
    )

    assert "✅ <b>Queued message cancelled</b>" in chat.messages[anchor].text
    assert "may still arrive" not in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_a_failed_delivery_never_claims_the_message_was_not_typed() -> None:
    """Stage 1 review: the retry settles a message that *may* have been typed, so telling the
    owner it was dropped invites a re-send and a double submit (DEC-099)."""
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)
    await _detail(chat, boundary)

    await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.REFUSED))

    text = chat.bot_messages[-1].text
    assert "may have been typed" in text
    assert "Dropped" not in text


@pytest.mark.asyncio
async def test_two_flushes_at_once_send_each_held_notice_exactly_once() -> None:
    """Stage 1 review: the service pass and a bot handler can flush on the same loop."""
    import asyncio

    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Relay())
    boundary.attach_bot(chat.bot)
    await _detail(chat, boundary)
    boundary.flood.hold_off(60)
    for _ in range(3):
        await boundary.announce_relayed(str(_SESSION), RelayResult(RelayOutcome.SENT))
    before = len(chat.bot_messages)
    boundary.flood._until = 0.0
    send_apart = boundary.view.send_apart

    async def yielding_send(bot, arguments):
        await asyncio.sleep(0)  # a real send suspends, which is what lets two flushes interleave
        return await send_apart(bot, arguments)

    boundary.view.send_apart = yielding_send

    await asyncio.gather(boundary.flush_relay_notices(), boundary.flush_relay_notices())

    assert len(chat.bot_messages) == before + 3
    assert boundary.held_relay_notices == []


@pytest.mark.parametrize("destination", ["Sessions", "Limits", "Projects", "Settings"])
async def test_navigation_suspends_the_original_message_until_an_explicit_return(destination):
    relay = _Relay()
    boundary = _boundary(relay)
    chat = FakeChat()
    anchor = await _detail(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Send message")), None)
    await boundary.text(chat.message_update(destination), None)
    assert relay.submitted == [] and relay.waiting is None
    await boundary.text(chat.message_update("unrelated"), None)
    assert relay.submitted == []
    await boundary.callback(chat.press(_token(chat.messages[anchor], "↩️ Return to input")), None)
    await boundary.text(chat.message_update("=Limits"), None)
    assert relay.submitted == [(_SESSION, "Limits")]
