"""The console's agent list is agents, a schedule and Back: permissions are chosen in Settings.

The owner chose "Settings default only" for the console (2026-12-29). A launch starts with the
default stored for its agent, read when the agent is chosen, since the list says nothing of it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from backends import SessionUseCaseDouble, tui_context_for
from textual.widgets import OptionList
from tui_feedback import announcements, status

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.model import LaunchSelection
from remote_agents.adapters.tui.screens.launch import ProfilesScreen
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import LaunchOutcome
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.domain.profiles import PermissionPreset

_PROJECT = CatalogProject("opaque-existing", "existing", "dev-area", "Registered")
_CLAUDE, _CODEX, _PI = (ProfileId(name) for name in ("claude", "codex", "pi"))


class _Sessions(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.commands = []

    async def launch(self, command):
        self.commands.append(command)

        class Record:
            orphan_provenance = None
            session_id = SessionId.new()
            state = SessionState.RUNNING

        return LaunchOutcome(Record(), False)


class _Stored:
    def __init__(self) -> None:
        self.values = {_CLAUDE: PermissionPreset.ASK, _CODEX: PermissionPreset.APPROVE_FOR_ME}
        self.broken = False

    async def read(self, profile_id):
        if self.broken:
            raise OSError("fixture read refused")
        return self.values[profile_id]


@pytest.fixture
def stored() -> _Stored:
    return _Stored()


@pytest.fixture
def sessions() -> _Sessions:
    return _Sessions()


@pytest.fixture
def app(stored, sessions) -> RemoteAgentsTui:
    context = tui_context_for(
        sessions=sessions,
        projects=object(),
        profiles=tuple(ProfileAvailability(str(a), True) for a in (_CLAUDE, _CODEX, _PI)),
        refresh_catalogue=lambda: (_PROJECT,),
        attach_argv=lambda _: ("attach",),
        catalogue=(_PROJECT,),
    )
    presets = PermissionSettings(
        stored,
        profiles={agent: tuple(PermissionPreset) for agent in (_CLAUDE, _CODEX)},
        names={_CLAUDE: "Claude", _CODEX: "Codex", _PI: "Pi"},
    )
    backend = replace(context.backend, permission_presets=presets, schedules=object())
    return RemoteAgentsTui(replace(context, backend=backend))


async def _open(app, pilot) -> OptionList:
    app.selection = LaunchSelection(project=_PROJECT)
    await app.push_screen(ProfilesScreen())
    await pilot.pause()
    return app.screen.query_one("#choices", OptionList)


async def test_the_list_holds_agents_a_schedule_and_back(app) -> None:
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        keys = [str(option.id) for option in choices.options]
        assert not [key for key in keys if key.startswith("permissions:")]
        assert keys[:-1] == ["claude", "codex", "pi", "schedule"]
        assert str(choices.options[-1].prompt) == "Back"
        assert choices.highlighted == len(keys) - 1, "rests on Back (DEC-007)"


@pytest.mark.parametrize(
    ("agent", "started_with"),
    [
        (_CLAUDE, PermissionPreset.ASK),
        (_CODEX, PermissionPreset.APPROVE_FOR_ME),
        (_PI, None),  # it takes no preset, and a pick for it is refused
    ],
    ids=str,
)
async def test_a_launch_starts_with_the_default_stored_for_its_agent(
    app, sessions, agent, started_with
) -> None:
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await app.screen.choose(str(agent))
        await pilot.pause()
    assert [(c.profile_id, c.permissions) for c in sessions.commands] == [(agent, started_with)]


async def test_a_default_changed_while_the_list_is_open_is_the_one_used(
    app, sessions, stored
) -> None:
    async with app.run_test() as pilot:
        await _open(app, pilot)
        stored.values[_CLAUDE] = PermissionPreset.FULL_ACCESS
        await app.screen.choose("claude")
        await pilot.pause()
    assert [c.permissions for c in sessions.commands] == [PermissionPreset.FULL_ACCESS]


async def test_a_default_that_cannot_be_read_starts_nothing_and_says_why(
    app, sessions, stored
) -> None:
    async with app.run_test() as pilot:
        await _open(app, pilot)
        stored.broken = True
        await app.screen.choose("claude")
        await pilot.pause()
        assert "Nothing was started" in status(app)
        assert any("fixture read refused" in said for said in announcements(app))
    assert sessions.commands == []
