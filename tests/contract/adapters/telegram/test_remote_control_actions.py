from dataclasses import replace
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for

from remote_agents.adapters.telegram.service import build_private_bot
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


class Launcher(SessionUseCaseDouble):
    """A use case whose pane reads whatever the test armed, and records what it was told.

    `remote_control_state` is modelled here rather than in `SessionUseCaseDouble` on that
    class's own rule: it is an *action-time* read, not one of the three every detail makes
    while drawing, so a test that drives the toggle states its pane and a test that does not
    fails loudly instead of passing against a stub.
    """

    def __init__(
        self, record: SessionRecord, reading: RemoteControlState = RemoteControlState.UNKNOWN
    ) -> None:
        self.record = record
        self.reading = reading
        self.commands = []
        self.reads = 0

    async def list_sessions(self):
        return (self.record,)

    async def inspect(self, _query):
        return None

    async def remote_control_state(self, session_id):
        del session_id
        self.reads += 1
        return self.reading

    async def set_remote_control(self, command):
        self.commands.append(command)
        return command.desired_state


def _record(profile: str = "claude", state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId(profile),
        SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
        state,
        datetime.now(UTC),
    )


def _toggle_token(detail) -> str | None:
    """The one Remote Control button's callback, or None if the screen offers none."""
    tokens = [
        button.callback_data
        for row in detail.keyboard
        for button in row
        if button.text.endswith("Remote Control")
    ]
    assert len(tokens) <= 1, f"more than one Remote Control button: {tokens}"
    return tokens[0] if tokens else None


async def _press(boundary, launcher):
    """Press the toggle once; one press acts (DEC-169). Returns (the reply, the token)."""
    detail = await boundary.sessions._detail_reply(str(launcher.record.session_id))
    token = _toggle_token(detail)
    assert token is not None
    boundary.callbacks.bind_pending(11, 1)
    state = boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=1)
    assert state is not None and state.action == "remote.control"
    reply = await boundary.sessions._remote_control_press(state.entity_id, token, 1)
    return reply, token


async def test_a_running_claude_session_carries_exactly_one_remote_control_button() -> None:
    launcher = Launcher(_record())
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    detail = await boundary.sessions._detail_reply(str(launcher.record.session_id))

    labels = [button.text for row in detail.keyboard for button in row]
    assert [label for label in labels if "Remote Control" in label] == ["📡 Remote Control"]
    assert launcher.reads == 0, "drawing the detail must not capture the pane"


async def test_a_non_claude_session_carries_no_remote_control_button() -> None:
    launcher = Launcher(_record(profile="codex"))
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    assert (
        _toggle_token(await boundary.sessions._detail_reply(str(launcher.record.session_id)))
        is None
    )


@pytest.mark.parametrize(
    ("reading", "stored", "desired", "said"),
    [
        # The live reading wins whenever the pane says anything, whatever was saved.
        (RemoteControlState.ACTIVE, None, RemoteControlState.INACTIVE, "was on, so"),
        (RemoteControlState.INACTIVE, None, RemoteControlState.ACTIVE, "was off, so"),
        (
            RemoteControlState.ACTIVE,
            RemoteControlState.INACTIVE,
            RemoteControlState.INACTIVE,
            "was on, so",
        ),
        # A pane that prints nothing falls back to the saved state, and says so.
        (
            RemoteControlState.UNKNOWN,
            RemoteControlState.ACTIVE,
            RemoteControlState.INACTIVE,
            "could not be read and was last saved as on",
        ),
        (
            RemoteControlState.UNKNOWN,
            RemoteControlState.INACTIVE,
            RemoteControlState.ACTIVE,
            "could not be read and was last saved as off",
        ),
        # Neither: only *on* is ever tried (DEC-003).
        (RemoteControlState.UNKNOWN, None, RemoteControlState.ACTIVE, "only turned on"),
    ],
)
async def test_one_press_flips_the_direction_the_pane_read_implies_and_says_so(
    reading: RemoteControlState,
    stored: RemoteControlState | None,
    desired: RemoteControlState,
    said: str,
) -> None:
    """One button, and the reading taken at the press decides which way it goes.

    A pane that prints nothing (a connected idle Claude pane does) falls back to the state
    saved at the last toggle, and the result says it went on the saved state, not a reading.
    With neither, only *on* is ever tried: enabling is one curated sequence, while disabling
    opens Claude's status menu and arrows through it (DEC-003). The mutation carries an
    explicit ACTIVE or INACTIVE, so `set_remote_control` never re-reads a pane to find out
    what it was asked to do.
    """
    launcher = Launcher(replace(_record(), remote_control_state=stored), reading)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    reply, _ = await _press(boundary, launcher)

    assert launcher.reads == 1, "the press reads the pane, once"
    assert [command.desired_state for command in launcher.commands] == [desired]
    assert remote_control_result(reading, stored, desired) in reply["text"]
    assert said in reply["text"]


async def test_a_second_tap_on_the_same_button_flips_nothing_more() -> None:
    launcher = Launcher(_record(), RemoteControlState.INACTIVE)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    _, token = await _press(boundary, launcher)
    state = boundary.callbacks.reread(token, owner_id=7, chat_id=11)
    again = await boundary.sessions._remote_control_press(state.entity_id, token, 1)

    assert len(launcher.commands) == 1
    assert "already run" in again["text"]


async def test_the_toggle_token_is_opaque() -> None:
    launcher = Launcher(_record(), RemoteControlState.INACTIVE)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    _, token = await _press(boundary, launcher)

    assert str(launcher.record.session_id) not in token
    assert "remote" not in token


async def test_a_refusal_says_why_and_that_nothing_changed() -> None:
    """BL-109: a press refused at a busy pane names the reason instead of a bare `unknown`."""
    from remote_agents.ports.terminal import RemoteControlRefusal, RemoteControlRefused

    class Refusing(Launcher):
        async def set_remote_control(self, command):
            self.commands.append(command)
            raise RemoteControlRefused(RemoteControlRefusal.BUSY)

    launcher = Refusing(_record(), RemoteControlState.INACTIVE)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))

    reply, _ = await _press(boundary, launcher)

    assert (
        "Remote Control: not changed — the agent is working — try when it is idle." in reply["text"]
    )
