"""The TUI offers "Shared folder / Own worktree" only on contention (BL-116).

Pilot-driven through the launch flow: with no other session live on the project, choosing an
agent launches as it always has; with one, a choice screen comes first, and Escape from it
launches nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest
from backends import tui_context_for
from textual.widgets import OptionList
from tui_feedback import announcements, status
from tui_positions import position

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.permission_presets import PermissionSettings, permission_label
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import LaunchOutcome
from remote_agents.application.session_folders import SERVER_HOLD_SENTENCES
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import ServerHold

_PROJECT = CatalogProject("opaque-existing", "existing", "dev-area", "Registered")


@dataclass(slots=True)
class _Record:
    orphan_provenance = None

    session_id: SessionId
    state: SessionState


class _Launcher:
    def __init__(
        self,
        *,
        offered: bool,
        state: SessionState = SessionState.RUNNING,
        failed: str | None = None,
    ) -> None:
        self.offered = offered
        self.state = state
        self.failed = failed
        self.commands: list[LaunchCommand] = []

    async def project_usage(self) -> tuple[()]:
        return ()

    async def worktree_offered(self, project_id) -> bool:
        return self.offered

    async def launch(self, command: LaunchCommand) -> LaunchOutcome:
        self.commands.append(command)
        return LaunchOutcome(
            _Record(SessionId.new(), self.state),  # type: ignore[arg-type]
            False,
            worktree_failed=self.failed,
        )


class _NoCreation:
    def available_areas(self) -> tuple[str, ...]:
        return ()


class _Presets:
    async def read(self, profile_id) -> PermissionPreset:
        return PermissionPreset.ASK


def _app(launcher: _Launcher, *agents: str, **capabilities: object) -> RemoteAgentsTui:
    context = tui_context_for(
        sessions=launcher,
        projects=_NoCreation(),
        profiles=tuple(ProfileAvailability(agent, True) for agent in agents or ("claude",)),
        refresh_catalogue=lambda: (_PROJECT,),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        catalogue=(_PROJECT,),
    )
    return RemoteAgentsTui(replace(context, backend=replace(context.backend, **capabilities)))


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


async def _choose(app: RemoteAgentsTui, pilot, key: str) -> None:
    await app.screen.choose(key)
    await pilot.pause()


async def _to_profiles(app: RemoteAgentsTui, pilot) -> None:
    await _choose(app, pilot, "opaque-existing")
    await _choose(app, pilot, "launch")
    assert position(app) == "PROFILES"


async def test_new_session_offers_the_agents_then_permissions_then_a_schedule() -> None:
    """Everything a new session can be started with is on one screen, as on the bot. The fourth
    row the old route had, the worktree, is asked after the agent and only on contention
    (DEC-124): the tests under this one."""
    app = _app(
        _Launcher(offered=False),
        "claude",
        "codex",
        "opencode",
        "cursor-agent",
        permission_presets=PermissionSettings(
            _Presets(),
            profiles={ProfileId(agent): tuple(PermissionPreset) for agent in ("claude", "codex")},
            names={ProfileId("claude"): "Claude", ProfileId("codex"): "Codex"},
        ),
        schedules=object(),
    )
    async with app.run_test() as pilot:
        await _choose(app, pilot, "opaque-existing")
        assert not any("Schedule a" in row for row in _rows(app)), "moved, not repeated"
        await _choose(app, pilot, "launch")

        assert _rows(app) == [
            "claude",
            "codex",
            "opencode",
            "grok",
            f"Claude launch permissions · {permission_label(PermissionPreset.ASK)}",
            f"Codex launch permissions · {permission_label(PermissionPreset.ASK)}",
            "Schedule a session",
            "Back",
        ]
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.highlighted == len(_rows(app)) - 1, "rests on Back (DEC-007)"
        await _choose(app, pilot, "schedule")
        assert position(app) == "SCHEDULE"
        await pilot.press("escape")
        await pilot.pause()
        assert position(app) == "PROFILES"


async def test_with_no_contention_enter_on_a_profile_launches_regular() -> None:
    launcher = _Launcher(offered=False)
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")

    assert [command.mode for command in launcher.commands] == ["regular"]


async def test_with_contention_a_choice_comes_first_and_own_worktree_launches_one() -> None:
    launcher = _Launcher(offered=True)
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        assert position(app) == "MODE"
        assert launcher.commands == []
        assert [str(option.prompt) for option in app.screen.query("#choices").first().options][
            :2
        ] == ["Shared folder", "Own worktree"]
        await _choose(app, pilot, "worktree")

    assert [command.mode for command in launcher.commands] == ["worktree"]
    assert str(launcher.commands[0].profile_id) == "claude"


async def test_shared_folder_launches_regular() -> None:
    launcher = _Launcher(offered=True)
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        await _choose(app, pilot, "regular")

    assert [command.mode for command in launcher.commands] == ["regular"]


async def test_escape_from_the_choice_returns_to_the_agents_and_launches_nothing() -> None:
    launcher = _Launcher(offered=True)
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        assert position(app) == "MODE"
        await pilot.press("escape")
        await pilot.pause()
        assert position(app) == "PROFILES"

    assert launcher.commands == []


async def test_a_worktree_that_could_not_be_made_is_reported_and_nothing_attaches() -> None:
    launcher = _Launcher(offered=True, state=SessionState.FAILED, failed="fatal: bad ref")
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        await _choose(app, pilot, "worktree")
        assert position(app) == "MODE"
        line, toasts = status(app), announcements(app)

    assert len(launcher.commands) == 1
    assert "Nothing was started" in line
    assert any("Its worktree could not be made: fatal: bad ref" in toast for toast in toasts)


async def test_a_queued_enter_after_a_failed_worktree_launch_starts_nothing_more() -> None:
    """The guard `ProfilesScreen` has, here: `_busy` is clear again once a launch has failed,
    so a second selection queued behind the first must be refused by the cursor resting on
    nothing -- or it would start a second session and a second branch in the owner's repo."""
    launcher = _Launcher(offered=True, state=SessionState.FAILED, failed="fatal: bad ref")
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        await _choose(app, pilot, "worktree")
        await _choose(app, pilot, "worktree")
        await _choose(app, pilot, "regular")

    assert len(launcher.commands) == 1


async def test_an_unavailable_folder_is_named_and_offers_no_attach_command():
    from remote_agents.application.session_folders import FOLDER_UNAVAILABLE_SENTENCE

    class FolderRefused(_Launcher):
        async def launch(self, command):
            self.commands.append(command)
            return LaunchOutcome(
                _Record(SessionId.new(), SessionState.FAILED),
                False,
                folder_unavailable=True,
            )

    launcher = FolderRefused(offered=False)
    app = _app(launcher)
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        line, toasts = status(app), announcements(app)

    assert len(launcher.commands) == 1
    assert "Nothing was started" in line
    assert "Attach with" not in line
    assert FOLDER_UNAVAILABLE_SENTENCE in " ".join(toasts)
    assert "No pane was started." in " ".join(toasts)
    assert "pane may still exist" not in " ".join(toasts)


@pytest.mark.parametrize("hold", list(ServerHold))
async def test_a_held_server_is_named_and_offers_no_attach_command(hold):
    class Held(_Launcher):
        async def launch(self, command):
            self.commands.append(command)
            return LaunchOutcome(
                _Record(SessionId.new(), SessionState.FAILED), False, server_hold=hold
            )

    app = _app(Held(offered=False))
    async with app.run_test() as pilot:
        await _to_profiles(app, pilot)
        await _choose(app, pilot, "claude")
        line, toasts = status(app), " ".join(announcements(app))

    assert "Nothing was started" in line
    assert "Attach with" not in line
    assert SERVER_HOLD_SENTENCES[hold] in toasts
    assert "pane may still exist" not in toasts
