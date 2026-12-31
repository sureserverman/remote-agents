"""What a session is doing reads the same on both pages, and only while its turn runs (DEC-091).

The lines are built once (`session_views.work_lines`). They are read off what each page renders.
"""

from __future__ import annotations

import html
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.agent_control import PendingPermission
from remote_agents.ports.current_step import CurrentStep, CurrentWork, PlanProgress, StepKind

Reader = Callable[[SessionId], Awaitable[CurrentWork | None]]


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("codex"),
        SessionDisplayIdentity("opaque-editor", "codex", "regular", 1),
        state,
        datetime.now(UTC),
    )


def _step(kind: StepKind, text: str = "") -> CurrentStep:
    """Twelve minutes and a half old, so its age reads the same however slow the test is."""
    return CurrentStep(kind, text, datetime.now(UTC) - timedelta(minutes=12.5), "call")


def _reads(step: CurrentStep | None, plan: PlanProgress | None = None) -> Reader:
    async def read(_session_id: SessionId) -> CurrentWork | None:
        return CurrentWork(step, plan, datetime.now(UTC))

    return read


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord, *, busy: bool = True, asks=None) -> None:
        self.record, self.busy, self.asks = record, busy, asks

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

    async def working(self, _session_id):
        return self.busy

    async def running_turn(self, _session_id):
        return None

    async def pending_permission(self, _session_id):
        return self.asks


def _bot(sessions: _Sessions, read: Reader | None, **capabilities):
    return build_private_bot(
        7, 11, backend=backend_for(sessions=sessions, current_work=read, **capabilities)
    )


async def _telegram(sessions: _Sessions, read: Reader | None, **capabilities) -> str:
    boundary = _bot(sessions, read, **capabilities)
    reply = await boundary.sessions._detail_reply(str(sessions.record.session_id))
    return html.unescape(re.sub(r"<[^>]+>", "", reply.text))


def _app(sessions: _Sessions, read: Reader | None, **capabilities):
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=sessions,  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                current_work=read,
                **capabilities,
            ),
            profiles=(ProfileAvailability("codex", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _drawn(app) -> str:
    from textual.widgets import OptionList, Static

    rows = [
        str(option.prompt) for listed in app.screen.query(OptionList) for option in listed.options
    ]
    return "\n".join([*(str(one.render()) for one in app.screen.query(Static)), *rows])


async def _tui(sessions: _Sessions, read: Reader | None, **capabilities) -> str:
    app = _app(sessions, read, **capabilities)
    async with app.run_test(size=(200, 40)) as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        return _drawn(app)


PAGES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    ("step", "line"),
    [
        (_step(StepKind.COMMAND, "make test"), "Now: running `make test` (12 m)"),
        (_step(StepKind.FILE, "service.py"), "Now: editing service.py (12 m)"),
        (_step(StepKind.TOOL, "grep"), "Now: using grep (12 m)"),
        (_step(StepKind.HELPER), "Now: a helper agent (12 m)"),
    ],
    ids=lambda value: value.kind.value if isinstance(value, CurrentStep) else "",
)
async def test_a_working_session_says_its_step_and_its_plan(
    surface: str, page, step: CurrentStep, line: str
) -> None:
    drawn = await page(_Sessions(_record()), _reads(step, PlanProgress(3, 7)))

    assert drawn.count(line) == 1, (surface, drawn)
    assert drawn.count("Plan: 3 of 7 steps done") == 1, (surface, drawn)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_an_agents_text_is_drawn_as_it_is(surface: str, page) -> None:
    """Neither page takes it for markup of its own."""
    said = "echo '<b>[red]x[/red]</b>' && test [ -f a ] & <code>"
    drawn = await page(_Sessions(_record()), _reads(_step(StepKind.COMMAND, said)))
    assert f"Now: running `{said}` (12 m)" in drawn, (surface, drawn)


async def test_the_bot_sends_an_agents_link_as_text() -> None:
    """Telegram fetches a link for its preview, and one in a command may work only once."""
    sessions = _Sessions(_record())
    read = _reads(_step(StepKind.COMMAND, "curl https://example.org/once"))
    boundary = _bot(sessions, read)
    text = (await boundary.sessions._detail_reply(str(sessions.record.session_id))).text
    assert "<code>Now: running `curl https://example.org/once` (12 m)</code>" in text


async def _broken(_session_id: SessionId) -> CurrentWork | None:
    raise RuntimeError("the state folder is gone")


async def _silent(_session_id: SessionId) -> CurrentWork | None:
    return None


async def _asks(_session_id: SessionId) -> str:
    return "it asks"


async def _pauses(session_ids):
    return {session: BackgroundWork(shells=1) for session in session_ids}


_WORK = _reads(_step(StepKind.COMMAND, "make test"), PlanProgress(3, 7))
_ASK = PendingPermission("r1", "shell", ("make test",))


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    ("busy", "state", "asks", "capabilities"),
    [
        (False, SessionState.RUNNING, None, {}),
        (True, SessionState.PRESERVED, None, {}),
        (True, SessionState.RUNNING, None, {"waiting_reason": _asks}),
        (True, SessionState.RUNNING, _ASK, {}),
        (True, SessionState.RUNNING, None, {"paused_turns": _pauses}),
    ],
    ids=["turn over", "session over", "asks on its pane", "asks permission", "paused"],
)
async def test_only_a_session_at_work_says_what_it_does(
    surface: str, page, busy: bool, state: SessionState, asks, capabilities
) -> None:
    drawn = await page(_Sessions(_record(state), busy=busy, asks=asks), _WORK, **capabilities)
    assert "Now:" not in drawn and "Plan:" not in drawn, (surface, drawn)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_a_session_with_no_step_shows_no_line_and_no_gap(surface: str, page) -> None:
    record = _record()
    without = await page(_Sessions(record), None)
    for read in (_silent, _broken, _reads(None)):
        assert await page(_Sessions(record), read) == without, surface


async def test_the_consoles_open_page_draws_a_new_step_at_its_next_refresh() -> None:
    now = {"work": CurrentWork(_step(StepKind.COMMAND, "make test"), None, datetime.now(UTC))}

    async def read(_session_id: SessionId) -> CurrentWork | None:
        return now["work"]

    sessions = _Sessions(_record())
    app = _app(sessions, read)
    async with app.run_test(size=(200, 40)) as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        assert "make test" in _drawn(app)

        now["work"] = CurrentWork(_step(StepKind.FILE, "service.py"), None, datetime.now(UTC))
        await app.action_refresh()
        await pilot.pause()
        drawn = _drawn(app)
        assert "editing service.py" in drawn and "make test" not in drawn

        now["work"] = None
        await app.action_refresh()
        await pilot.pause()
        assert "Now:" not in _drawn(app)
