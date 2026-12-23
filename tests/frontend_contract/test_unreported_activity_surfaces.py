"""A session whose agent has no way to report its activity says so on its row, on both surfaces."""

from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import UTC, datetime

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

NOTE = "activity not reported"


def _record(profile: str = "pi") -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId(profile),
        SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)


def _unreported(profile: ProfileId) -> bool:
    return str(profile) == "pi"


async def _telegram(record: SessionRecord, unreported) -> str:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Sessions(record), activity_unreported=unreported),
    )
    text = (await boundary.sessions._sessions_reply(records=(record,))).text
    return html.unescape(re.sub(r"<[^>]+>", "", text))


async def _tui(record: SessionRecord, unreported) -> str:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                activity_unreported=unreported,
            ),
            profiles=(ProfileAvailability("pi", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    return app.row_parts(record).note or ""


SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_a_running_session_nothing_reports_for_says_so(surface: str, render) -> None:
    assert (await render(_record(), _unreported)).count(NOTE) == 1, surface


@pytest.mark.parametrize("surface,render", SURFACES)
async def test_no_other_row_says_it(surface: str, render) -> None:
    assert NOTE not in await render(_record("claude"), _unreported), surface
    assert NOTE not in await render(_record(), None), surface
    ended = replace(_record(), state=SessionState.PRESERVED)
    assert NOTE not in await render(ended, _unreported), surface
