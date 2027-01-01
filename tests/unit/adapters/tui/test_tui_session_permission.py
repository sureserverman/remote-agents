"""The console's answer to a pending OpenCode permission request (WF-OC-001).

The bot shows the same request with Allow once / Always allow / Deny, and the console's rows
are the same decision through the same use case (DEC-043): the whole command, the persistent
grant only when it can be shown, an answer bound to the request that was drawn, and nothing
sent when the request changed in between.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from backends import SessionUseCaseDouble, backend_for
from textual.widgets import OptionList
from tui_feedback import announcements

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_CHANGED = (
    "The request changed since this was shown. Nothing was sent. Press F5 to refresh the session."
)


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("opencode"),
        SessionDisplayIdentity("existing", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _request(command: str = "git push [origin] main", save: tuple[str, ...] = ("git push *",)):
    return PendingPermission("per_tui", "bash", (command,), save)


@dataclass(slots=True)
class _Sessions(SessionUseCaseDouble):
    record: SessionRecord = field(default_factory=_record)
    pending: PendingPermission | None = None
    confirmed: bool = True
    answers: list[tuple[str, PermissionAnswer, PendingPermission | None]] = field(
        default_factory=list
    )

    async def refresh_readiness(self) -> tuple[SessionRecord, ...]:
        return (self.record,)

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return (self.record,)

    async def copy_attach(self, _session_id) -> str | None:
        return None

    async def pending_permission(self, _session_id):
        return self.pending

    async def answer_permission(self, _session_id, request_id, answer, *, expected=None):
        self.answers.append((request_id, answer, expected))
        if self.confirmed:
            self.pending = None
        return self.confirmed


def _app(sessions: _Sessions) -> RemoteAgentsTui:
    backend = backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        refresh_catalogue=lambda: (_EXISTING,),
        catalogue=(_EXISTING,),
    )
    return RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


def _keys(app: RemoteAgentsTui) -> list[str | None]:
    return [option.id for option in app.screen.query_one("#choices", OptionList).options]


def _status(app: RemoteAgentsTui) -> str:
    """What the surface said about the press: its toasts, where an action's outcome goes."""
    return " ".join(announcements(app))


async def _detail(app: RemoteAgentsTui, pilot) -> None:
    await app.show_detail(str(app.services.backend.sessions.record.session_id))
    await pilot.pause()


async def test_a_pending_request_shows_the_whole_command_and_three_answers() -> None:
    sessions = _Sessions(pending=_request())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows, keys = _rows(app), _keys(app)

    assert "Permission request: $ git push [origin] main" in rows, "shown whole, not as markup"
    assert "Always allow would permit: git push *" in rows
    for label in ("Allow once", "Always allow", "Deny"):
        assert label in rows
    fact = keys[rows.index("Permission request: $ git push [origin] main")]
    assert fact not in {"ask.once", "ask.always", "ask.reject"}, "the request is a fact row"
    assert sessions.answers == [], "drawing the detail sends nothing"


async def test_allow_once_answers_the_request_that_was_drawn() -> None:
    drawn = _request()
    sessions = _Sessions(pending=drawn)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("ask.once")
        await pilot.pause()
        status, rows = _status(app), _rows(app)

    assert sessions.answers == [("per_tui", PermissionAnswer.ONCE, drawn)]
    assert "Answered: Allow once." in status
    assert "Allow once" not in rows, "the detail is drawn again without the settled request"


async def test_a_request_that_changed_since_it_was_drawn_is_not_answered() -> None:
    sessions = _Sessions(pending=_request())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        sessions.pending = _request("rm -rf build")
        await app.screen.choose("ask.once")
        await pilot.pause()
        status, rows = _status(app), _rows(app)

    assert sessions.answers == []
    assert _CHANGED in status
    assert "Permission request: $ rm -rf build" in rows, "the detail shows the request now pending"


async def test_a_request_with_a_new_id_and_the_same_text_is_not_answered() -> None:
    sessions = _Sessions(pending=_request())
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        sessions.pending = PendingPermission("per_next", "bash", ("git push [origin] main",), ())
        await app.screen.choose("ask.reject")
        await pilot.pause()
        status = _status(app)

    assert sessions.answers == []
    assert _CHANGED in status


async def test_an_unconfirmed_answer_says_to_check_the_pane() -> None:
    sessions = _Sessions(pending=_request(), confirmed=False)
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        await app.screen.choose("ask.reject")
        await pilot.pause()
        status = _status(app)

    assert [answer for _id, answer, _expected in sessions.answers] == [PermissionAnswer.REJECT]
    assert "The decision was not confirmed. Check the pane before acting again." in status


async def test_a_request_too_long_to_show_whole_is_answered_in_the_pane() -> None:
    sessions = _Sessions(pending=_request("x" * 1501))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows, keys = _rows(app), _keys(app)

    assert "Permission request: Cannot be shown whole here. Open the pane to answer it." in rows
    assert not {"ask.once", "ask.always", "ask.reject"} & set(keys)


async def test_no_always_row_when_the_grant_cannot_be_shown() -> None:
    sessions = _Sessions(pending=_request(save=()))
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        keys = _keys(app)
        await app.screen.choose("ask.always")
        await pilot.pause()

    assert "ask.once" in keys and "ask.reject" in keys
    assert "ask.always" not in keys
    assert sessions.answers == [], "a persistent grant nobody was shown is never sent"


async def test_a_session_that_is_not_running_reads_no_request() -> None:
    sessions = _Sessions(pending=_request())
    sessions.record = SessionRecord(
        sessions.record.session_id,
        sessions.record.project_id,
        sessions.record.profile_id,
        sessions.record.display,
        SessionState.STOP_REQUESTED,
        sessions.record.created_at,
    )
    app = _app(sessions)
    async with app.run_test() as pilot:
        await _detail(app, pilot)
        rows = _rows(app)

    assert not any(row.startswith("Permission request") for row in rows)
