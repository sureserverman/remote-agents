"""OpenCode's last answer is the newest finished turn's words, of the conversation its pane shows.

The transport is faked; the facts are `docs/acceptance-last-answer.md`'s, measured on 2.6.7.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.last_answer import OpenCodeLastAnswer
from remote_agents.application.last_answer import READ_BOUND, LastAnswers
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.last_answer import AnswerState, LastAnswer

NONE = LastAnswer.without(AnswerState.NONE)
UNPROVEN = LastAnswer.without(AnswerState.UNPROVEN)
UNREACHABLE = LastAnswer.without(AnswerState.UNREACHABLE)


def says(*parts: str | dict, finish: str | None = "stop", error: str | None = None) -> dict:
    """One `assistant` message: a string is a part of text."""
    content = [{"type": "text", "text": p} if isinstance(p, str) else p for p in parts]
    message = {"type": "assistant", "content": content}
    if finish is not None:
        message["finish"] = finish
    if error is not None:
        message["error"] = {"type": error}
    return message


def tool(output: str) -> dict:
    return {"type": "tool", "name": "shell", "state": {"status": "completed", "output": output}}


USER, IDLE, SYNTHETIC = {"type": "user", "text": "Do it"}, {"type": "idle"}, {"type": "synthetic"}
THOUGHT = {"type": "reasoning", "text": "a private thought"}


class Servers:
    running = True

    async def address(self, session_id):
        return AgentServerAddress("http://127.0.0.1:9", "pw") if self.running else None

    async def conversation(self, session_id):
        return None


class Rig:
    """One session whose pane shows its own titled conversation; `messages` are the newest first."""

    def __init__(self, tmp_path) -> None:
        self.session = SessionId.new()
        self.own = opencode_session_id(str(self.session))
        self.titles = {self.own: "Fix the tabs"}
        self.pane = "OC | Fix the tabs"
        self.messages: list[dict] = []
        self.status = 200
        self.waits = 0.0
        self.asked: list[str] = []
        self.servers = Servers()

        async def call(method, path, body):
            assert (method, body) == ("GET", None), "reading an answer changed something"
            self.asked.append(path)
            await asyncio.sleep(self.waits)
            return self._answered(path)

        async def pane_title(session_id):
            assert session_id == self.session
            return self.pane

        control = OpenCodeControl(
            self.servers, tmp_path, api_factory=lambda address: OpenCodeApi(address, call=call)
        )
        self.reader = OpenCodeLastAnswer(control, pane_title)

    def _answered(self, path):
        url = urlsplit(path)
        asked = {name: value for name, (value,) in parse_qs(url.query).items()}
        if url.path == f"/api/session/{self.own}/message":
            if self.status != 200:
                return self.status, None
            assert ("order" in asked) is not ("cursor" in asked), "OpenCode refuses both"
            at, limit = int(asked.get("cursor", 0)), int(asked["limit"])
            after = str(at + limit) if at + limit < len(self.messages) else None
            return 200, {"data": self.messages[at : at + limit], "cursor": {"next": after}}
        if url.path == f"/api/session/{self.own}":
            return self.status, {"data": {"title": self.titles[self.own]}}
        if url.path == "/api/session":
            found = [(i, t) for i, t in self.titles.items() if asked["search"] in t]
            return 200, {"data": [{"id": i, "title": t} for i, t in found]}
        raise AssertionError(path)

    async def read(self) -> LastAnswer:
        return await self.reader.read(self.session)


@pytest.fixture
def rig(tmp_path) -> Rig:
    return Rig(tmp_path)


async def test_the_answer_is_the_closing_messages_words_alone(rig) -> None:
    rig.messages = [
        IDLE,
        says(THOUGHT, "All is done.", finish="stop"),
        says("I will look.", tool("a tool's output"), finish="tool-calls"),
        USER,
        IDLE,
        says("An older one."),
    ]
    assert await rig.read() == LastAnswer.of("All is done.")
    assert rig.asked[0] == f"/api/session/{rig.own}/message?limit=10&order=desc"


async def test_parts_of_one_message_are_joined_and_a_tools_output_is_left_out(rig) -> None:
    rig.messages = [IDLE, says("First.", THOUGHT, tool("a tool's output"), "Second."), USER]
    assert await rig.read() == LastAnswer.of("First.\n\nSecond.")


async def test_an_answer_cut_by_the_output_limit_is_put_together(rig) -> None:
    rig.messages = [
        IDLE,
        says(" third"),
        SYNTHETIC,
        says(" second", finish="length"),
        SYNTHETIC,
        says("first", finish="length"),
        says("I will look.", tool("x"), finish="tool-calls"),
        USER,
    ]
    assert await rig.read() == LastAnswer.of("first second third")


@pytest.mark.parametrize(
    "newest",
    [
        says("Half of", finish=None),
        says("Half of", finish="error", error="aborted"),
        says("Half of", finish="stop", error="aborted"),
        says("Half of", finish="content-filter", error="provider.content-filter"),
        says("Half of", finish="length"),
        says(finish="stop"),
        {"type": "shell"},
        {"type": "compaction", "status": "completed"},
    ],
)
async def test_a_turn_without_a_finished_answer_is_passed_over(rig, newest) -> None:
    rig.messages = [IDLE, newest, USER, IDLE, says("The last finished."), USER]
    assert await rig.read() == LastAnswer.of("The last finished.")


async def test_an_answer_behind_a_long_running_turn_is_found(rig) -> None:
    steps = [says("step", tool("x"), finish="tool-calls")] * 44
    rig.messages = [*steps, USER, IDLE, says(" end"), SYNTHETIC, says("The", finish="length"), USER]
    assert await rig.read() == LastAnswer.of("The end")


async def test_before_any_answer_there_is_none(rig) -> None:
    """A pane is titled `OpenCode` until its conversation has a title."""
    rig.pane = "OpenCode"
    assert await rig.read() == NONE
    rig.status = 404  # OpenCode creates the conversation at its first prompt
    assert await rig.read() == NONE
    rig.status, rig.pane, rig.messages = 200, "OC | Fix the tabs", [says("Half", finish=None), USER]
    assert await rig.read() == NONE


@pytest.mark.parametrize("pane", ["OC | Another task", "OpenCode", "user@host"])
async def test_a_pane_that_shows_another_conversation_is_not_answered_for(rig, pane) -> None:
    rig.messages = [IDLE, says("Of the one it left.")]
    rig.pane = pane
    assert await rig.read() == UNPROVEN


@pytest.mark.parametrize("status", [200, 404])
async def test_a_pane_that_left_an_empty_conversation_is_not_told_there_is_none(
    rig, status
) -> None:
    """Opened from the list right after the launch: that one may well hold an answer."""
    rig.status, rig.pane = status, "OC | Another task"
    assert await rig.read() == UNPROVEN


async def test_a_pane_that_could_show_either_of_two_is_not_answered_for(rig) -> None:
    rig.messages = [IDLE, says("Of one of them.")]
    rig.titles["ses_other"] = "Fix the tabs"
    assert await rig.read() == UNPROVEN


async def test_with_no_server_it_is_unreachable(rig) -> None:
    rig.servers.running = False
    assert await rig.read() == UNREACHABLE

    async def title(_session) -> str:
        return rig.pane

    assert await OpenCodeLastAnswer(None, title).read(rig.session) == UNREACHABLE


@pytest.mark.parametrize("status", [0, 400, 401, 500])
async def test_a_server_that_refuses_is_unreachable(rig, status) -> None:
    rig.status = status
    assert await rig.read() == UNREACHABLE


async def test_a_server_that_does_not_answer_is_unreachable_in_time(rig) -> None:
    profile = ProfileId("opencode")
    record = SessionRecord(
        rig.session,
        ProjectId("project"),
        profile,
        SessionDisplayIdentity("project", "opencode", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )

    class Store:
        async def get(self, _session):
            return record

    assert READ_BOUND <= 5
    rig.waits = 30
    began = time.monotonic()
    answers = LastAnswers(Store(), {profile: rig.reader}, bound=0.1)
    shown = await answers.read(rig.session, max_lines=5, max_bytes=50)
    assert shown.state is AnswerState.UNREACHABLE
    assert time.monotonic() - began < 5
