"""The strip under the Settings list: what the row under the cursor holds, and what Enter does.

A press acts at once (DEC-169), so what it costs is on the screen before it. The rows are one line
each and have no room for that, so the strip says it for the row the cursor is on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import settings_page
from rich.cells import cell_len
from settings_backend import whole_backend
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE
from remote_agents.application.host_remote_control import OPENCODE_PAIRING_TITLE
from remote_agents.application.permission_presets import PERMISSION_EFFECT
from remote_agents.application.resume_setting import RESUME_TITLE
from remote_agents.application.rollover_setting import ROLLOVER_TITLE
from remote_agents.domain.remote_control import (
    HostConnection,
    RemoteControlDefault,
    RemoteControlState,
)
from remote_agents.ports.limit_account import AccountId

ON, OFF = RemoteControlDefault.ON, RemoteControlDefault.OFF
_DECLARED = {str(d.profile_id): d for d in provider_descriptors()}
CLAUDE, GROK, OPENCODE = (
    _DECLARED[name].limits_source for name in ("claude", "cursor-agent", "opencode")
)
AGY_DEFAULT = _DECLARED["agy"].remote_control_default
CODEX, AGY = (_DECLARED[name].remote_control for name in ("codex", "agy"))


def _app(
    tmp_path: Path, *, hosts: Mapping[str, HostConnection] | None = None, **fields: object
) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=whole_backend(hosts=hosts, **fields),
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
async def test_the_strip_is_four_lines_and_more_only_for_a_row_that_needs_them(
    hosts, tmp_path: Path
) -> None:
    app = _app(tmp_path, hosts=hosts)
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(app, pilot)
        for row in settings_page.rows(app):
            assert settings_page.highlighted(app) == row.id
            lines = settings_page.strip_lines(app)
            assert max(map(cell_len, lines)) <= 78, lines
            assert app.screen.query_one("#strip").size.height == max(4, len(lines)) <= 12
            await pilot.press("down")
            await pilot.pause()


async def test_a_terminal_too_small_for_the_text_says_where_it_was_cut(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(40, 14)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, AGY.title)
        lines = settings_page.strip_lines(app)
        assert len(lines) == 7 and lines[-1].endswith("…"), lines
        assert "Enter sets: on. " in settings_page.strip(app), "the cost is what is said first"


async def test_a_narrow_pane_still_says_the_whole_cost(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(50, 40)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, CODEX.title)
        assert CODEX.cautions[RemoteControlState.ACTIVE] in settings_page.strip(app)


async def _click(app: RemoteAgentsTui, pilot, title: str, *, times: int = 1) -> None:  # noqa: ANN001
    choices = app.screen.query_one("#choices", OptionList)
    target = choices.get_option_index(settings_page.row_id(app, title))
    # Keep the cursor where it was while bringing the clicked row into view.
    choices.scroll_to(y=target, animate=False, immediate=True)
    await pilot.pause()
    line = target - choices.scroll_offset.y
    # The list's border takes the first line and the first cell.
    await pilot.click("#choices", offset=(6, line + 1), times=times)
    await pilot.pause()


@pytest.mark.parametrize("times", [1, 2], ids=["click", "double click"])
async def test_a_click_on_another_row_says_what_it_costs_and_changes_nothing(
    tmp_path: Path, times: int
) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(app, pilot)
        setting = app._services.backend.limit_accounts[AccountId("opencode")]
        title = setting.spec.title
        await _click(app, pilot, title, times=times)
        assert settings_page.highlighted(app) == settings_page.row_id(app, title)
        assert "Enter sets: on" in settings_page.strip(app)
        assert await setting.port.read() == "off", "a press acted before its cost was drawn"

        # Now it has been said, and one more click is the press.
        await asyncio.sleep(0.6)
        await _click(app, pilot, title)
        assert await setting.port.read() == "usage-api"


@pytest.mark.parametrize(
    "state", [HostConnection.CONNECTED, HostConnection.DISABLED, HostConnection.ERRORED]
)
async def test_no_row_loses_a_word_on_the_smallest_terminal(
    tmp_path: Path, state: HostConnection
) -> None:
    app = _app(tmp_path, hosts={"codex": state, "agy": state})
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(app, pilot)
        for row in settings_page.rows(app):
            title = settings_page.full_title(app, row.id)
            await settings_page.move_to(app, pilot, title)
            await pilot.pause()
            whole = " ".join(" ".join(app.screen._rows[row.id].said).split())
            assert settings_page.strip(app) == whole
            strip = app.screen.query_one("#strip")
            assert strip.region.height == strip.styles.height.value, "it is drawn past the edge"
            choices = app.screen.query_one("#choices", OptionList)
            line = choices.highlighted - choices.scroll_offset.y
            assert 0 <= line < choices.scrollable_content_region.height, "the row is out of sight"


async def test_page_up_keeps_the_cursor_on_a_row(tmp_path: Path) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(80, 24)) as pilot:
        await _open(app, pilot)
        await pilot.press("down", "down", "pageup")
        await pilot.pause()
        first = settings_page.rows(app)[0]
        assert settings_page.highlighted(app) == first.id


@pytest.mark.parametrize("title", ["Codex launch permissions", OPENCODE_PAIRING_TITLE])
async def test_a_row_that_opens_a_list_says_so(tmp_path: Path, title: str) -> None:
    app = _app(tmp_path)
    async with app.run_test(size=(120, 45)) as pilot:
        await _open(app, pilot)
        await settings_page.move_to(app, pilot, title)
        assert "Enter opens a list to pick from." in " ".join(settings_page.strip(app).split())


@pytest.mark.parametrize("size", [(80, 24), (120, 45)])
async def test_a_notice_leaves_the_strip_to_be_read(tmp_path: Path, size: tuple[int, int]) -> None:
    """What a press costs is on the screen before it (DEC-169), whatever was just announced."""
    app = _app(tmp_path, hosts={"agy": HostConnection.DISABLED})
    async with app.run_test(size=size, notifications=True) as pilot:
        await _open(app, pilot)
        for _ in range(2):
            app.screen.announce("It was read again, and is not what this row showed. " * 2)
        for title in ("Claude Remote Control", AGY.title):
            await settings_page.move_to(app, pilot, title)
            await pilot.pause()
            strip = app.screen.query_one("#strip").region
            notices = [notice.region for notice in app.screen.query("Toast")]
            assert notices
            assert not any(notice.overlaps(strip) for notice in notices), (title, strip, notices)
