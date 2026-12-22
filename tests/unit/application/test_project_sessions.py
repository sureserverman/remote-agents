"""A project opens on its sessions: what is in the list, decided once for both surfaces (1.4)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.adapters.agents.catalogue import ProfileConversationCatalogue
from remote_agents.application.backend import Backend
from remote_agents.application.conversations import ConversationCatalogueQuery, ConversationService
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.project_sessions import (
    NEW_SESSION,
    NO_HISTORY,
    PROJECT_UNAVAILABLE,
    HistoryRow,
    ProjectUnavailable,
    history_page,
    project_sessions,
)
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)

ALPHA = CatalogProject("p-alpha", "alpha", "tools", "Registered")
NOW = datetime.now(UTC)


def session(
    profile: str = "claude",
    state: SessionState = SessionState.RUNNING,
    *,
    project: str = "p-alpha",
    resumed_from: str | None = None,
) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId(project),
        ProfileId(profile),
        SessionDisplayIdentity(project, profile, "regular", 1),
        state,
        NOW,
        ProfileId(profile) if resumed_from else None,
        resumed_from,
    )


def past(profile: str, hours: int, description: str | None = "Fix it") -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{profile.replace('-', '')}{'0' * 16}{hours}"),
        ProfileId(profile),
        ProjectId("p-alpha"),
        ConversationState.RESUMABLE,
        NOW - timedelta(hours=hours),
        description,
    )


class Sessions:
    def __init__(self, *records: SessionRecord) -> None:
        self.records, self.calls = records, []

    async def refresh_readiness(self) -> None:
        self.calls.append("refresh")

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        self.calls.append("list")
        return self.records


class Conversations:
    def __init__(self, *rows: ConversationSummary, pages: int = 1, **answer: object) -> None:
        self.rows, self.pages, self.answer = rows, pages, answer
        self.queries: list[ConversationCatalogueQuery] = []

    async def catalogue(self, query: ConversationCatalogueQuery) -> ConversationCataloguePage:
        self.queries.append(query)
        return ConversationCataloguePage(self.rows, query.page, self.pages, **self.answer)


def backend(sessions=None, conversations=None, *, marks=None, catalogue=(ALPHA,)) -> Backend:
    marks = marks or {}
    return Backend(
        sessions=sessions or Sessions(),
        conversations=conversations,
        catalogue=(),
        refresh_catalogue=lambda: catalogue,
        conversation_of=lambda session_id: marks.get(session_id),
    )


async def test_running_sessions_then_new_session_then_history() -> None:
    first, second = session("codex"), session("claude")
    other = session(project="p-beta")
    history = Conversations(past("cursor-agent", 2), past("opencode", 5, "Read the logs"))

    view = await project_sessions(backend(Sessions(first, other, second), history), "p-alpha")

    entries = view.entries
    assert [entry.session_id for entry in entries[:2]] == [first.session_id, second.session_id]
    assert entries[2] == NEW_SESSION == "New session"
    assert [entry.line for entry in entries[3:]] == [
        "grok · 2h · Fix it",
        "opencode · 5h · Read the logs",
    ]
    assert view.project == ALPHA
    assert (view.history.page, view.history.page_count, view.history.note) == (1, 1, None)


async def test_the_sessions_are_the_ones_the_sessions_list_shows_under_its_names() -> None:
    """Every state but ended, read after the readiness pass, named as the catalogue names it."""
    ended = session(state=SessionState.ENDED)
    failed, preserved = session(state=SessionState.FAILED), session(state=SessionState.PRESERVED)
    sessions = Sessions(ended, failed, preserved)

    view = await project_sessions(backend(sessions, Conversations()), "p-alpha")

    assert [record.state for record in view.sessions] == [failed.state, preserved.state]
    assert {record.display.project_slug for record in view.sessions} == {"alpha"}
    assert sessions.calls == ["refresh", "list"]


async def test_history_is_asked_for_this_project_and_every_agent() -> None:
    history = Conversations(pages=3)

    view = await project_sessions(backend(conversations=history), "p-alpha", page=2)

    (query,) = history.queries
    assert (query.project_id, query.profile_id) == (ProjectId("p-alpha"), None)
    assert (query.page, query.page_size, view.history.page_count) == (2, 10, 3)


async def test_a_conversation_a_listed_session_holds_is_left_out_of_the_history() -> None:
    """By the conversation it was resumed from, or the one its agent said it is in now."""
    resumed = session("codex", resumed_from="thread-1")
    launched, ended = session("claude"), session("claude", SessionState.ENDED)
    elsewhere = session("claude", project="p-beta")
    marks = {
        launched.session_id: "uuid-2",
        ended.session_id: "uuid-3",
        elsewhere.session_id: "uuid-4",
        resumed.session_id: "thread-5",
    }
    history = Conversations()

    view = await project_sessions(
        backend(Sessions(resumed, launched, ended, elsewhere), history, marks=marks), "p-alpha"
    )

    held = {
        (ProfileId("codex"), "thread-1"),
        (ProfileId("codex"), "thread-5"),
        (ProfileId("claude"), "uuid-2"),
        (ProfileId("claude"), "uuid-4"),
    }
    assert history.queries[0].held == view.held == held


@pytest.mark.parametrize("state", [SessionState.FAILED, SessionState.PRESERVED])
async def test_a_session_with_no_live_agent_gives_its_conversation_back(state) -> None:
    """Nothing runs in it, so its history row is the way back in. One it was resumed from stays
    out: that record still owns the conversation, and a press would only be refused."""
    launched, resumed = session("claude", state), session("codex", state, resumed_from="thread-1")
    history = Conversations()

    view = await project_sessions(
        backend(Sessions(launched, resumed), history, marks={launched.session_id: "uuid-2"}),
        "p-alpha",
    )

    assert view.held == {(ProfileId("codex"), "thread-1")}


async def test_a_later_page_leaves_out_the_same_conversations() -> None:
    history = Conversations(past("claude", 30), pages=2)
    services = backend(Sessions(session("codex", resumed_from="thread-1")), history)
    view = await project_sessions(services, "p-alpha")

    page = await history_page(services, view, 2)

    assert [row.line for row in page.rows] == ["claude · 1d · Fix it"]
    assert history.queries[1].held == history.queries[0].held != frozenset()
    assert (page.page, page.page_count) == (2, 2)


async def test_the_whole_history_is_one_read_of_every_agent() -> None:
    """Pages read one by one are each cut from whoever answered that time, so an agent that
    answers only some of them moves the others' rows and some are never listed."""
    answers = {"claude": [past("claude", 2 * n) for n in range(1, 21)]}
    answers["codex"] = [past("codex", 2 * n + 1) for n in range(1, 21)]
    asked = []

    class Agent:
        def __init__(self, name: str) -> None:
            self.name = name

        async def list_conversations(self, **_query: object) -> ConversationCataloguePage:
            asked.append(self.name)
            return ConversationCataloguePage(tuple(answers[self.name]), 1, 1)

    merged = ProfileConversationCatalogue({ProfileId(name): Agent(name) for name in answers})
    services = backend(conversations=ConversationService(merged))

    view = await project_sessions(services, "p-alpha", page=None)

    assert sorted(asked) == ["claude", "codex"], "each agent once"
    assert len(view.history.rows) == 40
    assert (view.history.page, view.history.page_count) == (1, 1)
    ages = [row.summary.updated_at for row in view.history.rows]
    assert ages == sorted(ages, reverse=True)


async def test_a_project_with_nothing_answers_new_session_alone() -> None:
    view = await project_sessions(backend(conversations=Conversations()), "p-alpha")

    assert view.entries == (NEW_SESSION,)
    assert view.history.note is None
    assert NO_HISTORY == "No earlier sessions"


async def test_a_host_with_no_conversation_catalogue_still_offers_a_new_session() -> None:
    assert (await project_sessions(backend(), "p-alpha")).entries == (NEW_SESSION,)


@pytest.mark.parametrize(
    ("silent", "note"),
    [
        (("cursor-agent",), "grok did not answer"),
        (("claude", "cursor-agent"), "claude and grok did not answer"),
        (("claude", "codex", "opencode"), "claude, codex and opencode did not answer"),
    ],
)
async def test_agents_that_did_not_answer_are_one_line_by_their_shown_names(
    silent: tuple[str, ...], note: str
) -> None:
    history = Conversations(past("claude", 1), unanswered=tuple(map(ProfileId, silent)))

    view = await project_sessions(backend(conversations=history), "p-alpha")

    assert view.history.note == note
    assert len(view.history.rows) == 1


def test_a_row_with_no_title_says_so() -> None:
    assert HistoryRow(past("claude", 3, None)).line == "claude · 3h · (no description)"


@pytest.mark.parametrize("catalogue", [(), (CatalogProject("p-beta", "b", "a", "Registered"),)])
async def test_a_project_that_is_gone_is_refused_as_launching_refuses_it(catalogue) -> None:
    """The re-read drops a project that left the registry and one whose folder is gone."""
    history = Conversations()

    with pytest.raises(ProjectUnavailable) as refused:
        await project_sessions(backend(conversations=history, catalogue=catalogue), "p-alpha")

    assert str(refused.value) == PROJECT_UNAVAILABLE == "The project is no longer available."
    assert history.queries == []


async def test_a_project_the_catalogues_no_longer_know_is_refused_too() -> None:
    history = Conversations(unavailable_reason="project_not_available")

    with pytest.raises(ProjectUnavailable):
        await project_sessions(backend(conversations=history), "p-alpha")
