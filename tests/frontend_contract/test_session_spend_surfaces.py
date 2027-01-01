"""What a session used reads the same on both pages, under its context (DEC-091).

The line is built once (`session_views.spend_line`). It is read off what each page renders.
"""

from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_screens import joined
from surfaces import surface_pairs

from remote_agents.adapters.agents.thread_binding import consume_nonce, mint_nonce
from remote_agents.adapters.agents.turn_markers import FileConversationMarks
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.composition.backend import _usage_reader, build_held_conversation
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend

CONTEXT = ContextWindow(830_000, 1_000_000)
SPEND = SessionSpend(412_000, 38_000, 1.84)
LINE = "Used: 412k in, 38k out · $1.84"


def _record(profile: str = "opencode", state: SessionState = SessionState.RUNNING):
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId(profile),
        SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
        state,
        datetime.now(UTC),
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


def _reads(usage: AgentUsage | None):
    async def read(_session_id: SessionId) -> AgentUsage | None:
        return usage

    return read


async def _telegram(record: SessionRecord, usage: AgentUsage | None, **backend) -> str:
    boundary = build_private_bot(
        7, 11, backend=backend_for(sessions=_Sessions(record), usage=_reads(usage), **backend)
    )
    reply = await boundary.sessions._detail_reply(str(record.session_id))
    return joined(html.unescape(re.sub(r"<[^>]+>", "", reply.text)))


async def _tui(record: SessionRecord, usage: AgentUsage | None, **backend) -> str:
    from textual.widgets import OptionList

    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Sessions(record),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
                usage=_reads(usage),
                **backend,
            ),
            profiles=(ProfileAvailability(str(record.profile_id), True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test(size=(160, 40)) as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        return "\n".join(str(option.prompt) for option in choices.options)


PAGES = surface_pairs(telegram=_telegram, tui=_tui)


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    ("spend", "line"),
    [
        (SPEND, LINE),
        (SessionSpend(412_000, 38_000), "Used: 412k in, 38k out"),
        (SessionSpend(412_000, 38_000, 0.0), "Used: 412k in, 38k out"),
        (
            SessionSpend(412_000, 38_000, 12.5, cost_estimated=True),
            "Used: 412k in, 38k out · ~$12.50",
        ),
    ],
    ids=["cost", "no cost", "zero cost", "estimate"],
)
async def test_a_page_says_what_the_session_used(
    surface: str, page, spend: SessionSpend, line: str
) -> None:
    shown = await page(_record(), AgentUsage(CONTEXT, spend=spend))

    assert shown.splitlines().count(line) == 1, (surface, shown)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_a_session_that_stopped_still_says_what_it_used(surface: str, page) -> None:
    shown = await page(
        _record(state=SessionState.PRESERVED), AgentUsage(CONTEXT, spend=SPEND), mark_at={}
    )

    assert LINE in shown.splitlines(), (surface, shown)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_the_line_stands_under_the_context(surface: str, page) -> None:
    shown = await page(_record(), AgentUsage(CONTEXT, spend=SPEND), mark_at={"opencode": 80})

    assert shown.index("context 83% - roll over?") < shown.index(LINE), (surface, shown)


@pytest.mark.parametrize("surface,page", PAGES)
@pytest.mark.parametrize(
    "usage",
    [None, AgentUsage(), AgentUsage(CONTEXT), AgentUsage(CONTEXT, spend=SessionSpend(0, 0))],
    ids=["no conversation", "nothing", "context alone", "nothing used yet"],
)
async def test_a_session_with_no_spend_draws_no_line_and_no_gap(
    surface: str, page, usage: AgentUsage | None
) -> None:
    shown = await page(_record(), usage)

    assert "Used" not in shown and "$" not in shown, (surface, shown)
    rows = shown.partition("\n\n")[2] if surface == "telegram" else shown
    assert all(row.strip() for row in rows.splitlines()), (surface, shown)


@pytest.mark.parametrize("surface,page", PAGES)
async def test_a_spend_with_no_context_is_drawn_alone(surface: str, page) -> None:
    """Not beside "no conversation matched yet": the figures are that conversation's."""
    shown = await page(_record(), AgentUsage(spend=SPEND))

    assert LINE in shown.splitlines(), (surface, shown)
    assert "context" not in shown and "yet" not in shown, (surface, shown)


async def test_a_context_looked_for_on_the_pane_does_not_cost_the_spend() -> None:
    """Both pages ask this reader. Pi's file can state a spend beside a context it calls unknown,
    and then the footer is read for the context alone."""
    record = _record("pi")

    async def get(_session_id: SessionId) -> SessionRecord:
        return record

    async def folder(*_: object) -> Path:
        return Path("/project")

    async def look(_session_id: SessionId) -> ContextWindow | None:
        return footer

    read = _usage_reader(
        SimpleNamespace(get=get),  # type: ignore[arg-type]
        folder,
        SimpleNamespace(read=lambda _query: AgentUsage(spend=SPEND)),  # type: ignore[arg-type]
        screen_context=look,
        on_screen=frozenset({"pi"}),
    )

    footer = None
    unseen = await read(record.session_id)
    footer = CONTEXT
    seen = await read(record.session_id)

    assert unseen is not None and (unseen.awaits_screen, unseen.spend) == (True, SPEND)
    assert seen is not None and seen.spend == SPEND
    assert seen.context is not None and seen.context.used_tokens == 830_000


async def test_the_figures_are_of_the_conversation_the_session_holds_now() -> None:
    """After `/clear` the conversation it was resumed from is another one, with its own spend."""
    record = _resumed("claude")
    asked: list[str | None] = []

    async def get(_session_id: SessionId) -> SessionRecord:
        return record

    async def folder(*_: object) -> Path:
        return Path("/project")

    read = _usage_reader(
        SimpleNamespace(get=get),  # type: ignore[arg-type]
        folder,
        SimpleNamespace(read=lambda query: asked.append(query.resume_source_id)),  # type: ignore[arg-type]
        held_by=lambda _record: "now",
    )
    await read(record.session_id)

    assert asked == ["now"]


@pytest.mark.parametrize(
    "state", [SessionState.STARTING, SessionState.UNTRUSTED, SessionState.FAILED]
)
async def test_a_session_that_never_ran_has_no_figures_of_another_in_its_folder(state) -> None:
    """With no conversation named a reader takes the folder's newest, and this one has none."""
    record = _record("claude", state)
    named: str | None = None

    async def get(_session_id: SessionId) -> SessionRecord:
        return record

    async def folder(*_: object) -> Path:
        return Path("/project")

    read = _usage_reader(
        SimpleNamespace(get=get),  # type: ignore[arg-type]
        folder,
        SimpleNamespace(read=lambda _query: AgentUsage(context=CONTEXT, spend=SPEND)),  # type: ignore[arg-type]
        held_by=lambda _record: named,
    )

    assert await read(record.session_id) is None
    named = "its own"
    assert (await read(record.session_id)).spend == SPEND


THREAD = "01a2c379-de18-7cb1-af49-e14c9b1957fd"
THREAD_OF_ANOTHER = "01a2c379-de18-7cb1-af49-000000000000"


def _resumed(profile: str) -> SessionRecord:
    return replace(
        _record(profile), resume_profile_id=ProfileId(profile), resume_source_id="resumed"
    )


def test_an_agents_own_hook_names_the_conversation_its_pane_holds(tmp_path: Path) -> None:
    held = build_held_conversation(tmp_path, frozenset({"codex"}))
    record = _resumed("claude")
    assert held(record) == "resumed"

    FileConversationMarks(tmp_path).record(str(record.session_id), "cleared")

    assert held(record) == "cleared"


def test_a_mark_placed_by_folder_never_names_a_codex_panes_conversation(tmp_path: Path) -> None:
    """A second `codex` in the same folder can leave its thread as this session's mark. Only what
    the pane said of itself names one."""
    held = build_held_conversation(tmp_path, frozenset({"codex"}))
    record = _resumed("codex")
    FileConversationMarks(tmp_path).record(str(record.session_id), THREAD_OF_ANOTHER)
    assert held(record) == "resumed"

    nonce = mint_nonce(tmp_path, str(record.session_id))
    assert consume_nonce(tmp_path, str(record.session_id), nonce, THREAD) is None

    assert held(record) == THREAD
