"""Choosing an agent launches it: the contract for a launch with no confirmation in front."""

from __future__ import annotations

from dataclasses import replace

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset

_PROJECT = "a" * 24


class _RecordingLauncher(SessionUseCaseDouble):
    """Records every LaunchCommand it is handed, so a repeat is observable rather than implied."""

    def __init__(self) -> None:
        self.commands: list[object] = []

    async def list_sessions(self):
        return []

    async def refresh_readiness(self) -> None:
        return None

    async def launch(self, command):
        self.commands.append(command)
        return None


def _boundary() -> tuple[PrivateBotBoundary, _RecordingLauncher]:
    launcher = _RecordingLauncher()
    return (
        build_private_bot(
            7,
            11,
            backend=backend_for(
                catalogue=(CatalogProject(_PROJECT, "Demo", "tests", "Registered"),),
                sessions=launcher,
            ),
            profiles=(ProfileAvailability("claude", True),),
            names=profile_names(),
        ),
        launcher,
    )


async def test_new_session_shows_every_agent_with_permissions_and_schedule_below() -> None:
    names = ("claude", "codex", "cursor-agent", "opencode")
    profiles = tuple(ProfileId(name) for name in names)

    class Preset:
        async def read(self, profile_id):
            return PermissionPreset.ASK

    launcher = _RecordingLauncher()
    backend = backend_for(
        catalogue=(CatalogProject(_PROJECT, "Demo", "tests", "Registered"),),
        sessions=launcher,
        schedules=object(),
    )
    presets = PermissionSettings(
        Preset(),
        profiles={name: tuple(PermissionPreset) for name in profiles[:2]},
        names={ProfileId(name): shown for name, shown in profile_names().items()},
    )
    boundary = build_private_bot(
        7,
        11,
        backend=replace(backend, permission_presets=presets),
        profiles=tuple(ProfileAvailability(name, True) for name in names),
        names=profile_names(),
    )
    chat = FakeChat()
    await boundary.projects_command(chat.message_update("/projects"), None)
    anchor = chat.content_messages[0].message_id
    for label in ("Demo", "New session"):
        await boundary.callback(chat.press(_button(chat.messages[anchor], label)), None)

    labels = [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ]
    assert labels[:4] == [profile_names()[name] for name in names]
    assert labels[4:] == ["🛡️ Permissions", "⏰ Schedule", "‹ Demo"]

    new_session = chat.messages[anchor].text
    assert "<code>Claude  Ask me</code>\n<code>Codex   Ask me</code>" in new_session
    await boundary.callback(chat.press(_button(chat.messages[anchor], "🛡️ Permissions")), None)
    assert [
        unpadded(button.text)
        for row in chat.messages[anchor].reply_markup.inline_keyboard
        for button in row
    ] == ["Claude: Ask me", "Codex: Ask me", "‹ New session"]
    back = chat.messages[anchor].reply_markup.inline_keyboard[-1][0]
    await boundary.callback(chat.press(back.callback_data), None)

    await boundary.callback(chat.press(_button(chat.messages[anchor], labels[3])), None)
    assert [str(command.profile_id) for command in launcher.commands] == ["opencode"]


def _button(message, label: str) -> str:
    buttons = [button for row in message.reply_markup.inline_keyboard for button in row]
    for button in buttons:
        # Marker-stripped: a navigation-bar button carries it when the owner is
        # already inside that flow.
        if button.text.removeprefix("• ") == label:
            return button.callback_data
    for button in buttons:
        # A session picker reads `🟢 #7 Demo` since the redesign; the label is its last token.
        if button.text.endswith(f" {label}"):
            return button.callback_data
    raise AssertionError(f"no {label!r} button in {message.text!r}")


@pytest.mark.asyncio
async def test_pressing_an_agent_issues_exactly_one_instant_launch() -> None:
    """The owner request: choosing the agent starts the session, with no review step.

    Driven through `callback()` rather than `_reply_for`, so the token is minted by the
    screen that draws the button and claimed by the press — which is the part that has to
    hold, not the routing.
    """
    boundary, launcher = _boundary()
    chat = FakeChat()
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Demo")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "New session")), None)

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Claude")), None)

    assert len(launcher.commands) == 1
    assert str(launcher.commands[0].project_id) == _PROJECT
    assert str(launcher.commands[0].profile_id) == "claude"


@pytest.mark.asyncio
async def test_an_instant_launch_carries_no_label() -> None:
    """Naming a session is a later act from its own menu, so the launch itself is unnamed."""
    boundary, launcher = _boundary()
    chat = FakeChat()
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Demo")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "New session")), None)

    await boundary.callback(chat.press(_button(chat.messages[anchor], "Claude")), None)

    assert launcher.commands[0].label is None


@pytest.mark.asyncio
async def test_a_second_instant_launch_press_is_dropped_not_serviced() -> None:
    """DEC-008, and the reason removing the confirmation is safe.

    The confirmation was never the thing preventing a double launch — the one-shot mutation
    claim is, and Sub-plan 1 made it durable rather than process-local. A double-tap on a
    twenty-second startup is the failure this pins: the repeat is dropped, and the launch
    already in flight is untouched.
    """
    boundary, launcher = _boundary()
    chat = FakeChat()
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Demo")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "New session")), None)
    agent = _button(chat.messages[anchor], "Claude")

    await boundary.callback(chat.press(agent, on=anchor), None)
    await boundary.callback(chat.press(agent, on=anchor), None)

    assert len(launcher.commands) == 1, "a second press must not start a second session"


@pytest.mark.asyncio
async def test_an_instant_launch_tells_the_owner_it_is_running() -> None:
    """Up to twenty seconds pass before a profile reports ready.

    Telegram clears the button spinner the moment the query is answered, so without a notice
    on the action that now launches, the owner presses an agent and watches an unchanged
    screen. The notice moved here from the review step that used to carry it.
    """
    boundary, _ = _boundary()

    assert boundary._pending_notice("launch.profile") == (
        "Launching — waiting for the agent to become ready…"
    )
    assert boundary._pending_notice("launch.confirm") is None


@pytest.mark.asyncio
async def test_the_instant_launch_button_carries_a_one_shot_mutation_token() -> None:
    """The guarantee itself, asserted where a regression can be seen.

    The double-tap test above passes even with `mutation=True` removed from the agent button,
    because production answers callbacks sequentially (`concurrent_updates(False)`): the first
    press retires the message's keyboard and prunes its tokens, so the second press resolves
    to nothing and the launch is dropped by *pruning* rather than by the claim. That is a real
    protection and it is worth having — but it is not the one the stage rests on, and it does
    not survive the cases pruning cannot reach: a redelivered update, two presses racing
    across the window before the render lands, or a second process.

    So this pins the property directly — the token behind the agent button is a mutation
    token — and the claim below pins that a mutation is one-shot at the store, which is what
    holds when pruning does not.
    """
    boundary, _ = _boundary()
    chat = FakeChat()
    await boundary.launch_command(chat.message_update("/launch"), None)
    anchor = chat.content_messages[0].message_id
    await boundary.callback(chat.press(_button(chat.messages[anchor], "Demo")), None)
    await boundary.callback(chat.press(_button(chat.messages[anchor], "New session")), None)
    token = _button(chat.messages[anchor], "Claude")

    state = boundary.callbacks.resolve(token, owner_id=7, chat_id=11, message_id=anchor)

    assert state is not None
    assert state.mutation is True, "the agent button must carry the one-shot, not a plain token"
    assert boundary.callbacks.claim_mutation(token, owner_id=7, chat_id=11, message_id=anchor)
    assert not boundary.callbacks.claim_mutation(
        token, owner_id=7, chat_id=11, message_id=anchor
    ), "a claimed mutation is never claimable twice, which is what survives a redelivery"
