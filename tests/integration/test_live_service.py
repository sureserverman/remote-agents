"""Live Telegram service composition is owner-only and CLI-addressable without a network."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from backends import SessionUseCaseDouble, backend_for
from owner_channels import channels_over, recording_channels
from stop_results import a_clean_stop, a_stop_that_did_not_take, a_verified_force_stop
from telegram.error import BadRequest, TelegramError

from remote_agents.adapters.agents.registry import profile_trust_dialogs
from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
from remote_agents.adapters.sqlite.database import (
    open_database,
    open_ui_database,
    ui_database_path,
)
from remote_agents.adapters.telegram.grammar import STALE
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import (
    _BOT_DESCRIPTION,
    _BOT_SHORT_DESCRIPTION,
    _OWNER_COMMANDS,
    PrivateBotBoundary,
    _sync_owner_metadata,
    audit_bot_metadata,
    build_private_bot,
    unmarked,
)
from remote_agents.adapters.telegram.stops import CONFIRMED_FORCE
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import LaunchOutcome
from remote_agents.application.session_actions import GRACEFUL_TIMEOUT, UNKNOWN_SESSION
from remote_agents.bootstrap import (
    _resolve_profile_executable,
    main,
)
from remote_agents.composition.service import (
    _JUST_FINISHED_SECONDS,
    ServiceComposition,
    _check_waiting_turns_once,
    _watch_activity_once,
    _watch_activity_periodically,
)
from remote_agents.config import ConfigError, TelegramSecrets
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
)
from remote_agents.ports.session_store import ProjectUsage
from remote_agents.ports.terminal import TerminalTargetMissing


@pytest.fixture(autouse=True)
def _log_levels_put_back(monkeypatch):
    """`serve` sets the service's log levels for real (`_configure_service_logging`). Left
    raised, every later test in the run that asserts a DEBUG line from `remote_agents` sees
    nothing -- which is how `test_usage_api` failed only in a full run."""
    import logging

    for name in ("", "remote_agents"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)


def test_private_bot_boundary_accepts_only_the_exact_configured_private_chat() -> None:
    boundary = build_private_bot(7, 11)
    trusted = SimpleNamespace(
        effective_user=SimpleNamespace(id=7), effective_chat=SimpleNamespace(id=11, type="private")
    )
    foreign_user = SimpleNamespace(
        effective_user=SimpleNamespace(id=8), effective_chat=SimpleNamespace(id=11, type="private")
    )
    group = SimpleNamespace(
        effective_user=SimpleNamespace(id=7), effective_chat=SimpleNamespace(id=11, type="group")
    )

    assert boundary.permits(trusted)
    assert not boundary.permits(foreign_user)
    assert not boundary.permits(group)


def test_profile_executable_resolver_includes_the_user_nvm_installation(tmp_path) -> None:
    executable = tmp_path / ".nvm" / "versions" / "node" / "v22" / "bin" / "codex"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o700)

    assert _resolve_profile_executable("codex", tmp_path) == executable


def test_doctor_uses_the_private_default_config_and_reports_operational_components(
    tmp_path, monkeypatch, capsys
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    paths = _DoctorPaths(config)
    monkeypatch.setattr("remote_agents.bootstrap.ProductionPaths.for_home", lambda _home: paths)
    monkeypatch.setattr(
        "remote_agents.bootstrap.database_is_ready", lambda _path, _migrations=None: True
    )
    monkeypatch.setattr("remote_agents.bootstrap._command_succeeds", lambda _argv: True)
    monkeypatch.setattr(
        "remote_agents.bootstrap._telegram_credentials_are_private", lambda _paths: True
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr(
        "remote_agents.composition.backend.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr(
        "remote_agents.composition.backend.build_catalogue", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.probe_profiles",
        lambda *_args, **_kwargs: (
            _compatibility("claude"),
            _compatibility("codex"),
            _compatibility("opencode"),
            _compatibility("cursor-agent"),
        ),
    )
    monkeypatch.setattr(
        "remote_agents.composition.tui.probe_profiles",
        lambda *_args, **_kwargs: (
            _compatibility("claude"),
            _compatibility("codex"),
            _compatibility("opencode"),
            _compatibility("cursor-agent"),
        ),
    )

    assert main(["doctor", "--json"]) == 0

    report = __import__("json").loads(capsys.readouterr().out)
    assert report["healthy"] is True
    # `ui_store` joined in BL-092: the surface store is reported as its own component.
    assert set(report["components"]) == {
        "core",
        "store",
        "ui_store",
        "tmux",
        "telegram",
        "service",
        "profiles",
    }
    # A green report says the config was compared, rather than leaving the operator to infer
    # it from the absence of a complaint.
    assert report["config"]["readable"] is True
    assert report["config"]["missing"] == [] and report["config"]["unknown"] == []
    assert [profile["status"] for profile in report["profiles"]] == ["AVAILABLE"] * 4


@pytest.mark.asyncio
async def test_private_bot_boundary_renders_and_refreshes_only_issued_owner_callbacks() -> None:
    boundary = build_private_bot(7, 11)
    message = _Message()
    update = _trusted_update(message=message)

    await boundary.start(update, None)

    assert message.replies[0]["text"] == "🗂️ <b>Sessions</b> · 0\n\nNothing is running."
    # Legacy boards retain their issued, message-bound navigation tokens.
    launch = boundary.callbacks.create("launch.open", "projects", 7, 11, message_id=1)
    callback = _Callback(launch)
    await boundary.callback(_trusted_update(callback=callback), None)

    assert callback.answers == [None]
    assert callback.edits[0]["text"].startswith("📁 <b>Projects</b> · 0")

    await boundary.callback(_trusted_update(callback=callback), None)

    # A delayed repeat acknowledges the old keyboard and keeps the current Projects page.
    assert callback.answers == [None, "That button was out of date."]
    assert len(callback.edits) == 1
    assert not callback.sends


@pytest.mark.asyncio
async def test_private_bot_boundary_launches_on_the_agent_press_and_drops_a_repeat() -> None:
    launcher = _Launcher()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("claude", True),),
    )
    message = _Message()
    await boundary.start(_trusted_update(message=message), None)
    # Legacy boards retain their issued, message-bound navigation tokens.
    launch = boundary.callbacks.create("launch.open", "projects", 7, 11, message_id=1)
    projects = _Callback(launch)
    await boundary.callback(_trusted_update(callback=projects), None)
    project = projects.edits[0]["reply_markup"].inline_keyboard[0][0].callback_data
    screen = _Callback(project)
    await boundary.callback(_trusted_update(callback=screen), None)
    new_session = screen.edits[-1]["reply_markup"].inline_keyboard[0][0].callback_data
    profiles = _Callback(new_session)
    await boundary.callback(_trusted_update(callback=profiles), None)
    profile = profiles.edits[0]["reply_markup"].inline_keyboard[0][0].callback_data
    launched = _Callback(profile)
    await boundary.callback(_trusted_update(callback=launched), None)

    # Three presses from Home, not five: choosing the agent starts the session, and there is
    # no review screen between the choice and the launch.
    assert len(launcher.commands) == 1
    assert str(launcher.commands[0].project_id) == "a" * 24
    assert str(launcher.commands[0].profile_id) == "claude"
    assert launcher.commands[0].label is None, "a launch is unnamed; naming it comes later"

    # DEC-008: the same button pressed again is dropped, never serviced into a second session.
    await boundary.callback(_trusted_update(callback=_Callback(profile)), None)

    assert len(launcher.commands) == 1, "a second press must not start a second session"


@pytest.mark.asyncio
@pytest.mark.parametrize("carried", (True, False))
async def test_the_launch_reply_names_remote_control_only_when_the_launch_carried_it(
    carried: bool,
) -> None:
    """The phrase follows what the launch *did*, not what the setting currently reads.

    Both arms run the identical launch and differ only in what the service reports having
    passed -- which is the whole reason `LaunchOutcome` carries the flag rather than the
    surface re-reading the stored default. A surface that re-read it would print the same
    sentence in both arms here whenever the file happened to say *on*.

    There is deliberately no phrase for the negative arm: an absence covers *off*, *Claude's
    default* and an agent with no such setting at all, and one sentence standing for three
    situations would be read as a report about the first.
    """
    created = _record(SessionState.RUNNING, "running", ProjectId("a" * 24))
    launcher = _Launcher()
    launcher.launch_result = created
    launcher.launch_remote_control = carried
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("claude", True),),
    )
    token = boundary.callbacks.create(
        "launch.profile", "a" * 24 + "|claude", 7, 11, 1, mutation=True
    )

    reply = await boundary.launch_resume._launch_reply("a" * 24 + "|claude", token, 1)

    assert "<b>Started</b>" in reply["text"]
    assert ("with Remote Control" in reply["text"]) is carried, (
        "the reply must name the flag when the launch carried it and stay silent when it "
        "did not -- the sentence is a report about this launch, not about the settings file"
    )


@pytest.mark.asyncio
async def test_a_genuinely_failed_launch_no_longer_blames_workspace_trust() -> None:
    """The branch survives; the sentence it used to carry does not.

    It said "Workspace trust is never approved remotely. Resolve any trust or startup check
    locally" — which was the honest thing to say when a trust-blocked launch was the main way
    to reach this reply. It no longer is: those launches are recorded `untrusted` and answered
    from the bot (DEC-016, DEC-047, DEC-078). What is left here is a launch that really did
    fail, and telling that owner to go and check a trust dialog sends them looking for a
    screen that is not there.
    """
    failed = _record(SessionState.FAILED, "failed", ProjectId("a" * 24))
    launcher = _Launcher()
    launcher.launch_result = failed
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("cursor-agent", True),),
    )
    token = boundary.callbacks.create(
        "launch.profile", "a" * 24 + "|cursor-agent", 7, 11, 1, mutation=True
    )

    reply = await boundary.launch_resume._launch_reply("a" * 24 + "|cursor-agent", token, 1)

    assert "<b>Did not become ready</b>" in reply["text"]
    assert "never approved remotely" not in reply["text"]
    assert "trust" not in reply["text"].lower()
    assert [
        unpadded(button.text) for row in reply["reply_markup"].inline_keyboard for button in row
    ] == ["↗ Open #1"]


@pytest.mark.asyncio
async def test_private_bot_boundary_ignores_a_duplicate_telegram_edit() -> None:
    boundary = build_private_bot(7, 11)
    message = _Message()
    await boundary.start(_trusted_update(message=message), None)
    # Legacy boards retain their issued, message-bound navigation tokens.
    launch = boundary.callbacks.create("launch.open", "projects", 7, 11, message_id=1)
    callback = _Callback(launch, edit_error=BadRequest("Message is not modified"))

    await boundary.callback(_trusted_update(callback=callback), None)

    assert callback.answers == [None]


@pytest.mark.asyncio
async def test_private_bot_boundary_hides_ended_history_from_sessions_list() -> None:
    launcher = _Launcher()
    launcher.records = [
        _record(SessionState.RUNNING, "active", ProjectId("a" * 24)),
        _record(SessionState.ENDED, "ended", ProjectId("a" * 24)),
    ]
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
    )

    reply = await boundary.sessions._sessions_reply()

    labels = tuple(unpadded(button.text) for row in reply.keyboard for button in row)
    assert labels[0] == "#1 Demo", labels
    assert labels[1:] == ()
    assert "ended" not in labels


@pytest.mark.asyncio
async def test_private_bot_boundary_searches_projects_and_launches_from_a_result() -> None:
    launcher = _Launcher()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(
                CatalogProject("a" * 24, "opaque-editor", "writing", "Registered"),
                CatalogProject("b" * 24, "opaque-verse", "writing", "Registered"),
            ),
            sessions=launcher,
        ),
        profiles=(ProfileAvailability("codex", True),),
    )
    message = _Message()
    await boundary.start(_trusted_update(message=message), None)
    # Legacy boards retain their issued, message-bound navigation tokens.
    launch = boundary.callbacks.create("launch.open", "projects", 7, 11, message_id=1)
    projects = _Callback(launch)
    await boundary.callback(_trusted_update(callback=projects), None)
    search = _button(projects.edits[0], "Search")
    awaiting_search = _Callback(search)
    await boundary.callback(_trusted_update(callback=awaiting_search), None)
    assert awaiting_search.edits[0]["text"].startswith("🔎 <b>Search projects</b>\n")
    assert awaiting_search.sends == [], "the question is drawn, never sent beside the screen"

    result = _Message("verse")
    await boundary.text(_trusted_update(message=result), None)

    project = result.replies[0]["reply_markup"].inline_keyboard[0][0].callback_data
    screen = _Callback(project)
    await boundary.callback(_trusted_update(callback=screen), None)
    new_session = screen.edits[-1]["reply_markup"].inline_keyboard[0][0].callback_data
    profiles = _Callback(new_session)
    await boundary.callback(_trusted_update(callback=profiles), None)
    profile = profiles.edits[0]["reply_markup"].inline_keyboard[0][0].callback_data
    launched = _Callback(profile)
    await boundary.callback(_trusted_update(callback=launched), None)

    # The search still reaches a launch; what it no longer reaches is a label step. Naming a
    # session moved to the session's own menu, so a launch arrives unnamed.
    assert str(launcher.commands[0].project_id) == "b" * 24
    assert launcher.commands[0].label is None


@pytest.mark.asyncio
async def test_owner_commands_render_only_the_private_chat_surface() -> None:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),)),
    )
    launch = _Message()
    sessions = _Message()
    help_message = _Message()

    await boundary.launch_command(_trusted_update(message=launch), None)
    await boundary.sessions_command(_trusted_update(message=sessions), None)
    await boundary.help_command(_trusted_update(message=help_message), None)

    assert launch.replies[0]["text"].startswith("📁 <b>Projects</b> · 1\n")
    assert sessions.replies[0]["text"] == "🗂️ <b>Sessions</b> · 0\n\nNothing is running."
    assert not sessions.replies[0]["reply_markup"].inline_keyboard
    assert len(launch.carriers) == 1
    assert help_message.replies[0]["text"].startswith("<b>Remote agents</b>")
    assert "Stop and close" in help_message.replies[0]["text"]
    help_rows = help_message.replies[0]["reply_markup"].inline_keyboard
    assert not help_rows


@pytest.mark.asyncio
async def test_inspection_sends_the_existing_oversized_output_as_a_utf8_attachment() -> None:
    session = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))

    async def capture(_session_id):
        return "x" * 5000

    launcher = _Launcher()
    launcher.records = [session]
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher, capture=capture))
    await boundary.start(_trusted_update(message=_Message()), None)
    detail = await boundary.sessions._detail_reply(str(session.session_id), 1)
    boundary.callbacks.bind_pending(11, 1)
    inspect = next(
        button.callback_data
        for row in detail.keyboard
        for button in row
        if unpadded(button.text).endswith("Inspect")
    )
    callback = _Callback(inspect)

    await boundary.callback(_trusted_update(callback=callback), None)

    heading, said = callback.edits[0]["text"].split("\n")
    assert heading.startswith("📄 <b>Inspect</b> · #1 ")
    assert said == "Output is attached as UTF-8 text."
    # Marked unforwardable: a pane's transcript is exactly the thing that should not be one
    # tap from leaving this private chat.
    assert callback.documents == [
        {"document": b"x" * 5000, "filename": "session-output.txt", "protect_content": True}
    ]


@pytest.mark.asyncio
async def test_inspecting_a_pane_that_died_since_the_view_was_drawn_answers_the_press() -> None:
    """A session killed between drawing and pressing must not raise into the handler.

    This is the OOM-kill case: the record still says RUNNING because reconciliation has
    not run yet, so Inspect is on screen for a pane that no longer exists.
    """
    session = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))

    async def capture(session_id):
        raise TerminalTargetMissing(f"managed target is gone: ra-{session_id}")

    launcher = _Launcher()
    launcher.records = [session]
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher, capture=capture))
    await boundary.start(_trusted_update(message=_Message()), None)
    detail = await boundary.sessions._detail_reply(str(session.session_id), 1)
    boundary.callbacks.bind_pending(11, 1)
    inspect = next(
        button.callback_data
        for row in detail.keyboard
        for button in row
        if unpadded(button.text).endswith("Inspect")
    )
    callback = _Callback(inspect)

    await boundary.callback(_trusted_update(callback=callback), None)

    assert callback.edits[0]["text"] == "Inspection is unavailable on this machine."
    assert callback.documents == []


@pytest.mark.asyncio
async def test_owner_metadata_is_private_and_matches_reviewed_values() -> None:
    bot = _MetadataBot()

    await _sync_owner_metadata(bot, 11)
    report = await audit_bot_metadata(bot, 11)

    assert bot.default_commands_deleted is True
    assert report == {
        "default_commands": [],
        "owner_commands": [command.command for command in _OWNER_COMMANDS],
        "owner_menu": "commands",
        "description_matches": True,
        "short_description_matches": True,
        "healthy": True,
    }
    assert bot.description == _BOT_DESCRIPTION
    assert bot.short_description == _BOT_SHORT_DESCRIPTION


@pytest.mark.asyncio
async def test_private_bot_boundary_pages_through_the_entire_project_catalogue() -> None:
    catalogue = tuple(
        CatalogProject(f"{number:024d}", f"Project {number}", "tests", "Registered")
        for number in range(25)
    )
    boundary = build_private_bot(
        7, 11, backend=backend_for(catalogue=catalogue), project_page_size=10
    )
    message = _Message()
    await boundary.start(_trusted_update(message=message), None)
    # Legacy boards retain their issued, message-bound navigation tokens.
    launch = boundary.callbacks.create("launch.open", "projects", 7, 11, message_id=1)
    first = _Callback(launch)
    await boundary.callback(_trusted_update(callback=first), None)

    first_page = first.edits[0]["reply_markup"].inline_keyboard
    assert first.edits[0]["text"].startswith("📁 <b>Projects</b> · 25 · page 1/3\n")
    assert [unmarked(unpadded(button.text)) for row in first_page[:5] for button in row] == [
        f"Project {number}" for number in range(10)
    ]
    second = _Callback(
        next(
            button.callback_data
            for row in first_page
            for button in row
            if unpadded(button.text) == "Next ›"
        )
    )
    await boundary.callback(_trusted_update(callback=second), None)

    second_page = second.edits[0]["reply_markup"].inline_keyboard
    assert [unmarked(unpadded(button.text)) for row in second_page[:5] for button in row] == [
        f"Project {number}" for number in range(10, 20)
    ]
    third = _Callback(
        next(
            button.callback_data
            for row in second_page
            for button in row
            if unpadded(button.text) == "Next ›"
        )
    )
    await boundary.callback(_trusted_update(callback=third), None)

    third_page = third.edits[0]["reply_markup"].inline_keyboard
    assert [unmarked(unpadded(button.text)) for row in third_page[:3] for button in row] == [
        f"Project {number}" for number in range(20, 25)
    ]


class _SilentTerminal:
    """The serve wiring reconciles before polling; this test cares only about the poll."""

    async def managed_observations(self) -> tuple[object, ...]:
        return ()


class _SilentReconciler:
    async def reconcile(self, observations: tuple[object, ...]) -> tuple[object, ...]:
        return ()


def test_serve_command_loads_config_and_runs_the_injected_private_bot(
    tmp_path, monkeypatch
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    received: list[TelegramSecrets] = []

    async def serve(secrets: TelegramSecrets, _boundary: PrivateBotBoundary) -> None:
        received.append(secrets)

    monkeypatch.setattr(
        "remote_agents.bootstrap._resolve_serve_secrets",
        lambda _paths: TelegramSecrets("token", 7, 11),
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home",
        lambda _home: _Paths(tmp_path / "sessions.sqlite3"),
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap._private_boundary",
        lambda _config, _connection, _paths, _secrets, *, runner, **_stores: ServiceComposition(
            channels_over(build_private_bot(7, 11), runner, secrets=_secrets),
            _SilentTerminal(),
            _SilentReconciler(),
        ),
    )

    assert main(["serve", "--config", str(config)], serve_runner=serve) == 0
    assert received == [TelegramSecrets("token", 7, 11)]


def test_serve_ranks_the_catalogue_before_the_first_screen_can_be_drawn(
    tmp_path, monkeypatch
) -> None:
    """The catalogue is ranked at startup, not on the first Refresh the owner happens to press.

    The composition hands the catalogue over in registry order and the ranking is applied on
    refresh, so this is the difference between "Launch opens with your most-used project first"
    and "…after you press Refresh". It shipped as the latter: every ranking test called
    `refresh_catalogue()` itself, so none of them could see that nothing else did.

    Asserted against the boundary the serve runner is *handed*, which is the last point before
    Telegram gets it.
    """
    config = tmp_path / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    older = CatalogProject("a" * 24, "older", "tests", "Registered")
    newer = CatalogProject("b" * 24, "newer", "tests", "Registered")

    class _UsageLauncher(SessionUseCaseDouble):
        async def project_usage(self):
            return [
                ProjectUsage(
                    ProjectId(older.opaque_id), 40, datetime.now(UTC) - timedelta(days=400)
                ),
                ProjectUsage(ProjectId(newer.opaque_id), 2, datetime.now(UTC) - timedelta(days=1)),
            ]

        async def list_sessions(self):
            return []

        async def refresh_readiness(self) -> None:
            return None

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(older, newer),
            refresh_catalogue=lambda: (older, newer),
            sessions=_UsageLauncher(),
        ),
    )
    served: list[tuple[str, ...]] = []

    async def serve(_secrets: TelegramSecrets, handed: PrivateBotBoundary) -> None:
        served.append(tuple(project.name for project in handed.catalogue))

    monkeypatch.setattr(
        "remote_agents.bootstrap._resolve_serve_secrets",
        lambda _paths: TelegramSecrets("token", 7, 11),
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home",
        lambda _home: _Paths(tmp_path / "sessions.sqlite3"),
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap._private_boundary",
        lambda _config, _connection, _paths, _secrets, *, runner, **_stores: ServiceComposition(
            channels_over(boundary, runner, secrets=_secrets),
            _SilentTerminal(),
            _SilentReconciler(),
        ),
    )
    assert boundary.catalogue == (older, newer), "registry order before serve runs"

    assert main(["serve", "--config", str(config)], serve_runner=serve) == 0

    assert served == [("newer", "older")], "ranked before the runner ever saw it"


def test_telegram_ui_audit_reads_only_the_private_environment_file(
    tmp_path, monkeypatch, capsys
) -> None:
    environment = tmp_path / "telegram.env"
    environment.write_text(
        "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=token\n"
        "REMOTE_AGENTS_OWNER_USER_ID=7\n"
        "REMOTE_AGENTS_OWNER_CHAT_ID=11\n",
        encoding="utf-8",
    )
    environment.chmod(0o600)
    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home", lambda _home: _AuditPaths(environment)
    )

    async def audit(secrets):
        assert secrets == TelegramSecrets("token", 7, 11)
        return {"healthy": True, "default_commands": []}

    monkeypatch.setattr("remote_agents.bootstrap.audit_owner_metadata", audit)

    assert main(["telegram-ui-audit", "--json"]) == 0
    assert __import__("json").loads(capsys.readouterr().out) == {
        "default_commands": [],
        "healthy": True,
    }


class _Paths:
    def __init__(self, database_path) -> None:
        self.database_path = database_path
        self.activity_directory = database_path.parent / "activity"

    def ensure_directories(self, **_kwargs) -> None:
        self.activity_directory.mkdir(mode=0o700, exist_ok=True)

    def require_private_environment(self):
        return None

    def open_database(self, *_args, **_kwargs):
        return _Connection()


@pytest.fixture(autouse=True)
def _no_agent_program_for_doctor(monkeypatch) -> None:
    """`doctor` reads each Remote Control from the agent's real program; none runs here."""
    monkeypatch.setattr("remote_agents.bootstrap._remote_control_lines", lambda _paths: {})
    monkeypatch.setattr("remote_agents.bootstrap._typed_again", tuple)
    monkeypatch.setattr("remote_agents.bootstrap._heard_from_daemon", dict)


class _DoctorPaths:
    """Stands in for `ProductionPaths` in every `doctor` test.

    It carries a real 0600 credential file because `doctor` parses one. Task 2.0 retired
    `EnvironmentFile=` so that exactly one parser reads that file, and added
    `_credential_file_state` to report whether the in-process parser still resolves it -- the
    check that made the retirement safe to do at all. That check calls
    `require_private_environment`, which this stub did not have, so `doctor` raised
    `AttributeError` for every test routed through here between 71b52f8 and this commit.

    A stub that answered `None` would have been worse than the crash: `doctor` would report a
    resolving credential file on a host where nothing had been parsed, which is precisely the
    false green the new check exists to prevent. So the file is real, and the parser really
    reads it.
    """

    def __init__(self, config_path) -> None:
        self.config_path = config_path
        self.home = config_path.parent
        self.environment_path = config_path.parent / "telegram.env"
        self.account_keys_path = config_path.parent / "account-keys.json"
        self.telemetry_port_path = config_path.parent / "telemetry.port"
        self.environment_path.write_text(
            "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=test-token\n"
            "REMOTE_AGENTS_OWNER_USER_ID=7\n"
            "REMOTE_AGENTS_OWNER_CHAT_ID=11\n",
            encoding="utf-8",
        )
        self.environment_path.chmod(0o600)

    def require_private_environment(self):
        return self.environment_path


class _AuditPaths:
    def __init__(self, environment_path) -> None:
        self.environment_path = environment_path

    def require_private_environment(self):
        return self.environment_path


def _compatibility(profile_id: str):
    from remote_agents.domain.profiles import ProfileCompatibility

    return ProfileCompatibility(ProfileId(profile_id), True, "1.2.3", "AVAILABLE", None)


class _Connection:
    def close(self) -> None:
        return None


class _Launcher(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.commands = []
        self.records = []
        self.launch_result = None
        #: What the launch reports having *done*, beside the record it produced. Separate
        #: from `launch_result` so the six tests that set only a record keep working: a
        #: record is what the surface renders, and this is what it says about the launch.
        self.launch_remote_control = False
        self.stopped: list[str] = []
        self.leave_running = False
        #: Which cause `leave_running` models. Two of them, and they are the whole of BL-008
        #: on this surface — the bot could see the session was still there and could not see
        #: which of two unrelated things had gone wrong.
        self.graceful_detail = GRACEFUL_TIMEOUT

    async def launch(self, command):
        self.commands.append(command)
        if self.launch_result is None:
            return None
        return LaunchOutcome(self.launch_result, self.launch_remote_control)

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self) -> None:
        return None

    async def graceful_stop(self, command):
        """Model a stop that ends the session, or one whose agent never exits.

        `leave_running` is the graceful-stop timeout: the service restores RUNNING and
        removes nothing, which is the outcome the bot most needs to report honestly.
        """
        self.stopped.append("graceful")
        if not self.leave_running:
            self.records = [
                record for record in self.records if record.session_id != command.session_id
            ]
            return a_clean_stop(command.session_id)
        # The failure, reported the way the real runtime reports it. It used to answer `None`,
        # which the surfaces discarded — so this double modelled the *records* faithfully and
        # the *observation* not at all, which is exactly the half BL-008 was about.
        return a_stop_that_did_not_take(self.graceful_detail, command.session_id)

    async def force_stop(self, command):
        self.stopped.append("force")
        self.records = [
            record for record in self.records if record.session_id != command.session_id
        ]
        return a_verified_force_stop(command.session_id)


class _Message:
    """One chat message, with the id the boundary binds its keyboard to.

    `reply_text` answers with a message rather than None because the boundary now uses what
    Telegram returns: a keyboard is minted before it is sent, so the send is what tells the
    store which message carries it. The doubles share one id, which is the shape this chat
    actually has — one live view.
    """

    def __init__(self, text: str | None = None, message_id: int = 1) -> None:
        self.carriers: list[dict[str, object]] = []
        self.replies: list[dict[str, object]] = []
        self.documents: list[dict[str, object]] = []
        self.deletions: list[int] = []
        self.text = text
        self.message_id = message_id
        self.bot = _MessageBot(self)

    def get_bot(self) -> _MessageBot:
        return self.bot


class _MessageBot:
    """The same surface, for an update that arrived as a message rather than a press.

    Both a send and an edit land in the owning double's `replies`, because from a test's
    point of view they are the same event — this screen was drawn in answer to this update.
    Which of the two Telegram performed depends only on whether an anchor already existed.
    """

    def __init__(self, owner: _Message) -> None:
        self._owner = owner

    async def send_message(self, **kwargs: object) -> _Message:
        kwargs.pop("chat_id", None)
        from telegram import ReplyKeyboardMarkup

        if isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup):
            self._owner.carriers.append(kwargs)
            return _Message(message_id=1000)
        self._owner.replies.append(kwargs)
        # The doubles share one message id: this chat has one live view, so a send answers
        # with the same id every later edit will address.
        return _Message(message_id=self._owner.message_id)

    async def edit_message_text(self, **kwargs: object) -> None:
        kwargs.pop("chat_id", None)
        kwargs.pop("message_id", None)
        self._owner.replies.append(kwargs)

    async def delete_message(self, **kwargs: object) -> None:
        self._owner.deletions.append(int(kwargs["message_id"]))


class _Bot:
    """The chat-addressed surface the live view speaks through.

    Records into the lists the press it belongs to already exposes, so a test still reads
    `callback.edits` however the render reached Telegram. What changed underneath is the
    address: a screen is drawn into a message id in a chat rather than into whatever
    message the update arrived on.
    """

    def __init__(self, owner: _Callback, *, first_id: int = 500) -> None:
        self._owner = owner
        self._next_id = first_id

    async def edit_message_text(self, **kwargs: object) -> None:
        if self._owner.edit_error is not None:
            raise self._owner.edit_error
        self._owner.edits.append(kwargs)

    async def send_message(self, **kwargs: object) -> _Message:
        message = _Message(message_id=self._next_id)
        self._next_id += 1
        self._owner.sends.append(kwargs)
        return message

    async def delete_message(self, **kwargs: object) -> None:
        self._owner.deletions.append(kwargs)

    async def send_document(self, **kwargs: object) -> _Message:
        document = kwargs["document"]
        self._owner.documents.append(
            {
                "document": document.read(),
                "filename": kwargs["filename"],
                "protect_content": kwargs.get("protect_content", False),
            }
        )
        return _Message(message_id=self._owner.message.message_id + 1)


class _Callback:
    def __init__(self, data: str, *, edit_error: Exception | None = None) -> None:
        self.data = data
        self.edit_error = edit_error
        self.answers: list[str | None] = []
        self.alerts: list[bool] = []
        self.edits: list[dict[str, object]] = []
        self.sends: list[dict[str, object]] = []
        self.deletions: list[dict[str, object]] = []
        self.documents: list[dict[str, object]] = []
        self.message = _Message()
        self.bot = _Bot(self)

    def get_bot(self) -> _Bot:
        return self.bot

    async def answer(self, text: str | None = None, *, show_alert: bool = False) -> None:
        self.answers.append(text)
        self.alerts.append(show_alert)


class _MetadataBot:
    def __init__(self) -> None:
        self.default_commands_deleted = False
        self.owner_commands = []
        self.owner_menu = None
        self.description = ""
        self.short_description = ""

    async def delete_my_commands(self) -> None:
        self.default_commands_deleted = True

    async def set_my_commands(self, commands, *, scope) -> None:
        self.owner_commands = list(commands)
        self.owner_scope = scope

    async def set_chat_menu_button(self, *, chat_id, menu_button) -> None:
        self.owner_menu = (chat_id, menu_button)

    async def set_my_description(self, description) -> None:
        self.description = description

    async def set_my_short_description(self, short_description) -> None:
        self.short_description = short_description

    async def get_my_commands(self, *, scope=None):
        return self.owner_commands if scope is not None else []

    async def get_chat_menu_button(self, *, chat_id):
        assert chat_id == self.owner_menu[0]
        return self.owner_menu[1]

    async def get_my_description(self):
        return SimpleNamespace(description=self.description)

    async def get_my_short_description(self):
        return SimpleNamespace(short_description=self.short_description)


def _catalogue(count: int) -> tuple[CatalogProject, ...]:
    return tuple(
        CatalogProject(f"{index:024d}", f"project-{index}", "tests", "Registered")
        for index in range(count)
    )


def test_the_list_of_projects_is_paged() -> None:
    """One button per project for the whole catalogue once stopped rendering: Telegram refuses
    a keyboard past 100 buttons."""
    boundary = build_private_bot(7, 11, backend=backend_for(catalogue=_catalogue(94)))

    listed = boundary.launch_resume._projects_reply(boundary.catalogue, view_id="all")

    assert listed.text.startswith("📁 <b>Projects</b> · 94 · page 1/10\n")
    # No Back: the picker is reachable in one press from every screen, so it has no single
    # parent for Back to name, and the bar is the way out.
    assert [[unpadded(button.text) for button in row] for row in listed.keyboard[-2:]] == [
        ["Next ›"],
        ["🔎 Search"],
    ]


def test_a_search_nobody_kept_is_refused_and_the_whole_list_is_not() -> None:
    """A restart empties the stored views while the buttons that page them survive it."""
    boundary = build_private_bot(7, 11, backend=backend_for(catalogue=_catalogue(30)))

    assert boundary.launch_resume._project_page_reply("search|2").text.startswith(
        f"{STALE}\n\n📁 <b>Projects</b> · 30"
    )
    assert boundary.launch_resume._project_page_reply("all|2").text.startswith(
        "📁 <b>Projects</b> · 30 · page 2/3\n"
    )


def _stop_boundary(*records: SessionRecord) -> tuple[PrivateBotBoundary, _Launcher]:
    """A boundary holding `records`, ready to render and be pressed."""
    launcher = _Launcher()
    launcher.records = list(records)
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
    )
    return boundary, launcher


@pytest.mark.asyncio
async def test_session_detail_offers_a_way_back_and_keeps_the_stops_on_their_own_row() -> None:
    """Shape is the only separator Telegram gives, so the stops must not look like reads."""
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, _ = _stop_boundary(running)

    detail = await boundary.sessions._detail_reply(str(running.session_id))

    # `unmarked` takes the bot's own marks off (`📄 Inspect` → `Inspect`); the shape is what is
    # asserted: reads paired on their row, stops on their own, then the way back, then the bar.
    rows = [[unmarked(unpadded(button.text)) for button in row] for row in detail.keyboard]
    assert "Inspect" in rows[0]
    assert rows[-2] == ["Stop and close", "More"]
    assert rows[-1] == ["Sessions"]


@pytest.mark.asyncio
async def test_no_screen_offers_refresh_now_that_every_route_re_reads() -> None:
    """The button is gone from both screens that carried it, and from nowhere else.

    It was offered on exactly two — Home and the sessions list — because those are the two
    whose answer moves without the owner touching anything. Both re-derive that answer on
    every entry, so what it bought was a tap.
    """
    boundary, _ = _stop_boundary(_record(SessionState.RUNNING, "active", ProjectId("a" * 24)))

    sessions = await boundary.sessions._sessions_reply()
    projects = boundary.launch_resume._projects_reply(boundary.catalogue, view_id="all")

    sessions_labels = {unpadded(button.text) for row in sessions.keyboard for button in row}
    project_labels = {unpadded(button.text) for row in projects.keyboard for button in row}
    assert not any("Refresh" in label for label in sessions_labels)
    assert not any("Refresh" in label for label in project_labels)


@pytest.mark.asyncio
async def test_a_refresh_token_drawn_before_the_button_was_removed_still_answers() -> None:
    """Tokens outlive the deploy that stopped drawing them, so `nav.refresh` stays handled.

    A button is valid for the message it was drawn on rather than for a clock, so a Home
    screen rendered before this change still carries a live Refresh. Dropping the case would
    turn it into the dead button the callback store exists to prevent.
    """
    boundary, _ = _stop_boundary(_record(SessionState.RUNNING, "active", ProjectId("a" * 24)))

    reply = await boundary._reply_for("nav.refresh", "home")

    assert "Sessions" in str(reply["text"])
    assert "🟢 <b>Active</b> · 1" in str(reply["text"])


@pytest.mark.asyncio
async def test_back_from_a_session_detail_returns_to_the_page_it_was_opened_from() -> None:
    """The one thing Refresh did that no other route did, now carried by Back.

    `sessions.open` renders the first page by design — it is what Home's Sessions button and
    `/sessions` mean. Back out of a detail is the one case with a known page to return to.
    """
    records = [
        _record(SessionState.RUNNING, f"active-{index}", ProjectId("a" * 24)) for index in range(9)
    ]
    boundary, _ = _stop_boundary(*records)
    boundary.session_page_size = 4

    listing = await boundary.sessions._sessions_reply(3)
    assert "<b>Sessions</b> · 9 · page 3/3\n" in listing.text
    row = next(
        button
        for button_row in listing.keyboard
        for button in button_row
        if unpadded(button.text) not in {"‹ Prev", "Next ›"}
    )
    boundary.callbacks.bind_pending(11, 1)
    opened = boundary.callbacks.resolve(row.callback_data, owner_id=7, chat_id=11, message_id=1)
    assert opened is not None
    detail = await boundary.sessions._detail_reply(opened.entity_id)

    back = next(
        button
        for row_ in detail.keyboard
        for button in row_
        if unpadded(button.text) == "‹ Sessions"
    )
    boundary.callbacks.bind_pending(11, 1)
    state = boundary.callbacks.resolve(back.callback_data, owner_id=7, chat_id=11, message_id=1)

    assert state is not None
    assert state.action == "sessions.page"
    assert state.entity_id == "3"
    returned = await boundary.sessions._sessions_reply(int(state.entity_id))
    assert "<b>Sessions</b> · 9 · page 3/3\n" in returned.text


@pytest.mark.asyncio
async def test_the_sessions_list_pages_instead_of_growing_past_the_message() -> None:
    records = [
        _record(SessionState.RUNNING, f"active-{index}", ProjectId("a" * 24)) for index in range(9)
    ]
    boundary, _ = _stop_boundary(*records)
    boundary.session_page_size = 4

    first = await boundary.sessions._sessions_reply()
    last = await boundary.sessions._sessions_reply(3)
    beyond = await boundary.sessions._sessions_reply(99)

    assert first.text.startswith("🗂️ <b>Sessions</b> · 9 · page 1/3\n")
    assert [unpadded(button.text) for button in first.keyboard[-1]] == ["Next ›"]
    # Four pickers two to a row, then Previous/Next, then the bar.
    assert len(first.keyboard) == 2 + 1
    assert last.text.startswith("🗂️ <b>Sessions</b> · 9 · page 3/3\n")
    assert [unpadded(button.text) for button in last.keyboard[-1]] == ["‹ Prev"]
    # A page number past the end clamps rather than rendering an empty list.
    assert beyond.text == last.text


@pytest.mark.asyncio
async def test_force_confirmation_names_the_session_and_buffers_the_kill_from_the_bar() -> None:
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, _ = _stop_boundary(running)
    token = boundary.stops.offer(
        running.session_id, running.profile_id, running.state, None, "force", 7, 11
    )
    boundary.callbacks.bind_pending(11, 1)

    reply = await boundary.sessions._stop_reply("force", token, 1)

    rows = [
        [unpadded(button.text) for button in row] for row in reply["reply_markup"].inline_keyboard
    ]
    # The name the bot shows carries the catalogue's project name, not the opaque slug.
    assert "#1 Demo" in reply["text"]
    assert "cannot be undone" in reply["text"]
    # Force stop first, the way back beneath it: last-but-one is the worst place for an
    # irreversible button rather than a safe one.
    assert rows == [["⛔ Force stop"], ["‹ #1 Demo"]]


@pytest.mark.asyncio
async def test_a_completed_stop_names_the_session_over_the_list() -> None:
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, launcher = _stop_boundary(running)
    token = boundary.stops.offer(
        running.session_id, running.profile_id, running.state, None, "graceful", 7, 11
    )
    boundary.callbacks.bind_pending(11, 1)

    reply = await boundary.sessions._stop_reply("graceful", token, 1)

    assert launcher.stopped == ["graceful"]
    assert reply["text"].startswith("✅ <b>Stopped</b> · #1 Demo\n\n")


@pytest.mark.asyncio
async def test_a_graceful_stop_that_times_out_reports_the_session_as_still_running() -> None:
    """The one outcome the owner has to act on, and the one "completed" used to hide."""
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, launcher = _stop_boundary(running)
    launcher.leave_running = True
    token = boundary.stops.offer(
        running.session_id, running.profile_id, running.state, None, "graceful", 7, 11
    )
    boundary.callbacks.bind_pending(11, 1)

    reply = await boundary.sessions._stop_reply("graceful", token, 1)

    assert reply["text"].startswith("⚠️ <b>Not stopped</b> · #1 Demo\n")
    assert "did not exit in time" in reply["text"]
    # The outcome now leads the session list rather than a screen of its own. The session is
    # still listed precisely because the stop did not take, so the row the owner needs to act
    # on is already under the notice — which is what the "Open session" button was for, and
    # why this keyboard no longer carries it or the Back that led out of that dead end.
    assert "<b>Sessions</b> · 1\n\n🟢 <b>Active</b> · 1" in reply["text"]
    labels = [
        unpadded(button.text) for row in reply["reply_markup"].inline_keyboard for button in row
    ]
    assert len(labels) == 1
    assert not any("‹" in label for label in labels)
    assert not any("Open" in label for label in labels)
    assert labels[0].endswith(" Demo"), "the session that would not stop is on the list"


def test_only_the_actions_that_make_the_owner_wait_get_a_pending_notice() -> None:
    boundary = build_private_bot(7, 11)

    assert boundary._pending_notice("graceful") is not None
    # Selecting the agent is the launch now, so the wait it causes is announced there.
    assert boundary._pending_notice("launch.profile") is not None
    # Opening a project asks every agent for its sessions, by today's button or an older one.
    for opens in ("projects.show", "projects.older", "projects.newer", "launch.project"):
        assert boundary._pending_notice(opens) is not None, opens
    assert boundary._pending_notice("projects.open") is None
    assert boundary._pending_notice("launch.confirm") is None, "the review step is gone"
    assert boundary._pending_notice("session.detail") is None
    # A first press on force only opens the confirmation, so nothing is running yet — and
    # that is now readable from the action alone, with no confirmation state to consult.
    assert boundary._pending_notice("force") is None
    assert boundary._pending_notice(CONFIRMED_FORCE) is not None
    # **Both answers to the folder-trust question wait, and both say so.** Decline has said so
    # since it was written; trust had no entry at all until 2026-09-10, which was an asymmetry
    # rather than a decision -- it sends the agent's own keys and then sleeps
    # `_TRUST_ANSWER_WAIT_SECONDS` before re-reading the pane, and its token is claimed before
    # the terminal call, so a failure that escaped spent the one-shot and left the owner a
    # cleared spinner with no words. Added by the same change; untested until the close-out
    # evaluator pointed out that the diff's one owner-visible addition pinned nothing.
    assert boundary._pending_notice("session.decline") is not None
    assert boundary._pending_notice("session.trust") is not None


@pytest.mark.asyncio
async def test_a_slow_action_shows_a_keyboardless_pending_screen_before_its_result() -> None:
    """Telegram clears the spinner the moment the query is answered, which must be at once."""
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, _ = _stop_boundary(running)
    token = boundary.stops.offer(
        running.session_id, running.profile_id, running.state, None, "graceful", 7, 11
    )
    callback = _Callback(token)
    boundary.callbacks.bind_pending(11, callback.message.message_id)

    await boundary.callback(_trusted_update(callback=callback), None)

    assert callback.answers == ["Stopping — waiting for the agent to exit…"]
    assert len(callback.edits) == 2
    assert callback.edits[0]["text"] == "⏳ <b>Stopping #1</b> · waiting for the agent to exit"
    # No keyboard while it runs: the button that started this cannot be pressed again.
    assert callback.edits[0]["reply_markup"].inline_keyboard == ()
    assert callback.edits[1]["text"].startswith("✅ <b>Stopped</b>")


@pytest.mark.asyncio
async def test_a_press_this_screen_cannot_account_for_is_a_race_not_an_error() -> None:
    """With no recorded menu, an unknown press gets a toast and a newly sent Sessions root."""
    boundary, _ = _stop_boundary()
    callback = _Callback("c1_never_issued")

    await boundary.callback(_trusted_update(callback=callback), None)

    assert callback.answers == ["That button was out of date."]
    assert callback.alerts == [False]
    assert not callback.edits
    assert len(callback.sends) == 1
    assert "Sessions" in callback.sends[0]["text"]
    assert boundary.view.anchor() != callback.message.message_id


def _trusted_update(*, message: _Message | None = None, callback: _Callback | None = None):
    carrier = callback if callback is not None else message
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=7),
        effective_chat=SimpleNamespace(id=11, type="private"),
        effective_message=message,
        callback_query=callback,
        get_bot=lambda: carrier.get_bot(),
    )


def _record(state: SessionState, label: str, project_id: ProjectId) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        project_id,
        ProfileId("codex"),
        SessionDisplayIdentity("demo", "codex", "regular", 1, label),
        state,
        datetime.now(UTC),
    )


# BL-008 on this surface — which of the two causes, not just that the session is still there --


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail,names,denies",
    [
        (UNKNOWN_SESSION, "The stop was never sent.", "did not exit in time"),
        (GRACEFUL_TIMEOUT, "The agent did not exit in time.", "never sent"),
    ],
)
async def test_the_bot_names_which_cause_left_the_session_running(
    detail: str, names: str, denies: str
) -> None:
    """The bot used to infer the cause from the session still being listed, and got it wrong.

    Finding the session still there says a stop did not take effect; it cannot say why,
    because both causes leave identical evidence. So "It did not exit in time" was asserted
    for `unknown_session` too — where no exit sequence was ever sent — and an owner who
    believed it would sit waiting for an agent nobody had asked to stop.

    `denies` is the half that makes this a real pair: each case asserts the *other* cause's
    wording is absent, so wording that converges back into one sentence fails here rather than
    passing both cases on the same string.
    """
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, launcher = _stop_boundary(running)
    launcher.leave_running = True
    launcher.graceful_detail = detail
    token = boundary.stops.offer(
        running.session_id, running.profile_id, running.state, None, "graceful", 7, 11
    )
    boundary.callbacks.bind_pending(11, 1)

    reply = await boundary.sessions._stop_reply("graceful", token, 1)

    assert names in reply["text"], reply["text"]
    assert denies not in reply["text"], reply["text"]


# The render pipeline itself -- the gap that hid two dead-button defects ------------------


def _press(callback: _Callback) -> _Callback:
    """The next press, on the same message the last render edited."""
    return callback


@pytest.mark.asyncio
async def test_a_stop_button_survives_the_render_that_drew_it() -> None:
    """Drive a *mutating* action through `callback()`, which no stop test used to do.

    Every other stop test calls `_detail_reply`/`_stop_reply` directly, so none of them ran
    the edit-prune-bind pipeline — and a review found that stop tokens were minted already
    bound to the message being redrawn, so the prune step destroyed them in the very pass
    that drew them. Every stop button in the live bot was dead, and the whole suite was green.
    This presses one, the way a phone does.
    """
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, launcher = _stop_boundary(running)
    await boundary.start(_trusted_update(message=_Message()), None)
    sessions = _Callback(
        boundary.callbacks.create("sessions.open", "sessions", 7, 11, message_id=1)
    )
    boundary.callbacks.bind_pending(11, sessions.message.message_id)

    await boundary.callback(_trusted_update(callback=sessions), None)
    row = _Callback(_edited_button(sessions, 0))
    await boundary.callback(_trusted_update(callback=row), None)
    graceful = _Callback(_edited_button(row, -1, text="Stop and close"))
    await boundary.callback(_trusted_update(callback=graceful), None)

    assert graceful.answers == ["Stopping — waiting for the agent to exit…"], (
        "the stop button did not resolve, so the press did nothing"
    )
    assert launcher.stopped == ["graceful"], "the stop never reached the application"


@pytest.mark.asyncio
async def test_the_force_confirmation_button_survives_the_render_that_drew_it() -> None:
    """The second press must reach the kill; the confirmation screen is a re-render."""
    running = _record(SessionState.RUNNING, "active", ProjectId("a" * 24))
    boundary, launcher = _stop_boundary(running)
    await boundary.start(_trusted_update(message=_Message()), None)
    sessions = _Callback(
        boundary.callbacks.create("sessions.open", "sessions", 7, 11, message_id=1)
    )
    boundary.callbacks.bind_pending(11, sessions.message.message_id)

    await boundary.callback(_trusted_update(callback=sessions), None)
    row = _Callback(_edited_button(sessions, 0))
    await boundary.callback(_trusted_update(callback=row), None)
    more = _Callback(_edited_button(row, -1, text="More"))
    await boundary.callback(_trusted_update(callback=more), None)
    force = _Callback(_edited_button(more, -1, text="Force stop"))
    await boundary.callback(_trusted_update(callback=force), None)

    assert "Force stop" in str(force.edits[0]["text"]) and "cannot be undone" in str(
        force.edits[0]["text"]
    )
    confirmed = _Callback(_edited_button(force, 0, text="Force stop"))
    await boundary.callback(_trusted_update(callback=confirmed), None)

    assert confirmed.answers == ["Force stopping — killing the agent…"]
    assert launcher.stopped == ["force"], "the confirmed force never reached the application"


def _named(record) -> str:
    """How a notification names a session: its number and its project."""
    return f"#{record.display.sequence} {record.display.project_slug}"


def _numbered(record, sequence: int):
    return replace(record, display=replace(record.display, sequence=sequence))


def _button(reply: dict[str, object], text: str) -> str:
    # Marker-stripped: a bar button carries "• " exactly when the owner is inside that flow,
    # which after /start lands on the sessions list is the common case rather than the rare one.
    # Mark-tolerant too: an action button carries the bot's own mark (`📄 Inspect`).
    buttons = [button for row in reply["reply_markup"].inline_keyboard for button in row]
    for button in buttons:
        if unpadded(button.text).removeprefix("• ") == text:
            return button.callback_data
    return next(
        button.callback_data for button in buttons if unpadded(button.text).endswith(f" {text}")
    )


def _edited_button(callback: _Callback, index: int, *, text: str | None = None) -> str:
    keyboard = callback.edits[-1]["reply_markup"].inline_keyboard
    if text is not None:
        return next(
            button.callback_data
            for row in keyboard
            for button in row
            if unmarked(unpadded(button.text)) == text
        )
    return keyboard[index][0].callback_data


@pytest.mark.asyncio
async def test_a_button_drawn_before_a_restart_still_works_after_one(tmp_path) -> None:
    """The reported defect, end to end: a new composition over the same database.

    The first connection is **closed** before the second is opened, which is what
    `bootstrap.main()` actually does across a restart — sharing one handle would prove only
    that two objects can read one open file, and would survive a store that never persisted
    anything at all.
    """
    database = tmp_path / "sessions.sqlite3"
    connection = open_ui_database(ui_database_path(database))
    before = build_private_bot(7, 11, callbacks=SQLiteCallbackStateStore(connection))
    message = _Message()
    await before.limits_command(_trusted_update(message=message), None)
    sessions = _button(message.replies[0], "Refresh")
    connection.close()

    after = build_private_bot(
        7, 11, callbacks=SQLiteCallbackStateStore(open_ui_database(ui_database_path(database)))
    )
    callback = _Callback(sessions)
    await after.callback(_trusted_update(callback=callback), None)

    assert callback.answers == [None], "the restarted service refused a button it had drawn"
    assert "Limits" in str(callback.edits[0]["text"])


class _NotifyBot:
    """The chat-addressed surface an *unsolicited* message goes out through.

    Separate from `_Bot` because it answers a different question. Every other double in this
    file records what a press produced; this one records what the service said with nobody
    pressing anything, which is the whole of Stage 3 and the only outbound path in the bot
    that no owner action started.

    `fail_sends` models Telegram being unreachable for the first N sends, because "retried on
    the next pass" is a claim about the failure path and cannot be tested from the happy one.
    """

    def __init__(self, *, first_id: int = 900, fail_sends: int = 0) -> None:
        self.sends: list[dict[str, object]] = []
        self.markups: list[dict[str, object]] = []
        self.deletes: list[dict[str, object]] = []
        self._next_id = first_id
        self._failures = fail_sends

    async def send_message(self, **kwargs: object) -> _Message:
        if self._failures > 0:
            self._failures -= 1
            raise TelegramError("Telegram is unreachable")
        self.sends.append(kwargs)
        message = _Message(message_id=self._next_id)
        self._next_id += 1
        return message

    async def edit_message_reply_markup(self, **kwargs: object) -> None:
        self.markups.append(kwargs)

    async def delete_message(self, **kwargs: object) -> None:
        # A session owns one message, so every report after the first sends a replacement and
        # deletes the message it supersedes. A double without this raised out of the delete,
        # which the notifier now survives -- but it survives it by logging a warning and
        # leaving a message in the chat, so a test that hit it would be measuring the
        # degraded path without saying so.
        self.deletes.append(kwargs)


def _spool(
    directory,
    session_id: str,
    *,
    event: str = "Stop",
    stamp: str = "000001",
    reason: str | None = None,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    record: dict[str, object] = {
        "session_id": session_id,
        "event": event,
        "observed_at": "2026-08-11T14:05:00+00:00",
        "detail": "Ran the suite.",
    }
    # `StopFailure` and `Notification` discriminate on a field of their own, so a test that
    # wants a second *kind* has to be able to set it. Omitted rather than defaulted, because a
    # record carrying a reason the event does not use is not one the hook would ever write.
    if reason is not None:
        record["reason"] = reason
    # What Claude's hook writes for it since BL-131: the meaning its licence declares.
    from remote_agents.adapters.agents.claude.hooks import HOOK_LICENCE

    licensed = HOOK_LICENCE.events.get(event)
    kind = None if licensed is None else licensed.kind
    if kind is None and licensed is not None and reason is not None:
        kind = licensed.kinds_by_reason.get(reason)
    record["kind"] = None if kind is None else kind.value
    record["confidence"] = "reported"
    (directory / f"{session_id}-20260811T140500{stamp}Z.json").write_text(
        json.dumps(record), encoding="utf-8"
    )


def _notified(*records: SessionRecord, **bot_arguments: object):
    launcher = _Launcher()
    launcher.records = list(records)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=launcher))
    bot = _NotifyBot(**bot_arguments)
    boundary.notifier.attach(bot)
    return boundary, bot


def _running(label: str = "one") -> SessionRecord:
    return _record(SessionState.RUNNING, label, ProjectId("p" * 24))


async def test_a_spooled_activity_is_delivered_once_and_leaves_no_file(
    tmp_path,
) -> None:
    """The spool is drained by delivery, not merely read by it.

    Exactly-once here is a property of two things agreeing: the drain deletes what it returns,
    and the notifier sends what the drain returned. A pass that sent without draining would
    repeat the same message every poll for as long as the file sat there.

    Named for the *activity* rather than the message since delivery became grouped: one record
    still reaches the owner once, but a second record from the same session in the same pass
    now rides in the same message rather than a second one, which the old name asserted.
    """
    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
    )

    await _watch_activity_once(composition)

    assert len(bot.sends) == 1
    assert _named(record) in str(bot.sends[0]["text"])
    assert list(spool.glob("*.json")) == []

    await _watch_activity_once(composition)
    assert len(bot.sends) == 1, "a second pass re-delivered an activity that was already sent"


async def test_a_restart_over_a_drained_spool_sends_no_notification(tmp_path) -> None:
    """A fresh service is not a fresh spool. Nothing survives a delivery that the next
    process could mistake for undelivered work."""
    record = _running()
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))

    first, first_bot = _notified(record)
    await _watch_activity_once(
        ServiceComposition(
            channels_over(first), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
        )
    )
    assert len(first_bot.sends) == 1

    restarted, restarted_bot = _notified(record)
    await _watch_activity_once(
        ServiceComposition(
            channels_over(restarted),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert restarted_bot.sends == []


async def test_everything_one_session_says_lands_in_that_session_s_one_message(
    tmp_path,
) -> None:
    """A hook that fires on every turn is a notification storm, not a signal.

    A different kind used to earn a second message, on the reasoning that an agent which
    finishes and then needs an answer has said two different things. It has — and both of them
    belong in the message that session already owns. The owner's report is what settled it:
    what buries the useful signal is not how many *things* a session says, it is how many
    places in the chat it says them.
    """
    record = _running()
    boundary, bot = _notified(record)
    session_id = str(record.session_id)
    spool = tmp_path / "activity"
    for index in range(5):
        _spool(spool, session_id, stamp=f"00000{index}")
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
    )

    await _watch_activity_once(composition)

    assert len(bot.sends) == 1
    _spool(spool, session_id, event="StopFailure", reason="rate_limit", stamp="000009")
    await _watch_activity_once(composition)

    assert len(bot.sends) - len(bot.deletes) == 1, "the second kind opened a second message"
    assert len(bot.deletes) == 1, "the message it replaced was left in the chat"
    replacement = str(bot.sends[-1]["text"])
    assert "Finished its work" in replacement
    assert "usage limit" in replacement, "the different kind is in there"


async def test_a_notification_whose_send_fails_is_retried_on_the_next_pass(tmp_path) -> None:
    """The drain has already deleted the file by the time Telegram refuses it, so a dropped
    send is a lost notification — the only copy left is the one held in memory."""
    record = _running()
    boundary, bot = _notified(record, fail_sends=1)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
    )

    await _watch_activity_once(composition)
    assert bot.sends == [], "the double was supposed to refuse the first send"

    await _watch_activity_once(composition)

    assert len(bot.sends) == 1
    assert _named(record) in str(bot.sends[0]["text"])


@pytest.mark.parametrize(
    "state",
    [
        SessionState.ENDED,
        SessionState.STOP_REQUESTED,
        SessionState.PRESERVED,
        SessionState.FAILED,
    ],
)
async def test_a_session_the_owner_has_already_dealt_with_is_not_notified_about(
    tmp_path, state: SessionState
) -> None:
    """The inverse of what this test asserted before, and the inversion is the point.

    It used to prove that an ENDED record was *still named* by its notification, because
    `SessionEnd` was precisely the kind whose record had ENDED by delivery time and resolving
    the name through the sessions list would have dropped every one of them. That kind is
    retired, and with it the only reason to speak about a session the owner has finished with:
    a `Stop` arriving for a session they already stopped reports their own action back.

    Parametrized over the states rather than pinned to ENDED, because the defect is about the
    whole not-working half of the lifecycle and a check naming one member of it could pass
    while the other three still notified.
    """
    record = _record(state, "finished", ProjectId("q" * 24))
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert bot.sends == []


async def test_only_an_actionable_report_about_a_live_session_reaches_the_owner(
    tmp_path,
) -> None:
    """The whole of the value filter, driven through the real drain and the real notifier.

    Each half is already pinned on its own -- Claude's licence gives `SessionEnd` and the idle
    timer no meaning, so the hook writes nothing for them
    (`tests/unit/adapters/agents/test_activity_spool.py`), and `_display_for` declines a finished
    session above. Neither of those runs the two together, and the two together are what the
    owner actually experiences: one pass, four spooled records, one message.

    Worth its own test rather than left to the pair because the failure it catches is a seam.
    A mapping that dropped nothing and a liveness check that declined everything would each
    pass their own tests while this one found an empty chat or a full one.
    """
    live = _running()
    finished = _record(SessionState.ENDED, "finished", ProjectId("q" * 24))
    boundary, bot = _notified(live, finished)
    spool = tmp_path / "activity"
    _spool(spool, str(live.session_id), event="SessionEnd", stamp="000001")
    _spool(spool, str(live.session_id), event="Notification", reason="idle_prompt", stamp="000002")
    _spool(spool, str(finished.session_id), stamp="000003")
    _spool(spool, str(live.session_id), stamp="000004")

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert len(bot.sends) == 1, "only the Stop from the running session is worth sending"
    assert _named(live) in str(bot.sends[0]["text"])
    assert "Finished its work" in str(bot.sends[0]["text"])
    assert list(spool.iterdir()) == [], "a dropped record is still drained off disk"


async def test_a_session_that_stops_while_its_notification_waits_is_not_notified(
    tmp_path,
) -> None:
    """Liveness is read when the message is sent, not when the record was drained.

    The gap is real and is exactly where the owner's complaint lives: the drain deletes a
    record before returning it, a refused send leaves that activity in the retry queue, and
    the owner presses Stop while it sits there. Checking at drain time would have found a
    RUNNING session and sent the message a pass later anyway.
    """
    record = _running()
    boundary, bot = _notified(record, fail_sends=1)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
    )

    await _watch_activity_once(composition)
    assert bot.sends == [], "the double was supposed to refuse the first send"

    # The owner presses Stop while the activity is held for retry. Nothing re-drains it; the
    # only copy left is the one in the notifier's queue.
    boundary.backend.sessions.records = [replace(record, state=SessionState.STOP_REQUESTED)]

    await _watch_activity_once(composition)

    assert bot.sends == []


async def test_a_watched_pane_reaches_the_owner_as_a_notification(tmp_path) -> None:
    """The other half of the source. Stage 2 computed this and dropped it on purpose; the
    drop is what this pass exists to end, so it is pinned rather than left to a docstring.

    The observation the watcher makes changed on 2026-08-30 -- a pane digest going quiet became
    a Codex approval marker appearing -- and what this pins did not: an activity produced by the
    watcher rather than by the spool still reaches the notifier and is sent."""
    record = _running()
    boundary, bot = _notified(record)

    class _ApprovalWatcher:
        def __init__(self) -> None:
            self.passes = 0

        def mark_needs_answer_reported(self, session_ids: tuple[str, ...]) -> None:
            assert session_ids == ()

        async def poll(self):
            self.passes += 1
            return (
                AgentActivity(
                    session_id=str(record.session_id),
                    kind=ActivityKind.NEEDS_ANSWER,
                    detail=None,
                    observed_at=datetime(2026, 8, 11, 14, 5, tzinfo=UTC),
                    confidence=ActivityConfidence.INFERRED,
                ),
            )

    watcher = _ApprovalWatcher()
    await _watch_activity_once(
        ServiceComposition(channels_over(boundary), _SilentTerminal(), _SilentReconciler(), watcher)
    )

    assert watcher.passes == 1
    assert len(bot.sends) == 1
    assert "waiting for an answer" in str(bot.sends[0]["text"]).lower()


async def test_a_notification_is_not_the_live_view_and_keeps_its_own_keyboard(tmp_path) -> None:
    """Its button is bound to the message the send answered with, never to the anchor.

    The token is minted *after* the send for that reason: `bind_pending` adopts every unbound
    token in the chat, so a token minted before an awaited send can be claimed by a render
    that interleaved with it — and then the notification's one button is bound to the live
    view, where nothing draws it.
    """
    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert boundary.view.anchor() is None, "a notification took over the chat's live view"
    assert len(bot.markups) == 1
    keyboard = bot.markups[0]["reply_markup"].inline_keyboard
    assert [unpadded(button.text) for row in keyboard for button in row] == ["↗ Open #1"]
    token = keyboard[0][0].callback_data
    assert (
        boundary.callbacks.resolve(
            token, owner_id=7, chat_id=11, message_id=int(bot.markups[0]["message_id"])
        )
        is not None
    )


async def test_a_failing_drain_does_not_discard_a_watched_notification_already_computed(
    tmp_path, monkeypatch
) -> None:
    """The two sources are guarded separately because one of them commits before it returns.

    `poll()` records the approval marker as seen as it decides the marker just appeared, and
    re-arms only when the title clears again. Under one shared `try`, a drain that raised after
    a successful poll threw that observation away with its edge state already committed — so
    that approval became unreportable, permanently, and nothing counted anything as lost. The
    owner simply never hears that the agent is waiting on them.
    """
    record = _running()
    boundary, bot = _notified(record)

    class _ApprovalWatcher:
        def mark_needs_answer_reported(self, session_ids: tuple[str, ...]) -> None:
            assert session_ids == ()

        async def poll(self):
            return (
                AgentActivity(
                    session_id=str(record.session_id),
                    kind=ActivityKind.NEEDS_ANSWER,
                    detail=None,
                    observed_at=datetime(2026, 8, 11, 14, 5, tzinfo=UTC),
                    confidence=ActivityConfidence.INFERRED,
                ),
            )

    def _explode(_directory):
        raise RuntimeError("the spool could not be listed")

    monkeypatch.setattr("remote_agents.composition.service.drain_activity", _explode)

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            _ApprovalWatcher(),
            activity_directory=tmp_path / "activity",
        )
    )

    assert len(bot.sends) == 1, "the drain's failure took the watcher's observation with it"
    assert "waiting for an answer" in str(bot.sends[0]["text"]).lower()


async def test_a_pass_that_observes_nothing_still_retries_a_held_notification(tmp_path) -> None:
    """Returning early on an empty pass would strand a backlog until something else happened.

    The retry queue is drained by `deliver`, not by the sources, so a quiet host with a held
    notification must still deliver it — which is exactly the state a Telegram outage leaves.
    """
    record = _running()
    boundary, bot = _notified(record, fail_sends=1)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), activity_directory=spool
    )

    await _watch_activity_once(composition)
    assert bot.sends == []
    assert boundary.notifier.pending_count() == 1

    # Nothing new to observe: the spool is empty and there is no approval watcher.
    await _watch_activity_once(composition)

    assert len(bot.sends) == 1
    assert boundary.notifier.pending_count() == 0


def _doctor_config_text(tmp_path, limits: str) -> str:
    return (
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        f"[limits]\n{limits}"
    )


def _arrange_doctor(tmp_path, monkeypatch, config_text: str) -> None:
    """Wire `doctor` exactly as the healthy-path test does, but over a given config."""
    config = tmp_path / "config.toml"
    config.write_text(config_text, encoding="utf-8")
    paths = _DoctorPaths(config)
    monkeypatch.setattr("remote_agents.bootstrap.ProductionPaths.for_home", lambda _home: paths)
    monkeypatch.setattr(
        "remote_agents.bootstrap.database_is_ready", lambda _path, _migrations=None: True
    )
    monkeypatch.setattr("remote_agents.bootstrap._command_succeeds", lambda _argv: True)
    monkeypatch.setattr(
        "remote_agents.bootstrap._telegram_credentials_are_private", lambda _paths: True
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr(
        "remote_agents.composition.backend.load_registry",
        lambda _path: SimpleNamespace(projects=(), error=None),
    )
    monkeypatch.setattr(
        "remote_agents.composition.backend.build_catalogue", lambda *_args, **_kwargs: ()
    )
    monkeypatch.setattr(
        "remote_agents.bootstrap.probe_profiles",
        lambda *_args, **_kwargs: (_compatibility("claude"),),
    )
    monkeypatch.setattr(
        "remote_agents.composition.tui.probe_profiles",
        lambda *_args, **_kwargs: (_compatibility("claude"),),
    )


def test_doctor_stale_config_missing_key_reports_the_drift_it_was_built_to_diagnose(
    tmp_path, monkeypatch, capsys
) -> None:
    """The real incident: a deployed config that predates two keys the code now requires.

    `docs/acceptance-2026-08-11-agent-activity.md:268-281` records the service crash-looping
    through three restarts on exactly this, and `doctor` -- the command an operator runs
    *before* trusting a deploy -- died the same way, with a traceback instead of a diagnosis.
    """
    _arrange_doctor(
        tmp_path,
        monkeypatch,
        _doctor_config_text(tmp_path, "max_label_length = 40\nproject_page_size = 10\n"),
    )

    assert main(["doctor", "--json"]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is False
    assert report["config"]["readable"] is False
    # Nothing else was probed -- the registry and database paths are read *out of* the config
    # that would not load -- so nothing else is claimed. A report asserting six component
    # failures nobody looked for would send an operator chasing phantoms behind one fault.
    assert report["checked"] is False
    assert report["components"] == {}
    # Naming the keys is the whole point: the runbook fix is a line of TOML, and a report that
    # says only "config_schema_drift" sends the operator back to the runbook to find out which.
    # `activity_quiet_polls` was in this set until it was retired on 2026-08-30; a retired key
    # is never missing, which is the whole of what retiring one buys.
    assert set(report["config"]["missing"]) == {"activity_poll_seconds"}


def test_doctor_stale_config_unknown_key_reports_the_drift_rather_than_raising(
    tmp_path, monkeypatch, capsys
) -> None:
    """The other direction of the same drift: a key the code used to have and dropped.

    A rollback produces this as readily as an upgrade produces the missing-key case --
    `_require_exact_keys` refuses both -- so a check proven only on the incident that
    happened to occur would leave `doctor` crashing on the one that happens next.
    """
    _arrange_doctor(
        tmp_path,
        monkeypatch,
        _doctor_config_text(
            tmp_path,
            "max_label_length = 40\nproject_page_size = 10\n"
            "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n"
            "retired_knob = 7\n",
        ),
    )

    assert main(["doctor", "--json"]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is False
    assert report["config"]["unknown"] == ["retired_knob"]
    assert report["config"]["missing"] == []


def test_doctor_stale_config_out_of_bounds_value_reports_the_drift_rather_than_raising(
    tmp_path, monkeypatch, capsys
) -> None:
    """The third way `load_config` refuses: every key present, one value out of range.

    Structurally complete and still unloadable. This is the case a key-set comparison alone
    cannot see, which is why the drift check asks `load_config` itself rather than reasoning
    about keys and stopping there.
    """
    _arrange_doctor(
        tmp_path,
        monkeypatch,
        _doctor_config_text(
            tmp_path,
            "max_label_length = 4000\nproject_page_size = 10\n"
            "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        ),
    )

    assert main(["doctor", "--json"]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["healthy"] is False
    assert report["config"]["unknown"] == []
    assert report["config"]["missing"] == []
    # No key is wrong, so the key lists are empty and `invalid` is the only thing carrying the
    # diagnosis. A report that said nothing here would be a report that called an unloadable
    # config fine.
    assert report["config"]["invalid"]
    assert "max_label_length" in report["config"]["invalid"][0]


async def test_one_session_saying_several_things_in_a_pass_gets_one_message(tmp_path) -> None:
    """The owner's complaint, end to end: an agent that says three things is not three alerts.

    Driven through the real drain and the real notifier rather than the grouping function,
    because the two halves have to agree about what a pass *is* -- the drain returns a batch
    ordered by observation time and the notifier groups whatever is in its queue, and a version
    that grouped only within one drain's batch would pass a unit test and still send a second
    message for anything held from an earlier pass.
    """
    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    session_id = str(record.session_id)
    _spool(spool, session_id, stamp="000001")
    _spool(spool, session_id, event="StopFailure", reason="rate_limit", stamp="000002")
    # `PermissionRequest` rather than a `permission_prompt` Notification: the latter stopped
    # being mapped on 2026-09-19 (DEC-098) because it is the wordless twin of this event.
    _spool(spool, session_id, event="PermissionRequest", stamp="000003")

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert len(bot.sends) == 1, "three observations, one session, one message"
    text = str(bot.sends[0]["text"])
    assert text.count("•") == 3
    assert _named(record) in text
    assert "Finished its work" in text
    assert "usage limit" in text
    assert "Waiting for an answer" in text


async def test_two_sessions_in_one_pass_get_one_message_each(tmp_path) -> None:
    """Grouping is per session, not per pass. Collapsing across sessions would put two agents'
    news under one name, which is worse than the flood it would be fixing."""
    first = _running("one")
    second = _numbered(_record(SessionState.RUNNING, "two", ProjectId("r" * 24)), 2)
    boundary, bot = _notified(first, second)
    spool = tmp_path / "activity"
    # Two observations each, deliberately: with one apiece this test would pass unchanged under
    # the retired one-message-per-observation delivery, and so would prove nothing about
    # grouping at all.
    _spool(spool, str(first.session_id), stamp="000001")
    _spool(spool, str(second.session_id), stamp="000002")
    _spool(spool, str(first.session_id), event="StopFailure", reason="rate_limit", stamp="000003")
    # `PermissionRequest`, not a `permission_prompt` Notification: that type stopped being
    # mapped on 2026-09-19 (DEC-098). What this case needs is a second KIND for this session.
    _spool(spool, str(second.session_id), event="PermissionRequest", stamp="000004")

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert len(bot.sends) == 2, "four observations, two sessions, two messages"
    # The second line: the headline leads and can be the same kind for both sessions; the
    # identity beneath it is what names the session.
    named = {str(send["text"]).split("\n")[1] for send in bot.sends}
    assert len(named) == 2, "each message is headed by its own session"
    for send in bot.sends:
        assert str(send["text"]).count("•") == 2, "each session's own two, and no one else's"


async def test_the_same_thing_said_twice_in_one_pass_is_shown_once(tmp_path) -> None:
    """A `Stop` hook fires per turn, so a long instruction spools the same sentence repeatedly.

    The rate limit already collapses a burst *across* passes; this is the within-pass half,
    where every copy arrives in one drain and no window has elapsed between them.
    """
    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    for index in range(4):
        _spool(spool, str(record.session_id), stamp=f"00000{index}")

    await _watch_activity_once(
        ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
        )
    )

    assert len(bot.sends) == 1
    text = str(bot.sends[0]["text"])
    assert text.count("Finished its work") == 1, "four identical reports are one line"
    assert "•" not in text, "one surviving observation renders in the ungrouped shape"


async def test_a_drained_observation_is_durable_before_it_is_delivered(tmp_path) -> None:
    """The feed's table records what was observed even when Telegram refuses the send.

    Recorded before deliver, deliberately: a failed append costs the feed one row and never
    costs the phone its notification, and a refused send never un-records the observation —
    the two consumers of one observation are independent (DEC-026 stays a statement about
    the notifier's own in-memory state, not about this table).
    """
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore

    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    connection = open_database(tmp_path / "state.sqlite3")
    store = SQLiteActivityStore(connection)
    try:
        composition = ServiceComposition(
            channels_over(boundary),
            _SilentTerminal(),
            _SilentReconciler(),
            activity_directory=spool,
            activity_store=store,
        )
        await _watch_activity_once(composition)

        recent = await store.recent(limit=10)
        assert len(recent) == 1
        assert recent[0].session_id == str(record.session_id)
        assert len(bot.sends) == 1
    finally:
        connection.close()


async def test_codex_permission_request_reaches_both_feed_and_notification(tmp_path) -> None:
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore

    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id), event="PermissionRequest")
    connection = open_database(tmp_path / "codex.sqlite3")
    store = SQLiteActivityStore(connection)
    try:
        await _watch_activity_once(
            ServiceComposition(
                channels_over(boundary),
                _SilentTerminal(),
                _SilentReconciler(),
                activity_directory=spool,
                activity_store=store,
            )
        )
        (activity,) = await store.recent(limit=10)
        assert activity.kind is ActivityKind.NEEDS_ANSWER
        assert len(bot.sends) == 1
    finally:
        connection.close()


def test_serve_closes_the_database_when_secret_resolution_fails(tmp_path, monkeypatch) -> None:
    """The database is opened before the credential is resolved, so the close must be guarded.

    Resolution raises on a partial environment or a credential file that fails its 0600/owner
    guard, and by then the connection is already open. When the resolving call sat above the
    `try`, that exception skipped `finally` and left it unclosed -- a regression introduced by
    threading the credential through as a parameter, and invisible to every other test here
    because they all resolve successfully.
    """
    config = tmp_path / "config.toml"
    config.write_text(
        "[paths]\n"
        f'dev_root = "{tmp_path}"\n'
        f'registry_path = "{tmp_path / "registry.yaml"}"\n'
        f'database_path = "{tmp_path / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    closed: list[bool] = []

    class _SpyConnection(_Connection):
        def close(self) -> None:
            closed.append(True)

    class _SpyPaths(_Paths):
        def open_database(self, *_args, **_kwargs):
            return _SpyConnection()

    def _refuse(_paths):
        raise ConfigError("Telegram environment file is missing")

    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home",
        lambda _home: _SpyPaths(tmp_path / "sessions.sqlite3"),
    )
    monkeypatch.setattr("remote_agents.bootstrap._resolve_serve_secrets", _refuse)

    with pytest.raises(ConfigError):
        main(["serve", "--config", str(config)])

    assert closed == [True], "the open connection must be closed when resolution refuses"


@pytest.mark.asyncio
async def test_an_untrusted_launch_asks_the_question_instead_of_reporting_a_failure() -> None:
    """Ask 1's whole point, at the reply the owner actually reads.

    The sibling test above pins what a *genuine* startup failure still says, and it stays
    exactly as it was — this is not a rewording of that branch but a different branch beside
    it. What changed is which launches reach it: a trust-blocked one used to spend the whole
    startup budget and land there, reporting a failure for an agent that was up and one
    answer away.
    """
    untrusted = _record(SessionState.UNTRUSTED, "untrusted", ProjectId("a" * 24))
    launcher = _Launcher()
    # Explicitly claude: whether this reply carries one button or two is decided by whether
    # the profile's vertical declares a dialog this project can read.
    launcher.launch_result = replace(untrusted, profile_id=ProfileId("claude"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("claude", True),),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "launch.profile", "a" * 24 + "|claude", 7, 11, 1, mutation=True
    )

    reply = await boundary.launch_resume._launch_reply("a" * 24 + "|claude", token, 1)

    assert "did not become ready" not in reply["text"]
    assert "never approved remotely" not in reply["text"]
    assert "Waiting to be trusted" in reply["text"]
    assert "Nothing runs until you answer." in reply["text"]
    assert [
        unpadded(button.text) for row in reply["reply_markup"].inline_keyboard for button in row
    ] == [
        # The notification's labels, because the reply and the message sent on its own render
        # through one function -- and the bar, because this is a screen the owner is standing
        # on rather than a message that outlives its screen (DEC-032).
        "✅ Trust this project",
        "🚫 Don't trust — close it",
    ]


@pytest.mark.asyncio
async def test_an_untrusted_launch_of_a_readable_dialog_offers_both_answers() -> None:
    """**Inverted from what it was.** cursor-agent declares its dialog, so the yes is offered.

    It read "cursor-agent is not TRUST_ANSWERABLE, so the yes would refuse itself when
    pressed", which was true of a hand-written list and is the divergence from the owner's ask
    this plan closes. The dialog was measured on 2026-09-09 — it is drawn inside a box with
    the cursor on the affirmative — and the vertical declares it, so both answers appear.
    """
    untrusted = _record(SessionState.UNTRUSTED, "untrusted", ProjectId("a" * 24))
    launcher = _Launcher()
    launcher.launch_result = replace(untrusted, profile_id=ProfileId("cursor-agent"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("cursor-agent", True),),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "launch.profile", "a" * 24 + "|cursor-agent", 7, 11, 1, mutation=True
    )

    reply = await boundary.launch_resume._launch_reply("a" * 24 + "|cursor-agent", token, 1)

    labels = [
        unpadded(button.text) for row in reply["reply_markup"].inline_keyboard for button in row
    ]
    assert "✅ Trust this project" in labels
    assert "🚫 Don't trust — close it" in labels


@pytest.mark.asyncio
async def test_an_untrusted_launch_of_an_agent_that_asks_nothing_offers_only_the_no() -> None:
    """`opencode` declares no dialog, so the *yes* would type into a pane with no question.

    The case the cursor-agent test above used to carry, moved onto an agent that genuinely
    never asks. The asymmetry survives the widening — it is decided by what the agent
    declares now, rather than by which agents somebody had listed.
    """
    untrusted = _record(SessionState.UNTRUSTED, "untrusted", ProjectId("a" * 24))
    launcher = _Launcher()
    launcher.launch_result = replace(untrusted, profile_id=ProfileId("opencode"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),), sessions=launcher
        ),
        profiles=(ProfileAvailability("opencode", True),),
        trust_dialogs=profile_trust_dialogs(),
    )
    token = boundary.callbacks.create(
        "launch.profile", "a" * 24 + "|opencode", 7, 11, 1, mutation=True
    )

    reply = await boundary.launch_resume._launch_reply("a" * 24 + "|opencode", token, 1)

    labels = [
        unpadded(button.text) for row in reply["reply_markup"].inline_keyboard for button in row
    ]
    assert "✅ Trust this project" not in labels
    assert "🚫 Don't trust — close it" in labels, (
        "declining ends a session that never started and needs no screen to read"
    )


@pytest.mark.asyncio
async def test_a_bot_launch_stands_the_notification_pass_down_for_that_session(tmp_path) -> None:
    """The reply *is* the question, so the pass must not send a second copy five seconds on.

    Driven through `_launch_reply` rather than by calling the notifier directly, because what
    is being asserted is that the reply *tells* it — a unit test that calls
    `note_asked_on_screen` itself passes whether or not anything ever does.
    """
    from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore

    untrusted = _record(SessionState.UNTRUSTED, "untrusted", ProjectId("a" * 24))
    launcher = _Launcher()
    launcher.launch_result = replace(untrusted, profile_id=ProfileId("claude"))
    # `tmp_path`, not `mkdtemp`. The latter returns macOS's `/var/folders/...`, and `/var`
    # is a symlink to `/private/var`. `open_database` refuses a directory that traverses a
    # link, so the test died in `open_database` on every macOS runner and never reached the
    # assertion. pytest resolves `tmp_path` first.
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        boundary = build_private_bot(
            7,
            11,
            backend=backend_for(
                catalogue=(CatalogProject("a" * 24, "Demo", "tests", "Registered"),),
                sessions=launcher,
            ),
            profiles=(ProfileAvailability("claude", True),),
            trust_store=SQLiteTrustNotificationStore(connection),
        )
        token = boundary.callbacks.create(
            "launch.profile", "a" * 24 + "|claude", 7, 11, 1, mutation=True
        )

        await boundary.launch_resume._launch_reply("a" * 24 + "|claude", token, 1)

        assert boundary.trust_notifier is not None
        assert str(launcher.launch_result.session_id) in boundary.trust_notifier._asked_on_screen, (
            "the launch reply did not stand the pass down, so the owner will get the same "
            "question again as a message"
        )
    finally:
        connection.close()


def test_a_codex_permission_request_carries_its_command_from_the_hook_to_the_message(
    tmp_path,
) -> None:
    """The whole boundary, end to end, on a payload shaped from a real 0.154.0 capture.

    The three halves of DEC-098 are each tested in isolation elsewhere; this is the one case
    that runs the hook entry point, the drain and the renderer against each other. That
    matters because the spool's two ends are different processes with deliberately duplicated
    guards -- `_PLAIN_TOKEN` at the writer, `_ASK_TOKEN` at the reader -- and the way this
    project has broken that seam before is for both sides' own tests to pass while the pair
    disagrees (Claude's discriminating fields, `error_type`/`end_reason`).
    """
    import io
    import json

    from remote_agents.adapters.agents.activity_spool import spool_agent_event
    from remote_agents.adapters.agents.hook_licences import hook_licence
    from remote_agents.adapters.telegram.notifications import render_activity
    from remote_agents.application.activity import drain_activity
    from remote_agents.application.notification_policy import SessionGroup
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

    session_id = "0191f2c2-0000-7000-8000-00000000abcd"
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    payload = {
        "session_id": "01a0b94c-92b7-7d13-a0ce-876ef3fa386d",
        "cwd": "/home/user/workspace",
        "hook_event_name": "PermissionRequest",
        "tool_name": "Bash",
        "tool_input": {
            "command": "whoami > /tmp/ra-drill-probe.txt",
            "description": "Do you want to allow the exact command to write the probe file?",
        },
    }

    exit_status = spool_agent_event(
        io.BytesIO(json.dumps(payload).encode("utf-8")),
        activity_directory=spool,
        environment={SESSION_ID_VARIABLE: session_id},
        licence=lambda: hook_licence("codex"),
    )
    assert exit_status == 0, "a hook never fails the session it runs inside"

    (activity,) = drain_activity(spool)
    assert activity.kind is ActivityKind.NEEDS_ANSWER
    assert activity.ask == "Bash"

    message = render_activity(
        SessionGroup(activity.session_id, (activity,)),
        display="atlas · codex",
        open_session="c1_open_session_token",
    )

    assert "shell command" in message.text, "the class is still the headline"
    assert "whoami &gt; /tmp/ra-drill-probe.txt" in message.text, (
        "and the owner can finally tell this ask from any other one"
    )


# --- the prompt relay's retry on "finished" (DEC-099) ----------------------------------------


class _RecordingRelay:
    def __init__(self) -> None:
        self.retried: list[str] = []
        self.sweeps = 0

    async def retry(self, session_id):
        from remote_agents.ports.message_relay import RelayOutcome, RelayResult

        self.retried.append(str(session_id))
        return RelayResult(RelayOutcome.SENT)

    async def sweep(self) -> None:
        self.sweeps += 1


async def test_a_finished_activity_retries_that_sessions_waiting_message(tmp_path) -> None:
    finished = _running("finished")
    asking = _numbered(_running("asking"), 2)
    boundary, bot = _notified(finished, asking)
    spool = tmp_path / "activity"
    _spool(spool, str(finished.session_id))
    _spool(spool, str(asking.session_id), event="PermissionRequest", stamp="000002")
    relay = _RecordingRelay()
    announced: list[tuple[str, object]] = []

    async def announce(session_id, result) -> None:
        announced.append((str(session_id), result))

    composition = ServiceComposition(
        recording_channels(announce=announce, deliver=boundary.notifier.deliver),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=spool,
        prompt_relay=relay,
    )

    await _watch_activity_once(composition)

    sent = " ".join(str(send["text"]) for send in bot.sends)
    assert _named(asking) in sent, "the premise: the asking session's activity was delivered"
    assert relay.retried == [str(finished.session_id)], "a retry runs only on a finished event"
    assert [session for session, _ in announced] == [str(finished.session_id)]
    assert relay.sweeps == 1


async def test_a_pass_with_nothing_finished_still_sweeps_and_retries_nothing(tmp_path) -> None:
    boundary, _bot = _notified(_running())
    relay = _RecordingRelay()
    composition = ServiceComposition(
        channels_over(boundary), _SilentTerminal(), _SilentReconciler(), prompt_relay=relay
    )

    await _watch_activity_once(composition)

    assert relay.retried == [] and relay.sweeps == 1


# --- the fast check: a marked turn's end, or a "finished" the screen had not drawn (BL-108) ----


class _WaitingRelay:
    """A relay with scripted retries: each session's results in order, the last one repeating."""

    def __init__(self, waiting: dict[str, list[object]]) -> None:
        self.waiting = {session: list(results) for session, results in waiting.items()}
        self.retried: list[str] = []
        self.pending_asked: list[str] = []

    def pending(self, session_id):
        self.pending_asked.append(str(session_id))
        return object() if str(session_id) in self.waiting else None

    async def retry(self, session_id):
        from remote_agents.ports.message_relay import RelayOutcome, RelayResult
        from remote_agents.ports.terminal import PromptReason

        key = str(session_id)
        self.retried.append(key)
        script = self.waiting[key]
        result = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(result, Exception):
            raise result
        if result is RelayOutcome.QUEUED:
            return RelayResult(RelayOutcome.QUEUED, PromptReason.BUSY)
        if isinstance(result, RelayResult):
            return result
        del self.waiting[key]
        return RelayResult(result)

    async def sweep(self) -> None:
        return None

    def waiting_sessions(self):
        return tuple(SessionId.parse(session) for session in self.waiting)


class _MarkedSessions:
    def __init__(self, *sessions: str) -> None:
        self.present = list(sessions)

    def sessions(self) -> tuple[str, ...]:
        return tuple(self.present)


def _fast_composition(relay, markers=None, announced=None, activity_directory=None):
    boundary, _bot = _notified(_running())

    async def announce(session_id, result) -> None:
        if announced is not None:
            announced.append((str(session_id), result.outcome))

    return ServiceComposition(
        recording_channels(announce=announce, deliver=boundary.notifier.deliver),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=activity_directory,
        prompt_relay=relay,
        turn_markers=markers,
    )


async def test_fast_check_delivers_a_marked_sessions_message_once_its_turn_has_ended() -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(session), announced)

    await _check_waiting_turns_once(composition)

    assert relay.retried == [session]
    assert announced == [(session, RelayOutcome.SENT)]


async def test_fast_check_leaves_a_still_running_turn_queued_and_says_nothing() -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RelayOutcome.QUEUED]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(session), announced)

    for _ in range(3):
        await _check_waiting_turns_once(composition)

    assert relay.retried == [session] * 3
    assert announced == [], "a tick that changes nothing must not message the owner"


async def test_fast_check_never_retries_a_waiting_session_with_no_marker() -> None:
    """The screen alone reads Claude's streaming answer as idle; without a marker, wait for Stop."""
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    composition = _fast_composition(relay, _MarkedSessions())

    await _check_waiting_turns_once(composition)

    assert relay.retried == [] and relay.pending_asked == []


async def test_fast_check_with_nothing_waiting_takes_no_capture() -> None:
    session = str(SessionId.new())
    relay = _WaitingRelay({})
    composition = _fast_composition(relay, _MarkedSessions(session))

    await _check_waiting_turns_once(composition)

    assert relay.retried == []


async def test_fast_check_a_retry_that_raises_costs_that_session_one_tick() -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    broken, fine = str(SessionId.new()), str(SessionId.new())
    relay = _WaitingRelay({broken: [RuntimeError("tmux gone")], fine: [RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(broken, fine), announced)

    await _check_waiting_turns_once(composition)

    assert announced == [(fine, RelayOutcome.SENT)]


async def test_fast_check_retries_a_finished_turn_whose_screen_still_read_busy(tmp_path) -> None:
    """Claude draws "(running Stop hooks…)" until every Stop hook has run (measured 2026-09-24).

    A retry on the "finished" activity inside that window reads BUSY and re-queues; with no
    marker left (its Stop removed it), only the just-finished window brings it back.
    """
    from remote_agents.ports.message_relay import RelayOutcome

    finished = _running("finished")
    session = str(finished.session_id)
    boundary, _bot = _notified(finished)
    spool = tmp_path / "activity"
    _spool(spool, session)
    relay = _WaitingRelay({session: [RelayOutcome.QUEUED, RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []

    async def announce(session_id, result) -> None:
        announced.append((str(session_id), result.outcome))

    composition = ServiceComposition(
        recording_channels(announce=announce, deliver=boundary.notifier.deliver),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=spool,
        prompt_relay=relay,
        turn_markers=_MarkedSessions(),
    )

    await _watch_activity_once(composition)
    assert relay.retried == [session], "the retry on the finished activity itself"

    await _check_waiting_turns_once(composition)

    assert relay.retried == [session, session]
    assert announced[-1] == (session, RelayOutcome.SENT)


async def test_fast_check_forgets_a_finished_turn_after_its_window(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    composition = _fast_composition(relay, _MarkedSessions())
    composition.relay_rechecks[session] = 0.0

    await _check_waiting_turns_once(composition, now=_JUST_FINISHED_SECONDS + 1.0)

    assert relay.retried == []
    assert session not in composition.relay_rechecks


async def test_fast_check_looks_on_for_a_preset_that_is_late() -> None:
    """BL-222: nothing finishes when a preset comes back, so no other event would send it."""
    from remote_agents.ports.message_relay import RelayOutcome, RelayResult
    from remote_agents.ports.terminal import PromptReason

    session = str(SessionId.new())
    late = RelayResult(RelayOutcome.QUEUED, PromptReason.PRESET_PENDING)
    relay = _WaitingRelay({session: [late] * 9 + [RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(), announced)
    composition.relay_rechecks[session] = 0.0

    for tick in range(1, 11):
        await _check_waiting_turns_once(composition, now=tick * (_JUST_FINISHED_SECONDS - 1.0))

    assert len(relay.retried) == 10
    assert announced == [(session, RelayOutcome.SENT)]
    assert session not in composition.relay_rechecks


async def test_fast_check_a_waiting_read_that_raises_costs_only_that_session() -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    broken, fine = str(SessionId.new()), str(SessionId.new())
    relay = _WaitingRelay({fine: [RelayOutcome.SENT]})
    original = relay.pending

    def pending(session_id):
        if str(session_id) == broken:
            raise OSError("the queue store is unreadable")
        return original(session_id)

    relay.pending = pending
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(broken, fine), announced)

    await _check_waiting_turns_once(composition)

    assert announced == [(fine, RelayOutcome.SENT)]


async def test_fast_check_wakes_the_activity_pass_for_an_unmarked_waiting_session(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, session)
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    composition = _fast_composition(relay, _MarkedSessions(), activity_directory=spool)

    await _check_waiting_turns_once(composition)

    assert composition.activity_wake.is_set()
    assert relay.retried == [] and relay.pending_asked == []


async def test_fast_check_does_not_wake_for_a_session_with_nothing_waiting(tmp_path) -> None:
    session = str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, session)
    relay = _WaitingRelay({})
    composition = _fast_composition(relay, _MarkedSessions(), activity_directory=spool)

    await _check_waiting_turns_once(composition)

    assert not composition.activity_wake.is_set()
    assert relay.retried == []


async def test_fast_check_does_not_wake_for_a_marked_session(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, session)
    relay = _WaitingRelay({session: [RelayOutcome.QUEUED]})
    composition = _fast_composition(relay, _MarkedSessions(session), activity_directory=spool)

    await _check_waiting_turns_once(composition)

    assert relay.retried == [session]
    assert not composition.activity_wake.is_set()


async def test_fast_check_does_not_wake_for_another_sessions_spool_file(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session, other = str(SessionId.new()), str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, other)
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    composition = _fast_composition(relay, _MarkedSessions(), activity_directory=spool)

    await _check_waiting_turns_once(composition)

    assert not composition.activity_wake.is_set()
    assert relay.retried == []


async def test_a_spool_file_that_stays_unread_wakes_the_pass_once(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, session, stamp="000001")
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    composition = _fast_composition(relay, _MarkedSessions(), activity_directory=spool)

    await _check_waiting_turns_once(composition)
    assert composition.activity_wake.is_set()

    composition.activity_wake.clear()
    await _check_waiting_turns_once(composition)
    assert not composition.activity_wake.is_set()

    _spool(spool, session, stamp="000002")
    await _check_waiting_turns_once(composition)
    assert composition.activity_wake.is_set()


async def test_the_activity_loop_wakes_promptly_for_the_fast_checks_session(tmp_path) -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    spool = tmp_path / "activity"
    _spool(spool, session)
    relay = _WaitingRelay({session: [RelayOutcome.SENT]})
    started, woken = asyncio.Event(), asyncio.Event()
    calls = 0

    async def roster() -> None:
        nonlocal calls
        calls += 1
        (started if calls == 1 else woken).set()

    composition = ServiceComposition(
        recording_channels(),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=spool,
        prompt_relay=relay,
        turn_markers=_MarkedSessions(),
        hook_roster=roster,
    )
    loop = asyncio.create_task(_watch_activity_periodically(composition, 3600.0))
    try:
        await asyncio.wait_for(started.wait(), timeout=5.0)
        await _check_waiting_turns_once(composition)
        await asyncio.wait_for(woken.wait(), timeout=5.0)
        for _ in range(500):
            if relay.retried:
                break
            await asyncio.sleep(0.01)
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop

    assert relay.retried == [session]


async def test_an_undecided_title_is_looked_at_again_before_the_interval(monkeypatch) -> None:
    """A wait its server told of, not seen drawn: the next look tells it from a new one (BL-233)."""
    monkeypatch.setattr("remote_agents.composition.service.TITLE_DRAWN_SECONDS", 0.01)
    looked = asyncio.Event()
    looks = 0

    class _Titles:
        def mark_needs_answer_reported(self, _sessions) -> None: ...

        def undecided(self) -> bool:
            return looks == 1

        def waiting(self) -> tuple[str, ...]:
            return ()

        async def poll(self):
            nonlocal looks
            looks += 1
            if looks == 2:
                looked.set()
            return ()

    composition = ServiceComposition(
        recording_channels(), _SilentTerminal(), _SilentReconciler(), _Titles()
    )
    composition.activity_wake.set()
    loop = asyncio.create_task(_watch_activity_periodically(composition, 3600.0))
    try:
        await asyncio.wait_for(looked.wait(), timeout=5.0)
        await asyncio.sleep(0.05)
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
    assert looks == 2, "decided: back to the interval"


class _DroppingThenRaisingRelay(_WaitingRelay):
    """A retry that settled the message -- so it is gone -- and then raised (BL-107)."""

    async def retry(self, session_id):
        key = str(session_id)
        self.retried.append(key)
        self.waiting.pop(key, None)
        raise RuntimeError("tmux went away mid-send")


async def test_fast_check_a_retry_that_raises_after_dropping_the_message_says_so() -> None:
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _DroppingThenRaisingRelay({session: [RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, _MarkedSessions(session), announced)

    await _check_waiting_turns_once(composition)

    assert announced == [(session, RelayOutcome.REFUSED)]


async def test_a_finished_turn_whose_retry_raises_after_dropping_the_message_says_so() -> None:
    from remote_agents.composition.service import _retry_waiting_messages
    from remote_agents.ports.message_relay import RelayOutcome

    session = str(SessionId.new())
    relay = _DroppingThenRaisingRelay({session: [RelayOutcome.SENT]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, None, announced)
    finished = AgentActivity(session, ActivityKind.COMPLETED, None, datetime.now(UTC))

    await _retry_waiting_messages(composition, [finished])

    assert announced == [(session, RelayOutcome.REFUSED)]


async def test_a_finished_turn_whose_retry_raises_with_the_message_still_waiting_says_nothing() -> (
    None
):
    from remote_agents.composition.service import _retry_waiting_messages

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RuntimeError("database is locked")]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, None, announced)
    finished = AgentActivity(session, ActivityKind.COMPLETED, None, datetime.now(UTC))

    await _retry_waiting_messages(composition, [finished])

    assert announced == [], "the message is still waiting, so nothing was dropped"


async def test_an_interrupted_turn_never_releases_a_waiting_message() -> None:
    """Only a completion releases queued work: an interrupt is the opposite of finished."""
    from remote_agents.composition.service import _retry_waiting_messages

    session = str(SessionId.new())
    relay = _WaitingRelay({session: [RuntimeError("must not be asked")]})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, None, announced)
    stopped = AgentActivity(session, ActivityKind.INTERRUPTED, None, datetime.now(UTC))

    await _retry_waiting_messages(composition, [stopped])

    assert announced == []
    assert relay.pending_asked == [], "the relay is never asked about a turn that stopped"


async def test_every_activity_pass_flushes_held_relay_notices() -> None:
    from dataclasses import replace

    from remote_agents.composition.service import _retry_waiting_messages

    flushed: list[bool] = []

    async def flush() -> None:
        flushed.append(True)

    composition = replace(
        _fast_composition(_WaitingRelay({}), None, []), channels=recording_channels(flush=flush)
    )

    await _retry_waiting_messages(composition, [])

    assert flushed == [True]


async def test_a_raising_retry_for_a_session_with_nothing_waiting_announces_nothing() -> None:
    """Stage 1 review: a finished session with no queued message whose retry raises (a locked
    claim) must not be told its message was dropped -- there never was one."""
    from remote_agents.composition.service import _retry_waiting_messages

    session = str(SessionId.new())

    class _NothingWaitingLocked(_WaitingRelay):
        async def retry(self, session_id):
            self.retried.append(str(session_id))
            raise RuntimeError("database is locked")

    relay = _NothingWaitingLocked({})
    announced: list[tuple[str, object]] = []
    composition = _fast_composition(relay, None, announced)
    finished = AgentActivity(session, ActivityKind.COMPLETED, None, datetime.now(UTC))

    await _retry_waiting_messages(composition, [finished])

    assert announced == []


def _live_check(*records: SessionRecord):
    """The service's live-session check over these records, as production builds it."""
    from remote_agents.composition.service import live_session_check

    class _Store:
        async def get(self, session_id):
            return next((r for r in records if r.session_id == session_id), None)

    return live_session_check(_Store())


async def test_an_ended_sessions_record_is_not_stored_in_the_feed(tmp_path) -> None:
    """A daemon that outlived its pane must not give a dead session fresh feed rows (DEC-031).

    Measured 2026-10-13: 33 rows reached the feed for a Codex session ended four days earlier,
    while the bot already dropped every one of them as "no longer running".
    """
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore

    ended = _record(SessionState.ENDED, "gone", ProjectId("p" * 24))
    boundary, bot = _notified(ended)
    spool = tmp_path / "activity"
    _spool(spool, str(ended.session_id), event="PermissionRequest")
    connection = open_database(tmp_path / "ended.sqlite3")
    store = SQLiteActivityStore(connection)
    try:
        await _watch_activity_once(
            ServiceComposition(
                channels_over(boundary),
                _SilentTerminal(),
                _SilentReconciler(),
                activity_directory=spool,
                activity_store=store,
                live_session=_live_check(ended),
            )
        )
        assert await store.recent(limit=10) == ()
        assert bot.sends == []
    finally:
        connection.close()


async def test_a_running_session_is_not_filtered_like_an_ended_one(tmp_path) -> None:
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore

    record = _running()
    boundary, bot = _notified(record)
    spool = tmp_path / "activity"
    _spool(spool, str(record.session_id))
    connection = open_database(tmp_path / "running.sqlite3")
    store = SQLiteActivityStore(connection)
    try:
        await _watch_activity_once(
            ServiceComposition(
                channels_over(boundary),
                _SilentTerminal(),
                _SilentReconciler(),
                activity_directory=spool,
                activity_store=store,
                live_session=_live_check(record),
            )
        )
        assert len(await store.recent(limit=10)) == 1
        assert len(bot.sends) == 1
    finally:
        connection.close()


async def test_the_roster_is_published_at_start_not_one_interval_later() -> None:
    """A roster left by a long stop or a downgrade must not outlive the service's start (DEC-126).

    The hooks trust whatever roster is on disk. Until the first pass rewrote it -- one whole
    interval after start, 30 s by default -- one written before a stop still named sessions that
    had ended and lacked any launched since, so their first hooks named nobody.
    """
    published = asyncio.Event()

    async def roster() -> None:
        published.set()

    loop = asyncio.create_task(
        _watch_activity_periodically(
            ServiceComposition(
                channels_over(SimpleNamespace()),
                _SilentTerminal(),
                _SilentReconciler(),
                hook_roster=roster,
            ),
            3600.0,
        )
    )
    try:
        await asyncio.wait_for(published.wait(), timeout=5.0)
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop


def test_telegram_ui_audit_without_the_environment_file_says_so_in_one_line(
    tmp_path, monkeypatch, capsys
) -> None:
    """No `telegram.env` is an ordinary state on a host that never onboarded: one line on
    stderr and exit 1, as `doctor` and `onboard` answer a ConfigError (red if the error escapes
    as a traceback). Found by the Stage 3 demo."""
    monkeypatch.setattr(
        "remote_agents.bootstrap.ProductionPaths.for_home",
        lambda _home: _AuditPaths(tmp_path / "telegram.env"),
    )

    assert main(["telegram-ui-audit"]) == 1
    assert "Telegram environment file is" in capsys.readouterr().err


# --- a helper agent's question: acknowledged by the fast check, woken into the next pass -------


def _helper_ask_locked(spool, session_id: str, token: str = "ask-token-1"):
    from remote_agents.adapters.agents.claude.ask_hook import asker_name

    asks = spool / "asks"
    asks.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = asks / f"{session_id}.{asker_name('helper-1')}.ask"
    path.write_text(json.dumps({"ask": token, "tool": "Bash", "text": ["cp a b"]}))
    path.chmod(0o600)
    descriptor = os.open(path, os.O_RDWR)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return path, descriptor


async def test_fast_check_acknowledges_a_helpers_question_and_wakes_its_pass(tmp_path) -> None:
    session = str(SessionId.new())
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    path, holding = _helper_ask_locked(spool, session)
    try:
        relay = _WaitingRelay({})
        composition = _fast_composition(relay, _MarkedSessions(), activity_directory=spool)

        await _check_waiting_turns_once(composition)

        assert json.loads(path.with_suffix(".ack").read_text()) == {"ask": "ask-token-1"}
        assert composition.activity_wake.is_set()
        composition.activity_wake.clear()
        await _check_waiting_turns_once(composition)
        assert not composition.activity_wake.is_set(), "one unread ask wakes the pass once"
        assert relay.retried == []
    finally:
        os.close(holding)


async def test_a_helpers_question_reaches_the_notice_in_one_fast_check_and_one_pass(
    tmp_path,
) -> None:
    from ask_phone import AskingAgent, AskPhone, AskSessions

    from remote_agents.application.ask_text import HELPER_ASK_NOTE
    from remote_agents.ports.agent_control import PendingPermission

    phone = AskPhone(AskSessions("claude", AskingAgent()))
    phone.sessions.agent.pending = PendingPermission(
        "r-helper", "Bash", ("cp a b",), generation="gh", asker="0123456789abcdef"
    )
    session = str(phone.sessions.record.session_id)
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    _spool(spool, session, event="PermissionRequest", stamp="000001")
    path, holding = _helper_ask_locked(spool, session, token="r-helper")
    started, woken = asyncio.Event(), asyncio.Event()
    calls = 0

    async def roster() -> None:
        nonlocal calls
        calls += 1
        (started if calls == 1 else woken).set()

    composition = ServiceComposition(
        recording_channels(deliver=phone.boundary.notifier.deliver),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=spool,
        prompt_relay=_WaitingRelay({}),
        turn_markers=_MarkedSessions(),
        hook_roster=roster,
    )
    loop = asyncio.create_task(_watch_activity_periodically(composition, 3600.0))
    try:
        await asyncio.wait_for(started.wait(), timeout=5.0)
        await _check_waiting_turns_once(composition)
        assert path.with_suffix(".ack").exists()
        await asyncio.wait_for(woken.wait(), timeout=5.0)
        for _ in range(500):
            if phone.chat.content_messages:
                break
            await asyncio.sleep(0.01)
    finally:
        loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop
        os.close(holding)

    assert HELPER_ASK_NOTE in phone.text
    assert {"✅ Allow once", "🚫 Deny"} <= set(phone.buttons)


async def test_fast_check_wakes_again_when_the_same_helper_asks_a_new_question(tmp_path) -> None:
    session = str(SessionId.new())
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    path, holding = _helper_ask_locked(spool, session, token="first-token")
    try:
        composition = _fast_composition(
            _WaitingRelay({}), _MarkedSessions(), activity_directory=spool
        )
        await _check_waiting_turns_once(composition)
        assert composition.activity_wake.is_set()
        composition.activity_wake.clear()
        await _check_waiting_turns_once(composition)
        assert not composition.activity_wake.is_set()

        path.write_text(json.dumps({"ask": "second-token", "tool": "Bash", "text": ["cp a b"]}))
        path.chmod(0o600)
        await _check_waiting_turns_once(composition)

        assert composition.activity_wake.is_set(), "the new question under the same asker name"
        assert json.loads(path.with_suffix(".ack").read_text()) == {"ask": "second-token"}
    finally:
        os.close(holding)


async def test_helper_acknowledgement_runs_without_a_prompt_relay(tmp_path) -> None:
    from remote_agents.composition.service import _acknowledge_helper_asks_periodically

    session = str(SessionId.new())
    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    path, holding = _helper_ask_locked(spool, session, token="relay-free-token")
    composition = ServiceComposition(
        recording_channels(),
        _SilentTerminal(),
        _SilentReconciler(),
        activity_directory=spool,
    )
    task = asyncio.create_task(_acknowledge_helper_asks_periodically(composition, 0.02))
    try:
        for _ in range(200):
            if path.with_suffix(".ack").exists():
                break
            await asyncio.sleep(0.01)
        assert json.loads(path.with_suffix(".ack").read_text()) == {"ask": "relay-free-token"}
        assert composition.activity_wake.is_set()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        os.close(holding)
