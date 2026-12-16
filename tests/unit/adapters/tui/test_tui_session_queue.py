"""The console's view of the agent's own queue: one row per held item, and a typed replacement.

The provider queue is not the local deferred message (that one is the relay's, and its row
says so). These cases pin the rows the detail draws, that a press binds the item that was
shown, and that a replacement is typed on a screen of its own whose text survives a partial
result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from backends import SessionUseCaseDouble, backend_for
from textual.widgets import Input, OptionList
from tui_feedback import announcements
from tui_positions import position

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

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("opencode"),
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Sessions(SessionUseCaseDouble):
    record: SessionRecord = field(default_factory=_record)
    entries: tuple[QueueEntry, ...] = ()
    cancels: list[QueueEntry] = field(default_factory=list)
    replacements: list[tuple[QueueEntry, str]] = field(default_factory=list)
    cancel_receipt: QueueReceipt = QueueReceipt(QueueMutation.CANCELLED)
    replace_receipt: QueueReceipt = QueueReceipt(QueueMutation.REPLACED)
    #: Whether a turn is running; a replacement is offered only when it is not.
    working_value: bool | None = False

    async def refresh_readiness(self):
        return (self.record,)

    async def list_sessions(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def working(self, _session_id):
        return self.working_value

    async def queued(self, _session_id):
        return self.entries

    async def cancel_queued(self, _session_id, entry):
        self.cancels.append(entry)
        if self.cancel_receipt.mutation is QueueMutation.CANCELLED:
            self.entries = tuple(item for item in self.entries if item.item_id != entry.item_id)
        return self.cancel_receipt

    async def replace_queued(self, _session_id, entry, text):
        self.replacements.append((entry, text))
        if self.replace_receipt.mutation is QueueMutation.REPLACED:
            self.entries = tuple(
                QueueEntry(item.item_id, item.delivery, text)
                if item.item_id == entry.item_id
                else item
                for item in self.entries
            )
        elif self.replace_receipt.mutation is QueueMutation.REMOVED_NOT_REPLACED:
            self.entries = tuple(item for item in self.entries if item.item_id != entry.item_id)
        return self.replace_receipt


def _app(sessions: _Sessions) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=lambda: (_EXISTING,),
                catalogue=(_EXISTING,),
            ),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


def _keys(app: RemoteAgentsTui) -> list[str]:
    return [option.id for option in app.screen.query_one("#choices", OptionList).options]


def _entry(text: str = "queued-one", *, item_id: str = "in_1", delivery=QUEUE_DELIVERY):
    return QueueEntry(item_id=item_id, delivery=delivery, text=text)


async def _detail(app: RemoteAgentsTui, pilot) -> None:
    await app.show_detail(str(app.services.backend.sessions.record.session_id))
    await pilot.pause()


async def test_the_agents_queue_draws_one_cancel_row_per_item() -> None:
    sessions = _Sessions(entries=(_entry("first"), _entry("second", item_id="in_2")))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert "Cancel queued message: first" in rows
    assert "Cancel queued message: second" in rows


async def test_only_a_queued_item_offers_replacement() -> None:
    sessions = _Sessions(entries=(_entry("steered", delivery=STEER_DELIVERY),))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert "Cancel queued message: steered" in rows
    assert not any(row.startswith("Replace queued message") for row in rows)


async def test_pressing_a_cancel_row_settles_exactly_the_item_it_named() -> None:
    sessions = _Sessions(entries=(_entry("first"), _entry("second", item_id="in_2")))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-cancel.1")
        await pilot.pause()
        said = announcements(app)
        step = position(app)

    assert [(entry.item_id, entry.text) for entry in sessions.cancels] == [("in_2", "second")]
    assert queue_sentence(QueueReceipt(QueueMutation.CANCELLED)) in said
    assert step == "SESSION_DETAIL"
    assert [entry.text for entry in sessions.entries] == ["first"]


async def test_a_message_the_agent_already_took_is_reported_as_gone() -> None:
    sessions = _Sessions(entries=(_entry(),), cancel_receipt=QueueReceipt(QueueMutation.GONE))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-cancel.0")
        await pilot.pause()
        warned = announcements(app, severity="warning")

    assert queue_sentence(QueueReceipt(QueueMutation.GONE)) in warned


async def test_replacing_opens_a_typed_screen_and_sends_once() -> None:
    sessions = _Sessions(entries=(_entry("old text"),))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-replace")
        await pilot.pause()
        assert position(app) == "QUEUE_REPLACE"
        entry = app.screen.query_one("#filter", Input)
        entry.value = "new text"
        await pilot.press("enter")
        await pilot.pause()
        said = announcements(app)
        step = position(app)

    assert [(item.text, text) for item, text in sessions.replacements] == [("old text", "new text")]
    assert queue_sentence(QueueReceipt(QueueMutation.REPLACED)) in said
    assert step == "SESSION_DETAIL", "a replacement returns to the detail it came from"


async def test_a_partial_replacement_keeps_the_text_in_front_of_the_owner() -> None:
    sessions = _Sessions(
        entries=(_entry("old text"),),
        replace_receipt=QueueReceipt(QueueMutation.REMOVED_NOT_REPLACED),
    )
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-replace")
        await pilot.pause()
        app.screen.query_one("#filter", Input).value = "new text"
        await pilot.press("enter")
        await pilot.pause()
        warned = announcements(app, severity="warning")
        step = position(app)
        kept = app.screen.query_one("#filter", Input).value
        status = str(app.screen.query_one("#status").content)

    assert queue_sentence(QueueReceipt(QueueMutation.REMOVED_NOT_REPLACED)) in warned
    assert step == "QUEUE_REPLACE", "the screen stays so the text can be sent deliberately"
    assert kept == "new text"
    assert "replacement was not sent" in status


async def test_an_uncertain_replacement_keeps_text_and_does_not_claim_replaced() -> None:
    sessions = _Sessions(
        entries=(_entry("old text"),),
        replace_receipt=QueueReceipt(QueueMutation.UNCERTAIN),
    )
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-replace")
        await pilot.pause()
        app.screen.query_one("#filter", Input).value = "new text"
        await pilot.press("enter")
        await pilot.pause()
        warned = announcements(app, severity="warning")
        step = position(app)
        kept = app.screen.query_one("#filter", Input).value
        status = str(app.screen.query_one("#status").content)

    assert queue_sentence(QueueReceipt(QueueMutation.UNCERTAIN)) in warned
    assert step == "QUEUE_REPLACE"
    assert kept == "new text"
    assert "withheld" in status and "could not be confirmed" in status
    assert "as it was" not in status
    assert [entry.text for entry in sessions.entries] == ["old text"]


async def test_an_uncertain_cancel_is_warned_and_never_claims_cancelled() -> None:
    sessions = _Sessions(
        entries=(_entry("still there"),),
        cancel_receipt=QueueReceipt(QueueMutation.UNCERTAIN),
    )
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("queue-cancel.0")
        await pilot.pause()
        warned = announcements(app, severity="warning")

    assert queue_sentence(QueueReceipt(QueueMutation.UNCERTAIN)) in warned
    assert all("Cancelled that queued message" not in said for said in warned)
    assert [entry.text for entry in sessions.entries] == ["still there"]


async def test_two_sessions_each_draw_their_own_queue() -> None:
    first, second = _record(), _record()
    sessions = _Sessions(record=first, entries=(_entry("mine"),))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert "Cancel queued message: mine" in rows
    assert sessions.record.session_id == first.session_id
    assert all(entry.item_id != second.session_id for entry in sessions.entries)


async def test_a_replacement_is_not_offered_while_a_turn_is_running() -> None:
    sessions = _Sessions(entries=(_entry("queued-one"),), working_value=True)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert "Cancel queued message: queued-one" in rows
    assert not any(row.startswith("Replace queued message") for row in rows)
