"""One queued prompt, cancelled from either surface, reaches the use case as the same item.

The cancel is only safe because the surface hands back exactly what it displayed — the item's
id, its delivery and its whole text — and the use case re-reads before deleting. That is the
thing to pin across the two frontends: not the wording around the row (each surface keeps its
own), but the item a press binds and the sentence a refusal produces.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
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

PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
OPENCODE = ProfileId("opencode")
OWNER, CHAT = 7, 11

#: A message whose delivery word is the one that waits, so replacement is offered.
QUEUED = QueueEntry(item_id="in_parity", delivery=QUEUE_DELIVERY, text="the message that waits")
#: And one delivered mid-turn, which neither surface may replace.
STEERED = QueueEntry(item_id="in_steer", delivery=STEER_DELIVERY, text="the interpolated message")


class Sessions(SessionUseCaseDouble):
    def __init__(self, entries: tuple[QueueEntry, ...]) -> None:
        self.entries = entries
        self.working_value: bool | None = False
        self.cancels: list[QueueEntry] = []
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId(PROJECT.opaque_id),
            OPENCODE,
            SessionDisplayIdentity("Demo", "OpenCode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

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

    async def cancel_queued(self, _session_id, entry):
        self.cancels.append(entry)
        return QueueReceipt(QueueMutation.CANCELLED)

    async def replace_queued(self, _session_id, entry, text):
        return QueueReceipt(QueueMutation.NOT_ATTEMPTED)


def _backend(sessions: Sessions):
    return backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        catalogue=(PROJECT,),
        refresh_catalogue=lambda: (PROJECT,),
    )


def _button(message, prefix: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for item in row:
            if prefix in unpadded(item.text):
                return item.callback_data
    raise AssertionError(f"no button containing {prefix!r} on {message.text!r}")


async def _cancel_through_bot(entry: QueueEntry) -> tuple[list[QueueEntry], str]:
    sessions = Sessions((entry,))
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=_backend(sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await bot.callback(chat.press(_button(chat.messages[anchor], "existing")), None)
    await bot.callback(chat.press(_button(chat.messages[anchor], "✕")), None)
    said = chat.messages[anchor].text
    return sessions.cancels, said


async def _cancel_through_console(entry: QueueEntry) -> tuple[list[QueueEntry], str]:
    sessions = Sessions((entry,))
    app = RemoteAgentsTui(
        TuiContext(
            backend=_backend(sessions),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        keys = [
            app.screen.query_one("#choices", OptionList).get_option_at_index(index).id
            for index in range(app.screen.query_one("#choices", OptionList).option_count)
        ]
        assert "queue-cancel.0" in keys, keys
        await app.screen.choose("queue-cancel.0")
        await pilot.pause()
        said = " ".join(announcements(app))
    return sessions.cancels, said


CANCELS = surface_pairs(telegram=_cancel_through_bot, tui=_cancel_through_console)


@pytest.mark.parametrize("surface, cancel", CANCELS)
async def test_both_surfaces_bind_the_item_they_showed(surface: str, cancel) -> None:
    passed, said = await cancel(QUEUED)
    assert passed == [QUEUED], surface
    assert queue_sentence(QueueReceipt(QueueMutation.CANCELLED)) in said, surface


async def test_neither_surface_offers_to_replace_a_mid_turn_message() -> None:
    """A steer item can be cancelled but not replaced: delivery is a different act."""
    sessions = Sessions((STEERED,))
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=_backend(sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await bot.callback(chat.press(_button(chat.messages[anchor], "existing")), None)
    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    console = Sessions((STEERED,))
    app = RemoteAgentsTui(
        TuiContext(
            backend=_backend(console),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(console.record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]

    assert not any(label.startswith("✎") for label in labels), labels
    assert not any(row.startswith("Replace queued message") for row in rows), rows
    assert any(label.startswith("✕") for label in labels), labels
    assert any(row.startswith("Cancel queued message") for row in rows), rows


async def test_neither_surface_offers_to_replace_while_a_turn_runs() -> None:
    """The removal cannot be told from a delivery then, so both withhold the replacement."""
    sessions = Sessions((QUEUED,))
    sessions.working_value = True
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=_backend(sessions),
        profiles=(ProfileAvailability("opencode", True, None),),
    )
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await bot.callback(chat.press(_button(chat.messages[anchor], "existing")), None)
    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    console = Sessions((QUEUED,))
    console.working_value = True
    app = RemoteAgentsTui(
        TuiContext(
            backend=_backend(console),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("attach", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(console.record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]

    assert not any(label.startswith("✎") for label in labels), labels
    assert not any(row.startswith("Replace queued message") for row in rows), rows
    assert any(label.startswith("✕") for label in labels), labels
    assert any(row.startswith("Cancel queued message") for row in rows), rows


async def test_a_message_held_by_a_mode_change_names_the_end_of_that_change() -> None:
    """No turn has to end for it (BL-213). The bot alone says this: the console relays no message,
    its owner types into the pane."""
    from remote_agents.application.session_views import queued_sentence
    from remote_agents.ports.message_relay import RelayOutcome, RelayResult
    from remote_agents.ports.terminal import PromptReason

    sessions = Sessions(())
    pages = build_private_bot(OWNER, CHAT, backend=_backend(sessions)).sessions
    said = {}
    for reason in (PromptReason.MODE_CHANGING, PromptReason.BUSY):
        reply = await pages._relay_reply(
            str(sessions.record.session_id), RelayResult(RelayOutcome.QUEUED, reason)
        )
        assert queued_sentence(reason) in reply.text
        said[reason] = reply.text
    assert "when the change ends" in said[PromptReason.MODE_CHANGING]
    assert "next finishes" not in said[PromptReason.MODE_CHANGING]
    assert "when the agent next finishes" in said[PromptReason.BUSY]
