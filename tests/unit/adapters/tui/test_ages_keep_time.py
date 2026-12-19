"""A drawn age keeps time between reads, on every console pane that draws one.

Since BL-149 an age under a minute reads in seconds (`read 8s ago`, a session `5s` old). The
panes re-read their sources on their own cadence -- a minute for the limits and the sessions,
ten seconds for the feed -- and an age was rendered only at that read, so `read 8s ago` stayed
on screen for a minute while the reading aged (Stage 3 demo, finding m1). Each pane now
re-renders its ages from what it last read, once a second, without reading anything again.

The clock is moved rather than waited on: `relative_time` reads `datetime.now`, so shifting it
by thirty seconds and letting one tick pass is the whole test, and a pane that only redraws at
its next read still shows the old age.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_dashboard_screen import _context, _record
from textual.widgets import OptionList

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.panes import FeedPane, LimitsPane, ProjectsPane, SessionsPane
from remote_agents.application import relative_time
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_activity import ActivityConfidence, ActivityKind, AgentActivity
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

_SHIFT = timedelta(seconds=30)
#: Five seconds old when drawn; thirty-five to thirty-nine once the clock has moved and a tick
#: (and a little real time) has passed.
_YOUNG = r"(?<!\d)[5-6]s\b"
_OLDER = r"(?<!\d)3[5-9]s\b"
_READ_YOUNG = r"read\s+[5-6]s ago"
_READ_OLDER = r"read\s+3[5-9]s ago"


class _Clock:
    """`relative_time`'s `datetime`, read `ahead` seconds in the future once moved."""

    ahead = timedelta(0)


class _Shifted(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime.now(tz) + _Clock.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> type[_Clock]:
    _Clock.ahead = timedelta(0)
    monkeypatch.setattr(relative_time, "datetime", _Shifted)
    return _Clock


def _context_with_young_things():
    """One session, one observation and one limits reading, each five seconds old."""
    five_ago = datetime.now(UTC) - timedelta(seconds=5)
    record = replace(_record(), created_at=five_ago)
    activity = AgentActivity(
        str(record.session_id), ActivityKind.COMPLETED, None, five_ago, ActivityConfidence.REPORTED
    )

    async def feed():
        return (activity,)

    async def limits():
        return (AgentLimits(ProfileId("claude"), (UsageWindow("5h", 4.0),), observed_at=five_ago),)

    return _context((record,), feed=feed, limits=limits)


def _lines(app, pane_id: str) -> list[str]:
    pane = app.screen.query_one(pane_id, OptionList)
    return [str(pane.get_option_at_index(i).prompt) for i in range(pane.option_count)]


async def _ages_after_a_tick(
    app, pane_id: str, clock, *, open_limits: bool = False, launched: bool = False
):
    """The pane's lines before and after the clock moves on and one tick passes."""
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.pause()
        await pilot.pause()
        if open_limits:
            # The read age is a line of the opened row: open Claude's, as Enter would.
            app.screen._expanded = "claude"
            app.screen._draw_limits()
            await pilot.pause()
        if launched:
            # The last-launch age is the app's usage read; give it one launch, 5 seconds ago.
            app._project_last_used = {"opaque-existing": datetime.now(UTC) - timedelta(seconds=5)}
            app.screen.render_projects()
            await pilot.pause()
        before = _lines(app, pane_id)
        clock.ahead = _SHIFT
        await pilot.pause(1.5)
        return before, _lines(app, pane_id)


def _with(lines: list[str], pattern: str) -> bool:
    return any(re.search(pattern, line) for line in lines)


@pytest.mark.parametrize(
    ("make", "pane_id", "young", "older", "how"),
    [
        (RemoteAgentsTui, "#limits-pane", _READ_YOUNG, _READ_OLDER, True),
        (LimitsPane, "#limits-pane", _READ_YOUNG, _READ_OLDER, True),
        (RemoteAgentsTui, "#sessions-pane", _YOUNG, _OLDER, False),
        (SessionsPane, "#choices", _YOUNG, _OLDER, False),
        (RemoteAgentsTui, "#feed-pane", _YOUNG, _OLDER, False),
        (FeedPane, "#feed-pane", _YOUNG, _OLDER, False),
        (RemoteAgentsTui, "#choices", _YOUNG, _OLDER, "launched"),
        (ProjectsPane, "#choices", _YOUNG, _OLDER, "launched"),
    ],
    ids=[
        "dashboard-limits",
        "limits-pane",
        "dashboard-sessions",
        "sessions-pane",
        "dashboard-feed",
        "feed-pane",
        "dashboard-projects",
        "projects-pane",
    ],
)
async def test_an_age_on_screen_counts_up_between_reads(
    clock, make, pane_id: str, young: str, older: str, how: bool | str
) -> None:
    """Thirty seconds on, the drawn age says so before the next read (red if the age stays as
    it was read)."""
    before, after = await _ages_after_a_tick(
        make(_context_with_young_things()),
        pane_id,
        clock,
        open_limits=how is True,
        launched=how == "launched",
    )

    assert _with(before, young), before
    assert _with(after, older), after
    assert not _with(after, young), after
