"""The F-key row: one table, bound on the app, acting on the console's published selection.

Sub-plan 03 Task 1.1. Every check here reads `adapters/tui/keys.py::FUNCTION_KEYS` rather
than spelling the keys out, so a row added to the table is a row covered here on the same
commit -- and the session-shaped keys (F3, F4, F6, F8, F9) are driven through the same doubles
the row keys' own tests use, because the claim is that F8 resolves its session as `s` does.

Test names deliberately avoid the substrings later tasks reserve for their own `-k` selectors.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from backends import SessionUseCaseDouble, backend_for
from console_selection import SelectionConsole
from stop_results import a_clean_stop, a_stop_that_did_not_take
from textual._xterm_parser import XTermParser
from textual.binding import Binding
from textual.events import Key
from tui_feedback import announcements, status
from tui_positions import position, press_until_asked

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.keys import (
    FUNCTION_KEYS,
    SESSION_STOP_ACTIONS,
    FunctionKey,
    function_key_bindings,
)
from remote_agents.adapters.tui.panes import FeedPane, ProjectsPane, SessionsPane
from remote_agents.adapters.tui.screens.confirm import ConfirmScreen, ForceConfirmModal
from remote_agents.adapters.tui.screens.sessions import (
    RenameScreen,
    SessionDetailScreen,
)
from remote_agents.application.commands import (
    CleanupCommand,
    ForceStopCommand,
    GracefulStopCommand,
)
from remote_agents.application.profiles import ProfileAvailability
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
from remote_agents.ports.terminal import TerminalObservation

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")

#: What an xterm-family terminal sends for each function key, by the name Textual gives it.
#: F11 is included on purpose: the terminal delivers it like any other, so its absence from
#: the table has to be the table's doing and not the terminal's.
_XTERM_SEQUENCES = {
    "f1": "\x1bOP",
    "f2": "\x1bOQ",
    "f3": "\x1bOR",
    "f4": "\x1bOS",
    "f5": "\x1b[15~",
    "f6": "\x1b[17~",
    "f7": "\x1b[18~",
    "f8": "\x1b[19~",
    "f9": "\x1b[20~",
    "f10": "\x1b[21~",
    "f11": "\x1b[23~",
    "f12": "\x1b[24~",
}


def _record(state: SessionState = SessionState.RUNNING, *, ordinal: int = 1) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity("existing", "claude", "regular", ordinal),
        state,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Listing(SessionUseCaseDouble):
    async def fresh_target(self, record):
        return FreshTarget(Path("/tmp/project"))

    async def fresh_folder(self, record):
        return Path("/tmp/project")

    records: tuple[SessionRecord, ...] = ()
    #: Every command issued, in order -- the id matters, not only the count, because a key
    #: acting on the pane's own rows instead of the published selection issues one too.
    issued: list[object] = field(default_factory=list)
    observation: TerminalObservation | None = None

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def copy_attach(self, _session_id) -> str | None:
        return None

    async def graceful_stop(self, command: GracefulStopCommand) -> TerminalObservation:
        self.issued.append(command)
        return self.observation or a_clean_stop()

    async def cleanup(self, command: CleanupCommand) -> None:
        self.issued.append(command)

    async def force_stop(self, command: ForceStopCommand) -> TerminalObservation:
        self.issued.append(command)
        return a_clean_stop()


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("infra",)


class _Capture:
    """Records which session's output was asked for, which is how F3 names its row."""

    def __init__(self) -> None:
        self.asked: list[SessionId] = []

    async def __call__(self, session_id: SessionId) -> str:
        self.asked.append(session_id)
        return "captured output"


def _context(
    launcher: _Listing, *, capture: _Capture | None = None, waiting_reason=None
) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=launcher,  # type: ignore[arg-type]
            projects=_Creator(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_EXISTING,),
            catalogue=(_EXISTING,),
            capture=capture,
            waiting_reason=waiting_reason,
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


def _on_a_console(launcher: _Listing, console: SelectionConsole) -> TuiContext:
    return replace(
        _context(launcher),
        console_read_selection=console.read,
        console_holds_slot=console.holds_console_slot,
    )


def _action_name(action: str) -> str:
    """`session_key('inspect')` -> `session_key`; `refresh` -> `refresh`."""
    return action.split("(", 1)[0]


# --- the table --------------------------------------------------------------------------


def test_the_table_is_eleven_keys_and_f11_is_not_one_of_them() -> None:
    """F1-F10 and F12, and F11 absent by construction rather than by omission."""
    assert isinstance(FUNCTION_KEYS, tuple), "the table must be a literal tuple, not derived"
    assert all(isinstance(entry, FunctionKey) for entry in FUNCTION_KEYS)
    keys = [entry.key for entry in FUNCTION_KEYS]
    assert len(keys) == 11, f"the table has {len(keys)} entries: {keys}"
    assert len(set(keys)) == 11, f"a key is bound twice: {keys}"
    assert "f11" not in keys, "F11 is reserved and must not be in the table"
    assert set(keys) == {f"f{n}" for n in range(1, 11)} | {"f12"}


def test_the_table_reads_in_key_order_with_a_label_and_a_borrowing_each() -> None:
    """Prose generators will read this table, so its shape is part of the contract."""
    numbers = [int(entry.key[1:]) for entry in FUNCTION_KEYS]
    assert numbers == sorted(numbers), "the table is not in F-key order"
    for entry in FUNCTION_KEYS:
        assert entry.label and entry.label == entry.label.lower(), (
            f"{entry.key}: the footer reads lower-case labels, got {entry.label!r}"
        )
        assert entry.borrowed_from, f"{entry.key} says nothing about where it was borrowed from"


def test_every_table_entry_names_an_action_the_app_has() -> None:
    """A bound key whose action does not exist is a key that raises out of a keypress."""
    missing = [
        entry.key
        for entry in FUNCTION_KEYS
        if not callable(getattr(RemoteAgentsTui, f"action_{_action_name(entry.action)}", None))
    ]
    assert not missing, f"these keys name actions the app does not have: {missing}"


async def test_duplicate_letters_do_nothing_on_the_console_sessions_pane() -> None:
    chosen = _record()
    listing = _Listing((chosen,))
    app = SessionsPane(_context(listing))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert {"s", "f", "p"}.isdisjoint(app.screen.active_bindings)
        await pilot.press("s", "f", "p")
        assert position(app) == "SESSIONS_PANE"
        assert listing.issued == []


def test_the_terminal_delivers_each_key_under_the_name_the_table_binds() -> None:
    """The xterm sequences arrive as `f1`..`f12`, which is what the bindings are keyed by.

    Driven through Textual's own parser on the pinned version, because a table keyed by names
    the terminal never sends would bind eleven keys that can never be pressed.
    """
    parser = XTermParser()
    delivered = {}
    for name, sequence in _XTERM_SEQUENCES.items():
        events = list(parser.feed(sequence))
        assert len(events) == 1 and isinstance(events[0], Key), f"{name}: {events}"
        delivered[name] = events[0].key
    assert delivered == {name: name for name in _XTERM_SEQUENCES}
    for entry in FUNCTION_KEYS:
        assert delivered[entry.key] == entry.key
    # The terminal does send F11; the table is what leaves it out.
    assert delivered["f11"] == "f11"


def test_every_binding_built_from_the_table_is_priority_and_drawn_as_declared() -> None:
    bindings = function_key_bindings()
    assert len(bindings) == len(FUNCTION_KEYS)
    for entry, binding in zip(FUNCTION_KEYS, bindings, strict=True):
        assert isinstance(binding, Binding)
        assert binding.key == entry.key
        assert binding.action == entry.action
        assert binding.description == entry.label
        assert binding.priority is True, f"{entry.key} is not a priority binding"
        assert binding.show is entry.footer, (
            f"{entry.key} is drawn in the footer as {binding.show}, not as the table's "
            f"{entry.footer}"
        )


def test_the_app_binds_every_table_key_as_built() -> None:
    """`RemoteAgentsTui.BINDINGS` carries the table, and nothing else claims an F-key."""
    declared = {binding.key: binding for binding in RemoteAgentsTui.BINDINGS}
    for entry in FUNCTION_KEYS:
        assert entry.key in declared, f"{entry.key} is not bound on the app"
        assert declared[entry.key].action == entry.action
        assert declared[entry.key].priority is True
        assert declared[entry.key].show is entry.footer
    stray = sorted(
        key
        for key in declared
        if key.startswith("f") and key[1:].isdigit() and key not in {e.key for e in FUNCTION_KEYS}
    )
    assert not stray, f"F-keys bound outside the table: {stray}"


# --- the session-shaped keys, driven as keypresses ---------------------------------------


async def test_i_on_the_sessions_pane_inspects_the_highlighted_row() -> None:
    """Inspect on the sessions pane resolves the row the pane has highlighted, like `i`."""
    chosen = _record()
    capture = _Capture()
    app = SessionsPane(_context(_Listing((chosen,)), capture=capture))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert app.screen.highlighted_session() == str(chosen.session_id)

        await pilot.press("i")
        await pilot.pause()

        reached = position(app)

    assert reached == "INSPECT", f"Inspect reached {reached}"
    assert capture.asked == [chosen.session_id], "inspect captured the wrong session"


async def test_f4_lists_current_prompts_and_rechecks_before_opening() -> None:
    waiting, ready = _record(), _record(ordinal=2)
    reasons = {waiting.session_id: "Folder trust"}
    read = AsyncMock(side_effect=reasons.get)
    app = ProjectsPane(_context(_Listing((waiting, ready)), waiting_reason=read))
    async with app.run_test() as pilot:
        await pilot.press("f4")
        await pilot.pause()
        assert app.screen.waiting
        assert list(app.screen._drawn) == [str(waiting.session_id)]
        reasons.clear()
        await pilot.press("enter")
        await pilot.pause()
        assert app.screen.waiting and not app.screen._drawn
        await pilot.press("escape")


@pytest.mark.parametrize("width", [70, 140])
async def test_each_f4_row_shows_what_is_asked_at_any_width(width: int) -> None:
    """The reason was appended to a row laid out to the pane's width, so it was always cut."""
    from textual.widgets import OptionList

    waiting = _record()
    read = AsyncMock(return_value="Waiting for your answer")
    app = ProjectsPane(_context(_Listing((waiting,)), waiting_reason=read))
    async with app.run_test(size=(width, 30)) as pilot:
        await pilot.press("f4")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        row = choices.get_option_at_index(0).prompt
        room = choices.scrollable_content_region.width
        await pilot.press("escape")

    assert "Waiting for your answer" in str(row)
    assert row.cell_length <= room


async def test_f8_from_the_feed_pane_stops_the_published_selection_and_says_how_it_went() -> None:
    """DEC-018: one graceful stop, no modal, against the published id, from a listless pane.

    Driven with a stop that did not take, so there is something to announce -- and asserted
    in the toast rather than the status line, which on the feed pane describes the feed.
    """
    chosen = _record()
    console = SelectionConsole(selected=chosen.session_id)
    listing = _Listing((chosen,), observation=a_stop_that_did_not_take("the pane is still alive"))
    app = FeedPane(_on_a_console(listing, console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        before = status(app)

        await pilot.press("f8")
        await pilot.pause()

        asked = isinstance(app.screen, ForceConfirmModal)
        after = status(app)
        said = announcements(app)
        if asked:
            # A modal left up at block exit hangs the teardown; dismiss it and let `asked`
            # report the regression as a failure instead.
            await pilot.press("escape")
            await pilot.pause()

    assert [type(command) for command in listing.issued] == [GracefulStopCommand]
    assert listing.issued[0].session_id == chosen.session_id
    assert not asked, "a graceful stop asked first"
    assert after == before, "the outcome was written over the feed's own status"
    assert any("did not" in words or "still alive" in words for words in said), (
        "the stop's outcome was not announced"
    )


async def test_f9_posts_the_force_question_and_it_rests_on_abort() -> None:
    """DEC-025/DEC-068: F9 posts, the screen's handler asks, and the modal defaults to abort.

    Captured inside the block, asserted outside: an assertion raised while the confirmation is
    up leaves its worker waiting on an answer and presents as a hung suite.
    """
    chosen = _record()
    console = SelectionConsole(selected=chosen.session_id)
    listing = _Listing((chosen,))
    app = FeedPane(_on_a_console(listing, console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()

        await press_until_asked(app, "f9")
        await pilot.pause()

        asked = isinstance(app.screen, ForceConfirmModal)
        choices = app.screen.query_one("#choices")
        resting = [option.id for option in choices.options][choices.highlighted]

        await pilot.press("escape")
        await pilot.pause()
        dismissed = not isinstance(app.screen, ForceConfirmModal)
        alive = app.is_running

    assert asked, "F9 did not ask before killing"
    assert resting != "force-confirm", "the destructive option must not be preselected"
    assert dismissed, "escape did not dismiss the modal"
    assert listing.issued == [], "an aborted confirmation issued a stop anyway"
    assert alive, "the surface stopped answering after the modal"


async def test_f6_replaces_the_displayed_agent_on_one_press() -> None:
    """F6 acts on its press (DEC-169): no question, and the displayed agent, not the
    selected row, is the one replaced; the result names the folder."""
    displayed, selected = _record(), _record(ordinal=2)
    context = _on_a_console(
        _Listing((displayed, selected)), SelectionConsole(selected=selected.session_id)
    )
    launch = AsyncMock()
    app = SessionsPane(
        replace(
            context,
            console_displayed_session=AsyncMock(return_value=displayed.session_id),
            pane_idle=AsyncMock(return_value=True),
        )
    )
    app.replace_with_fresh = launch
    async with app.run_test() as pilot:
        await pilot.press("down", "f6")
        await pilot.pause()
        await pilot.pause()
        launch.assert_awaited_once()
        assert launch.await_args.args[0].session_id == displayed.session_id
        assert not isinstance(app.screen, ConfirmScreen)
        assert any("/tmp/project" in said for said in announcements(app))


async def test_f6_on_a_session_whose_folder_is_gone_names_it_and_opens_the_project() -> None:
    """The fallback is never silent: the result names the folder that is gone and the
    project folder the fresh session opens in, and the replacement is made there."""
    displayed = _record()
    gone, project = Path("/fixture/worktrees/x"), Path("/fixture/project")

    class Gone(_Listing):
        async def fresh_target(self, record):
            return FreshTarget(project, gone)

    context = _on_a_console(Gone((displayed,)), SelectionConsole(selected=displayed.session_id))
    launch = AsyncMock()
    app = SessionsPane(
        replace(
            context,
            console_displayed_session=AsyncMock(return_value=displayed.session_id),
            pane_idle=AsyncMock(return_value=True),
        )
    )
    app.replace_with_fresh = launch
    async with app.run_test() as pilot:
        await pilot.press("f6")
        await pilot.pause()
        await pilot.pause()
        said = " ".join(announcements(app))
    assert f"Its folder {gone} is gone, so it opens in the project folder." in said
    assert f"session in {project} with" in said
    assert launch.await_args.args[1].folder == project


async def test_the_stop_keys_are_refused_on_the_rename_box_and_the_others_are_not() -> None:
    """F8/F9 inherit exactly the bare `s`/`f` bounds on a screen that commits typed text.

    The binding is `priority=True`, so the `Input` never sees the key; the refusal has to be
    `check_action`'s, and it is asserted both as the answer and as the absence of a stop.
    """
    chosen = _record()
    console = SelectionConsole(selected=chosen.session_id)
    listing = _Listing((chosen,))
    app = ProjectsPane(_on_a_console(listing, console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.push_screen(RenameScreen(str(chosen.session_id)))
        await pilot.pause()
        assert position(app) == "RENAME"

        offered = {name: app.check_action("session_key", (name,)) for name in SESSION_STOP_ACTIONS}

        await pilot.press("f8")
        await pilot.pause()
        await pilot.press("f9")
        await pilot.pause()

        landed = position(app)
        # Escape first, assert after: if the gate were gone, F9 would have posted the force
        # question and a modal left up at block exit hangs `run_test`'s teardown rather than
        # failing. Dismissing it turns that regression into a failure `landed` can report.
        if isinstance(app.screen, ForceConfirmModal):
            await pilot.press("escape")
            await pilot.pause()

    assert offered["graceful"] is False, "F8 is live on the rename box"
    assert offered["force"] is False, "F9 is live on the rename box"
    assert listing.issued == [], f"a refused stop key issued {listing.issued}"
    assert landed == "RENAME", f"a refused stop key moved the owner to {landed}"


async def test_a_session_key_with_nothing_selected_warns_and_goes_nowhere() -> None:
    """DEC-027: the key warns on itself; it never asks and never navigates as a refusal."""
    console = SelectionConsole(selected=None)
    app = ProjectsPane(_on_a_console(_Listing(()), console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        before = position(app)

        await pilot.press("f8")
        await pilot.pause()

        assert position(app) == before
        assert announcements(app, severity="warning") == ["No session is selected."]


async def test_no_session_key_fires_behind_a_modal() -> None:
    """The other side of DEC-025's hazard: nothing pops a modal out from under its handler."""
    console = SelectionConsole(selected=SessionId.new())
    app = ProjectsPane(_on_a_console(_Listing(()), console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        app.push_screen(ForceConfirmModal("Force stop this session?"))
        await pilot.pause()

        refused = {name: app.check_action("session_key", (name,)) for name in SESSION_STOP_ACTIONS}
        assert app.check_action("projects_home", ()) is False
        reads = console.reads

        await pilot.press("f4")
        await pilot.press("f12")
        await pilot.pause()

        assert isinstance(app.screen, ForceConfirmModal), "a key navigated out from under a modal"
        assert console.reads == reads, "a key behind a modal read the console's selection"

    assert all(answer is False for answer in refused.values()), refused


# --- F12 ----------------------------------------------------------------------------------


async def test_f12_unwinds_to_the_projects_position() -> None:
    chosen = SessionId.new()
    console = SelectionConsole(selected=chosen)
    app = ProjectsPane(_on_a_console(_Listing(()), console))

    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        home = position(app)
        await app.push_screen(SessionDetailScreen(str(chosen)))
        await pilot.pause()
        assert position(app) != home

        await pilot.press("f12")
        await pilot.pause()

        assert position(app) == home, f"F12 landed on {position(app)}"
        assert len(app.screen_stack) == 1


# --- Task 1.2: Settings and help --------------------------------------------------------


def _surfaces() -> list[type[RemoteAgentsTui]]:
    """The four console pane surfaces and the standalone terminal -- every process F2 runs in."""
    from remote_agents.adapters.tui.panes import LimitsPane

    return [RemoteAgentsTui, ProjectsPane, SessionsPane, LimitsPane, FeedPane]


async def test_f2_opens_the_settings_screen_from_every_surface() -> None:
    """One key, five processes, the same Settings rows plus Back (BL-057).

    Started with ten rows for the then-current settings; OpenCode's remote control, limits
    source, early reset and restart rows brought the shared list to thirteen, and this test
    asserts the rendered list equals `settings_rows` rather than restating each addition."""
    from textual.widgets import OptionList

    from remote_agents.adapters.tui.screens.settings import SettingsScreen, settings_rows

    for surface in _surfaces():
        app = surface(_context(_Listing(())))
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("f2")
            await pilot.pause()

            assert isinstance(app.screen, SettingsScreen), (
                f"F2 on {surface.__name__} left us on {type(app.screen).__name__}"
            )
            choices = app.screen.query_one("#choices", OptionList)
            drawn = [choices.get_option_at_index(index).id for index in range(choices.option_count)]
            expected = list(settings_rows(app.screen.services.backend))
            assert drawn == expected, f"{surface.__name__} drew {drawn}"
            assert len(drawn) == len(set(drawn))

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, SettingsScreen), (
                f"escape did not leave Settings on {surface.__name__}"
            )


async def test_f2_on_a_name_step_with_text_typed_is_refused_and_the_text_survives() -> None:
    """Guarded as a flow jump: `None` while work is in flight -- drawn, greyed and inert."""
    from textual.widgets import Input

    from remote_agents.adapters.tui.screens.project import NameScreen
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    app = RemoteAgentsTui(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.push_screen(NameScreen("infra"))
        await pilot.pause()
        entry = app.screen.query_one("#filter", Input)
        entry.focus()
        await pilot.press(*"nightly")
        await pilot.pause()
        assert entry.value == "nightly", "the fixture never typed anything"
        assert app.check_action("settings", ()) is None

        await pilot.press("f2")
        await pilot.pause()

        assert isinstance(app.screen, NameScreen), "F2 left the name step with text half-typed"
        assert not isinstance(app.screen, SettingsScreen)
        assert app.screen.query_one("#filter", Input).value == "nightly"


async def test_f2_is_not_offered_behind_a_modal_and_does_nothing_there() -> None:
    """A modal is one question awaiting an answer; F2 is `False` there, not `None`."""
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    app = RemoteAgentsTui(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.push_screen(ForceConfirmModal("Stop it?"))
        await pilot.pause()

        assert app.check_action("settings", ()) is False
        await pilot.press("f2")
        await pilot.pause()
        still_asking = isinstance(app.screen, ForceConfirmModal)
        opened = any(isinstance(screen, SettingsScreen) for screen in app.screen_stack)

        await pilot.press("escape")
        await pilot.pause()

    assert still_asking, "F2 dismissed or covered the question"
    assert not opened


async def test_f1_opens_the_help_panel_on_the_projects_pane_and_question_mark_is_filter_text() -> (
    None
):
    """F1 is never text, so it works from inside the filter; `?` is a character there.

    The pane rests on its list and `/` moves the keyboard into the filter -- the same route
    `test_the_settings_key_is_text_inside_the_projects_filter` takes for `,`.
    """
    from textual.widgets import HelpPanel, Input

    app = ProjectsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()
        assert isinstance(app.focused, Input), "fixture: `/` did not reach the filter"

        await pilot.press("question_mark")
        await pilot.pause()
        assert app.screen.query_one("#filter", Input).value == "?"
        assert not app.screen.query(HelpPanel), "`?` opened help from inside the filter"

        await pilot.press("f1")
        await pilot.pause()
        assert app.screen.query(HelpPanel), "F1 did not open the help panel"
        assert app.screen.query_one("#filter", Input).value == "?", "F1 touched the filter text"


async def test_question_mark_on_the_sessions_pane_opens_the_help_panel() -> None:
    """Where no `Input` is focused the bare key is the help key, as in htop and less."""
    from textual.widgets import HelpPanel

    app = SessionsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()

        await pilot.press("question_mark")
        await pilot.pause()

        assert app.screen.query(HelpPanel), "`?` did not open the help panel"


async def test_f1_pressed_again_closes_the_help_panel() -> None:
    """A toggle, because the panel takes a third of the screen and escape is spoken for."""
    from textual.widgets import HelpPanel

    app = SessionsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("f1")
        await pilot.pause()
        assert app.screen.query(HelpPanel)

        await pilot.press("f1")
        await pilot.pause()

        assert not app.screen.query(HelpPanel), "the second F1 left the panel up"


async def test_the_help_panel_lists_the_f_keys_by_the_table_s_labels() -> None:
    """What the panel lists is the footer's set, so the labels are `FUNCTION_KEYS`' own."""
    from textual.widgets import HelpPanel

    app = SessionsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("f1")
        await pilot.pause()
        assert app.screen.query(HelpPanel)
        active = app.screen.active_bindings

        for entry in FUNCTION_KEYS:
            if entry.key not in active:
                continue  # hidden where the position refuses it, which is the footer's rule too
            assert active[entry.key].binding.description == entry.label, (
                f"{entry.key} is listed as {active[entry.key].binding.description!r}"
            )
        assert {"f1", "f2", "f5", "f10"} <= set(active), sorted(active)


async def test_help_is_not_offered_behind_a_modal() -> None:
    from textual.widgets import HelpPanel

    app = RemoteAgentsTui(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.push_screen(ForceConfirmModal("Stop it?"))
        await pilot.pause()

        assert app.check_action("help", ()) is False
        await pilot.press("f1")
        await pilot.press("question_mark")
        await pilot.pause()
        opened = bool(app.screen.query(HelpPanel))

        await pilot.press("escape")
        await pilot.pause()

    assert not opened


# --- Task 1.3: list keys and the universal three ----------------------------------------


def _three_records() -> tuple[SessionRecord, ...]:
    return tuple(_record(ordinal=index) for index in (1, 2, 3))


async def test_vim_keys_move_the_sessions_cursor_and_reach_both_ends() -> None:
    """`j`/`k` step, `g`/`G` jump -- the list keys of vim, less and k9s, on the sessions list."""
    from textual.widgets import OptionList

    app = SessionsPane(_context(_Listing(_three_records())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.option_count == 3, "fixture: three rows expected"
        assert choices.highlighted == 0

        await pilot.press("j")
        await pilot.pause()
        assert choices.highlighted == 1, "`j` did not move down"

        await pilot.press("k")
        await pilot.pause()
        assert choices.highlighted == 0, "`k` did not move up"

        await pilot.press("G")
        await pilot.pause()
        assert choices.highlighted == 2, "`G` did not reach the end"

        await pilot.press("g")
        await pilot.pause()
        assert choices.highlighted == 0, "`g` did not reach the top"


async def test_vim_keys_never_scroll_a_disabled_limits_row_into_selection() -> None:
    """Every limits row is disabled, so the cursor has nowhere legal to go and stays on nothing."""
    from textual.widgets import OptionList

    from remote_agents.adapters.tui.panes import LimitsPane

    app = LimitsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        choices = app.screen.query_one("#limits-pane", OptionList)
        assert app.focused is choices, "fixture: the limits pane does not rest on its list"
        assert choices.option_count >= 1, "fixture: the limits pane drew no rows"
        assert all(
            choices.get_option_at_index(index).disabled for index in range(choices.option_count)
        ), "fixture: expected every limits row to be disabled"

        for key in ("j", "k", "G", "g", "j"):
            await pilot.press(key)
            await pilot.pause()
            highlighted = choices.highlighted
            assert highlighted is None or not choices.get_option_at_index(highlighted).disabled, (
                f"`{key}` selected a disabled row"
            )


async def test_vim_key_j_is_text_inside_the_projects_filter() -> None:
    """Bare letters are text wherever an `Input` holds the keyboard -- the projects rule."""
    from textual.widgets import Input, OptionList

    app = ProjectsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        before = choices.highlighted

        await pilot.press("j")
        await pilot.pause()

        assert app.screen.query_one("#filter", Input).value == "j"
        assert choices.highlighted == before, "`j` moved the list from inside the filter"


async def test_q_key_on_the_detail_returns_to_the_list() -> None:
    """`q` is Back on a pushed screen, as it is in less, man and every pager."""
    from remote_agents.adapters.tui.screens.sessions import SessionsPaneScreen

    app = SessionsPane(_context(_Listing(_three_records())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        assert isinstance(app.screen, SessionDetailScreen), "fixture: d did not open the detail"

        await pilot.press("q")
        await pilot.pause()

        assert isinstance(app.screen, SessionsPaneScreen), (
            f"`q` left us on {type(app.screen).__name__}"
        )
        assert len(app.screen_stack) == 1


async def test_q_key_at_the_root_does_what_f10_does() -> None:
    """At the resting position there is nothing to go back to, so `q` is quit.

    Driven both ways on one app: F10 with typed work at risk warns and stays (DEC-027 -- the
    key warns on itself), a second F10 leaves; and `q` at a root with nothing in flight leaves
    on the first press, because `q` and F10 share `action_quit`'s arming. `q` cannot itself
    reach the warning: typed work means an `Input` holds the keyboard, and there `q` is text.
    """
    from textual.widgets import Input

    from remote_agents.adapters.tui.screens.project import NameScreen

    app = RemoteAgentsTui(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await app.push_screen(NameScreen("infra"))
        await pilot.pause()
        app.screen.query_one("#filter", Input).focus()
        await pilot.press(*"nightly")
        await pilot.pause()

        await pilot.press("f10")
        await pilot.pause()
        assert not app._exit, "F10 left with typed work and no warning"
        assert any("again to leave" in text for text in announcements(app)), announcements(app)

        await pilot.press("f10")
        await pilot.pause()
        assert app._exit, "the second F10 did not leave"

    app = RemoteAgentsTui(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert len(app.screen_stack) == 1, "fixture: not at the root"

        await pilot.press("q")
        await pilot.pause()

        assert app._exit, "`q` at the root did not leave"


async def test_q_key_is_text_inside_the_projects_filter() -> None:
    from textual.widgets import Input

    app = ProjectsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()

        await pilot.press("q")
        await pilot.pause()

        assert app.screen.query_one("#filter", Input).value == "q"
        assert not app._exit, "`q` quit from inside the filter"


class _Conversations:
    """Enough of a conversation service for Resume to be offered, so the palette has four."""

    async def capabilities(self):
        from remote_agents.domain.conversations import ProfileResumeCapability

        return (ProfileResumeCapability(ProfileId("claude"), True, True),)

    async def catalogue(self, _query):
        from remote_agents.domain.conversations import ConversationCataloguePage

        return ConversationCataloguePage(
            conversations=(), page=1, page_count=1, unavailable_reason=None
        )


async def test_colon_opens_the_command_palette_listing_the_four_navigation_entries() -> None:
    """`:` is the palette, as in k9s and vim; what it lists is `NAVIGATION_COMMANDS`, all four."""
    from textual.command import CommandPalette

    from remote_agents.adapters.tui.screens.palette import NAVIGATION_COMMANDS, NavigationCommands

    context = replace(
        _context(_Listing(())),
        backend=replace(_context(_Listing(())).backend, conversations=_Conversations()),
    )
    app = RemoteAgentsTui(context)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        beneath = app.screen

        await pilot.press("colon")
        await pilot.pause()

        assert isinstance(app.screen, CommandPalette), f"`:` left us on {type(app.screen).__name__}"
        provider = NavigationCommands(beneath)
        listed = [str(hit.text) async for hit in provider.discover()]
        assert listed == [name for name, _help, _action in NAVIGATION_COMMANDS]
        assert len(listed) == 4

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, CommandPalette)


async def test_colon_is_text_inside_the_projects_filter() -> None:
    from textual.command import CommandPalette
    from textual.widgets import Input

    app = ProjectsPane(_context(_Listing(())))
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        await pilot.press("slash")
        await pilot.pause()

        await pilot.press("colon")
        await pilot.pause()

        assert app.screen.query_one("#filter", Input).value == ":"
        assert not isinstance(app.screen, CommandPalette)


def _f_key_actions() -> list[tuple[str, str, tuple[object, ...]]]:
    """`(key, action name, parameters)` per table row, parsed the way Textual parses the string."""
    parsed = []
    for entry in FUNCTION_KEYS:
        name, _open, rest = entry.action.partition("(")
        parameters: tuple[object, ...] = ()
        if rest:
            parameters = (rest.rstrip(")").strip("'\""),)
        parsed.append((entry.key, name, parameters))
    return parsed


def test_every_screen_leaves_the_f_key_row_to_the_app() -> None:
    """No screen binds an F-key of its own, so none can shadow the app's row.

    The hazard of a *missing* binding adds nothing a grep can find, so it is asserted from
    the other side: the app binds all eleven, and every registered screen binds none.
    """
    from remote_agents.adapters.tui.screens import ALL_SCREENS

    app_keys = set(RemoteAgentsTui._merged_bindings.key_to_bindings)
    assert {entry.key for entry in FUNCTION_KEYS} <= app_keys, sorted(app_keys)

    shadowing = {
        screen.__name__: sorted(
            key
            for key in (screen._merged_bindings.key_to_bindings if screen._merged_bindings else ())
            if key.startswith("f") and key[1:].isdigit()
        )
        for screen in ALL_SCREENS
    }
    assert not {name: keys for name, keys in shadowing.items() if keys}, shadowing


async def test_every_screen_answers_every_f_key_or_refuses_it_with_a_sentence() -> None:
    """Over every registered screen, each F-key is answered by `check_action` -- offered,
    greyed or hidden, never an exception -- and a session-shaped key it offers resolves to a
    session or to a refusal the owner is told (DEC-027: the key warns on itself).

    Arranged with the visibility suite's registry, which its own exhaustiveness check keeps
    equal to `ALL_SCREENS`.
    """
    from test_binding_visibility import _arrangements
    from test_binding_visibility import _context as _visibility_context
    from textual.screen import ModalScreen

    from remote_agents.adapters.tui.screens import ALL_SCREENS
    from remote_agents.adapters.tui.screens.base import ChoiceScreen

    dropped: dict[str, list[str]] = {}
    for screen_type in ALL_SCREENS:
        app = RemoteAgentsTui(_visibility_context())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            build = _arrangements()[screen_type]
            if build is not None:
                await app.push_screen(build())
                await pilot.pause()
            answers = {}
            for key, name, parameters in _f_key_actions():
                answer = app.check_action(name, parameters)
                assert answer in (True, None, False), f"{screen_type.__name__} {key}: {answer!r}"
                answers[key] = answer
                if answer is True and name == "session_key":
                    value, refusal = await app._resolve_session()
                    assert value is not None or refusal.strip(), (
                        f"{screen_type.__name__} offers {key} and would refuse it in silence"
                    )
            if isinstance(app.screen, ChoiceScreen) and not isinstance(app.screen, ModalScreen):
                # A position the owner can act on offers help and quit at the very least.
                if answers["f1"] is not True or answers["f10"] is not True:
                    dropped[screen_type.__name__] = [k for k, a in answers.items() if a is not True]
            if isinstance(app.screen, ModalScreen):
                await pilot.press("escape")
                await pilot.pause()

    assert not dropped, f"these positions drop F1 or F10: {dropped}"


# --- console facelift sub-plan 2 Task 1.3: the bar's words --------------------------------


def test_every_entry_carries_a_one_word_short_label() -> None:
    """The compact bar prints `1help 2setup …`, so a short with a space would split a cell."""
    for entry in FUNCTION_KEYS:
        assert entry.short, f"{entry.key} has no short label"
        assert " " not in entry.short, f"{entry.key}: {entry.short!r} is not one word"


def test_the_shorts_are_the_borrowed_sources_own_words() -> None:
    """DEC-095: `setup`, `view`, `kill` are htop's and mc's words, not ones invented here."""
    shorts = " ".join(entry.short for entry in FUNCTION_KEYS)

    assert shorts == "help setup panes waiting refresh fresh addproj stop kill close projects"


def test_f9_reads_force_stop_as_the_design_draws_it() -> None:
    """The full bar is `… 8 stop  9 force stop …`, from the table's own label."""
    labels = {entry.key: entry.label for entry in FUNCTION_KEYS}

    assert labels["f9"] == "force stop"


def test_f11_is_drawn_on_the_bar_and_bound_nowhere() -> None:
    """DEC-093: the bar may show F11 so nobody wonders where it went; nothing may bind it."""
    from remote_agents.adapters.tmux.codec import console_binding_args
    from remote_agents.adapters.tui.keys import BAR_KEYS, TERMINAL_KEY
    from remote_agents.application.console import CONSOLE_BINDINGS
    from remote_agents.ports.console import ConsoleBindingAction

    assert TERMINAL_KEY.key == "f11"
    assert TERMINAL_KEY.label == "terminal"
    assert TERMINAL_KEY in BAR_KEYS
    assert "f11" not in {binding.key for binding in function_key_bindings()}
    assert "f11" not in {binding.key for binding in RemoteAgentsTui.BINDINGS}
    assert "F11" not in {binding.key for binding in CONSOLE_BINDINGS}
    try:
        console_binding_args("F11", ConsoleBindingAction.FORWARD_FUNCTION_KEY, reserved_keys={})
    except ValueError:
        pass
    else:  # pragma: no cover - the refusal is the assertion
        raise AssertionError("console_binding_args agreed to bind F11")


async def test_settings_from_a_right_hand_console_pane_opens_in_the_projects_pane() -> None:
    """On a console, Settings belongs to the left pane only (the owner's ask, 2026-10-01).

    F2 itself never reaches a right-hand pane there -- the root binding sends it left -- so
    this is `,` and the palette: they ask the console to open it on the left instead.
    """
    from remote_agents.adapters.tui.panes import LimitsPane
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    for surface in (SessionsPane, LimitsPane, FeedPane, ProjectsPane):
        asked: list[str] = []

        async def show_settings(asked=asked) -> None:
            asked.append("settings")

        app = surface(replace(_context(_Listing(())), console_show_settings=show_settings))
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await app.run_action("settings")
            await pilot.pause()

            here = isinstance(app.screen, SettingsScreen)
            if surface is ProjectsPane:
                assert here and not asked, "the projects pane must open Settings itself"
            else:
                assert not here, f"Settings opened in {surface.__name__}"
                assert asked == ["settings"], f"{surface.__name__} never asked the console"


@pytest.mark.parametrize(
    "failure",
    ["source-busy", "working-folder", "display", "focus", "unready", "changed", "close", None],
)
async def test_fresh_verifies_both_sessions_before_ending_the_named_source(failure, monkeypatch):
    source, successor = _record(), _record(ordinal=2)
    # As the lifecycle hands it over: under the project's opaque id, not its name.
    successor = replace(
        successor,
        display=SessionDisplayIdentity(str(successor.project_id), "claude", "regular", 2),
    )
    from remote_agents.ports.session_store import FreshOrigin

    folder = Path("/fixture/planning")
    origin = FreshOrigin(source.session_id, folder, None)

    class Lifecycle(_Listing):
        pass

    listing = Lifecycle((source, successor))
    listing.fresh_successor = AsyncMock(return_value=successor)
    listing.fresh_folder = AsyncMock(
        return_value=folder if failure != "working-folder" else Path("/elsewhere")
    )
    listing.close_fresh_predecessor = AsyncMock(
        side_effect=ValueError("close failed") if failure == "close" else None
    )
    displayed = AsyncMock(
        side_effect=[
            source.session_id,
            source.session_id if failure == "changed" else successor.session_id,
        ]
    )
    opener = AsyncMock(return_value="cannot open" if failure == "display" else None)
    focus = AsyncMock(return_value=failure != "focus")
    idle = AsyncMock(side_effect=[failure != "source-busy", failure != "unready"])
    if failure == "unready":
        clock = iter([0.0, 61.0])
        monkeypatch.setattr("remote_agents.adapters.tui.app.monotonic", lambda: next(clock))
    flash = AsyncMock()
    app = ProjectsPane(
        replace(
            _context(listing),
            console_displayed_session=displayed,
            open_in_console=opener,
            console_focus_session=focus,
            pane_idle=idle,
            console_flash=flash,
        )
    )
    async with app.run_test():
        await app.replace_with_fresh(source, origin)
        if failure in ("close", None):
            listing.close_fresh_predecessor.assert_awaited_once_with(source, successor, folder)
        else:
            listing.close_fresh_predecessor.assert_not_awaited()
        if failure == "source-busy":
            listing.fresh_successor.assert_not_awaited()
        else:
            listing.fresh_successor.assert_awaited_once_with(
                source.session_id, folder, confirmed=origin
            )
        if failure:
            message = flash.await_args.args[0]
            assert source.display.rendered in message
            if failure != "source-busy":
                assert _record(ordinal=2).display.rendered in message
                assert str(successor.project_id) not in message


@pytest.mark.parametrize("surface", [ProjectsPane, SessionsPane, FeedPane])
async def test_f8_uses_the_displayed_session_over_a_different_visible_row(surface):
    displayed, highlighted = _record(), _record(ordinal=2)
    listing = _Listing(
        (displayed, highlighted), observation=a_stop_that_did_not_take("still alive")
    )
    selected = AsyncMock(return_value=highlighted.session_id)
    flash = AsyncMock()
    app = surface(
        replace(
            _on_a_console(listing, SelectionConsole(selected=highlighted.session_id)),
            console_displayed_session=AsyncMock(return_value=displayed.session_id),
            console_visible_selection=selected,
            console_flash=flash,
        )
    )
    async with app.run_test() as pilot:
        await pilot.press("f8")
        await pilot.pause()
        assert [command.session_id for command in listing.issued] == [displayed.session_id]
        selected.assert_not_awaited()
        assert any(displayed.display.rendered in call.args[0] for call in flash.await_args_list)
