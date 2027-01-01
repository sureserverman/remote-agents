"""Integration coverage for the composition lifecycle without network access."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from agent_set import AGENT_IDS
from backends import host_spec
from owner_channels import bot_boundary, channels_over, served

from remote_agents.domain.models import ProfileId


class FakeTerminal:
    async def managed_observations(self) -> tuple[str, ...]:
        return ("trusted-session",)


_UI_CONNECTIONS = []


def _ui(paths):
    """The surface store beside the domain one, for a test composing the boundary directly.

    Registered for teardown rather than left to the garbage collector: every caller's `finally`
    closes the domain connection it opened and knew about, and this one was invisible to them.
    """
    from remote_agents.adapters.sqlite.database import open_ui_database, ui_database_path

    connection = open_ui_database(ui_database_path(paths.database_path))
    _UI_CONNECTIONS.append(connection)
    return connection


@pytest.fixture(autouse=True)
def _close_ui_connections():
    yield
    while _UI_CONNECTIONS:
        _UI_CONNECTIONS.pop().close()


def test_the_service_composition_gives_the_bot_a_durable_callback_store(
    tmp_path, monkeypatch
) -> None:
    """One keyword argument is the whole fix for "my buttons stop working after a restart".

    `PrivateBotBoundary` still defaults to the in-memory store, which is right for a
    composition with no database — and means a composition that forgets to pass the durable
    one gets the old defect back silently, with every test still green. This pins the line.
    """
    from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
    from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.standing_notification_store import (
        SQLiteStandingNotificationStore,
    )
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    assert isinstance(bot_boundary(composition).callbacks, SQLiteCallbackStateStore)
    # Both halves of the durable pair, not just the one. `callbacks` and `anchors` are the
    # only two boundary fields that fall back to an in-memory store when the wiring is
    # dropped, and a fallback is silent — the suite stayed green with `anchors` deleted from
    # `bootstrap`, which is the restart defect back: a forgotten anchor sends a second live
    # view and leaves the first above it, still holding buttons that resolve.
    assert isinstance(bot_boundary(composition).anchors, SQLiteChatViewStore)
    # And the third silent fallback, added for the same reason the two above are pinned: the
    # standing notification each session owns is durable, so a restart amends the message
    # already in the chat instead of sending a second one beside it.
    assert isinstance(bot_boundary(composition).standing, SQLiteStandingNotificationStore)


def test_the_service_composition_wires_the_limit_stop_watch(tmp_path, monkeypatch) -> None:
    """The lift pass exists only if the bot's composition builds it; a dropped keyword would
    leave every limit line standing until later news, with the suite green (sub-plan 2)."""
    from datetime import UTC, datetime

    from remote_agents.adapters.agents.ask_notes import FileAskNotes
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.application.limit_lifts import LimitLiftWatcher
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.ports.ask_notes import AskNote
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    monkeypatch.setattr(
        "remote_agents.composition.service.profiles_keeping_a_draft",
        lambda _descriptors: frozenset({"keeps-a-draft"}),
    )
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    assert isinstance(composition.limit_lift_watcher, LimitLiftWatcher)
    # A profile whose stop keeps the owner's draft is retired and never nudged (DEC-110): a
    # dropped keyword here would type "carry on" over that draft at the lift. No profile declares
    # one now, so the fold is answered for one that would.
    assert composition.limit_lift_watcher._retire_only == frozenset({"keeps-a-draft"})
    # BL-111: the same outcome rows reach the service, or the daily prune silently never runs.
    assert composition.limit_stop_outcomes is not None
    # Without its history the limit-screen watch seeds a stop printed during a restart, and that
    # stop is never resumed (2026-10-17).
    assert composition.limit_screen_watcher._history is not None
    # Without these an Antigravity ask is told with no words and a second one in a row is lost.
    noted = composition.approval_watcher._noted
    assert set(noted.cards) == {"agy"}
    note = AskNote(datetime(2026, 12, 24, tzinfo=UTC), "$ ls", "shell")
    FileAskNotes(paths.activity_directory).keep("a-session", note)
    assert noted.notes("a-session") == (note,)
    noted.sweep(())
    assert noted.notes("a-session") == ()


def test_the_composed_service_tells_a_question_with_its_words(tmp_path, monkeypatch) -> None:
    """Through the reader the service itself was given: only tmux and the session list are ours.
    One that raised was logged, and every question went out without its words (2026-12-24)."""
    import asyncio
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from remote_agents.adapters.agents.ask_notes import FileAskNotes
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.tmux.gateway import TmuxGateway
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.domain.models import SessionId
    from remote_agents.ports.ask_notes import AskNote
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    session_id = SessionId.new()
    panes = Path(__file__).parents[1] / "fixtures/panes/agy"

    class Tmux:
        """What a real server answers: the attributes only when they are asked for."""

        async def run(self, *argv: str) -> str:
            if "capture-pane" in argv:
                styled = "_styled" if "-e" in argv else ""
                return (panes / f"command_card{styled}.txt").read_text("utf-8")
            return "\u2691 1 needs you \u00b7 Antigravity CLI \u00b7 a title\n"

    async def target(_self, _session_id):
        return "%7"

    async def sessions(_states=None):
        return (SimpleNamespace(session_id=session_id, profile_id="agy"),)

    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
        watcher = composition.approval_watcher
        gateway = watcher._title.__self__._gateway
        monkeypatch.setattr(TmuxGateway, "_following_target", target)
        monkeypatch.setattr(gateway, "_runner", Tmux())
        monkeypatch.setattr(watcher, "_store", SimpleNamespace(list=sessions))
        command = (
            "$ cp hello.txt copy-of-hello.txt && ls -la --time-style=long-iso . "
            "&& echo finished-with-the-copy"
        )
        note = AskNote(datetime(2026, 12, 24, tzinfo=UTC), command, "shell")
        FileAskNotes(paths.activity_directory).keep(str(session_id), note)
        (told,) = asyncio.run(watcher.poll())
    finally:
        connection.close()

    assert (told.detail, told.ask) == (command, "shell")


def test_the_composed_service_answers_a_card_for_the_call_its_hook_noted(
    tmp_path, monkeypatch
) -> None:
    """The hook's own writer and the service's own reader, over one folder: only tmux is ours."""
    import io
    import json

    from interrupt_pane import InterruptPane

    from remote_agents.adapters.agents.activity_spool import spool_agent_event
    from remote_agents.adapters.agents.hook_licences import hook_licence
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.agent_control import PermissionAnswer
    from remote_agents.ports.ask_answer import AskDelivery
    from remote_agents.ports.session_identity import SESSION_ID_VARIABLE
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    tests = Path(__file__).parents[1]
    panes = tests / "fixtures/panes/agy"
    pane = InterruptPane(
        tmp_path,
        "agy",
        (panes / "command_card_styled.txt").read_text("utf-8"),
        (panes / "command_card_declined.txt").read_text("utf-8"),
    )
    command = (
        "cp hello.txt copy-of-hello.txt && ls -la --time-style=long-iso . "
        "&& echo finished-with-the-copy"
    )
    payload = json.loads(
        (tests / "provider_contract/fixtures/agy/pre_tool_command.json").read_text("utf-8")
    )
    payload["toolCall"]["args"]["CommandLine"] = command
    spool_agent_event(
        io.BytesIO(json.dumps(payload).encode()),
        activity_directory=paths.activity_directory,
        licence=lambda: hook_licence("agy"),
        hook_name="agy",
        environment={SESSION_ID_VARIABLE: str(pane.session_id)},
    )

    async def pressed(agent):
        ask = await agent.pending_permission(pane.session_id)
        said = await agent.answer_permission(
            pane.session_id, ask.request_id, PermissionAnswer.REJECT, expected=ask
        )
        return ask.resources, said

    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
        agent = composition.backend.sessions._asking._asks[ProfileId("agy")]
        monkeypatch.setattr(agent.pane._gateway, "_runner", pane)
        assert asyncio.run(pressed(agent)) == ((command,), AskDelivery.TAKEN)
    finally:
        connection.close()
    assert pane.keys == ["4"]


def test_a_message_is_queued_only_for_an_agent_whose_hooks_would_release_it(
    tmp_path, monkeypatch
) -> None:
    from remote_agents.adapters.agents.registry import default_settings_path, install_agent_hooks
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.domain.models import ProfileId
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    monkeypatch.delenv("PI_CODING_AGENT_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    (home / ".claude").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()
    relay, unreported = composition.prompt_relay, composition.backend.activity_unreported
    pi, claude = ProfileId("pi"), ProfileId("claude")

    assert [relay._queues_for(agent) for agent in (pi, claude)] == [False, False]
    assert [unreported(agent) for agent in (pi, claude)] == [True, False], "only Pi's row says so"

    for agent in (pi, claude):
        install_agent_hooks(
            default_settings_path(home, provider=str(agent)),
            provider=str(agent),
            activity_directory=paths.activity_directory,
        )
    assert [relay._queues_for(agent) for agent in (pi, claude)] == [True, True]
    assert not unreported(pi)
    assert [relay._busy_outside_a_turn(agent) for agent in (pi, claude)] == [True, False]


def test_the_service_composition_runs_the_binding_pass_and_tells_the_owner(
    tmp_path, monkeypatch
) -> None:
    """Dropping any keyword here ships a service that never binds, with every other test green."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.telegram.binding_notifications import BindingNotifier
    from remote_agents.application.thread_binding import ThreadBinder, UnboundWatch
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    binder = composition.thread_binder
    assert isinstance(binder, ThreadBinder)
    assert binder._hooks == {"codex": "codex"}
    # Its companion asks a bound pane again, over the server the provider declares.
    prover = composition.conversation_prover
    assert set(prover._servers) == {"codex"} and prover._profiles == {"codex"}
    assert prover._reconsider == binder.reconsider
    # The binder tells the owner through the channels, and the bot's binding notifier takes it.
    notifier = bot_boundary(composition).binding_notifier
    assert isinstance(notifier, BindingNotifier)
    told: list[object] = []

    async def notify(record: object) -> None:
        told.append(record)

    notifier.notify = notify
    asyncio.run(binder._notify("record"))
    assert told == ["record"]
    # Each automatic typer waits on the permission pass, which waits on the binder first.
    ready = composition.permission_apply.wait_ready
    assert composition.permission_apply._bound == binder.wait_bound
    assert composition.rollover_pass._ready == ready
    assert composition.schedule_pass._ready is not None
    assert composition.restart_resume.resume._ready == ready
    assert composition.limit_lift_watcher._resume._ready == ready
    backend = bot_boundary(composition).backend
    assert isinstance(backend.unbound_watch, UnboundWatch)
    assert backend.sessions._request_binding is not None
    # The owner's Stop, Force stop and Fresh cancel an open rollover first, through the same
    # book the surfaces' rollover rows read (R10).
    assert backend.sessions._cancel_rollover == backend.rollovers.cancel_for_owner


async def test_the_permission_pass_is_wired_beside_the_binder(tmp_path, monkeypatch) -> None:
    """Built over the registry's own answer to "which provider takes a preset after launch",
    over the same store the launches write, and waiting on the binder it follows."""
    from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
    from remote_agents.application.permission_apply import PermissionApplyPass
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    paths.config_path.write_text(
        '[models]\ncodex = "second-model"\nopencode = "proof/second"\n', encoding="utf-8"
    )
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    apply_pass = composition.permission_apply
    assert isinstance(apply_pass, PermissionApplyPass)
    assert list(apply_pass._appliers) == ["codex"]
    assert isinstance(apply_pass._appliers["codex"], CodexThreadPermissions)
    assert list(apply_pass._live_appliers) == ["claude", "opencode", "cursor-agent"], (
        "Claude, OpenCode and Grok live appliers; Codex keeps its thread-addressed path"
    )
    from remote_agents.application.model_defaults import ModelDefault

    assert await apply_pass._model_defaults(ProfileId("codex")) == ModelDefault(
        "second-model", None
    ), "the after-launch resolver reads Codex's stored default"
    assert await apply_pass._model_defaults(ProfileId("opencode")) == ModelDefault(
        "proof/second", None
    ), "the after-launch resolver reads OpenCode's stored default"
    if shutil.which("opencode") is not None:
        assert "opencode" in apply_pass._session_model_appliers
        assert callable(
            getattr(apply_pass._session_model_appliers["opencode"], "set_model_default")
        )
    else:
        assert apply_pass._session_model_appliers == {}
    assert isinstance(apply_pass._bindings, SQLitePermissionBindings)
    assert apply_pass._bound == composition.thread_binder.wait_bound
    assert apply_pass._unbound is not None
    # The owner is told through the bot's own notifier, and a rollover's successor is left to
    # the rollover; the console learns from the store.
    told: list[tuple[object, str]] = []

    async def notify_permissions(record: object, reason: str) -> None:
        told.append((record, reason))

    bot_boundary(composition).binding_notifier.notify_permissions = notify_permissions
    await apply_pass._notify("record", "refused")
    assert told == [("record", "refused")]
    assert apply_pass._told_elsewhere is not None
    from remote_agents.application.permission_apply import PermissionFailureWatch

    assert isinstance(bot_boundary(composition).backend.permission_failures, PermissionFailureWatch)


async def test_the_serve_loop_starts_the_permission_pass() -> None:
    """Read from the loop's own source, because `serve` needs a live bot to run."""
    import inspect

    from remote_agents.composition import service

    source = inspect.getsource(service._serve_with_reconciliation)
    assert "_apply_permissions_periodically(composition" in source


async def test_the_serve_loop_starts_the_binding_pass() -> None:
    """Read from the loop's own source, because `serve` needs a live bot to run."""
    import inspect

    from remote_agents.composition import service

    source = inspect.getsource(service._serve_with_reconciliation)
    assert "_bind_threads_periodically(composition" in source


def test_doctor_counts_a_running_fresh_session_only_until_it_is_named(tmp_path) -> None:
    import asyncio
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
    from remote_agents.adapters.agents.thread_binding import consume_nonce, mint_nonce
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.bootstrap import _unbound_sessions
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )

    database = tmp_path / "sessions.sqlite3"
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    connection = open_database(database, migrations=MIGRATIONS)
    store = SQLiteSessionStore(connection)

    def record(profile: str, state: SessionState = SessionState.RUNNING) -> SessionRecord:
        return SessionRecord(
            SessionId.new(),
            ProjectId("p"),
            ProfileId(profile),
            SessionDisplayIdentity("p", profile, "regular", 1),
            state,
            datetime.now(UTC),
        )

    fresh = record("codex")
    for each in (fresh, record("claude"), record("codex", SessionState.ENDED)):
        asyncio.run(store.save(each))
    connection.close()
    write_roster(
        roster_path(spool, "codex"),
        [RosterEntry(str(fresh.session_id), "/w", fresh.created_at)],
    )
    config = SimpleNamespace(database_path=database)
    paths = SimpleNamespace(activity_directory=spool)
    assert _unbound_sessions(config, paths) == 1
    session = str(fresh.session_id)
    thread = "01a193e7-e8c8-7272-9c5f-6ee9e7749464"
    assert consume_nonce(spool, session, mint_nonce(spool, session), thread) is None
    assert _unbound_sessions(config, paths) == 0


def test_the_service_composition_lets_the_bot_step_the_console_aside(tmp_path, monkeypatch) -> None:
    """A stop from the phone must move the console *before* it destroys the pane.

    Without this one keyword argument the bot ends the session and leaves the agent's pane to
    be killed inside the console's own window — so the console sits a pane short, sessions and
    feed stretched across the full width, until its next reload puts the projects surface back
    up to ten seconds later. `SessionService` defaults it to None and degrades silently, which
    is right for a composition with no console and is exactly why the wiring needs pinning.

    The console lock is asserted alongside it, because the two are one change: a second process
    arranging these panes is only safe while both composers name the same file, and they do
    that by both coming from `_console_composer`.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.bootstrap import _console_composer, _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    launcher = bot_boundary(composition).backend.sessions
    assert launcher._hide_in_console is not None, "a phone stop cannot move the console"
    # The same file the local surface's composer takes, or the lock excludes nothing.
    assert (
        _console_composer(home=home)._links._path
        == ProductionPaths.for_home(home).console_lock_path
    )
    # And the same keystroke locks the local surface's gateway takes (BL-056): the bot's
    # terminal types into panes too, and a lock only one process knows excludes nothing.
    assert launcher._terminal._gateway._key_lock_directory == paths.key_lock_directory


# --- One backend, composed once per process (ARCH-B1, ARCH-B2) -----------------------

_REGISTRY = """version: 1
projects:
  - path: {existing}
    name: existing
    area: infra
    enabled: true
    added: 2026-07-30
"""


_STATED_CEILING = 314_159
"""A ceiling no default could coincide with, so the wiring assertion cannot be a tautology."""


def _config_file(home, paths):
    registry = home / "projects-registry.yaml"
    registry.write_text(
        _REGISTRY.format(existing=home / "dev" / "infra" / "existing"), encoding="utf-8"
    )
    config_path = home / "config.toml"
    config_path.write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\n'
        f'registry_path = "{registry}"\n'
        f'database_path = "{paths.database_path}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n"
        # A ceiling that is nothing's default, so a test asserting it survives the wiring is
        # asserting something. With the key absent this file's `claude_context_window` was the
        # module default, and the wiring test below reduced to `[1000000] == [1000000]` --
        # replacing the whole composition with a hardcoded constant passed all 3453 tests.
        f"claude_context_window = {_STATED_CEILING}\n",
        encoding="utf-8",
    )
    return Path(config_path)


@pytest.fixture
def composed_home(tmp_path):
    root = tmp_path / "home"
    (root / "dev" / "infra" / "existing").mkdir(parents=True)
    return root


def test_compose_backend_builds_one_backend_from_the_real_helpers(
    composed_home, tmp_path, monkeypatch
):
    """Both surfaces are composed from this, so it must carry what either one drives.

    The helpers it reuses (`_local_runtime`, `_conversation_service`, `_project_creator`,
    `ProjectCatalogueProvider`) are the ones the two compositions already shared; what
    changes is that the sharing is now a named function rather than four call sites that
    happened to agree.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.backend import Backend
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.production import ProductionPaths

    # Host pairing is composed only where an agent that declares it is installed; this host
    # may have none. A stand-in keeps the wiring under test on every host.
    monkeypatch.setattr(
        "remote_agents.composition.tui.profile_pairing", lambda *_args, **_kwargs: object()
    )
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)

        assert isinstance(backend, Backend)
        assert backend.sessions is not None, "no session lifecycle use case"
        assert backend.projects is not None, "no project creation use case"
        assert backend.conversations is not None, "no resume service"
        assert ProfileId("codex") in backend.host_remote_controls, (
            "no host remote control: codex declares the capability, so a real composition "
            "must carry it, or no surface draws a row on a host that has it"
        )
        assert "existing" in {project.name for project in backend.catalogue}
        assert {str(profile.profile_id) for profile in backend.profiles} == set(AGENT_IDS)
        presets = backend.permission_presets
        by_name = {str(profile): profile for profile in presets.profiles}
        assert {str(p) for p in presets.profiles if presets.changes_live(p)} == {
            "claude",
            "codex",
            "opencode",
            "cursor-agent",
        }
        assert set(presets.live_permission_appliers) == {
            ProfileId("claude"),
            ProfileId("codex"),
            ProfileId("opencode"),
            ProfileId("cursor-agent"),
        }
        assert [choice.value for choice in presets.live_choices(ProfileId("codex"))] == [
            PermissionPreset.APPROVE_FOR_ME,
            PermissionPreset.ASK,
            PermissionPreset.FULL_ACCESS,
        ]
        assert [choice.value for choice in presets.live_choices(ProfileId("opencode"))] == [
            PermissionPreset.ASK,
            PermissionPreset.FULL_ACCESS,
        ]
        assert presets.restores_on_failure(ProfileId("codex"))
        assert not presets.restores_on_failure(ProfileId("opencode"))
        assert "inside the pane has neither" in presets.lacks(by_name["opencode"])
        assert backend.max_label_length == 40
        assert callable(backend.refresh_catalogue)
        assert "existing" in {project.name for project in backend.refresh_catalogue()}
        # The pairing screens name a session by its project, as the lists do.
        assert "existing" in {project.name for project in backend.host_pairing._use._catalogue()}
        assert backend.capture is not None
        assert backend.limits is not None
    finally:
        connection.close()


async def test_compose_backend_wires_each_agent_s_own_interrupt(composed_home, tmp_path) -> None:
    from datetime import UTC, datetime

    from remote_agents.adapters.agents.codex.turn_interrupt import CodexTurnInterrupt
    from remote_agents.adapters.agents.thread_binding import (
        consume_nonce,
        mint_nonce,
        request_binding,
    )
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = compose_backend(
        load_config(_config_file(composed_home, paths)), connection, paths
    ).sessions

    wired = {str(profile): how for profile, how in sessions._interrupts.items()}
    assert set(wired) == {"claude", "codex", "cursor-agent", "pi", "agy"}, (
        "OpenCode's is its server"
    )
    for keyed in ("claude", "cursor-agent", "pi", "agy"):
        assert wired[keyed] is sessions._terminal, "a key, on its pane"
    codex = wired["codex"]
    assert isinstance(codex, CodexTurnInterrupt)

    session, thread = SessionId.new(), "01a29f78-1ea2-7cd2-96ea-5cb1e402fe8f"
    request_binding(paths.activity_directory, str(session))
    nonce = mint_nonce(paths.activity_directory, str(session))
    assert consume_nonce(paths.activity_directory, str(session), nonce, thread) is None
    asked = []

    class Daemon:
        async def running_turn(self, thread_id):
            asked.append(thread_id)

    codex._daemon = Daemon()
    assert await codex.running_turn(session) is None
    assert asked == [thread], "the thread this service's own hooks bound"

    source = "01a29f78-0000-7cd2-96ea-5cb1e402fe8f"
    resumed = SessionRecord(
        SessionId.new(),
        ProjectId("existing"),
        ProfileId("codex"),
        SessionDisplayIdentity("Existing", "codex", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
        resume_profile_id=ProfileId("codex"),
        resume_source_id=source,
    )
    await sessions._store.save(resumed)
    assert await codex.running_turn(resumed.session_id) is None
    connection.close()
    assert asked == [thread, source], "a resumed session is bound to no thread but its own"


def test_both_surfaces_read_where_a_session_runs_from_the_servers_the_launch_used(
    composed_home, tmp_path, monkeypatch
):
    """Composed for real, with only the probe of installed programs replaced."""
    from types import SimpleNamespace

    import remote_agents.composition.tui as composition
    from remote_agents.adapters.agents.opencode.shared import binding_path
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId, SessionId
    from remote_agents.domain.profiles import ProfileCompatibility
    from remote_agents.production import ProductionPaths

    monkeypatch.setattr(
        composition,
        "probe_profiles",
        lambda definitions, resolve: tuple(
            ProfileCompatibility(item.profile_id, True, "opencode v2.5.1", "available", None)
            for item in definitions
        ),
    )
    monkeypatch.setattr(
        composition,
        "_resolve_profile_executable",
        lambda executable, home: Path(f"/tools/{executable}"),
    )
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        runtime = composition._local_runtime(
            config,
            paths,
            {},
            provider_descriptors(),
            folder_for=SessionFolders({}, None).folder_for,
        )
        backend = compose_backend(config, connection, paths, runtime=runtime)
        engines = runtime.servers["opencode"]
        # Told, not guessed: each engine has a fallback of its own.
        assert engines.private.activity_directory == paths.activity_directory
        assert engines.shared.activity_directory == paths.activity_directory

        session = SessionId.new()
        record = SimpleNamespace(session_id=session, profile_id=ProfileId("opencode"))
        assert backend.shared_server(record) is None
        binding = binding_path(paths.state_directory, session)
        binding.parent.mkdir(mode=0o700, parents=True)
        binding.write_text("{}", encoding="utf-8")
        assert backend.shared_server(record) is True
        other = SimpleNamespace(session_id=session, profile_id=ProfileId("claude"))
        assert backend.shared_server(other) is None
        # Reconnect closes a pane, so it has to hold the locks the stops hold.
        assert backend.pane_reconnect._locks is backend.sessions._locks
        assert set(backend.pane_reconnect._controls) == {ProfileId("opencode")}
        # A turn that is over may have left a subagent at work, so neither engine is let go then.
        control = backend.pane_reconnect._controls[ProfileId("opencode")]
        assert engines.private.busy == engines.shared.busy == control.at_work
        # A host action counts the sessions on the servers the launches use, and asks each one.
        counted = backend.host_pairing._use
        assert counted._servers["opencode"] is engines
        assert counted._controls[ProfileId("opencode")] is control
    finally:
        connection.close()


async def test_compose_backend_reads_a_grok_session_s_context_off_its_pane(
    composed_home, tmp_path, monkeypatch
):
    """Without this seam every other context test passes and no surface draws a Grok bar."""
    from datetime import UTC, datetime

    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.composition import tui as composition
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.ports.agent_usage import AgentUsage, ContextWindow
    from remote_agents.production import ProductionPaths

    monkeypatch.setattr(composition, "probe_profiles", lambda definitions, resolve: ())
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        runtime = composition._local_runtime(
            config,
            paths,
            {},
            provider_descriptors(),
            folder_for=SessionFolders({}, None).folder_for,
        )
        drawn: list[ContextWindow | None] = [ContextWindow(17_000, 256_000), None, None]

        async def look(_session_id):
            return drawn.pop(0)

        monkeypatch.setattr(runtime.terminal, "screen_context", look)
        backend = compose_backend(config, connection, paths, runtime=runtime)
        record = SessionRecord(
            SessionId.new(),
            ProjectId("opaque-editor"),
            ProfileId("cursor-agent"),
            SessionDisplayIdentity("opaque-editor", "cursor-agent", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        await SQLiteSessionStore(connection).save(record)
        marks = FileConversationMarks(paths.activity_directory)
        paths.activity_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        assert marks.record(str(record.session_id), "conversation-one")

        first = await backend.usage(record.session_id)
        covered = await backend.usage(record.session_id)
        assert marks.record(str(record.session_id), "conversation-two")
        new = await backend.usage(record.session_id)

        assert first.context.used_tokens == 17_000 and first.context.seen_at is not None
        assert covered.context == first.context
        assert new == AgentUsage(awaits_screen=True)
    finally:
        connection.close()


async def test_compose_backend_wires_the_worktree_offer_through_the_real_parts(
    composed_home, tmp_path, monkeypatch
):
    """BL-116: the offer reaches a surface only through this seam. Without it every surface
    test passes against a double while a real process never offers the mode."""
    import subprocess
    from datetime import UTC, datetime

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend, worktree_parts
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("HOME", str(composed_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(composed_home / ".config"))
    project = composed_home / "dev" / "infra" / "existing"
    subprocess.run(["git", "init", "-q", "--template=", str(project)], check=True, timeout=30)
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths, worktrees=worktree_parts(connection))
        bare = compose_backend(config, connection, paths)
        project_id = ProjectId(
            next(item.opaque_id for item in backend.catalogue if item.name == "existing")
        )
        assert not await backend.sessions.worktree_offered(project_id)

        await backend.sessions._store.save(
            SessionRecord(
                SessionId.new(),
                project_id,
                ProfileId("codex"),
                SessionDisplayIdentity("existing", "codex", "regular", 1),
                SessionState.RUNNING,
                datetime(2026, 10, 10, tzinfo=UTC),
            )
        )

        assert await backend.sessions.worktree_offered(project_id)
        assert not await bare.sessions.worktree_offered(project_id), "no parts, no offer"
    finally:
        connection.close()


def test_compose_backend_shares_one_codex_lock_between_launches_and_toggles(
    composed_home, tmp_path
):
    """BL-037: the guard Codex's launches hold is the one its Remote Control toggles hold, on
    the machine's one lock file, and no other agent's launches take it."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)

        guards = backend.sessions._daemon_guards
        assert {str(profile) for profile in guards} == {"codex"}
        shared = backend.host_remote_controls[ProfileId("codex")]._guard
        assert shared is not None
        assert all(guard is shared for guard in guards.values())
        assert shared._path == paths.codex_launch_lock_path
        # The bot and the console are two processes, and this file is all that keeps them apart.
        antigravity = backend.host_remote_controls[ProfileId("agy")].spec.control
        assert antigravity._lock == paths.agy_remote_control_lock_path
    finally:
        connection.close()


def test_compose_backend_wires_the_stored_default_to_the_launches_it_governs(
    composed_home, tmp_path
):
    """The root connects Claude's stored default to the launches it decides, and to nothing else.

    Three things, each of which has a failure mode worth naming. The mapping is keyed by the
    profile id of each descriptor that declares a `remote_control_default` (ARCH-10), so a
    provider id never has to be written down outside its package
    (`test_a_provider_lives_in_one_package` refuses that). The key set is exactly `claude`,
    so a codex launch cannot pick up a flag decided by
    a file that says nothing about codex. And it is the **same instance** the Settings rows
    draw from, so the row the owner pressed and the launch that reads it cannot be two readers
    of one file that disagree.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)

        governed = backend.sessions._remote_control_defaults
        from remote_agents.adapters.agents.registry import provider_descriptors

        declaring = {
            d.profile_id for d in provider_descriptors() if d.remote_control_default is not None
        }
        assert set(governed) == declaring, (
            "the root must take the governed set from the descriptors rather than naming a profile"
        )
        assert {str(profile) for profile in governed} == {"claude", "agy"}
        assert (
            governed[ProfileId("claude")]
            is backend.remote_control_defaults[ProfileId("claude")].port
        ), (
            "the Settings row and the launch must read one instance, or a cached read can "
            "drift from a written one"
        )
    finally:
        connection.close()


def test_compose_backend_opens_no_connection_of_its_own(composed_home, tmp_path):
    """ARCH-B2: the connection strategy is the caller's, and DEC-035 depends on it.

    `serve` holds one connection for the life of the process; a surface holds one only for
    the duration of a single store operation (`LeasedConnection`). If `compose_backend`
    opened its own, a surface would acquire a handle it never agreed to hold, and the
    guarantee the README states in those words would be false. Proven by handing it a
    connection and asserting the backend uses that object.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)
        store = backend.sessions._store  # noqa: SLF001 -- proving which handle it holds
        assert store._connection is connection, (  # noqa: SLF001
            "compose_backend must use the connection it was given, never open one"
        )
    finally:
        connection.close()


async def test_a_leased_backend_holds_no_handle_between_operations(composed_home, tmp_path):
    """DEC-035, the half a surface must keep: the handle lasts one store operation.

    The local surface is long-lived beside attached sessions, so what replaced the old
    exec-away contract is this narrower guarantee — and the README states it in those
    words. A `compose_backend` that opened or cached a connection would falsify it silently,
    because every test above would still pass: the backend would work, it would simply be
    holding something it promised not to.
    """
    from remote_agents.adapters.sqlite.database import leased_connection, open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    database = tmp_path / "sessions.sqlite3"
    open_database(database).close()

    lease = leased_connection(database)
    backend = compose_backend(config, lease, paths)
    # Identity first, and it is the load-bearing half. Without it the two `_held`
    # assertions below are vacuous: they would still pass if `compose_backend` special-cased
    # a LeasedConnection and opened a real one instead, because nothing would then touch
    # `lease` at all. That is precisely the DEC-035 regression this task guards.
    assert backend.sessions._store._connection is lease, (  # noqa: SLF001
        "the backend is not using the lease it was given"
    )
    assert lease._held is None, "composing alone acquired a handle"  # noqa: SLF001

    await backend.sessions.list_sessions()

    assert lease._held is None, (  # noqa: SLF001
        "the surface kept a database handle between store operations (DEC-035)"
    )


async def test_a_long_lived_backend_keeps_the_one_handle_it_was_given(composed_home, tmp_path):
    """The other half: the serve composition's connection is not re-opened per operation.

    The store cannot tell which composition it is running under, and that is the point —
    the strategy lives entirely in what the caller hands to `compose_backend`.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)

        await backend.sessions.list_sessions()
        assert backend.sessions._store._connection is connection  # noqa: SLF001
        await backend.sessions.list_sessions()
        assert backend.sessions._store._connection is connection, (  # noqa: SLF001
            "the serve composition's one long-lived connection was replaced"
        )
    finally:
        connection.close()


def test_both_compositions_wire_hide_in_console_from_their_own_composers(
    composed_home, tmp_path, monkeypatch
):
    """ARCH-B3, as corrected at the Stage 1 gate.

    The plan originally said `hide_in_console` is the surface's alone. It is not, and has
    not been since the console-lock work: the bot builds a composer too, so a stop issued
    from the phone steps the console aside before destroying the pane. The asymmetry is in
    what each composer may do -- the surface's builds and arranges the console, the bot's is
    hide-only and never calls `ensure` -- not in who has one.

    Pinned because a `Backend` shared by both processes is exactly the change that would
    tempt someone to give them one composer, and the bot must never gain `ensure`: it would
    build the owner's console from a process that has no window in it.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.bootstrap import _private_boundary, local_context
    from remote_agents.config import load_config, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "1:aa")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "7")
    monkeypatch.delenv("TMUX", raising=False)

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
        context = local_context(config, connection, paths)

        assert bot_boundary(composition).backend.sessions._hide_in_console is not None, (  # noqa: SLF001
            "the bot lost its hide-only composer; a phone stop would leave the console "
            "a pane short until the next sync"
        )
        # Not console-hosted here ($TMUX unset), so the surface wires none -- which is the
        # other half of the same rule: the surface's composer is conditional on hosting.
        assert context.backend.sessions._hide_in_console is None  # noqa: SLF001
    finally:
        connection.close()


def test_the_reconciler_and_the_backend_share_one_lock_map(composed_home, tmp_path, monkeypatch):
    """DEC-030, and it was a production incident, not a theory.

    The reconciler runs on a timer beside the service and writes `record_event` directly,
    so without a lock in common it overwrites the state of a session whose graceful stop is
    between its own two writes -- the InvalidTransition crashes. Constructing two
    `SessionLocks` here would type-check, run, and fix nothing, which is exactly why this is
    pinned rather than left to the comment beside it.

    Pinned *now* because the refactor put one more layer of indirection between the
    `SessionLocks()` call and the service: the locks reach `backend.sessions` through
    `compose_backend`, so a future edit to its default handling (`locks or SessionLocks()`
    lives inside `SessionService`) could hand the backend a private map while the reconciler
    keeps the shared one, and nothing would fail.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import load_config, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "1:aa")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "7")

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )

        assert bot_boundary(composition).backend.sessions._locks is composition.reconciler._locks, (  # noqa: SLF001
            "the service and the reconciler hold different lock maps (DEC-030)"
        )
    finally:
        connection.close()


def test_the_bot_is_offered_the_narrowed_profiles_not_the_domain_ones(
    composed_home, tmp_path, monkeypatch
):
    """The bot is handed the narrowed type, never the domain record.

    **This pin has outlived the bug it was written for, and now guards the repair.** It was
    written when `Backend.profiles` carried the domain `ProfileCompatibility`, whose `reason`
    field answers two questions at once, and when each surface narrowed that separately with a
    type that read any reason as blocking. Back then `profiles=backend.profiles` was the
    plausible-looking line that would have taken the local surface down on a probe that merely
    timed out, and this asserted nobody had written it.

    Sub-plan 4 made that line the correct one. `composition.backend._narrow_profiles`
    narrows once, into
    `application.profiles.ProfileAvailability`, and both surfaces read `Backend.profiles` --
    so what this now asserts is that the narrowing still happens *before* the boundary, and
    that a future edit cannot quietly put the domain tuple back on the field. The assertion is
    unchanged; only which direction it is guarding is.
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.profiles import ProfileAvailability
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import load_config, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "1:aa")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "7")

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )

        assert bot_boundary(composition).profiles, "the wizard was offered no profiles at all"
        for profile in bot_boundary(composition).profiles:
            assert isinstance(profile, ProfileAvailability), (
                "the bot was handed the domain ProfileCompatibility rather than the one "
                "narrowing both surfaces share -- see Backend.profiles"
            )
    finally:
        connection.close()


def test_compose_backend_builds_one_set_of_provider_readers(composed_home, tmp_path, monkeypatch):
    """DEC-046, asserted rather than asserted-about.

    The sibling test above carried a comment claiming the session read and the account read
    share their provider readers, while asserting only that `limits` was non-None -- which
    stayed green when `compose_backend` was mutated to build two sets. A comment is not a
    check, and the property it named is the one DEC-046 is about: a host should probe for
    provider files once per process, not once per capability.
    """
    from remote_agents.adapters.agents import registry as registry_module
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    built = []

    class _Counted(registry_module.ProfileUsageReaders):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr("remote_agents.adapters.agents.registry.ProfileUsageReaders", _Counted)

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)

        assert len(built) == 1, f"composed {len(built)} reader sets, not one"
        assert backend.usage is not None and backend.limits is not None
    finally:
        connection.close()


def test_compose_backend_hands_the_readers_the_declared_ceiling(
    composed_home, tmp_path, monkeypatch
):
    """The owner's number has to survive the whole way to the reader, or it renders nothing.

    Wired here rather than read by the adapter, because `config` is where the declaration lives
    and the composition root is the one place allowed to know both. A ceiling that stopped at
    the config would leave every Claude row a bare count while the owner believed they had
    stated one -- a failure with no error to notice.
    """
    from remote_agents.adapters.agents import registry as registry_module
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    seen = []

    class _Recording(registry_module.ClaudeUsageReader):
        def __init__(self, **passed):
            # `**passed` rather than a copied signature: a double that restates the real one
            # goes stale the moment an argument is added, and fails with a TypeError that reads
            # like a product bug rather than a test that was not updated.
            seen.append(passed)
            super().__init__(**passed)

    monkeypatch.setattr("remote_agents.adapters.agents.claude.ClaudeUsageReader", _Recording)

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        compose_backend(config, connection, paths)
        records = seen[0].pop("telemetry")
        assert records._directory == paths.activity_directory / "telemetry"

        # Against the literal as well as the config, so this cannot pass by both sides being
        # the same default.
        assert seen == [
            {
                "context_window": _STATED_CEILING,
                "context_window_stated": True,
                "limits_path": paths.claude_limits_path,
                "context_directory": paths.claude_context_directory,
            }
        ]
        assert config.claude_context_window == _STATED_CEILING
    finally:
        connection.close()


def test_an_unstated_ceiling_never_reaches_the_reader(composed_home, tmp_path, monkeypatch):
    """A host that declared nothing gets no ceiling, and so no percentage against one.

    Passing the default unconditionally made `ClaudeUsageReader`'s bare-count path unreachable
    in production, so every Claude row on such a host rendered a percentage against this
    project's assumption. On a 200k plan that reads 68% for a context 340% full, with no tell on
    either surface -- which is the invented number DEC-061 forbids, arriving through the config
    layer rather than through the reader.
    """
    from remote_agents.adapters.agents import registry as registry_module
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    seen = []

    class _Recording(registry_module.ClaudeUsageReader):
        def __init__(self, **passed):
            seen.append(passed)
            super().__init__(**passed)

    monkeypatch.setattr("remote_agents.adapters.agents.claude.ClaudeUsageReader", _Recording)

    paths = ProductionPaths.for_home(composed_home)
    config_path = _config_file(composed_home, paths)
    # The deployed shape: every other key, and no ceiling.
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            f"claude_context_window = {_STATED_CEILING}\n", ""
        ),
        encoding="utf-8",
    )
    config = load_config(config_path)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        compose_backend(config, connection, paths)
        records = seen[0].pop("telemetry")
        assert records._directory == paths.activity_directory / "telemetry"

        assert config.claude_context_window_stated is False
        assert seen == [
            {
                "context_window": None,
                "context_window_stated": False,
                "limits_path": paths.claude_limits_path,
                "context_directory": paths.claude_context_directory,
            }
        ]
    finally:
        connection.close()


async def test_the_composition_names_the_watcher_for_what_it_watches() -> None:
    """The composition no longer offers a field, a coroutine or a log line about pane quiet.

    Named here rather than left to the grep in the Stage 1 gate because the failure this
    prevents is not a stale identifier: `ServiceComposition` is constructed positionally in
    seven places, so a field that keeps a retired name is the thing a reader consults to find
    out what the service does, and it would go on describing a digest watch that was deleted.
    The coroutine pair is the same argument one level down -- `_watch_quiet_once` is what an
    operator greps for when the activity pass misbehaves.
    """
    from dataclasses import fields

    from remote_agents.composition import service

    names = {field.name for field in fields(service.ServiceComposition)}
    assert "approval_watcher" in names
    assert "quiet_watcher" not in names
    assert not hasattr(service, "_watch_quiet_once")
    assert not hasattr(service, "_watch_quiet_periodically")
    assert hasattr(service, "_watch_activity_once")
    assert hasattr(service, "_watch_activity_periodically")


async def test_a_claude_only_host_still_runs_its_activity_pass_with_no_watcher() -> None:
    """The pass is gated on *either* source, and a spool alone has to be enough.

    A host running only Claude sessions has no pane anything can observe -- `UNOBSERVED` and
    `HOOK_EXCLUSIVE` are both skipped by the narrowed watcher -- and a spool full of what those
    sessions reported. Gating the periodic task on the watcher would deliver none of it.
    """
    import inspect

    from remote_agents.composition import service

    source = inspect.getsource(service._serve_with_reconciliation)
    assert "composition.approval_watcher is not None or composition.activity_directory" in source


def test_a_registry_declaring_no_host_remote_control_composes_none():
    """Absence is representable, because a host whose providers wire none must say so.

    The mirror of the assertion above: an empty mapping is what a frontend reads to draw no row
    at all (DEC-061/067), so a composition that could not produce one would make that branch dead.
    """
    from remote_agents.composition.backend import _host_remote_controls
    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.provider_descriptor import ProviderDescriptor

    # `glyph` is required identity, and irrelevant here: these fixtures exercise the
    # host-toggle fold, which reads `remote_control` alone. A stand-in keeps the fixture
    # about its own subject rather than restating marks the verticals own.
    barren = (
        ProviderDescriptor(ProfileId("claude"), glyph="?", name="claude"),
        ProviderDescriptor(ProfileId("opencode"), glyph="?", name="opencode"),
    )
    assert _host_remote_controls(barren, store=object(), locks=object()) == {}


def test_each_declarer_gets_its_own_switch_in_registry_order():
    """Two owners compose, each with its own service. The launch guard goes only to one whose
    launches share its daemon (BL-037)."""
    from remote_agents.composition.backend import _host_remote_controls
    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.provider_descriptor import ProviderDescriptor

    guard = object()
    guarded = host_spec(object(), title="One", launches_share_daemon=True)
    alone = host_spec(object(), title="Two")
    switches = _host_remote_controls(
        (
            ProviderDescriptor(ProfileId("codex"), glyph="?", name="c", remote_control=guarded),
            ProviderDescriptor(ProfileId("opencode"), glyph="?", name="o"),
            ProviderDescriptor(ProfileId("agy"), glyph="?", name="a", remote_control=alone),
        ),
        store=object(),
        locks=object(),
        guard=guard,
    )
    assert [str(profile) for profile in switches] == ["codex", "agy"]
    assert [switch.spec for switch in switches.values()] == [guarded, alone]
    assert [switch._guard for switch in switches.values()] == [guard, None]


async def test_shutdown_closes_every_switch_within_one_close_timeout(monkeypatch):
    """The unit's stop budget counts this step once, however many agents declare a switch; and
    one that hangs or fails does not leave the next one's child unreclaimed."""
    import asyncio
    import time
    from types import SimpleNamespace

    from remote_agents.composition import service as service_module

    monkeypatch.setattr(service_module, "CLOSE_TIMEOUT_SECONDS", 0.2)
    closed: list[str] = []

    class _Hangs:
        async def aclose(self) -> None:
            await asyncio.sleep(60)

    class _Fails:
        async def aclose(self) -> None:
            raise RuntimeError("gone")

    class _Closes:
        async def aclose(self) -> None:
            closed.append("closed")

    switches = {"one": _Hangs(), "two": _Hangs(), "three": _Fails(), "four": _Closes()}
    backend = SimpleNamespace(host_remote_controls=switches)
    started = time.monotonic()
    await service_module._close_host_remote_controls(SimpleNamespace(backend=backend))
    assert time.monotonic() - started < 0.35
    assert closed == ["closed"]


async def test_a_start_ends_what_every_switch_left_and_one_that_fails_stops_nothing(caplog):
    """BL-209: a service killed during a press leaves its pane; only the next start can end it."""
    from types import SimpleNamespace

    from remote_agents.application.host_remote_control import HostRemoteControlService
    from remote_agents.composition import service as service_module

    ended: list[str] = []

    class _Fails:
        async def end_leftover(self) -> bool:
            raise RuntimeError("gone")

    class _Ends:
        async def end_leftover(self) -> bool:
            ended.append("ended")
            return True

    switches = {
        name: HostRemoteControlService(host_spec(control, title=name), object(), object())
        for name, control in (("one", _Fails()), ("two", object()), ("three", _Ends()))
    }
    backend = SimpleNamespace(host_remote_controls=switches)
    await service_module._end_leftover_controls(SimpleNamespace(backend=backend))
    await service_module._end_leftover_controls(SimpleNamespace(backend=None))
    assert ended == ["ended"]


async def test_the_serve_loop_ends_leftovers_beside_polling(tmp_path: Path, monkeypatch) -> None:
    """A press in the console can hold the change lock for half a minute: the bot answers
    meanwhile, and a stop does not wait for it."""
    import asyncio

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.composition import service as service_module
    from remote_agents.composition.service import _serve_with_reconciliation
    from remote_agents.config import TelegramSecrets

    events: list[str] = []

    async def waits(_composition) -> None:
        events.append("waiting for the lock")
        try:
            await asyncio.sleep(3600)
        finally:
            events.append("let go")

    monkeypatch.setattr(service_module, "_end_leftover_controls", waits)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition, _pass = _held_launch_composition(
            store, SessionLocks(), asyncio.Event(), asyncio.Event()
        )

        async def poll(secrets, boundary) -> None:
            await asyncio.sleep(0)
            events.append("polling")

        served_one = served(
            dataclasses.replace(composition, schedule_pass=None),
            poll,
            secrets=TelegramSecrets("token", 7, 11),
        )
        await asyncio.wait_for(_serve_with_reconciliation(served_one, 3600), 10)
    finally:
        connection.close()
    assert events == ["waiting for the lock", "polling", "let go"]


async def test_the_host_toggle_is_drained_by_the_same_locks_as_the_session_service():
    """The composition's claim that both use cases share one drain, made checkable.

    `compose_backend` passes one `SessionLocks` to `SessionService` and to the host toggle so
    that a daemon enable in flight is counted by the same drain that finishes a stop. Nothing
    asserted that before: handing the host service a fresh `SessionLocks()` passed every test
    in this suite while quietly giving the process two drains, neither covering the other.
    """
    import asyncio

    from remote_agents.application.host_remote_control import HostRemoteControlCommand
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.composition.backend import _host_remote_controls
    from remote_agents.domain.models import ProfileId
    from remote_agents.domain.remote_control import (
        HostConnection,
        HostRemoteControlStatus,
        RemoteControlState,
    )
    from remote_agents.ports.provider_descriptor import ProviderDescriptor

    gate = asyncio.Event()

    class BlockingControl:
        async def set_state(self, desired):
            await gate.wait()
            return HostRemoteControlStatus.observed(
                HostConnection.CONNECTED, server_name="Paisleys-Blender"
            )

    class Store:
        async def claim_idempotency_key(self, key):
            return True

    locks = SessionLocks()
    (service,) = _host_remote_controls(
        (
            ProviderDescriptor(
                ProfileId("codex"),
                glyph="?",
                name="codex",
                remote_control=host_spec(BlockingControl()),
            ),
        ),
        store=Store(),
        locks=locks,
    ).values()

    task = asyncio.create_task(
        service.set_state(HostRemoteControlCommand(RemoteControlState.ACTIVE, "key-1"))
    )
    await asyncio.sleep(0)
    drain = asyncio.create_task(locks.drain())
    await asyncio.sleep(0)

    assert not drain.done(), (
        "the drain finished while a host toggle was open, so the composition handed the "
        "host use case a lock set the session service does not share"
    )
    gate.set()
    await task
    await drain


# --- the usage readers are closed at shutdown (sub-plan 01, Task 1.4) ------------------------


def test_compose_backend_wires_the_codex_account_reader_and_its_close(composed_home, tmp_path):
    """The descriptor's usage is the account reader, and the backend can let its child go."""
    from remote_agents.adapters.agents.codex.account_limits import CodexAccountLimitsReader
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.production import ProductionPaths

    codex = next(d for d in provider_descriptors() if d.profile_id == ProfileId("codex"))
    assert isinstance(codex.usage, CodexAccountLimitsReader)

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)
        assert backend.close_usage_readers is not None
    finally:
        connection.close()


async def test_service_shutdown_reports_usage_closed_within_the_bounded_timeout(
    tmp_path: Path, monkeypatch
) -> None:
    """The same `finally` that reclaims the host control reclaims the usage readers' child.

    Bounded for the reason that close is: an unbounded await on the way out turns
    `systemctl stop` into a hang, and the child it was reclaiming is orphaned anyway.
    """
    from backends import backend_for

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.reconcile import ReconciliationService
    from remote_agents.composition import service as service_module
    from remote_agents.composition.service import ServiceComposition, _serve_with_reconciliation
    from remote_agents.config import TelegramSecrets

    events: list[str] = []

    async def close() -> None:
        events.append("usage-closed")

    async def hanging_close() -> None:
        await asyncio.sleep(3600)

    async def poll(secrets, boundary) -> None:
        events.append("polling")

    class _Terminal:
        async def managed_observations(self) -> tuple:
            return ()

        async def sweep_servers(self, live) -> None:  # noqa: ANN001 - test double
            return None

    def composition(close_usage_readers):
        boundary = build_private_bot(
            7, 11, backend=backend_for(close_usage_readers=close_usage_readers)
        )
        return ServiceComposition(
            channels_over(boundary),
            _Terminal(),
            ReconciliationService(store),
            backend=boundary.backend,
        )

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        secrets = TelegramSecrets("token", 7, 11)
        await _serve_with_reconciliation(served(composition(close), poll, secrets=secrets), 3600)
        assert events == ["polling", "usage-closed"]

        monkeypatch.setattr(service_module, "CLOSE_TIMEOUT_SECONDS", 0.05)
        await asyncio.wait_for(
            _serve_with_reconciliation(
                served(composition(hanging_close), poll, secrets=secrets), 3600
            ),
            timeout=5,
        )
    finally:
        connection.close()


async def test_the_tui_reports_usage_closed_when_it_unmounts(tmp_path: Path) -> None:
    """The terminal has no `finally`; its app closes the readers as it unmounts."""
    from backends import backend_for
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.services import SessionService

    closed: list[bool] = []

    async def close() -> None:
        closed.append(True)

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = TuiContext(
            backend=backend_for(
                sessions=SessionService(SQLiteSessionStore(connection), FakeTerminal()),
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=lambda: (),
                close_usage_readers=close,
            ),
            profiles=(),
            attach_argv=lambda session_id: (),
        )
        app = RemoteAgentsTui(context)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert closed == [], "not closed while the surface is up"
        assert closed == [True]
    finally:
        connection.close()


async def test_the_tui_gives_up_on_a_close_that_hangs_and_still_unmounts(
    tmp_path: Path, monkeypatch
) -> None:
    """Bounded like the service's: a pane must not be kept from exiting by a wedged child."""
    from backends import backend_for
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tui import app as app_module
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.services import SessionService

    monkeypatch.setattr(app_module, "CLOSE_TIMEOUT_SECONDS", 0.05)

    async def hanging_close() -> None:
        await asyncio.sleep(3600)

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = TuiContext(
            backend=backend_for(
                sessions=SessionService(SQLiteSessionStore(connection), FakeTerminal()),
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=lambda: (),
                close_usage_readers=hanging_close,
            ),
            profiles=(),
            attach_argv=lambda session_id: (),
        )
        app = RemoteAgentsTui(context)

        async def leave() -> None:
            async with app.run_test() as pilot:
                await pilot.pause()

        await asyncio.wait_for(leave(), timeout=10)
    finally:
        connection.close()


async def test_compose_backend_reads_claude_limits_from_the_hop_file_under_the_state_directory(
    composed_home, tmp_path
):
    """The path the reader is handed is the one the hop writes to: `ProductionPaths` says both."""
    import json
    import time

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    paths.ensure_directories()
    now = time.time()
    paths.claude_limits_path.write_text(
        json.dumps(
            {
                "rate_limits": {
                    "five_hour": {"used_percentage": 12.5, "resets_at": int(now) + 3600},
                    "seven_day": {"used_percentage": 40, "resets_at": int(now) + 86400},
                },
                "recorded_at": now,
            }
        ),
        encoding="utf-8",
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)
        assert backend.limits is not None
        claude = next(e for e in await backend.limits() if e.profile_id == ProfileId("claude"))
        assert [(w.label, w.used_percent) for w in claude.windows] == [("5h", 12.5), ("week", 40.0)]
        assert claude.stale_source == "status line"
        await backend.close_usage_readers()
    finally:
        connection.close()


async def test_a_composition_predating_the_limits_watch_still_constructs(tmp_path: Path) -> None:
    """The fourth loop is additive: every composition written before it keeps working.

    `ServiceComposition` is constructed positionally in places, so a field added anywhere but
    the end with anything but a default would break callers that never mentioned it. This
    asserts it on the shape rather than on the convention: the three positional arguments every
    composition has always passed still build one, and with no notifier there is no watch to
    clock.

    No early-reset watch is also the production answer on a host whose providers publish no
    limits, so this is not only a compatibility check — it is the no-watch path (DEC-097 is
    bot-only, and `Backend.limits` is what the boundary gates on).
    """
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.reconcile import ReconciliationService
    from remote_agents.composition.service import ServiceComposition

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            FakeTerminal(),  # type: ignore[arg-type]
            ReconciliationService(SQLiteSessionStore(connection)),
        )
        # The watches moved into the channel (ARCH-08): a bot built with no limits read and no
        # trust store offers neither, and a composition naming no backend has none.
        names = {watch.name for watch in composition.channels.watches()}
        assert not names & {"trust", "early reset"}, names
        assert composition.backend is None
    finally:
        connection.close()


def _held_launch_composition(store, locks, held: asyncio.Event, started: asyncio.Event):
    """A `serve` composition whose schedule pass launches through a terminal held open.

    The launch runs *inside* a periodic task, which is the shape that matters: cancelling the
    passes before draining would cancel it mid-launch, and only the drain order lets it finish.
    The real `SessionLocks` and `SessionService` carry the gate; only the terminal is faked.
    """
    from backends import backend_for
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.reconcile import ReconciliationService
    from remote_agents.application.services import SessionService
    from remote_agents.composition.service import ServiceComposition
    from remote_agents.domain.models import ProfileId, ProjectId

    class _HeldTerminal(FakeTerminal):
        async def launch(self, *arguments, **keywords):
            started.set()
            await held.wait()
            return await super().launch(*arguments, **keywords)

        async def managed_observations(self) -> tuple:
            return ()

        async def sweep_servers(self, live) -> None:  # noqa: ANN001 - test double
            return None

    terminal = _HeldTerminal()
    sessions = SessionService(store, terminal, locks=locks)

    class _SchedulePass:
        def __init__(self) -> None:
            self.fired = 0
            self.outcomes: list[object] = []

        async def run(self):
            self.fired += 1
            command = LaunchCommand(ProjectId("p"), ProfileId("claude"), f"sched-{self.fired}")
            self.outcomes.append(await sessions.launch(command))
            return ()

    schedule_pass = _SchedulePass()
    boundary = build_private_bot(7, 11, backend=backend_for())
    composition = ServiceComposition(
        channels_over(boundary),
        terminal,
        ReconciliationService(store),
        schedule_pass=schedule_pass,
        drain=locks.drain,
        backend=boundary.backend,
    )
    return composition, schedule_pass


async def test_shutdown_finishes_an_operation_in_flight_before_cancelling_the_passes(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """BL-130: `serve` used to cancel its passes first, so a launch a pass had started was cut
    off part-way. The drain now runs first, closes the gate and waits for it to finish."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.composition import service as service_module
    from remote_agents.composition.service import _serve_with_reconciliation
    from remote_agents.config import TelegramSecrets
    from remote_agents.domain.models import SessionState

    monkeypatch.setattr(service_module, "_SCHEDULE_POLL_SECONDS", 0.0)
    held, started = asyncio.Event(), asyncio.Event()
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition, schedule_pass = _held_launch_composition(store, SessionLocks(), held, started)

        async def poll(secrets, boundary) -> None:
            await started.wait()
            asyncio.get_running_loop().call_later(0.1, held.set)

        with caplog.at_level("DEBUG", logger=service_module.__name__):
            await asyncio.wait_for(
                _serve_with_reconciliation(
                    served(composition, poll, secrets=TelegramSecrets("token", 7, 11)), 3600
                ),
                timeout=5,
            )

        assert len(schedule_pass.outcomes) == 1, "the held launch was cancelled, not finished"
        (record,) = await store.list()
        assert record.state is SessionState.RUNNING
        # Passes that ran during the drain met the closed gate: told quietly, not as failures.
        assert not [r for r in caplog.records if r.levelname == "ERROR"], caplog.text
    finally:
        connection.close()


async def test_shutdown_abandons_a_wedged_operation_after_the_drain_bound(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """The drain is bounded: an operation that never finishes costs `DRAIN_TIMEOUT_SECONDS`
    and one warning, then shutdown goes on as before -- `systemctl stop` must not hang."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.reconcile import SessionLocks
    from remote_agents.composition import service as service_module
    from remote_agents.composition.service import _serve_with_reconciliation
    from remote_agents.config import TelegramSecrets

    monkeypatch.setattr(service_module, "_SCHEDULE_POLL_SECONDS", 0.0)
    monkeypatch.setattr(service_module, "DRAIN_TIMEOUT_SECONDS", 0.05)
    held, started = asyncio.Event(), asyncio.Event()  # never released
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        composition, schedule_pass = _held_launch_composition(store, SessionLocks(), held, started)

        async def poll(secrets, boundary) -> None:
            await started.wait()

        with caplog.at_level("WARNING", logger=service_module.__name__):
            await asyncio.wait_for(
                _serve_with_reconciliation(
                    served(composition, poll, secrets=TelegramSecrets("token", 7, 11)), 3600
                ),
                timeout=5,
            )

        assert schedule_pass.outcomes == [], "the wedged launch cannot have finished"
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert any("0.05" in w and "drain" in w for w in warnings), warnings
    finally:
        connection.close()


async def test_shutdown_abandons_an_enable_holding_the_codex_lock_after_the_drain_bound(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """BL-130 meets BL-037: a Remote Control change holds the Codex lock and runs inside the
    drained gate. One that never finishes costs the drain bound, like any wedged operation."""
    from backends import backend_for
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.agents.codex.launch_lock import CodexLaunchLock
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.host_remote_control import (
        HostRemoteControlCommand,
        HostRemoteControlService,
    )
    from remote_agents.application.reconcile import ReconciliationService, SessionLocks
    from remote_agents.composition import service as service_module
    from remote_agents.composition.service import ServiceComposition, _serve_with_reconciliation
    from remote_agents.config import TelegramSecrets
    from remote_agents.domain.remote_control import RemoteControlState

    monkeypatch.setattr(service_module, "DRAIN_TIMEOUT_SECONDS", 0.05)
    entered, held = asyncio.Event(), asyncio.Event()  # never released

    class _WedgedControl:
        async def set_state(self, desired):
            entered.set()
            await held.wait()

    class _Terminal(FakeTerminal):
        async def managed_observations(self) -> tuple:
            return ()

        async def sweep_servers(self, live) -> None:  # noqa: ANN001 - test double
            return None

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        locks = SessionLocks()
        lock = CodexLaunchLock(tmp_path / "codex-launch.lock")
        toggles = HostRemoteControlService(host_spec(_WedgedControl()), store, locks, guard=lock)
        terminal = _Terminal()
        composition = ServiceComposition(
            channels_over(build_private_bot(7, 11, backend=backend_for())),
            terminal,
            ReconciliationService(store),
            drain=locks.drain,
        )
        enabling: list[asyncio.Task] = []

        async def poll(secrets, boundary) -> None:
            enabling.append(
                asyncio.create_task(
                    toggles.set_state(
                        HostRemoteControlCommand(RemoteControlState.ACTIVE, "toggle-1")
                    )
                )
            )
            await entered.wait()

        with caplog.at_level("WARNING", logger=service_module.__name__):
            await asyncio.wait_for(
                _serve_with_reconciliation(
                    served(composition, poll, secrets=TelegramSecrets("token", 7, 11)), 3600
                ),
                timeout=5,
            )

        assert not enabling[0].done(), "the wedged enable cannot have finished"
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert any("0.05" in w and "drain" in w for w in warnings), warnings
        enabling[0].cancel()
        await asyncio.gather(*enabling, return_exceptions=True)
    finally:
        connection.close()


async def test_a_reconciliation_pass_sweeps_the_ended_sessions_usage_records(
    tmp_path: Path,
) -> None:
    """DEC-146: the hop's context record goes with its session, after the pass that ends it."""
    from backends import backend_for

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.reconcile import ReconciliationService
    from remote_agents.composition.service import ServiceComposition, _reconcile_quietly

    swept: list[str] = []

    async def forget() -> None:
        swept.append("swept")

    async def failing() -> None:
        raise OSError("disk gone")

    class _Terminal:
        async def managed_observations(self) -> tuple:
            return ()

        async def sweep_servers(self, live) -> None:  # noqa: ANN001 - test double
            return None

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        for sweep in (forget, failing, None):
            boundary = build_private_bot(7, 11, backend=backend_for(forget_usage_records=sweep))
            await _reconcile_quietly(
                ServiceComposition(
                    channels_over(boundary),
                    _Terminal(),
                    ReconciliationService(store),
                    backend=boundary.backend,
                )
            )
        # Once for the sweep that works; the failing one is logged, never raised; `None` skips.
        assert swept == ["swept"]
    finally:
        connection.close()


async def test_the_backend_sweep_keeps_every_session_that_has_not_ended(tmp_path: Path) -> None:
    import json

    from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
    from remote_agents.adapters.agents.current_steps import FileCurrentSteps
    from remote_agents.adapters.agents.registry import ProfileUsageReaders
    from remote_agents.composition.backend import _usage_record_sweep
    from remote_agents.domain.models import SessionState

    class _Record:
        def __init__(self, session_id: str, state: SessionState) -> None:
            self.session_id = session_id
            self.state = state

    class _Store:
        async def list(self) -> list[_Record]:
            return [
                _Record("running-one", SessionState.RUNNING),
                _Record("failed-one", SessionState.FAILED),
                _Record("ended-one", SessionState.ENDED),
            ]

    directory = tmp_path / "claude-context"
    directory.mkdir()
    for session in ("running-one", "failed-one", "ended-one", "unknown-one"):
        (directory / f"{session}.json").write_text(json.dumps({}), encoding="utf-8")
    readers = ProfileUsageReaders([ClaudeUsageReader(context_directory=directory)])

    await _usage_record_sweep(_Store(), readers, FileCurrentSteps(tmp_path))()  # type: ignore[arg-type]

    assert sorted(path.name for path in directory.iterdir()) == [
        "failed-one.json",
        "running-one.json",
    ]


def test_the_bot_composition_wires_the_screen_check_pass(tmp_path: Path, monkeypatch) -> None:
    """The pass checks every agent the registry declares, keeps its record and captures under
    the state directory, and tells the owner through the bot's own screen-check notifier."""
    from remote_agents import __version__
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.adapters.tmux.screen_check import JsonScreenCheckLedger, TmuxScreenChecker
    from remote_agents.application.screen_checks import ScreenCheckAlert, ScreenCheckPass
    from remote_agents.bootstrap import _private_boundary
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    try:
        composition = _private_boundary(
            config, connection, paths, load_secrets(), ui_connection=_ui(paths)
        )
    finally:
        connection.close()

    checks = composition.screen_check_pass
    assert isinstance(checks, ScreenCheckPass)
    assert {str(d.profile_id) for d in checks._descriptors} == set(AGENT_IDS)
    assert isinstance(checks._checker, TmuxScreenChecker)
    assert checks._checker._root == paths.state_directory / "screen-checks"
    assert isinstance(checks._ledger, JsonScreenCheckLedger)
    assert checks._ledger._path == paths.state_directory / "screen-checks.json"
    assert checks._own_version == __version__
    notifier = bot_boundary(composition).screen_check_notifier
    told: list[tuple[str, object]] = []

    async def notify(alert: object) -> None:
        told.append(("notify", alert))

    async def resolve(profile: str) -> None:
        told.append(("resolve", profile))

    notifier.notify, notifier.resolve = notify, resolve
    alert = object.__new__(ScreenCheckAlert)
    asyncio.run(checks._notify(alert))
    asyncio.run(checks._resolve("codex"))
    assert told == [("notify", alert), ("resolve", "codex")]


async def test_the_composed_service_listens_to_codex_and_stops_with_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`serve` begins to listen to a running Codex session, what it hears wakes the activity pass
    at once, and it leaves no listener behind."""
    from types import SimpleNamespace

    from owner_channels import RecordingChannel

    from remote_agents.adapters.agents.codex.thread_watch import CodexThreadWatch
    from remote_agents.composition import service
    from remote_agents.domain.models import ProfileId, SessionId
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.thread_watch import TurnEnded

    monkeypatch.setattr(service, "_THREAD_WATCH_POLL_SECONDS", 0.01)
    config, connection, paths, ui, _secrets = _compose_inputs(tmp_path, monkeypatch)
    try:
        composition = service.compose_service(
            config, connection, paths, ui_connection=ui, channels=(lambda _: RecordingChannel(),)
        )
        watching = composition.codex_watch
        assert {str(key) for key in watching._watches} == {"codex"}
        (built,) = watching._watches.values()
        assert isinstance(built, CodexThreadWatch)

        session, left = SessionId("01234567-89ab-cdef-0123-456789abcdef"), []

        async def listen(session_id, tell) -> None:
            await tell(TurnEnded("thread", "t1", datetime.now(UTC), True))
            try:
                await asyncio.Event().wait()
            finally:
                left.append(session_id)

        async def running(_states) -> tuple[object, ...]:
            return (SimpleNamespace(session_id=session, profile_id=ProfileId("codex")),)

        watching._watches = {ProfileId("codex"): SimpleNamespace(listen=listen)}
        watching._store = SimpleNamespace(list=running)
        heard: list = []

        async def look(which) -> None:
            heard.extend(await which.codex_watch.told_once(which.codex_watch.take(), ()))

        monkeypatch.setattr(service, "_watch_activity_once", look)
        before = asyncio.all_tasks()
        passes = [
            asyncio.create_task(service._listen_to_threads_periodically(composition, 0.01)),
            asyncio.create_task(service._watch_activity_periodically(composition, 60.0)),
        ]
        async with asyncio.timeout(5):
            while not heard:
                await asyncio.sleep(0.01)
        for task in passes:
            task.cancel()
        await asyncio.gather(*passes, return_exceptions=True)
    finally:
        connection.close()

    assert [each.kind for each in heard] == [ActivityKind.COMPLETED]
    assert left == [session]
    assert asyncio.all_tasks() == before


async def test_the_serve_loop_starts_the_thread_watch() -> None:
    """Read from the loop's own source, because `serve` needs a live bot to run."""
    import inspect

    from remote_agents.composition import service

    source = inspect.getsource(service._serve_with_reconciliation)
    assert "_listen_to_threads_periodically(composition" in source


async def test_a_watch_that_fails_costs_the_activity_pass_nothing(tmp_path: Path) -> None:
    """The hooks' records are off the disk by then: they are told whatever the watch does."""
    from types import SimpleNamespace

    from remote_agents.composition import service

    def fails(*_: object) -> None:
        raise RuntimeError("the watch")

    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    record = {
        "session_id": "s-1",
        "kind": "completed",
        "confidence": "reported",
        "observed_at": datetime.now(UTC).isoformat(),
    }
    (spool / "s-1-20261230T120000000000Z.json").write_text(json.dumps(record))
    told: list = []

    async def deliver(activities) -> None:
        told.extend(activities)

    async def nothing(*_: object) -> tuple[()]:
        return ()

    composition = service.ServiceComposition(
        SimpleNamespace(deliver=deliver),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(
            mark_needs_answer_reported=fails, mark_wait_told=fails, poll=nothing, waiting=tuple
        ),
        spool,
        codex_watch=SimpleNamespace(take=fails, told_once=fails, asked=fails, unexplained=fails),
    )

    await service._watch_activity_once(composition)

    assert [each.session_id for each in told] == ["s-1"]


def _compose_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """What `serve` composes over, on a temporary home: config, both stores, paths, secrets."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS
    from remote_agents.config import AppConfig, load_secrets
    from remote_agents.production import ProductionPaths

    monkeypatch.setenv("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_USER_ID", "7")
    monkeypatch.setenv("REMOTE_AGENTS_OWNER_CHAT_ID", "11")
    home = tmp_path / "home"
    paths = ProductionPaths.for_home(home)
    paths.ensure_directories()
    (home / "dev").mkdir()
    config = AppConfig(home / "dev", home / "registry.yaml", paths.database_path, 40, 10, 30)
    connection = open_database(paths.database_path, migrations=MIGRATIONS)
    return config, connection, paths, _ui(paths), load_secrets()


def _count_calls(monkeypatch: pytest.MonkeyPatch, module: object, name: str) -> list:
    """Wrap `module.name` so each call's result is recorded; the wrapped thing still runs."""
    made: list = []
    real = getattr(module, name)

    def counting(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(module, name, counting)
    return made


def test_compose_service_builds_one_backend_and_hands_it_to_every_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ARCH-08, DEC-046: the engine composes the one `Backend`, and every channel builder is
    handed that object. Red if a builder, or the engine, composes a second one."""
    from owner_channels import RecordingChannel

    from remote_agents.composition import service, telegram

    config, connection, paths, ui, secrets = _compose_inputs(tmp_path, monkeypatch)
    built = _count_calls(monkeypatch, service, "compose_backend")
    # A builder that composed its own would reach `compose_backend` through its module.
    monkeypatch.setattr(
        telegram,
        "compose_backend",
        lambda *a, **k: pytest.fail("a builder composed a backend"),
        raising=False,
    )
    seen: list = []

    def recording(parts):
        seen.append(parts)
        return RecordingChannel()

    try:
        composition = service.compose_service(
            config,
            connection,
            paths,
            ui_connection=ui,
            channels=(recording, telegram.telegram_channel(secrets), recording),
        )
    finally:
        connection.close()

    assert len(built) == 1, f"compose_backend ran {len(built)} times"
    assert [parts.backend for parts in seen] == [built[0], built[0]]
    assert all(parts.backend is built[0] for parts in seen)
    assert composition.backend is built[0]
    assert composition.channels.channels[1].boundary.backend is built[0]
    assert len(composition.channels.channels) == 3


def test_the_bot_composition_is_compose_service_with_the_telegram_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_private_boundary` is a thin caller: what it returns is what `compose_service` returns
    for the one Telegram builder, and nothing is composed beside it."""
    from remote_agents.composition import telegram
    from remote_agents.config import TelegramSecrets

    calls: list = []
    composed = object()

    def spy(config, connection, paths, *, ui_connection, channels):
        calls.append((config, connection, paths, ui_connection, tuple(channels)))
        return composed

    monkeypatch.setattr(telegram, "compose_service", spy)

    result = telegram._private_boundary(  # noqa: SLF001
        "config", "connection", "paths", TelegramSecrets("t", 7, 11), ui_connection="ui"
    )

    assert result is composed
    assert len(calls) == 1
    assert calls[0][:4] == ("config", "connection", "paths", "ui")
    assert len(calls[0][4]) == 1, "the bot composition wires exactly one channel builder"


@pytest.mark.parametrize("name", ["SQLiteSessionStore", "SessionLocks", "PromptRelay"])
def test_the_engine_builds_the_store_the_locks_and_the_relay_once(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session store, one lock map, one relay for the whole composition: two lock maps
    would type-check and fix nothing (the reconciler and the service would not share a gate),
    and a channel that built its own relay would queue into a queue nothing drains."""
    from remote_agents.composition import service, telegram

    config, connection, paths, ui, secrets = _compose_inputs(tmp_path, monkeypatch)
    made = _count_calls(monkeypatch, service, name)
    if hasattr(telegram, name):
        monkeypatch.setattr(
            telegram, name, lambda *a, **k: pytest.fail(f"the Telegram builder built a {name}")
        )
    try:
        telegram._private_boundary(  # noqa: SLF001
            config, connection, paths, secrets, ui_connection=ui
        )
    finally:
        connection.close()

    assert len(made) == 1, f"{name} was built {len(made)} times"


async def test_every_sender_hands_its_message_to_the_backend_s_one_chooser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's relay and the four unattended passes. Red if one is wired the paste, or a
    chooser of its own: with no routes in it, that one would paste for ever."""
    from remote_agents.adapters.tmux.runtime import TmuxTerminal
    from remote_agents.application.message_delivery import MessageDelivery
    from remote_agents.composition import service
    from remote_agents.domain.models import SessionId
    from remote_agents.ports.terminal import PromptDelivery, PromptOutcome

    taken: list[tuple[MessageDelivery, str]] = []

    async def record(self, session_id, text):
        taken.append((self, text))
        return PromptDelivery(PromptOutcome.SENT)

    async def not_idle(self, session_id):
        return False

    config, connection, paths, ui, _secrets = _compose_inputs(tmp_path, monkeypatch)
    monkeypatch.setattr(MessageDelivery, "send", record)
    monkeypatch.setattr(TmuxTerminal, "pane_idle", not_idle)
    try:
        composition = service.compose_service(
            config, connection, paths, ui_connection=ui, channels=()
        )
        senders = {
            "relay": composition.prompt_relay._send,
            "schedule": composition.schedule_pass._send,
            "rollover": composition.rollover_pass._send,
            "limit lift": composition.limit_lift_watcher._resume._send,
            "restart": composition.restart_resume.resume._send,
        }
        for name, send in senders.items():
            assert (await send(SessionId.new(), name)).outcome is PromptOutcome.SENT
    finally:
        connection.close()

    assert [text for _chooser, text in taken] == list(senders)
    assert all(chooser is composition.backend.message_delivery for chooser, _text in taken)


def test_what_composition_wires_into_each_backend_field_meets_its_annotation(
    composed_home, tmp_path, monkeypatch
) -> None:
    """ARCH-09: the project runs no type checker, so this is what holds each annotation to
    the wiring. For the `Backend` `serve` composes and the one the console composes, each
    field that names one class and is not `None` holds an instance of it, or, for a protocol,
    something with every member it declares. Red if a field is annotated with a type its
    wiring does not meet. Presence of members only: neither a signature nor sync against
    async is compared."""
    from backend_types import backend_hints, meets, named_class

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.bootstrap import local_context
    from remote_agents.composition.service import compose_service
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    monkeypatch.delenv("TMUX", raising=False)
    # Host pairing is composed only where an agent that declares it is installed; this host
    # may have none (CI has no OpenCode), and the exact count below would then miss it. A
    # stand-in keeps the wiring under test on every host, as in the test above.
    monkeypatch.setattr(
        "remote_agents.composition.tui.profile_pairing", lambda *_args, **_kwargs: object()
    )
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    hints = backend_hints()
    try:
        backends = {
            "serve": compose_service(
                config, connection, paths, ui_connection=_ui(paths), channels=()
            ).backend,
            "console": local_context(config, connection, paths).backend,
        }
        checked: dict[str, int] = {}
        wrong = []
        for where, backend in backends.items():
            checked[where] = 0
            for name, hint in hints.items():
                cls = named_class(hint)
                value = getattr(backend, name)
                if cls is None or value is None:
                    continue
                checked[where] += 1
                if not meets(value, cls):
                    wrong.append(
                        f"{where}: {name} holds {type(value).__name__}, not {cls.__name__}"
                    )
    finally:
        connection.close()

    assert wrong == []
    # Every field that names one of this project's classes is wired on this home, in both
    # processes; one left `None` would go unchecked, so the count is exact rather than a floor.
    # Eighteen: fifteen typed before this, `model_defaults`, which both surfaces draw their
    # Model and effort rows from, `message_delivery`, which every sender calls, and
    # `last_answers`, which the bot asks for an agent's last answer.
    # `host_remote_controls` is a mapping now that several may declare one.
    named = sum(1 for hint in hints.values() if named_class(hint) is not None)
    assert named == 18
    assert checked == {"serve": named, "console": named}


async def test_the_backend_carries_each_declared_setting_over_the_file_its_reader_reads(
    composed_home, tmp_path, monkeypatch
) -> None:
    """DEC-200: `Backend.limit_accounts` holds one account per agent that publishes limits and
    then each provider account, keyed by account in registry order, with its switch where its
    package declares one, and
    `remote_control_defaults` holds Claude's. Each limits port writes the key the selectors read
    on every pass: a value written through the row is what `config.read_*_limits_source` reads
    back. Red if the port writes another file or key."""
    from remote_agents import config as config_module
    from remote_agents.adapters.accounts.registry import account_descriptors
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.limit_accounts import switched_accounts
    from remote_agents.bootstrap import local_context
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.domain.remote_control import RemoteControlDefault
    from remote_agents.production import ProductionPaths

    monkeypatch.delenv("TMUX", raising=False)
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = local_context(config, connection, paths).backend
    finally:
        connection.close()

    accounts = [str(account) for account in backend.limit_accounts]
    keyed = [str(account.id) for account in account_descriptors()]
    assert accounts == ["claude", "codex", "opencode", "cursor-agent", "agy", *keyed]
    declared = {
        str(d.profile_id): (d.name, d.limits_layout, d.limits_source)
        for d in provider_descriptors()
    }
    provided = {str(a.id): (a.name, a.layout, a.switch) for a in account_descriptors()}
    for account, setting in backend.limit_accounts.items():
        assert setting.account == account
        assert (setting.name, setting.layout, setting.spec) == (declared | provided)[str(account)]
    switched = switched_accounts(backend.limit_accounts)
    assert [str(setting.account) for setting in switched] == [
        "claude",
        "opencode",
        "cursor-agent",
        "agy",
        *keyed,
    ]
    for setting in switched:
        spec = setting.spec
        other = next(value for value in spec.cycle if value != spec.default)
        assert await setting.port.read() == spec.default
        await setting.port.write(other)
        read = config_module.read_limits_choice(
            config.path,
            spec.config_key,
            spec.cycle,
            spec.default,
            table="limit_accounts" if str(setting.account) in provided else "limits",
        )
        assert read == other, (
            f"{setting.account}: the port wrote somewhere the config reader does not look"
        )
        await setting.port.write(spec.default)
        assert await setting.port.read() == spec.default

    assert list(backend.remote_control_defaults) == [ProfileId("claude"), ProfileId("agy")]
    agy_default = backend.remote_control_defaults[ProfileId("agy")]
    assert backend.sessions._remote_control_defaults[ProfileId("agy")] is agy_default.port
    await agy_default.port.write(RemoteControlDefault.ON)
    assert load_config(config.path).agy_start_connected is True, "it wrote another file"
    claude_default = backend.remote_control_defaults[ProfileId("claude")]
    assert claude_default.title == "Claude Remote Control"
    assert backend.sessions._remote_control_defaults[ProfileId("claude")] is claude_default.port, (
        "the Settings row and the launch must read one instance"
    )


async def test_the_backend_answers_the_same_readings_by_account(
    composed_home, tmp_path, monkeypatch
) -> None:
    """Red if the account read asks other readers than `Backend.limits`, or drops one's answer.
    A provider account follows them, and `Backend.limits` never has it (DEC-118)."""
    from remote_agents.adapters.accounts.registry import account_descriptors
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.limit_accounts import agent_account
    from remote_agents.bootstrap import local_context
    from remote_agents.composition import backend as composition
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, UsageWindow
    from remote_agents.production import ProductionPaths

    readings = (
        AgentLimits(ProfileId("claude"), (UsageWindow("5h", 12.0),), live=True),
        AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
    )

    async def read(_self):
        return readings

    monkeypatch.setattr(composition.ProfileUsageReaders, "account_limits", read)
    monkeypatch.delenv("TMUX", raising=False)
    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = local_context(config, connection, paths).backend
    finally:
        connection.close()

    assert await backend.limits() == readings
    agents = tuple(map(agent_account, readings))
    accounts = await backend.account_limits()
    assert accounts[: len(agents)] == agents
    assert [str(entry.account) for entry in accounts[len(agents) :]] == [
        str(account.id) for account in account_descriptors()
    ]


async def test_the_composed_terminal_resumes_antigravity_connected(
    composed_home, tmp_path, monkeypatch
) -> None:
    """The arguments a resume really gets are pinned over a rig in
    `test_launch_permission_arguments.py`; this is that production hands the terminal the same
    declarations. Red if either composition argument is dropped."""
    from remote_agents.adapters.agents.registry import (
        connected_resumes,
        launch_permissions,
        provider_descriptors,
    )
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.composition import tui as composition
    from remote_agents.config import load_config
    from remote_agents.production import ProductionPaths

    monkeypatch.setattr(composition, "probe_profiles", lambda definitions, resolve: ())
    paths = ProductionPaths.for_home(composed_home)
    descriptors = provider_descriptors()
    runtime = composition._local_runtime(
        load_config(_config_file(composed_home, paths)),
        paths,
        {},
        descriptors,
        folder_for=SessionFolders({}, None).folder_for,
    )
    assert runtime.terminal._connected_resumes == connected_resumes(descriptors) != {}
    assert runtime.terminal._launch_permissions == launch_permissions(descriptors) != {}


async def test_present_conversation_is_only_ever_one_the_pane_has_proven(
    composed_home, tmp_path
) -> None:
    """A hook's mark, placed by folder and time, never says where a control goes."""
    import os
    from datetime import UTC, datetime

    from remote_agents.adapters.agents.thread_binding import (
        consume_nonce,
        mint_nonce,
        request_binding,
    )
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    config = load_config(_config_file(composed_home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(config, connection, paths)
        project = ProjectId(
            next(item.opaque_id for item in backend.catalogue if item.name == "existing")
        )
        store = SQLiteSessionStore(connection)
        paths.activity_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        marks = FileConversationMarks(paths.activity_directory)
        present = backend.sessions._interrupts[ProfileId("codex")]._present_conversation

        def record(resume: str | None = None, state=SessionState.RUNNING) -> SessionRecord:
            return SessionRecord(
                SessionId.new(),
                project,
                ProfileId("codex"),
                SessionDisplayIdentity("existing", "codex", "regular", 1),
                state,
                datetime.now(UTC),
                resume_profile_id=ProfileId("codex") if resume else None,
                resume_source_id=resume,
            )

        # No mark: the resumed conversation, then the one the pane named.
        resumed = record(resume="01a2b7a4-0000-7000-8000-000000000001", state=SessionState.ENDED)
        await store.save(resumed)
        assert await present(resumed.session_id) == resumed.resume_source_id
        fresh = record(state=SessionState.ENDED)
        await store.save(fresh)
        assert await present(fresh.session_id) is None
        request_binding(paths.activity_directory, str(fresh.session_id))
        nonce = mint_nonce(paths.activity_directory, str(fresh.session_id))
        assert (
            consume_nonce(paths.activity_directory, str(fresh.session_id), nonce, "bound") is None
        )
        assert await present(fresh.session_id) == "bound"

        # A mark for the one live session of the folder names another: the pane is to be asked.
        live = record(resume="01a2b7a4-0000-7000-8000-000000000002")
        await store.save(live, permissions=PermissionPreset.ASK)
        key, moved = str(live.session_id), "01a2b7a4-0000-7000-8000-000000000003"
        marks.record(key, moved)
        assert await present(live.session_id) is None
        page = await backend.sessions.permission_state(live.session_id)
        assert "empty, idle pane" in page.awaiting, "and the session's page says so"
        assert await backend.sessions.permission_change_refusal(live.session_id) == page.awaiting

        # It answers, and a second live session with a later mark there takes nothing away.
        request_binding(paths.activity_directory, key)
        nonce = mint_nonce(paths.activity_directory, key)
        assert consume_nonce(paths.activity_directory, key, nonce, moved) is None
        assert await present(live.session_id) == moved
        assert (await backend.sessions.permission_state(live.session_id)).awaiting is None
        assert await backend.sessions.permission_change_refusal(live.session_id) is None
        second = record()
        await store.save(second)
        marks.record(str(second.session_id), "01a2b7a4-0000-7000-8000-000000000004")
        assert await present(live.session_id) == moved
        assert await present(second.session_id) is None, "nothing names its conversation"

        # An unreadable or planted own mark addresses nothing.
        os.chmod(paths.activity_directory / "conversations" / key, 0o644)
        assert await present(live.session_id) is None
    finally:
        connection.close()


async def test_a_route_is_told_no_conversation_of_a_session_with_no_permission_row(
    composed_home, tmp_path
) -> None:
    """An older build started such a pane with flags, so its turns run off the shared daemon. A
    message posted there would run where its pane shows nothing of it."""
    from datetime import UTC, datetime

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import (
        ProfileId,
        ProjectId,
        SessionDisplayIdentity,
        SessionId,
        SessionRecord,
        SessionState,
    )
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(
            load_config(_config_file(composed_home, paths)), connection, paths
        )
        project = ProjectId(
            next(item.opaque_id for item in backend.catalogue if item.name == "existing")
        )
        store, codex = SQLiteSessionStore(connection), ProfileId("codex")
        paths.activity_directory.mkdir(mode=0o700, parents=True, exist_ok=True)

        async def resumed(conversation: str, **row) -> SessionId:
            session = SessionId.new()
            await store.save(
                SessionRecord(
                    session,
                    project,
                    codex,
                    SessionDisplayIdentity("existing", "codex", "regular", 1),
                    SessionState.RUNNING,
                    datetime.now(UTC),
                    resume_profile_id=codex,
                    resume_source_id=conversation,
                ),
                **row,
            )
            return session

        older = await resumed("01a2b7a4-0000-7000-8000-000000000001")
        ours = await resumed(
            "01a2b7a4-0000-7000-8000-000000000002", permissions=PermissionPreset.ASK
        )
        proven = backend.sessions._interrupts[codex]._present_conversation
        routed = backend.message_delivery._routes[codex]._present_conversation

        assert await proven(older) == "01a2b7a4-0000-7000-8000-000000000001"
        assert await routed(older) is None
        assert await routed(ours) == "01a2b7a4-0000-7000-8000-000000000002"

        # The same chooser waits for a preset the daemon running now was not given (BL-222).
        from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
        from remote_agents.ports.terminal import PromptReason

        bindings = SQLitePermissionBindings(connection)
        missing = backend.message_delivery._preset_missing._missing
        assert await missing(ours) is None
        await bindings.mark_applied(ours, PermissionPreset.ASK, "an earlier daemon")
        assert await missing(ours) is PromptReason.PRESET_PENDING
        assert await missing(older) is None
    finally:
        connection.close()


async def test_a_composed_launch_knows_which_default_model_it_owes(
    composed_home: Path, tmp_path: Path
) -> None:
    """OpenCode's conversation is made before its pane only when the launch knows a default is
    owed. Codex's thread exists without that, and is told by the permission pass alone."""
    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.application.model_defaults import ModelDefault
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(composed_home)
    path = _config_file(composed_home, paths)
    with path.open("a", encoding="utf-8") as file:
        file.write('\n[models]\nclaude = "one"\nopencode = "proof/second"\ncodex = "third"\n')
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        sessions = compose_backend(load_config(path), connection, paths).sessions
        owed = {
            agent: await sessions._model_defaults(ProfileId(agent))
            for agent in ("claude", "opencode", "codex")
        }
    finally:
        connection.close()
    assert owed == {
        "claude": ModelDefault("one"),
        "opencode": ModelDefault("proof/second"),
        "codex": None,
    }


def _free_port() -> int:
    import socket

    with socket.socket() as asked:
        asked.bind(("127.0.0.1", 0))
        return asked.getsockname()[1]


async def _while_serving(composition, seen) -> object:
    """What `seen()` says once `serve` runs its channels; `serve` has stopped on return."""
    from types import SimpleNamespace

    from remote_agents.composition import service

    said: list = []

    async def nothing(*_: object, **__: object) -> tuple[()]:
        return ()

    async def run() -> None:
        said.append(await asyncio.to_thread(seen))

    channels = SimpleNamespace(
        channels=("one",), run=run, watches=tuple, refresh_catalogue=nothing, store_changed=nothing
    )
    served_alone = service.ServiceComposition(
        channels,
        SimpleNamespace(managed_observations=nothing, sweep_servers=nothing),
        SimpleNamespace(reconcile=nothing),
        telemetry=composition.telemetry,
    )
    async with asyncio.timeout(10):
        await service._serve_with_reconciliation(served_alone, 60.0)
    return said[0]


async def test_the_receiver_runs_for_as_long_as_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from owner_channels import RecordingChannel

    from remote_agents.composition import service
    from remote_agents.ports.session_telemetry import port_held

    config, connection, paths, ui, _secrets = _compose_inputs(tmp_path, monkeypatch)
    port = _free_port()
    try:
        composition = service.compose_service(
            replace(config, telemetry_port=port),
            connection,
            paths,
            ui_connection=ui,
            channels=(lambda _: RecordingChannel(),),
        )
        during = await _while_serving(composition, lambda: port_held(paths.telemetry_port_path))
    finally:
        connection.close()

    assert during == port
    assert port_held(paths.telemetry_port_path) is None
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


async def test_with_no_port_set_nothing_listens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from owner_channels import RecordingChannel

    from remote_agents.composition import service

    config, connection, paths, ui, _secrets = _compose_inputs(tmp_path, monkeypatch)
    try:
        composition = service.compose_service(
            config, connection, paths, ui_connection=ui, channels=(lambda _: RecordingChannel(),)
        )
        assert composition.telemetry is None
        await _while_serving(composition, lambda: None)
    finally:
        connection.close()
    assert not paths.telemetry_key_path.exists() and not paths.telemetry_port_path.exists()


async def test_a_port_another_program_has_costs_the_export_and_not_the_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import socket
    from dataclasses import replace

    from owner_channels import RecordingChannel

    from remote_agents.adapters.agents.registry import provider_descriptors, telemetry_launches
    from remote_agents.composition import service
    from remote_agents.domain.models import SessionId

    config, connection, paths, ui, _secrets = _compose_inputs(tmp_path, monkeypatch)
    launch = telemetry_launches(paths, provider_descriptors())[ProfileId("claude")]

    def launched() -> tuple[str, object]:
        return "served", launch(SessionId.new(), tmp_path)

    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        try:
            composition = service.compose_service(
                replace(config, telemetry_port=port),
                connection,
                paths,
                ui_connection=ui,
                channels=(lambda _: RecordingChannel(),),
            )
            caplog.clear()
            assert await _while_serving(composition, launched) == ("served", None)
        finally:
            connection.close()
    assert sum(str(port) in record.getMessage() for record in caplog.records) == 1


async def test_what_an_export_said_goes_with_the_session(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
    from remote_agents.composition.backend import _usage_record_sweep
    from remote_agents.domain.models import SessionState
    from remote_agents.ports.session_telemetry import AgentEvent

    async def sessions() -> list:
        return [
            SimpleNamespace(session_id="running-one", state=SessionState.RUNNING),
            SimpleNamespace(session_id="ended-one", state=SessionState.ENDED),
        ]

    records = FileTelemetryRecords(tmp_path)
    for session in ("running-one", "ended-one"):
        records.add(session, [AgentEvent("user_prompt", datetime.now(UTC))])
    readers = SimpleNamespace(forget_except=lambda kept: None)

    await _usage_record_sweep(SimpleNamespace(list=sessions), readers, records)()  # type: ignore[arg-type]

    assert [path.name for path in (tmp_path / "telemetry").iterdir()] == ["running-one"]
