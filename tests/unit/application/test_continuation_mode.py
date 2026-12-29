"""A continuation starts on the last mode its source was confirmed on (DEC-133, WF-CONT-002)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.permission_bindings import SQLitePermissionBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.application.permission_presets import PermissionSettings, SessionPermissions
from remote_agents.composition.limits_source import ConfigPermissionSetting
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset

ASK = PermissionPreset.ASK
APPROVE = PermissionPreset.APPROVE_FOR_ME
FULL = PermissionPreset.FULL_ACCESS
OWN = PermissionPreset.PROVIDER_DEFAULT
CLAUDE = ProfileId("claude")


class _Source:
    """A running session over the real store, and what a successor of it would start on."""

    def __init__(self, folder: Path) -> None:
        self.connection = open_database(folder / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.bindings = SQLitePermissionBindings(self.connection)
        config = folder / "config.toml"
        config.write_text("")
        self.default = ConfigPermissionSetting(config)
        self.permissions = SessionPermissions(
            PermissionSettings(self.default, profiles={CLAUDE: tuple(PermissionPreset)}),
            self.bindings,
            self.store,
        )
        self.session = SessionId.new()

    async def launch(self, preset: PermissionPreset, *, confirmed: bool = True) -> None:
        record = SessionRecord(
            self.session,
            ProjectId("fixture-project"),
            CLAUDE,
            SessionDisplayIdentity("fixture-project", "claude", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
        await self.store.save(record, permissions=preset)
        if confirmed:
            await self.confirm(preset)

    async def confirm(self, preset: PermissionPreset) -> None:
        assert await self.bindings.mark_applied(self.session, preset, "daemon-1")

    async def ask_for(self, preset: PermissionPreset) -> None:
        await self.bindings.set_requested(self.session, preset)

    async def fail(self, preset: PermissionPreset, daemon: str | None = None) -> None:
        assert await self.bindings.mark_failed(
            self.session, "the pane is busy", requested=preset, daemon=daemon
        )

    async def successor(self) -> PermissionPreset | None:
        return await self.permissions.resolve(CLAUDE, None, self.session)


@pytest.fixture
def source(tmp_path):
    value = _Source(tmp_path)
    yield value
    value.connection.close()


async def test_a_failed_change_leaves_the_successor_on_the_confirmed_mode(source) -> None:
    await source.launch(FULL)
    await source.ask_for(ASK)
    await source.confirm(ASK)
    await source.ask_for(APPROVE)
    await source.fail(APPROVE)
    assert await source.successor() is ASK


async def test_a_change_that_was_undone_leaves_the_successor_on_the_confirmed_mode(source) -> None:
    await source.launch(FULL)
    await source.ask_for(ASK)
    await source.confirm(ASK)
    await source.ask_for(APPROVE)
    assert await source.bindings.restore_requested(source.session, FULL, replacing=APPROVE)
    assert await source.successor() is ASK


async def test_a_pick_confirmed_too_late_and_undone_is_not_handed_on(source) -> None:
    """The owner was told it was not changed, so its late confirmation is no mode of theirs."""
    await source.launch(ASK)
    await source.ask_for(FULL)
    await source.confirm(FULL)
    assert await source.bindings.restore_requested(source.session, ASK, replacing=FULL)
    assert await source.successor() is ASK


@pytest.mark.parametrize(
    ("launched", "asked", "expected"),
    [
        (FULL, ASK, ASK),
        (ASK, FULL, ASK),
        (FULL, APPROVE, APPROVE),
        (APPROVE, ASK, ASK),
        (OWN, FULL, OWN),
        (OWN, ASK, ASK),
    ],
)
@pytest.mark.parametrize("failed", [True, False])
async def test_with_nothing_confirmed_the_successor_takes_the_stricter_choice(
    source, launched, asked, expected, failed
) -> None:
    await source.launch(launched, confirmed=False)
    await source.ask_for(asked)
    if failed:
        await source.fail(asked)
    assert await source.successor() is expected


async def test_a_session_launched_before_choices_were_stored_never_hands_on_a_failed_pick(
    source,
) -> None:
    """What it was launched with is not known, so the current default stands in for it."""
    await source.default.write(CLAUDE, APPROVE)
    await source.launch(ASK, confirmed=False)
    source.connection.execute("DELETE FROM session_permissions")
    source.connection.commit()
    await source.ask_for(FULL)
    await source.fail(FULL)
    assert await source.successor() is APPROVE


@pytest.mark.parametrize("daemon", [None, "daemon-1"])
async def test_a_mode_kept_through_a_failure_is_still_applied_again(source, daemon) -> None:
    """The apply may have landed or not, so the kept mode must not read as being on the pane."""
    await source.launch(ASK)
    await source.ask_for(FULL)
    await source.fail(FULL, daemon)
    state = await source.bindings.state(source.session)
    assert (state.applied, state.confirmed) == (None, ASK)

    await source.ask_for(ASK)
    state = await source.bindings.state(source.session)
    assert (state.failure, state.applied, state.confirmed) == (None, None, ASK)
    assert await source.bindings.applied_at(source.session) is None

    await source.confirm(ASK)
    state = await source.bindings.state(source.session)
    assert (state.applied, state.confirmed) == (ASK, ASK)


async def test_a_refused_default_model_does_not_unsettle_the_confirmed_mode(source) -> None:
    await source.launch(ASK)
    await source.bindings.mark_model_failed(source.session, "unknown model", requested=ASK)
    await source.ask_for(APPROVE)
    await source.ask_for(ASK)
    state = await source.bindings.state(source.session)
    assert (state.applied, state.model_failure) == (ASK, "unknown model")
