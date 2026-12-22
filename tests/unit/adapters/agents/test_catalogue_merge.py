"""A project's history asks every agent at once and answers one list (Task 1.3)."""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.adapters.agents.catalogue import (
    ANSWER_SECONDS,
    KnownConversations,
    ProfileConversationCatalogue,
)
from remote_agents.adapters.agents.opencode.sessions import CATALOGUE_BUDGET_SECONDS
from remote_agents.adapters.agents.protocols import JsonRpcProcess
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, ProjectId

PROJECT = ProjectId("alpha")
START = datetime(2026, 12, 22, 12, tzinfo=UTC)


class Agent:
    """One agent's catalogue: its rows by age in minutes, and how it answers."""

    def __init__(self, name: str, *ages: int, fails: object = None, waits: float = 0) -> None:
        self.profile = ProfileId(name)
        self.fails, self.waits = fails, waits
        self.asked: list[dict[str, object]] = []
        self.rows = sorted(
            (
                ConversationSummary(
                    ConversationReference(f"c-{name}{'0' * 16}{number}"),
                    self.profile,
                    PROJECT,
                    ConversationState.RESUMABLE,
                    START - timedelta(minutes=age),
                    f"{name} {age}",
                )
                for number, age in enumerate(ages)
            ),
            key=lambda row: row.updated_at,
            reverse=True,
        )

    async def list_conversations(self, **query: object) -> ConversationCataloguePage:
        self.asked.append(query)
        await asyncio.sleep(self.waits)
        if isinstance(self.fails, Exception):
            raise self.fails
        if self.fails is not None:
            return ConversationCataloguePage((), 1, 1, str(self.fails))
        size = query["page_size"]
        assert isinstance(size, int) and query["page"] == 1
        return ConversationCataloguePage(tuple(self.rows[:size]), 1, 1)

    async def resolve_conversation(self, reference):
        for row in self.rows:
            if row.reference == reference:
                return ResolvedConversation(row, ProviderConversationId("source"))
        return None

    async def resume_capabilities(self):
        return ()


def merged(*agents: Agent, seconds: float = 5) -> ProfileConversationCatalogue:
    return ProfileConversationCatalogue(
        {agent.profile: agent for agent in agents}, answer_seconds=seconds
    )


async def history(catalogue: ProfileConversationCatalogue, page: int = 1, size: int = 10):
    return await catalogue.list_conversations(
        profile_id=None, project_id=PROJECT, page=page, page_size=size
    )


def told(page: ConversationCataloguePage) -> list[str | None]:
    return [row.description for row in page.conversations]


async def test_one_list_newest_first_across_agents() -> None:
    agents = Agent("claude", 5, 40), Agent("codex", 10), Agent("opencode"), Agent("grok", 1, 20)

    page = await history(merged(*agents))

    assert told(page) == ["grok 1", "claude 5", "codex 10", "grok 20", "claude 40"]
    assert (page.unavailable_reason, page.unanswered) == (None, ())
    assert all(agent.asked[0]["project_id"] == PROJECT for agent in agents)


async def test_the_agents_are_asked_at_the_same_time() -> None:
    """Each waits until all four were asked, so asking them in turn would never end."""
    together = asyncio.Barrier(4)

    class Meets(Agent):
        async def list_conversations(self, **query: object) -> ConversationCataloguePage:
            await together.wait()
            return await super().list_conversations(**query)

    page = await history(merged(*(Meets(name, 1) for name in "abcd")))

    assert len(page.conversations) == 4 and page.unanswered == ()


@pytest.mark.parametrize(
    "failure", [OSError("gone"), RuntimeError("broken"), "catalogue_unavailable"]
)
async def test_an_agent_that_fails_is_named_and_the_others_still_list(failure: object) -> None:
    page = await history(merged(Agent("claude", 5), Agent("codex", 1, fails=failure)))

    assert told(page) == ["claude 5"]
    assert page.unanswered == (ProfileId("codex"),)
    assert page.unavailable_reason is None


async def test_each_agent_has_its_own_time_limit() -> None:
    slow = Agent("opencode", 1, waits=30), Agent("codex", 2, waits=30)
    started = time.monotonic()

    page = await history(merged(slow[0], Agent("claude", 5), slow[1], seconds=0.1))

    assert time.monotonic() - started < 5
    assert told(page) == ["claude 5"]
    assert page.unanswered == (ProfileId("opencode"), ProfileId("codex"))


async def test_when_no_agent_answers_every_one_is_named() -> None:
    page = await history(merged(Agent("claude", fails="x"), Agent("codex", fails="x")))

    assert (page.conversations, len(page.unanswered)) == ((), 2)


async def test_a_cancelled_read_is_cancelled_and_not_an_agent_that_failed() -> None:
    asked, ended = asyncio.Event(), []

    class Waits(Agent):
        async def list_conversations(self, **query: object) -> ConversationCataloguePage:
            asked.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                ended.append(self.profile)
                raise
            raise AssertionError("it was never cancelled")

    read = asyncio.create_task(history(merged(Waits("claude"))))
    await asyncio.wait_for(asked.wait(), 5)
    read.cancel()

    with pytest.raises(asyncio.CancelledError):
        await read
    assert ended == [ProfileId("claude")]


async def test_a_project_the_agents_do_not_know_is_not_agents_that_did_not_answer() -> None:
    page = await history(
        merged(Agent("claude", fails="project_not_available"), Agent("opencode", 1))
    )

    assert (page.conversations, page.unanswered) == ((), ())
    assert page.unavailable_reason == "project_not_available"


def test_conversations_of_the_projects_not_listed_now_are_kept_up_to_a_bound() -> None:
    def entry(project: str) -> ResolvedConversation:
        row = replace(Agent(project, 1).rows[0], project_id=ProjectId(project))
        return ResolvedConversation(row, ProviderConversationId("source"))

    known = KnownConversations(projects=2)
    first, second, third = entry("one"), entry("two"), entry("three")
    for item in (first, second, third):
        known.replace([item.summary.project_id], [item])

    assert known.get(first.summary.reference) is None
    assert known.get(second.summary.reference) == second
    known.replace([ProjectId("two")], [])
    assert known.get(second.summary.reference) is None
    assert known.get(third.summary.reference) == third
    known.replace([ProjectId(name) for name in ("one", "two", "three")], [first, second, third])
    assert known.get(first.summary.reference) == first, "one listing is never cut"


def test_opencodes_own_budget_ends_before_the_limit_on_an_agent() -> None:
    """Cut from outside it loses the folders it had read; on its own budget it returns them."""
    assert CATALOGUE_BUDGET_SECONDS < ANSWER_SECONDS


async def test_rows_of_the_same_instant_keep_one_order() -> None:
    catalogue = merged(Agent("claude", 5), Agent("codex", 5), Agent("grok", 5))

    first, again = await history(catalogue), await history(catalogue)

    assert told(first) == told(again) == ["claude 5", "codex 5", "grok 5"]


async def test_pages_of_ten_hold_every_row_once() -> None:
    catalogue = merged(Agent("claude", *range(0, 26, 2)), Agent("codex", *range(1, 25, 2)))

    pages = [await history(catalogue, number) for number in (1, 2, 3)]

    assert [page.page_count for page in pages] == [3, 3, 3]
    rows = [row for page in pages for row in page.conversations]
    assert [len(page.conversations) for page in pages] == [10, 10, 5]
    assert len({row.reference for row in rows}) == 25
    assert rows == sorted(rows, key=lambda row: row.updated_at, reverse=True)


async def test_a_page_past_the_end_answers_the_last_one() -> None:
    """The list shrinks when an agent stops answering between two presses of Older."""
    page = await history(merged(Agent("claude", *range(12))), page=5)

    assert (page.page, page.page_count, len(page.conversations)) == (2, 2, 2)


async def test_a_listed_row_resolves_through_its_own_agent() -> None:
    catalogue = merged(Agent("claude", 5), Agent("codex", 1))
    newest = (await history(catalogue)).conversations[0]

    resolved = await catalogue.resolve_conversation(newest.reference)

    assert resolved is not None and resolved.summary.profile_id == ProfileId("codex")


async def test_a_query_that_names_an_agent_asks_that_one_alone() -> None:
    claude, codex = Agent("claude", 5), Agent("codex", 1)

    page = await merged(claude, codex).list_conversations(
        profile_id=ProfileId("claude"), project_id=PROJECT, page=1, page_size=10
    )

    assert told(page) == ["claude 5"] and codex.asked == []


async def test_an_app_server_cut_short_while_starting_is_not_kept(tmp_path) -> None:
    """The time limit can end Codex's start before `initialize` is answered. A child kept then
    refuses every later request as not initialised."""
    answers = tmp_path / "answers"
    server = tmp_path / "server.py"
    server.write_text(
        "import json, pathlib, sys, time\n"
        f"ready = pathlib.Path({str(answers)!r}).exists()\n"
        "for line in sys.stdin:\n"
        "    if not ready: time.sleep(60)\n"
        "    asked = json.loads(line)\n"
        "    if 'id' in asked:\n"
        "        answer = {'id': asked['id'], 'result': {'for': asked['method']}}\n"
        "        print(json.dumps(answer), flush=True)\n"
    )
    client = JsonRpcProcess((sys.executable, str(server)))
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(client.request("thread/list", {}), 0.5)
        assert client.child_pid is None

        answers.touch()
        assert await client.request("thread/list", {}) == {"for": "thread/list"}
    finally:
        await client.close()


async def test_a_conversation_a_session_holds_is_left_out_before_the_pages_are_cut() -> None:
    claude, codex = Agent("claude", *range(0, 24, 2)), Agent("codex", 1)

    async def resolve(reference):
        row = next(row for row in claude.rows if row.reference == reference)
        return ResolvedConversation(row, ProviderConversationId(f"id-{claude.rows.index(row)}"))

    claude.resolve_conversation = resolve
    page = await merged(claude, codex).list_conversations(
        profile_id=None,
        project_id=PROJECT,
        page=1,
        page_size=10,
        held=frozenset({(ProfileId("claude"), "id-0"), (ProfileId("codex"), "id-1")}),
    )

    assert told(page)[:3] == ["codex 1", "claude 2", "claude 4"]
    assert (len(page.conversations), page.page_count) == (10, 2)
