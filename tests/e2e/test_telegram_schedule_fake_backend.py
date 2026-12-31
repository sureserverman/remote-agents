"""Scheduled sessions on the bot: create (project → agent → time → repeat → message → confirm)
and manage (list, pause, resume, delete), over a real `ScheduleBook` and a fake chat."""

from __future__ import annotations

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from schedule_fakes import MemoryScheduleStore

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.schedule_book import ScheduleBook
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.ports.provider_descriptor import ComposerScreen
from remote_agents.ports.schedules import Once, Repeat, Schedule

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 10, 2, 10, 0, tzinfo=UTC)  # Friday, 12:00 in Berlin
PROJECT = "a" * 24
_COMPOSER = ComposerScreen(composer=r"(?P<draft>.*)\Z", command_menu=r"(?P<first>\S+)")


class _Launcher(SessionUseCaseDouble):
    async def list_sessions(self):
        return []

    async def refresh_readiness(self) -> None:
        return None


def _bot(store: MemoryScheduleStore | None = None) -> tuple[PrivateBotBoundary, ScheduleBook]:
    book = ScheduleBook(
        store if store is not None else MemoryScheduleStore(),
        composers={"claude": _COMPOSER, "codex": _COMPOSER},
        projects=lambda: (ProjectId(PROJECT),),
        zone=lambda: BERLIN,
        now=lambda: NOW,
    )
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject(PROJECT, "remote-agents", "infra", "Registered"),),
            sessions=_Launcher(),
            profiles=(ProfileAvailability("claude", True), ProfileAvailability("codex", True)),
            schedules=book,
        ),
        profiles=(ProfileAvailability("claude", True), ProfileAvailability("codex", True)),
        names=profile_names(),
    )
    return boundary, book


def _labels(message) -> list[str]:
    keyboard = getattr(message.reply_markup, "inline_keyboard", ())
    return [unpadded(button.text).removeprefix("• ") for row in keyboard for button in row]


def _button(message, label: str) -> str:
    keyboard = getattr(message.reply_markup, "inline_keyboard", ())
    buttons = [button for row in keyboard for button in row]
    for button in buttons:
        if unpadded(button.text).removeprefix("• ") == label:
            return button.callback_data
    for button in buttons:
        if label in unpadded(button.text):
            return button.callback_data
    raise AssertionError(f"no button {label!r} in {_labels(message)}")


async def _press(chat: FakeChat, boundary: PrivateBotBoundary, anchor: int, label: str) -> None:
    await boundary.callback(chat.press(_button(chat.messages[anchor], label)), None)


async def _to_time_step(chat: FakeChat, boundary: PrivateBotBoundary) -> int:
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await _press(chat, boundary, anchor, "remote-agents")
    await _press(chat, boundary, anchor, "New session")
    await _press(chat, boundary, anchor, "Schedule")
    await _press(chat, boundary, anchor, "Claude")
    return anchor


@pytest.mark.asyncio
async def test_create_a_weekdays_nine_schedule_round_trips() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)

    await _press(chat, boundary, anchor, "tomorrow 09:00")
    await _press(chat, boundary, anchor, "Weekdays")
    await boundary.text(chat.message_update("summarise the open PRs"), None)
    summary = chat.messages[anchor].text
    assert "weekdays 09:00" in summary
    assert "Mon 09:00" in summary, "the next fire, in local time, before it is saved"
    assert await book.list() == ()
    await _press(chat, boundary, anchor, "Confirm")

    (saved,) = await book.list()
    assert saved.when == Repeat.weekdays(time(9, 0))
    assert saved.prompt == "summarise the open PRs"
    assert saved.profile_id == ProfileId("claude") and saved.project_id == ProjectId(PROJECT)
    assert "Scheduled" in chat.messages[anchor].text
    assert len(chat.content_messages) == 1, chat.transcript()


@pytest.mark.asyncio
async def test_create_a_one_shot_from_a_typed_date() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)

    await _press(chat, boundary, anchor, "Type a time")
    await boundary.text(chat.message_update("2026-10-03 03:00"), None)
    await _press(chat, boundary, anchor, "Once")
    await boundary.text(chat.message_update("reply with OK"), None)
    await _press(chat, boundary, anchor, "Confirm")

    (saved,) = await book.list()
    assert saved.when == Once(datetime(2026, 10, 3, 3, 0))


@pytest.mark.asyncio
async def test_create_a_shell_message_is_refused_in_words_and_stays_on_the_message_step() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "tomorrow 09:00")
    await _press(chat, boundary, anchor, "Daily")

    await boundary.text(chat.message_update("!ls"), None)

    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
    assert "shell command" in chat.messages[anchor].text
    await boundary.text(chat.message_update("list the files"), None)
    await _press(chat, boundary, anchor, "Confirm")
    (saved,) = await book.list()
    assert saved.prompt == "list the files"


@pytest.mark.asyncio
async def test_create_a_typed_time_that_is_not_one_is_refused_in_words() -> None:
    boundary, _ = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "Type a time")

    await boundary.text(chat.message_update("25:00"), None)

    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
    assert "HH:MM" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_create_a_one_shot_in_the_past_is_not_offered_to_save() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "Type a time")
    await boundary.text(chat.message_update("2026-10-01 09:00"), None)
    await _press(chat, boundary, anchor, "Once")
    await boundary.text(chat.message_update("hi"), None)

    assert "already passed" in chat.messages[anchor].text
    assert not any("Confirm" in label for label in _labels(chat.messages[anchor])), (
        "nothing past is offered to save"
    )
    await _press(chat, boundary, anchor, "Choose another time")
    assert "⏰ tomorrow 09:00" in _labels(chat.messages[anchor])
    assert await book.list() == ()


@pytest.mark.asyncio
async def test_create_chosen_days_repeat_on_those_days() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "tomorrow 09:00")
    await _press(chat, boundary, anchor, "Pick days")
    rows = chat.messages[anchor].reply_markup.inline_keyboard
    assert [len(row) for row in rows] == [2, 2, 2, 1, 1], "the days go two to a row, then Back"
    await _press(chat, boundary, anchor, "Mon")
    await _press(chat, boundary, anchor, "Thu")
    await _press(chat, boundary, anchor, "Done")
    await boundary.text(chat.message_update("weekly digest"), None)
    await _press(chat, boundary, anchor, "Confirm")

    (saved,) = await book.list()
    assert saved.when == Repeat(frozenset({0, 3}), time(9, 0))


@pytest.mark.asyncio
async def test_create_offers_no_schedule_where_the_host_manages_none() -> None:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject(PROJECT, "remote-agents", "infra", "Registered"),),
            sessions=_Launcher(),
            profiles=(ProfileAvailability("claude", True),),
        ),
        profiles=(ProfileAvailability("claude", True),),
        names=profile_names(),
    )
    chat = FakeChat()
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await _press(chat, boundary, anchor, "remote-agents")
    await _press(chat, boundary, anchor, "New session")

    assert not any("Schedule" in label for label in _labels(chat.messages[anchor]))


def _saved(schedule_id: str, *, paused: bool = False, hour: int = 9) -> Schedule:
    return Schedule(
        id=schedule_id,
        project_id=ProjectId(PROJECT),
        profile_id=ProfileId("claude"),
        prompt="summarise the open pull requests and say which ones need me today",
        when=Repeat.weekdays(time(hour, 0)),
        paused=paused,
        next_fire_at=None if paused else datetime(2026, 10, 5, hour - 2, 0, tzinfo=UTC),
        created_at=NOW,
    )


async def _open_schedules(chat: FakeChat, boundary: PrivateBotBoundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await _press(chat, boundary, anchor, "Schedules")
    return anchor


@pytest.mark.asyncio
async def test_manage_lists_each_schedule_with_its_facts_and_its_message() -> None:
    store = MemoryScheduleStore(_saved("s1"), _saved("s2", paused=True, hour=18))
    boundary, _ = _bot(store)
    chat = FakeChat()

    anchor = await _open_schedules(chat, boundary)

    text = chat.messages[anchor].text
    assert "<b>1</b> · Claude in remote-agents\nweekdays 09:00 · next Mon 09:00\n" in text
    assert "<b>2</b> · Claude in remote-agents · <i>paused</i>\nweekdays 18:00\n" in text
    assert "<code>summarise the open pull requests …</code>" in text
    labels = _labels(chat.messages[anchor])
    assert "⏸️ Pause 1" in labels and "▶️ Resume 2" in labels and "🗑️ Delete 1" in labels


@pytest.mark.asyncio
async def test_manage_pause_shows_paused_and_drops_it_from_due() -> None:
    store = MemoryScheduleStore(_saved("s1"))
    boundary, book = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)

    await _press(chat, boundary, anchor, "Pause 1")

    assert "· <i>paused</i>" in chat.messages[anchor].text
    assert await store.due(datetime(2026, 10, 9, tzinfo=UTC)) == ()
    await _press(chat, boundary, anchor, "Resume 1")
    assert "next Mon 09:00" in chat.messages[anchor].text
    assert len(await store.due(datetime(2026, 10, 9, tzinfo=UTC))) == 1


@pytest.mark.asyncio
async def test_manage_delete_removes_the_row_on_one_press() -> None:
    """DEC-169: the 🗑 button deletes; the row above it names the schedule it removes."""
    store = MemoryScheduleStore(_saved("s1"))
    boundary, book = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)

    await _press(chat, boundary, anchor, "Delete 1")

    assert await book.list() == ()
    assert "No schedules" in chat.messages[anchor].text
    first = chat.messages[anchor].text.splitlines()[0]
    assert first.startswith("✅ <b>Deleted</b> · ") and " in " in first, first


@pytest.mark.asyncio
async def test_a_second_tap_on_the_same_delete_button_deletes_nothing_more() -> None:
    store = MemoryScheduleStore(_saved("s1"), _saved("s2"))
    boundary, book = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)
    token = next(
        button.callback_data
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
        if "Delete 1" in button.text
    )
    deleted: list[str] = []
    original = book.delete

    async def counted(schedule_id: str) -> bool:
        deleted.append(schedule_id)
        return await original(schedule_id)

    book.delete = counted  # type: ignore[method-assign]
    await boundary.callback(chat.press(token), None)
    await boundary.callback(chat.press(token, on=anchor), None)

    assert len(deleted) == 1, deleted
    assert len(await book.list()) == 1


@pytest.mark.asyncio
async def test_an_old_delete_question_button_redraws_the_list_and_deletes_nothing() -> None:
    store = MemoryScheduleStore(_saved("s1"))
    boundary, book = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)
    old = boundary.scheduling._callback("schedules.delete", "s1")
    boundary.callbacks.bind_pending(chat.chat_id, anchor)

    await boundary.callback(chat.press(old, on=anchor), None)

    assert len(await book.list()) == 1
    assert "Delete 1" in " ".join(
        b.text for row in chat.messages[anchor].reply_markup.inline_keyboard for b in row
    )


@pytest.mark.asyncio
async def test_manage_a_schedule_added_from_another_process_appears_after_the_watcher_fires() -> (
    None
):
    store = MemoryScheduleStore()
    boundary, _ = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)
    assert "No schedules" in chat.messages[anchor].text

    await store.add(_saved("s9"))  # the terminal surface's write, through the shared store
    drew = await boundary.redraw_schedules_if_open(chat.bot)

    assert drew is True
    assert "weekdays 09:00 · next Mon 09:00" in chat.messages[anchor].text
    assert await boundary.redraw_schedules_if_open(chat.bot) is False, "nothing new, no edit"


@pytest.mark.asyncio
async def test_manage_the_watcher_leaves_any_other_screen_alone() -> None:
    store = MemoryScheduleStore()
    boundary, _ = _bot(store)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    await store.add(_saved("s9"))

    assert await boundary.redraw_schedules_if_open(chat.bot) is False


@pytest.mark.asyncio
async def test_manage_no_schedules_entry_where_the_host_manages_none() -> None:
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=_Launcher()))
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert not any("Schedules" in label for label in _labels(chat.content_messages[0]))


@pytest.mark.asyncio
async def test_manage_a_long_list_is_paged() -> None:
    store = MemoryScheduleStore(
        *(_saved(f"s{index:02}", hour=9 + index % 10) for index in range(20))
    )
    boundary, _ = _bot(store)
    chat = FakeChat()
    anchor = await _open_schedules(chat, boundary)

    first = chat.messages[anchor]
    assert "· 20 · page 1/3" in first.text
    assert "🗑️ Delete 8" in _labels(first) and "🗑️ Delete 9" not in _labels(first)
    assert len(first.text) < 4096
    await _press(chat, boundary, anchor, "Next")
    second = chat.messages[anchor]
    assert "· 20 · page 2/3" in second.text
    assert "🗑️ Delete 9" in _labels(second) and "🗑️ Delete 16" in _labels(second)
    await _press(chat, boundary, anchor, "Pause 9")
    assert "· 20 · page 2/3" in chat.messages[anchor].text, "a pause lands back on its page"


@pytest.mark.asyncio
async def test_manage_a_redraw_that_stood_down_for_a_press_is_still_owed() -> None:
    store = MemoryScheduleStore()
    boundary, book = _bot(store)
    chat = FakeChat()
    await _open_schedules(chat, boundary)
    await store.add(_saved("s9"))
    reads = book._store.list  # noqa: SLF001

    async def pressed_meanwhile():
        boundary._handling_press = True  # noqa: SLF001 -- a press arriving during the read
        return await reads()

    book._store.list = pressed_meanwhile  # noqa: SLF001
    assert await boundary.redraw_schedules_if_open(chat.bot) is False
    book._store.list = reads  # noqa: SLF001
    boundary._handling_press = False  # noqa: SLF001

    assert await boundary.redraw_schedules_if_open(chat.bot) is True


@pytest.mark.asyncio
async def test_create_cancel_from_changing_the_message_keeps_it_and_returns_to_review() -> None:
    boundary, book = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "tomorrow 09:00")
    await _press(chat, boundary, anchor, "Daily")
    await boundary.text(chat.message_update("first draft"), None)
    await _press(chat, boundary, anchor, "Change the message")

    await boundary.text(chat.message_update("Cancel"), None)

    assert "first draft" in chat.messages[anchor].text
    assert any("Confirm" in label for label in _labels(chat.messages[anchor]))


@pytest.mark.asyncio
async def test_create_cancel_at_the_message_after_picking_days_returns_to_the_days() -> None:
    boundary, _ = _bot()
    chat = FakeChat()
    anchor = await _to_time_step(chat, boundary)
    await _press(chat, boundary, anchor, "tomorrow 09:00")
    await _press(chat, boundary, anchor, "Pick days")
    await _press(chat, boundary, anchor, "Tue")
    await _press(chat, boundary, anchor, "Done")

    await boundary.text(chat.message_update("Cancel"), None)

    assert "✅ Tue" in _labels(chat.messages[anchor])
