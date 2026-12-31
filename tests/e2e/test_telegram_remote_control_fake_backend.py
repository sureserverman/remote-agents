"""The bot's single Remote Control button, driven through a real use case and a fake pane.

The contract test beside this one models the use case; this one wires the real
`SessionService` to `FakeTerminal`, so the reading the press acts on has actually
travelled the whole path a press takes -- bot, use case, port, pane -- rather than being
handed to the screen by a double that agreed with it in advance.
"""

from datetime import UTC, datetime
from html import unescape

import pytest
from backends import backend_for
from bot_screens import card_rows
from fake_tmux import FakeTerminal

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.runtime import _remote_control_state
from remote_agents.application.services import SessionService
from remote_agents.application.session_actions import remote_control_result
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import RemoteControlState


def test_remote_control_fake_backend_fails_closed_for_unclassified_capture():
    assert _remote_control_state("unclassified") is RemoteControlState.UNKNOWN


class _Store:
    """Just enough store for the reads this flow makes, and nothing it does not."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self._claimed: set[str] = set()
        self.written: list[RemoteControlState] = []

    async def get(self, session_id):
        return self.record if session_id == self.record.session_id else None

    async def list_active(self):
        return (self.record,)

    async def claim_idempotency_key(self, key):
        if key in self._claimed:
            return False
        self._claimed.add(key)
        return True

    async def set_remote_control_state(self, session_id, state):
        del session_id
        self.written.append(state)
        return self.record


def _wired(reading: RemoteControlState):
    record = SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-editor", "claude", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )
    terminal = FakeTerminal()
    terminal.remote_control_states.append(reading)
    store = _Store(record)

    class _Service(SessionService):
        """The detail screen lists sessions; everything else is the real service."""

        async def list_sessions(self):
            return (record,)

    return record, store, terminal, _Service(store, terminal)


@pytest.mark.parametrize(
    ("reading", "carried"),
    [
        (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE),
        (RemoteControlState.INACTIVE, RemoteControlState.ACTIVE),
        (RemoteControlState.UNKNOWN, RemoteControlState.ACTIVE),
    ],
)
async def test_one_press_carries_the_direction_the_real_pane_read_implies(
    reading: RemoteControlState, carried: RemoteControlState
) -> None:
    """One press acts (DEC-169): the reading travels bot, use case, port and pane, then the
    press flips the pane the way that reading implies and the reply names both."""
    record, store, terminal, service = _wired(reading)
    asked: list[RemoteControlState] = []

    async def _remote_control(session_id, desired_state):
        # The port reports the state it reached; this pane is there, so it reaches it.
        del session_id
        asked.append(desired_state)
        return desired_state

    terminal.remote_control = _remote_control
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=service))

    rows = await card_rows(boundary, str(record.session_id))
    token = next(
        button.callback_data
        for row in rows
        for button in row
        if button.text.endswith("Remote Control")
    )
    boundary.callbacks.bind_pending(11, 1)
    pressed = boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=1)
    assert pressed is not None
    reply = await boundary.sessions._remote_control_press(pressed.entity_id, token, 1)

    assert terminal.remote_control_states == [], "the reading was consumed by the press"
    assert asked == [carried]
    assert remote_control_result(reading, None, carried) in unescape(reply["text"])
