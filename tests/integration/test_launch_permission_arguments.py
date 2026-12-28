"""What the owner chose reaches a fake agent's own arguments, on a launch and a resume: the
permission preset, and whether an Antigravity session starts connected."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.registry import (
    connected_resumes,
    launch_permissions,
    provider_descriptors,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.application.commands import LaunchCommand, ResumeCommand
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.application.services import SessionService
from remote_agents.composition.limits_source import (
    ConfigPermissionSetting,
    ConfigRemoteControlDefault,
)
from remote_agents.composition.tui import _profile_factory, _resume_profile_factory
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import LaunchPermissions, PermissionPreset, closed_profiles
from remote_agents.domain.remote_control import RemoteControlDefault

PROJECT = ProjectId("fixture-project")
DESCRIPTORS = provider_descriptors()
AT_LAUNCH = [d.profile_id for d in DESCRIPTORS if d.launch_permissions is not None]
CLAUDE, GROK, AGY = ProfileId("claude"), ProfileId("cursor-agent"), ProfileId("agy")
MODES = {
    PermissionPreset.PROVIDER_DEFAULT: [],
    PermissionPreset.ASK: ["--permission-mode", "default"],
    PermissionPreset.APPROVE_FOR_ME: ["--permission-mode", "auto"],
    PermissionPreset.FULL_ACCESS: ["--permission-mode", "bypassPermissions"],
}
AGY_MODES = {
    PermissionPreset.PROVIDER_DEFAULT: [],
    PermissionPreset.ASK: [
        "--settings",
        '{"usageIndicators":["context"],"agentMode":"","toolPermission":"request-review"}',
    ],
    PermissionPreset.FULL_ACCESS: ["--dangerously-skip-permissions"],
}
#: Each agent's launch before any preset, how it names a conversation, and what a preset adds.
SAID = {
    CLAUDE: ([], "--resume", MODES),
    GROK: ([], "--resume", MODES),
    AGY: (
        ["--no-server", "--settings", '{"usageIndicators":["context"]}'],
        "--conversation",
        AGY_MODES,
    ),
}
CHOICES = [(agent, preset) for agent, (_, _, modes) in SAID.items() for preset in modes]


#: What `config.toml` holds, by what a start then reads.
CONNECTED = {
    "on": "[remote_control]\nagy_start_connected = true\n",
    "off": "[remote_control]\nagy_start_connected = false\n",
    "never set": "",
    "another value": '[remote_control]\nagy_start_connected = "true"\n',
}


class ClaudesOwn:
    """Claude's default, on in Claude's own file."""

    async def read(self) -> RemoteControlDefault:
        return RemoteControlDefault.ON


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
        live = {
            d.profile_id: d.live_permissions(
                SimpleNamespace(
                    activity_directory=tmp_path,
                    pane=None,
                    present_conversation=None,
                    servers={},
                )
            )
            for d in DESCRIPTORS
            if d.live_permissions is not None
        }
        self.settings = PermissionSettings(
            ConfigPermissionSetting(self.config),
            profiles={
                d.profile_id: d.permission_presets
                for d in DESCRIPTORS
                if d.permission_presets is not None
            },
            launch_only=launch_permissions(DESCRIPTORS),
            live_permissions=live,
            thread_addressed=frozenset(
                d.profile_id for d in DESCRIPTORS if d.thread_permissions is not None
            ),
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
                connected_resumes=connected_resumes(DESCRIPTORS),
            ),
            permissions=SessionPermissions(self.settings, self.bindings, self.store),
            remote_control_defaults={
                AGY: ConfigRemoteControlDefault(self.config, "agy_start_connected"),
            },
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


def test_the_agents_told_at_launch_are_the_measured_ones_with_the_presets_they_take() -> None:
    told = [d for d in DESCRIPTORS if d.launch_permissions is not None]
    declared = {d.profile_id: set(d.permission_presets) for d in told}
    assert declared == {agent: set(modes) for agent, (_, _, modes) in SAID.items()}


def test_an_agent_that_declares_anothers_arguments_is_no_agent_here() -> None:
    (agy,) = [d for d in DESCRIPTORS if d.profile_id == AGY]
    borrowed = LaunchPermissions.reviewed(CLAUDE, PermissionPreset.ASK)
    with pytest.raises(ValueError, match="another agent's"):
        launch_permissions((replace(agy, launch_permissions=borrowed),))


async def test_the_terminal_starts_nothing_for_a_preset_the_agent_does_not_take(rig) -> None:
    """Below the check of the surfaces, which refuse it first."""
    terminal = rig.service._terminal
    said = await terminal.launch(
        SessionId.new(), PROJECT, AGY, permissions=PermissionPreset.APPROVE_FOR_ME
    )
    assert not said.live and said.detail == "invalid_intent"
    assert not rig.intents.exists() or not list(rig.intents.iterdir())


@pytest.mark.parametrize(("profile_id", "preset"), CHOICES, ids=str)
async def test_a_launch_and_a_resume_say_the_chosen_preset_once(rig, profile_id, preset) -> None:
    fresh = await rig.service.launch(
        LaunchCommand(PROJECT, profile_id, "launch", permissions=preset)
    )
    resumed = await rig.service.resume(
        ResumeCommand(PROJECT, profile_id, _conversation(profile_id), "resume", permissions=preset)
    )
    own, resume, modes = SAID[profile_id]
    assert rig.argv(fresh) == ["/fixture/agent", *own, *modes[preset]]
    assert rig.argv(resumed) == ["/fixture/agent", *own, resume, "source-123", *modes[preset]]
    assert await rig.bindings.for_session(fresh.record.session_id) == preset
    state = await rig.bindings.state(fresh.record.session_id)
    if rig.settings.changes_live(profile_id):
        assert state is not None and state.requested is preset and state.applied is None
    else:
        assert state is None, "nothing would confirm it"


@pytest.mark.parametrize("profile_id", AT_LAUNCH, ids=str)
async def test_a_continuation_keeps_its_preset_when_the_default_moves(rig, profile_id) -> None:
    first = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "first"))
    own, _, modes = SAID[profile_id]
    assert rig.argv(first) == ["/fixture/agent", *own], "an unset default changes no launch"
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
    asking = modes[PermissionPreset.ASK]
    assert rig.argv(resumed)[-len(asking) :] == asking


async def test_each_agent_keeps_its_own_default_in_the_config_file(rig) -> None:
    await rig.settings.set(CLAUDE, PermissionPreset.FULL_ACCESS)
    for other in (GROK, AGY):
        assert await rig.settings.read(other) == PermissionPreset.PROVIDER_DEFAULT
    assert await rig.settings.read(ProfileId("codex")) == PermissionPreset.APPROVE_FOR_ME
    assert '[permissions]\nclaude = "full_access"' in rig.config.read_text()


@pytest.mark.parametrize("text", ['cluade = "ask"', 'claude = "yolo"', 'codex = "ask"'])
async def test_a_misspelled_default_refuses_the_launch(rig, text) -> None:
    rig.config.write_text(f"[limits]\n[permissions]\n{text}\n")
    with pytest.raises(ValueError, match="permission"):
        await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "bad"))
    assert await rig.store.list() == ()


async def test_a_default_the_agent_does_not_take_refuses_the_launch(rig) -> None:
    """Typed into the file by hand: Settings neither draws nor saves it."""
    with pytest.raises(ValueError, match="unavailable"):
        await rig.settings.set(AGY, PermissionPreset.APPROVE_FOR_ME)
    rig.config.write_text('[limits]\n[permissions]\nagy = "approve_for_me"\n')
    with pytest.raises(ValueError, match="unavailable"):
        await rig.service.launch(LaunchCommand(PROJECT, AGY, "unoffered"))
    assert await rig.store.list() == ()


@pytest.mark.parametrize("profile_id", AT_LAUNCH, ids=str)
async def test_a_running_session_says_whether_its_mode_changes_live(rig, profile_id) -> None:
    assert rig.settings.changes_live(profile_id) is (profile_id in (CLAUDE, GROK))
    assert rig.settings.changes_live(ProfileId("codex"))


@pytest.mark.parametrize("preset", list(MODES))
def test_the_preset_follows_the_remote_control_name_and_is_not_taken_for_it(rig, preset) -> None:
    """`--remote-control [name]` takes an optional word: the preset must come after that word."""
    terminal = rig.service._terminal
    claude = CLAUDE
    built = terminal._profile_factories[claude](SessionId.new(), True, None)
    said = terminal._permitted(built, claude, preset).argv
    assert said == (*built.argv, *MODES[preset])
    assert built.argv[-2] == "--remote-control" and not built.argv[-1].startswith("-")


@pytest.mark.parametrize("stored", CONNECTED)
@pytest.mark.parametrize("preset", AGY_MODES, ids=str)
@pytest.mark.parametrize("start", ["launch", "resume by the owner", "resume after a restart"])
async def test_an_antigravity_session_is_connected_only_where_the_file_says_true(
    rig, start, preset, stored
) -> None:
    """The flag last of the session's own arguments, as it was measured, and the preset after it."""
    own, resume, modes = SAID[AGY]
    before = None
    if start == "resume after a restart":
        # It was started the other way: the default counts as it is now, not as it was then.
        rig.config.write_text("[limits]\n" + CONNECTED["off" if stored == "on" else "on"])
        before = await rig.service.launch(LaunchCommand(PROJECT, AGY, "before", permissions=preset))
        assert ("--remote-control" in rig.argv(before)) is (stored != "on")
    rig.config.write_text("[limits]\n" + CONNECTED[stored])
    if start == "launch":
        outcome = await rig.service.launch(LaunchCommand(PROJECT, AGY, "it", permissions=preset))
        assert outcome.remote_control is (stored == "on"), "the launch reply names the flag"
    else:
        chosen = (
            {"permissions": preset}
            if before is None
            else {"inherit_permissions_of": before.record.session_id}
        )
        outcome = await rig.service.resume(
            ResumeCommand(PROJECT, AGY, _conversation(AGY), "it", **chosen)
        )
    conversation = [] if start == "launch" else [resume, "source-123"]
    flag = ["--remote-control"] if stored == "on" else []
    assert rig.argv(outcome) == ["/fixture/agent", *own, *conversation, *flag, *modes[preset]]


@pytest.mark.parametrize("preset", AGY_MODES, ids=str)
@pytest.mark.parametrize("broken", ["no file", "not TOML"])
async def test_a_default_that_cannot_be_read_connects_nothing(
    rig, broken, preset, tmp_path
) -> None:
    """On every way to start. The rest of the settings still reads, or no session would start."""
    fresh = await rig.service.launch(LaunchCommand(PROJECT, AGY, "launch", permissions=preset))
    (tmp_path / "broken.toml").write_text("[remote_control\nagy_start_connected = true\n")
    path = tmp_path / ("broken.toml" if broken == "not TOML" else "absent.toml")
    rig.service._remote_control_defaults[AGY] = ConfigRemoteControlDefault(
        path, "agy_start_connected"
    )
    own, resume, modes = SAID[AGY]
    launched = await rig.service.launch(LaunchCommand(PROJECT, AGY, "again", permissions=preset))
    assert rig.argv(launched) == ["/fixture/agent", *own, *modes[preset]]
    for key, chosen in (
        ("owner", {"permissions": preset}),
        ("restart", {"inherit_permissions_of": fresh.record.session_id}),
    ):
        conversation = replace(
            _conversation(AGY), provider_conversation_id=ProviderConversationId(key)
        )
        resumed = await rig.service.resume(ResumeCommand(PROJECT, AGY, conversation, key, **chosen))
        assert rig.argv(resumed) == ["/fixture/agent", *own, resume, key, *modes[preset]]


async def test_claude_s_launch_and_resume_stay_as_they_were(rig) -> None:
    """Its own file decides a resume: `claude` reads it at every start. Only a launch says it."""
    rig.service._remote_control_defaults[CLAUDE] = ClaudesOwn()
    fresh = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "launch"))
    resumed = await rig.service.resume(
        ResumeCommand(PROJECT, CLAUDE, _conversation(CLAUDE), "resume")
    )
    name = f"ra-{fresh.record.session_id}"
    assert rig.argv(fresh) == ["/fixture/agent", "--remote-control", name]
    assert rig.argv(resumed) == ["/fixture/agent", "--resume", "source-123"]


async def test_grok_is_never_connected(rig) -> None:
    """Whatever the file says: it declares no default, so nothing is asked for it."""
    assert GROK not in {d.profile_id for d in DESCRIPTORS if d.remote_control_default is not None}
    rig.config.write_text("[limits]\n" + CONNECTED["on"])
    fresh = await rig.service.launch(LaunchCommand(PROJECT, GROK, "launch"))
    assert rig.argv(fresh) == ["/fixture/agent"]


def test_only_an_agent_with_no_setting_of_its_own_is_told_on_a_resume() -> None:
    assert connected_resumes(DESCRIPTORS) == {AGY: ("--remote-control",)}
