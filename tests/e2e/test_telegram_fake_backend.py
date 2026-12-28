from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from time import monotonic
from types import SimpleNamespace
from uuid import UUID

import pytest
from backends import (
    CODEX_HOST,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    accounts_of,
    backend_for,
    codex_host,
    declared_remote_defaults,
)
from fake_telegram import FakeChat
from owner_channels import recording_channels
from stop_results import (
    a_clean_stop,
    a_reader_for,
    a_verified_force_stop,
)
from telegram import InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import BadRequest, RetryAfter

from remote_agents.adapters.agents.registry import (
    glyph_of,
    profile_glyphs,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
from remote_agents.adapters.sqlite.database import (
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.inspection import inspect_capture
from remote_agents.adapters.telegram.presenters import MAX_TELEGRAM_TEXT_UNITS, unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.adapters.telegram.sessions import SessionScreens
from remote_agents.adapters.telegram.stops import StopController
from remote_agents.application.errors import SessionNotFoundError, StopNotPermittedError
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_TITLE,
    remote_control_default_line,
)
from remote_agents.application.session_actions import pane_is_attachable
from remote_agents.application.session_views import state_emoji, state_group
from remote_agents.application.stops import execute_stop
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles
from remote_agents.domain.remote_control import HostConnection, RemoteControlDefault
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.agent_usage import AgentLimits, UsagePart, UsageWindow
from remote_agents.ports.chat_view import GuidedEntry
from remote_agents.ports.terminal import TerminalObservation, TrustAnswer


def test_telegram_action_audit_accepts_the_closed_adapter_surface() -> None:
    """The roster is pinned here so widening the surface takes two deliberate edits.

    `trust` joined it on 2026-08-14 (DEC-016): a managed launch into a directory Claude Code
    has not been trusted for blocks on a dialog nobody can answer, so the launch times out
    and the owner is told only that it failed. The bot may already launch an agent into that
    project, which is strictly more power than trusting it -- so the addition removes a
    confusing failure rather than granting a new capability. It is the first addition since
    the surface was closed, and this test is what makes the next one visible too.

    `decline` joined it on 2026-09-09 (DEC-078), and it is the next one -- this test caught
    it, which is what it was for. The capability argument is the same shape and stronger: the
    bot may already force stop a session, which is strictly more power than declining one
    that has not started. What is genuinely new is not the power but the *absence of a
    confirmation step*, and that is why it needed a decision rather than only a roster entry.

    `schedule` joined it on 2026-10-02 (DEC-114): a launch at a set time that types the owner's
    message, through the same launch and guarded send the bot already drives -- recorded as a
    decision because nobody is at the keys when it runs.
    """
    completed = subprocess.run(
        [sys.executable, "tests/architecture/check_telegram_actions.py"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert (
        "launch/resume/list/inspect/graceful/cleanup/force/create-project/trust/decline/"
        "message/schedule/navigation" in completed.stdout
    )


@pytest.mark.asyncio
async def test_fake_backend_primitives_cover_read_only_inspection_and_confirmed_stop() -> None:
    session = SessionId(UUID(int=1))
    inspection = inspect_capture(b"ready\n")
    callbacks = CallbackStateStore()
    stops = StopController(callbacks)
    token = stops.offer(session, ProfileId("claude"), SessionState.RUNNING, None, "graceful", 7, 11)
    callbacks.bind_pending(11, 1)

    assert inspection.text == "ready"
    assert token is not None
    claimed = stops.claim(token, 7, 11, 1)
    assert claimed is not None and claimed.action == "graceful"


def test_fake_journey_contract_covers_commands_recovery_and_oversized_inspection() -> None:
    """Keep the owner journey discoverable without requiring a live Telegram account.

    *Three of this test's five assertions used to prove nothing.* It compared a **local
    literal** of the command list against itself — so it could not notice that Stage 2 added
    `/resume`, and indeed did not — and it closed with `assert "Back" != "Cancel"`, which is
    true of every program ever written. The surviving `expired is None` check carried the
    message "expired callbacks recover to Home", naming a screen Stage 2 abolished and a
    concept (expiry) DEC-011 retired before that.

    The command list is now read from the source of truth, so this test fails when the menu
    changes without it, which is the only version of this assertion worth having.
    """
    from remote_agents.adapters.telegram.service import _OWNER_COMMANDS

    unknown_token = CallbackStateStore().resolve("missing", owner_id=7, chat_id=11, message_id=1)
    attachment = inspect_capture(("x" * 30).encode(), telegram_limit=20)

    assert tuple(command.command for command in _OWNER_COMMANDS) == (
        "projects",
        "sessions",
        "limits",
        "settings",
        "help",
    )
    # Not "expired" — tokens have no clock (DEC-011). A token this store never minted is
    # simply unknown, and the boundary answers it with "That screen has moved on."
    assert unknown_token is None
    assert attachment.filename == "session-output.txt"
    assert attachment.attachment is not None


@pytest.mark.asyncio
async def test_stop_controller_rechecks_and_dispatches_against_fakes() -> None:
    session = SessionId(UUID(int=2))
    record = SessionRecord(
        session,
        ProjectId("opaque-editor"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-editor", "Claude", "regular", 2),
        SessionState.RUNNING,
        datetime(2026, 7, 31, tzinfo=UTC),
    )

    class Service:
        def __init__(self) -> None:
            self.called = False

        async def graceful_stop(self, _command):
            self.called = True
            return a_clean_stop()

    callbacks = CallbackStateStore()
    stops = StopController(callbacks)
    token = stops.offer(session, ProfileId("claude"), SessionState.RUNNING, None, "graceful", 7, 11)
    callbacks.bind_pending(11, 1)
    assert token is not None
    request = stops.claim(token, 7, 11, 1)
    assert request is not None
    service = Service()
    assert (
        await execute_stop(
            request.action,
            request.session_id,
            sessions=service,
            read_record=a_reader_for(record),
            profile_id=request.profile_id,
        )
    ).dispatched
    assert service.called


def _boundary(*records: SessionRecord) -> PrivateBotBoundary:
    """A boundary over a chat's worth of state, with no terminal behind it."""

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return list(records)

        async def refresh_readiness(self) -> None:
            return None

    return build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
        ),
    )


class _RenamingLauncher(SessionUseCaseDouble):
    """Holds one record and applies renames to it, so the detail can be re-read after one."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.renames: list[str | None] = []
        self.missing = False

    async def list_sessions(self):
        return [] if self.missing else [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def rename(self, session_id, label):
        if self.missing:
            # The type `SessionService.rename` actually raises, via `_require_session`. It is
            # a sibling of KeyError under LookupError, not a subclass — a double raising
            # KeyError here left the adapter's recovery branch dead behind a green test.
            raise SessionNotFoundError(str(session_id))
        self.renames.append(label)
        display = SessionDisplayIdentity(
            self.record.display.project_slug,
            self.record.display.agent_label,
            self.record.display.mode,
            self.record.display.sequence,
            label,
        )
        self.record = SessionRecord(
            self.record.session_id,
            self.record.project_id,
            self.record.profile_id,
            display,
            self.record.state,
            self.record.created_at,
        )
        return self.record


def _renameable(record: SessionRecord) -> tuple[PrivateBotBoundary, _RenamingLauncher]:
    launcher = _RenamingLauncher(record)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
    )
    return boundary, launcher


async def _open_rename(chat: FakeChat, boundary: PrivateBotBoundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Rename")), None)
    return anchor


@pytest.mark.asyncio
async def test_rename_asks_in_the_live_view_and_sends_nothing_beside_it() -> None:
    """An input box beside it would be a second reply markup, which takes the navigation
    keyboard off the owner's screen (owner, 2026-12-21)."""
    boundary, _ = _renameable(_a_running_session())
    chat = FakeChat()

    anchor = await _open_rename(chat, boundary)

    assert chat.messages[anchor].text.startswith("Reply with a name for this session.")
    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()


@pytest.mark.asyncio
async def test_rename_applies_the_new_name_and_redraws_the_detail() -> None:
    """The answer is consumed: the question and the owner's reply both leave with it."""
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    anchor = await _open_rename(chat, boundary)

    await boundary.text(chat.message_update("  release   review  "), None)

    assert launcher.renames == ["release review"], "collapsed whitespace, one call"
    assert "release review" in chat.messages[anchor].text
    assert "✏️ Rename" in [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ], "it lands back on the session's own menu"
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == [], "the answer is consumed, not kept"


@pytest.mark.asyncio
async def test_rename_refuses_a_name_the_rule_rejects_without_calling_the_store() -> None:
    """Re-asked in place rather than accepted and rejected downstream."""
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    anchor = await _open_rename(chat, boundary)

    await boundary.text(chat.message_update("x" * 41), None)

    assert launcher.renames == [], "nothing invalid reaches the store"
    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
    assert "up to 40 characters" in chat.messages[anchor].text
    assert "Reply with a name for this session." in chat.messages[anchor].text
    assert chat.owner_messages == [], chat.transcript()


@pytest.mark.asyncio
async def test_rename_skipped_leaves_the_session_exactly_as_it_was() -> None:
    """Declining to name something is not the same intent as clearing its name."""
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    anchor = await _open_rename(chat, boundary)

    await boundary.text(chat.message_update("Skip"), None)

    assert launcher.renames == [], "Skip must not reach the store at all"
    assert "✏️ Rename" in [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_rename_cancelled_leaves_the_session_as_it_was() -> None:
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    await _open_rename(chat, boundary)

    await boundary.text(chat.message_update("Cancel"), None)

    assert launcher.renames == []
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_rename_of_a_session_that_ended_under_the_owner_lands_on_the_list() -> None:
    """The step outlives the session it was opened for; the detail behind it does not."""
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    anchor = await _open_rename(chat, boundary)
    launcher.missing = True

    await boundary.text(chat.message_update("too late"), None)

    assert chat.messages[anchor].text.startswith("That session is no longer available.")
    assert "Nothing is running." in chat.messages[anchor].text
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


def _button(message, label: str) -> str:
    """The callback token behind a button, found by its label rather than its position.

    Rows move as screens gain and lose actions, and an index that silently points at
    `Back` produces a test that passes by doing nothing.
    """
    # A session row carries a relative age that drifts between runs, so a prefix is the only
    # stable handle on it -- but exact matches must win first, across the *whole* keyboard
    # rather than within the first row that happens to contain a prefix match. That was
    # claimed here and not done: scanning row by row, a screen offering both "Launch another"
    # and the bar's "Launch" answered a lookup for "Launch" with the body button, so the test
    # passed while pressing something else.
    #
    # The marker is stripped first: a navigation-bar button carries it exactly when the owner
    # is already inside that flow, so matching only the bare label would miss the tab in
    # precisely the case it is being pressed from.
    buttons = [button for row in message.reply_markup.inline_keyboard for button in row]
    for button in buttons:
        if unpadded(button.text).removeprefix("• ") == label:
            return button.callback_data
    for button in buttons:
        if unpadded(button.text).removeprefix("• ").startswith(label):
            return button.callback_data
    # A session picker reads `🟢 #7 Demo` and an action button `📄 Inspect` since the redesign:
    # the label a test names is the last token, behind a mark it did not write.
    for button in buttons:
        if unpadded(button.text).endswith(f" {label}"):
            return button.callback_data
    # A session picker reads `🟢 #7 Demo` since the redesign, and the tests that name a row by
    # its rendered identity (`Demo · Claude · regular · #1`) still find it: the picker ends with
    # the sequence and the project the identity begins with.
    parts = label.split(" · ")
    sequence = next((part for part in parts if part.startswith("#")), None)
    if sequence is not None:
        for button in buttons:
            if unpadded(button.text).endswith(f" {sequence} {parts[0]}"):
                return button.callback_data
    raise AssertionError(f"no {label!r} button in {message.text!r}")


@pytest.mark.asyncio
async def test_commands_render_in_place_and_leave_the_chat_holding_one_screen() -> None:
    """Four commands used to mean four screens, each keeping working buttons since Stage 1.

    This is the property the owner actually asked for, and it is a claim about the chat
    rather than about any single call: whatever the handlers did, what is *left* is one
    bot message and nothing the owner typed.
    """
    chat = FakeChat()
    boundary = _boundary()
    handlers = {
        "/start": boundary.start,
        "/launch": boundary.launch_command,
        "/sessions": boundary.sessions_command,
        "/limits": boundary.limits_command,
        "/help": boundary.help_command,
    }

    for command, handler in handlers.items():
        await handler(chat.message_update(command), None)

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == [], "a command the bot has answered is not part of the chat"
    # Home and Help both open with the same heading, so a heading check would not tell
    # which screen survived; "Stop and close" appears only on Help.
    assert "Stop and close" in chat.content_messages[0].text, (
        "the surviving screen is the last one asked for, not the first one drawn"
    )


@pytest.mark.asyncio
async def test_each_command_redraws_the_same_message_rather_than_adding_one() -> None:
    """The identity of the screen is the point — one message id, redrawn four times."""
    chat = FakeChat()
    boundary = _boundary()

    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    for command, handler in (
        ("/launch", boundary.launch_command),
        ("/sessions", boundary.sessions_command),
        ("/help", boundary.help_command),
    ):
        await handler(chat.message_update(command), None)

    assert [message.message_id for message in chat.content_messages] == [anchor]


@pytest.mark.asyncio
async def test_a_command_is_answered_before_it_is_taken_out_of_the_chat() -> None:
    """Render first, delete second: a failed render must not also swallow the command.

    Otherwise the owner sends `/sessions`, sees it vanish, and has nothing at all to read
    about why nothing happened.
    """
    chat = FakeChat()
    boundary = _boundary()

    async def _refuse(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the screen could not be drawn")

    boundary.view.render = _refuse  # type: ignore[method-assign]
    update = chat.message_update("/sessions")

    with pytest.raises(RuntimeError):
        await boundary.sessions_command(update, None)

    assert [message.text for message in chat.owner_messages] == ["/sessions"]


@pytest.mark.asyncio
async def test_a_command_whose_anchor_is_too_old_to_edit_still_leaves_one_screen() -> None:
    """The two deletions in one handler, and the reason they are both legitimate.

    A live view older than Telegram's 48-hour edit window forces a re-send, so answering
    one command retires the old anchor *and* consumes the command. Both are in the allowed
    set — a superseded screen of ours, and an owner input already answered — and what the
    chat is left holding is still exactly one message.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    stale = chat.content_messages[0].message_id
    chat.bot.edit_error = BadRequest("Message can't be edited")

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []
    assert chat.content_messages[0].message_id != stale, "the view moved to a writable message"
    assert stale not in chat.messages, "the message it could not edit is not left behind"


@pytest.mark.asyncio
async def test_a_command_screens_buttons_work_after_its_anchor_was_re_sent() -> None:
    """The token bookkeeping under a re-send: the new screen's buttons must resolve.

    This is the Stage 1 failure class in the shape Task 2.3 could reintroduce — a token
    minted for a screen that then moved to a different message id.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    chat.bot.edit_error = BadRequest("Message can't be edited")
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    chat.bot.edit_error = None
    anchor = chat.content_messages[0]

    await boundary.text(chat.message_update("Limits"), None)
    token = _button(anchor, "Refresh")
    state = boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=anchor.message_id)

    assert state is not None, "a button drawn on the re-sent screen must answer from it"


@pytest.mark.asyncio
async def test_guided_entry_leaves_the_live_view_and_nothing_else() -> None:
    """A search costs the chat nothing: not while it is open, and not once it is answered."""
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Projects"), None)
    search = _button(chat.messages[anchor], "Search")

    await boundary.callback(chat.press(search), None)

    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
    assert chat.messages[anchor].text.startswith("Reply with a project name.")

    await boundary.text(chat.message_update("Demo"), None)

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == [], "the answer is consumed, not kept"
    assert chat.content_messages[0].message_id == anchor
    assert "Demo" in str(chat.messages[anchor].reply_markup.inline_keyboard[0][0].text)


@pytest.mark.asyncio
async def test_guided_entry_that_is_refused_re_asks_without_accumulating() -> None:
    """Three failed attempts must cost the chat exactly what one does."""
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Projects"), None)
    search = _button(chat.messages[anchor], "Search")
    await boundary.callback(chat.press(search), None)

    for attempt in ("nothing-like-this", "still-nothing", "nope"):
        await boundary.text(chat.message_update(attempt), None)
        assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
        assert chat.owner_messages == [], chat.transcript()

    assert "No projects found" in chat.messages[anchor].text
    # The question is the only thing that carries *which* step is being re-asked: the notice
    # is the same string whatever action produced it, so without this a wrong action threaded
    # into the retry would ask for a session name after a project search and every other
    # assertion here would still pass.
    assert "Reply with a project name." in chat.messages[anchor].text

    await boundary.text(chat.message_update("Demo"), None)

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_guided_entry_cancelled_returns_to_its_picker() -> None:
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Projects"), None)
    search = _button(chat.messages[anchor], "Search")
    await boundary.callback(chat.press(search), None)

    await boundary.text(chat.message_update("cancel"), None)

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []
    # Back to the list of projects the search was opened from, not out of the flow.
    assert chat.messages[anchor].text.startswith("<b>Projects")


@pytest.mark.asyncio
async def test_a_re_ask_that_cannot_be_drawn_leaves_the_owner_a_way_to_answer() -> None:
    """The reason the question is redrawn before the refused answer is taken away.

    If Telegram refuses the edit — a rate limit, a 5xx — clearing first would lose what the
    owner typed with nothing on screen to say why. The step stays open either way.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Projects"), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Search")), None)
    asked = chat.messages[anchor].text
    chat.bot.edit_error = BadRequest("Too Many Requests")

    with pytest.raises(BadRequest):
        await boundary.text(chat.message_update("nothing-like-this"), None)

    assert chat.messages[anchor].text == asked, "the owner still has the question to answer"
    assert [message.text for message in chat.owner_messages] == ["nothing-like-this"], (
        "and still has what they typed, rather than losing both to a failed re-ask"
    )
    assert boundary._awaiting_text[(7, 11)].action == "projects.search"


def _inspectable_boundary(record: SessionRecord, output: str) -> PrivateBotBoundary:
    boundary = _boundary(record)

    async def _capture(_session_id) -> str:
        return output

    boundary.backend = replace(boundary.backend, capture=_capture)
    return boundary


@pytest.mark.asyncio
async def test_a_project_registered_since_the_service_started_is_named_in_the_sessions_list() -> (
    None
):
    """The console pane's defect, one surface over and milder.

    The bot refreshes its catalogue when a *picker* opens -- `projects.open`, `/projects`,
    `/launch` -- and the sessions list is not a picker. So a project registered while the
    service was running, launched into from the local surface, rendered here as the raw
    24-character opaque id until the owner happened to open Projects.

    The snapshot starts empty and the registry has the project, which is the state this
    process is in the moment the owner registers something.
    """

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [_an_unnamed_session()]

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(),
            refresh_catalogue=lambda: (CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
        ),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    anchor_id = chat.content_messages[0].message_id
    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor_id].reply_markup.inline_keyboard
        for button in row
    ]
    # The opaque id is what a stale snapshot draws, so its *absence* is the assertion that
    # discriminates. Asserting only that "Demo" appears would pass on a record whose stored
    # slug already said "Demo" -- which is not the state a real row is in: the store holds the
    # opaque id and the join is the only thing that ever turns it into a name.
    assert not any("a" * 24 in label for label in labels), labels
    assert any("Demo" in label for label in labels), labels


@pytest.mark.asyncio
async def test_closing_the_catalogue_gap_keeps_a_remembered_project_view() -> None:
    """The reason the gap close re-reads without going through `refresh_catalogue`.

    `refresh_catalogue` drops `_project_views` because *opening a picker* is where a new
    order is expected. A sessions render is not a picker, and dropping them from there would
    reshuffle a list the owner may be paging through -- the harm that method's own docstring
    warns about, arriving from a path that never opens a picker. A search view is the case
    that cannot be reconstructed, so it is the one worth pinning.
    """

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [_a_running_session()]

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(),
            refresh_catalogue=lambda: (CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
        ),
    )
    remembered = (CatalogProject("b" * 24, "Searched", "tests", "Registered"),)
    boundary._project_views["search"] = remembered
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert boundary._project_views.get("search") == remembered


@pytest.mark.asyncio
async def test_the_catalogue_is_not_re_read_for_a_listing_it_already_explains() -> None:
    """The ordinary case pays a set difference, not a registry read and a directory walk."""
    reads = 0

    def refresh() -> tuple[CatalogProject, ...]:
        nonlocal reads
        reads += 1
        return (CatalogProject("a" * 24, "Demo", "tests", "Registered"),)

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [_a_running_session()]

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            refresh_catalogue=refresh,
            sessions=_Launcher(),
        ),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert reads == 0


def _an_unnamed_session() -> SessionRecord:
    """A record as the store actually holds one: the project slug is the opaque id.

    `_a_running_session` names its project "Demo" in the display identity, which is fine for
    the tests that only need a row to press but useless for testing the *join* -- the assertion
    would pass without any catalogue at all. Every real row arrives like this one, because
    `SessionDisplayIdentity` is persisted at launch with the catalogue's `opaque_id` in it and
    the name is applied at render.
    """
    return replace(
        _a_running_session(),
        display=SessionDisplayIdentity("a" * 24, "Claude", "regular", 1),
    )


def _a_running_session(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId(UUID(int=7)),
        ProjectId("a" * 24),
        ProfileId("claude"),
        SessionDisplayIdentity("Demo", "Claude", "regular", 1),
        state,
        datetime(2026, 8, 10, tzinfo=UTC),
    )


class _TrustLauncher(SessionUseCaseDouble):
    """One FAILED Claude session whose pane is waiting on the folder-trust question."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.states = [TrustState.AWAITING]
        self.answered: list[SessionId] = []

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def trust_state(self, session_id):
        del session_id
        return self.states[0]

    async def answer_trust(self, command):
        self.answered.append(command.session_id)
        # What the real terminal does: answering clears the dialog, so the next capture no
        # longer matches and the row stops being offered.
        self.states[0] = TrustState.UNKNOWN
        return TrustAnswer(pressed=True, observed=TrustState.UNKNOWN)


def _trust_blocked() -> tuple[PrivateBotBoundary, _TrustLauncher]:
    """A session the lifecycle has recorded as blocked on the question, pane still asking.

    `SessionState.FAILED` until 2026-09-10, which was the state a trust-blocked launch landed
    in before sub-plan 1 gave it one of its own — and which, now that the row is gated on the
    record, is no longer a state that carries the button. A FAILED session whose pane really
    is asking stays FAILED: since DEC-081 only a launch or resume settle records `untrusted`,
    and `TRUST_REQUIRED` has no edge from FAILED. Its dialog is answered at the keyboard
    (DEC-047), so asserting the button over a FAILED record here would be asserting the defect
    the gate removed.
    """
    launcher = _TrustLauncher(_a_running_session(SessionState.UNTRUSTED))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    return boundary, launcher


async def _open_detail(chat: FakeChat, boundary: PrivateBotBoundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo \u00b7 Claude \u00b7 regular \u00b7 #1")),
        None,
    )
    return anchor


@pytest.mark.asyncio
async def test_a_session_waiting_on_folder_trust_is_offered_the_answer() -> None:
    """The whole point: a launch that failed on a question nobody could see gets a button.

    Before this the owner saw a FAILED session with no cause, because the pane was alive and
    blocked on a dialog the readiness check has no vocabulary for.
    """
    boundary, _ = _trust_blocked()
    chat = FakeChat()

    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]
    assert "Trust this project" in labels, labels


@pytest.mark.asyncio
async def test_pressing_trust_answers_the_question_and_the_row_goes() -> None:
    """Answered once, and the button does not survive the thing it answered."""
    boundary, launcher = _trust_blocked()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Trust this project")), None)

    assert launcher.answered == [launcher.record.session_id], "answered exactly once"
    assert "Trusted" in chat.messages[anchor].text, chat.messages[anchor].text


@pytest.mark.asyncio
async def test_a_session_not_waiting_on_trust_is_offered_no_such_row() -> None:
    """The guard that keeps a bare Enter away from a working agent.

    Answering ends in a confirming Enter, which means something to every agent in every
    pane, so a row offered when no dialog is on screen is a keypress into somebody's work.
    """
    boundary, launcher = _trust_blocked()
    launcher.states[0] = TrustState.UNKNOWN
    chat = FakeChat()

    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]
    assert "Trust this project" not in labels, labels


@pytest.mark.asyncio
async def test_inspect_document_is_its_own_message_and_goes_when_the_session_does() -> None:
    """The capture is a screen; the file beside it is not, and cannot be redrawn.

    So it is the one thing here that has to be taken back out deliberately — and only once
    the owner has actually left the session it came from, not the moment they press Back.
    """
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "x" * 5000)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)

    documents = [message for message in chat.content_messages if message.document is not None]
    assert len(documents) == 1, chat.transcript()
    assert documents[0].protect_content is True, "a captured pane must stay unforwardable"
    assert documents[0].filename == "session-output.txt"
    assert "attached as UTF-8 text" in chat.messages[anchor].text
    assert len(chat.content_messages) == 2, "the live view, and the file — nothing else"

    # Back into the same session's detail is not leaving it.
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Back")), None)
    assert documents[0].message_id in chat.messages, chat.transcript()

    # Leaving it for another screen is.
    await boundary.text(chat.message_update("Sessions"), None)

    assert documents[0].message_id not in chat.messages, chat.transcript()
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_a_launch_that_raises_lands_on_the_list_like_a_stop_does() -> None:
    """The recovery branch is keyed on the pending notice, not on stops.

    All five actions carrying a notice reach it -- the three stops, and launch and resume,
    which wait on a profile's readiness marker. The change that moved this branch onto the
    list was written about stops and applies to every one of them, so the other family is
    pinned here rather than left to be discovered by whoever next makes a launch raise.
    """
    session = _a_running_session()
    boundary = _boundary(session)

    class _FailingLauncher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [session]

        async def refresh_readiness(self) -> None:
            return None

        async def launch(self, _command):
            raise RuntimeError("the profile could not be started")

    boundary.backend = replace(boundary.backend, sessions=_FailingLauncher())
    # The launch guard checks the curated availability set before it reaches the launcher, so
    # without this the screen under test is "That agent is unavailable." and the except branch
    # is never entered.
    boundary.profiles = (ProfileAvailability("claude", True),)
    chat = FakeChat()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    # Minted straight onto the anchor rather than walked to through the wizard: the wizard is
    # Stage 2's subject and is about to change, while what this pins -- the except branch --
    # is not.
    token = boundary._callback("launch.profile", f"{'a' * 24}|claude", mutation=True)
    boundary.callbacks.bind_pending(11, anchor)

    await boundary.callback(chat.press(token, on=anchor), None)

    screen = chat.messages[anchor]
    assert screen.text.startswith("That action did not complete")
    assert "<b>Sessions</b> · 1  🟢 1" in screen.text, "it landed on the list, not on a dead end"
    labels = [
        unpadded(button.text) for row in screen.reply_markup.inline_keyboard for button in row
    ]
    assert "• Sessions" not in labels
    assert "Back" not in labels
    assert len(chat.content_messages) == 1, chat.transcript()


@pytest.mark.asyncio
async def test_a_stop_that_raises_lands_on_the_list_rather_than_a_dead_end() -> None:
    """The recovery screen is the last one a stop could strand the owner on.

    It is drawn when the action raises *after* its pending notice replaced the keyboard, so
    the owner is looking at a message with no buttons on it. It used to answer with Back and
    Home and the same "Open it again to see where it is now" that the refusal branch had
    already dropped for pointing at the screen the owner arrives on.
    """
    session = _a_running_session()
    boundary = _boundary(session)

    class _FailingLauncher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [session]

        async def refresh_readiness(self) -> None:
            return None

        async def graceful_stop(self, _command):
            raise RuntimeError("the terminal went away mid-stop")

    boundary.backend = replace(boundary.backend, sessions=_FailingLauncher())
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Stop and close")), None)

    screen = chat.messages[anchor]
    assert screen.text.startswith("That action did not complete")
    assert "Open it again" not in screen.text
    assert "<b>Sessions</b> · 1  🟢 1" in screen.text, (
        "it landed on the list, which still holds the session"
    )
    labels = [
        unpadded(button.text) for row in screen.reply_markup.inline_keyboard for button in row
    ]
    assert "Back" not in labels
    assert len(chat.content_messages) == 1, chat.transcript()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "button", "confirm"),
    [
        (SessionState.RUNNING, "Stop and close", None),
        (SessionState.PRESERVED, "Clean up", None),
        (SessionState.RUNNING, "Force stop", "Force stop"),
    ],
)
async def test_stopping_an_inspected_session_takes_its_document_with_it(
    state, button, confirm
) -> None:
    """Stopping a session is leaving it, so the file it produced goes too.

    `_release_attachment` is told what the next screen is *about*, and every action could
    answer that with the id it carries — right up until a stop stopped drawing a screen about
    its own session and started drawing the list. The id still said "this session", so the
    document was retained on behalf of a session that had just left the chat's only screen.

    Parametrized over all three members of `_LIST_LANDING_ACTIONS`, because the fix is a set
    and a set is only as good as its least-tested member: dropping `cleanup` or
    `force.confirmed` from it would otherwise leave every test green. Force goes through its
    confirmation, which is the screen that legitimately keeps the document — so this also
    pins that the release happens on the confirmed press and not the first one.
    """
    session = _a_running_session(state)
    boundary = _inspectable_boundary(session, "x" * 5000)

    stopped: list[str] = []

    class _StoppingLauncher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [] if stopped else [session]

        async def refresh_readiness(self) -> None:
            return None

        async def graceful_stop(self, _command):
            stopped.append("graceful")
            return a_clean_stop(session.session_id)

        async def cleanup(self, _command) -> None:
            stopped.append("cleanup")

        async def force_stop(self, _command):
            stopped.append("force")
            return a_verified_force_stop()

    boundary.backend = replace(boundary.backend, sessions=_StoppingLauncher())
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)
    documents = [message for message in chat.content_messages if message.document is not None]
    assert len(documents) == 1, chat.transcript()

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Back")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], button)), None)
    if confirm is not None:
        # The confirmation is about this session, so the document is still here.
        assert documents[0].message_id in chat.messages, "the confirmation has not left it yet"
        await boundary.callback(chat.press(_button(chat.messages[anchor], confirm)), None)

    assert stopped, "the stop has to have actually run, or this proves nothing"
    assert documents[0].message_id not in chat.messages, chat.transcript()
    assert len(chat.content_messages) == 1, "the live view alone — the file left with its session"


@pytest.mark.asyncio
async def test_a_capture_small_enough_to_read_leaves_no_file_behind() -> None:
    """Only an oversized capture becomes a document; a short one is just the screen."""
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "ready\n")
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)

    assert [message.document for message in chat.content_messages] == [None]
    assert "ready" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_inspecting_the_same_session_twice_leaves_one_document_not_two() -> None:
    """The second inspect passes the release check untouched — its session has not changed.

    So without an unconditional retire, the first document is orphaned: nothing tracks it
    any more, and no later navigation can ever take it out. A permanent extra message
    holding whatever the pane had printed.
    """
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "x" * 5000)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    row = _button(chat.messages[anchor], "Demo · Claude · regular · #1")
    await boundary.callback(chat.press(row), None)

    for _ in range(3):
        await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)
        await boundary.callback(chat.press(_button(chat.messages[anchor], "Back")), None)

    documents = [message for message in chat.content_messages if message.document is not None]
    assert len(documents) == 1, chat.transcript()

    await boundary.text(chat.message_update("Sessions"), None)

    assert [message.document for message in chat.content_messages] == [None], chat.transcript()


@pytest.mark.asyncio
async def test_a_confirmation_about_the_session_is_not_leaving_the_session() -> None:
    """A stop token names `session:profile`, so an exact comparison reads its confirmation
    dialog as a screen about something else.

    The owner opens Force stop, reads it, and cancels — never having left the session — and
    the capture they were reading is gone.
    """
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "x" * 5000)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Back")), None)
    document = next(message for message in chat.content_messages if message.document is not None)

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Force stop")), None)

    assert document.message_id in chat.messages, (
        "a dialog about the session is not a screen about something else"
    )
    assert "cannot be undone" in chat.messages[anchor].text, "and it really is the dialog"


@pytest.mark.asyncio
async def test_a_twelve_interaction_journey_ends_with_one_live_view_and_no_transcript() -> None:
    """The Stage 2 gate, stated as the owner would state it.

    Twelve interactions covering every shape this stage changed — commands, presses, a
    guided text step, and a capture that produces a file — and at the end the chat holds
    one bot message and nothing at all that the owner typed. Every intermediate assertion
    in the other tests is a claim about a mechanism; this is the claim about the chat.

    *Declared deviation from the gate's itemisation.* The gate lists the twelve as
    `home → launch → search → profile → sessions → detail → inspect → back → home → help →
    sessions → home`. Two differences, neither reducing coverage: a search is not one
    interaction but two, since the box has to be answered before a project can be picked;
    and the tail is `home → help` rather than `help → sessions → home`, because the claim
    is about what the chat is left holding and `/help` exercises the command path the
    trailing `sessions → home` would only repeat.
    """
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "x" * 5000)
    boundary.profiles = (ProfileAvailability("claude", True),)
    chat = FakeChat()

    async def press(label: str) -> None:
        await boundary.callback(chat.press(_button(chat.messages[anchor], label)), None)

    await boundary.start(chat.message_update("/start"), None)  # 1
    anchor = chat.content_messages[0].message_id
    await boundary.text(chat.message_update("Projects"), None)  # 2
    await press("Search")  # 3
    await boundary.text(chat.message_update("Demo"), None)  # 4
    await press("Demo")  # 5 — profiles
    await boundary.text(chat.message_update("Sessions"), None)  # 6
    await boundary.sessions_command(chat.message_update("/sessions"), None)  # 7
    await press("Demo · Claude · regular · #1")  # 8 — detail
    await press("Inspect")  # 9
    # Checked mid-journey: an end-state assertion alone would be satisfied by a journey in
    # which the capture never produced a file at all, which is not the journey being claimed.
    assert [message.document for message in chat.content_messages].count(None) == 1, (
        "the inspect step is meant to put a file in the chat, or step 10 proves nothing"
    )
    await press("Back")  # 10 — detail again
    await boundary.text(chat.message_update("Sessions"), None)  # 11
    await boundary.help_command(chat.message_update("/help"), None)  # 12

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == [], chat.transcript()
    assert chat.content_messages[0].message_id == anchor, "and it was the same message throughout"
    # Home and Help both open with this heading, so the heading alone proves nothing about
    # where the journey ended; "Stop and close" appears only on Help.
    assert "Stop and close" in chat.content_messages[0].text, chat.content_messages[0].text[:120]


@pytest.mark.asyncio
async def test_a_message_the_bot_never_asked_for_is_left_where_the_owner_put_it() -> None:
    """The negative half of the single-screen rule, and the only one stated as a prohibition.

    Deletion is permitted for a superseded screen of ours, a consumed input of the owner's,
    and an unanswered question of ours — and for nothing else. Unsolicited owner chatter is
    the "nothing else": deleting it would tidy the chat and would be the adapter removing a
    message it never acted on. Today that rests entirely on `text()` returning early when no
    step is open, which is a single line nothing was pinning; a future handler that starts
    consuming stray input would satisfy every other test in this file.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id

    await boundary.text(chat.message_update("just thinking out loud"), None)

    assert [message.text for message in chat.owner_messages] == ["just thinking out loud"], (
        "a message the bot never asked for and never answered is not ours to delete"
    )
    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.content_messages[0].message_id == anchor, "and it did not redraw over the silence"


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [["release review"], ["x" * 41, "release review"], ["Cancel"]])
async def test_the_whole_journey_sends_one_keyboard_and_no_other_markup(answers) -> None:
    """Telegram keeps one reply markup per chat, so any other one takes the keyboard's place
    (owner, 2026-12-21). Every send is read, not what the chat is left holding: a box that was
    sent and deleted again had already done the harm."""
    boundary, launcher = _renameable(_a_running_session())
    chat = FakeChat()
    markups: list[object] = []
    send = chat.bot.send_message

    async def recorded(**arguments):
        markups.append(arguments.get("reply_markup"))
        return await send(**arguments)

    chat.bot.send_message = recorded
    await boundary.open_chat(chat.bot)

    anchor = await _open_rename(chat, boundary)
    for answer in answers:
        await boundary.text(chat.message_update(answer), None)

    keyboards = [markup for markup in markups if isinstance(markup, ReplyKeyboardMarkup)]
    assert len(keyboards) == 1, markups
    others = [markup for markup in markups if markup not in keyboards and markup is not None]
    assert all(isinstance(markup, InlineKeyboardMarkup) for markup in others), others
    assert launcher.renames == [answer for answer in answers if answer == "release review"]
    assert [message.message_id for message in chat.content_messages] == [anchor]


async def _open_a_search(chat: FakeChat, boundary: PrivateBotBoundary, anchor: int) -> None:
    await boundary.text(chat.message_update("Projects"), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Search")), None)


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["/start", "/launch", "/sessions", "/limits", "/help"])
async def test_a_command_takes_an_unanswered_question_with_it(command: str) -> None:
    """Leaving a guided step by a command suspends it: the command's screen replaces the
    question and offers the way back."""
    chat = FakeChat()
    boundary = _boundary()
    handlers = {
        "/start": boundary.start,
        "/launch": boundary.launch_command,
        "/sessions": boundary.sessions_command,
        "/limits": boundary.limits_command,
        "/help": boundary.help_command,
    }
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    await _open_a_search(chat, boundary, anchor)
    assert chat.messages[anchor].text.startswith("Reply with a project name."), "it is open"

    await handlers[command](chat.message_update(command), None)
    assert _button(chat.messages[anchor], "Return to input")

    assert len(chat.content_messages) == 1, chat.transcript()
    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_navigating_away_by_button_takes_the_unanswered_question_with_it() -> None:
    """Projects → Search → Sessions, three times, leaves one screen and no open question."""
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id

    for _ in range(3):
        await _open_a_search(chat, boundary, anchor)
        await boundary.text(chat.message_update("Sessions"), None)
        assert len(chat.content_messages) == 1, chat.transcript()
        await boundary.callback(chat.press(_button(chat.messages[anchor], "Cancel input")), None)

    assert chat.owner_messages == []


@pytest.mark.asyncio
async def test_opening_a_second_question_does_not_orphan_an_older_ones_box() -> None:
    """A step 0.88.0 opened still has an input box in the chat, and the slot holding its id is
    about to be overwritten; the box must go first.

    Driven directly rather than through the UI: today every route to a guided step passes
    through a screen that already abandons the open one, so no sequence of presses reaches
    this. That makes the guard defence for a screen layout that does not exist yet — which
    is worth keeping and therefore worth pinning, since a test that can only be satisfied
    by the *other* protection proves nothing about this one.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.start(chat.message_update("/start"), None)
    anchor = chat.content_messages[0].message_id
    query = chat.press("unused").callback_query

    box = await chat.bot.send_message(chat_id=11, text="Reply with a project name.")
    boundary._save_entry(GuidedEntry("launch.search", "search", box.message_id))
    await boundary._begin_guided_text_entry(query, "resume.search", "search")

    assert box.message_id not in chat.messages, chat.transcript()
    assert [m.message_id for m in chat.content_messages] == [anchor], chat.transcript()
    assert boundary._awaiting_text[(7, 11)].action == "resume.search"


@pytest.mark.asyncio
async def test_a_document_telegram_refuses_to_delete_is_retried_not_forgotten() -> None:
    """`discard` swallowing the refusal internally used to make the documented retry a lie.

    The id was cleared on the assumption the delete worked, so the surviving file was
    untracked and no later navigation could ever remove it.
    """
    session = _a_running_session()
    boundary = _inspectable_boundary(session, "x" * 5000)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Inspect")), None)
    document = next(m for m in chat.content_messages if m.document is not None)

    original = chat.bot.delete_message

    async def _refuse(**kwargs: object) -> None:
        if kwargs["message_id"] == document.message_id:
            raise BadRequest("Message can't be deleted")
        await original(**kwargs)

    chat.bot.delete_message = _refuse
    await boundary.text(chat.message_update("Sessions"), None)
    assert document.message_id in chat.messages, "Telegram refused, so it is still there"
    assert boundary._attachment is not None, "and it must still be tracked, or it is lost"

    chat.bot.delete_message = original
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert document.message_id not in chat.messages, "the next navigation really does retry"
    assert boundary._attachment is None


def _finished(session: SessionRecord) -> AgentActivity:
    return AgentActivity(
        session_id=str(session.session_id),
        kind=ActivityKind.COMPLETED,
        detail="Ran the suite.",
        observed_at=datetime(2026, 8, 11, 14, 5, tzinfo=UTC),
    )


async def _notify(chat: FakeChat, boundary: PrivateBotBoundary, activity: AgentActivity) -> int:
    """Deliver one activity into the chat and answer which message it became.

    A pass that sends anything also moves the live view below it, so *two* messages can be new.
    The anchor is the one that is not the notification.
    """
    boundary.notifier.attach(chat.bot)
    before = {message.message_id for message in chat.content_messages}
    assert await boundary.notifier.deliver([activity]) == 1
    anchor = boundary.view.anchor()
    new = [
        message
        for message in chat.content_messages
        if message.message_id not in before and message.message_id != anchor
    ]
    assert len(new) == 1, chat.transcript()
    return new[0].message_id


@pytest.mark.asyncio
async def test_a_notification_stands_beside_the_live_view_rather_than_replacing_it() -> None:
    """Sub-plan 1 left this chat with exactly one bot message. A notification is the first
    thing entitled to be a second one, and it may not take the screen to do it."""
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    notification = await _notify(chat, boundary, _finished(record))

    anchor = boundary.view.anchor()
    assert notification != anchor, "the notification took over the live view"
    assert "Sessions" in chat.messages[anchor].text
    assert "✅ <b>Finished its work</b>" in chat.messages[notification].text
    assert len(chat.content_messages) == 2, chat.transcript()


@pytest.mark.asyncio
async def test_navigating_the_live_view_leaves_the_notification_in_the_chat() -> None:
    """The live view redraws and prunes its own message's tokens. A notification is not its
    message, so neither the redraw nor the prune may reach it."""
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    notification = await _notify(chat, boundary, _finished(record))
    open_session = _button(chat.messages[notification], "Open session")

    await boundary.text(chat.message_update("Projects"), None)
    await boundary.text(chat.message_update("Sessions"), None)

    assert notification in chat.messages, chat.transcript()
    assert "✅ <b>Finished its work</b>" in chat.messages[notification].text
    assert (
        boundary.callbacks.resolve(open_session, owner_id=7, chat_id=11, message_id=notification)
        is not None
    ), "navigating the live view pruned a token it does not own"


@pytest.mark.asyncio
async def test_the_notification_button_opens_the_session_and_consumes_the_notification() -> None:
    """The press opens the session, and the notification that offered it goes.

    This reverses what Task 3.3 originally pinned. That test asserted the notification survived
    its own press, which the plan asked for — and the owner's acceptance run showed what it
    actually produces: a chat filling with alerts already acted on, each still offering the
    button just pressed, each pushing the menu further out of view. An answered question of
    ours is one of the four things `LiveView.discard` has always permitted; nothing needed
    relaxing, only applying.
    """
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    notification = await _notify(chat, boundary, _finished(record))
    token = _button(chat.messages[notification], "Open session")

    press = chat.press(token)
    await boundary.callback(press, None)

    assert press.callback_query.answers == [None], "the button was refused"
    anchor = boundary.view.anchor()
    assert "<b>Demo · Claude</b> #1" in chat.messages[anchor].text
    assert "✏️ Rename" in [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ], "the press opened the session detail, not some other screen"
    assert notification not in chat.messages, chat.transcript()
    assert len(chat.content_messages) == 1, chat.transcript()
    assert (
        boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=notification) is None
    ), "a token outlived the message it was drawn on"


@pytest.mark.asyncio
async def test_a_notification_moves_the_menu_below_it_so_it_stays_reachable() -> None:
    """Telegram orders a chat by send time, so a notification always lands below the menu.

    Editing the anchor in place cannot answer that — the message stays where it was sent — so
    the live view is re-sent beneath whatever arrived. Reported by the owner from the real
    client: the menu was being pushed out of view as notifications accumulated.
    """
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    first_anchor = chat.content_messages[0].message_id
    sessions_token = chat.messages[first_anchor].reply_markup.inline_keyboard[0][0].callback_data

    notification = await _notify(chat, boundary, _finished(record))

    moved = boundary.view.anchor()
    assert moved != first_anchor, "the live view did not move"
    assert first_anchor not in chat.messages, "the old screen was left in the chat"
    assert [message.message_id for message in chat.content_messages] == [notification, moved], (
        "the menu must be the newest message in the chat"
    )
    assert (
        boundary.callbacks.resolve(sessions_token, owner_id=7, chat_id=11, message_id=moved)
        is not None
    ), "moving the screen killed the keyboard on it"


@pytest.mark.asyncio
async def test_the_menu_stays_at_the_bottom_as_one_session_keeps_reporting() -> None:
    """Three reports, one message, one buzz, and the menu still the last thing in the chat.

    The count is the change the owner asked for: three turns used to be three messages, each
    one pushing the menu further up and each still offering a button for the same session.
    The menu's position is the property that has to survive it -- and it survives for a
    different reason now, since only the first report creates a message at all. The two after
    it are written into that one where it sits, so the message id never moves, nothing arrives
    on the owner's phone again, and the menu is never re-sent to get back below it.
    """
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    for index in range(3):
        boundary.notifier.attach(chat.bot)
        await boundary.notifier.deliver(
            [
                AgentActivity(
                    session_id=str(record.session_id),
                    kind=ActivityKind.COMPLETED,
                    detail=f"run {index}",
                    observed_at=datetime(2026, 8, 11, 14, 5 + index, tzinfo=UTC),
                )
            ]
        )
        # No window to step past any more (DEC-048): each `run N` is a fresher `completed`
        # behind a `completed`, so it is amended into the standing message rather than sent.
        # The assertions below are about the menu staying beneath it, which is unchanged.

    assert chat.content_messages[-1].message_id == boundary.view.anchor(), chat.transcript()
    assert "Sessions" in chat.messages[boundary.view.anchor()].text
    assert len(chat.content_messages) == 2, "one notification and one menu"
    notification = next(
        message for message in chat.content_messages if message.message_id != boundary.view.anchor()
    )
    assert "run 2" in notification.text, "the newest report is on it"
    assert "run 0" not in notification.text, "just the last of them, not a pile of them"
    assert notification.text.count("Finished its work") == 1, (
        "one sentence, however many turns said it"
    )
    assert any(
        unpadded(button.text) == "Open session"
        for row in notification.reply_markup.inline_keyboard
        for button in row
    ), "an amendment that drops the keyboard leaves nothing to press"


@pytest.mark.asyncio
async def test_a_notification_button_still_resolves_after_a_re_composition(tmp_path) -> None:
    """Sub-plan 1's durability, on a message the anchor does not own.

    A restart re-reads the anchor and redraws the live view into it; the notification is a
    different message, so the only thing that can make its button survive is the token store
    being durable and the token being bound to a message id rather than to a process.
    """
    record = _a_running_session()
    database = tmp_path / "sessions.sqlite3"
    connection = open_ui_database(ui_database_path(database))

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [record]

        async def refresh_readiness(self) -> None:
            return None

    before = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Launcher()),
        callbacks=SQLiteCallbackStateStore(connection),
        anchors=SQLiteChatViewStore(connection),
    )
    chat = FakeChat()
    await before.sessions_command(chat.message_update("/sessions"), None)
    notification = await _notify(chat, before, _finished(record))
    open_session = _button(chat.messages[notification], "Open session")
    connection.close()

    reopened = open_ui_database(ui_database_path(database))
    after = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Launcher()),
        callbacks=SQLiteCallbackStateStore(reopened),
        anchors=SQLiteChatViewStore(reopened),
    )
    press = chat.press(open_session)
    await after.callback(press, None)

    assert press.callback_query.answers == [None], (
        "the restarted service refused a notification it had sent"
    )
    assert "<b>Demo · Claude</b> #1" in chat.messages[after.view.anchor()].text
    assert notification not in chat.messages, (
        "the restarted service resolved the button but did not consume the notification"
    )


@pytest.mark.asyncio
async def test_a_notification_press_does_not_make_it_the_live_view(tmp_path) -> None:
    """The one message of ours that is deliberately not a screen.

    Every press adopts the message it came from as the anchor when the chat has none recorded
    — a recovery for a composition that never wrote one, and right for every screen. A
    notification is not a screen: adopting it would make the next render edit the session
    detail *over* the notification, consuming the message the runbook promises survives
    pruning. The state is reachable rather than theoretical — a restored database
    (`docs/database-recovery.md`) leaves a chat with sessions, hooks and no anchor row.
    """
    record = _a_running_session()

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return [record]

        async def refresh_readiness(self) -> None:
            return None

    connection = open_ui_database(ui_database_path(tmp_path / "sessions.sqlite3"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Launcher()),
        callbacks=SQLiteCallbackStateStore(connection),
        anchors=SQLiteChatViewStore(connection),
    )
    chat = FakeChat()

    # No screen has ever been drawn: the chat has no anchor at all.
    assert boundary.view.anchor() is None
    notification = await _notify(chat, boundary, _finished(record))

    press = chat.press(_button(chat.messages[notification], "Open session"))
    await boundary.callback(press, None)

    assert press.callback_query.answers == [None], "the button was refused"
    assert boundary.view.anchor() != notification, "the notification became the live view"
    assert notification not in chat.messages, "the notification should have been consumed"
    # The detail was drawn into a message of its own rather than over the notification: had the
    # notification been adopted, discarding it afterwards would have deleted the live view too.
    assert "<b>Demo · Claude</b> #1" in chat.messages[boundary.view.anchor()].text


@pytest.mark.asyncio
async def test_a_session_with_several_things_to_say_costs_the_chat_one_message() -> None:
    """The grouping, at the surface the owner actually sees.

    The unit tests prove one message is *built*; this proves one message is what lands in the
    chat, and — the part only an end-to-end run can check — that the menu is still the last
    thing in it afterwards. The move-to-bottom runs once per pass rather than once per
    notification, so a pass that grouped its sends but moved per observation would leave the
    same visible result here while re-sending the owner's screen twice for nothing.
    """
    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    before = len(chat.content_messages)
    boundary.notifier.attach(chat.bot)

    await boundary.notifier.deliver(
        [
            AgentActivity(
                session_id=str(record.session_id),
                kind=kind,
                detail=detail,
                observed_at=datetime(2026, 8, 11, 14, 5 + index, tzinfo=UTC),
            )
            for index, (kind, detail) in enumerate(
                (
                    (ActivityKind.COMPLETED, "Ran the suite."),
                    (ActivityKind.NEEDS_ANSWER, "Overwrite config.toml?"),
                )
            )
        ]
    )

    # One new message in the chat, not two: the menu is *moved* below the notification -- the
    # anchor is deleted and re-sent -- so it does not add to the count, and two observations
    # cost the chat exactly one message.
    assert len(chat.content_messages) == before + 1, chat.transcript()
    notification = chat.content_messages[-2]
    assert "Ran the suite." in notification.text
    assert "Overwrite config.toml?" in notification.text
    assert chat.content_messages[-1].message_id == boundary.view.anchor()
    assert "Sessions" in chat.messages[boundary.view.anchor()].text


class _AttachableLauncher(SessionUseCaseDouble):
    """One session and one pane observation, counting who was asked what.

    Faithful to `SessionService` on the point this test is about: `copy_attach` answers from
    `pane_is_attachable` and then builds a command, exactly as the real one does, so a stub
    that always said yes cannot absorb a change here.

    What that does **not** buy, stated because the shape invites the wrong reading: because
    this double applies the rule itself, the reply half never reaches the real
    `SessionService.copy_attach` and so cannot notice *it* losing the ownership check. That is
    covered where it lives — `tests/unit/application/test_commands.py` drives the real service
    over four ownership cases.

    The counters are the rest of the point. The detail's row gate is *one* `inspect`; pressing
    the row is *one* `copy_attach` and no inspect at all. Before this task the press was three
    pane reads for one answer, and nothing rendered could see it.
    """

    def __init__(self, record: SessionRecord, observation: TerminalObservation | None) -> None:
        self.record = record
        self.observation = observation
        self.ended = False
        self.inspects = 0
        self.attach_calls = 0

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def inspect(self, query: object) -> TerminalObservation | None:
        del query
        self.inspects += 1
        return self.observation

    async def copy_attach(self, session_id: object) -> str | None:
        del session_id
        self.attach_calls += 1
        if self.ended:
            # What `SessionService.copy_attach` actually raises, from its own
            # `_require_session`, when the row has gone since the row was drawn.
            raise SessionNotFoundError(str(self.record.session_id))
        if not pane_is_attachable(self.observation, self.record):
            return None
        return "tmux attach -t ra-demo"


def _an_owned_pane(record: SessionRecord) -> TerminalObservation:
    return TerminalObservation(
        record.session_id,
        True,
        False,
        project_id=record.project_id,
        profile_id=record.profile_id,
    )


def _attachable(present: bool) -> tuple[PrivateBotBoundary, _AttachableLauncher]:
    record = _a_running_session()
    launcher = _AttachableLauncher(record, _an_owned_pane(record) if present else None)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
    )
    return boundary, launcher


async def _open_detail(chat: FakeChat, boundary: PrivateBotBoundary) -> int:
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    return anchor


def test_the_bot_keeps_no_ownership_predicate_of_its_own() -> None:
    """The named predicate is gone. **Only the name** — this line proves nothing wider.

    `_can_copy_attach` re-derived `application/services.copy_attach`'s ownership comparison —
    live-or-preserved, same project, same profile — inside the adapter. Two copies of a rule
    DEC-021 requires identical is one copy plus a future divergence, and the divergence would
    be silent: both would keep answering the same way until the day the application's changed.

    A `hasattr` check cannot say that. A re-derivation under any other name, or inline in
    `_detail_reply`, passes it — which is exactly the trap Stage 2 recorded and every other
    sweep in this stage is shaped around. The shape guard lives in
    `tests/unit/adapters/test_attach_ownership_is_asked_not_restated.py`, which sweeps both
    frontend trees for the pane conditions the rule is made of. This test keeps the narrow
    claim its assertion supports: the old name is not back.
    """
    assert not hasattr(PrivateBotBoundary, "_can_copy_attach")


@pytest.mark.asyncio
async def test_pressing_copy_attach_asks_the_use_case_once() -> None:
    """One question, one answer — and the pane is not inspected on the side to reach it."""
    boundary, launcher = _attachable(present=True)
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    inspects_to_draw, attach_calls_to_draw = launcher.inspects, launcher.attach_calls

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Copy attach")), None)

    assert launcher.attach_calls - attach_calls_to_draw == 1, "the press asks exactly once"
    assert launcher.inspects - inspects_to_draw == 0, "and never inspects the pane itself"
    assert attach_calls_to_draw == 0, "drawing the row costs no command lookup"
    assert inspects_to_draw == 1, "drawing the row costs one pane read, as it always did"
    assert "tmux attach -t ra-demo" in chat.messages[anchor].text


@pytest.mark.asyncio
async def test_the_row_is_offered_only_when_there_is_a_pane_behind_it() -> None:
    """Row presence stays this surface's own choice; the rule behind it is now shared."""
    offered, _ = _attachable(present=True)
    withheld, _ = _attachable(present=False)
    shown, hidden = FakeChat(), FakeChat()

    shown_anchor = await _open_detail(shown, offered)
    hidden_anchor = await _open_detail(hidden, withheld)

    assert _button(shown.messages[shown_anchor], "Copy attach")
    with pytest.raises(AssertionError, match="no 'Copy attach' button"):
        _button(hidden.messages[hidden_anchor], "Copy attach")


@pytest.mark.asyncio
async def test_the_refusal_wording_is_unchanged_when_the_pane_has_gone() -> None:
    """Word for word, including the full stop — rewording this sentence is a UI change.

    Reached by letting the pane go *between* the render and the press, which is the only way
    to see this path now that the row is absent when the answer is already no.
    """
    boundary, launcher = _attachable(present=True)
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    launcher.observation = None

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Copy attach")), None)

    assert chat.messages[anchor].text == (
        "Copy Attach is unavailable: this session has no pane on this host any more."
    )


@pytest.mark.asyncio
async def test_a_session_ending_between_the_row_and_the_press_is_refused_in_words() -> None:
    """A refusal, not a traceback — the one behavioural delta Task 3.4 would have made.

    The predicate this task removed reached only `inspect`, which answers `None` for a session
    that has gone, so this landed on the sentence below. `copy_attach` opens with
    `_require_session` and raises instead, and `session.attach` has no `_PENDING_NOTICES`
    entry, so an uncaught raise reaches `callback`'s `if pending is None: raise` and costs the
    owner their screen. Found by the Stage 3 gate's Tier-2 review.
    """
    boundary, launcher = _attachable(present=True)
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    launcher.ended = True

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Copy attach")), None)

    assert chat.messages[anchor].text == (
        "Copy Attach is unavailable: this session has no pane on this host any more."
    )


class _DecliningLauncher(_TrustLauncher):
    """A trust-blocked session that can also be declined."""

    def __init__(self, record: SessionRecord) -> None:
        super().__init__(record)
        self.declined: list[SessionId] = []

    async def decline_trust(self, command):
        self.declined.append(command.session_id)
        self.record = replace(self.record, state=SessionState.ENDED)
        return self.record


def _untrusted_bot(profile: str = "claude") -> tuple[PrivateBotBoundary, _DecliningLauncher]:
    record = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId(profile))
    launcher = _DecliningLauncher(record)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=launcher,
        ),
        # What the composition root hands the real bot, read off the registry rather than
        # restated. Without it every profile here is unanswerable and the assertions below
        # would pass on an empty mapping while production offered two buttons -- a test green
        # for the opposite of the reason it claims.
        trust_dialogs=profile_trust_dialogs(),
    )
    return boundary, launcher


@pytest.mark.asyncio
async def test_the_detail_screen_offers_both_answers_to_the_trust_question() -> None:
    """Ask 2's fallback. The notification is the primary route (DEC-049 may abandon it),
    so the detail screen has to carry both answers too, or a session whose message was
    refused three times has no way to be answered at all."""
    boundary, _ = _untrusted_bot()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    assert "Trust this project" in labels
    assert any("Don" in label and "trust" in label for label in labels)


@pytest.mark.asyncio
async def test_the_trust_row_never_touches_the_stop_row() -> None:
    """The half of DEC-032 that the 2026-09-11 pairing did **not** supersede.

    The owner asked for the two trust answers to share a row, and that clause of DEC-032 —
    the one that gave each answer a row of its own so a pair would not read as a pair of
    stops — is gone. What survives is the rule underneath it: on a surface with no separators,
    a row *is* the grouping, and the actions that end a session must not sit in the same row
    as the ones that answer a question about starting it. An UNTRUSTED pane is forceable, so
    this screen draws both groups, and the two-wide trust pair is now the same shape as a
    two-wide stop row — which is exactly why the rows themselves have to stay apart.

    Asserted on row *indices*, not on flattened labels: every other trust assertion in this
    file flattens the keyboard and would pass just as happily on one merged row of four.
    """
    boundary, _ = _untrusted_bot()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    rows = [
        [unpadded(button.text) for button in row]
        for row in chat.messages[anchor].reply_markup.inline_keyboard
    ]
    trust_rows = [
        index
        for index, row in enumerate(rows)
        if any(label == "Trust this project" or "trust" in label for label in row)
    ]
    stop_rows = [
        index for index, row in enumerate(rows) if any("Force stop" in label for label in row)
    ]

    assert len(trust_rows) == 1, rows
    assert rows[trust_rows[0]] == ["Trust this project", "Don't trust — close it"], rows
    assert len(stop_rows) == 1, rows
    assert trust_rows[0] != stop_rows[0], rows


@pytest.mark.asyncio
async def test_a_working_session_is_offered_no_trust_button_whatever_its_pane_shows() -> None:
    """The pane is evidence about a screen; the record is evidence about a *session*.

    The classifier decides "this pane is asking about folder trust" by matching text, and text
    is not proof that a dialog is drawn: an agent displaying a file that *contains* the dialog
    — this project's own trust fixtures, say — matches it exactly. That put a live *Trust this
    project* button on a healthy RUNNING session, and pressing it sent `Down` and `Enter` into
    whatever that agent was doing.

    No count of markers closes that, because a verbatim copy of a dialog satisfies any number
    of them. What closes it is asking the lifecycle rather than the screen: only a session
    recorded `untrusted` is offered the answer. The notifier has always filtered this way
    (`trust_notifications.py`); this is the detail screen agreeing with it.
    """
    running = replace(_a_running_session(SessionState.RUNNING), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_TrustLauncher(running),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    assert "Trust this project" not in labels, (
        "a working session was offered a button that types into its pane, because the pane "
        "happened to be showing text that looks like a trust dialog"
    )


@pytest.mark.asyncio
async def test_a_stale_trust_press_says_so_instead_of_going_silent() -> None:
    """The refusal DEC-080 added, from the owner's side of it.

    The button outlives the screen that drew it: the owner answers at the keyboard, the record
    moves on, and an older copy of the question is still in the chat. `SessionService` refuses
    that press — the security half, and it was already covered — but the `ValueError` it raises
    had no handler here, and `session.trust` carried no pending notice, so the dispatcher
    re-raised it. What the owner got was a cleared spinner and no words: indistinguishable from
    a broken button. Found by the review of that gate; its sibling `_decline_reply` has caught
    the equivalent since it was written.

    **Both halves of that sentence are now past tense.** The handler is here, and
    `session.trust` has a `_PENDING_NOTICES` entry as of 2026-09-10 — so the dispatcher's
    `if pending is None: raise` no longer costs the owner the screen on this route either.
    """

    class _Refusing(_TrustLauncher):
        async def answer_trust(self, command):
            raise ValueError("that session is not waiting to be trusted")

    untrusted = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Refusing(untrusted),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "session.trust", str(untrusted.session_id), 7, 11, 1, mutation=True
    )

    reply = await boundary.sessions._trust_reply(str(untrusted.session_id), token, 1)

    assert "already been answered" in reply["text"], reply["text"]
    assert "Nothing was sent to it" in reply["text"]


@pytest.mark.parametrize("trusting", [True, False])
async def test_an_answer_the_pane_did_not_take_is_not_said_to_be_given(trusting: bool) -> None:
    """A pane too small to show the question reads as one that is not asking (Antigravity keeps the
    top of it and cuts the answers off), so the words name that as well."""

    class _Unreadable(_TrustLauncher):
        async def answer_trust(self, command):
            return TrustAnswer(pressed=False, observed=TrustState.UNKNOWN)

        async def decline_trust(self, command):
            raise StopNotPermittedError("the question cannot be read")

    untrusted = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId("agy"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Unreadable(untrusted),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    action = "session.trust" if trusting else "session.decline"
    session = str(untrusted.session_id)
    token = boundary.callbacks.create(action, session, 7, 11, 1, mutation=True)

    answer = boundary.sessions._trust_reply if trusting else boundary.sessions._decline_reply
    reply = await answer(session, token, 1)

    assert reply["text"].startswith("Nothing was "), reply["text"]
    assert "already" in reply["text"] and "too small to show it" in reply["text"]


@pytest.mark.asyncio
async def test_a_session_the_lifecycle_has_not_caught_up_with_waits_for_it() -> None:
    """The accepted cost of the gate, pinned so it is a decision rather than a surprise.

    An agent that prints its readiness banner before its dialog can be recorded RUNNING — or,
    before sub-plan 1, FAILED — over an agent that is in fact stuck, if the dialog outruns the
    launch settle. The row does not appear for such a record, and that is the trade DEC-081
    accepted: no pane read sets `untrusted` any more, so the record stays where it is and the
    owner answers the dialog at the keyboard (DEC-047). The settle is sized from measurement to
    make this rare (`docs/acceptance-2026-10-09-codex-trust-settle.md`).
    """
    stuck = replace(_a_running_session(SessionState.FAILED), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_TrustLauncher(stuck),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    assert "Trust this project" not in labels


@pytest.mark.asyncio
async def test_codex_is_offered_both_answers_now_that_it_declares_its_dialog() -> None:
    """**Inverted, and the inversion is the ask being met.**

    This read "codex is not TRUST_ANSWERABLE: saying yes means typing into a dialog nobody
    parsed" — true of a frozenset that named claude, and the reason the owner pressed Trust on
    a codex session and saw one button where they had asked for two. codex declares its dialog
    now, so both answers are offered, and pressing yes types into a screen this project has
    measured rather than guessed at.
    """
    boundary, _ = _untrusted_bot("codex")
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    assert "Trust this project" in labels
    assert [label for label in labels if "Don" in label and "trust" in label] == [
        "Don't trust — close it"
    ]


@pytest.mark.asyncio
async def test_a_session_whose_agent_asks_nothing_is_only_offered_the_no() -> None:
    """The case the test above used to stand in for, on an agent that really is silent.

    `opencode` raises no folder-trust dialog on any host measured, so its vertical declares
    none. Offering *yes* there would send arrow keys and an Enter into a live prompt with no
    question on it. Saying *no* needs no screen at all — it ends a session that never started
    — so the two answers keep their different availability, now decided by what the agent
    declares rather than by a list.
    """
    boundary, _ = _untrusted_bot("opencode")
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    assert "Trust this project" not in labels
    assert [label for label in labels if "Don" in label and "trust" in label] == [
        "Don't trust — close it"
    ]


@pytest.mark.asyncio
async def test_pressing_do_not_trust_ends_the_session() -> None:
    boundary, launcher = _untrusted_bot()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    decline = next(
        button
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
        if "Don" in unpadded(button.text) and "trust" in unpadded(button.text)
    )

    await boundary.callback(chat.press(decline.callback_data, on=anchor), None)

    assert launcher.declined == [launcher.record.session_id]


@pytest.mark.asyncio
async def test_a_declined_session_cannot_be_declined_twice_from_one_render() -> None:
    """The token is one-shot (DEC-011), and this button ends a session unconfirmed."""
    boundary, launcher = _untrusted_bot()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    decline = next(
        button
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
        if "Don" in unpadded(button.text) and "trust" in unpadded(button.text)
    )

    await boundary.callback(chat.press(decline.callback_data, on=anchor), None)
    await boundary.callback(chat.press(decline.callback_data, on=anchor), None)

    assert launcher.declined == [launcher.record.session_id], "the second press did nothing"


class _OnePerProfile(SessionUseCaseDouble):
    """One running session of every curated profile, all in the same project."""

    def __init__(self) -> None:
        self.records = [
            SessionRecord(
                SessionId(UUID(int=index + 1)),
                ProjectId("b" * 24),
                profile.profile_id,
                SessionDisplayIdentity("demo", "Agent", "regular", index + 1, None),
                SessionState.RUNNING,
                datetime(2026, 9, 8, 12, 0, tzinfo=UTC),
            )
            for index, profile in enumerate(closed_profiles())
        ]

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self) -> None:
        return None


async def test_every_curated_agent_carries_its_own_mark_on_the_sessions_buttons() -> None:
    """The ask, end to end: one session per profile, and no two buttons read the same.

    Driven through `profile_glyphs()` — the one expression the running service is composed
    with — rather than a mapping written for the test, so this fails if the fold the service
    ships and the marks the verticals declare ever come apart. Five profiles, four marks:
    `claude-remote` is `claude --remote-control` and draws claude's, which is the one case a
    per-descriptor test cannot see.
    """
    listing = _OnePerProfile()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("b" * 24, "Demo", "tests", "Registered"),),
            sessions=listing,
        ),
        glyphs=profile_glyphs(),
    )
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    running = state_emoji(SessionState.RUNNING)
    for index, profile in enumerate(closed_profiles()):
        mark = glyph_of(profile.profile_id)
        assert mark, f"{profile.profile_id} declares no mark"
        assert f"{running} {mark} #{index + 1} Demo" in labels, (
            f"{profile.profile_id}'s button carries no mark of its own; keyboard: {labels}"
        )

    # Derived, not pinned: `4` here would be an edit a fifth provider owes to a file outside
    # its own package, which is the scatter DEC-070 exists to prevent. One distinct mark per
    # registered provider is the same claim and maintains itself -- and it still catches the
    # regression it was written for, since `claude-remote` folding onto `claude` is exactly
    # what makes five profiles yield one mark fewer.
    marks = {glyph_of(profile.profile_id) for profile in closed_profiles()}
    assert len(marks) == len(provider_descriptors()), (
        f"{len(closed_profiles())} profiles, {len(provider_descriptors())} providers, "
        f"{len(marks)} distinct marks: {marks}"
    )


class _OneStatePerRow(SessionUseCaseDouble):
    """One session per listed state, so every group the keyboard draws is exercised."""

    def __init__(self, states: tuple[SessionState, ...]) -> None:
        self.records = [
            SessionRecord(
                SessionId(UUID(int=index + 40)),
                ProjectId("c" * 24),
                ProfileId("codex"),
                SessionDisplayIdentity("demo", "Codex", "regular", index + 1, None),
                state,
                datetime(2026, 9, 8, 12, 0, tzinfo=UTC),
            )
            for index, state in enumerate(states)
        ]

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self) -> None:
        return None


async def test_every_listed_state_draws_its_mark_on_the_button_including_untrusted() -> None:
    """The mark is a property of the row, not of one state group.

    The states come from `state_group` rather than a list written here, so a state added to
    the lifecycle after this is written is covered the day it can be listed -- `untrusted`
    is exactly such a state, added one sub-plan ago, and it is the one the master's gate
    names because it is the newest place a per-state branch could have been forgotten.
    """
    listed = tuple(state for state in SessionState if state_group(state) is not None)
    assert SessionState.UNTRUSTED in listed
    listing = _OneStatePerRow(listed)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("c" * 24, "Demo", "tests", "Registered"),),
            sessions=listing,
        ),
        glyphs=profile_glyphs(),
    )
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    anchor = chat.content_messages[0].message_id
    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]

    mark = glyph_of(ProfileId("codex"))
    for index, state in enumerate(listed):
        expected = f"{state_emoji(state)} {mark} #{index + 1} Demo"
        assert expected in labels, f"{state.value} drew {labels} without {expected!r}"


@pytest.mark.asyncio
async def test_a_press_that_pressed_nothing_does_not_report_it_as_trusted() -> None:
    """The owner's side of the refusal that used to read as success (BL-053, second finding).

    `answer_trust` fails closed on a dialog it cannot read -- it leaves the pane alone rather
    than counting rows on a layout that is not there, which is right. What was wrong is what
    the owner was then told: **Trusted. The agent can continue**, for a pane nothing was typed
    into, after the one-shot token had already been spent. The retry that sentence invites
    answers "That action has already run."

    So the reply must say the press did nothing, and must not claim the folder was trusted.
    """

    class _CouldNotRead(_TrustLauncher):
        async def answer_trust(self, command):
            self.answered.append(command.session_id)
            # The pane is still asking -- this call simply refused to type into it.
            return TrustAnswer(pressed=False, observed=TrustState.AWAITING)

    untrusted = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_CouldNotRead(untrusted),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "session.trust", str(untrusted.session_id), 7, 11, 1, mutation=True
    )

    reply = await boundary.sessions._trust_reply(str(untrusted.session_id), token, 1)

    assert "Trusted" not in reply["text"], (
        f"nothing was sent to the pane, so this may not report success: {reply['text']!r}"
    )
    # Says no answer went in -- since the 2026-10-05 trust guard an arrow key may have, so the
    # claim is about the confirming `Enter`, not about every key.
    assert "No answer was confirmed" in reply["text"], reply["text"]
    assert "no Enter went to it" in reply["text"], reply["text"]
    assert "at the keyboard" in reply["text"], (
        "the one-shot token is spent, so the reply must name the route that still works "
        "(DEC-047) rather than inviting a retry this button will refuse"
    )


@pytest.mark.asyncio
async def test_a_press_that_landed_still_reports_success() -> None:
    """The other half, so the fix above cannot be 'never say it worked'.

    A press that actually sent its keys and found the dialog gone is the success path, and it
    keeps its sentence. Without this the refusal wording could be applied to every press and
    both tests would still be green -- which is the mutation that matters here.
    """
    boundary, launcher = _trust_blocked()
    record = launcher.record
    token = boundary.callbacks.create(
        "session.trust", str(record.session_id), 7, 11, 1, mutation=True
    )

    reply = await boundary.sessions._trust_reply(str(record.session_id), token, 1)

    assert "Trusted" in reply["text"], reply["text"]
    assert launcher.answered == [record.session_id]


@pytest.mark.asyncio
async def test_a_press_whose_pane_stopped_asking_does_not_claim_it_is_still_waiting() -> None:
    """The second of the three refusals, which the first fix wrongly gave the first's sentence.

    `answer_trust` refuses for three different reasons and only one of them means "on screen and
    unreadable". This is another: the question resolved between the button being drawn and
    pressed -- answered at the keyboard, or the pane is no longer live -- so `observed` comes
    back UNKNOWN. Telling the owner the session "is still waiting" here is a false statement
    about pane state, which is the very defect class this task exists to close; it would just be
    one notch milder than the one it started with. Found by this task's Tier-1 review.
    """

    class _NoLongerAsking(_TrustLauncher):
        async def answer_trust(self, command):
            self.answered.append(command.session_id)
            return TrustAnswer(pressed=False, observed=TrustState.UNKNOWN)

    untrusted = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_NoLongerAsking(untrusted),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "session.trust", str(untrusted.session_id), 7, 11, 1, mutation=True
    )

    reply = await boundary.sessions._trust_reply(str(untrusted.session_id), token, 1)

    assert "Trusted" not in reply["text"], reply["text"]
    assert "nothing was sent" in reply["text"].lower(), reply["text"]
    assert "still waiting" not in reply["text"], (
        f"the pane stopped showing the question, so this may not say it is waiting: "
        f"{reply['text']!r}"
    )


@pytest.mark.asyncio
async def test_a_press_that_landed_but_left_the_question_up_does_not_invite_a_dead_retry() -> None:
    """`pressed` and still AWAITING: the keys went in and the dialog did not move.

    This branch used to say "Try again", which the one-shot token makes false -- `claim_mutation`
    is spent by the time this renders, so pressing the same button answers "That action has
    already run." It is the identical spent-token invitation the refusal branch is careful not
    to make, left standing here only because it predates it. The detail screen re-renders and
    mints a fresh token, so that is the route worth naming.
    """

    class _KeysDidNotTake(_TrustLauncher):
        async def answer_trust(self, command):
            self.answered.append(command.session_id)
            return TrustAnswer(pressed=True, observed=TrustState.AWAITING)

    untrusted = replace(_a_running_session(SessionState.UNTRUSTED), profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_KeysDidNotTake(untrusted),
        ),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "session.trust", str(untrusted.session_id), 7, 11, 1, mutation=True
    )

    reply = await boundary.sessions._trust_reply(str(untrusted.session_id), token, 1)

    assert "Try again" not in reply["text"], (
        f"the token is already spent, so a retry on this button cannot work: {reply['text']!r}"
    )
    assert "Open the session" in reply["text"], reply["text"]


# --- The open sessions page follows the store --------------------------------------------
#
# `_sessions_reply`'s own docstring said this list is drawn on a press and "never on a timer",
# and the Refresh button was reasoned out of existence on the same grounds. Neither argument
# is touched here: this is not a timer and not a button. A change the *store* reports redraws
# the page that is already open, which is the one case both of those rejected alternatives
# were trying and failing to serve.


def _many_sessions(count: int) -> tuple[SessionRecord, ...]:
    return tuple(
        replace(
            _a_running_session(),
            session_id=SessionId(UUID(int=index + 1)),
            display=SessionDisplayIdentity(f"demo-{index}", "Claude", "regular", index + 1),
        )
        for index in range(count)
    )


@pytest.mark.asyncio
async def test_a_store_change_redraws_the_open_sessions_page() -> None:
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    before = len(chat.content_messages)
    anchor = chat.content_messages[-1].message_id

    redrawn = await boundary.redraw_sessions_if_open(chat.bot)

    assert redrawn is True
    assert len(chat.content_messages) == before, "a redraw edits the screen, it does not add one"
    assert chat.content_messages[-1].message_id == anchor


@pytest.mark.asyncio
async def test_nothing_is_edited_while_another_screen_is_open() -> None:
    """The owner reading something else must not have it replaced by a list they did not ask
    for -- which is what a redraw that only knew *a* screen was open would do."""
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.help_command(chat.message_update("/help"), None)
    before = chat.content_messages[-1].text

    redrawn = await boundary.redraw_sessions_if_open(chat.bot)

    assert redrawn is False
    assert chat.content_messages[-1].text == before


@pytest.mark.asyncio
async def test_a_redraw_carries_the_navigation_bar_like_any_other_screen() -> None:
    """It goes through `_message`, so DEC-032's one choke point still appends the bar once.

    A redraw that built its own keyboard would be the second place the bar is decided, which
    is exactly what that decision exists to prevent.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    await boundary.redraw_sessions_if_open(chat.bot)

    labels = [
        unpadded(button.text)
        for row in chat.content_messages[-1].reply_markup.inline_keyboard
        for button in row
    ]
    # The bar as this screen draws it, marker and all: `• Sessions` is `_message` saying which
    # tab the owner is standing in (Telegram will not style a pressed button), and `Launch` is
    # its sibling. A redraw that built its own keyboard would have neither.
    assert "• Sessions" not in labels, labels
    assert "Launch" not in labels, labels
    assert chat.messages[boundary.anchors.carrier(11)].reply_markup.is_persistent


@pytest.mark.asyncio
async def test_two_changes_in_quick_succession_produce_one_edit() -> None:
    """Telegram rate-limits edits; this code must not be what discovers that."""
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    first = await boundary.redraw_sessions_if_open(chat.bot)
    second = await boundary.redraw_sessions_if_open(chat.bot)

    assert first is True
    assert second is False, "a second change inside the window must not reach Telegram"


@pytest.mark.asyncio
async def test_the_page_the_owner_was_on_survives_the_redraw() -> None:
    """Page two redrawn as page one would move the list under the owner's finger."""
    chat = FakeChat()
    boundary = _boundary(*_many_sessions(40))
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    page_two = await boundary.sessions._sessions_reply(2)
    boundary._session_list_state.page = 2

    boundary._redraw_allowed_at = 0.0
    redrawn = await boundary.redraw_sessions_if_open(chat.bot)

    assert redrawn is True
    assert chat.content_messages[-1].text == page_two.text


@pytest.mark.asyncio
async def test_a_change_arriving_mid_press_does_not_draw_over_the_answer() -> None:
    """The press is about to render a screen of its own; a list landing on top of it would
    replace an answer the owner actually asked for with one they did not."""
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    boundary._handling_press = True

    redrawn = await boundary.redraw_sessions_if_open(chat.bot)

    assert redrawn is False


@pytest.mark.asyncio
async def test_an_empty_sessions_page_is_redrawn_when_the_first_session_appears() -> None:
    """The 0 -> 1 transition, which is the headline case the whole stage exists for.

    Every other test in this section seeds a non-empty list, and that is how this stayed
    invisible: `_sessions_reply` returns early for "Nothing is running." -- before the line
    that marks the screen -- so the page an owner most likely has open when they launch was
    the one page a store change could never redraw.
    """
    chat = FakeChat()
    boundary = _boundary()
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert "Nothing is running." in chat.content_messages[-1].text, "the case under test"

    assert await boundary.redraw_sessions_if_open(chat.bot) is True


@pytest.mark.asyncio
async def test_a_redraw_does_not_leave_its_mark_on_the_next_unrelated_screen() -> None:
    """The mark is consumed by exactly one render, including the redraw's own.

    `redraw_sessions_if_open` calls `_sessions_reply`, which marks -- so a redraw that passed
    the tag literally rather than consuming the mark left `"sessions"` standing. The next
    screen the owner opened then took it, `LiveView` believed a help screen was the list, and
    the following store change overwrote what they were actually reading. Which is the exact
    harm the three refusals are written to prevent.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    await boundary.redraw_sessions_if_open(chat.bot)

    await boundary.help_command(chat.message_update("/help"), None)
    help_text = chat.content_messages[-1].text
    boundary._redraw_allowed_at = 0.0

    assert await boundary.redraw_sessions_if_open(chat.bot) is False
    assert chat.content_messages[-1].text == help_text, "a help screen was replaced by the list"


@pytest.mark.asyncio
async def test_a_suppressed_redraw_is_paid_without_a_further_store_change() -> None:
    """The debt has to settle itself, because nothing else will come back for it.

    This is the test the first attempt should have been. That one zeroed the floor and called
    `settle_owed_redraw` by hand, which proved the method works and hid the thing that
    mattered: the only caller was the store-change listener, so at the moment a debt was
    incurred the floor had not lifted, and settling was attempted exactly once -- immediately,
    while it was still refused. A store that then went quiet left the page stale for good,
    with no fallback timer behind it. Reproduced against the composition's own call sequence
    before this was changed.

    So: two changes inside the window, then silence, and the edit must still arrive.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    async def one_publish() -> None:
        """Exactly what `composition/service.py` does per `StoreChanged`."""
        if not await boundary.redraw_sessions_if_open(chat.bot):
            await boundary.settle_owed_redraw(chat.bot)

    await one_publish()
    await one_publish()
    assert boundary._redraw_owed is True, "the second change is owed"

    # No further publish. The store is quiet from here.
    await asyncio.sleep(boundary._REDRAW_INTERVAL_SECONDS + 0.4)

    assert boundary._redraw_owed is False, "a debt nothing comes back for is a lost update"
    boundary.cancel_pending_redraw()


@pytest.mark.asyncio
async def test_a_suppressed_redraw_is_owed_rather_than_lost() -> None:
    """Coalescing, not throttling -- and the commit that introduced the floor claimed the
    former while implementing the latter.

    The bot has no fallback timer for this page (both terminal screens keep a sixty-second
    one). So a change landing inside the two-second floor, with no further write behind it,
    left the page stale until the owner navigated away and back. The floor may delay an edit;
    it may not discard one.
    """
    chat = FakeChat()
    # A store the test can actually move, because the claim is about a change being *kept*
    # across the floor. It used to call the redraw twice over an unchanging store and read
    # the second refusal as the floor -- true then, and it stopped being the whole story when
    # a redraw learned to refuse a page whose content is identical. Both refusals look alike
    # from outside; only a real change tells them apart, so now there is one.
    live = [_a_running_session()]

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return list(live)

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
        ),
    )
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    live[0] = _a_running_session(SessionState.UNTRUSTED)
    assert await boundary.redraw_sessions_if_open(chat.bot) is False
    assert boundary._redraw_owed is True, "the suppressed change must be remembered"

    boundary._redraw_allowed_at = 0.0
    assert await boundary.settle_owed_redraw(chat.bot) is True
    assert boundary._redraw_owed is False


@pytest.mark.asyncio
async def test_a_flood_ban_holds_the_redraw_for_as_long_as_telegram_said() -> None:
    """`retry_after` is the floor, not the bot's own two-second courtesy.

    Reproduced in production on 2026-09-13: nothing in this package ever read `retry_after`,
    so a refused edit advanced the floor by two seconds and the redraw tried again -- for
    eighteen hours, against a ban Telegram kept lengthening because of the retries. A
    ten-second cooldown became a 21,000-second one and the bot was unusable throughout.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    chat.bot.edit_error = RetryAfter(1800)
    before = monotonic()
    assert await boundary.redraw_sessions_if_open(chat.bot) is False

    held_for = boundary._redraw_allowed_at - before
    assert held_for >= 1800, (
        f"the floor is {held_for:.1f}s after a 1800s ban; a floor shorter than the ban is the "
        "retry loop that caused the outage"
    )
    assert boundary._redraw_owed is True, "the page still needs drawing once the ban lifts"
    boundary.cancel_pending_redraw()


@pytest.mark.asyncio
async def test_a_shorter_ban_does_not_walk_the_floor_back_down() -> None:
    """During an escalating ban the later replies carry the smaller remainder."""
    boundary = _boundary(_a_running_session())
    boundary._hold_off(1800)
    standing = boundary._redraw_allowed_at
    boundary._hold_off(5)
    assert boundary._redraw_allowed_at == standing


@pytest.mark.asyncio
async def test_a_flood_ban_found_by_a_press_also_holds_the_redraw() -> None:
    """The ban belongs to the chat, not to the call that discovered it."""
    boundary = _boundary(_a_running_session())
    before = monotonic()
    await boundary.on_error(None, SimpleNamespace(error=RetryAfter(900)))
    assert boundary._redraw_allowed_at - before >= 900


def _counting_edits(chat: FakeChat) -> Callable[[], int]:
    """How many `editMessageText` calls this chat has been sent, from now on.

    Counted at the bot rather than read off the chat, because the claim is about *requests
    spent*: an edit that changes nothing still costs one, and costing one is the whole defect.
    """
    calls = 0
    original = chat.bot.edit_message_text

    async def counting(**kwargs: object) -> None:
        nonlocal calls
        calls += 1
        return await original(**kwargs)

    chat.bot.edit_message_text = counting  # type: ignore[method-assign]
    return lambda: calls


@pytest.mark.asyncio
async def test_a_store_change_that_changes_nothing_does_not_edit_at_all() -> None:
    """The loop that made the bot unusable, pinned.

    A redraw mints a fresh callback token per button, and those rows are written to the very
    database file the one-second store watcher fingerprints. So an unconditional redraw
    published the change that scheduled the next one: thirty real edits a minute to one
    private chat, for eighteen hours, with an idle store behind it -- measured, not inferred
    (zero session_events, zero agent_activity and zero tokens minted in the sampled bursts,
    against 4158 tokens in a busier hour). Telegram flood-banned the bot for six hours.

    Ten store changes over an unchanged store must cost exactly nothing.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    edits = _counting_edits(chat)

    for _ in range(10):
        boundary._redraw_allowed_at = 0.0
        assert await boundary.redraw_sessions_if_open(chat.bot) is False

    assert edits() == 0, (
        f"{edits()} edits went out for a page that says the same thing; "
        "that is the loop Telegram banned the bot for"
    )


@pytest.mark.asyncio
async def test_a_page_the_floor_refused_is_still_drawn_when_it_really_changed() -> None:
    """The refusal above must not swallow a real change: that would be a worse bug."""
    chat = FakeChat()
    live = [_a_running_session()]

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return list(live)

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
        ),
    )
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    edits = _counting_edits(chat)

    live[0] = _a_running_session(SessionState.UNTRUSTED)
    boundary._redraw_allowed_at = 0.0
    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    assert edits() == 1


@pytest.mark.asyncio
async def test_an_unchanging_page_is_still_refreshed_before_its_ages_go_stale() -> None:
    """The rows carry an age and the block below them a limits sweep.

    Drawing only on change would leave a page reading "2m" an hour later, so the refusal has
    a ceiling. This is that ceiling, not a repaint timer: a real change still draws at once.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    edits = _counting_edits(chat)

    boundary._redraw_allowed_at = 0.0
    assert await boundary.redraw_sessions_if_open(chat.bot) is False
    assert edits() == 0

    boundary._last_drawn_at = monotonic() - boundary._REFRESH_INTERVAL_SECONDS - 1
    boundary._redraw_allowed_at = 0.0
    assert await boundary.redraw_sessions_if_open(chat.bot) is True
    assert edits() == 1


@pytest.mark.asyncio
async def test_nothing_is_owed_when_no_change_was_suppressed() -> None:
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    assert await boundary.redraw_sessions_if_open(chat.bot) is True

    boundary._redraw_allowed_at = 0.0
    assert await boundary.settle_owed_redraw(chat.bot) is False


@pytest.mark.asyncio
async def test_a_press_landing_mid_redraw_is_not_drawn_over(monkeypatch) -> None:
    """The guard has to hold at the moment of the edit, not at the moment of the decision.

    `_handling_press` was tested once, at the top, and then the redraw *awaited*: reading the
    sessions page is a tmux capture per unready row, an account-wide limits sweep, a Remote
    Control read and a per-session context read. A press arriving inside that window renders
    the detail the owner asked for and clears the flag again — all before the redraw resumes
    and edits the anchor, replacing their screen with a list and pruning its tokens. Which is
    exactly the defect the flag is documented to prevent.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    # Patched on the class: the boundary declares `__slots__`, so an instance attribute is
    # refused -- which is itself the reason this seam is a method rather than a callable field.
    original = SessionScreens._sessions_reply

    async def press_lands_while_we_read(self, *args, **kwargs):
        rendered = await original(self, *args, **kwargs)
        # The owner presses while the page is still being assembled.
        boundary._handling_press = True
        return rendered

    monkeypatch.setattr(SessionScreens, "_sessions_reply", press_lands_while_we_read)
    boundary._redraw_allowed_at = 0.0

    assert await boundary.redraw_sessions_if_open(chat.bot) is False, (
        "a redraw must re-check the press guard immediately before it edits"
    )


@pytest.mark.asyncio
async def test_a_redraw_whose_screen_changed_under_it_does_not_edit(monkeypatch) -> None:
    """Same window, the other thing that can move in it: the owner navigating away.

    Re-checking only the press flag would still let a redraw that began on the sessions page
    land on whatever the owner opened while it was reading.
    """
    chat = FakeChat()
    boundary = _boundary(_a_running_session())
    await boundary.sessions_command(chat.message_update("/sessions"), None)

    original = SessionScreens._sessions_reply

    async def they_navigate_away_while_we_read(self, *args, **kwargs):
        rendered = await original(self, *args, **kwargs)
        await boundary.help_command(chat.message_update("/help"), None)
        return rendered

    monkeypatch.setattr(SessionScreens, "_sessions_reply", they_navigate_away_while_we_read)
    boundary._redraw_allowed_at = 0.0
    await boundary.redraw_sessions_if_open(chat.bot)

    assert "Stop and close" in chat.content_messages[-1].text, (
        "the help screen the owner opened mid-redraw was replaced by the list"
    )


class _FakeClaudeDefault:
    """A scripted `ports.remote_control_default.RemoteControlDefaultPort` for this block.

    A third copy of the contract suite's fake rather than a shared import, for the reason the
    settings journey's copy gives: `backend_for` still has no parameter for this capability and
    this task may not edit test support. It keeps the one contract the sessions list may assume
    -- a read answers a state and never raises -- and adds a `fail_with` arm that breaks it on
    purpose, because the block's whole error contract is about a boundary that does.
    """

    def __init__(
        self,
        value: RemoteControlDefault = RemoteControlDefault.PROVIDER_DEFAULT,
        *,
        fail_with: Exception | None = None,
    ) -> None:
        self.value = value
        self.fail_with = fail_with
        self.reads = 0

    async def read(self) -> RemoteControlDefault:
        self.reads += 1
        if self.fail_with is not None:
            raise self.fail_with
        return self.value


async def _a_weekly_window() -> tuple[AgentLimits, ...]:
    return (AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),)


def _limits_block_boundary(
    *records: SessionRecord,
    claude: object | None,
    limits: object | None,
    host: object | None,
) -> PrivateBotBoundary:
    """A sessions list wired with exactly the three capabilities this block renders.

    Each is stated per test rather than defaulted, because every assertion below is about one
    of them being present while another is absent -- a helper that quietly supplied a limits
    reader would make "no limits and no host reading" untestable through it.
    """

    class _Launcher(SessionUseCaseDouble):
        async def list_sessions(self):
            return list(records)

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
            sessions=_Launcher(),
            limits=limits,
            host_remote_controls=codex_host(host),
        ),
    )
    # Through `replace` rather than through `backend_for`, which has no parameter for it: this
    # task may not edit test support, and a field set on the frozen dataclass afterwards is the
    # same composition either way.
    boundary.backend = replace(
        boundary.backend, remote_control_defaults=declared_remote_defaults(claude=claude)
    )
    return boundary


@pytest.mark.parametrize("value", list(RemoteControlDefault))
async def test_the_limits_block_carries_the_claude_default_line_for_every_state(
    value: RemoteControlDefault,
) -> None:
    """Parametrised over the enum rather than over a written-out list of three.

    A hand-written list is a second table of the states, which is exactly what DEC-007 forbids:
    a fourth member would leave it passing while the screen it describes had a hole in it.
    """
    boundary = _limits_block_boundary(
        _a_running_session(),
        claude=_FakeClaudeDefault(value),
        limits=_a_weekly_window,
        host=FakeHostRemoteControl(HostConnection.CONNECTED),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    text = chat.content_messages[0].text
    assert f"<code>{escape(remote_control_default_line(value))}</code>" in text, text
    assert text.index(CODEX_HOST.title) < text.index(REMOTE_CONTROL_DEFAULT_TITLE), (
        "the Claude line belongs under the Codex host reading, not above it"
    )
    assert text.index("<b>Limits</b>") < text.index(REMOTE_CONTROL_DEFAULT_TITLE)


async def test_the_limits_block_redraws_on_the_floor_with_one_edit_a_pass() -> None:
    """The fuller block did not change what a redraw costs, and this pins that it cannot.

    A drawn pass is one limits read and one `edit_message_text`, with no second Bot API call
    for the block. A store change inside `_REDRAW_INTERVAL_SECONDS` reaches neither the
    providers nor Telegram. The floor itself is older than the block and is tested above; what
    is new here is the count of reads and calls with a limits reader wired.
    """
    reads = 0

    async def counted() -> tuple[AgentLimits, ...]:
        nonlocal reads
        reads += 1
        return await _a_weekly_window()

    boundary = _limits_block_boundary(_a_running_session(), claude=None, limits=counted, host=None)
    boundary.backend = replace(boundary.backend, limit_accounts=accounts_of("codex"))
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    calls: list[str] = []
    for method in ("send_message", "edit_message_text", "delete_message", "send_document"):
        real = getattr(chat.bot, method, None)
        if real is None:
            continue

        async def recorded(*args, _real=real, _method=method, **kwargs):
            calls.append(_method)
            return await _real(*args, **kwargs)

        setattr(chat.bot, method, recorded)

    first = await boundary.redraw_sessions_if_open(chat.bot)

    assert first is True
    assert calls == ["edit_message_text"], calls
    assert reads == 2, "one read for the command and one for the redraw"
    assert "<code>codex  wk █████░░░ 61%</code>" in chat.content_messages[-1].text

    second = await boundary.redraw_sessions_if_open(chat.bot)

    assert second is False
    assert calls == ["edit_message_text"], calls
    assert reads == 2, "a change inside the floor must not reach the providers either"
    boundary.cancel_pending_redraw()


async def _five_agents_at_their_widest() -> tuple[AgentLimits, ...]:
    soon = datetime.now(UTC) + timedelta(hours=23, minutes=30)
    return (
        AgentLimits(
            ProfileId("claude"),
            (UsageWindow("5h", 100.0, soon), UsageWindow("week", 100.0, soon)),
            stale_source="status-line cache",
        ),
        AgentLimits(
            ProfileId("codex"),
            (UsageWindow("5h", 100.0, soon), UsageWindow("week", 100.0, soon)),
            stale_source="rollout file",
        ),
        AgentLimits(
            ProfileId("cursor-agent"),
            (
                UsageWindow(
                    "month",
                    100.0,
                    soon,
                    parts=(UsagePart("cursor", 100.0, "Cursor"), UsagePart("other", 100.0)),
                ),
            ),
            stale_source="Cursor API",
        ),
        AgentLimits(ProfileId("opencode"), (UsageWindow("week", 100.0, soon),)),
        AgentLimits(
            ProfileId("agy"), (UsageWindow("week", 100.0, soon),), stale_source="agy usage"
        ),
    )


async def test_the_limits_block_and_a_full_page_stay_inside_one_message() -> None:
    """A page of eight two-line rows over five agents at their widest is a third of the budget."""
    boundary = _limits_block_boundary(
        *_many_sessions(8),
        claude=_FakeClaudeDefault(RemoteControlDefault.ON),
        limits=_five_agents_at_their_widest,
        host=FakeHostRemoteControl(HostConnection.CONNECTED),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    text = chat.content_messages[0].text
    # One `<code>` line per agent: the block no longer carries a source line or pace words.
    assert text.count("↻ 23h ■</code>") == 5 and "<code>via " not in text, text
    units = len(text.encode("utf-16-le")) // 2
    assert units < MAX_TELEGRAM_TEXT_UNITS // 2, units


async def test_the_limits_block_omits_the_claude_default_line_when_no_port_is_wired() -> None:
    """An unwired capability draws nothing here, unlike on Settings where it says so.

    The distinction is who asked. Settings is opened to be told what this machine can do, so a
    declared absence is the answer (DEC-061). The sessions list is opened to reach a session,
    and a permanent line about a provider this composition never wired would be noise on the
    one screen that is the only way there -- which is why the Codex reading beside it vanishes
    on the same condition rather than announcing itself.
    """
    boundary = _limits_block_boundary(
        _a_running_session(),
        claude=None,
        limits=_a_weekly_window,
        host=FakeHostRemoteControl(HostConnection.CONNECTED),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    text = chat.content_messages[0].text
    assert REMOTE_CONTROL_DEFAULT_TITLE not in text, text
    assert CODEX_HOST.title in text, "the row beside it is unaffected by this absence"


async def test_the_limits_block_carries_the_claude_default_line_with_no_limits_and_no_host() -> (
    None
):
    """The line does not depend on either neighbour having anything to say.

    Both branches of the sessions reply are driven, because the empty one is where this matters
    most: a stored default does not stop being a fact because nothing is running against it.
    """
    for records in ((), (_a_running_session(),)):
        boundary = _limits_block_boundary(
            *records,
            claude=_FakeClaudeDefault(RemoteControlDefault.ON),
            limits=None,
            host=None,
        )
        chat = FakeChat()

        await boundary.sessions_command(chat.message_update("/sessions"), None)

        text = chat.content_messages[0].text
        expected = escape(remote_control_default_line(RemoteControlDefault.ON))
        assert f"<code>{expected}</code>" in text, text
        assert "<b>Limits</b>" not in text
        assert CODEX_HOST.title not in text


async def test_a_limits_block_whose_claude_default_read_raises_still_lists_the_sessions() -> None:
    """The block's error contract, which is `_host_remote_block`'s made for the same screen.

    A port that broke its own no-raise contract -- a composition wiring something else, a read
    cancelled under a redraw -- must cost the owner one line and not the list, because this
    list is the only way to reach a session at all.
    """
    claude = _FakeClaudeDefault(fail_with=RuntimeError("the settings file moved"))
    boundary = _limits_block_boundary(
        _a_running_session(),
        claude=claude,
        limits=_a_weekly_window,
        host=FakeHostRemoteControl(HostConnection.CONNECTED),
    )
    chat = FakeChat()

    await boundary.sessions_command(chat.message_update("/sessions"), None)

    text = chat.content_messages[0].text
    assert claude.reads == 1, "the block asked once and swallowed what came back"
    assert REMOTE_CONTROL_DEFAULT_TITLE not in text, text
    assert "Demo" in text, "the session rows survived a boundary that would not answer"
    assert "<b>Limits</b>" in text


# --- the Send message flow, end to end (DEC-099) ----------------------------------------------


class _OneSessionStore:
    """The relay's one question of the store: is this session still running."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def get(self, session_id: SessionId) -> SessionRecord | None:
        return self.record if session_id == self.record.session_id else None


async def test_relay_queue_then_finished_sends(tmp_path) -> None:
    """Busy pane: the owner's message queues; the session's "finished" event delivers it.

    Every piece is the real one except the terminal and Telegram: the bot's guided step, the
    `PromptRelay`, the SQLite queue in the UI store, and the service's retry pass. The fake
    terminal answers BUSY once and then SENT, which is what a real pane does across a turn.
    """
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
    from remote_agents.application.prompt_relay import PromptRelay
    from remote_agents.composition.service import _retry_waiting_messages
    from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

    record = SessionRecord(
        SessionId(UUID(int=42)),
        ProjectId("p" * 24),
        ProfileId("claude"),
        SessionDisplayIdentity("Relay", "Claude", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 9, 23, tzinfo=UTC),
    )
    terminal = FakeTerminal()
    terminal.prompt_deliveries = [
        PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY),
        PromptDelivery(PromptOutcome.SENT),
    ]
    connection = open_ui_database(tmp_path / "ui.sqlite3")
    relay = PromptRelay(
        terminal,
        SQLiteQueuedPromptStore(connection),
        _OneSessionStore(record),
        queues_for=lambda profile: True,
    )

    class _Sessions(SessionUseCaseDouble):
        async def list_sessions(self):
            return [record]

        async def refresh_readiness(self) -> None:
            return None

    chat = FakeChat(chat_id=11, owner_id=7)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions()),
        profiles=(ProfileAvailability("claude", True, None),),
        message_relay=relay,
        relayable=frozenset({"claude"}),
    )
    boundary.attach_bot(chat.bot)
    try:
        await boundary.sessions_command(chat.message_update("/sessions"), None)
        anchor = chat.content_messages[0].message_id

        def token(label: str) -> str:
            for row in chat.messages[anchor].reply_markup.inline_keyboard:
                for button in row:
                    if unpadded(button.text).endswith(label):
                        return button.callback_data
            raise AssertionError(f"no {label!r} on the screen")

        await boundary.callback(chat.press(token("Relay")), None)
        await boundary.callback(chat.press(token("Send message")), None)
        await boundary.text(chat.message_update("Run the suite"), None)

        assert "Queued" in chat.messages[anchor].text
        assert relay.pending(record.session_id).text == "Run the suite"

        finished = AgentActivity(
            str(record.session_id), ActivityKind.COMPLETED, None, datetime.now(UTC)
        )
        await _retry_waiting_messages(
            SimpleNamespace(
                prompt_relay=relay,
                relay_rechecks={},
                channels=recording_channels(announce=boundary.announce_relayed),
            ),
            [finished],
        )

        assert terminal.prompts == [(record.session_id, "Run the suite")] * 2
        assert relay.pending(record.session_id) is None
        assert "Sent queued message" in chat.content_messages[-1].text
        assert "Relay" in chat.content_messages[-1].text
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_obsolete_lines_leave_the_bot_but_every_feed_row_stays(tmp_path) -> None:
    """The owner's split (limit-lifecycle sub-plan 2): the bot's standing message drops a
    question and a limit stop once later news arrives, while the feed -- read from the same
    append-only `agent_activity` table the service writes -- still lists all three rows."""
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.tui.screens.feed import feed_rows

    record = _a_running_session()
    boundary, _ = _renameable(record)
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    boundary.notifier.attach(chat.bot)
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    store = SQLiteActivityStore(connection)

    def observed(kind: ActivityKind, detail: str | None, minute: int) -> AgentActivity:
        return AgentActivity(
            session_id=str(record.session_id),
            kind=kind,
            detail=detail,
            observed_at=datetime(2026, 9, 29, 10, minute, tzinfo=UTC),
        )

    story = (
        observed(ActivityKind.NEEDS_ANSWER, "Overwrite config.toml?", 1),
        observed(ActivityKind.LIMIT_REACHED, None, 2),
        observed(ActivityKind.COMPLETED, "Ran the suite.", 3),
    )
    for activity in story:
        await store.append(activity)
        await boundary.notifier.deliver([activity])

    notification = next(
        message
        for message in reversed(chat.content_messages)
        if message.message_id != boundary.view.anchor()
    )
    assert "Ran the suite." in notification.text
    assert "Overwrite config.toml?" not in notification.text
    assert "usage limit" not in notification.text

    feed = await store.recent(limit=20)
    connection.close()
    assert sorted(activity.kind.value for activity in feed) == sorted(a.kind.value for a in story)
    rows = " / ".join(row.plain for _key, row, _dim in feed_rows(feed, width=120))
    assert "needs answer" in rows
    assert "usage limit" in rows
    assert "finished" in rows


@pytest.mark.parametrize("with_session", [False, True])
async def test_refused_menu_move_leaves_one_keyboard_and_stale_press_keeps_settings(
    with_session, monkeypatch
):
    chat = FakeChat()
    boundary = _boundary(*([_a_running_session()] if with_session else []))
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    old = chat.messages[boundary.view.anchor()]
    await boundary.settings_command(chat.message_update("/settings"), None)
    settings = old.text
    token = boundary._callback("sessions.open", "sessions")
    boundary.callbacks.bind_pending(11, old.message_id)
    # Simulate a board drawn by a pre-upgrade process.
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    old.reply_markup = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Sessions", callback_data=token)]]
    )
    boundary.view._last_arguments = dict(
        boundary.view._last_arguments, reply_markup=old.reply_markup
    )
    original_delete = chat.bot.delete_message

    async def refuse_old(**kwargs):
        if kwargs["message_id"] == old.message_id:
            raise BadRequest("message can't be deleted")
        await original_delete(**kwargs)

    monkeypatch.setattr(chat.bot, "delete_message", refuse_old)
    moved = await boundary.view.move_to_bottom(chat.bot)
    press = chat.press(token, on=old.message_id)
    await boundary.callback(press, None)
    assert press.callback_query.answers == ["That screen has moved on."]
    assert old.reply_markup is None
    assert [m.message_id for m in chat.content_messages if m.reply_markup] == [moved]
    assert chat.messages[moved].text == settings
    await boundary.callback(chat.press(token, on=moved), None)
    assert chat.messages[moved].text != settings
    assert boundary.view.anchor() == moved


async def test_limits_command_opens_account_inventory_and_pages_with_no_sessions():
    from dataclasses import replace
    from datetime import UTC, datetime

    from remote_agents.ports.agent_usage import ResetGrant, ResetInventory
    from remote_agents.ports.limit_account import AccountId, AccountLimits

    grants = tuple(ResetGrant(f"Group {i:03}", 1, None, True) for i in range(165))
    inventory = ResetInventory(datetime.now(UTC), "fixture", len(grants), grants, True)

    async def account_limits():
        return (AccountLimits(AccountId("codex"), inventory=inventory),)

    boundary = _boundary()
    boundary.backend = replace(
        boundary.backend, account_limits=account_limits, limit_accounts=accounts_of("codex")
    )
    chat = FakeChat()
    await boundary.limits_command(chat.message_update("/limits"), None)
    board = chat.content_messages[-1]
    assert "Group 000" in board.text
    for _ in range(10):
        if "Group 164" in board.text:
            break
        await boundary.callback(chat.press(_button(board, "Next"), on=board.message_id), None)
        board = chat.content_messages[-1]
    assert "Group 164" in board.text


@pytest.mark.parametrize("label", ["Sessions", "Projects", "Limits", "Settings"])
@pytest.mark.parametrize("step", ["rename", "search", "schedule"])
async def test_destination_preserves_guided_input_across_store_reopen(tmp_path, step, label):
    from test_telegram_schedule_fake_backend import _bot, _press, _to_time_step

    from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
    from remote_agents.adapters.sqlite.database import open_ui_database

    base, launcher = _renameable(_a_running_session())
    schedule, book = _bot()
    if step == "schedule":
        base = schedule
    chat = FakeChat()
    path = tmp_path / "ui.sqlite"

    def open_boundary(db):
        return build_private_bot(
            7,
            11,
            backend=base.backend,
            profiles=base.profiles,
            names=base.names,
            anchors=SQLiteChatViewStore(db),
        )

    db = open_ui_database(path)
    bot = open_boundary(db)
    if step == "rename":
        anchor = await _open_rename(chat, bot)
    elif step == "search":
        await bot.text(chat.message_update("Projects"), None)
        anchor = bot.view.anchor()
        await bot.callback(chat.press(_button(chat.messages[anchor], "Search")), None)
    else:
        anchor = await _to_time_step(chat, bot)
        await _press(chat, bot, anchor, "tomorrow 09:00")
        await _press(chat, bot, anchor, "Weekdays")
    stranger = chat.message_update(label)
    stranger.effective_chat.type = "group"
    await bot.text(stranger, None)
    assert not bot.anchors.entry(7, 11).suspended
    await bot.text(chat.message_update(label), None)
    assert bot.anchors.entry(7, 11).suspended
    notice = await chat.bot.send_message(chat_id=11, text="Existing notice")
    db.close()
    db = open_ui_database(path)
    try:
        bot = open_boundary(db)
        await bot.text(chat.message_update("Limits"), None)
        await bot.callback(chat.press(_button(chat.messages[anchor], "Return to input")), None)
        await bot.text(chat.message_update("Demo" if step == "search" else "=Limits"), None)
        if step == "rename":
            assert launcher.renames == ["Limits"]
        elif step == "search":
            assert _button(chat.messages[anchor], "Demo")
        else:
            assert "weekdays 09:00" in chat.messages[anchor].text
            await _press(chat, bot, anchor, "Confirm")
            (saved,) = await book.list()
            assert saved.prompt == "Limits"
        assert bot.anchors.entry(7, 11) is None
        assert notice.message_id in chat.messages
    finally:
        db.close()


@pytest.mark.parametrize(
    ("answer", "lifecycle"),
    [
        ("Trust all and continue", "current"),
        ("Continue without trusting", "current"),
        ("Trust all and continue", "ended"),
        ("Continue without trusting", "replaced"),
    ],
)
async def test_hook_answer_uses_current_session_card_once_and_reads_binding(answer, lifecycle):
    from remote_agents.ports.hook_review import HookAnswer, HookReview

    class Hooks(_TrustLauncher):
        review = HookReview(1, "frozen-card-reference")

        async def owner_dialog(self, session_id):
            return "a hook review" if self.review else None

        async def hook_review(self, session_id):
            return self.review

        async def verified_thread_binding(self, record):
            assert record == self.record
            return False

        async def answer_hook_review(self, command):
            assert command.session_id == self.record.session_id
            assert command.identity == self.review.identity
            self.answered.append(command)
            self.review = None
            self.states = [TrustState.UNKNOWN]
            return HookAnswer.TRUSTED if command.trust else HookAnswer.DECLINED

    record = replace(
        _a_running_session(SessionState.STARTING),
        profile_id=ProfileId("codex"),
        display=SessionDisplayIdentity("Demo", "Codex", "regular", 1),
    )
    sessions = Hooks(record)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=sessions))
    chat = FakeChat()
    await boundary.sessions_command(chat.message_update("/sessions"), None)
    board = chat.content_messages[0]
    await boundary.callback(chat.press(_button(board, "Demo · Codex · regular · #1")), None)
    token = _button(board, answer)
    await boundary.callback(chat.press(token, on=board.message_id + 4), None)
    assert not sessions.answered
    if lifecycle != "current":
        sessions.record = (
            replace(record, state=SessionState.ENDED)
            if lifecycle == "ended"
            else replace(record, session_id=SessionId.new())
        )
        await boundary.callback(chat.press(token), None)
        assert not sessions.answered
        assert "no longer available" in board.text
        return
    await boundary.callback(chat.press(token), None)
    assert "thread binding is unverified" in board.text
    assert all(
        label not in b.text
        for label in ("Trust all and continue", "Continue without trusting")
        for row in board.reply_markup.inline_keyboard
        for b in row
    )
    if answer == "Trust all and continue":
        assert "Codex trusted the reviewed hooks" in board.text
        assert sessions.answered[0].trust
    else:
        assert "continued without trusting" in board.text
        assert not sessions.answered[0].trust
    await boundary.callback(chat.press(token, on=board.message_id), None)
    assert len(sessions.answered) == 1


@pytest.mark.asyncio
async def test_selected_session_replaces_on_one_press_and_says_where():
    """Fresh acts on its press (DEC-169): no question, the origin read at the press, and the
    result names the folder and the permissions. A second tap on the same button acts once."""
    from pathlib import Path
    from unittest.mock import AsyncMock

    from remote_agents.application.session_folders import FreshTarget

    boundary, launcher = _attachable(present=True)
    launcher.fresh_target = AsyncMock(return_value=FreshTarget(Path("/projects/demo-worktree")))
    launcher.continuation_permissions = AsyncMock(return_value=None)
    launcher.fresh_successor = AsyncMock(side_effect=ValueError("stopped for the test"))
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    token = _button(chat.messages[anchor], "Fresh session")
    await boundary.callback(chat.press(token), None)
    text = chat.messages[anchor].text
    assert "/projects/demo-worktree" in text
    assert "Current default permissions" in text
    assert launcher.record.display.rendered in text
    launcher.fresh_successor.assert_awaited_once()
    await boundary.callback(chat.press(token, on=anchor), None)
    launcher.fresh_successor.assert_awaited_once()


@pytest.mark.asyncio
async def test_fresh_waits_for_the_pending_input_of_the_original():
    from pathlib import Path
    from unittest.mock import AsyncMock

    from remote_agents.application.session_folders import FreshTarget

    boundary, launcher = _attachable(present=True)
    launcher.fresh_target = AsyncMock(return_value=FreshTarget(Path("/projects/demo")))
    launcher.continuation_permissions = AsyncMock(return_value=None)
    launcher.fresh_successor = AsyncMock()
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Rename")), None)
    await boundary.text(chat.message_update("Sessions"), None)
    await boundary.callback(
        chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #1")), None
    )
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Fresh session")), None)
    assert "pending input for the original" in chat.messages[anchor].text
    launcher.fresh_successor.assert_not_awaited()


@pytest.mark.asyncio
async def test_fresh_on_a_session_whose_folder_is_gone_names_it_and_opens_the_project():
    """The bot says the same as F6: it names the gone folder and the project folder used."""
    from pathlib import Path
    from unittest.mock import AsyncMock

    from remote_agents.application.session_folders import FreshTarget

    boundary, launcher = _attachable(present=True)
    gone, project = Path("/projects/demo-worktree"), Path("/projects/demo")
    launcher.fresh_target = AsyncMock(return_value=FreshTarget(project, gone))
    launcher.continuation_permissions = AsyncMock(return_value=None)
    launcher.fresh_successor = AsyncMock(side_effect=ValueError("stopped for the test"))
    chat = FakeChat()
    anchor = await _open_detail(chat, boundary)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Fresh session")), None)
    text = chat.messages[anchor].text
    assert f"Its folder {gone} is gone, so it opens in the project folder." in text
    assert f"session in {project} with" in text
    assert launcher.fresh_successor.await_args.args[1] == project


@pytest.mark.parametrize(
    "interruption", ["delivery", "final-delivery", "blocked", "concurrent", "console-finished"]
)
async def test_fresh_reopens_the_confirmed_pair_after_interruption(tmp_path, interruption):
    import asyncio
    from unittest.mock import AsyncMock

    from fake_tmux import FakeTerminal

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.services import SessionService

    project = ProjectId("a" * 24)
    profile = ProfileId("claude")
    terminal = FakeTerminal()
    path = tmp_path / "sessions.sqlite"
    db = open_database(path)

    def compose():
        service = SessionService(
            SQLiteSessionStore(db), terminal, project_paths={project: tmp_path}
        )
        bot = build_private_bot(
            7,
            11,
            backend=backend_for(
                sessions=service,
                catalogue=(CatalogProject(str(project), "Demo", "tests", "Registered"),),
            ),
        )
        return service, bot

    try:
        service, bot = compose()
        source, neighbor = [
            (await service.launch(LaunchCommand(project, profile, key))).record
            for key in ("one", "two")
        ]
        chat = FakeChat()
        anchor = await _open_detail(chat, bot)
        # One press acts (DEC-169): the card's own button is the press that replaces.
        confirm = _button(chat.messages[anchor], "Fresh session")
        real_edit = chat.bot.edit_message_text
        drawn = []

        async def edit(**kwargs):
            drawn.append(kwargs["text"])
            if (
                interruption == "delivery"
                and kwargs["text"].startswith("Opening a fresh")
                and "#3" in kwargs["text"]
                and "closed.\n" not in kwargs["text"]
                and "Fresh could not finish" not in kwargs["text"]
            ):
                raise RuntimeError("fixture delivery failure")
            if interruption == "final-delivery" and "\nOriginal " in kwargs["text"]:
                raise RuntimeError("acknowledgement lost")
            return await real_edit(**kwargs)

        chat.bot.edit_message_text = edit
        terminal.pane_idle = AsyncMock(
            side_effect=lambda sid: (
                interruption in {"delivery", "final-delivery", "console-finished"}
                or sid in {source.session_id, neighbor.session_id}
            )
        )
        if interruption == "console-finished":
            console_replacement = await service.fresh_successor(source.session_id, tmp_path)
            await service.close_fresh_predecessor(source, console_replacement, tmp_path)
        if interruption == "concurrent":
            _, console_replacement = await asyncio.gather(
                bot.callback(chat.press(confirm), None),
                service.fresh_successor(source.session_id, tmp_path),
            )
        else:
            await bot.callback(chat.press(confirm), None)
        await bot.callback(chat.press(confirm), None)
        rows = await service.list_sessions()
        assert len(rows) == 3
        if interruption in {"final-delivery", "console-finished"}:
            assert (
                next(r for r in rows if r.session_id == source.session_id).state
                is SessionState.ENDED
            )
            assert "already closed" in chat.messages[anchor].text
        else:
            assert all(r.state is SessionState.RUNNING for r in rows)
        successor = next(
            r for r in rows if r.session_id not in {source.session_id, neighbor.session_id}
        )
        if interruption == "concurrent":
            assert console_replacement.session_id == successor.session_id
        if interruption == "delivery":
            assert "fixture delivery failure" in chat.messages[anchor].text
        elif interruption not in {"final-delivery", "console-finished"}:
            assert "Kept open" in chat.messages[anchor].text
        db.close()
        db = open_database(path)
        service, bot = compose()
        terminal.pane_idle = AsyncMock(return_value=True)
        interruption_over, interruption = interruption, None
        await bot.sessions_command(chat.message_update("/sessions"), None)
        anchor = bot.view.anchor()
        await bot.callback(
            chat.press(_button(chat.messages[anchor], "Demo · Claude · regular · #3")), None
        )
        if interruption_over in {"final-delivery", "console-finished"}:
            assert "already closed" in chat.messages[anchor].text
            assert "#1" in chat.messages[anchor].text and "#3" in chat.messages[anchor].text
        else:
            finish = _button(chat.messages[anchor], "Finish replacement")
            await bot.callback(chat.press(finish), None)
            assert "closed" in chat.messages[anchor].text and "#3" in chat.messages[anchor].text
            await bot.callback(chat.press(finish), None)
        assert {r.session_id: r.state for r in await service.list_sessions()} == {
            source.session_id: SessionState.ENDED,
            neighbor.session_id: SessionState.RUNNING,
            successor.session_id: SessionState.RUNNING,
        }
        # Every sentence names the pair as the list does, never by the project's opaque id.
        assert drawn and not [text for text in drawn if str(project) in text]
    finally:
        db.close()
