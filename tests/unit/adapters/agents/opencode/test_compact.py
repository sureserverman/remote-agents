"""Compacting an OpenCode session: one post to its own server, for the conversation its pane shows.

The transport is faked; the facts are `docs/acceptance-compact.md`'s, measured on 2.6.7. A call
during a turn cuts into it, and one for a conversation the pane has left is taken all the same.
"""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.compact import OpenCodeCompact
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.session_compact import CompactOutcome, CompactResult

BUSY = CompactResult(CompactOutcome.BUSY)
UNCONFIRMED = CompactResult(CompactOutcome.UNCONFIRMED)


class Servers:
    running = True

    async def address(self, session_id):
        return AgentServerAddress("http://127.0.0.1:9", "pw") if self.running else None

    async def conversation(self, session_id):
        return None


class Rig:
    """One idle session whose pane shows its own titled conversation."""

    def __init__(self, tmp_path) -> None:
        self.session = SessionId.new()
        self.own = opencode_session_id(str(self.session))
        self.titles = {self.own: "Fix the tabs"}
        self.pane = "OC | Fix the tabs"
        self.status = 200
        self.active: tuple[int, object] = (200, {"data": {}})
        self.waiting: tuple[int, object] = (200, {"data": []})
        self.posted: list[tuple[str, object]] = []
        self.reply: tuple[int, object] | None = None
        self.waits = 0.0
        self.servers = Servers()

        async def call(method, path, body):
            if self.waits and method == "GET":
                await asyncio.sleep(self.waits)
            return self._answered(method, path, body)

        async def pane_title(session_id):
            assert session_id == self.session
            return self.pane

        control = OpenCodeControl(
            self.servers, tmp_path, api_factory=lambda address: OpenCodeApi(address, call=call)
        )
        self.compact = OpenCodeCompact(control, pane_title, check_bound=0.2)

    def _answered(self, method, path, body):
        if method == "POST":
            self.posted.append((path, body))
            item = {"id": "msg_1", "sessionID": self.own, "type": "compaction", "payload": {}}
            return self.reply or (200, {"data": item})
        if path == f"/api/session/{self.own}":
            return self.status, {"data": {"title": self.titles[self.own]}}
        if path == "/api/session/ses_child":
            return 200, {"data": {"id": "ses_child", "parentID": self.own}}
        if path.startswith("/api/session?"):
            (text,) = parse_qs(urlsplit(path).query)["search"]
            found = [(i, t) for i, t in self.titles.items() if text in t]
            return 200, {"data": [{"id": i, "title": t} for i, t in found]}
        if path == "/api/session/active":
            return self.active
        if path.endswith(("/permission", "/form")):
            return self.waiting
        raise AssertionError((method, path))

    async def asked(self) -> CompactResult:
        return await self.compact.compact(self.session)


@pytest.fixture
def rig(tmp_path) -> Rig:
    return Rig(tmp_path)


async def test_its_own_conversation_is_compacted_once(rig: Rig) -> None:
    assert await rig.asked() == CompactResult(CompactOutcome.STARTED)
    assert rig.posted == [(f"/api/session/{rig.own}/compact", {})]


async def test_a_running_turn_is_not_cut_into(rig: Rig) -> None:
    rig.active = (200, {"data": {rig.own: {"type": "running"}}})
    assert await rig.asked() == BUSY
    assert rig.posted == []


async def test_a_subagent_that_works_on_is_not_cut_off_from_its_parent(rig: Rig) -> None:
    """Its parent is idle meanwhile, and reads its report when it comes."""
    rig.active = (200, {"data": {"ses_child": {"type": "running"}}})
    assert await rig.asked() == BUSY
    assert rig.posted == []


async def test_a_waiting_question_is_left_to_be_answered(rig: Rig) -> None:
    rig.waiting = (200, {"data": [{"id": "per_1", "sessionID": rig.own}]})
    assert await rig.asked() == BUSY
    assert rig.posted == []


@pytest.mark.parametrize("unread", ["active", "waiting"])
async def test_a_state_that_cannot_be_read_compacts_nothing(rig: Rig, unread: str) -> None:
    setattr(rig, unread, (500, None))
    assert await rig.asked() == CompactResult.unavailable("no_answer")
    assert rig.posted == []


@pytest.mark.parametrize("title", ["OpenCode", "OC | Something else", ""])
async def test_a_pane_that_left_the_conversation_compacts_nothing(rig: Rig, title: str) -> None:
    rig.pane = title
    assert await rig.asked() == CompactResult.unavailable("another_conversation")
    assert rig.posted == []


async def test_a_title_two_conversations_share_proves_nothing(rig: Rig) -> None:
    rig.titles["ses_other"] = "Fix the tabs"
    assert await rig.asked() == CompactResult.unavailable("ambiguous_title")
    assert rig.posted == []


async def test_a_session_nobody_has_written_to_has_nothing_to_compact(rig: Rig) -> None:
    rig.status = 404
    assert await rig.asked() == CompactResult.unavailable("no_conversation")
    assert rig.posted == []


async def test_no_server_is_unavailable(rig: Rig) -> None:
    rig.servers.running = False
    assert await rig.asked() == CompactResult.unavailable("no_server")


async def test_a_generation_without_servers_is_unavailable() -> None:
    async def pane_title(session_id):
        raise AssertionError("nothing to compare a title with")

    found = await OpenCodeCompact(None, pane_title).compact(SessionId.new())
    assert found == CompactResult.unavailable("no_server")


async def test_checks_that_do_not_end_compact_nothing(rig: Rig) -> None:
    rig.waits = 0.3
    assert await rig.asked() == CompactResult.unavailable("no_answer")
    assert rig.posted == []


@pytest.mark.parametrize("status", [404, 409])
async def test_a_server_that_refuses_compacted_nothing(rig: Rig, status: int) -> None:
    rig.reply = (status, None)
    assert await rig.asked() == CompactResult.unavailable("refused")


@pytest.mark.parametrize(
    "reply", [(0, None), (408, None), (500, None), (200, None), (200, {"data": {"id": "msg_1"}})]
)
async def test_a_post_with_no_clear_answer_is_unconfirmed_and_not_repeated(rig: Rig, reply) -> None:
    rig.reply = reply
    assert await rig.asked() == UNCONFIRMED
    assert len(rig.posted) == 1
