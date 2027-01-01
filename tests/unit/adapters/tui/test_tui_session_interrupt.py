"""The console's Interrupt row: offered only for a verified running turn, one call, no stop.

Interrupt keeps the session, the pane and an unsent draft, so it is the narrower act and sits
before the stops. These cases pin where it appears, that pressing it asks the provider once,
and that the outcome it announces is the provider's own rather than an inference.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from dataclasses import dataclass, field
from datetime import UTC, datetime

from backends import SessionUseCaseDouble, backend_for
from textual.widgets import OptionList
from tui_feedback import announcements
from tui_positions import position

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.sessions import SessionDetailScreen
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_actions import InterruptOutcome, interrupt_sentence
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")

#: What the running turn's marker says. The identity every interrupt is bound to.
TURN_STARTED = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("opencode"),
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        state,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Sessions(SessionUseCaseDouble):
    record: SessionRecord = field(default_factory=_record)
    working_value: bool | None = True
    outcome: InterruptOutcome = InterruptOutcome.INTERRUPTED
    interrupts: list[SessionId] = field(default_factory=list)
    bound_to: list[object | None] = field(default_factory=list)
    attached: int = 0
    family_work: bool | None = None
    family_count: int | None = 3
    family_interrupts: list[SessionId] = field(default_factory=list)
    family_expected: list[object | None] = field(default_factory=list)

    async def at_work(self, _session_id):
        if self.family_work is True:
            return True
        return self.family_work

    async def family_at_work(self, _session_id):
        if self.family_work is True:
            return ("ses_family",)
        return () if self.family_work is False else None

    async def interrupt_all(self, session_id, *, expected=None):
        self.family_interrupts.append(session_id)
        self.family_expected.append(expected)
        return self.family_count

    async def refresh_readiness(self):
        return (self.record,)

    async def list_sessions(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        self.attached += 1
        return None

    async def working(self, _session_id):
        return self.working_value

    async def running_turn(self, _session_id):
        return TURN_STARTED if self.working_value is True else None

    async def interrupt(self, session_id, *, expected_started_at=None):
        self.interrupts.append(session_id)
        self.bound_to.append(expected_started_at)
        return self.outcome


def _app(sessions: _Sessions) -> RemoteAgentsTui:
    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=lambda: (_EXISTING,),
                catalogue=(_EXISTING,),
            ),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


async def _detail(app: RemoteAgentsTui, pilot) -> None:
    await app.show_detail(str(app.services.backend.sessions.record.session_id))
    await pilot.pause()


async def test_a_verified_running_turn_lists_interrupt_before_the_stops() -> None:
    app = _app(_Sessions())
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert "Interrupt" in rows
    assert rows.index("Interrupt") < rows.index("Stop and close")


async def test_an_idle_unknown_or_stopped_session_lists_no_interrupt() -> None:
    for sessions in (
        _Sessions(working_value=False),
        _Sessions(working_value=None),
        _Sessions(record=_record(SessionState.PRESERVED)),
    ):
        app = _app(sessions)
        async with app.run_test() as pilot:
            await _detail(app, pilot)
            rows = _rows(app)
        assert "Interrupt" not in rows, sessions
        assert sessions.interrupts == []


async def test_pressing_interrupt_asks_once_and_announces_the_shared_sentence() -> None:
    sessions = _Sessions()
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("interrupt")
        await pilot.pause()
        said = announcements(app)
        step = position(app)
        rows = _rows(app)
        state = sessions.record.state

    assert sessions.interrupts == [sessions.record.session_id]
    assert sessions.bound_to == [TURN_STARTED], "the press carries the turn it showed"
    assert interrupt_sentence(InterruptOutcome.INTERRUPTED) in said
    assert step == "SESSION_DETAIL", "an interrupt leaves the owner where they were"
    assert state is SessionState.RUNNING
    # The provider still reports the turn running (this double does not model the ending), so
    # the row is still offered; what matters is that the session itself was never stopped.
    assert "Stop and close" in rows


async def test_an_unconfirmed_interrupt_says_so_and_stops_nothing() -> None:
    sessions = _Sessions(outcome=InterruptOutcome.UNAVAILABLE)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("interrupt")
        await pilot.pause()
        warned = announcements(app, severity="warning")

    assert interrupt_sentence(InterruptOutcome.UNAVAILABLE) in warned
    assert sessions.interrupts, "the provider was asked"
    assert sessions.record.state is SessionState.RUNNING


async def test_interrupt_adds_no_global_key() -> None:
    bindings = [
        binding if isinstance(binding, tuple) else (binding.key, binding.action)
        for binding in RemoteAgentsTui.BINDINGS
    ]
    assert not any("interrupt" in str(action).casefold() for _key, action, *_ in bindings)


async def test_a_second_press_of_interrupt_presses_no_other_row() -> None:
    """The first press redraws the rows. The cursor used to rest on `Copy attach` then, so the
    second of two quick presses overwrote the owner's clipboard."""
    sessions = _Sessions()
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        choices.highlighted = _rows(app).index("Interrupt")
        await pilot.press("enter")
        await pilot.pause()
        said = announcements(app)
        await pilot.press("enter")
        await pilot.pause()

        assert choices.highlighted is None
        assert announcements(app) == said
        assert sessions.attached == 0
        await pilot.press("down")
        assert choices.highlighted is not None, "an arrow brings the cursor back"

    assert len(sessions.interrupts) == 1


def test_every_press_that_redraws_the_detail_leaves_the_cursor_on_no_row() -> None:
    """The same for every action on this screen: only opening it and coming back to it rest the
    cursor on a row. A refresh is no press: it keeps the cursor where it was."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(SessionDetailScreen)))
    redraws = {
        method.name: [keyword.arg for keyword in call.keywords]
        for method in ast.walk(tree)
        if isinstance(method, ast.AsyncFunctionDef)
        for call in ast.walk(method)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "render_detail"
    }

    assert {
        name for name, given in redraws.items() if not {"resting", "keep_cursor"} & set(given)
    } == {
        "populate",
        "on_reveal",
    }
    assert len(redraws) >= 7


# --- Interrupt all -------------------------------------------------------------------------


def _family_sessions(
    *,
    working: bool | None = True,
    family: bool | None = True,
    count: int | None = 3,
    record: SessionRecord | None = None,
) -> _Sessions:
    return _Sessions(
        record=record or _record(),
        working_value=working,
        family_work=family,
        family_count=count,
    )


async def test_interrupt_all_is_listed_while_the_family_works_even_if_the_turn_ended() -> None:
    from remote_agents.application.session_actions import (
        INTERRUPT_ALL,
        INTERRUPT_ALL_LABEL,
        interrupt_all_sentence,
    )

    sessions = _family_sessions(working=False, family=True)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)
        assert INTERRUPT_ALL_LABEL in rows
        assert "Interrupt" not in rows
        await app.screen.choose(INTERRUPT_ALL)
        await pilot.pause()
        said = announcements(app)
        step = position(app)
        state = sessions.record.state

    assert sessions.family_interrupts == [sessions.record.session_id]
    assert sessions.family_expected == [("ses_family",)]
    assert interrupt_all_sentence(3) in said
    assert "3" in " ".join(said)
    assert step == "SESSION_DETAIL"
    assert state is SessionState.RUNNING


async def test_interrupt_all_is_not_listed_without_family_work_or_a_running_record() -> None:
    from remote_agents.application.session_actions import INTERRUPT_ALL_LABEL

    for sessions in (
        _family_sessions(family=False),
        _family_sessions(family=None),
        _family_sessions(family=True, record=_record(SessionState.PRESERVED)),
    ):
        app = _app(sessions)
        async with app.run_test() as pilot:
            await _detail(app, pilot)
            rows = _rows(app)
        assert INTERRUPT_ALL_LABEL not in rows
        assert sessions.family_interrupts == []


async def test_interrupt_all_when_nothing_is_running_says_so() -> None:
    from remote_agents.application.session_actions import INTERRUPT_ALL, INTERRUPT_ALL_LABEL

    sessions = _family_sessions(family=True, count=0)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        assert INTERRUPT_ALL_LABEL in _rows(app)
        await app.screen.choose(INTERRUPT_ALL)
        await pilot.pause()
        said = " ".join(announcements(app))

    assert "Nothing was running" in said
