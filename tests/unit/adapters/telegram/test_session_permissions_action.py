"""The bot's Permissions action: a running Codex session's mode, changed from its screen.

One action and one pick (DEC-033): the session's block carries Permissions, which opens the
three live choices (OD-3) with the current one marked. A pick asks `Backend.change_session_
permissions` once -- a redelivered press runs nothing -- and the message becomes the shared
outcome sentence (DEC-091). The use case itself is pinned in
`tests/unit/application/test_permission_presets.py`; this file pins the surface.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from uuid import UUID

from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.permission_presets import (
    LIVE_CHOICES,
    PermissionChange,
    PermissionSettings,
    permission_change_sentence,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionOutcome
from remote_agents.ports.permission_bindings import PermissionState

OWNER = 7
CHAT = 11
_SESSION = SessionId(UUID(int=1))
_LIVE = (
    PermissionPreset.APPROVE_FOR_ME,
    PermissionPreset.ASK,
    PermissionPreset.FULL_ACCESS,
)


class _Setting:
    async def read(self, profile_id) -> PermissionPreset:
        return PermissionPreset.APPROVE_FOR_ME

    async def write(self, preset: PermissionPreset) -> None:
        raise AssertionError("a live change never writes the Settings default")


class _Live:
    note = None

    def __init__(self, choices=_LIVE) -> None:
        self.choices = tuple(choices)

    async def apply(self, session_id, preset) -> LivePermissionOutcome:
        return LivePermissionOutcome.done()


_CLAUDE_LIVE = (PermissionPreset.ASK, PermissionPreset.APPROVE_FOR_ME)


def _settings(choices=_LIVE, claude_choices=_CLAUDE_LIVE):
    return PermissionSettings(
        _Setting(),
        profiles={
            ProfileId("codex"): tuple(PermissionPreset),
            ProfileId("claude"): tuple(PermissionPreset),
        },
        live_permissions={
            ProfileId("codex"): _Live(choices),
            ProfileId("claude"): _Live(claude_choices),
        },
        thread_addressed={ProfileId("codex")},
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord, outcome: PermissionChange | None = None) -> None:
        self.record = record
        self.requested = PermissionPreset.ASK
        self.outcome = outcome
        self.changes: list[tuple[SessionId, PermissionPreset]] = []

    async def list_sessions(self):
        return [self.record]

    async def refresh_readiness(self) -> None:
        return None

    async def permission_preset(self, session_id):
        return PermissionPreset.ASK

    async def permission_state(self, session_id):
        return PermissionState(self.requested, self.requested, "d", None)

    async def change_session_permissions(self, session_id, preset):
        self.changes.append((session_id, preset))
        outcome = self.outcome or PermissionChange(True, preset)
        if outcome.changed:
            self.requested = preset
        return outcome


def _record(profile: str = "codex", state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        _SESSION,
        ProjectId("p" * 24),
        ProfileId(profile),
        SessionDisplayIdentity("Demo", profile.title(), "regular", 1),
        state,
        datetime(2026, 11, 12, tzinfo=UTC),
    )


def _boundary(sessions: _Sessions, choices=_LIVE):
    backend = replace(backend_for(sessions=sessions), permission_presets=_settings(choices))
    return build_private_bot(
        OWNER,
        CHAT,
        backend=backend,
        profiles=(
            ProfileAvailability("codex", True, None),
            ProfileAvailability("claude", True, None),
        ),
    )


def _labels(message) -> list[str]:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", ())
    return [unmarked(unpadded(button.text)) for row in rows for button in row]


def _token(message, label: str) -> str:
    for row in message.reply_markup.inline_keyboard:
        for button in row:
            if unpadded(button.text).endswith(label):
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


async def _picker(chat: FakeChat, boundary) -> int:
    anchor = await _more(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Permissions")), None)
    return anchor


async def test_a_running_codex_session_offers_permissions() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record()))
    anchor = await _more(chat, boundary)
    assert "Permissions" in _labels(chat.messages[anchor])


async def test_a_running_claude_session_offers_permissions_with_only_its_live_choices() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record("claude")))
    anchor = await _more(chat, boundary)
    assert any(label.endswith("Permissions") for label in _labels(chat.messages[anchor]))
    anchor = await _picker(chat, boundary)
    labels = [label.removesuffix(" ✓") for label in _labels(chat.messages[anchor])]
    assert "Ask me" in labels and "Approve for me" in labels
    assert "Full access" not in labels


async def test_a_codex_session_that_is_not_running_has_no_permissions_button() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record(state=SessionState.STARTING)))
    anchor = await _more(chat, boundary)
    assert not any(label.endswith("Permissions") for label in _labels(chat.messages[anchor]))


async def test_the_picker_offers_the_live_choices_and_marks_the_current_one() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record()))
    anchor = await _picker(chat, boundary)
    labels = _labels(chat.messages[anchor])
    assert "Ask me ✓" in labels
    assert "Approve for me" in labels and "Full access" in labels


async def test_the_keyboards_choices_are_exactly_the_live_choices() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record()))
    anchor = await _picker(chat, boundary)
    message = chat.messages[anchor]
    picks = [
        unmarked(unpadded(button.text)).removesuffix(" ✓")
        for row in message.reply_markup.inline_keyboard[:-1]
        for button in row
        if not unpadded(button.text).startswith(("‹", "•", "Back"))
    ]
    # Every button that is not navigation is a pick, and the picks are exactly the live set.
    assert picks == [choice.label for choice in LIVE_CHOICES]


async def test_the_picker_lists_exactly_what_the_agent_declares_live() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(
        _Sessions(_record()), choices=(PermissionPreset.ASK, PermissionPreset.FULL_ACCESS)
    )
    anchor = await _picker(chat, boundary)
    labels = [label.removesuffix(" ✓") for label in _labels(chat.messages[anchor])]
    assert "Ask me" in labels and "Full access" in labels
    assert "Approve for me" not in labels


async def test_a_session_whose_agent_declares_no_live_choice_has_no_permissions_button() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    boundary = _boundary(_Sessions(_record()), choices=())
    anchor = await _more(chat, boundary)
    assert not any(label.endswith("Permissions") for label in _labels(chat.messages[anchor]))


async def test_a_pick_changes_once_even_when_the_press_is_redelivered() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    sessions = _Sessions(_record())
    boundary = _boundary(sessions)
    anchor = await _picker(chat, boundary)
    token = _token(chat.messages[anchor], "Full access")
    await boundary.callback(chat.press(token), None)
    text = unescape(chat.messages[anchor].text)
    sentence = permission_change_sentence(PermissionChange(True, PermissionPreset.FULL_ACCESS))
    assert text == f"✅ <b>Permissions</b> · #1 Demo\n{sentence[0].upper()}{sentence[1:]}."
    await boundary.callback(chat.press(token), None)
    assert sessions.changes == [(_SESSION, PermissionPreset.FULL_ACCESS)]


async def test_a_failed_pick_says_not_changed_with_the_reason_escaped() -> None:
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    outcome = PermissionChange(False, PermissionPreset.FULL_ACCESS, "daemon said <nope>")
    sessions = _Sessions(_record(), outcome)
    boundary = _boundary(sessions)
    anchor = await _picker(chat, boundary)
    await boundary.callback(chat.press(_token(chat.messages[anchor], "Full access")), None)
    raw = chat.messages[anchor].text
    assert "&lt;nope&gt;" in raw and "<nope>" not in raw
    assert "Not changed: daemon said <nope>" in unescape(raw)


async def test_a_session_on_the_providers_configuration_is_refused_with_the_od12_sentence(
    tmp_path,
) -> None:
    """Through the real use case and store, not a canned outcome."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.permission_presets import SessionPermissions

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        record = _record()
        await store.save(record, permissions=PermissionPreset.PROVIDER_DEFAULT)
        settings = _settings()
        use_case = SessionPermissions(settings, SQLitePermissionBindings(connection), store)

        class _Real(_Sessions):
            async def change_session_permissions(self, session_id, preset):
                self.changes.append((session_id, preset))
                return await use_case.change(session_id, preset)

        sessions = _Real(record)
        boundary = _boundary(sessions)
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        anchor = await _picker(chat, boundary)
        await boundary.callback(chat.press(_token(chat.messages[anchor], "Full access")), None)
        assert unescape(chat.messages[anchor].text) == (
            "⚠️ <b>Permissions</b> · #1 Demo\n"
            "Not changed: uses the agent's own configuration; "
            "relaunch with a mode to change it live."
        )
    finally:
        connection.close()


async def test_a_session_that_can_never_change_is_refused_before_any_mode_is_offered(
    tmp_path,
) -> None:
    """The close-out demo: three modes were offered to a session that refuses every pick. Now
    the press says why at once, through the real use case and store, and offers no mode."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.permission_presets import SessionPermissions

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        record = _record()
        await store.save(record, permissions=PermissionPreset.PROVIDER_DEFAULT)
        settings = _settings()
        use_case = SessionPermissions(settings, SQLitePermissionBindings(connection), store)

        class _Real(_Sessions):
            async def permission_change_refusal(self, session_id):
                return await use_case.refusal(session_id)

        sessions = _Real(record)
        boundary = _boundary(sessions)
        chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        anchor = await _picker(chat, boundary)
        message = chat.messages[anchor]
        assert unescape(message.text) == (
            "⚠️ <b>Not changed</b> · #1 Demo\n"
            "Cannot change permissions: uses the agent's own configuration; relaunch with a mode "
            "to change it live."
        )
        assert not {"Approve for me", "Ask me", "Full access"} & set(_labels(message))
        assert sessions.changes == []
    finally:
        connection.close()
