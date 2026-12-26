"""The strip under the Settings list: what the row under the cursor holds, and what Enter does.

A press acts at once (DEC-169), so what it costs is on the screen before it. The rows are one line
each and have no room for that, so the strip says it for the row the cursor is on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import settings_page
from backends import (
    FakeHostPairingService,
    SessionUseCaseDouble,
    backend_for,
    declared_remote_defaults,
    with_declared_limits,
)
from rich.cells import cell_len

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE
from remote_agents.application.host_remote_control import OPENCODE_PAIRING_TITLE
from remote_agents.application.permission_presets import PERMISSION_EFFECT, PermissionSettings
from remote_agents.application.resume_setting import RESUME_TITLE
from remote_agents.application.rollover_setting import ROLLOVER_TITLE
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
    RemoteControlState,
)

ON, OFF = RemoteControlDefault.ON, RemoteControlDefault.OFF
_DECLARED = {str(d.profile_id): d for d in provider_descriptors()}
CLAUDE, GROK, OPENCODE = (
    _DECLARED[name].limits_source for name in ("claude", "cursor-agent", "opencode")
)
AGY_DEFAULT = _DECLARED["agy"].remote_control_default
SWITCHES = {ProfileId(n): _DECLARED[n].remote_control for n in ("codex", "agy")}
CODEX, AGY = SWITCHES.values()


class _NoSessions(SessionUseCaseDouble):
    async def refresh_readiness(self) -> tuple:
        return ()

    async def list_sessions(self) -> tuple:
        return ()


class _Stored:
    def __init__(self, value: object) -> None:
        self.value = value

    async def read(self) -> object:
        return self.value

    async def write(self, value: object) -> None:
        self.value = value


class _Switch:
    """A switch of this computer with the words its vertical declares."""

    def __init__(self, spec, connection: HostConnection) -> None:  # noqa: ANN001
        self.spec = spec
        self.reading = HostRemoteControlStatus.observed(
            connection, server_name="workbench" if connection is HostConnection.CONNECTED else None
        )

    async def status(self) -> HostRemoteControlStatus:
        return self.reading


def _app(
    tmp_path: Path,
    *,
    hosts: Mapping[str, HostConnection] | None = None,
    **fields: object,
) -> RemoteAgentsTui:
    connections = {
        "codex": HostConnection.DISABLED,
        "agy": HostConnection.DISABLED,
        **(hosts or {}),
    }
    presets = AsyncMock()
    presets.read.return_value = PermissionPreset.ASK
    backend = backend_for(
        sessions=_NoSessions(),
        projects=object(),
        catalogue=(),
        refresh_catalogue=lambda: (),
        host_pairing=FakeHostPairingService(),
        host_remote_controls={
            agent: _Switch(spec, connections[str(agent)]) for agent, spec in SWITCHES.items()
        },
        remote_control_defaults=declared_remote_defaults(claude=_Stored(ON), agy=_Stored(OFF)),
    )
    backend = with_declared_limits(
        backend,
        claude=_Stored("status-line"),
        cursor_agent=_Stored("off"),
        opencode=_Stored("off"),
    )
    backend = replace(
        backend,
        **{
            "early_reset_notice": _Stored("1h"),
            "resume_after_limit": _Stored(True),
            "resume_interrupted": _Stored(True),
            "auto_rollover": _Stored(False),
            "permission_presets": PermissionSettings(
                presets,
                profiles={ProfileId("codex"): tuple(PermissionPreset)},
                names={ProfileId("codex"): "Codex", ProfileId("pi"): "Pi"},
            ),
            **fields,
        },
    )
    return RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=(),
            attach_argv=lambda _: (),
            preferences_path=tmp_path / "preferences.json",
        )
    )


async def _open(app: RemoteAgentsTui, pilot) -> None:  # noqa: ANN001
    await pilot.pause()
    await app.show_settings()
    await pilot.pause()
    await app.workers.wait_for_complete()


@pytest.mark.parametrize(
    ("title", "said"),
    [
        (CLAUDE.title, ("status line", f"Enter sets: {CLAUDE.labels['usage-api']}")),
        # Off, so what turning it on reads and calls is only in the label of the next value.
        (GROK.title, ("off", f"Enter sets: {GROK.labels['usage-api']}")),
        (OPENCODE.title, ("off", f"Enter sets: {OPENCODE.labels['usage-api']}")),
        ("Claude Remote Control", ("on", "Enter sets: off")),
        (AGY_DEFAULT.title, ("off", f"Enter sets: on. {AGY_DEFAULT.cautions[ON]}")),
        (CODEX.title, ("off", f"Enter sets: on. {CODEX.cautions[RemoteControlState.ACTIVE]}")),
        (EARLY_RESET_TITLE, ("for 1 hour", "Enter sets: ")),
        (RESUME_TITLE, ("on", "Enter sets: off")),
        (ROLLOVER_TITLE, ("off", "Enter sets: on")),
        ("Theme", ("night", "Enter sets: day")),
        ("Project order", ("recent first", "Enter sets: a–z")),
        ("Codex launch permissions", ("Ask me", PERMISSION_EFFECT)),
        ("Pi launch permissions", ("none", "Pi has no permissions to choose here.")),
        (OPENCODE_PAIRING_TITLE, ("running", "Host scope: ")),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
async def test_the_strip_says_what_the_row_holds_and_what_enter_sets(
    title, said, tmp_path: Path
) -> None:
    """Read by moving onto the row alone: nothing is pressed."""
    app = _app(tmp_path)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, title)
        held, then = said
        text = settings_page.strip(app)
        assert text.startswith(f"{title}: {held}"), text
        assert then in text, text


async def test_the_strip_is_about_the_first_row_as_the_page_opens(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert settings_page.strip(app) == "Claude Remote Control: on Enter sets: off"


async def test_the_strip_follows_a_press(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        await settings_page.press(app, pilot, CLAUDE.title)
        text = settings_page.strip(app)
        assert text.startswith(f"{CLAUDE.title}: {CLAUDE.labels['usage-api']}")
        assert text.endswith("Enter sets: status line")


async def test_a_switch_that_is_on_says_what_turning_it_off_ends(tmp_path: Path) -> None:
    app = _app(tmp_path, hosts={"agy": HostConnection.CONNECTED})
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, AGY.title)
        text = settings_page.strip(app)
        assert text.startswith(f"{AGY.title}: on")
        assert f"Enter sets: off. {AGY.cautions[RemoteControlState.INACTIVE]}" in text
        assert AGY.explanations[HostConnection.CONNECTED] in text
        assert "This computer's name there: workbench" in text


async def test_a_reading_that_opens_both_ways_says_what_each_costs(tmp_path: Path) -> None:
    app = _app(tmp_path, hosts={"codex": HostConnection.UNREACHABLE})
    async with app.run_test(size=(120, 60)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, CODEX.title)
        text = settings_page.strip(app)
        assert "Enter sets" not in text, "Enter asks which, so it sets neither"
        assert all(caution in text for caution in CODEX.cautions.values())


async def test_a_row_that_could_not_be_read_says_so_and_claims_no_next_value(
    tmp_path: Path,
) -> None:
    broken = AsyncMock()
    broken.read.side_effect = RuntimeError("offline")
    app = _app(tmp_path, resume_after_limit=broken)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, RESUME_TITLE)
        assert settings_page.strip(app) == f"{RESUME_TITLE} could not be read."
        broken.read.side_effect = None
        broken.read.return_value = True
        await app.screen.refresh_contents()
        broken.read.side_effect = RuntimeError("offline")
        await app.screen.refresh_contents()
        assert settings_page.strip(app).startswith(f"{RESUME_TITLE}: Last known: on")


@pytest.mark.parametrize(
    "hosts",
    [
        {},
        dict.fromkeys(("codex", "agy"), HostConnection.CONNECTED),
        dict.fromkeys(("codex", "agy"), HostConnection.UNREACHABLE),
    ],
    ids=["off", "on", "unknown"],
)
async def test_the_strip_is_at_most_four_lines_at_80x24_and_says_where_it_was_cut(
    hosts, tmp_path: Path
) -> None:
    app = _app(tmp_path, hosts=hosts)
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(app, pilot)
        heights, cut = set(), 0
        for row in settings_page.rows(app):
            assert settings_page.highlighted(app) == row.id
            lines = settings_page.strip_lines(app)
            assert 1 <= len(lines) <= 4, lines
            assert max(map(cell_len, lines)) <= 78, lines
            cut += lines[-1].endswith("…")
            heights.add(app.screen.query_one("#strip").size.height)
            # What Enter sets is above whatever was cut.
            if "Enter sets" in " ".join(app.screen._rows[row.id].said):
                assert "Enter sets: " in settings_page.strip(app)
            await pilot.press("down")
            await pilot.pause()
        assert cut, "no text here is long enough to test the cut"
        assert len(heights) == 1, "the list changes its height as the cursor moves"


async def test_a_narrow_pane_still_says_the_whole_cost(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(50, 40)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, CODEX.title)
        assert CODEX.cautions[RemoteControlState.ACTIVE] in settings_page.strip(app)
