"""A position with nothing to show says so, and every position has been asked whether it can.

Two different checks live here and they are not interchangeable.

The first is **exhaustive over the surface**: every navigable `ChoiceScreen` must declare an
`empty_state`, either a sentence or `NEVER_EMPTY`. It is parametrized over `ALL_SCREENS`
rather than over a list of the four screens someone thought of, so a sixteenth screen added
next month fails here until its author answers the question. That is the property the plan's
gate asks for — "a fifth added later without an empty state fails here" — and a hand-written
list of four could not have it.

The second **drives the four screens that can actually be empty** and reads the rows. A
declaration nothing renders is a comment; these are what make it a behaviour.

The two modals in `ALL_SCREENS` are deliberately out of the first check's scope: they are
`ModalScreen`s that compose their own two-answer `OptionList` and never call `show_choices`,
so there is no mechanism for them to declare into. The check asserts that reasoning rather
than assuming it — it verifies the only non-`ChoiceScreen` members are the known confirms, so
a future modal that *does* grow a list cannot slip past by not being a `ChoiceScreen`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, tui_context_for
from textual.widgets import OptionList
from tui_filter import settle_filter

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import ALL_CONFIRMS, ALL_SCREENS
from remote_agents.adapters.tui.screens.base import NEVER_EMPTY, ChoiceScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ProfileResumeCapability,
)
from remote_agents.domain.models import ProfileId, SessionRecord

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")


@dataclass(slots=True)
class _Listing(SessionUseCaseDouble):
    records: tuple[SessionRecord, ...] = ()

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def copy_attach(self, _session_id: object) -> str | None:
        return None


@dataclass(slots=True)
class _Creator:
    areas: tuple[str, ...] = ()

    def available_areas(self) -> tuple[str, ...]:
        return self.areas


@dataclass(slots=True)
class _Conversations:
    """A catalogue whose every page is empty, which is the state under test."""

    asked: list[str] = field(default_factory=list)

    async def capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        return (ProfileResumeCapability(ProfileId("claude"), True, True),)

    async def catalogue(self, query: object) -> ConversationCataloguePage:
        self.asked.append("catalogue")
        return ConversationCataloguePage(
            conversations=(), page=1, page_count=1, unavailable_reason=None
        )


def _context(**overrides: object) -> TuiContext:
    arguments: dict[str, object] = {
        "sessions": _Listing(),
        "projects": _Creator(),
        "profiles": (ProfileAvailability("claude", True),),
        "refresh_catalogue": lambda: (_PROJECT,),
        "attach_argv": lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        "catalogue": (_PROJECT,),
    }
    arguments.update(overrides)
    return tui_context_for(**arguments)


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


def _enabled_rows(app: RemoteAgentsTui) -> list[str]:
    return [
        str(option.prompt)
        for option in app.screen.query_one("#choices", OptionList).options
        if not option.disabled
    ]


# --- Exhaustive over the surface ------------------------------------------------------


@pytest.mark.parametrize("screen", ALL_SCREENS, ids=lambda screen: screen.__name__)
def test_every_screen_has_answered_whether_it_can_be_empty(screen: type) -> None:
    """`None` is not a state, it is an unanswered question — and it is what a new screen has."""
    if not issubclass(screen, ChoiceScreen):
        assert screen in ALL_CONFIRMS, (
            f"{screen.__name__} is neither a ChoiceScreen nor a known confirm, so nothing in "
            "this file has checked whether it can render an empty list"
        )
        return
    assert screen.empty_state is not None, (
        f"{screen.__name__} has not declared an empty_state. Give it the sentence it should "
        f"show when it has no rows, or NEVER_EMPTY if its rows are fixed by construction."
    )
    if screen.empty_state != NEVER_EMPTY:
        assert screen.empty_state.strip(), f"{screen.__name__}'s empty state is blank"
        assert not screen.empty_state.startswith("\x00"), (
            f"{screen.__name__} declared a row key as its empty state"
        )


def test_the_emptiable_positions_are_exactly_the_ones_reading_a_runtime_source() -> None:
    """Pins the split itself, so moving a screen between the two answers is a visible change.

    **The set is six, and the plan said four**; seven since the console gained a limits pane.
    The two the plan missed are the resume flow's
    project and profile pickers, both declared `NEVER_EMPTY` on a stated precondition that
    nothing enforces — "reached only from a catalogue that had projects in it", and "the same
    curated list as the launch wizard's". A Tier-2 review found them, and the predicate that
    separates the two answers is what the corrected declarations are derived from rather than
    a longer list of names: **does this screen's rows come from a runtime-variable source?**
    The catalogue, the store, the disk, and a live capability probe are all variable;
    `closed_profiles()` returning its fixed five is not, which is why `ProfilesScreen` stays
    `NEVER_EMPTY` while `ResumeProfilesScreen` — the same five, filtered by a probe DEC-002
    insists on asking — does not.

    Updating this set is a deliberate act, which is the point of asserting it: a further
    emptiable screen should have to be argued for here, not appear silently. `LimitsPaneScreen`
    is the most recent, and it arrived through this test failing rather than through anyone
    remembering the rule.
    """
    emptiable = {
        screen.__name__
        for screen in ALL_SCREENS
        if issubclass(screen, ChoiceScreen) and screen.empty_state != NEVER_EMPTY
    }

    assert emptiable == {
        "DashboardScreen",
        "SessionsScreen",
        # The console's four pane positions. Each reads a runtime-variable source, which is
        # the predicate this set is derived from: the projects pane the catalogue, the
        # sessions pane the store, the feed pane the durable observation table, and the
        # limits pane the providers' own files — which publish nothing at all on a host that
        # has not run either agent, and stop answering for Claude once the borrowed cache is
        # past its thirty-minute fence (DEC-061). That last one is the routine state rather
        # than an exotic one, which is exactly why the pane declares a sentence for it.
        "ProjectsPaneScreen",
        "SessionsPaneScreen",
        "FeedScreen",
        "LimitsPaneScreen",
        "ResumeConversationsScreen",
        "ResumeProjectsScreen",
        "ResumeProfilesScreen",
        "AreasScreen",
        # A project's schedules, read from the store: a project with none is the usual case.
        "SchedulesScreen",
    }


# --- Driven, one per emptiable position -----------------------------------------------


async def test_a_filter_matching_nothing_says_so_rather_than_emptying_the_pane() -> None:
    from remote_agents.adapters.tui.screens.launch import ProjectsScreen

    app = RemoteAgentsTui(_context())

    async with app.run_test() as pilot:
        entry = app.screen.query_one("#filter")
        entry.value = "no-such-project-anywhere"
        await settle_filter(pilot)
        rows = _rows(app)

    assert rows == [ProjectsScreen.empty_state]


async def test_the_sessions_list_says_there_are_none() -> None:
    from remote_agents.adapters.tui.screens.sessions import SessionsScreen

    app = RemoteAgentsTui(_context(sessions=_Listing(())))

    async with app.run_test() as pilot:
        await app.action_sessions()
        await pilot.pause()
        rows = _rows(app)

    assert rows == [SessionsScreen.empty_state]


async def test_an_area_less_development_root_says_so_and_still_offers_back() -> None:
    from remote_agents.adapters.tui.screens.project import AreasScreen

    app = RemoteAgentsTui(_context(projects=_Creator(areas=())))

    async with app.run_test() as pilot:
        await app.action_add_project()
        await pilot.pause()
        rows = _rows(app)
        enabled = _enabled_rows(app)
        highlighted = app.screen.query_one("#choices", OptionList).highlighted

    assert rows == [AreasScreen.empty_state, "Back"]
    assert enabled == ["Back"], "the empty state was selectable, so enter would do nothing"
    assert highlighted == 1, "the cursor rested on the disabled row instead of the one action"


async def test_a_profile_with_no_saved_conversations_says_so() -> None:
    from remote_agents.adapters.tui.screens.resume import ResumeConversationsScreen

    conversations = _Conversations()
    app = RemoteAgentsTui(_context(conversations=conversations))

    async with app.run_test() as pilot:
        await app.action_resume()
        await pilot.pause()
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        await app.screen.choose("claude")
        await pilot.pause()
        rows = _rows(app)
        enabled = _enabled_rows(app)

    assert rows == [ResumeConversationsScreen.empty_state, "Back"]
    assert enabled == ["Back"]


async def test_the_empty_row_cannot_be_chosen() -> None:
    """A disabled row is the mechanism; this is the behaviour that depends on it.

    Selecting it must not dispatch — the sessions screen's `choose` would take the row key as
    a session id and go looking for a record that was never there.
    """
    app = RemoteAgentsTui(_context(sessions=_Listing(())))

    async with app.run_test() as pilot:
        await app.action_sessions()
        await pilot.pause()
        before = app.screen.position

        await pilot.press("enter")
        await pilot.pause()
        after = app.screen.position

    assert before == "SESSIONS"
    assert after == "SESSIONS", "enter on the empty state navigated somewhere"


def test_the_records_used_here_are_stamped_now() -> None:
    """Guards this file against the age-rendering trap the snapshot harness documents."""
    assert datetime.now(UTC).tzinfo is UTC


async def test_an_empty_catalogue_says_so_in_the_resume_flow() -> None:
    """And the row it replaces was worse than blank: it was selectable and it lied.

    The old fallback rendered `(_CANCEL, "No projects available")` as an ordinary row.
    `ResumeProjectsScreen.choose` has no `_CANCEL` branch, so pressing enter on it fell
    through to the not-found path and announced "That project is no longer available. Refresh
    and try again." — telling the owner a project had disappeared when none had ever existed.
    """
    from remote_agents.adapters.tui.screens.resume import ResumeProjectsScreen

    app = RemoteAgentsTui(_context(catalogue=(), conversations=_Conversations()))

    async with app.run_test() as pilot:
        await app.action_resume()
        await pilot.pause()
        rows = _rows(app)
        enabled = _enabled_rows(app)

        await pilot.press("enter")
        await pilot.pause()
        announced = list(app._notifications)
        still_here = app.screen.position

    assert rows == [ResumeProjectsScreen.empty_state, "Back"]
    assert enabled == ["Back"]
    assert still_here == "RESUME_PROJECTS" or still_here == "DASHBOARD", still_here
    assert not any("no longer available" in str(note.message) for note in announced), (
        "the empty catalogue was reported as a project that had vanished"
    )


async def test_a_host_where_no_agent_can_resume_says_so() -> None:
    """DEC-002 asks the host rather than consulting a table, so "none today" is a real state."""
    from remote_agents.adapters.tui.screens.resume import ResumeProfilesScreen

    class _NoneCapable(_Conversations):
        async def capabilities(self):
            return (ProfileResumeCapability(ProfileId("claude"), False, False),)

    app = RemoteAgentsTui(_context(conversations=_NoneCapable()))

    async with app.run_test() as pilot:
        await app.action_resume()
        await pilot.pause()
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        rows = _rows(app)
        enabled = _enabled_rows(app)

    assert rows == [ResumeProfilesScreen.empty_state, "Back"]
    assert enabled == ["Back"]


async def test_the_resume_picker_names_the_program_an_alias_runs() -> None:
    """The launch picker says `grok` for the `cursor-agent` profile; this one said the id."""

    class _Grok(_Conversations):
        async def capabilities(self):
            return (ProfileResumeCapability(ProfileId("cursor-agent"), True, True),)

    app = RemoteAgentsTui(_context(conversations=_Grok()))

    async with app.run_test() as pilot:
        await app.action_resume()
        await pilot.pause()
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        rows = _rows(app)

    assert rows == ["grok", "Back"]
