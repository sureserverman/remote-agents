"""The resting position is a dashboard: projects left, sessions and feed on the right.

The dashboard subclasses the projects picker rather than replacing it, so every behavior
the resting position already had — the filter and its debounce, the catalogue refresh,
the back-path guarantee of a stack that can never empty — is inherited, not re-implemented.
What this file pins is the new shape: three panes exist, focus can reach both lists, each
pane declares its empty state (DEC-009), the app rests on the dashboard, and a pushed flow
still returns to it on Escape.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, accounts_of, backend_for
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.dashboard import (
    NO_LIMITS,
    DashboardScreen,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import CreatedProject, CreateProjectCommand
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.projects import ProjectIdentity
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    ContextWindow,
    LimitsAbsence,
    UsageWindow,
)

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("dev-area", "infra")

    def create(self, command: CreateProjectCommand) -> CreatedProject:
        identity = ProjectIdentity(area=command.area, name=command.name)
        return CreatedProject(identity, Path("/dev") / command.area / command.name)


class _Launcher(SessionUseCaseDouble):
    def __init__(self, records: tuple[SessionRecord, ...] = ()) -> None:
        self.records = records

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self.records


def _record(slug: str = "existing") -> SessionRecord:
    return SessionRecord(
        _SESSION,
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity(slug, "claude", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _context(
    records: tuple[SessionRecord, ...] = (),
    feed=None,
    limits=None,
    accounts: tuple[str, ...] = ("claude",),
    usage=None,
    state_events=None,
) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher(records),  # type: ignore[arg-type]
            projects=_Creator(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            activity_feed=feed,
            limits=limits,
            limit_accounts=accounts_of(*accounts),
            usage=usage,
            state_events=state_events,
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


def _gauge(app) -> str:
    """The gauge a row would draw for the one session, from the app's cache."""
    from remote_agents.application.session_views import context_gauge

    window = app.context_window_for(_SESSION)
    return "" if window is None else context_gauge(window)


def test_the_resting_screen_is_the_dashboard() -> None:
    assert isinstance(RemoteAgentsTui(_context()).get_default_screen(), DashboardScreen)


async def test_three_panes_render_and_the_session_appears_in_its_pane() -> None:
    app = RemoteAgentsTui(_context((_record(),)))
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        projects = screen.query_one("#choices", OptionList)
        sessions = screen.query_one("#sessions-pane", OptionList)
        feed = screen.query_one("#feed-pane", OptionList)
        assert projects.option_count == 1
        assert projects.get_option_at_index(0).id == "opaque-existing"
        assert sessions.option_count == 1
        assert feed.display is True


async def test_the_sessions_pane_declares_its_empty_state() -> None:
    app = RemoteAgentsTui(_context(()))
    async with app.run_test() as pilot:
        await pilot.pause()
        sessions = app.screen.query_one("#sessions-pane", OptionList)
        assert sessions.option_count == 1
        option = sessions.get_option_at_index(0)
        assert option.disabled is True
        assert "No sessions" in str(option.prompt)


async def test_focus_can_reach_both_lists() -> None:
    app = RemoteAgentsTui(_context((_record(),)))
    async with app.run_test() as pilot:
        await pilot.pause()
        sessions = app.screen.query_one("#sessions-pane", OptionList)
        sessions.focus()
        await pilot.pause()
        assert app.focused is sessions
        projects = app.screen.query_one("#choices", OptionList)
        projects.focus()
        await pilot.pause()
        assert app.focused is projects


async def test_a_pushed_flow_returns_to_the_dashboard_on_escape() -> None:
    app = RemoteAgentsTui(_context())
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        await app.push_screen(
            __import__(
                "remote_agents.adapters.tui.screens.launch", fromlist=["ProfilesScreen"]
            ).ProfilesScreen()
        )
        await pilot.pause()
        assert not isinstance(app.screen, DashboardScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)


async def test_open_session_from_the_pane_routes_through_the_one_seam() -> None:
    """Enter on a session row goes through `_open_or_leave`, so hosting decides what
    opening means; with the console capability wired the surface stays alive."""
    opened: list[str] = []

    async def opener(session_id: str) -> None:
        opened.append(session_id)

    from dataclasses import replace

    app = RemoteAgentsTui(replace(_context((_record(),)), open_in_console=opener))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.screen.choose(f"session:{_SESSION}")
        await pilot.pause()
        assert opened == [str(_SESSION)]
        assert app.is_running


async def test_open_session_detail_is_one_key_away() -> None:
    from remote_agents.adapters.tui.screens.sessions import SessionDetailScreen

    app = RemoteAgentsTui(_context((_record(),)))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#sessions-pane", OptionList)
        pane.highlighted = 0
        pane.focus()
        await pilot.press("d")
        await pilot.pause()
        assert isinstance(app.screen, SessionDetailScreen)


# The project a session row names on this surface ----------------------------------------------


async def test_the_sessions_region_names_the_project_and_keeps_its_option_id() -> None:
    """The dashboard's pane is the second render of the same record, and it must agree.

    Both halves are asserted together on purpose: the name is what the owner reads, and the
    option id is what `choose` and `action_session_detail` route on. A change that fixed the
    first and moved the second would look right on screen and strand every action behind it.
    """
    app = RemoteAgentsTui(_context((_record(slug="opaque-existing"),)))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#sessions-pane", OptionList)
        row = pane.get_option_at_index(0)
        assert "existing" in str(row.prompt)
        assert "opaque-existing" not in str(row.prompt)
        assert row.id == f"session:{_SESSION}"


# Enter on a feed row is routed, not mistaken for a project ------------------------------------


def _observation():
    from datetime import timedelta

    from remote_agents.ports.agent_activity import ActivityConfidence, AgentActivity

    return AgentActivity(
        str(_SESSION),
        ActivityKind.NEEDS_ANSWER,
        "May I push?",
        datetime.now(UTC) - timedelta(minutes=1),
        ActivityConfidence.REPORTED,
    )


async def test_a_feed_row_routes_by_its_prefix_and_never_reaches_the_project_branch() -> None:
    """The dashboard's `choose` is one method serving three panes, so a key it does not
    recognise falls through to the project half -- which answers by *announcing* that the
    project is unavailable. Before the `notification:` branch existed, Enter on a notification
    produced exactly that: a warning about a project, for a row that is not one.

    Asserted on the announcement rather than on a spy, because the announcement is the thing
    the owner would actually have seen.
    """

    async def feed():
        return (_observation(),)

    app = RemoteAgentsTui(_context((_record(),), feed=feed))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#feed-pane", OptionList)
        key = pane.get_option_at_index(0).id
        assert key.startswith("notification:")

        await app.screen.choose(key)
        await pilot.pause()

        assert "no longer available" not in " ".join(announcements(app)), (
            "a notification key fell through to the project branch"
        )
        assert app.screen.position == "DASHBOARD", "a feed row must not move the position"


async def test_choosing_a_project_row_is_unaffected_by_the_feed_branch() -> None:
    """The other half of the same seam: adding a prefix branch must not shadow the fallthrough
    every project row depends on."""

    async def feed():
        return (_observation(),)

    app = RemoteAgentsTui(_context((_record(),), feed=feed))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        # PROJECT_SESSIONS, not PROFILES: on this surface a project row asks "launch new or
        # reopen saved" first (DEC-033). The point of the assertion is that it still gets
        # somewhere, not which somewhere.
        assert app.screen.position == "PROJECT_SESSIONS", "a project row must still route"


# --- the limits pane ----------------------------------------------------------------------


def _limits_reader(*entries: AgentLimits):
    async def read() -> tuple[AgentLimits, ...]:
        return entries

    return read


def _limit_lines(pane: OptionList) -> list[str]:
    """The pane's lines, as drawn, in order."""
    return [str(pane.get_option_at_index(index).prompt) for index in range(pane.option_count)]


async def test_the_limits_pane_sits_between_the_sessions_and_the_notifications() -> None:
    """Where the owner asked for it: "on the right, between the sessions and notifications".

    Order is asserted through the right column's own children rather than by querying each id,
    because the ask is about position and a test that only proved existence would pass with the
    pane anywhere on the screen.
    """
    app = RemoteAgentsTui(_context((_record(),)))
    async with app.run_test() as pilot:
        await pilot.pause()
        column = app.screen.query_one("#dashboard-right")
        ids = [child.id for child in column.children]

        assert ids == ["sessions-pane", "limits-pane", "feed-pane"]


async def test_the_limits_pane_declares_something_before_any_read() -> None:
    """DEC-009: a declared state at compose time rather than a blank box.

    **What it declares moved twice in two days, and this is the settled position.** It was the
    sentence; on 2026-09-08 it became a grid of *no reading yet* rows, one per curated profile,
    because a screen that has asked nobody anything must not claim that nobody reports
    (DEC-065); on 2026-09-09 the owner narrowed the grid to the agents that publish limits at
    all, and which those are is an answer only a reading produces. So the seed is the sentence
    again -- not as a claim, but as the one thing that is true before a read on a host that may
    have no reader at all. It is replaced by the first reload, which runs on mount.
    """
    app = RemoteAgentsTui(_context())
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        assert _limit_lines(pane) == [NO_LIMITS]
        assert pane.get_option_at_index(0).disabled is True


_ALL_AGENTS = tuple(
    ProfileAvailability(name, True) for name in ("claude", "codex", "opencode", "cursor-agent")
)


def _every_agent(**kwargs) -> TuiContext:
    """A host offering every curated agent, which is what the owner's actually does."""
    context = _context(accounts=tuple(a.profile_id for a in _ALL_AGENTS), **kwargs)
    return replace(context, profiles=_ALL_AGENTS)


async def test_a_reporting_agent_that_answered_nothing_keeps_its_row() -> None:
    """A successful read that found nothing is still a grid, for the agents that report.

    The routine state, not an exotic one: Claude's borrowed cache is fenced at thirty minutes,
    so a host idle for half an hour used to lose the whole pane and with it any way to tell
    "spent nothing" from "nothing read". Narrowed on 2026-09-09 to the agents that publish
    limits at all -- `opencode` and `cursor-agent` never do, so a row for them said only that
    nothing would ever appear there.
    """
    app = RemoteAgentsTui(
        _every_agent(
            limits=_limits_reader(
                AgentLimits(ProfileId("claude"), absence=LimitsAbsence.NO_READING),
                AgentLimits(ProfileId("codex"), absence=LimitsAbsence.NO_READING),
                AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
                AgentLimits(ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED),
            )
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        drawn = _limit_lines(app.screen.query_one("#limits-pane", OptionList))

        agents = [line.split()[0] for line in drawn if not line.startswith(" ")]
        assert agents == ["claude", "codex"], drawn
        assert "\n".join(drawn).count("no reading yet") == 2, drawn
        assert NO_LIMITS not in drawn


async def test_a_host_with_no_limits_reader_keeps_the_declared_sentence() -> None:
    """With no reader wired, nothing can report -- so the sentence is the true answer.

    This inverted on 2026-09-09. While the grid carried every curated agent, a host with no
    reader showed a row each saying *no reading yet*, because "nobody reports" was a claim the
    screen had not earned. Now that the grid carries only agents that publish limits, and no
    reader means no such agent is known, the sentence says exactly what is the case.
    """
    app = RemoteAgentsTui(_every_agent())
    async with app.run_test() as pilot:
        await pilot.pause()
        drawn = _limit_lines(app.screen.query_one("#limits-pane", OptionList))

        assert drawn == [NO_LIMITS]


async def test_the_empty_sentence_is_reached_only_by_a_host_offering_no_agents() -> None:
    """DEC-009's declared empty state, narrowed to the one case that is genuinely empty.

    The pane still declares one -- a screen with no runtime-variable empty state is the thing
    the decision forbids -- but the state is now "this host offers no agents at all" rather
    than "no agent answered this minute", which was never a property of the pane's contents.
    """
    app = RemoteAgentsTui(replace(_context(), profiles=()))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        assert _limit_lines(pane) == [NO_LIMITS]
        assert pane.get_option_at_index(0).disabled is True


async def test_the_limits_pane_draws_one_row_per_answering_agent() -> None:
    app = RemoteAgentsTui(
        _context(
            limits=_limits_reader(
                AgentLimits(ProfileId("claude"), (UsageWindow("5h", 2.0),)),
                AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),
            ),
            accounts=("claude", "codex"),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        drawn = _limit_lines(pane)

        # The stacked layout, at the dashboard's narrow region (R13): the agent on a line to
        # itself, then one line per window *it published* -- Codex's `5h` is not drawn as an
        # empty bar, and Claude's `wk` is not either (R8: no data is not zero).
        #
        # The percent is right-aligned in four cells, so `2%` carries leading spaces and `61%`
        # one: a column of percentages is compared down its right edge, and until 2026-09-06
        # this pane was the one list in the surface that did not align them.
        assert drawn == [
            "claude",
            "  5h █░░░░░░░   2%",
            "codex",
            "  wk █████░░░  61%",
        ]

        # And the property behind the literal, so a future edit cannot quietly return to
        # ragged rows while keeping two hand-written strings that happen to agree.
        assert len({line.index("%") for line in drawn if "%" in line}) == 1


async def test_only_an_agents_first_line_in_the_limits_pane_is_enabled() -> None:
    """Enter opens an agent's row (R12), so that line is a row; every other line is disabled.

    The old pane disabled all of them for a reason this still honours: a highlighted row that
    answers Enter with silence reads as a broken key. The first line of an agent with a reading
    or an inventory now has an answer; a header, a window line and a summary still have none.
    """
    app = RemoteAgentsTui(
        _context(
            limits=_limits_reader(AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),))),
            accounts=("claude", "codex"),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        options = [pane.get_option_at_index(i) for i in range(pane.option_count)]
        assert [(option.id, option.disabled) for option in options] == [
            ("limits:0", True),  # claude, which has no reading and nothing to open
            ("limits:row:codex", False),
            ("limits:2", True),
        ]


async def test_a_raising_read_before_any_figures_says_unreadable_not_pending() -> None:
    """A fault before the first success reads as a fault, not as waiting.

    "What is drawn is stale, not wrong" needs something drawn to be about. With nothing drawn
    yet, leaving the pane alone left the seed's *no reading yet* standing -- so a host whose
    reader raises every time presented as one merely waiting for its first answer. Those are
    the two absences DEC-061 is most concerned to keep apart: one resolves itself, one needs a
    person. `test_a_failed_read_still_leaves_the_last_figures_standing` covers the other side,
    where figures exist and the stale-not-wrong contract takes over again.
    """

    async def exploding() -> tuple[AgentLimits, ...]:
        raise RuntimeError("the provider changed its layout under an upgrade")

    app = RemoteAgentsTui(_context(limits=exploding))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        # A name and its silence: no bars, nothing that reads as zero percent used.
        (line,) = _limit_lines(pane)
        assert line.startswith("claude") and line.endswith("unreadable"), line
        assert "░" not in line and "%" not in line


async def test_the_limits_pane_rides_the_tick_the_other_two_panes_ride() -> None:
    """One schedule, three panes -- so the right column cannot drift out of step with itself."""
    reads = []

    async def counting() -> tuple[AgentLimits, ...]:
        reads.append(1)
        return (AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),)

    app = RemoteAgentsTui(_context(limits=counting))
    async with app.run_test() as pilot:
        await pilot.pause()
        first = len(reads)
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()

        # `== 1`, not `>= 1`: a double read at mount is a defect this would otherwise pass.
        assert first == 1
        assert len(reads) == first + 1


async def test_a_read_that_finds_nothing_withdraws_the_figures_it_last_drew() -> None:
    """A successful empty read is not a failed read, and the pane used to treat them alike.

    Claude's borrowed cache is fenced at thirty minutes, so half an hour of idleness is the
    routine way for a reader to go from answering to answering nothing. Returning early there
    pinned the last percentage on screen permanently -- countdown included, so `(resets in 3h)`
    still read 3h four hours later -- while the bot correctly dropped its block at the same
    instant. Two surfaces asserting different things about one account is the divergence sharing
    `limit_rows` exists to prevent.
    """
    answers = [
        (AgentLimits(ProfileId("claude"), (UsageWindow("5h", 2.0),)),),
        (AgentLimits(ProfileId("claude"), ()),),
    ]

    async def withdrawing() -> tuple[AgentLimits, ...]:
        return answers.pop(0) if answers else ()

    app = RemoteAgentsTui(_context(limits=withdrawing))
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert _limit_lines(pane) == ["claude", "  5h █░░░░░░░   2%"]

        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_limits()

        # Withdrawn, and the row stays. The figure going away is the point of this test and
        # is unchanged; what changed on 2026-09-08 is that the agent keeps its place in the
        # grid and says why, instead of the whole pane collapsing to a sentence about every
        # provider -- and, since the redesign, says it as a phrase with no bars (R8).
        (line,) = _limit_lines(pane)
        assert line.startswith("claude") and line.endswith("no reading yet"), line
        assert "2%" not in line and "░" not in line


async def test_a_failed_read_still_leaves_the_last_figures_standing() -> None:
    """The other half of the same distinction: what is drawn is stale, not known to be wrong."""
    answers: list[tuple[AgentLimits, ...]] = [
        (AgentLimits(ProfileId("claude"), (UsageWindow("5h", 2.0),)),)
    ]

    async def then_failing() -> tuple[AgentLimits, ...]:
        if answers:
            return answers.pop(0)
        raise RuntimeError("the provider changed its layout under an upgrade")

    app = RemoteAgentsTui(_context(limits=then_failing))
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_limits()

        pane = screen.query_one("#limits-pane", OptionList)
        assert _limit_lines(pane) == ["claude", "  5h █░░░░░░░   2%"]


@pytest.mark.parametrize("width", [60, 73, 74, 75, 86, 87, 100, 120])
async def test_no_row_of_the_limits_pane_is_cut_off_at_any_width(width: int) -> None:
    """The pane must be tall enough for what it actually wraps to, not for a chopped estimate.

    `ceil(len(line) / width)` counts a character chop; the renderer word-wraps, which needs
    *more* rows whenever a word straddles the boundary. The widths here are the ones a sweep
    found losing a row with the content both providers really publish -- the reset clause is
    what makes the lines long enough to matter, and the snapshot fixture happens not to carry
    it. A lost row is unreachable rather than merely ugly: every option is disabled, so the
    highlight never moves and nothing scrolls to it.
    """
    entries = (
        AgentLimits(
            ProfileId("claude"),
            (
                UsageWindow("5h", 4.0, resets_at=datetime.now(UTC) + timedelta(hours=2)),
                UsageWindow("week", 49.0, resets_at=datetime.now(UTC) + timedelta(hours=2)),
            ),
            stale_source="status-line cache",
        ),
        AgentLimits(
            ProfileId("codex"),
            (UsageWindow("week", 61.0, resets_at=datetime.now(UTC) + timedelta(hours=2)),),
        ),
    )

    async def reader() -> tuple[AgentLimits, ...]:
        return entries

    app = RemoteAgentsTui(_context(limits=reader))
    # Tall enough that `max-height` is not what bounds the pane, so this measures the fit alone.
    async with app.run_test(size=(width, 60)) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        assert pane.max_scroll_y == 0, (
            f"at {width} columns the pane scrolls by {pane.max_scroll_y} row(s) that no key "
            "can reach, because every option is disabled"
        )


def _both_read() -> tuple[AgentLimits, ...]:
    return (
        AgentLimits(ProfileId("claude"), (UsageWindow("5h", 4.0), UsageWindow("week", 49.0))),
        AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),
    )


def _claude_unread() -> tuple[AgentLimits, ...]:
    return (
        AgentLimits(ProfileId("claude"), absence=LimitsAbsence.NO_READING),
        AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),
    )


def _both_unread() -> tuple[AgentLimits, ...]:
    return (
        AgentLimits(ProfileId("claude"), absence=LimitsAbsence.NO_READING),
        AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
    )


def _stale_beside_unread() -> tuple[AgentLimits, ...]:
    return (
        AgentLimits(
            ProfileId("claude"),
            (UsageWindow("5h", 4.0), UsageWindow("week", 49.0)),
            observed_at=datetime.now(UTC) - timedelta(hours=3),
        ),
        AgentLimits(ProfileId("codex"), absence=LimitsAbsence.NO_READING),
    )


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 40), (200, 50)])
@pytest.mark.parametrize(
    "readings",
    [_both_read, _claude_unread, _both_unread, _stale_beside_unread],
    ids=["both-read", "claude-unread", "both-unread", "stale-beside-unread"],
)
async def test_the_limits_pane_fits_every_column_at_ordinary_terminal_sizes(
    size: tuple[int, int], readings
) -> None:
    """Since 0.46.0 every agent draws every column, and a note trails the bars.

    Two stacked agents are four lines; at a narrow pane a note ("no reading yet", "as of 3h")
    takes a line of its own, so the worst case for the two agents that report is eight lines
    with the Remote Control pair. Past the pane's `max-height` the last of them went under a
    scrollbar no key can reach -- every option is disabled. The owner chose (2026-09-22) to
    give the pane the room rather than drop elements, so the feed keeps less at 80x24.
    """

    async def reader() -> tuple[AgentLimits, ...]:
        # What the two agents that never report always file, so the host offers all four
        # agents and the grid is exactly the two that do.
        return (
            *readings(),
            AgentLimits(ProfileId("opencode"), absence=LimitsAbsence.NOT_REPORTED),
            AgentLimits(ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED),
        )

    app = RemoteAgentsTui(_every_agent(limits=reader))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        feed = app.screen.query_one("#feed-pane", OptionList)
        agents = [
            line.split()[0]
            for line in _limit_lines(pane)
            if not line.startswith(" ") and line.split()[0] in ("claude", "codex")
        ]
        assert agents == ["claude", "codex"], _limit_lines(pane)

        assert pane.max_scroll_y == 0, (
            f"at {size} the pane scrolls by {pane.max_scroll_y} row(s) that no key can reach:\n"
            + "\n".join(_limit_lines(pane))
        )
        assert feed.scrollable_content_region.height >= 1, "the feed was squeezed off screen"


# --- the per-row context gauge ------------------------------------------------------------


def _usage_reader(window: ContextWindow | None):
    async def read(session_id: SessionId) -> AgentUsage | None:
        return None if window is None else AgentUsage(context=window)

    return read


async def test_a_cached_reading_appends_a_gauge_to_the_session_row() -> None:
    """The owner's sixth ask: every TUI session row shows how full its context is."""
    app = RemoteAgentsTui(
        _context((_record(),), usage=_usage_reader(ContextWindow(250_000, 1_000_000)))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.refresh_context_windows(await app.load_sessions())
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)

        assert "25%" in str(pane.get_option_at_index(0).prompt)


async def test_an_uncached_session_appends_nothing_at_all() -> None:
    """No reading is not a zero reading, and a row is not the place to explain the difference."""
    app = RemoteAgentsTui(_context((_record(),), usage=_usage_reader(None)))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.refresh_context_windows(await app.load_sessions())
        pane = app.screen.query_one("#sessions-pane", OptionList)
        drawn = str(pane.get_option_at_index(0).prompt)

        assert "%" not in drawn and "█" not in drawn and "░" not in drawn


async def test_the_repaint_issues_no_provider_read_of_its_own() -> None:
    """The gauge rides a cache, because the repaint is a timer and the read is a disk sweep.

    Ten seconds is the pane's cadence; a provider read per row on that tick would put a
    filesystem walk per session behind a timer nobody asked to start.
    """
    reads = []

    async def counting(session_id: SessionId) -> AgentUsage | None:
        reads.append(session_id)
        return AgentUsage(context=ContextWindow(1_000, 1_000_000))

    app = RemoteAgentsTui(_context((_record(),), usage=counting))
    async with app.run_test() as pilot:
        await pilot.pause()
        before = len(reads)
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        await screen._reload_sessions_pane()

        assert len(reads) == before


async def test_the_gauge_changes_no_row_key() -> None:
    """DEC-007: the cursor still rests where `_draw_listing` puts it, so ids stay the record's."""
    app = RemoteAgentsTui(
        _context((_record(),), usage=_usage_reader(ContextWindow(250_000, 1_000_000)))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.refresh_context_windows(await app.load_sessions())
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)

        assert pane.get_option_at_index(0).id == f"session:{_SESSION}"
        assert pane.highlighted == 0


async def test_the_gauge_populates_without_anyone_asking() -> None:
    """A cache nothing fills is a feature nobody sees, so the app schedules the read itself.

    Its own timer, an order of magnitude slower than the pane's: the rows repaint every ten
    seconds because a session's *state* changes on that scale, while its context moves only
    when the agent takes a turn.
    """
    app = RemoteAgentsTui(
        _context((_record(),), usage=_usage_reader(ContextWindow(250_000, 1_000_000)))
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#sessions-pane", OptionList)

        assert "25%" in str(pane.get_option_at_index(0).prompt)


async def test_a_session_that_has_ended_stops_carrying_a_reading() -> None:
    """The cache is rebuilt, not updated, and that is the whole of why a gauge can disappear.

    `.update()` would have kept an ended session's last reading forever and turned a failed read
    into a stale gauge -- the exact contract `_context_windows`' docstring states, which nothing
    checked: swapping the rebuild for an update passed the whole suite.
    """
    live = [_record()]

    class _Shrinking(_Launcher):
        async def list_sessions(self):
            return tuple(live)

    async def usage(session_id):
        return AgentUsage(context=ContextWindow(250_000, 1_000_000))

    context = _context(usage=usage)
    context = replace(context, backend=replace(context.backend, sessions=_Shrinking(())))
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.refresh_context_windows(await app.load_sessions())
        assert app.context_window_for(_SESSION) is not None

        live.clear()
        await app.refresh_context_windows(await app.load_sessions())

        assert app.context_window_for(_SESSION) is None


def test_the_gauge_cadence_is_its_own_clock() -> None:
    """Two cadences, and the gap between them was this stage's whole performance argument.

    It used to be asserted as a ratio -- `CONTEXT_AUTO_REFRESH >= _SESSIONS_AUTO_REFRESH * 4`
    -- because collapsing them would put a directory sweep and a tail read per session behind
    the ten-second repaint. **That ratio stopped meaning anything on 2026-09-12.** The list
    repaint is driven by `StoreChanged` now and its interval is a fallback, so the two numbers
    are no longer on the same axis: comparing them would either forbid the fallback from being
    long or pretend the repaint still has a cadence.

    What the ratio was standing in for is asserted directly by the test below instead -- the
    expensive read must not be reachable from a store change. This one keeps the other half:
    the gauge cadence is a constant of its own and was not quietly dragged along.
    """
    from remote_agents.adapters.tui.app import CONTEXT_AUTO_REFRESH

    assert CONTEXT_AUTO_REFRESH == 60.0


async def test_a_store_change_redraws_the_pane_without_re_reading_the_gauges() -> None:
    """The property the ratio was a proxy for, asserted where it actually lives.

    A store change can now arrive as often as the store is written, which during a burst of
    launches is far more often than any timer. That is safe *only* because the reload it
    triggers draws gauges from the app's cache and never refills it — a directory sweep and a
    tail read per session behind every write would be a worse defect than the delay this
    stage removed.
    """
    from backends import FakeStateEvents

    reads = []

    async def usage(session_id):
        reads.append(session_id)
        return None

    events = FakeStateEvents()
    app = RemoteAgentsTui(_context((_record(),), usage=usage, state_events=events))

    async with app.run_test() as pilot:
        await pilot.pause()
        after_mount = len(reads)
        events.publish()
        await pilot.pause()
        await pilot.pause()

        assert len(reads) == after_mount, "a store change must not refill the gauge cache"


async def test_the_repaint_interval_exists_before_the_gauge_read_is_made() -> None:
    """Ordering, asserted from inside the read rather than by stalling it.

    With the await placed first, a filesystem that stalls -- an NFS dev root, a sleeping disk --
    left `populate` short of `set_interval`, so the ten-second repaint never started and the pane
    sat frozen at its first snapshot for the life of the process, with no error anywhere. A test
    that really stalls the read hangs the mount it is inspecting (the first draft of this one
    did), so it checks the invariant at the only moment that matters: what is already installed
    when the read begins.
    """
    observed: dict[str, object] = {}

    async def watching(session_id):
        observed["timer"] = getattr(app.screen, "_sessions_timer", None)
        return AgentUsage(context=ContextWindow(250_000, 1_000_000))

    app = RemoteAgentsTui(_context((_record(),), usage=watching))
    async with app.run_test() as pilot:
        await pilot.pause()

        assert observed, "the gauge read never happened, so the ordering was not exercised"
        assert observed["timer"] is not None, (
            "the repaint interval must be installed before the gauge read, or a stalled "
            "provider freezes the pane for the life of the process"
        )


async def test_the_scheduled_tick_actually_refreshes_a_drawn_gauge(monkeypatch) -> None:
    """The tick is the only thing that refreshes the cache after mount, and nothing checked it.

    Both lists *seed* their gauges at mount and only ever *read* the cache when they repaint, so
    every existing gauge assertion held with the tick deleted — making it a no-op passed the
    whole 3464-test suite. A dead tick freezes every gauge at its mount-time value for the life
    of the process, in every TUI process, with no error: the same shape as the defect the tick
    was moved onto the app to fix.

    Driven through the real schedule rather than by calling the tick, so it fails for a timer
    that is never installed as well as for one that does nothing.
    """
    from remote_agents.adapters.tui import app as app_module

    monkeypatch.setattr(app_module, "CONTEXT_AUTO_REFRESH", 0.05)
    used = [250_000]

    async def moving(session_id):
        return AgentUsage(context=ContextWindow(used[0], 1_000_000))

    app = RemoteAgentsTui(_context((_record(),), usage=moving))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "25%" in _gauge(app)

        used[0] = 900_000
        for _ in range(40):
            await pilot.pause(0.05)
            if "90%" in _gauge(app):
                break

        assert "90%" in _gauge(app), (
            "the scheduled tick never refreshed the cache, so every gauge is frozen at its "
            "mount-time value for the life of the process"
        )


def _distinct(hexen: str, slug: str) -> SessionRecord:
    """A record with an id of its own, which `_record` deliberately does not give.

    Every other test here has one session, so one shared `_SESSION` is simpler and correct.
    A cursor that must survive rows *leaving* needs rows it can tell apart.
    """
    return SessionRecord(
        SessionId.parse(f"{hexen * 8}-{hexen * 4}-4{hexen * 3}-8{hexen * 3}-{hexen * 12}"),
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity(slug, "claude", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


async def test_a_vanished_row_rests_on_nothing_on_the_dashboard_too() -> None:
    """The fallback DEC-062 removed from the pane, still standing on the other position.

    `restore_highlight_by_id` falls back to row 0 when the held row has gone, and the
    dashboard's sessions pane is the caller that still takes it. Row 0 of a list that just
    lost a row is a *different session*, silently, on a timer nobody pressed — the hazard
    DEC-052 named and DEC-062 closed for `SessionsScreen`, reached here through the shared
    helper rather than through that screen.

    The blast radius is smaller than the pane's, because this position binds no stop keys: it
    is `d` opening the wrong detail, not `s` ending the wrong session. It is closed anyway
    because Stage 2 publishes the selection from one code path, and two positions that
    disagree about where the cursor is would publish a row the owner is not looking at. This
    is DEC-062's rejected alternative 3 taken as it was written — both positions, never one.
    """
    one, two, three = _distinct("1", "one"), _distinct("2", "two"), _distinct("3", "three")
    launcher = _Launcher((one, two, three))
    context = _context()
    context = replace(context, backend=replace(context.backend, sessions=launcher))
    app = RemoteAgentsTui(context)

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)
        assert pane.option_count == 3
        pane.highlighted = 2
        held = pane.get_option_at_index(2).id

        launcher.records = (one, two)
        await screen._reload_sessions_pane()

        assert pane.option_count == 2
        assert pane.highlighted is None, (
            "the vanished row put the cursor on row 0 — a session the owner never chose"
        )
        assert held not in {option.id for option in pane.options}


async def test_a_surviving_row_still_keeps_the_dashboard_cursor() -> None:
    """Resting on nothing is for the row that left, not for every reload.

    The other half of the same branch: without this, a helper that simply stopped restoring
    would satisfy the test above.
    """
    one, two, three = _distinct("1", "one"), _distinct("2", "two"), _distinct("3", "three")
    launcher = _Launcher((one, two, three))
    context = _context()
    context = replace(context, backend=replace(context.backend, sessions=launcher))
    app = RemoteAgentsTui(context)

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)
        pane.highlighted = 2
        held = pane.get_option_at_index(2).id

        # The row above it leaves, so the index the owner was on now names something else.
        launcher.records = (one, three)
        await screen._reload_sessions_pane()

        assert pane.highlighted is not None, "a surviving row lost the cursor"
        assert pane.get_option_at_index(pane.highlighted).id == held, (
            "the cursor followed the index instead of the session"
        )


async def test_the_first_fill_still_gets_a_cursor() -> None:
    """No held row is not a vanished row, and the pane must not open with no cursor.

    Written because the first version of `when_gone="none"` did exactly that: a pane being
    filled for the first time has no held id either, so reading `held_id is None` as "the row
    has gone" left the dashboard with no cursor from mount. Five committed snapshots caught it.
    Nothing is lost on a first fill, because nothing has been chosen — and a pane advertising
    "enter opens" with no highlighted row makes its keys silent no-ops until an arrow press.
    """
    one, two = _distinct("1", "one"), _distinct("2", "two")
    context = _context()
    context = replace(context, backend=replace(context.backend, sessions=_Launcher((one, two))))
    app = RemoteAgentsTui(context)

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)

        assert pane.highlighted == 0, "the pane opened with no cursor on its very first fill"


async def test_resting_on_nothing_survives_the_next_reload() -> None:
    """The mitigation must not undo itself on the timer it exists to defend against.

    Once a vanished row has cleared the cursor, the next reload reads the held id as `None`
    again — the same value a first fill reports. Without the populated/unpopulated distinction
    the pane would fall back to row 0 ten seconds later, which is the original hazard arriving
    one tick late instead of not at all.
    """
    one, two, three = _distinct("1", "one"), _distinct("2", "two"), _distinct("3", "three")
    launcher = _Launcher((one, two, three))
    context = _context()
    context = replace(context, backend=replace(context.backend, sessions=launcher))
    app = RemoteAgentsTui(context)

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)
        pane.highlighted = 2

        launcher.records = (one, two)
        await screen._reload_sessions_pane()
        assert pane.highlighted is None

        # A second tick, with nothing else changing.
        await screen._reload_sessions_pane()
        assert pane.highlighted is None, "the next tick put the cursor back on row 0"


async def test_a_resize_keeps_the_dashboard_cursor_on_its_session() -> None:
    """The other sessions position's resize, checked rather than assumed.

    `DashboardScreen.on_resize` reruns the whole of `_draw_session_rows`, which clears the pane
    and adds it back — the same clear/refill shape narrowed out of `SessionsScreen.on_resize`,
    on a pane whose rows are also sessions. It looks like a member of that class and it is
    worth saying why it is not.

    Two reasons, and both are properties of this pane rather than promises. It does not draw
    through `show_choices`, so no `_resting_generation` is taken and no `_rest_cursor` is
    scheduled — there is no deferred placement for an arrow press to race, which is the whole
    of what Task 1.3 removed. And the refill restores by key through `restore_highlight_by_id`,
    so the cursor lands back on the session it was on rather than on an index.

    What the refill does still do is replace the `Option` objects, so a selection queued across
    a dashboard resize is dropped by DEC-069 where the same selection on the sessions pane is
    now honoured. That is the conservative side of that entry and not a defect, but the two
    positions genuinely differ and a reader should find that written down rather than infer it.
    """
    one, two, three = _distinct("1", "one"), _distinct("2", "two"), _distinct("3", "three")
    context = _context()
    context = replace(
        context, backend=replace(context.backend, sessions=_Launcher((one, two, three)))
    )
    app = RemoteAgentsTui(context)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)
        pane.highlighted = 2
        held = pane.get_option_at_index(2).id

        await pilot.resize_terminal(80, 24)
        await pilot.pause()

        assert pane.highlighted is not None, "the resize left the pane with no cursor"
        assert pane.get_option_at_index(pane.highlighted).id == held, (
            "the dashboard resize moved the cursor off the owner's session"
        )


async def test_the_first_real_session_on_an_empty_pane_gets_a_cursor() -> None:
    """The empty→populated transition, which the first `was_populated` got wrong.

    An empty listing draws a *disabled* "No sessions running" placeholder, so a flag measured
    as `option_count > 0` called an empty pane populated. The owner's first session then
    arrived with no cursor at all: `held_id` was not in the new keys, the `when_gone="none"`
    branch fired, and `d` and Enter became silent no-ops until an arrow press.

    It was written up first as accepted parity with `SessionsScreen`, on the argument that it
    errs safe. Review took that apart, correctly: this pane **binds no stop keys** — the same
    comment two paragraphs up in `dashboard.py` says so — and where nothing destructive is
    bound there is no unsafe side to err away from. The entire cost was a dead `d`. Nor is it
    DEC-062's accepted cost 2, which is about a background refresh dropping *the owner's row*,
    not about a first arrival.

    A row nobody ever chose leaving is not the question `was_populated` asks, so it now counts
    enabled rows.
    """
    launcher = _Launcher(())
    context = _context()
    context = replace(context, backend=replace(context.backend, sessions=launcher))
    app = RemoteAgentsTui(context)

    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, DashboardScreen)
        await screen._reload_sessions_pane()
        pane = screen.query_one("#sessions-pane", OptionList)
        assert pane.option_count == 1, "the empty state draws exactly one placeholder row"
        assert pane.get_option_at_index(0).disabled

        launcher.records = (_distinct("1", "one"),)
        await screen._reload_sessions_pane()

        assert pane.option_count == 1
        assert pane.highlighted == 0, (
            "the owner's first session arrived with no cursor: the disabled empty-state "
            "placeholder was counted as a populated pane, so its departure read as the "
            "owner's row vanishing"
        )


async def test_the_dashboard_pane_stops_listening_while_another_screen_is_on_top() -> None:
    """Both session lists pause on suspend, and the subscription is half of pausing.

    `SessionsScreen` detaches on suspend for a reason its own comment states: a change
    arriving while a detail or modal stands on top would start the very tmux conversation the
    timer's pause exists to stop. This screen paused only its timer, so its subscription kept
    firing under every pushed screen. Inert today -- `_auto_reload_sessions` is guarded by
    `showing` -- which is exactly why it needed pinning: the guard was the only thing between
    this and the bug the sibling went out of its way to avoid.
    """
    from backends import FakeStateEvents

    events = FakeStateEvents()
    app = RemoteAgentsTui(_context((_record(),), state_events=events))

    async with app.run_test() as pilot:
        await pilot.pause()
        assert events.listeners, "the pane subscribes while it is the screen on top"

        await app.push_screen(
            __import__(
                "remote_agents.adapters.tui.screens.launch", fromlist=["ProfilesScreen"]
            ).ProfilesScreen()
        )
        await pilot.pause()
        assert events.listeners == [], "a suspended pane must not still be listening"

        await pilot.press("escape")
        await pilot.pause()
        assert events.listeners, "and must take the subscription back on the way in"


# --- the border says when the figures were read (R5), and where the legend went -------------


def _stale_claude_live_codex():
    later = datetime.now(UTC) + timedelta(days=3)
    return _limits_reader(
        AgentLimits(
            ProfileId("claude"),
            (UsageWindow("5h", 4.0), UsageWindow("week", 49.0, resets_at=later)),
            observed_at=datetime.now(UTC) - timedelta(hours=3),
            stale_source="status line",
        ),
        AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0, resets_at=later),)),
    )


@pytest.fixture
def read_at(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Freeze the border's clock: the one thing about the pane that depends on the time."""
    from remote_agents.adapters.tui.screens import dashboard

    stamps = ["22:36"]
    monkeypatch.setattr(dashboard, "_read_clock", lambda: stamps[-1])
    return stamps


@pytest.mark.parametrize("size", [(200, 50), (100, 30)])
async def test_the_border_subtitle_is_the_time_of_the_last_read(size, read_at) -> None:
    """R5: `read HH:MM` at every width, where the legend used to sit on a wide pane only."""
    app = RemoteAgentsTui(_context(limits=_stale_claude_live_codex(), accounts=("claude", "codex")))
    async with app.run_test(size=size) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert str(pane.border_subtitle) == "read 22:36"
        assert "even spend" not in str(pane.border_subtitle), "the legend is F1's now"


async def test_a_reload_that_raises_leaves_the_figures_and_their_time(read_at) -> None:
    """The time is the figures': a read that failed did not make them newer."""
    answers = [_stale_claude_live_codex()]

    async def then_failing():
        if answers:
            return await answers.pop(0)()
        raise RuntimeError("the provider changed its layout under an upgrade")

    app = RemoteAgentsTui(_context(limits=then_failing))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert str(pane.border_subtitle) == "read 22:36"

        read_at.append("23:10")
        await app.screen._reload_limits()
        await pilot.pause()
        assert str(pane.border_subtitle) == "read 22:36", "a failed read moved the time"
        assert _limit_lines(pane), "the figures stayed"


async def test_a_successful_reload_moves_the_time(read_at) -> None:
    app = RemoteAgentsTui(_context(limits=_stale_claude_live_codex(), accounts=("claude", "codex")))
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.pause()
        read_at.append("23:10")
        await app.screen._reload_limits()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert str(pane.border_subtitle) == "read 23:10"


async def test_the_border_subtitle_goes_when_the_pane_empties(read_at) -> None:
    """Readings, then a redraw with no agents: the time must not outlive the figures."""
    app = RemoteAgentsTui(_context(limits=_stale_claude_live_codex(), accounts=("claude", "codex")))
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        assert str(pane.border_subtitle or ""), "precondition: the time is drawn"
        app.screen._limit_rows = ()
        app.screen._draw_limits()
        await pilot.pause()
        assert str(pane.border_subtitle or "") == ""


async def test_enter_opens_a_row_and_the_border_names_the_key_that_closes_it(read_at) -> None:
    """R12 and R5: one row at a time; the subtitle leads with `enter collapse` while one is open."""
    app = RemoteAgentsTui(_context(limits=_stale_claude_live_codex(), accounts=("claude", "codex")))
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.pause()
        await pilot.pause()
        screen = app.screen
        pane = screen.query_one("#limits-pane", OptionList)
        before = pane.option_count

        await screen.choose("limits:row:claude")
        await pilot.pause()
        assert str(pane.border_subtitle) == "enter collapse · read 22:36"
        assert pane.option_count > before, "the opened row adds its lines"
        assert any("read    3h ago · via status line" in line for line in _limit_lines(pane))

        await screen.choose("limits:row:codex")
        await pilot.pause()
        assert screen._expanded == "codex", "one row is open at a time"

        await screen.choose("limits:row:codex")
        await pilot.pause()
        assert str(pane.border_subtitle) == "read 22:36"
        assert pane.option_count == before


async def test_an_open_row_stays_open_across_the_reload_and_keeps_the_cursor(read_at) -> None:
    app = RemoteAgentsTui(_context(limits=_stale_claude_live_codex(), accounts=("claude", "codex")))
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.pause()
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)
        await pilot.press("tab")
        pane.focus()
        pane.highlighted = pane.get_option_index("limits:row:codex")
        await app.screen.choose("limits:row:codex")
        await pilot.pause()

        await app.screen._reload_limits()
        await pilot.pause()
        assert app.screen._expanded == "codex"
        assert pane.get_option_at_index(pane.highlighted).id == "limits:row:codex"


async def test_the_dashboard_goes_compact_where_its_region_is_too_short(read_at) -> None:
    """R14: at 80x24 the region has fewer rows than the stacked layout needs, so one line per
    agent -- and at 120x60 it does not, so the stacked rows are drawn."""
    from remote_agents.ports.agent_usage import ResetGrant, ResetInventory

    later = datetime.now(UTC) + timedelta(days=3)
    inventory = ResetInventory(
        datetime.now(UTC), "fixture", 1, (ResetGrant("Full reset", 1, later, True),), True
    )

    def windows(week: float) -> tuple[UsageWindow, ...]:
        return (UsageWindow("5h", 4.0, resets_at=later), UsageWindow("week", week, resets_at=later))

    async def drawn(size) -> list[str]:
        reader = _limits_reader(
            AgentLimits(ProfileId("claude"), windows(49.0), inventory=inventory),
            AgentLimits(ProfileId("codex"), windows(61.0), inventory=inventory),
            AgentLimits(ProfileId("opencode"), windows(20.0)),
        )
        app = RemoteAgentsTui(_every_agent(limits=reader))
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await pilot.pause()
            return _limit_lines(app.screen.query_one("#limits-pane", OptionList))

    small, large = await drawn((80, 24)), await drawn((120, 60))
    assert len(small) == 4, small
    assert small[0].startswith("claude") and " wk " in small[0] and small[0].endswith("▼8"), small
    assert small[-1].startswith("grok") and small[-1].endswith("no reading yet"), small
    assert all(len(line) <= 28 for line in small), small
    assert len(large) == 10, large
    assert large[0].startswith("claude") and large[1].startswith("  5h "), large


# --- the four console panes carry their titles on round borders (sub-plan 3 Task 1.3) --------


class _TitledLauncher(SessionUseCaseDouble):
    async def refresh_readiness(self):
        return (_record(),)

    async def list_sessions(self):
        return (_record(),)


_TITLED_PANES = {
    # pane app, the widget its border is on, the title as the handoff README spells it
    "projects": ("ProjectsPane", "#choices", "Projects 2 · recent first"),
    "sessions": ("SessionsPane", "#choices", "Sessions 1 · ● 1 running"),
    "limits": ("LimitsPane", "#limits-pane", "Limits"),
    "feed": ("FeedPane", "#feed-pane", "Feed · ~ guessed · newest first · enter expands"),
}


@pytest.mark.parametrize("pane", list(_TITLED_PANES))
async def test_each_console_pane_carries_its_border_title_on_a_round_border(pane: str) -> None:
    from backends import tui_context_for
    from textual.content import Content

    from remote_agents.adapters.tui import panes

    app_name, selector, title = _TITLED_PANES[pane]
    other = CatalogProject("opaque-other", "other", "infra", "Registered")
    context = tui_context_for(
        sessions=_TitledLauncher(),
        projects=object(),
        profiles=(ProfileAvailability("claude", True),),
        refresh_catalogue=lambda: (_PROJECT, other),
        attach_argv=lambda session_id: ("true",),
        catalogue=(_PROJECT, other),
        console_hosted=True,
    )
    app = getattr(panes, app_name)(context)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.pause()
        # The frame is the pane's whole body, as the mock draws it: the filter, the footer
        # line and the action line sit inside it (the Stage 2 gate's fidelity finding M1).
        widget = app.screen.query_one("#body")
        inner = app.screen.query_one(selector)
        drawn = widget.border_title or ""
        plain = drawn.plain if isinstance(drawn, Content) else Content.from_markup(drawn).plain
        assert plain == title, f"{pane}: the border title reads {plain!r}"
        edge, colour = widget.styles.border_top
        assert edge == "round", f"{pane}: the border is {edge!r}, not round"
        assert inner.styles.border_top[0] in ("", "none"), f"{pane}: the list draws a second box"
        secondary = app.current_theme.secondary
        assert colour.hex.upper() == str(secondary).upper()[:7], (
            f"{pane}: the border is {colour.hex}, not $secondary {secondary}"
        )
        # `$text`, plain: not the `$primary` bold every framed list drew before the facelift.
        assert "bold" not in str(widget.styles.border_title_style), f"{pane}: the title is bold"
        assert widget.styles.border_title_color.hex.upper() != app.current_theme.primary.upper(), (
            f"{pane}: the title is still drawn in $primary"
        )
        # No idle sentence above the rows: the title already says what it said.
        assert not app.screen.query_one("#status").display, f"{pane}: an idle status is drawn"
        # One pane background, `$surface`, behind every row inside the frame (fidelity M1, round 2).
        surface = app.current_theme.surface.upper()
        # The *rendered* background: a transparent row shows the screen through it, and a
        # focused list is tinted; `styles.background` would see neither.
        tones = {
            f"{node.id or type(node).__name__}": node.background_colors[1].hex.upper()
            for node in (widget, *widget.query("*"))
            if node.display and node.region.area
        }
        assert set(tones.values()) == {surface}, f"{pane}: {tones}"


@pytest.mark.parametrize("pane", ["projects", "sessions"])
async def test_a_framed_pane_s_highlight_spans_the_whole_pane_width(pane: str) -> None:
    """The cursor row's background runs border to border, with its text one cell in (the
    handoff's `margin 0 -1`): the list's own padding moves onto each option."""
    from backends import tui_context_for
    from textual.geometry import Region

    from remote_agents.adapters.tui import panes

    app_name, selector, _title = _TITLED_PANES[pane]
    other = CatalogProject("opaque-other", "other", "infra", "Registered")
    context = tui_context_for(
        sessions=_TitledLauncher(),
        projects=object(),
        profiles=(ProfileAvailability("claude", True),),
        refresh_catalogue=lambda: (_PROJECT, other),
        attach_argv=lambda session_id: ("true",),
        catalogue=(_PROJECT, other),
        console_hosted=True,
    )
    app = getattr(panes, app_name)(context)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.pause()
        listing = app.screen.query_one(selector)
        row = listing.render_lines(Region(0, 0, listing.size.width, 1))[0]
        cells = [(segment.text, segment.style) for segment in row if segment.text]
        body = app.screen.query_one("#body").background_colors[1]

    first_style, last_style = cells[0][1], cells[-1][1]
    assert first_style.bgcolor == last_style.bgcolor, (first_style, last_style)
    assert first_style.bgcolor.triplet.hex.upper() != body.hex.upper(), "no highlight at the edge"
    assert "".join(text for text, _ in cells).startswith(" ▸"), cells[:3]


async def test_refresh_on_the_dashboard_re_reads_all_three_regions() -> None:
    """F5 on the dashboard reads the sessions, the limits and the feed again, not only the
    catalogue (red if a new limits reading waits for the next minute's refresh).

    Found by the Stage 3 demo: the dashboard inherited the projects list's refresh, so the
    README's "re-reads whatever the screen shows" held for one of its four regions.
    """
    reads = {"limits": 0, "feed": 0}

    async def limits():
        reads["limits"] += 1
        return ()

    async def feed():
        reads["feed"] += 1
        return ()

    launcher = _Launcher((_record(),))
    listed = 0
    original = launcher.list_sessions

    async def counted():
        nonlocal listed
        listed += 1
        return await original()

    launcher.list_sessions = counted  # type: ignore[method-assign]
    context = _context(feed=feed, limits=limits)
    app = RemoteAgentsTui(replace(context, backend=replace(context.backend, sessions=launcher)))
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        before = (dict(reads), listed)

        await pilot.press("f5")
        await pilot.pause()
        await pilot.pause()

    assert reads["limits"] > before[0]["limits"], (before, reads)
    assert reads["feed"] > before[0]["feed"], (before, reads)
    assert listed > before[1], (before, listed)
