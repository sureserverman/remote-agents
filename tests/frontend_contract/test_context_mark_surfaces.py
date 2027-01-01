"""The owner's rollover threshold, marked the same way on both surfaces (BL-119, DEC-033).

Read off what each surface renders: the bot's list row and detail, the local surface's row and
detail. Nothing is typed and nothing is pushed: the mark is a line, at or over the profile's
figure, for a running session whose context ceiling is known.
"""

from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_screens import joined
from opencode_models import FLASH, PRO, model_list, opencode_database, service_record
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.agents.agy.context import divider_context
from remote_agents.adapters.agents.cursor.grok_context import header_context
from remote_agents.adapters.agents.opencode.usage import ModelWindows, OpenCodeUsageReader
from remote_agents.adapters.agents.pi.context import footer_context
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, UsageQuery

MARK = "context 83% - roll over?"

#: A token count against a million, or a reader's whole answer.
Reading = int | AgentUsage | None


def _record(slug: str = "opaque-editor", profile: str = "claude") -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId(slug),
        ProfileId(profile),
        SessionDisplayIdentity(slug, profile, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def inspect(self, _query):
        return None

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


def _usage(used: Reading, limit: int | None = 1_000_000):
    async def usage(_session_id: SessionId) -> AgentUsage | None:
        if not isinstance(used, int):
            return used
        return AgentUsage(context=ContextWindow(used, limit))

    return usage


def _plain(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


async def _telegram(record: SessionRecord, used: Reading, mark_at: dict[str, int]) -> str:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), usage=_usage(used), mark_at=mark_at),
    )
    page = _plain((await boundary.sessions._sessions_reply(records=(record,))).text)
    detail = joined(_plain((await boundary.sessions._detail_reply(str(record.session_id))).text))
    return page + "\n" + detail


async def _tui(record: SessionRecord, used: Reading, mark_at: dict[str, int]) -> str:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                usage=_usage(used),
                mark_at=mark_at,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test(size=(160, 40)) as pilot:
        records = await app.read_sessions()
        await app.refresh_context_windows(records)
        parts = app.row_parts(record)
        row = f"{parts.gauge or '-'} {parts.note or ''}"
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        detail = "\n".join(str(option.prompt) for option in choices.options)
    return row + "\n" + detail


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_session_over_its_figure_is_marked_on_the_row_and_the_detail(
    surface: str, render
) -> None:
    shown = await render(_record(), 830_000, {"claude": 80})

    assert shown.count(MARK) == 2, (surface, shown)


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_session_under_its_figure_is_not_marked(surface: str, render) -> None:
    shown = await render(_record(), 790_000, {"claude": 80})

    assert "roll over?" not in shown, surface


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_no_threshold_marks_nothing(surface: str, render) -> None:
    assert "roll over?" not in await render(_record(), 990_000, {}), surface


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_another_profile_s_figure_does_not_mark_this_one(surface: str, render) -> None:
    assert "roll over?" not in await render(_record(), 990_000, {"codex": 50}), surface


def _opencode_reading(home: Path, count: int, listed: dict) -> AgentUsage | None:
    """What the shipped reader answers for a session of this count, with these models listed."""
    service_record(home, "http://127.0.0.1:49374")
    windows = ModelWindows(
        home=home,
        transport=lambda *_: (200, model_list(listed)),
        listens=lambda *_: True,
    )
    return OpenCodeUsageReader(
        database=opencode_database(home, (count, FLASH)), windows=windows
    ).read(UsageQuery(ProfileId("opencode"), home, datetime.now(UTC), resume_source_id="ses_1"))


def _grok_reading(figures: str, minutes: int = 0) -> AgentUsage:
    """What a Grok session answers when its pane drew this header so many minutes ago."""
    context = header_context(f"\n  /fixture/workspace      {figures} │ [Dashboard]\n")
    assert context is not None
    seen = datetime.now(UTC) - timedelta(minutes=minutes)
    return AgentUsage(context=replace(context, seen_at=seen), observed_at=seen)


def _antigravity_reading(percent: int, minutes: int = 0) -> AgentUsage:
    """What an Antigravity session answers when its box had this mark so many minutes ago."""
    context = divider_context(f"{'─' * 50}\n>\n{'─' * 38} ctx {percent}% ──\n? for shortcuts\n")
    assert context is not None
    seen = datetime.now(UTC) - timedelta(minutes=minutes)
    return AgentUsage(context=replace(context, seen_at=seen), observed_at=seen)


def _reading_of(profile: str, home: Path) -> Reading:
    """830k of a million. Each figure but Claude's and Codex's comes from the agent's reader.

    One read off a screen is minutes old: in seconds, two pages drawn in turn can differ by one."""
    if profile == "opencode":
        return _opencode_reading(home, 830_000, {FLASH: 1_000_000})
    if profile == "cursor-agent":
        return _grok_reading("830k / 1M", minutes=3)
    if profile == "pi":
        context = footer_context(f"{'─' * 50}\n\n{'─' * 50}\n~/project\n83.0%/1.0M (auto)\n")
        assert context is not None
        return AgentUsage(context=context)
    if profile == "agy":
        return _antigravity_reading(83, minutes=3)
    return 830_000


def _context_rows(shown: str) -> list[str]:
    return [line for line in shown.splitlines() if line.startswith("context  ")]


@pytest.mark.parametrize("state", [SessionState.RUNNING, SessionState.PRESERVED])
@pytest.mark.parametrize("profile", [str(p.profile_id) for p in closed_profiles()])
async def test_both_details_draw_the_same_context_line(
    tmp_path: Path, profile: str, state: SessionState, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever states the figure, and in any state that has a page (BL-231)."""
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    reading = _reading_of(profile, tmp_path)
    record = replace(_record(profile=profile), state=state)

    bot = _context_rows(await _telegram(record, reading, {}))
    console = _context_rows(await _tui(record, reading, {}))

    assert len(bot) == 1 and bot[0].startswith("context  ███████░ 83%")
    assert console == bot


@pytest.mark.parametrize("reading", [None, AgentUsage(), AgentUsage(awaits_screen=True)])
async def test_the_console_draws_no_context_line_for_no_figure(reading: Reading) -> None:
    assert _context_rows(await _tui(_record(), reading, {})) == []


@pytest.mark.parametrize("profile", [str(p.profile_id) for p in closed_profiles()])
async def test_a_published_window_draws_the_same_percentage_on_both_surfaces(
    tmp_path: Path, profile: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    reading = _reading_of(profile, tmp_path)
    record = _record(profile=profile)

    row = (await _tui(record, reading, {profile: 80})).splitlines()[0]
    bot = await _telegram(record, reading, {profile: 80})

    assert row == f"███████░ 83% {MARK}"
    # Antigravity states its share and no count, so none is shown.
    assert "███████░ 83%" in bot
    assert ("830k / 1.0M" in bot) is (profile != "agy")
    assert bot.count(MARK) == 2


async def test_an_opencode_model_nobody_lists_draws_its_count_and_no_percentage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    reading = _opencode_reading(tmp_path, 830_000, {PRO: 1_000_000})
    record = _record(profile="opencode")

    row = (await _tui(record, reading, {"opencode": 80})).splitlines()[0]
    bot = await _telegram(record, reading, {"opencode": 80})

    assert row == "830k "
    assert bot.count("830k") == 2, "the list row and the session's own screen"
    assert "%" not in bot and "█" not in bot


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_reading_off_the_screen_is_named_and_aged_on_the_detail(
    surface: str, render
) -> None:
    """DEC-107: the row draws the bar, and the detail says where it came from."""
    shown = await render(_record(profile="cursor-agent"), _grok_reading("17k / 256k", 4), {})

    line = "█░░░░░░░ 7% · 17.0k / 256k · read from the screen 4m ago"
    assert shown.count(line) == 1, (surface, shown)


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_share_with_no_count_is_drawn_alone(surface: str, render) -> None:
    shown = await render(_record(profile="agy"), _antigravity_reading(5, 4), {})

    assert shown.count("█░░░░░░░ 5% · read from the screen 4m ago") == 1, (surface, shown)
    assert "None" not in shown and " / " not in shown, (surface, shown)


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_reported_figure_is_not_called_a_screen_reading(surface: str, render) -> None:
    assert "screen" not in await render(_record(), 830_000, {"claude": 80}), surface


async def test_the_console_detail_s_line_and_mark_come_from_one_read() -> None:
    """Two reads can disagree: a mark at 83% beside a line at 61%, a minute apart."""
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    record = _record(profile="cursor-agent")
    reads = []

    async def usage(_session_id: SessionId) -> AgentUsage:
        reads.append(_session_id)
        return _grok_reading("830k / 1M")

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                usage=usage,
                mark_at={"cursor-agent": 80},
            ),
            profiles=(ProfileAvailability("cursor-agent", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        # No row was drawn first: a detail can be the first thing a process shows.
        app._context_windows = {}
        reads.clear()
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        detail = "\n".join(str(option.prompt) for option in choices.options)

    assert "830k / 1.0M · read from the screen" in detail
    assert MARK in detail
    assert len(reads) == 1
