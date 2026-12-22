"""Choosing a project opens its sessions: what runs, `New session`, then every agent's history.

Which rows there are and in what order is `application/project_sessions.py`'s, tested there.
What is tested here is that this surface draws them, where the cursor rests, and what the owner
sees while an agent is slow, silent, or the project is gone.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, backend_for
from rich.cells import cell_len
from textual.widgets import OptionList
from tui_feedback import announcements
from tui_feedback import status as _status

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.dashboard import DashboardScreen
from remote_agents.adapters.tui.screens.launch import ProfilesScreen
from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import CreatedProject, CreateProjectCommand
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.projects import ProjectIdentity

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_LONG = "Rework the limits pane so that every agent's windows line up on their right edge"


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("dev-area", "infra")

    def create(self, command: CreateProjectCommand) -> CreatedProject:
        identity = ProjectIdentity(area=command.area, name=command.name)
        return CreatedProject(identity, Path("/dev") / command.area / command.name)


class _Launcher(SessionUseCaseDouble):
    def __init__(self, *records: SessionRecord) -> None:
        self.records = records
        self.failure: Exception | None = None

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        if self.failure is not None:
            raise self.failure
        return self.records


class _Conversations:
    """One page of history, answered once `answered` is set."""

    def __init__(self, *rows: ConversationSummary, unanswered: tuple[str, ...] = ()) -> None:
        self.rows = rows
        self.unanswered = tuple(ProfileId(name) for name in unanswered)
        self.answered = asyncio.Event()
        self.answered.set()

    async def catalogue(self, query) -> ConversationCataloguePage:
        await self.answered.wait()
        return ConversationCataloguePage(self.rows, query.page, 1, unanswered=self.unanswered)


class _Paged(_Conversations):
    """A history longer than one page, cut the way the real catalogue cuts it."""

    def __init__(self, *rows: ConversationSummary) -> None:
        super().__init__(*rows)
        self.asked: list[int] = []
        self.failure: Exception | None = None

    async def catalogue(self, query) -> ConversationCataloguePage:
        self.asked.append(query.page)
        await self.answered.wait()
        if self.failure is not None:
            raise self.failure
        start = (query.page - 1) * query.page_size
        return ConversationCataloguePage(
            self.rows[start : start + query.page_size],
            query.page,
            max(1, -(-len(self.rows) // query.page_size)),
            unanswered=self.unanswered,
        )


def _long_history(count: int = 25) -> tuple[ConversationSummary, ...]:
    return tuple(_past("claude", hours, f"conversation {hours}") for hours in range(1, count + 1))


def _session(profile: str, sequence: int) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId(profile),
        SessionDisplayIdentity("existing", profile, "regular", sequence),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _past(profile: str, hours: int, description: str | None) -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{hours:016d}"),
        ProfileId(profile),
        ProjectId("opaque-existing"),
        ConversationState.RESUMABLE,
        datetime.now(UTC) - timedelta(hours=hours),
        description,
    )


def _app(
    launcher: _Launcher | None = None,
    conversations: object | None = None,
    *,
    schedules: object | None = None,
    found: tuple[CatalogProject, ...] = (_PROJECT,),
) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=launcher or _Launcher(),  # type: ignore[arg-type]
                projects=_Creator(),  # type: ignore[arg-type]
                refresh_catalogue=lambda: found,
                catalogue=(_PROJECT,),
                conversations=conversations,  # type: ignore[arg-type]
                schedules=schedules,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


async def _open(app: RemoteAgentsTui, pilot) -> OptionList:
    await pilot.pause()
    assert isinstance(app.screen, DashboardScreen)
    await app.screen.choose("opaque-existing")
    await pilot.pause()
    assert isinstance(app.screen, ProjectSessionsScreen)
    return app.screen.query_one("#choices", OptionList)


async def _settled(app: RemoteAgentsTui, pilot) -> None:
    """Once the screen's own read has been drawn."""
    await app.workers.wait_for_complete()
    await pilot.pause()


def _rows(choices: OptionList) -> list[str]:
    return [str(option.prompt).rstrip() for option in choices.options]


def _under_cursor(choices: OptionList) -> str:
    assert choices.highlighted is not None
    return str(choices.get_option_at_index(choices.highlighted).prompt).rstrip()


@pytest.mark.parametrize("width", [100, 50])
async def test_the_rows_are_the_projects_sessions_in_order_at_any_width(width: int) -> None:
    app = _app(
        _Launcher(_session("codex", 1), _session("claude", 2)),
        _Conversations(_past("cursor-agent", 2, _LONG), _past("opencode", 50, None)),
        schedules=object(),
    )
    async with app.run_test(size=(width, 30)) as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        rows = _rows(choices)
        assert "codex" in rows[0] and "#1" in rows[0]
        assert "claude" in rows[1] and "#2" in rows[1]
        assert rows[2] == "New session"
        assert rows[3].split()[:4] == ["grok", "2h", "Rework", "the"]
        assert rows[4].split() == ["opencode", "2d", "(no", "description)"]
        assert rows[-2:] == ["All schedules", "Back"]
        room = choices.scrollable_content_region.width
        assert all(cell_len(row) <= room for row in rows)
        assert (_LONG in rows[3]) is (width == 100), "cut with an ellipsis only where it must be"


async def test_the_cursor_rests_on_new_session_which_starts_nothing() -> None:
    """DEC-007: a held or queued enter arriving here opens the agent choice, which rests on
    Back. A session above it or a conversation under it would be opened or resumed instead."""
    app = _app(_Launcher(_session("codex", 1)), _Conversations(_past("claude", 1, "Fix it")))
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        assert _under_cursor(choices) == "New session", "before the read"
        await _settled(app, pilot)
        assert _under_cursor(choices) == "New session", "and after it"


async def test_reading_again_keeps_the_cursor_on_the_row_the_owner_chose() -> None:
    launcher = _Launcher(_session("codex", 1))
    app = _app(launcher, _Conversations(_past("claude", 1, "Fix it"), _past("codex", 2, "Then")))
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        await pilot.press("down", "down")
        assert "Then" in _under_cursor(choices)

        launcher.records = (*launcher.records, _session("opencode", 2))
        await app.screen.refresh_contents()
        await _settled(app, pilot)

        assert "opencode" in _rows(choices)[1], "the new session is listed"
        assert "Then" in _under_cursor(choices)


async def test_a_silent_agent_is_named_and_the_rest_is_shown() -> None:
    app = _app(
        conversations=_Conversations(_past("claude", 1, "Fix it"), unanswered=("cursor-agent",))
    )
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        rows = _rows(choices)
        assert "Fix it" in rows[1]
        assert rows[2] == "grok did not answer"
        assert choices.get_option_at_index(2).disabled, "a line to read, not a row to choose"


async def test_a_project_with_no_history_says_so() -> None:
    app = _app(conversations=_Conversations())
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        assert _rows(choices)[:2] == ["New session", "No earlier sessions"]
        assert choices.get_option_at_index(1).disabled


async def test_a_history_nobody_answered_for_is_not_called_empty() -> None:
    app = _app(conversations=_Conversations(unanswered=("codex",)))
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        assert "codex did not answer" in _rows(choices)
        assert "No earlier sessions" not in _rows(choices)


async def test_a_project_that_is_gone_says_so_and_offers_back() -> None:
    app = _app(conversations=_Conversations(), found=())
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        assert _rows(choices) == ["Back"]
        assert "The project is no longer available." in _status(app)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)


async def test_a_slow_agent_holds_neither_new_session_nor_the_way_back() -> None:
    conversations = _Conversations(_past("claude", 1, "Fix it"))
    conversations.answered.clear()
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)

        assert _rows(choices) == ["New session", "Back"]
        assert "Reading" in _status(app)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)

        conversations.answered.set()
        await _settled(app, pilot)
        assert isinstance(app.screen, DashboardScreen), "a late answer draws nowhere"


async def test_sessions_that_cannot_be_read_leave_new_session_in_place() -> None:
    launcher = _Launcher()
    app = _app(launcher, _Conversations())
    async with app.run_test() as pilot:
        await pilot.pause()
        launcher.failure = OSError("the store is locked")
        choices = await _open(app, pilot)
        await _settled(app, pilot)

        assert _rows(choices) == ["New session", "Back"]
        assert "could not be read" in _status(app)
        assert any("the store is locked" in text for text in announcements(app))


async def test_new_session_opens_the_agent_choice_with_a_fresh_selection() -> None:
    app = _app(conversations=_Conversations())
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _settled(app, pilot)
        await pilot.press("enter")
        await pilot.pause()

        assert isinstance(app.screen, ProfilesScreen)
        assert app.selection.project == _PROJECT
        assert app.selection.profile is None


async def test_a_host_that_keeps_no_schedules_offers_none() -> None:
    app = _app(conversations=_Conversations())
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        assert not any("chedule" in row for row in _rows(choices))


async def _down_to(app: RemoteAgentsTui, pilot, wanted: str, presses: int) -> int:
    """Arrow down as the owner does, and answer how many presses reached the row."""
    choices = app.screen.query_one("#choices", OptionList)
    for pressed in range(1, presses + 1):
        await pilot.press("down")
        await _settled(app, pilot)
        if _under_cursor(choices).endswith(wanted):
            return pressed
    raise AssertionError(f"{presses} presses did not reach {wanted!r}: {_rows(choices)}")


async def test_a_long_history_scrolls_to_its_last_row() -> None:
    """DEC-050: nothing says "older"; the next page is read as the cursor nears the end, and it
    goes under the rows already there without moving the cursor."""
    conversations = _Paged(*_long_history())
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        assert conversations.asked == [1], "opening the screen reads one page"

        await _down_to(app, pilot, "conversation 7", 7)
        assert conversations.asked == [1]
        await _down_to(app, pilot, "conversation 8", 1)
        assert conversations.asked == [1, 2], "read before the cursor reaches the end"
        assert _under_cursor(choices).endswith("conversation 8"), "and the cursor stayed"

        assert await _down_to(app, pilot, "conversation 25", 17) == 17, "one press per row"
        assert conversations.asked == [1, 2, 3]
        rows = _rows(choices)
        assert [row.split()[-1] for row in rows[1:-1]] == [str(n) for n in range(1, 26)]
        assert rows[-1] == "Back"


async def test_reading_again_keeps_every_loaded_page_and_the_cursor() -> None:
    conversations = _Paged(*_long_history())
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        await _down_to(app, pilot, "conversation 15", 15)
        conversations.asked.clear()

        await app.screen.refresh_contents()
        await _settled(app, pilot)

        assert conversations.asked == [1, 2]
        assert _under_cursor(choices).endswith("conversation 15")


async def test_a_conversation_that_moved_a_page_down_is_listed_once() -> None:
    conversations = _Paged(*_long_history())
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        conversations.rows = (_past("codex", 0, "just started"), *conversations.rows)
        await _down_to(app, pilot, "conversation 12", 12)

        words = [row.split()[-1] for row in _rows(choices)]
        assert words.count("10") == 1


async def test_a_slow_older_page_holds_neither_the_cursor_nor_a_second_read() -> None:
    conversations = _Paged(*_long_history())
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        conversations.answered.clear()
        await pilot.press(*["down"] * 10)
        await pilot.pause()
        assert _under_cursor(choices).endswith("conversation 10")
        assert conversations.asked == [1, 2], "one read, not one for each press"
        assert "older" in _status(app)

        conversations.answered.set()
        await _settled(app, pilot)
        assert _under_cursor(choices).endswith("conversation 10")
        assert "older" not in _status(app)
        assert any(row.endswith("conversation 20") for row in _rows(choices))


async def test_an_older_page_that_cannot_be_read_keeps_the_rows_and_is_asked_again() -> None:
    conversations = _Paged(*_long_history())
    app = _app(conversations=conversations)
    async with app.run_test() as pilot:
        choices = await _open(app, pilot)
        await _settled(app, pilot)
        conversations.failure = OSError("the disk is gone")
        await _down_to(app, pilot, "conversation 8", 8)
        assert any("the disk is gone" in text for text in announcements(app))
        assert any(row.endswith("conversation 10") for row in _rows(choices))

        conversations.failure = None
        await _down_to(app, pilot, "conversation 9", 1)
        assert any(row.endswith("conversation 20") for row in _rows(choices))


async def test_resume_in_the_palette_returns_to_the_projects() -> None:
    """The way to an earlier session is its project now."""
    app = _app(conversations=_Conversations(_past("claude", 1, "Fix it")))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _settled(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ProfilesScreen)

        await app.action_resume()
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
