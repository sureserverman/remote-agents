"""Where a session's agent server runs, said the same way on both surfaces.

Read off what each surface renders. A paired phone reaches only the shared service, so the owner
has to see which sessions it cannot reach.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime

import pytest
from backends import SessionUseCaseDouble, backend_for
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)


class _Sessions(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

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


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("opencode"),
        SessionDisplayIdentity("opaque-editor", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


def _said(lines: list[str]) -> list[str]:
    return [line.removeprefix("server").strip() for line in lines if line.startswith("server ")]


async def _telegram(record: SessionRecord, reader) -> list[str]:  # noqa: ANN001
    boundary = build_private_bot(
        7, 11, backend=backend_for(sessions=_Sessions(record), shared_server=reader)
    )
    detail = await boundary.sessions._detail_reply(str(record.session_id))
    return _said(html.unescape(re.sub(r"<[^>]+>", "", detail.text)).splitlines())


async def _tui(record: SessionRecord, reader) -> list[str]:  # noqa: ANN001
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                shared_server=reader,
            ),
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        highlighted = choices.highlighted
        rows = [str(option.prompt) for option in choices.options]
    assert highlighted is not None and not rows[highlighted].startswith("server ")
    return _said(rows)


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
@pytest.mark.parametrize(
    ("shared", "said"),
    [
        (True, ["shared service"]),
        (False, ["private server, not reachable from a paired phone"]),
        (None, []),
    ],
)
async def test_both_surfaces_say_where_the_session_runs(surface, detail, shared, said) -> None:
    record = _record()
    asked = []

    def reader(of: SessionRecord) -> bool | None:
        asked.append(of)
        return shared

    assert await detail(record, reader) == said, surface
    assert asked == [record]


@pytest.mark.parametrize("surface,detail", surface_pairs(telegram=_telegram, tui=_tui))
async def test_a_host_that_wired_no_server_reader_says_nothing(surface, detail) -> None:
    assert await detail(_record(), None) == [], surface
