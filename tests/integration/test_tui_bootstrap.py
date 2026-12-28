"""The local terminal composes over the same private store the service uses."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from agent_set import AGENT_IDS
from textual.widgets import OptionList

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.preferences import DEFAULT_PROJECT_ORDER
from remote_agents.bootstrap import local_context, main
from remote_agents.config import ConfigError
from remote_agents.production import ProductionPaths

_REGISTRY = """version: 1
projects:
  - path: {existing}
    name: existing
    area: infra
    enabled: true
    added: 2026-07-30
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (root / "dev" / "infra" / "existing").mkdir(parents=True)
    return root


@pytest.fixture
def paths(home: Path) -> ProductionPaths:
    return ProductionPaths.for_home(home)


def _config_file(
    home: Path, paths: ProductionPaths, database: Path | None = None, stem: str = "config"
) -> Path:
    registry = home / "projects-registry.yaml"
    registry.write_text(
        _REGISTRY.format(existing=home / "dev" / "infra" / "existing"), encoding="utf-8"
    )
    config_path = home / f"{stem}.toml"
    config_path.write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\n'
        f'registry_path = "{registry}"\n'
        f'database_path = "{database or paths.database_path}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    return config_path


def test_the_local_context_offers_the_catalogue_profiles_and_creation_service(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert isinstance(context, TuiContext)
        assert "existing" in {project.name for project in context.backend.catalogue}
        assert {profile.profile_id for profile in context.profiles} == set(AGENT_IDS)
        assert context.max_label_length == 40
        assert context.backend.projects.available_areas() == ("infra",)
    finally:
        connection.close()


def test_a_version_probe_that_timed_out_does_not_stop_the_surface_starting(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow host must not be an unstartable one.

    `probe_profiles` answers a probe that raised with `available=True` and the note
    `version_probe_failed` -- available because the executable resolved; the version is
    simply unread. The surface's own `ProfileChoice` -- retired by this sub-plan -- treated
    any reason on an available profile as a contradiction and refused to construct, so
    `local_context` raised `ValueError: an available profile has no blocking reason` and the
    local surface would not start at all. `application.profiles.ProfileAvailability` keeps
    that rule, on `blocked_reason`, which is the field that actually means "blocking".

    Reached in the real world by `_run_version`'s `subprocess.run(..., timeout=5)` expiring
    under load -- `TimeoutExpired` is a `SubprocessError` -- which is a statement about the
    machine, not about whether the agent can be launched. DEC-002 already says local agent
    versions are owner-managed and do not gate launching, so the note must not arrive as a
    blocking reason.
    """
    from remote_agents.adapters.tmux import profiles as profiles_module
    from remote_agents.config import load_config

    def always_times_out(argv: tuple[str, ...]) -> str:
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=5)

    monkeypatch.setattr(profiles_module, "_run_version", always_times_out)

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert context.profiles, "the surface must still be offered its profiles"
        for profile in context.profiles:
            assert not (profile.available and profile.blocked_reason), (
                f"{profile.profile_id} is available and carries a blocking reason"
            )
    finally:
        connection.close()


def test_the_probe_note_survives_all_the_way_to_the_surface(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The half the workaround could not buy: the note is *carried*, not merely survived.

    The test above asserts the surface still starts. It passed, before Task 1.3, for a reason
    worth naming: `local_context` dropped the reason outright whenever `available` was true
    (`None if profile.available else profile.reason`), so there was no contradiction left to
    raise -- and no note left either. A diagnostic the probe went to the trouble of producing
    was discarded at the boundary, and nothing downstream could tell "version unread because
    the probe timed out" from "version unread for no reason at all".

    So this drives `local_context` itself, all the way through the real composition, and
    asserts where the note lands. **It deliberately does not restate the narrowing.** An
    earlier draft replicated `local_context`'s conversion inline, because the merged type did
    not reach the surface yet; a reviewer pointed out that such a test re-asserts its own copy
    of the logic against itself and stays green against a divergent real one. It is the real
    one or it is nothing.

    **It fails against the naive merge.** Collapse the type back to a single blocking
    `reason` field -- the shape both retired adapter types shared -- and `blocked_reason` is
    the only field left to hold `version_probe_failed`, which the available-profile invariant
    then refuses, and `local_context` raises before it can return.
    """
    from remote_agents.adapters.tmux import profiles as profiles_module
    from remote_agents.composition import tui as composition_module
    from remote_agents.config import load_config

    def always_times_out(argv: tuple[str, ...]) -> str:
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=5)

    monkeypatch.setattr(profiles_module, "_run_version", always_times_out)
    # `resolve` is pinned as well as `run_version` because otherwise the *host* decides what
    # this measures: on a machine missing an agent binary that profile comes back
    # `executable_missing` and the assertions below fail on it -- not vacuously, loudly, and
    # for a reason with nothing to do with the regression, which makes the test flip with
    # whatever happens to be installed.
    #
    # **It is patched on `composition.tui`, and the module is the whole bug.** `probe_profiles`
    # takes `resolve` as a keyword and falls back to the `profiles` module private only when
    # the caller passes nothing. `_local_runtime` -- which is what `local_context` composes --
    # passes its own, built from `composition.tui._resolve_profile_executable`. So the pin has
    # to land there and nowhere else.
    #
    # It has now been aimed at two wrong modules in a row. First `adapters.tmux.profiles`,
    # which is the fallback this path never reaches; then `remote_agents.bootstrap`, whose copy
    # is real but feeds `production_doctor`, not `local_context`. Each time the test went on
    # passing locally and failing on both runners, because a pin that misses is invisible on a
    # machine that has the binaries anyway.
    #
    # Which is why the line below it exists. `_resolve_profile_executable` ends in
    # `shutil.which`, and that is what kept finding the developer's own `claude` and passing
    # the assertions for reasons unrelated to what they test. Pinned to None, the host cannot
    # rescue this test any more: the *only* thing that can satisfy it is the patch above
    # actually taking effect, which makes a third wrong module fail here rather than in CI.
    monkeypatch.setattr(shutil, "which", lambda _executable, *_args, **_kwargs: None)
    monkeypatch.setattr(
        composition_module,
        "_resolve_profile_executable",
        lambda executable, _home: Path("/usr/bin") / executable,
    )

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert len(context.profiles) == len(AGENT_IDS), (
            "the curated set is what the surface renders"
        )
        for profile in context.profiles:
            assert profile.available is True, (
                f"{profile.profile_id}: an installed executable is available; "
                "a version probe is diagnostic, not a gate (DEC-002)"
            )
            assert profile.blocked_reason is None, (
                f"{profile.profile_id}: a probe that did not answer is not a blocking reason"
            )
            assert profile.note == "version_probe_failed", (
                f"{profile.profile_id}: the note the probe produced was discarded on the way"
            )
    finally:
        connection.close()


def test_both_surfaces_are_handed_the_same_profile_tuple(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    """One probe, one narrowing, two surfaces — the field's whole point (ARCH-B1).

    Profiles were the single capability `Backend` composed twice: the bot was handed
    `LocalRuntime.profiles` and the local surface re-narrowed `LocalRuntime.profiles` again,
    so the two could diverge with nothing to say so.

    **What this actually compares, stated precisely.** It composes twice on purpose --
    `local_context` and `compose_backend` each run their own probe and their own
    `_narrow_profiles` -- and asserts the two results are equal. So its teeth are that the two
    composition paths do not drift *from each other*, which is exactly the failure that was
    possible before and is not now. It is not the same object read twice, and it would not
    catch a `_narrow_profiles` wrong in the same way on both paths; the tri-state itself is
    pinned by its neighbour above, which drives one path end to end with a probe that fails.
    """
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)
        backend = compose_backend(config, connection, paths)

        assert context.profiles == backend.profiles
        assert len(backend.profiles) == len(AGENT_IDS)
    finally:
        connection.close()


def test_the_naive_merge_is_what_the_type_refuses() -> None:
    """The regression itself, stated as the thing that must keep raising.

    One field for both meanings has exactly one place to put `version_probe_failed` on an
    available profile, and that is the field the surface reads as blocking. This asserts the
    refusal directly, so a future edit that "simplifies" the two fields back into one cannot
    do it quietly: it has to delete this test, and deleting it says what it is doing.

    **Deliberately redundant with `tests/unit/application/test_profile_availability.py`'s
    `test_an_available_profile_has_no_blocking_reason`**, which asserts the same invariant with
    a different reason string. It is kept for its position, not its coverage: this file is
    where the outage is recalled, and the invariant is easier to weaken when the only thing
    asserting it lives a directory away from the story explaining why it exists. Counted as
    narration, not as a second guard.
    """
    from remote_agents.application.profiles import ProfileAvailability

    with pytest.raises(ValueError, match="an available profile has no blocking reason"):
        ProfileAvailability("claude", True, blocked_reason="version_probe_failed")


def test_the_local_context_needs_no_telegram_credentials(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner runs this on their own host; nothing about it is a remote control plane."""
    from remote_agents.config import load_config

    for name in (
        "REMOTE_AGENTS_TELEGRAM_BOT_TOKEN",
        "REMOTE_AGENTS_OWNER_USER_ID",
        "REMOTE_AGENTS_OWNER_CHAT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        assert local_context(config, connection, paths) is not None
    finally:
        connection.close()


def test_the_tui_command_refuses_a_database_outside_the_private_state_directory(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The terminal shares the service's store, so it inherits the same confinement."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    config_path = _config_file(home, paths, database=tmp_path / "elsewhere.sqlite3")

    status = main(["tui", "--config", str(config_path)])

    assert status == 1


def test_serve_and_the_terminal_share_one_database_guard(
    home: Path, paths: ProductionPaths
) -> None:
    from remote_agents.bootstrap import _private_state_config

    outside = _config_file(home, paths, database=home / "elsewhere.sqlite3", stem="outside")
    inside = _config_file(home, paths, stem="inside")

    with pytest.raises(ConfigError):
        _private_state_config(outside, paths)
    assert _private_state_config(inside, paths).database_path == paths.database_path


async def test_two_connections_on_one_store_claim_distinct_keys(tmp_path: Path) -> None:
    """The service and the terminal are separate processes over one SQLite file."""
    database = tmp_path / "sessions.sqlite3"
    service = open_database(database)
    terminal = open_database(database)
    try:
        service_store = SQLiteSessionStore(service)
        terminal_store = SQLiteSessionStore(terminal)

        assert await service_store.claim_idempotency_key("service-1")
        assert await terminal_store.claim_idempotency_key("tui-1")
        assert not await terminal_store.claim_idempotency_key("service-1")
        assert not await service_store.claim_idempotency_key("tui-1")
    finally:
        service.close()
        terminal.close()


def test_textual_is_pinned_exactly_like_every_other_runtime_dependency() -> None:
    dependencies = (Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8")

    assert '"textual==8.2.8"' in dependencies


def test_the_local_context_wires_the_two_stage_four_capabilities(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    """Asserted against the executed composition, not against bootstrap's source text.

    A source-substring check written for this missed it entirely: the string it looked for
    also appears in the *service* composition, so deleting both wirings from local_context
    left the whole suite green and would have shipped a terminal with no Inspect entry and
    no Resume flow.
    """
    from remote_agents.application.conversations import ConversationService
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert context.backend.capture is not None, "the terminal cannot inspect without a capture"
        assert callable(context.backend.capture)
        assert isinstance(context.backend.conversations, ConversationService), (
            "the terminal cannot resume without a conversation service"
        )
        # No configuration key sources redactions today; the bot passes none either.
        assert context.capture_redactions == ()
    finally:
        connection.close()


def test_the_local_context_carries_every_agents_own_name(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    """What the limits pane calls each agent; left unwired, the pane falls back to the ids."""
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert context.names == {
            "claude": "Claude",
            "codex": "Codex",
            "opencode": "OpenCode",
            "cursor-agent": "Grok",
            "pi": "Pi",
            "agy": "Antigravity",
        }
    finally:
        connection.close()


def test_the_local_context_wires_the_preference_the_surface_remembers(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    """The declared boundary's answer, not one the adapter derives for itself (DEC-046)."""
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)

        assert context.preferences_path == paths.preferences_path
        assert context.preferences_path.parent == paths.state_directory
        # And says when that file moves, so a theme another pane stored is followed here.
        from remote_agents.application.store_watch import StoreWatch

        assert isinstance(context.preference_events, StoreWatch)
        assert context.preference_events._paths == (paths.preferences_path,)
    finally:
        connection.close()


async def test_a_real_composition_with_no_launch_history_draws_every_project(
    home: Path, paths: ProductionPaths, tmp_path: Path
) -> None:
    """The unranked catalogue is the honest answer on a fresh host, not an empty list.

    Driven over the executed composition rather than a double, because the failure this
    guards against is a composition one: the surface asks its *own* backend for usage now,
    and a host whose store has never seen a launch must still draw its projects.
    """
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.config import load_config

    config = load_config(_config_file(home, paths))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(config, connection, paths)
        expected = [project.opaque_id for project in context.backend.catalogue]
        assert expected, "the fixture registers one project; the catalogue must carry it"

        app = RemoteAgentsTui(context)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            choices = app.screen.query_one("#choices", OptionList)

            assert [option.id for option in choices.options] == expected
            assert app.project_order == DEFAULT_PROJECT_ORDER
    finally:
        connection.close()


# --- The pane surfaces compose exactly as `tui` does (Sub-plan 3, Stage 1) -------------
#
# Added at the Stage 1 gate. Both reviews found the same hole from opposite directions:
# `_enter_pane` was a hand-copied twin of the `tui` branch that no test ever drove, so the
# lease and the confinement were true by reading rather than by test, and the two copies had
# already begun to drift inside one stage. They are one body now, and these drive it.


def test_a_pane_refuses_a_database_outside_the_private_state_directory(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pane surface shares the service's store, so it inherits the same confinement."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    config_path = _config_file(home, paths, database=tmp_path / "elsewhere.sqlite3")

    assert main(["pane", "projects", "--config", str(config_path)]) == 1


def test_a_pane_runs_over_a_lease_and_leaves_no_handle_behind(
    home: Path, paths: ProductionPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEC-035, driven rather than read: the handle exists inside a store operation only.

    One pane process per `ConsolePaneSlot` over one SQLite file is the whole premise of the
    console,
    and it is sound because none of them holds a standing connection. This runs a real pane
    entry point with the surface replaced by a probe, and asks the composed context what kind
    of connection it got.
    """
    from remote_agents.adapters.sqlite.database import LeasedConnection

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    config_path = _config_file(home, paths)
    seen: list[TuiContext] = []

    def probe(context: TuiContext):
        seen.append(context)
        return None

    from remote_agents.adapters.tui import panes

    monkeypatch.setattr(panes, "run_pane_surface", lambda name, context: probe(context))
    assert main(["pane", "sessions", "--config", str(config_path)]) == 0

    assert len(seen) == 1
    store = seen[0].backend.sessions._store  # type: ignore[attr-defined]
    assert isinstance(store._connection, LeasedConnection), (
        "a pane surface must reach the store through the per-operation lease"
    )


def test_a_pane_that_fails_says_where_its_sessions_are_and_exits_nonzero(
    home: Path,
    paths: ProductionPaths,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A surface that dies must not take the owner's route to its sessions with it."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    config_path = _config_file(home, paths)

    from remote_agents.adapters.tui import panes

    def explode(name, context):
        raise RuntimeError("the surface died")

    monkeypatch.setattr(panes, "run_pane_surface", explode)
    assert main(["pane", "feed", "--config", str(config_path)]) == 1
    assert "tmux -L remote-agents list-sessions" in capsys.readouterr().err


def test_the_local_context_routes_claude_limits_source_by_the_switch_without_recomposing(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`limits.claude_limits_source` flips between two reads and the stamp follows it.

    The composed backend, a scratch home holding a synthetic credential file, a fake endpoint
    in place of `urlopen`, and the switch written by the config writer between the reads.
    """
    import asyncio
    import io
    import json

    from remote_agents.adapters.agents.claude import usage_api
    from remote_agents.config import load_config, write_limits_key
    from remote_agents.domain.models import ProfileId

    (home / ".claude").mkdir()
    (home / ".claude" / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "tok-not-real-000"}}), encoding="utf-8"
    )
    (home / ".claude" / ".credentials.json").chmod(0o600)
    paths.ensure_directories()
    config_path = _config_file(home, paths)
    config_path.write_text(
        config_path.read_text(encoding="utf-8") + 'claude_limits_source = "usage-api"\n',
        encoding="utf-8",
    )
    asked: list[str] = []

    class _Response(io.BytesIO):
        status = 200

    def fake_open(request, timeout):
        asked.append(request.get_header("Authorization") or "")
        return _Response(
            json.dumps(
                {
                    "five_hour": {"utilization": 7, "resets_at": "2099-01-01T00:00:00Z"},
                    "seven_day": {"utilization": 41, "resets_at": "2099-01-02T00:00:00Z"},
                }
            ).encode("utf-8")
        )

    monkeypatch.setattr(usage_api, "_open", fake_open)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        context = local_context(load_config(config_path), connection, paths)

        def claude_entry():
            entries = asyncio.run(context.backend.limits())
            return next(e for e in entries if e.profile_id == ProfileId("claude"))

        first = claude_entry()
        assert first.stale_source == "usage API"
        assert [(w.label, w.used_percent) for w in first.windows] == [("5h", 7.0), ("week", 41.0)]
        assert asked == ["Bearer tok-not-real-000"]

        write_limits_key(config_path, "claude_limits_source", "status-line")
        second = claude_entry()
        assert second.stale_source != "usage API"
        assert second.windows == (), "no hop file under the scratch state directory"
        assert asked == ["Bearer tok-not-real-000"], "the API was not asked again"
    finally:
        connection.close()


async def test_a_projects_history_asks_the_installed_agents_and_knows_what_is_open(
    home: Path, paths: ProductionPaths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent this host lacks lists nothing, so no project says it did not answer; and the
    conversation a hook named for a session is the one the backend says it is in."""
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks
    from remote_agents.composition import tui as composition
    from remote_agents.composition.backend import compose_backend
    from remote_agents.config import load_config
    from remote_agents.domain.models import ProfileId, SessionId
    from remote_agents.domain.profiles import ProfileCompatibility, closed_profiles

    monkeypatch.setattr(
        composition,
        "probe_profiles",
        lambda *_args, **_kwargs: tuple(
            ProfileCompatibility(
                profile.profile_id, str(profile.profile_id) == "claude", None, "unknown", "absent"
            )
            for profile in closed_profiles()
        ),
    )
    session_id = SessionId.new()
    FileConversationMarks(paths.activity_directory).record(str(session_id), "conversation-1")
    # A Codex session whose hook never reported is known by the thread it was bound to.
    bound = SessionId.new()
    binding = paths.activity_directory / "thread-binding"
    binding.mkdir(mode=0o700)
    threads = binding / "threads"
    threads.mkdir(mode=0o700)
    (threads / "thread-1").write_text(str(bound), encoding="ascii")
    (threads / "thread-1").chmod(0o600)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        backend = compose_backend(load_config(_config_file(home, paths)), connection, paths)

        capabilities = await backend.conversations.capabilities()
        assert [item.profile_id for item in capabilities] == [ProfileId("claude")]
        assert backend.conversation_of(session_id) == "conversation-1"
        assert backend.conversation_of(bound) == "thread-1"
        assert backend.conversation_of(SessionId.new()) is None
    finally:
        connection.close()
