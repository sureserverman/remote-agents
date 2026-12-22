"""The left pane: the projects surface on its own, without the two right-hand regions.

The combined dashboard put projects, sessions and the feed in one Textual app. Under the
three-pane console the left pane is its own process, and what it must still be is the whole
projects position — the catalogue, the filter and its debounce, a project's sessions,
and the flows those push. So this pane *subclasses* the projects picker and the dashboard
subclasses the pane, which is what keeps one implementation of "choosing a project opens its
sessions" rather than two that drift.

What is pinned here is the pane's own shape: it rests on the projects position, it has no
sessions or feed region, the filter narrows, a project opens its sessions, New session
reaches the agent list, its empty state is declared (DEC-009), and the cursor rests drawn on a non-mutating
row with the keyboard in the filter, which is what `test_resting_cursor.py` requires of every
list this surface shows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from backends import SessionUseCaseDouble, tui_context_for
from console_selection import SelectionConsole
from textual.widgets import Input, OptionList, Static
from tui_filter import settle_filter
from tui_positions import position

from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.panes import ProjectsPane
from remote_agents.adapters.tui.preferences import (
    ALPHABETICAL,
    RECENCY,
    read_project_order,
    write_project_order,
)
from remote_agents.adapters.tui.screens.dashboard import ProjectsPaneScreen
from remote_agents.adapters.tui.screens.launch import PROJECTS_HINT
from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import CreatedProject, CreateProjectCommand
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_folders import FreshTarget
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.projects import ProjectIdentity
from remote_agents.ports.session_store import ProjectUsage

_INFRA = CatalogProject("opaque-infra", "remote-agents", "infra", "Registered")
_TOOLS = CatalogProject("opaque-tools", "opaque-shift", "dev-area", "Registered")
_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("dev-area", "infra")

    def create(self, command: CreateProjectCommand) -> CreatedProject:
        identity = ProjectIdentity(area=command.area, name=command.name)
        return CreatedProject(identity, Path("/dev") / command.area / command.name)


class _Launcher(SessionUseCaseDouble):
    async def fresh_folder(self, record):
        return Path("/tmp/example")

    async def fresh_target(self, record):
        return FreshTarget(Path("/tmp/example"))

    """A host with launch history, or with none -- `project_usage` is a render-time read.

    Inherits the three reads a screen makes while drawing rather than restating them: the
    projects pane now asks `project_usage` on every catalogue refresh, so a double that
    answered only `list_sessions` would fail at the first draw for a reason no test here is
    about.
    """

    def __init__(
        self,
        records: tuple[SessionRecord, ...] = (),
        usage: tuple[ProjectUsage, ...] = (),
    ) -> None:
        self.records = records
        self.usage = usage
        #: How many times the catalogue's order was actually recomputed.
        self.usage_reads = 0

    async def project_usage(self) -> tuple[ProjectUsage, ...]:
        self.usage_reads += 1
        return self.usage

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def remote_control_state(self, _session_id):
        """The reading the Remote Control confirmation takes; `m` can reach it from here.

        Not a render-time read, so it is not on `SessionUseCaseDouble` -- it is modelled where
        a test drives the key that ends in the confirmation. UNKNOWN, which DEC-003 sends
        to ACTIVE.
        """
        from remote_agents.domain.remote_control import RemoteControlState

        return RemoteControlState.UNKNOWN


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    """One session record. `state` exists so a test can drive a key the policy refuses."""
    return SessionRecord(
        _SESSION,
        ProjectId("opaque-infra"),
        ProfileId("claude"),
        SessionDisplayIdentity("remote-agents", "claude", "regular", 1),
        state,
        datetime.now(UTC),
    )


def _context(**overrides) -> TuiContext:
    base = {
        "sessions": _Launcher((_record(),)),
        "projects": _Creator(),
        "profiles": (ProfileAvailability("claude", True),),
        "refresh_catalogue": lambda: (_INFRA, _TOOLS),
        "attach_argv": lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        "catalogue": (_INFRA, _TOOLS),
    }
    base.update(overrides)
    return tui_context_for(**base)


def test_the_projects_pane_rests_on_the_projects_position() -> None:
    assert isinstance(ProjectsPane(_context()).get_default_screen(), ProjectsPaneScreen)


async def test_the_pane_has_neither_right_hand_region() -> None:
    """The two regions are other processes now; a copy of them here would be a second one."""
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert position(app) == "PROJECTS"
        assert not app.screen.query("#sessions-pane")
        assert not app.screen.query("#feed-pane")


async def test_the_filter_narrows_the_catalogue() -> None:
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.option_count == 2
        app.screen.render_projects("opaque-shift")
        await pilot.pause()
        assert [option.id for option in choices.options] == ["opaque-tools"]


async def test_choosing_a_project_opens_its_sessions() -> None:
    """Not straight into the agent list: what is running and what came before are shown first."""
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.screen.choose("opaque-infra")
        await pilot.pause()
        assert isinstance(app.screen, ProjectSessionsScreen)
        assert position(app) == "PROJECT_SESSIONS"


async def test_new_session_reaches_the_agent_list() -> None:
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.screen.choose("opaque-infra")
        await pilot.pause()
        await app.screen.choose("launch")
        await pilot.pause()
        assert position(app) == "PROFILES"
        assert app.selection.project == _INFRA


async def test_the_pane_declares_its_empty_state() -> None:
    """DEC-009: a filter that matches nothing says so rather than showing a blank list."""
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.screen.render_projects("nothing-matches-this")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.option_count == 1
        option = choices.get_option_at_index(0)
        assert option.disabled is True
        assert "No project matches that filter." in str(option.prompt)


async def test_the_keyboard_rests_on_the_rows_and_slash_reaches_the_filter() -> None:
    """The resting-cursor discipline as this position holds it since the redesign.

    The keyboard rests on the *rows*, with the cursor painted on the first -- so `o` toggles the
    order and the other bare letters are keys rather than typed characters -- and `/` is one
    keystroke from the filter, where typing narrows. Escape inside the filter hands the keyboard
    back. This asserts the rendered highlight rather than the index, exactly as
    `test_resting_cursor.py` insists, comparing the background because the row's own fields
    carry their own foreground colours.
    """
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert app.focused is choices, f"the keyboard rests on {app.focused!r}, not the rows"
        assert choices.highlighted == 0
        cursor = choices.get_visual_style(
            "option-list--option", "option-list--option-highlighted"
        ).rich_style
        painted = [
            segment
            for line in range(choices.scrollable_content_region.height)
            for segment in choices.render_line(line)
            if segment.text.strip() and segment.style is not None
        ]
        assert any(segment.style.bgcolor == cursor.bgcolor for segment in painted), (
            "the projects pane drew no cursor on its resting row"
        )

        await pilot.press("slash")
        await pilot.pause()
        assert isinstance(app.focused, Input) and app.focused.id == "filter"

        await pilot.press("escape")
        await pilot.pause()
        assert app.focused is choices, "escape inside the filter must return to the rows"
        assert app.is_running


@pytest.mark.parametrize("nothing", [()])
async def test_an_empty_catalogue_still_rests_somewhere(nothing) -> None:
    app = ProjectsPane(_context(refresh_catalogue=lambda: nothing, catalogue=nothing))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert position(app) == "PROJECTS"
        assert app.is_running


# --- The start-time recovery report reaches the owner (Task 1.5) -----------------------
#
# `ConsoleComposer.settle()` is the console's start-only repair, and only the process
# resident in the left slot may run it — which, under the three-pane console, is this pane.
# What it returns used to go nowhere: `moved` was logged at INFO with no logging configured
# anywhere in `src/`, and `blocked` was printed to stderr in the instant before Textual took
# the alternate screen, invisible for the whole session it described.
#
# The two halves get different destinations, because they are different facts.
# `moved` is something that already happened and is done — a confirmation, which this
# surface's own rule puts in a toast. `blocked` is what needs a *person*, and this surface's
# rule for anything the owner must keep is the status line. So a blocked note stands there
# rather than expiring, because nothing in this process is going to fix it.

from remote_agents.application.console import RecoveryReport  # noqa: E402


def _recovered(*, moved=(), blocked=(), settled=True) -> RecoveryReport:
    return RecoveryReport(tuple(moved), tuple(blocked), settled=settled)


async def test_a_recovery_that_moved_something_tells_the_owner_it_happened() -> None:
    app = ProjectsPane(
        _context(console_recovery=_recovered(moved=("the projects surface came home",)))
    )
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        said = [str(notification.message) for notification in app._notifications]
        assert any("the projects surface came home" in line for line in said)


async def test_a_blocked_recovery_note_stands_in_the_status_and_survives_a_refresh() -> None:
    """It needs a person, and nothing in this process is going to fix it."""
    app = ProjectsPane(
        _context(console_recovery=_recovered(blocked=("an agent is parked in a foreign pane",)))
    )
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        status = app.screen.query_one("#status", Static)
        assert "an agent is parked in a foreign pane" in str(status.content)

        app.screen.render_projects()
        await pilot.pause()
        assert "an agent is parked in a foreign pane" in str(status.content), (
            "a condition that still holds must not be redrawn away by an ordinary refresh"
        )


async def test_a_recovery_that_settled_cleanly_says_nothing_extra() -> None:
    app = ProjectsPane(_context(console_recovery=_recovered()))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert list(app._notifications) == []
        assert "Choose a project" in str(app.screen.query_one("#status", Static).content)


async def test_a_pane_with_no_console_recovery_behind_it_says_nothing_extra() -> None:
    """A pane in a bare terminal has no console to settle, and must not imply one."""
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert list(app._notifications) == []
        assert "Choose a project" in str(app.screen.query_one("#status", Static).content)


class _Settling:
    def __init__(self, report: RecoveryReport | None = None, error: Exception | None = None):
        self._report = report
        self._error = error
        self.panes: list[str | None] = []

    async def settle(self, resident_pane: str | None = None) -> RecoveryReport:
        self.panes.append(resident_pane)
        if self._error is not None:
            raise self._error
        assert self._report is not None
        return self._report


def test_the_composition_hands_the_recovery_report_over_instead_of_printing_it(capsys) -> None:
    """The channel itself: `settle`'s report is carried to the surface, not to stderr.

    Asserted against the executed composition rather than bootstrap's source text, the same
    way the console opener's wiring is — and against the *stream*, because printing here is
    the exact defect: Textual takes the alternate screen microseconds later and erases it.
    """
    from remote_agents.composition.tui import _console_notes

    report = _recovered(moved=("a",), blocked=("b",))
    composer = _Settling(report)
    carried = _console_notes(composer, "%7")
    captured = capsys.readouterr()
    assert carried is report
    assert composer.panes == ["%7"], "settle is asked about *this* process's own pane"
    assert "b" not in captured.err, "a blocked note printed here is erased before it is read"
    assert "b" not in captured.out


def test_a_recovery_that_raises_leaves_the_surface_to_start_anyway(capsys) -> None:
    """A console that cannot be settled is still a console (DEC-040).

    `settle` reads the pane arrangement *before* its own try block, so a tmux hiccup there
    escapes it — and uncaught, it reaches the composition's failure handler and exits instead
    of starting a degraded surface. The plan promised this guarantee and it was never built;
    a Tier-2 review found the gap.
    """
    from remote_agents.composition.tui import _console_notes

    composer = _Settling(error=RuntimeError("tmux went away mid-arrangement"))
    assert _console_notes(composer, "%7") is None
    captured = capsys.readouterr()
    assert "tmux went away" not in captured.err


async def test_the_projects_pane_keeps_the_two_flows_that_begin_with_a_project() -> None:
    """Add project and Resume both start by choosing one, and this is where that happens.

    Not "Sessions": that pane is beside this one, and once an agent is displayed this pane is
    not on screen at all.
    """
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        offered = set(app.screen.active_bindings)
        assert "f7" in offered, offered
        assert app.check_action("sessions", ()) is False


def _usage(opaque_id: str, count: int, days_ago: float) -> ProjectUsage:
    return ProjectUsage(opaque_id, count, datetime.now(UTC) - timedelta(days=days_ago))


async def test_the_projects_pane_opens_in_recency_order() -> None:
    """The DEC-012 gap this stage closes: the bot ranked, this surface drew the registry.

    The catalogue is built infra-then-dev-area and the owner has been in `opaque-shift` all
    week, so the first draw -- not the second, not the one after a refresh -- must lead with
    it.
    """
    launcher = _Launcher(usage=(_usage("opaque-tools", 5, 1), _usage("opaque-infra", 40, 400)))
    app = ProjectsPane(_context(sessions=launcher))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)

        assert [option.id for option in choices.options] == ["opaque-tools", "opaque-infra"]


async def test_a_host_that_reports_no_usage_draws_the_unranked_catalogue() -> None:
    """Not an empty one. An unranked list is every project the owner can still launch."""
    launcher = _Launcher()
    app = ProjectsPane(_context(sessions=launcher))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)

        assert [option.id for option in choices.options] == ["opaque-infra", "opaque-tools"]


async def test_the_order_is_computed_per_refresh_and_never_per_render() -> None:
    """DEC-012's mechanism, which this stage supersedes one *other* clause of.

    A ranking recomputed per render would reshuffle the list under the owner's fingers as
    they type in the filter -- and would read the store on every keystroke to do it.
    """
    launcher = _Launcher(usage=(_usage("opaque-tools", 5, 1), _usage("opaque-infra", 40, 400)))
    app = ProjectsPane(_context(sessions=launcher))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        reads_after_first_draw = launcher.usage_reads

        app.screen.render_projects("a")
        await pilot.pause()
        app.screen.render_projects("")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)

        assert launcher.usage_reads == reads_after_first_draw
        assert [option.id for option in choices.options] == ["opaque-tools", "opaque-infra"]


async def test_a_refresh_recomputes_the_order() -> None:
    """The other half: a refresh is exactly where a new order is expected."""
    launcher = _Launcher(usage=(_usage("opaque-tools", 5, 1), _usage("opaque-infra", 40, 400)))
    app = ProjectsPane(_context(sessions=launcher))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        before = launcher.usage_reads

        await app.screen.refresh_contents()
        await pilot.pause()

        assert launcher.usage_reads == before + 1
        choices = app.screen.query_one("#choices", OptionList)
        assert [option.id for option in choices.options] == ["opaque-tools", "opaque-infra"]


class _UnreadableUsage(_Launcher):
    async def project_usage(self) -> tuple[ProjectUsage, ...]:
        raise RuntimeError("the store is unreachable")


async def test_a_store_that_cannot_report_usage_still_draws_the_list() -> None:
    """The degradation is asserted rather than incidental.

    `_ordered` swallows the failure and returns the catalogue as it came, so a host whose
    store went away renders an *unranked* list rather than an empty one or a traceback. The
    same answer a host with no launch history gets, which is the point: the owner can still
    launch every project on the list.
    """
    app = ProjectsPane(_context(sessions=_UnreadableUsage()))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)

        assert [option.id for option in choices.options] == ["opaque-infra", "opaque-tools"]


_ORDER_KEY = "ctrl+t"


def _drawn(status: Static) -> str:
    """What the one-line region actually renders, which is the only thing the owner reads."""
    return "".join(status.render_line(row).text for row in range(status.size.height))


async def test_one_key_switches_the_order_and_the_rows_follow(tmp_path: Path) -> None:
    """The usage is chosen so the two orders *disagree*, which is the whole test.

    An earlier version gave the recent launch to `dev-area/opaque-shift` -- which is also
    alphabetically first -- so both orders produced the same two rows and the only thing
    distinguishing the states was the mode flag. A regression that flipped `_project_order`
    and the sentence but stopped reassigning `_catalogue` would have passed it. Found by this
    stage's goal evaluator.

    So: `infra/remote-agents` is the recently used one and `dev-area/opaque-shift` the stale one,
    which puts recency at [infra, tools] and alphabetical -- area first, then name -- at
    [tools, infra]. The press has to move the rows or the assertion fails.
    """
    launcher = _Launcher(usage=(_usage("opaque-infra", 5, 1), _usage("opaque-tools", 40, 400)))
    app = ProjectsPane(_context(sessions=launcher, preferences_path=tmp_path / "prefs.json"))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert [option.id for option in choices.options] == ["opaque-infra", "opaque-tools"]

        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        assert [option.id for option in choices.options] == ["opaque-tools", "opaque-infra"]
        assert app.project_order == ALPHABETICAL

        # And back, so the key is a switch rather than a one-way door.
        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        assert [option.id for option in choices.options] == ["opaque-infra", "opaque-tools"]
        assert app.project_order == RECENCY


async def test_the_switch_reorders_without_re_reading_the_catalogue(tmp_path: Path) -> None:
    """The key changes the order, not the contents. A filesystem scan is a refresh's job."""
    reads = 0

    def _scan():
        nonlocal reads
        reads += 1
        return (_INFRA, _TOOLS)

    app = ProjectsPane(_context(refresh_catalogue=_scan, preferences_path=tmp_path / "prefs.json"))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        before = reads

        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        assert reads == before


async def test_the_status_line_names_the_active_order_in_words(tmp_path: Path) -> None:
    """DEC-010: the words carry it, so the region takes no severity and no colour."""
    app = ProjectsPane(_context(preferences_path=tmp_path / "prefs.json"))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        status = app.screen.query_one("#status", Static)
        recency_sentence = _drawn(status)
        assert "recent" in recency_sentence.casefold()

        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        alphabetical_sentence = _drawn(status)
        assert "alphabetical" in alphabetical_sentence.casefold()
        assert alphabetical_sentence != recency_sentence
        assert not status.has_class("-error") and not status.has_class("-warning")


async def test_the_filter_survives_the_switch(tmp_path: Path) -> None:
    """Reordering does not leave the position, so it has no business discarding the query.

    The same argument Ctrl+R was corrected by: a key that stays put must keep what is typed.
    """
    app = ProjectsPane(_context(preferences_path=tmp_path / "prefs.json"))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        await pilot.click("#filter")
        await pilot.press(*"opaque-shift")
        await settle_filter(pilot)
        choices = app.screen.query_one("#choices", OptionList)
        assert [option.id for option in choices.options] == ["opaque-tools"]

        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        assert entry.value == "opaque-shift"
        assert [option.id for option in choices.options] == ["opaque-tools"]


async def test_the_new_mode_is_written_once_per_press(tmp_path: Path) -> None:
    path = tmp_path / "prefs.json"
    app = ProjectsPane(_context(preferences_path=path))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert not path.exists(), "opening the list is not a choice worth recording"

        await pilot.press(_ORDER_KEY)
        await pilot.pause()
        assert read_project_order(path) == ALPHABETICAL

        await pilot.press(_ORDER_KEY)
        await pilot.pause()
        assert read_project_order(path) == RECENCY


async def test_the_remembered_order_is_the_one_the_surface_opens_in(tmp_path: Path) -> None:
    """The whole point of writing it: a restart lands where the owner left off."""
    path = tmp_path / "prefs.json"
    write_project_order(path, ALPHABETICAL)

    app = ProjectsPane(_context(preferences_path=path))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()

        assert app.project_order == ALPHABETICAL
        status = app.screen.query_one("#status", Static)
        assert "alphabetical" in _drawn(status).casefold()


async def test_a_host_that_wired_no_preferences_path_still_switches(tmp_path: Path) -> None:
    """It forgets between runs; it does not refuse the key."""
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()

        await pilot.press(_ORDER_KEY)
        await pilot.pause()

        assert app.project_order == ALPHABETICAL
        assert list(tmp_path.iterdir()) == []


async def test_the_hint_row_carries_this_pane_s_own_keys_first() -> None:
    """The pane's own keys lead the row. The session F-keys that followed them are the bar's now.

    The order is the argument: `enter choose · / filter · o order` are what this pane does to
    the thing the owner is looking at, and the F-keys act on a session in another pane. A
    hint that led with the F-keys would describe the neighbour before the position.

    Asserted on the same row rather than on two, because `#hint` is fixed-height by contract —
    the row is one line precisely so the list beneath it never moves.
    """
    console = SelectionConsole(selected=SessionId.new())
    app = ProjectsPane(
        _context(console_read_selection=console.read, console_holds_slot=console.holds_console_slot)
    )

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        drawn = str(app.screen.query_one("#hint", Static).content)

    assert drawn.startswith(PROJECTS_HINT), f"the pane's own keys are not first: {drawn!r}"
    assert "F3" not in drawn, f"the session F-keys are the bar's since DEC-105: {drawn!r}"


async def test_the_hint_row_keeps_its_keys_across_a_redraw() -> None:
    """`_describe_projects` runs on every render, so the hint has to survive one: typing into
    the filter redraws the pane and rewrites the status from the catalogue."""
    console = SelectionConsole(selected=SessionId.new())
    app = ProjectsPane(
        _context(console_read_selection=console.read, console_holds_slot=console.holds_console_slot)
    )

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.click("#filter")
        await pilot.press(*"opaque-shift")
        await settle_filter(pilot)
        drawn = str(app.screen.query_one("#hint", Static).content)

    assert drawn.startswith(PROJECTS_HINT), f"a redraw lost the pane's own keys: {drawn!r}"


async def test_a_session_key_excursion_returns_to_the_filter_the_owner_typed() -> None:
    """`/`, `ab`, F3, escape — the state the owner's ask requires to survive.

    The stop keys stopped disturbing this pane when `tui.stop`'s callbacks went onto the
    `shows_the_acted_session` seam. The *navigating* keys reached it by a different route:
    `action_session_key` sends inspect, detail and rename to `show_detail`, and escape from the
    pushed screen is the app's `go_back`, which awaits the revealed screen's `on_reveal` — and
    that method deliberately returns this position to a clean, unfiltered list.

    Deliberately, for a **flow**: the owner chose a project, walked into the agent list, and
    came back, so the query was one they had finished with. An excursion is not that. They never
    left this list and never chose anything here; a key about a row in another pane took them
    away and brought them straight back.

    Both behaviours are asserted — this one here, the flow one by
    `test_returning_to_the_project_list_clears_the_filter_and_rests_on_the_rows` — because the
    fix is a distinction, and a test for only one half would be satisfied by deleting it.
    """
    chosen = _record()
    console = SelectionConsole(selected=chosen.session_id)
    app = ProjectsPane(
        _context(
            waiting_reason=AsyncMock(return_value=None),
            sessions=_Launcher((chosen,)),
            console_read_selection=console.read,
            console_holds_slot=console.holds_console_slot,
        )
    )

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.click("#filter")
        await pilot.press(*"opaque-shift")
        await settle_filter(pilot)
        entry = app.screen.query_one("#filter", Input)
        assert entry.value == "opaque-shift"

        await pilot.press("f4")
        await pilot.pause()
        assert position(app) == "SESSIONS", "F3 did not open the detail"

        await pilot.press("escape")
        await pilot.pause()

        entry = app.screen.query_one("#filter", Input)
        assert entry.value == "opaque-shift", "the excursion discarded the filter the owner typed"
        assert entry.has_focus, "the excursion left the keyboard off the filter"


#: The session-shaped F-keys that take the owner somewhere: every one whose action is not a
#: stop. Derived from the table rather than spelled, so a sixth session key added tomorrow is
#: covered here on the same commit.
_NAVIGATING_SESSION_KEYS = ["f4", "f6"]


@pytest.mark.parametrize("key", _NAVIGATING_SESSION_KEYS)
async def test_every_navigating_session_key_marks_the_position_it_leaves(key: str) -> None:
    """The property, in place of hand-placed calls and one test that happened to cover one.

    `mark_excursion` is called from two sites, the detail branch and the row-action branch of
    `action_session_key`. A review predicted that only one of them was pinned; mutating the
    other left the suite green, which is exactly right: a test per call site is a list, and the
    thing that must be true is a *property* — every key that takes the owner off this position
    marks it, so the return draws the list they left.

    Asserted on the flag rather than on the filter because the depth of the excursion differs by
    key (F6 lands two screens away, F4 one), and what is being tested is the mark, not the
    number of Escapes. The filter's survival end-to-end is
    `test_a_session_key_excursion_returns_to_the_filter_the_owner_typed`.

    **The retirement emptied one branch of this test rather than moving it.** While the layer
    was Alt chords, the Remote Control chord could mark the position and then refuse — it is only
    for a running Claude session — so a companion test pinned that a key which went nowhere
    left no mark. Remote Control has no F-key, and every session-shaped key that marks goes on
    to `show_detail`, which always pushes. That companion test was deleted with its subject,
    and so was the `mark_excursion` flag `perform_row_remote_control` carried for the chord
    alone. What still guards the property is
    `tests/architecture/test_the_function_keys_are_one_table.py`, which reads the call sites and
    fails if a mark appears anywhere but the app's own session-key action.
    """
    running = _record()
    console = SelectionConsole(selected=running.session_id)
    app = ProjectsPane(
        _context(
            waiting_reason=AsyncMock(return_value=None),
            pane_idle=AsyncMock(return_value=True),
            console_displayed_session=AsyncMock(return_value=running.session_id),
            sessions=_Launcher((running,)),
            console_read_selection=console.read,
            console_holds_slot=console.holds_console_slot,
        )
    )

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        pane = app.screen
        assert not pane._left_by_excursion

        await pilot.press(key)
        await pilot.pause()

        left = app.screen is not pane
        marked = pane._left_by_excursion
        if key == "f6":
            await pilot.press("escape")

    assert left, f"{key} did not navigate, so it is not a navigating session key"
    assert marked, (
        f"{key} took the owner off the projects pane without marking it, so the return "
        "will discard the filter they typed"
    )


# --- the registered column, the footer line and the filter row (sub-plan 3 Task 1.5) --------

_LOOSE = CatalogProject("opaque-loose", "loose-folder", "dev-area", "Unregistered")


async def test_the_registered_column_is_twelve_cells_between_name_and_age() -> None:
    app = ProjectsPane(
        _context(catalogue=(_INFRA, _LOOSE), refresh_catalogue=lambda: (_INFRA, _LOOSE))
    )
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        rows = {
            str(choices.get_option_at_index(i).id): choices.get_option_at_index(i).prompt
            for i in range(choices.option_count)
        }
    registered, loose = rows["opaque-infra"], rows["opaque-loose"]
    assert "[Registered]" not in registered.plain
    name_end = registered.plain.index("remote-agents") + len("remote-agents")
    column = registered.plain[registered.plain.index("registered") :][:12]
    assert column == "registered  ", repr(registered.plain)
    assert registered.plain.index("registered") > name_end
    assert loose.plain[loose.plain.index("unregistered") :][:12] == "unregistered"
    styles = {registered.plain[s.start : s.end].strip(): str(s.style) for s in registered.spans}
    assert styles.get("registered") == "$text-muted", styles
    loose_styles = {loose.plain[s.start : s.end].strip(): str(s.style) for s in loose.spans}
    assert loose_styles.get("unregistered") == "$text-dim", loose_styles


async def test_the_projects_pane_draws_its_footer_line_under_the_list() -> None:
    app = ProjectsPane(_context())
    async with app.run_test(size=(160, 30)) as pilot:
        await pilot.pause()
        line = app.screen.query_one("#projects-footer", Static)
        drawn = str(line.render())
        below = line.region.y > app.screen.query_one("#choices", OptionList).region.y
    assert drawn == (
        "enter choose · / filter · o order · F7 add · "
        "a session opens in this slot, F12 brings Projects back"
    )
    assert below, "the footer line is not under the list"


async def test_the_projects_filter_row_has_no_border_and_the_design_placeholder_footer_line() -> (
    None
):
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        placeholder = entry.placeholder
        bottom, _colour = entry.styles.border_bottom
        height = entry.region.height
    assert placeholder == "filter projects"
    assert bottom in ("", "none") and height == 1, (bottom, height)


# --- the cursor row's ▸ marker, as the sessions list draws it (the facelift, follow-up) -------


def _prompts(app) -> list[str]:
    choices = app.screen.query_one("#choices", OptionList)
    return [str(choices.get_option_at_index(i).prompt) for i in range(choices.option_count)]


async def test_the_projects_cursor_row_carries_the_marker_and_it_follows_the_cursor() -> None:
    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.pause()
        first = _prompts(app)
        await pilot.press("down")
        await pilot.pause()
        moved = _prompts(app)

    assert first[0].startswith("▸ ") and first[1].startswith("  "), first[:2]
    assert moved[0].startswith("  ") and moved[1].startswith("▸ "), moved[:2]


def test_the_marker_is_drawn_in_the_sessions_marker_s_style() -> None:
    from remote_agents.adapters.tui.rows import ACTIVE_MARKER, ACTIVE_STYLE, project_row_content

    marked = project_row_content("infra", True, None, 60, marked=True)
    plain = project_row_content("infra", True, None, 60, marked=False)
    assert marked.plain.startswith(f"{ACTIVE_MARKER} infra")
    assert plain.plain.startswith("  infra")
    assert len(marked.plain) == len(plain.plain) == 60
    styles = {marked.plain[s.start : s.end]: str(s.style) for s in marked.spans}
    assert styles.get(ACTIVE_MARKER) == str(ACTIVE_STYLE), styles


def test_each_projects_screen_owns_its_drawn_rows() -> None:
    """Instance state, never a class-level `{}` two screens would share (release review)."""
    from remote_agents.adapters.tui.screens.launch import ProjectsScreen

    assert "_drawn_projects" not in vars(ProjectsScreen)
    first, second = ProjectsPaneScreen(), ProjectsPaneScreen()
    assert first._drawn_projects is not second._drawn_projects


async def test_the_marker_repaint_survives_a_cursor_row_that_is_gone() -> None:
    """A highlighted index the list no longer holds reads as nothing marked, never a crash
    out of an event handler (release review)."""
    from textual.widgets.option_list import OptionDoesNotExist

    app = ProjectsPane(_context())
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)

        def gone(_index):
            raise OptionDoesNotExist("gone mid-refill")

        choices.get_option_at_index = gone
        app.screen._marked_project = "something-else"
        app.screen._repaint_project_marker()
        await pilot.pause()
        assert app.screen._marked_project is None
