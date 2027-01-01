"""What the stored default model and effort become on a launch, a resume and a reopen.

A launch reads the current tables on every start and appends the curated words after the
permission words; a resume and a reopen add none; Codex and OpenCode keep plain launch lines.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_tmux import FakeTerminal

from remote_agents.adapters.agents.registry import (
    adopt_templates,
    connected_resumes,
    launch_permissions,
    program_table,
    provider_descriptors,
    telemetry_launches,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.adapters.workflow.handoff_envelopes import FileHandoffEnvelopes
from remote_agents.application.commands import LaunchCommand, ResumeCommand
from remote_agents.application.model_defaults import model_default
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.application.services import SessionService
from remote_agents.composition.limits_source import (
    ConfigPermissionSetting,
    ConfigRemoteControlDefault,
)
from remote_agents.composition.service import build_rollover_pass
from remote_agents.composition.tui import _profile_factory, _resume_profile_factory
from remote_agents.config import read_model_default
from remote_agents.domain.cli_generation import declare_programs
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.model_defaults import ModelDefaultWay
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import PermissionPreset, closed_profiles
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.session_telemetry import (
    TELEMETRY_HEADER,
    hold_port,
    make_key,
    session_token,
)
from remote_agents.ports.terminal import TerminalObservation
from remote_agents.production import ProductionPaths

PROJECT = ProjectId("fixture-project")
DESCRIPTORS = provider_descriptors()
DECLARATIONS = {
    descriptor.profile_id: descriptor.model_defaults
    for descriptor in DESCRIPTORS
    if descriptor.model_defaults is not None
}
LAUNCH_AGENTS = [
    descriptor
    for descriptor in DESCRIPTORS
    if descriptor.model_defaults is not None
    and descriptor.model_defaults.way is ModelDefaultWay.LAUNCH
]
AT_LAUNCH = [descriptor.profile_id for descriptor in DESCRIPTORS if descriptor.launch_permissions]
AGY, CLAUDE = ProfileId("agy"), ProfileId("claude")
CODEX, OPENCODE = ProfileId("codex"), ProfileId("opencode")
FLAGS = {
    "claude": ("--model", "--effort"),
    "cursor-agent": ("--model", "--reasoning-effort"),
    "pi": ("--model", "--thinking"),
    "agy": ("--model", "--effort"),
}
BASE = {
    "claude": [],
    "cursor-agent": [],
    "pi": [],
    "agy": ["--no-server", "--settings", '{"usageIndicators":["context"]}'],
}


class ClaudesOwn:
    async def read(self) -> RemoteControlDefault:
        return RemoteControlDefault.ON


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.connection = open_database(tmp_path / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.bindings = SQLitePermissionBindings(self.connection)
        self.config = tmp_path / "config.toml"
        self.set_config({}, {})
        self.intents = tmp_path / "intents"
        self.paths = ProductionPaths.for_home(tmp_path / "home")
        self.paths.state_directory.mkdir(parents=True)
        gateway = type(
            "Gateway",
            (),
            {
                "intent_directory": self.intents,
                "inventory": lambda _: _answer(TmuxInventory((), ())),
                "capture": lambda *_, **__: _answer(""),
                "launch": lambda *_: _answer(None),
                "respawn": lambda *_: _answer(None),
            },
        )()
        definitions = {definition.profile_id: definition for definition in closed_profiles()}
        self.terminal = TmuxTerminal(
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
            telemetry=telemetry_launches(self.paths, DESCRIPTORS),
        )
        live = {
            descriptor.profile_id: descriptor.live_permissions(
                SimpleNamespace(
                    activity_directory=tmp_path,
                    pane=None,
                    present_conversation=None,
                    servers={},
                )
            )
            for descriptor in DESCRIPTORS
            if descriptor.live_permissions is not None
        }
        self.settings = PermissionSettings(
            ConfigPermissionSetting(self.config),
            profiles={
                descriptor.profile_id: descriptor.permission_presets
                for descriptor in DESCRIPTORS
                if descriptor.permission_presets is not None
            },
            launch_only=launch_permissions(DESCRIPTORS),
            live_permissions=live,
            thread_addressed=frozenset(
                descriptor.profile_id
                for descriptor in DESCRIPTORS
                if descriptor.thread_permissions is not None
            ),
        )

        async def defaults(profile_id: ProfileId):
            model, effort = read_model_default(self.config, str(profile_id))
            return model_default(DECLARATIONS.get(profile_id), model, effort)

        self.model_defaults = defaults
        self.service = SessionService(
            self.store,
            self.terminal,
            permissions=SessionPermissions(self.settings, self.bindings, self.store),
            remote_control_defaults={
                AGY: ConfigRemoteControlDefault(self.config, "agy_start_connected"),
            },
            model_defaults=defaults,
        )

    def set_config(self, models: dict[str, str], efforts: dict[str, str]) -> None:
        body = "[limits]\n"
        if models:
            body += "\n[models]\n" + "".join(
                f"{profile} = {json.dumps(value)}\n" for profile, value in models.items()
            )
        if efforts:
            body += "\n[efforts]\n" + "".join(
                f"{profile} = {json.dumps(value)}\n" for profile, value in efforts.items()
            )
        self.config.write_text(body, encoding="utf-8")

    def intent(self, outcome) -> dict:
        path = self.intents / f"{outcome.record.session_id}.json"
        return json.loads(path.read_text())

    def argv(self, outcome) -> list[str]:
        return self.intent(outcome)["argv"]


async def _answer(value):
    return value


def _conversation(profile_id: ProfileId) -> ResolvedConversation:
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


@pytest.mark.parametrize("descriptor", LAUNCH_AGENTS, ids=lambda d: str(d.profile_id))
async def test_a_fresh_launch_carries_the_stored_default_after_its_own_words(
    rig, descriptor
) -> None:
    profile_id = descriptor.profile_id
    assert descriptor.model_defaults is not None
    effort = descriptor.model_defaults.effort_levels[-1]
    rig.set_config({str(profile_id): "standin-model"}, {str(profile_id): effort})

    fresh = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "launch"))

    model_flag, effort_flag = FLAGS[str(profile_id)]
    assert rig.argv(fresh) == [
        "/fixture/agent",
        *BASE[str(profile_id)],
        model_flag,
        "standin-model",
        effort_flag,
        effort,
    ]
    assert not any("=" in word for word in rig.argv(fresh)), "a value was joined into its flag"


@pytest.mark.parametrize(
    ("profile_id", "preset"),
    [(CLAUDE, PermissionPreset.ASK), (AGY, PermissionPreset.ASK)],
    ids=str,
)
async def test_permission_words_precede_the_model_words(rig, profile_id, preset) -> None:
    rig.set_config({str(profile_id): "standin-model"}, {str(profile_id): "high"})

    fresh = await rig.service.launch(
        LaunchCommand(PROJECT, profile_id, "launch", permissions=preset)
    )

    argv = rig.argv(fresh)
    permissions_at = argv.index("--settings" if profile_id == AGY else "--permission-mode")
    model_at = argv.index("--model")
    assert permissions_at < model_at
    assert argv[model_at:] == ["--model", "standin-model", "--effort", "high"]


@pytest.mark.parametrize(
    "profile_id", [CLAUDE, ProfileId("cursor-agent"), ProfileId("pi")], ids=str
)
async def test_a_resume_and_a_reopen_add_no_model_words(rig, profile_id) -> None:
    rig.set_config({str(profile_id): "standin-model"}, {str(profile_id): "high"})
    fresh = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "launch"))
    assert "--model" in rig.argv(fresh)

    resumed = await rig.service.resume(
        ResumeCommand(PROJECT, profile_id, _conversation(profile_id), "resume")
    )
    assert "--model" not in rig.argv(resumed)
    assert "--effort" not in rig.argv(resumed)
    assert "--reasoning-effort" not in rig.argv(resumed)
    assert "--thinking" not in rig.argv(resumed)

    captured: list[tuple[str, ...]] = []

    async def start(session_id, project_id, captured_profile_id, profile, **options):
        captured.append(tuple(options["resolve"](None).argv))
        return TerminalObservation(session_id, live=False, preserved=False, detail="invalid_intent")

    original = rig.terminal._start_profile
    rig.terminal._start_profile = start  # type: ignore[method-assign]
    try:
        rig.terminal._servers[str(profile_id)] = _ConversationServer()
        await rig.terminal.reopen(SessionId.new(), PROJECT, profile_id)
    finally:
        rig.terminal._start_profile = original  # type: ignore[method-assign]
    assert captured and all(
        "--model" not in argv
        and "--effort" not in argv
        and "--reasoning-effort" not in argv
        and "--thinking" not in argv
        for argv in captured
    )


class _ConversationServer:
    async def conversation(self, session_id):
        return "ses_kept"


@pytest.mark.parametrize("profile_id", [CODEX, OPENCODE], ids=str)
async def test_an_agent_told_after_launch_keeps_a_plain_launch_line(rig, profile_id) -> None:
    rig.set_config({str(profile_id): "standin-model"}, {})

    fresh = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "launch"))

    assert rig.argv(fresh) == ["/fixture/agent"]


@pytest.mark.parametrize("descriptor", LAUNCH_AGENTS, ids=lambda d: str(d.profile_id))
async def test_with_own_stored_the_launch_line_is_the_one_before_this_plan(rig, descriptor) -> None:
    profile_id = descriptor.profile_id
    rig.set_config({str(profile_id): "own"}, {str(profile_id): "own"})

    fresh = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "launch"))

    assert rig.argv(fresh) == ["/fixture/agent", *BASE[str(profile_id)]]


async def test_a_changed_default_is_read_at_the_next_launch_not_cached(rig) -> None:
    rig.set_config({str(CLAUDE): "first-model"}, {str(CLAUDE): "low"})
    first = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "first"))
    rig.set_config({str(CLAUDE): "second-model"}, {str(CLAUDE): "high"})
    second = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "second"))

    assert rig.argv(first)[-4:] == ["--model", "first-model", "--effort", "low"]
    assert rig.argv(second)[-4:] == ["--model", "second-model", "--effort", "high"]


async def test_a_bad_stored_default_refuses_the_launch_before_any_record(rig) -> None:
    rig.config.write_text('[limits]\n\n[models]\nclaude = "has space"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="stored default model"):
        await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "launch"))

    assert await rig.store.list() == ()


async def test_a_bad_value_for_another_profile_does_not_block_this_launch(rig) -> None:
    rig.config.write_text(
        '[limits]\n\n[models]\nclaude = "has space"\ncursor-agent = "grok-model"\n',
        encoding="utf-8",
    )

    fresh = await rig.service.launch(LaunchCommand(PROJECT, ProfileId("cursor-agent"), "launch"))

    assert rig.argv(fresh)[-2:] == ["--model", "grok-model"]


async def test_the_model_defaults_mapping_is_not_required_for_old_launches(rig) -> None:
    rig.service._model_defaults = None
    rig.set_config({str(CLAUDE): "standin-model"}, {str(CLAUDE): "high"})

    fresh = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "launch"))

    assert rig.argv(fresh) == ["/fixture/agent"]


async def test_a_rollover_successor_carries_the_current_default(tmp_path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(
        ["git", "init", "-q", "--template=", "--initial-branch=main", str(project)], check=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "Fixture",
        ],
        check=True,
    )
    handoffs = project / ".claude" / "handoffs"
    handoffs.mkdir(parents=True, mode=0o700)
    for folder in (project / ".claude", handoffs):
        folder.chmod(0o700)
    config = tmp_path / "config.toml"
    config.write_text(
        '[limits]\n\n[models]\nclaude = "old-model"\n\n[efforts]\nclaude = "low"\n',
        encoding="utf-8",
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    terminal = FakeTerminal()
    declarations = DECLARATIONS

    async def lookup(profile_id: ProfileId):
        model, effort = read_model_default(config, str(profile_id))
        return model_default(declarations.get(profile_id), model, effort)

    service = SessionService(SQLiteSessionStore(connection), terminal, model_defaults=lookup)
    handoff = "h-" + "a" * 20
    predecessor = await service.launch(LaunchCommand(PROJECT, CLAUDE, "pred"))
    ready = handoffs / f"{handoff}.ready.json"
    ready.write_text(
        json.dumps(
            {
                "protocol": "planning-handoff",
                "version": 1,
                "event": "HANDOFF_READY",
                "handoff_id": handoff,
                "managed_session_id": str(predecessor.record.session_id),
                "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "plan": "/abs/plan.md",
            }
        ),
        encoding="utf-8",
    )
    ready.chmod(0o600)
    config.write_text(
        '[limits]\n\n[models]\nclaude = "new-model"\n\n[efforts]\nclaude = "high"\n',
        encoding="utf-8",
    )

    async def enabled() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=service,
        terminal=terminal,
        enabled=enabled,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
    )
    declare_programs(program_table(DESCRIPTORS))
    assert FileHandoffEnvelopes().events(project), "the ready envelope was not read"
    try:
        await rollover_pass.run_once()
    finally:
        connection.close()

    assert terminal.launched_model_defaults == [
        (CLAUDE, "old-model", "low"),
        (CLAUDE, "new-model", "high"),
    ]


def _exported(intent: dict) -> set[str]:
    return {name for name in intent["environment"] if "OTEL" in name or "TELEMETRY" in name}


async def test_a_claude_session_is_told_where_to_export_while_the_service_listens(rig) -> None:
    key = make_key(rig.paths.telemetry_key_path)
    held = hold_port(rig.paths.telemetry_port_path, 4318)
    rig.set_config({"claude": "standin-model"}, {})
    fresh = await rig.service.launch(
        LaunchCommand(PROJECT, CLAUDE, "launch", permissions=PermissionPreset.ASK)
    )
    resumed = await rig.service.resume(
        ResumeCommand(PROJECT, CLAUDE, _conversation(CLAUDE), "resume")
    )
    held.close()

    for outcome in (fresh, resumed):
        intent = rig.intent(outcome)
        token = session_token(key, str(outcome.record.session_id))
        environment = intent["environment"]
        assert environment["OTEL_EXPORTER_OTLP_LOGS_HEADERS"] == f"{TELEMETRY_HEADER}={token}"
        assert environment["OTEL_EXPORTER_OTLP_LOGS_ENDPOINT"] == "http://127.0.0.1:4318/v1/logs"
        assert len(_exported(intent)) == 6
        assert intent["argv"][-2] == "--settings", "the words before it are not the agent's"
        assert not any(token in word for word in intent["argv"])
    assert "--model" in rig.argv(fresh) and "--resume" in rig.argv(resumed)


@pytest.mark.parametrize("missing", ["port", "key", "both"])
async def test_a_launch_is_as_it_was_where_the_service_does_not_listen(rig, missing) -> None:
    if missing != "key":
        make_key(rig.paths.telemetry_key_path)
    if missing != "port":
        held = hold_port(rig.paths.telemetry_port_path, 4318)
        if missing == "both":
            held.close()
            rig.paths.telemetry_key_path.unlink()

    fresh = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "launch"))

    assert _exported(rig.intent(fresh)) == set()
    assert rig.argv(fresh) == ["/fixture/agent"]


@pytest.mark.parametrize(
    "profile_id",
    [item.profile_id for item in DESCRIPTORS if item.telemetry_launch is None],
    ids=str,
)
async def test_an_agent_that_exports_nothing_is_told_nothing(rig, profile_id) -> None:
    make_key(rig.paths.telemetry_key_path)
    held = hold_port(rig.paths.telemetry_port_path, 4318)

    fresh = await rig.service.launch(LaunchCommand(PROJECT, profile_id, "launch"))
    held.close()

    assert _exported(rig.intent(fresh)) == set()
    assert rig.argv(fresh) == ["/fixture/agent", *BASE.get(str(profile_id), [])]


async def test_an_export_that_cannot_be_worked_out_costs_no_launch(rig) -> None:
    def broken(session_id, folder):
        raise OSError("settings that cannot be read")

    rig.terminal._telemetry = {CLAUDE: broken}

    fresh = await rig.service.launch(LaunchCommand(PROJECT, CLAUDE, "launch"))

    assert rig.argv(fresh) == ["/fixture/agent"]
