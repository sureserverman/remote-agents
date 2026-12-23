"""The preset the owner chose reaches a fake agent's own arguments, on a launch and a resume."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import launch_permissions, provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.commands import LaunchCommand, ResumeCommand
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.application.services import SessionService
from remote_agents.composition.limits_source import ConfigPermissionSetting
from remote_agents.composition.tui import _profile_factory, _resume_profile_factory
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset, closed_profiles

PROJECT = ProjectId("fixture-project")
DESCRIPTORS = provider_descriptors()
AT_LAUNCH = [d.profile_id for d in DESCRIPTORS if d.launch_permissions is not None]
MODES = {
    PermissionPreset.PROVIDER_DEFAULT: [],
    PermissionPreset.ASK: ["--permission-mode", "default"],
    PermissionPreset.APPROVE_FOR_ME: ["--permission-mode", "auto"],
    PermissionPreset.FULL_ACCESS: ["--permission-mode", "bypassPermissions"],
}


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.connection = open_database(tmp_path / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.bindings = SQLitePermissionBindings(self.connection)
        self.config = tmp_path / "config.toml"
        self.config.write_text("[limits]\n")
        self.intents = tmp_path / "intents"
        gateway = type(
            "Gateway",
            (),
            {
                "intent_directory": self.intents,
                "inventory": lambda _: _answer(TmuxInventory((), ())),
                "capture": lambda *_, **__: _answer(""),
                "launch": lambda *_: _answer(None),
            },
        )()
        definitions = {d.profile_id: d for d in closed_profiles() if d.profile_id in AT_LAUNCH}
        self.settings = PermissionSettings(
            ConfigPermissionSetting(self.config),
            profiles={
                d.profile_id: d.permission_presets
                for d in DESCRIPTORS
                if d.permission_presets is not None
            },
            launch_only=launch_permissions(DESCRIPTORS),
        )
        self.service = SessionService(
            self.store,
            TmuxTerminal(
                gateway,
                {PROJECT: tmp_path},
                {},
                startup_timeout=0.01,
                profile_factories={
                    key: _profile_factory(value, Path("/fixture/agent"), {})
                    for key, value in definitions.items()
                },
                resume_profile_factories={
                    key: _resume_profile_factory(value, Path("/fixture/agent"), {})
                    for key, value in definitions.items()
                },
                launch_permissions=launch_permissions(DESCRIPTORS),
            ),
            permissions=SessionPermissions(self.settings, self.bindings, self.store),
        )

    def argv(self, outcome) -> list[str]:
        path = self.intents / f"{outcome.record.session_id}.json"
        return json.loads(path.read_text())["argv"]


async def _answer(value):
    return value


def _conversation(profile_id):
    return ResolvedConversation(
        ConversationSummary(
            ConversationReference("c-" + "a" * 20),
            profile_id,
            PROJECT,
            ConversationState.RESUMABLE,
            datetime.now(UTC),
        ),
        ProviderConversationId("source-123"),
    )


@pytest.fixture
def rig(tmp_path):
    value = Rig(tmp_path)
    yield value
    value.connection.close()


def test_the_agents_told_at_launch_are_the_two_measured() -> None:
    assert [str(p) for p in AT_LAUNCH] == ["claude", "cursor-agent"]


@pytest.mark.parametrize("profile_id", AT_LAUNCH, ids=str)
@pytest.mark.parametrize("preset", list(MODES))
async def test_a_launch_and_a_resume_say_the_chosen_preset_once(rig, profile_id, preset) -> None:
    fresh = await rig.service.launch(
        LaunchCommand(PROJECT, profile_id, "launch", permissions=preset)
    )
    resumed = await rig.service.resume(
        ResumeCommand(PROJECT, profile_id, _conversation(profile_id), "resume", permissions=preset)
    )
    assert rig.argv(fresh) == ["/fixture/agent", *MODES[preset]]
    assert rig.argv(resumed) == ["/fixture/agent", "--resume", "source-123", *MODES[preset]]
    assert await rig.bindings.for_session(fresh.record.session_id) == preset
    assert await rig.bindings.state(fresh.record.session_id) is None, "nothing would confirm it"


@pytest.mark.parametrize("profile_id", AT_LAUNCH, ids=str)
async def test_a_continuation_keeps_its_preset_when_the_default_moves(rig, profile_id) -> None:
    first = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "first"))
    assert rig.argv(first) == ["/fixture/agent"], "an unset default changes no launch"
    await rig.settings.set(profile_id, PermissionPreset.ASK)
    asked = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "asked"))
    await rig.settings.set(profile_id, PermissionPreset.FULL_ACCESS)
    resumed = await rig.service.resume(
        ResumeCommand(
            PROJECT,
            profile_id,
            _conversation(profile_id),
            "resume",
            inherit_permissions_of=asked.record.session_id,
        )
    )
    assert rig.argv(resumed)[-1] == "default"


async def test_each_agent_keeps_its_own_default_in_the_config_file(rig) -> None:
    claude, grok = AT_LAUNCH
    await rig.settings.set(claude, PermissionPreset.FULL_ACCESS)
    assert await rig.settings.read(grok) == PermissionPreset.PROVIDER_DEFAULT
    assert await rig.settings.read(ProfileId("codex")) == PermissionPreset.APPROVE_FOR_ME
    assert '[permissions]\nclaude = "full_access"' in rig.config.read_text()


@pytest.mark.parametrize("text", ['cluade = "ask"', 'claude = "yolo"', 'codex = "ask"'])
async def test_a_misspelled_default_refuses_the_launch(rig, text) -> None:
    rig.config.write_text(f"[limits]\n[permissions]\n{text}\n")
    with pytest.raises(ValueError, match="permission"):
        await rig.service.launch(LaunchCommand(PROJECT, AT_LAUNCH[0], "bad"))
    assert await rig.store.list() == ()


@pytest.mark.parametrize("profile_id", AT_LAUNCH, ids=str)
async def test_a_running_session_says_it_is_told_only_at_launch(rig, profile_id) -> None:
    assert not rig.settings.changes_live(profile_id)
    assert rig.settings.changes_live(ProfileId("codex"))


@pytest.mark.parametrize("preset", list(MODES))
def test_the_preset_follows_the_remote_control_name_and_is_not_taken_for_it(rig, preset) -> None:
    """`--remote-control [name]` takes an optional word: the preset must come after that word."""
    terminal = rig.service._terminal
    claude = AT_LAUNCH[0]
    built = terminal._profile_factories[claude](SessionId.new(), True, None)
    said = terminal._permitted(built, claude, preset).argv
    assert said == (*built.argv, *MODES[preset])
    assert built.argv[-2] == "--remote-control" and not built.argv[-1].startswith("-")
