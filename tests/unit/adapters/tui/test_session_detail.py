"""Selecting a session opens a detail view that explains what it is."""

from __future__ import annotations

import ast
import asyncio
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from backends import SessionUseCaseDouble, backend_for
from textual.widgets import OptionList
from tui_feedback import announcements, breadcrumb
from tui_feedback import status as _status
from tui_positions import position, until_asked

import remote_agents
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.keys import name_refresh_key
from remote_agents.adapters.tui.screens import sessions as sessions_screens
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_actions import explain_state
from remote_agents.application.session_views import with_project_names
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.ports.agent_control import PendingPermission
from remote_agents.ports.agent_usage import AgentUsage, SessionSpend

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _record(
    state: SessionState = SessionState.RUNNING,
    *,
    slug: str = "opaque-existing",
    custom_label: str | None = None,
) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity(slug, "claude", "regular", 1, custom_label),
        state,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Listing(SessionUseCaseDouble):
    records: tuple[SessionRecord, ...] = ()
    #: How many times the store has been read. A command that is refused before it starts
    #: never reaches `current_record`, so this is how a test tells "refused" from "issued
    #: and failed" without reaching into the surface's internals.
    reads: int = 0
    #: What the session is blocked on, as its agent says it now.
    pending: PendingPermission | None = None
    #: Held open by a test that lets something happen while the page reads.
    gate: asyncio.Event | None = None
    attach: str | None = None

    async def pending_permission(self, _session_id):
        pending = self.pending
        if self.gate is not None:
            await self.gate.wait()
        return pending

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        return self.records

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        self.reads += 1
        return self.records

    async def copy_attach(self, _session_id) -> str | None:
        return self.attach


def _context(launcher: _Listing) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=launcher,  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_EXISTING,),
            catalogue=(_EXISTING,),
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


# ENDED is deliberately unreachable in detail: it is filtered from the listing, so there is
# no row to select. Its explanation is still pinned, by tests/unit/application/
# test_state_explanations.py, which enumerates all 7 members.
_REACHABLE = [state for state in SessionState if state is not SessionState.ENDED]


@pytest.mark.parametrize("state", _REACHABLE)
async def test_detail_explains_every_reachable_lifecycle_state(state: SessionState) -> None:
    """Enumerated over the enum, so an unclassified state fails here rather than shipping."""
    record = _record(state)
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        status = _status(app)

    assert explain_state(state, None) in status


async def test_every_state_is_either_reachable_in_detail_or_deliberately_filtered() -> None:
    """Guards the exclusion above from silently growing to hide an unhandled state."""
    assert set(_REACHABLE) | {SessionState.ENDED} == set(SessionState)


async def test_an_ended_session_has_no_detail_to_open() -> None:
    """Filtered from the list, so selecting it can only mean it ended a moment ago."""
    record = _record(SessionState.ENDED)
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        status = _status(app)

    assert "no longer available" in status.casefold()


async def test_detail_names_the_session_and_its_state() -> None:
    """Both halves are still said; the status split decided *where*.

    The session's name is the header's breadcrumb — it is true of the whole position — and
    the state is the status line, which is what changes underneath it. Asserting both here
    rather than dropping one is the point: a split that quietly stopped naming the session
    would pass a test that had been narrowed to the state.
    """
    record = _record(SessionState.PRESERVED)
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        status = _status(app)
        trail = breadcrumb(app)

    (named,) = with_project_names((record,), (_EXISTING,))
    assert named.display.rendered in trail
    assert record.display.project_slug not in trail
    assert "preserved" in status


async def test_escape_returns_from_detail_to_the_list() -> None:
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.action_sessions()
        await pilot.pause()
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL"
        await app.action_back()
        await pilot.pause()
        step = position(app)

    assert step == "SESSIONS"


async def test_a_session_that_vanished_between_list_and_detail_does_not_raise() -> None:
    """The store is shared; a session can be stopped elsewhere while this list is open."""
    listed = _record()
    launcher = _Listing((listed,))
    app = RemoteAgentsTui(_context(launcher))

    async with app.run_test() as pilot:
        await app.action_sessions()
        await pilot.pause()
        launcher.records = ()
        await app.show_detail(str(listed.session_id))
        await pilot.pause()
        status = _status(app)

    assert "no longer available" in status.casefold()


async def test_selecting_a_row_opens_its_detail() -> None:
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.action_sessions()
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        step = position(app)
        trail = breadcrumb(app)

    assert step == "SESSION_DETAIL"
    (named,) = with_project_names((record,), (_EXISTING,))
    assert named.display.rendered in trail
    assert record.display.project_slug not in trail


# The project the breadcrumb names -------------------------------------------------------------


async def test_the_breadcrumb_names_the_project_rather_than_the_catalogue_id() -> None:
    """The detail is reached from a row that now reads the project's name, so a detail still
    showing the hex prefix would rename the session on the way in -- the owner would arrive
    somewhere that looks like a different session from the one they chose."""
    record = _record(slug="opaque-existing")
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        trail = breadcrumb(app)

    assert "existing" in trail
    assert "opaque-existing" not in trail


async def test_a_renamed_session_keeps_its_label_after_the_named_project() -> None:
    """`SessionDisplayIdentity.rendered` puts the custom label last, after the generated
    part. Naming the project rewrites one field *inside* the generated part, so the label
    must survive it -- a rename the owner performed is the one part of this string they
    chose, and losing it to a cosmetic fix would be the worse trade."""
    record = _record(slug="opaque-existing", custom_label="nightly sweep")
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        trail = breadcrumb(app)

    assert "existing" in trail
    assert "opaque-existing" not in trail
    assert trail.index("nightly sweep") > trail.index("existing")


# An opening action, performed through the chain the detail already has ------------------------


async def test_a_detail_opened_with_force_shows_the_same_confirmation_as_the_row() -> None:
    """The opening-action mechanism's contract, asserted on its most destructive case.

    **This used to be reached by the sessions pane's `f` key and no longer is**, and the
    distinction is worth keeping straight. The mechanism is unchanged and still carries `a`,
    `i`, `r` and Remote Control; what moved is the three keys that end a session, which now
    act on the list they were pressed on rather than pushing a detail nobody asked for (ask 6,
    and `test_tui_force_stop.py` owns what `f` does instead). No caller passes a stop action
    here any more — `test_no_stop_key_opens_a_detail` is what keeps it that way.

    So this asserts the API's contract rather than a keypress's behaviour: an opening `force`
    reaches the detail's own `confirm_force`, with `holding_the_guard()` held across the store
    re-read *and* the whole modal, the policy re-checked before asking, and a refresh on abort.
    That chain is still the detail's, and a second copy of it would be the highest-risk thing
    this plan could do — which is exactly why `SessionsScreen.confirm_force` was measured
    against it line by line rather than written fresh.
    """
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id), opening_action="force")
        await until_asked(app)
        await pilot.pause()
        assert position(app) == "FORCE_MODAL", (
            "an opening force did not reach the confirmation the row reaches"
        )
        # The modal's resting cursor is the abort (DEC-007's first mitigation), and it is
        # asserted here rather than assumed because this is a *new* way to arrive at it.
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.highlighted == 0
        resting = str(choices.get_option_at_index(0).id)
        assert "cancel" in resting, resting
        # Answered before leaving, and this is a hazard worth naming for anyone adding a
        # case here: while a modal is open, `ask_to_confirm`'s worker is awaiting, so *any*
        # early exit from this block -- a failed assertion included -- hangs `run_test`
        # teardown instead of reporting. A wrong assertion here therefore looks exactly like
        # a deadlock in the production code, which cost real time to tell apart.
        await pilot.press("escape")
        await pilot.pause()


async def test_aborting_an_opened_confirmation_leaves_a_refreshed_detail() -> None:
    """Not the list. The owner asked to look at this session; declining the question they were
    asked about it must not also take away the thing they were looking at."""
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id), opening_action="force")
        await until_asked(app)
        await pilot.pause()
        assert position(app) == "FORCE_MODAL"

        await pilot.press("escape")
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL", "the abort left the detail"


async def test_an_opening_action_the_policy_refuses_says_so_and_acts_on_nothing() -> None:
    """STARTING offers no stop at all -- the pane may not exist yet and the domain has no
    transition from it. The refusal is the *policy's* sentence, produced by the same re-check
    `confirm_force` runs for a pressed row, not a second opinion held by the caller."""
    record = _record(SessionState.STARTING)
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id), opening_action="force")
        await pilot.pause()
        said = " ".join(announcements(app))
        assert position(app) == "SESSION_DETAIL", "a refused action still moved the owner"
        assert "Force stop" in said and "no longer available" in said, said


async def test_the_opening_action_does_not_fire_again_on_a_back_path() -> None:
    """`populate` runs once per mount and `on_reveal` runs on every return, so an action
    consumed by the wrong one would re-ask a destructive question every time the owner came
    back from Inspect or from an abort. Cleared before it is dispatched, so even a raising
    branch cannot leave it armed."""
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id), opening_action="force")
        await until_asked(app)
        await pilot.pause()
        assert position(app) == "FORCE_MODAL"
        await pilot.press("escape")
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL"

        # Returning to the screen must not re-arm the question.
        await app.screen.on_reveal()
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL", "coming back re-asked the confirmation"


async def test_a_detail_opened_with_no_action_behaves_exactly_as_before() -> None:
    """The argument is optional and its absence is the existing path, unchanged."""
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL"
        choices = app.screen.query_one("#choices", OptionList)
        keys = [choices.get_option_at_index(i).id for i in range(choices.option_count)]
        assert "force" in keys, "the detail lost its own rows"


async def test_a_key_on_a_detail_already_showing_still_performs_its_action() -> None:
    """The redraw branch of `show_detail`, which does not re-mount and so never reaches
    `populate`. Every other case here exercises the push path; this is why the redraw branch
    posts its own `OpeningAction` rather than relying on the constructor argument.

    Driven with `attach` rather than `force`, and the reason is the mechanism working as
    designed. A confirmation is asked from a screen handler *precisely so the handler holds
    the screen's message pump while suspended* -- DEC-025's whole protection, and why
    `OpeningAction` is a posted message rather than a `call_after_refresh`. In a test the
    consequence is that `pilot.pause()` cannot return while such a handler is suspended,
    because it is waiting on a pump that is deliberately blocked. The modal path is covered on
    the push path above, where the mount ordering lets the pilot through. What needs proving
    here is that the redraw branch dispatches at all, and a non-suspending action proves that
    without deadlocking the harness.
    """
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        detail = app.screen
        assert position(app) == "SESSION_DETAIL"
        before = listing.reads

        await app.show_detail(str(record.session_id), opening_action="attach")
        await pilot.pause()

        # `show_attach` re-reads the record through `current_record`, so the read count moving
        # is the evidence the action ran -- and it is the same evidence the busy-refusal test
        # uses for the opposite conclusion, which keeps the two readings comparable.
        assert listing.reads > before, "the redraw path never performed the action"
        assert app.screen is detail, "the redraw path pushed a second detail screen"
        assert position(app) == "SESSION_DETAIL"


async def test_an_opening_action_is_refused_while_a_command_is_in_flight() -> None:
    """The guard a pressed row already had, on the path that does not go through a row.

    `ChoiceScreen.on_option_list_option_selected` is the one place that drops a selection
    while the surface is busy -- and `RemoteAgentsTui.set_remote_control`'s own docstring
    names the consequence in advance: it has no busy check of its own precisely *because* the
    handler refuses first, and "a second caller reaching this directly would not be refused
    here, which is the thing to check before adding one."

    An opening action is exactly such a second caller. Without this, a key pressed while a
    stop was still in flight could start a second mutating command against the same session,
    and whichever finished first would clear `busy` while the other was still running.
    """
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        assert position(app) == "SESSION_DETAIL"

        app._busy = True
        try:
            await app.show_detail(str(record.session_id), opening_action="force")
            await pilot.pause()
            assert position(app) == "SESSION_DETAIL", (
                "an opening action opened a confirmation while a command was in flight"
            )
        finally:
            app._busy = False


async def test_set_remote_control_refuses_a_second_concurrent_command_itself() -> None:
    """The asymmetry `set_remote_control`'s docstring described, closed rather than described.

    It had no busy check because `on_option_list_option_selected` refused first -- true while
    that handler was the only route. Stage 4 adds a second, and the fix for *that* was to
    repeat the check in `dispatch_opening`. This makes it structural instead: `stop` already
    opens with the same guard, `set_remote_control` is called outside the confirmation's own
    `holding_the_guard()` exactly as `stop` is, and a rule enforced where the command is
    issued cannot be forgotten by a third caller the way a rule enforced at each entry can.

    Asserted on whether the store is read at all: a refused command never reaches
    `current_record`, so the listing's read count is the signal that nothing was issued. An
    earlier version of this test spied on a `backend.remote_control` attribute that is not on
    the path at all, and passed for that reason rather than for the right one.
    """
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))

    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        before = listing.reads

        app._busy = True
        try:
            await app.set_remote_control(
                str(record.session_id), RemoteControlState.ACTIVE, app.screen
            )
        finally:
            app._busy = False

        assert listing.reads == before, (
            "a Remote Control change read the store while another command was in flight"
        )


@pytest.mark.parametrize("action", ["graceful", "cleanup", "force"])
async def test_no_stop_key_opens_a_detail(action: str) -> None:
    """The regression guard for ask 6, stated as a property of all three keys at once.

    Each of `s`, `c` and `f` used to push a detail the owner had not asked for and perform the
    action there — and because a graceful stop that works *ends* the session, the detail's own
    re-read then rendered "That session is no longer available." above a lone `Back` row. That
    screen and that row are what the owner reported.

    Asserted as a class rather than one key at a time, and as *what the surface must not
    become* rather than as what each key now does: the per-key behaviour lives in
    `test_tui_stop.py` and `test_tui_force_stop.py`, while what belongs here is the claim this
    file is about — what `d` reaches, and what nothing else may reach. A fourth stop action
    added to the policy later gets this coverage by being added to the parametrization, which
    is one line, rather than by somebody remembering the whole argument.

    `force` opens a modal rather than acting outright (DEC-018 confirms only force), so the
    assertion is that the surface is not on a *detail* — not that it did not move at all.
    """
    from remote_agents.adapters.tui.screens import SessionDetailScreen, SessionsScreen

    record = _record(SessionState.RUNNING if action != "cleanup" else SessionState.PRESERVED)
    app = RemoteAgentsTui(_context(_Listing((record,))))

    async with app.run_test(size=(120, 30)) as pilot:
        await app.show_sessions()
        await pilot.pause()
        app.screen.query_one("#choices", OptionList).highlighted = 0
        await pilot.pause()
        assert isinstance(app.screen, SessionsScreen), "the walk did not reach the sessions list"

        asking = asyncio.create_task(app.screen.action_row_action(action))
        await pilot.pause()
        # **The whole stack, not the top of it**, and the difference is what makes this test
        # able to fail for `force`. Under the defect, force pushed a detail and the detail
        # immediately pushed its confirmation on top — so the *top* screen was the modal and a
        # check against it reported "no detail" while a detail was sitting right under it.
        # Measured: with the routing reverted, a top-of-stack check caught `graceful` and
        # `cleanup` and let `force` pass.
        opened_a_detail = any(
            isinstance(screen, SessionDetailScreen) for screen in app.screen_stack
        )
        # Force suspends its handler on the modal; the other two have already returned. Escape
        # is harmless either way and is what lets the suspended one finish.
        await pilot.press("escape")
        await asyncio.wait_for(asking, timeout=5)

    assert not opened_a_detail, (
        f"the {action!r} key pushed a session detail the owner did not ask for"
    )


async def test_the_cursor_does_not_rest_on_what_the_session_used() -> None:
    """It is a fact row: a first Enter still copies the attach command."""
    record = _record()

    async def usage(_session_id: SessionId) -> AgentUsage:
        return AgentUsage(spend=SessionSpend(412_000, 38_000, 1.84, cost_estimated=True))

    context = _context(_Listing((record,)))
    app = RemoteAgentsTui(replace(context, backend=replace(context.backend, usage=usage)))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        rows = [str(option.prompt) for option in choices.options]

        assert "Used: 412k in, 38k out · ~$1.84" in rows
        assert rows[choices.highlighted] == "Copy attach"


def _asks(request_id: str = "per_1", command: str = "git push origin main") -> PendingPermission:
    return PendingPermission(request_id, "bash", (command,), ())


def _choices(app: RemoteAgentsTui) -> OptionList:
    return app.screen.query_one("#choices", OptionList)


def _held(app: RemoteAgentsTui) -> str | None:
    choices = _choices(app)
    return None if choices.highlighted is None else choices.options[choices.highlighted].id


def _prompts(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in _choices(app).options]


async def test_an_open_page_draws_a_question_that_arrives(monkeypatch) -> None:
    """By the page's own timer: nothing is pressed after the question came."""
    monkeypatch.setattr(sessions_screens, "_SESSIONS_AUTO_REFRESH", 0.1)
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        assert _held(app) == "attach"
        listing.pending = _asks()
        for _ in range(40):
            await pilot.pause(0.05)
            if any("git push origin main" in row for row in _prompts(app)):
                break
        assert "Permission request: $ git push origin main" in _prompts(app)
        assert "Allow once" in _prompts(app)
        assert _held(app) == "attach", "a refresh never moves the cursor"


async def test_a_refresh_waits_while_the_cursor_moves_and_reads_once_it_rests() -> None:
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        listing.pending = _asks()
        await pilot.press("down")
        held = _held(app)
        await app.screen._auto_reload()
        assert "Allow once" not in _prompts(app)
        await app.screen._auto_reload()
        assert "Allow once" in _prompts(app)
        assert _held(app) == held


async def test_a_press_made_while_the_page_reads_is_not_drawn_over() -> None:
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        listing.pending, listing.gate = _asks(), asyncio.Event()
        reading = asyncio.ensure_future(app.screen._auto_reload())
        await pilot.press("down")
        held = _held(app)
        listing.gate.set()
        await asyncio.wait_for(reading, timeout=5)
        assert "Allow once" not in _prompts(app) and _held(app) == held


async def test_a_request_that_replaces_another_takes_the_cursor_off_its_answers() -> None:
    """Allow is the same words for both requests: the cursor left on it would approve the one
    nobody read."""
    record = _record()
    listing = _Listing((record,), pending=_asks())
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = _choices(app)
        choices.highlighted = choices.get_option_index("ask.once")
        await app.screen._auto_reload()
        assert _held(app) == "ask.once", "the same request keeps the cursor"
        listing.pending = _asks("per_2", "rm -rf build")
        await app.screen._auto_reload()
        assert "Permission request: $ rm -rf build" in _prompts(app)
        assert _held(app) is None


async def test_a_request_that_replaces_another_takes_the_cursor_off_its_words() -> None:
    """Down and Enter, aimed from the first request at its Allow, would approve the second."""
    record = _record()
    listing = _Listing((record,), pending=_asks())
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        request = _held(app)
        await app.screen._auto_reload()
        assert request is not None and _held(app) == request, "the same request keeps the cursor"
        listing.pending = _asks("per_2", "rm -rf build")
        await app.screen._auto_reload()
        assert "Permission request: $ rm -rf build" in _prompts(app)
        assert _held(app) is None


async def test_a_key_is_answered_while_the_pages_own_timer_reads(monkeypatch) -> None:
    monkeypatch.setattr(sessions_screens, "_SESSIONS_AUTO_REFRESH", 0.05)
    record = _record()
    listing = _Listing((record,))
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        listing.gate = asyncio.Event()
        try:
            for _ in range(40):
                await asyncio.sleep(0.05)
                if app.screen._reading:
                    break
            assert app.screen._reading, "the timer never read"
            chosen: list[str] = []

            async def choose(key: str) -> None:
                chosen.append(key)

            monkeypatch.setattr(app.screen, "choose", choose)
            app.screen.query_one("#choices", OptionList).action_select()
            await asyncio.sleep(0.2)
            assert chosen == ["attach"]
        finally:
            listing.gate.set()


async def test_a_refresh_keeps_the_attach_command_in_the_status_line() -> None:
    record = _record()
    listing = _Listing((record,), attach="tmux attach -t =ra")
    app = RemoteAgentsTui(_context(listing))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        await app.screen.choose("attach")
        await pilot.pause()
        said = _status(app)
        assert "tmux attach" in said
        listing.pending = _asks()
        await app.screen._auto_reload()
        assert "Allow once" in _prompts(app)
        assert _status(app) == said


async def test_a_sentence_that_says_to_refresh_names_the_key() -> None:
    record = _record()
    app = RemoteAgentsTui(_context(_Listing((record,))))
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        app.screen.announce("It changed. Refresh the session to see it.")
        app.screen.set_status("It changed. Refresh and try again.")
        await pilot.pause()
        assert "It changed. Press F5 to refresh the session to see it." in announcements(app)
        assert _status(app) == "It changed. Press F5 to refresh, and try again."


def test_every_sentence_the_console_can_show_names_the_key() -> None:
    """Found in the source, so a new sentence that says to refresh is checked too."""
    package = Path(remote_agents.__file__).parent
    said = [
        node.value
        for folder in ("application", "adapters/tui")
        for path in (package / folder).rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.search(r"(^|[.;:,] )Refresh (the|and) ", node.value)
        and "\n" not in node.value
    ]
    shown = [sentence for sentence in said if not sentence.startswith("Press ")]
    assert len(shown) >= 6, shown
    assert [sentence for sentence in shown if "F5" not in name_refresh_key(sentence)] == []
