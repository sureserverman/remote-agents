"""When an agent last said that it worked reads the same on both pages (DEC-091).

Only while its turn runs or its own work does: an idle session has nothing that could be stuck. The
line is built once (`session_views.active_lines`) and read off what each page renders.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from surfaces import surface_pairs
from test_current_step_surfaces import (
    _ASK,
    _WORK,
    _app,
    _asks,
    _drawn,
    _pauses,
    _record,
    _Sessions,
    _telegram,
    _tui,
)

from remote_agents.domain.models import SessionId, SessionState

LastActive = Callable[[SessionId], Awaitable[datetime | None]]


def _reads(seconds: float | None) -> LastActive:
    async def read(_session_id: SessionId) -> datetime | None:
        return None if seconds is None else datetime.now(UTC) - timedelta(seconds=seconds)

    return read


async def _broken(_session_id: SessionId) -> datetime | None:
    raise RuntimeError("the state folder is gone")


#: Two minutes and a half, so its age reads the same however slow the test is.
_ACTIVE = _reads(150)
PAGES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    ("busy", "capabilities"),
    [(True, {}), (False, {"paused_turns": _pauses}), (True, {"paused_turns": _pauses})],
    ids=["busy", "paused", "paused while its screen works"],
)
async def test_a_session_at_work_says_when_it_was_last_active(
    surface: str, page, busy: bool, capabilities
) -> None:
    drawn = await page(_Sessions(_record(), busy=busy), None, last_active=_ACTIVE, **capabilities)
    assert drawn.count("Active 2 m ago") == 1, (surface, drawn)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_it_stands_under_the_step_and_the_plan(surface: str, page) -> None:
    drawn = await page(_Sessions(_record()), _WORK, last_active=_ACTIVE)
    step, plan, active = (drawn.index(said) for said in ("Now:", "Plan:", "Active 2 m ago"))
    assert step < plan < active, (surface, drawn)


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    ("busy", "state", "asks", "capabilities"),
    [
        (False, SessionState.RUNNING, None, {}),
        (True, SessionState.PRESERVED, None, {}),
        (False, SessionState.PRESERVED, None, {"paused_turns": _pauses}),
        (True, SessionState.RUNNING, None, {"waiting_reason": _asks}),
        (True, SessionState.RUNNING, _ASK, {}),
    ],
    ids=["idle", "session over", "session over, paused", "asks on its pane", "asks permission"],
)
async def test_a_session_that_does_not_work_says_nothing(
    surface: str, page, busy: bool, state: SessionState, asks, capabilities
) -> None:
    sessions = _Sessions(_record(state), busy=busy, asks=asks)
    drawn = await page(sessions, None, last_active=_ACTIVE, **capabilities)
    assert "Active" not in drawn, (surface, drawn)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_a_session_that_exports_nothing_draws_what_it_drew_before(surface: str, page) -> None:
    record = _record()
    without = await page(_Sessions(record), None)
    for read in (_reads(None), _reads(3600), _broken):
        assert await page(_Sessions(record), None, last_active=read) == without, surface


async def test_the_consoles_open_page_draws_it_again_at_its_next_refresh() -> None:
    now = {"read": _ACTIVE}

    async def read(session_id: SessionId) -> datetime | None:
        return await now["read"](session_id)

    sessions = _Sessions(_record())
    app = _app(sessions, None, last_active=read)
    async with app.run_test(size=(200, 40)) as pilot:
        await app.show_detail(str(sessions.record.session_id))
        await pilot.pause()
        assert "Active 2 m ago" in _drawn(app)
        now["read"] = _reads(210)
        await app.action_refresh()
        await pilot.pause()
        assert "Active 3 m ago" in _drawn(app)
