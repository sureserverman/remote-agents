"""OpenCode's own way in for a message: a prompt posted to the server its session runs on.

The transport is faked. The facts are `docs/acceptance-opencode-message-route.md`'s, measured on
2.6.7: above all, a pane can leave the conversation its session was launched on, and a prompt
posted then runs where nobody sees it.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.message_route import OpenCodeMessageRoute
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

LONG = "A long title with several words in it so that whatever cuts a terminal title has work"


class Servers:
    def __init__(self) -> None:
        self.running, self.recorded = True, None

    async def address(self, session_id):
        return AgentServerAddress("http://127.0.0.1:9", "pw") if self.running else None

    async def conversation(self, session_id):
        return self.recorded


class Rig:
    """One idle session whose pane shows its own titled conversation."""

    def __init__(self, tmp_path) -> None:
        self.session = SessionId.new()
        self.own = opencode_session_id(str(self.session))
        self.titles: dict[str, str | None] = {self.own: "Fix the tabs"}
        self.pane = "OC | Fix the tabs\n"
        self.status = 200
        self.active: tuple[int, object] = (200, {"data": {}})
        self.asked: list[str] = []
        self.posted: list[tuple[str, dict]] = []
        self.reply = None
        self.search = lambda text: [t for t in self.titles if text in (self.titles[t] or "")]
        self.servers = Servers()

        async def call(method, path, body):
            return self._answered(method, path, body)

        control = OpenCodeControl(
            self.servers, tmp_path, api_factory=lambda address: OpenCodeApi(address, call=call)
        )

        async def pane_title(session_id):
            assert session_id == self.session
            return self.pane

        self.route = OpenCodeMessageRoute(control, pane_title)

    def _answered(self, method, path, body):
        if method == "POST":
            self.posted.append((path, body))
            item = {"id": body["id"], "sessionID": self.own, "payload": {"text": body["text"]}}
            return self.reply or (200, {"data": item})
        if path == f"/api/session/{self.own}":
            return self.status, {"data": {"id": self.own, "title": self.titles[self.own]}}
        if path.startswith("/api/session?"):
            (text,) = parse_qs(urlsplit(path).query)["search"]
            return 200, {"data": [{"id": i, "title": self.titles[i]} for i in self.search(text)]}
        if path == "/api/session/active":
            return self.active
        if path.endswith(("/permission", "/form")):
            return 200, {"data": self.asked if path.endswith("/permission") else []}
        raise AssertionError((method, path))

    async def why_not(self) -> str | None:
        state = await self.route.ready(self.session)
        assert state.is_ready is (state.reason is None)
        return state.reason


@pytest.fixture
def rig(tmp_path) -> Rig:
    return Rig(tmp_path)


async def test_a_pane_that_shows_its_own_conversation_is_ready(rig: Rig) -> None:
    assert await rig.why_not() is None
    assert rig.posted == []


async def test_no_server_is_unavailable(rig: Rig) -> None:
    rig.servers.running = False
    assert await rig.why_not() == "no_server"


async def test_a_generation_without_servers_is_unavailable() -> None:
    async def pane_title(session_id):
        raise AssertionError("nothing to compare a title with")

    route = OpenCodeMessageRoute(None, pane_title)
    assert (await route.ready(SessionId.new())).reason == "no_server"


@pytest.mark.parametrize(("status", "why"), [(404, "no_conversation"), (0, "no_answer")])
async def test_a_conversation_the_server_cannot_show_is_unavailable(rig, status, why) -> None:
    """404 is a session that never had a prompt: OpenCode creates it at the first one."""
    rig.status = status
    assert await rig.why_not() == why


@pytest.mark.parametrize("title", ["OpenCode", "OC | Something else", "OC | Fix", ""])
async def test_a_pane_that_left_the_conversation_is_unavailable(rig: Rig, title) -> None:
    """After `/new` the launch record still names the first conversation. A prompt posted there
    ran, and the pane drew nothing of it."""
    rig.pane = title
    assert await rig.why_not() == "another_conversation"


async def test_an_untitled_conversation_cannot_be_told_from_an_empty_pane(rig: Rig) -> None:
    rig.titles[rig.own], rig.pane = None, "OpenCode"
    assert await rig.why_not() == "another_conversation"


async def test_a_long_title_is_matched_by_the_part_the_pane_shows(rig: Rig) -> None:
    rig.titles[rig.own], rig.pane = LONG, f"OC | {LONG[:37]}…"
    assert await rig.why_not() is None
    rig.pane = f"OC | {LONG[:30]} another…"
    assert await rig.why_not() == "another_conversation"


async def test_a_tab_in_a_title_is_drawn_as_a_space(rig: Rig) -> None:
    rig.titles[rig.own], rig.pane = "Fix  the\ttabs", "OC | Fix  the tabs"
    assert await rig.why_not() is None


async def test_a_short_title_ending_in_an_ellipsis_matches_only_itself(rig: Rig) -> None:
    rig.pane = "OC | Fix…"
    assert await rig.why_not() == "another_conversation"


async def test_a_title_two_conversations_share_proves_nothing(rig: Rig) -> None:
    rig.titles["ses_other"] = "Fix the tabs"
    assert await rig.why_not() == "ambiguous_title"


async def test_two_long_titles_that_are_cut_alike_prove_nothing(rig: Rig) -> None:
    rig.titles = {rig.own: LONG, "ses_other": LONG[:50] + " differently"}
    rig.pane = f"OC | {LONG[:37]}…"
    assert await rig.why_not() == "ambiguous_title"


async def test_another_title_that_only_begins_alike_is_no_match(rig: Rig) -> None:
    rig.titles["ses_other"] = "Fix the tabs again"
    assert await rig.why_not() is None


@pytest.mark.parametrize("found", [[], ["ses_other"]])
async def test_a_search_that_misses_this_conversation_proves_nothing(rig: Rig, found) -> None:
    rig.search = lambda text: found
    rig.titles["ses_other"] = "Unrelated"
    assert await rig.why_not() == "ambiguous_title"


async def test_a_full_page_of_matches_proves_nothing(rig: Rig) -> None:
    rig.titles |= {f"ses_{n}": f"Fix the tabs {n}" for n in range(99)}
    assert await rig.why_not() == "ambiguous_title"


async def test_a_message_is_posted_once_under_its_token(rig: Rig) -> None:
    delivery = await rig.route.send(rig.session, "one\ntwo", token="abc")

    assert delivery == PromptDelivery(PromptOutcome.SENT)
    assert rig.posted == [
        (
            f"/api/session/{rig.own}/prompt",
            {"id": "msg_abc", "text": "one\ntwo", "delivery": "queue"},
        )
    ]


async def test_a_session_whose_state_cannot_be_read_is_still_posted_to(rig: Rig) -> None:
    """OpenCode holds a message that meets a running turn, so not knowing harms nothing."""
    rig.active = (500, None)
    delivery = await rig.route.send(rig.session, "hello", token="abc")
    assert delivery == PromptDelivery(PromptOutcome.SENT)


async def test_a_server_gone_before_the_post_refuses(rig: Rig) -> None:
    rig.servers.running = False
    delivery = await rig.route.send(rig.session, "hello", token="abc")
    assert delivery == PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
    assert rig.posted == []


@pytest.mark.parametrize(
    "reply",
    [
        (0, None),
        (400, None),
        (404, None),
        (500, {"data": {"id": "msg_abc"}}),
        (200, None),
        (200, {"data": []}),
        (200, {"data": {"id": "msg_abc", "sessionID": "ses_other"}}),
        (200, {"data": {"id": "msg_other", "sessionID": "OWN"}}),
    ],
)
async def test_an_answer_that_does_not_name_the_message_is_unconfirmed(rig: Rig, reply) -> None:
    status, document = reply
    if document and isinstance(document["data"], dict) and "sessionID" in document["data"]:
        named = document["data"]["sessionID"].replace("OWN", rig.own)
        document = {"data": document["data"] | {"sessionID": named}}
    rig.reply = (status, document)

    delivery = await rig.route.send(rig.session, "hello", token="abc")

    assert delivery == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
    assert len(rig.posted) == 1


async def test_another_message_kept_under_the_same_id_is_unconfirmed(rig: Rig) -> None:
    """OpenCode answers a used id with its first message, and never runs the second."""
    item = {"id": "msg_abc", "sessionID": rig.own, "payload": {"text": "an earlier one"}}
    rig.reply = (200, {"data": item})

    delivery = await rig.route.send(rig.session, "hello", token="abc")

    assert delivery == PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
