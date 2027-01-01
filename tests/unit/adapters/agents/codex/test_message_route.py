"""A Codex message is a turn started on the daemon, on the conversation its pane shows, once.

The daemon here answers as the real one was measured to
(`docs/acceptance-codex-message-route.md`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import AsyncIterator

import pytest
from codex_daemon import NOT_OFFERED, THREAD, TURN, ThreadsDaemon, _client, refused

from remote_agents.adapters.agents.codex import message_route
from remote_agents.adapters.agents.codex.message_route import CodexMessageRoute, takes_messages
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import RouteState, RouteUnusable
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

SESSION = SessionId.new()
OTHER = "01a2c474-ad9c-7b23-8448-0c935c535e88"
TOKEN = "0123456789abcdef0123456789abcdef"
SENT = PromptDelivery(PromptOutcome.SENT)
UNCONFIRMED = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


class _Pane:
    """What the service knows of the pane: the conversation it proved, and its title."""

    def __init__(self) -> None:
        self.proven: str | None = THREAD
        self.title = "Fix the tabs | project"

    async def present_conversation(self, session_id: SessionId) -> str | None:
        assert session_id == SESSION
        return self.proven

    async def pane_title(self, session_id: SessionId) -> str:
        assert session_id == SESSION
        return self.title


@pytest.fixture
def pane() -> _Pane:
    return _Pane()


@pytest.fixture
async def daemon() -> AsyncIterator[ThreadsDaemon]:
    async with ThreadsDaemon() as daemon:
        daemon.thread()
        yield daemon


def _route(daemon: ThreadsDaemon, pane: _Pane, *, timeout: float = 5.0) -> CodexMessageRoute:
    client, _ = _client(daemon.path, timeout=timeout)
    return CodexMessageRoute(client, pane.present_conversation, pane.pane_title)


async def _is_pasted(daemon: ThreadsDaemon, pane: _Pane, reason: str) -> None:
    """Closed for `reason`, asked before a message or with one in hand, and nothing is sent."""
    route = _route(daemon, pane)
    assert await route.ready(SESSION) == RouteState.unavailable(reason)
    with pytest.raises(RouteUnusable, match=reason):
        await route.send(SESSION, "hello", token=TOKEN)
    assert daemon.started == []


async def test_a_message_is_one_turn_on_the_proven_conversation(daemon, pane) -> None:
    route = _route(daemon, pane)
    assert await route.ready(SESSION) == RouteState.ready()
    assert daemon.started == [], "asking whether it is ready sent something"

    assert await route.send(SESSION, "hello\nthere", token=TOKEN) == SENT

    # The whole request: a model, a sandbox or an approval policy here would replace what the
    # owner chose, for every later turn too.
    assert daemon.started == [
        {
            "threadId": THREAD,
            "input": [{"type": "text", "text": "hello\nthere"}],
            "clientUserMessageId": TOKEN,
        }
    ]


async def test_a_conversation_its_pane_has_not_proven_gets_nothing(daemon, pane) -> None:
    """`present_conversation` is None for one still pending and for one refused."""
    pane.proven = None
    await _is_pasted(daemon, pane, "no_conversation")
    assert daemon.connections == 0


async def test_a_conversation_the_daemon_has_let_go_gets_nothing(daemon, pane) -> None:
    del daemon.threads[THREAD]
    await _is_pasted(daemon, pane, "not_loaded")


async def test_with_no_daemon_the_message_is_pasted(daemon, pane) -> None:
    daemon.path.unlink()
    await _is_pasted(daemon, pane, "no_daemon")


async def test_a_conversation_nobody_has_written_to_is_addressed(daemon, pane) -> None:
    daemon.thread(name=None)
    pane.title = "project"
    route = _route(daemon, pane)
    assert await route.ready(SESSION) == RouteState.ready()
    assert await route.send(SESSION, "hello", token=TOKEN) == SENT


# --- a pane that has left its proven conversation ---------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "project",  # just after `/new`
        "Another task | project",  # just after `/resume`
        "Fix the tabs | and more | project",
        "Fix | project",
        "Fix ... | project",  # a whole name, not a cut one
        "Fix the tabs | elsewhere",
        "",
        "user@host",
    ],
)
async def test_a_pane_that_shows_another_conversation_is_pasted_into(daemon, pane, title) -> None:
    pane.title = title
    await _is_pasted(daemon, pane, "another_conversation")


async def test_a_pane_whose_titles_are_off_proves_nothing_of_a_new_conversation(
    daemon, pane
) -> None:
    daemon.thread(name=None)
    pane.title = "user@host"
    await _is_pasted(daemon, pane, "another_conversation")


@pytest.mark.parametrize("name", ["Fix the tabs", None])
async def test_two_conversations_that_read_the_same_are_not_told_apart(daemon, pane, name) -> None:
    """After `/new` from one nobody wrote to, or `/resume` to one of the same name."""
    daemon.thread(name=name)
    daemon.thread(OTHER, name=name)
    pane.title = "project" if name is None else f"{name} | project"
    await _is_pasted(daemon, pane, "ambiguous_title")


@pytest.mark.parametrize(
    "other", [{"ephemeral": True}, {"parentThreadId": THREAD}, {"name": "Fix"}]
)
async def test_a_thread_this_pane_cannot_show_does_not_count(daemon, pane, other) -> None:
    daemon.thread(OTHER, **other)
    assert await _route(daemon, pane).send(SESSION, "hello", token=TOKEN) == SENT


async def test_a_conversation_of_another_folder_can_be_resumed_into_this_pane(daemon, pane) -> None:
    """Codex asks which folder to use, and with this one the title is the same."""
    daemon.thread(OTHER, cwd="/dev/elsewhere")
    await _is_pasted(daemon, pane, "ambiguous_title")


async def test_a_new_conversation_of_another_folder_cannot(daemon, pane) -> None:
    """Or every fresh session would be pasted into while another one is open."""
    daemon.thread(name=None)
    daemon.thread(OTHER, name=None, cwd="/dev/elsewhere")
    pane.title = "project"
    assert await _route(daemon, pane).ready(SESSION) == RouteState.ready()


@pytest.mark.parametrize("name", [None, "Fix the tabs"])
@pytest.mark.parametrize(
    ("root", "drawn"),
    [("workspace", "workspace"), ("a-very-long-project-folder-name", "a-very-long-project-f...")],
)
async def test_the_project_is_the_checkout_a_folder_is_in(
    daemon, pane, tmp_path, name, root, drawn
) -> None:
    (tmp_path / root / ".git").mkdir(parents=True)
    daemon.thread(name=name, cwd=str(tmp_path / root / "deep" / "down"))
    pane.title = drawn if name is None else f"{name} | {drawn}"
    assert await _route(daemon, pane).ready(SESSION) == RouteState.ready()


async def test_the_thread_is_read_last_right_before_the_turn(daemon, pane) -> None:
    """So that a turn that starts while the others are read is seen."""
    daemon.thread(OTHER, name="Another task")
    await _route(daemon, pane).send(SESSION, "hello", token=TOKEN)

    *_, read, turn = [m for m in daemon.received if "id" in m]
    assert (read["method"], read["params"]["threadId"]) == ("thread/read", THREAD)
    assert turn["method"] == "turn/start"


async def test_a_thread_let_go_while_the_others_are_read_does_not_count(
    daemon, pane, monkeypatch
) -> None:
    answered = daemon.answer

    def with_one_gone(message):
        if message.get("method") == "thread/loaded/list":
            return ({"id": message["id"], "result": {"data": [OTHER, THREAD]}},)
        return answered(message)

    monkeypatch.setattr(daemon, "answer", with_one_gone)
    assert await _route(daemon, pane).ready(SESSION) == RouteState.ready()


async def test_a_list_with_more_to_show_tells_nothing_apart(daemon, pane, monkeypatch) -> None:
    answered = daemon.answer

    def cut_short(message):
        if message.get("method") == "thread/loaded/list":
            return ({"id": message["id"], "result": {"data": [THREAD], "nextCursor": "more"}},)
        return answered(message)

    monkeypatch.setattr(daemon, "answer", cut_short)
    await _is_pasted(daemon, pane, "ambiguous_title")


LONG = "word " * 30 + "END"


@pytest.mark.parametrize(
    ("name", "title"),
    [
        (LONG, "word word word word word word word word word ... | project"),
        ("tab\there  two", "tab here two | project"),
        ("a | b", "a | b | project"),
    ],
)
async def test_a_name_is_known_as_the_pane_draws_it(daemon, pane, name, title) -> None:
    daemon.thread(name=name)
    pane.title = title
    assert await _route(daemon, pane).ready(SESSION) == RouteState.ready()


async def test_another_long_name_is_not_this_one(daemon, pane) -> None:
    daemon.thread(name=LONG)
    pane.title = "other other other other other other other oth... | project"
    await _is_pasted(daemon, pane, "another_conversation")


async def test_a_drive_that_does_not_answer_holds_nothing_but_the_route(
    daemon, pane, monkeypatch
) -> None:
    """The folder of any loaded conversation is looked at, and the service shares this loop."""
    released = threading.Event()
    monkeypatch.setattr(message_route.os.path, "lexists", lambda _path: released.wait(5))
    try:
        started = time.monotonic()
        state = await _route(daemon, pane, timeout=0.3).ready(SESSION)
        assert time.monotonic() - started < 2
    finally:
        released.set()
    assert state == RouteState.unavailable("no_daemon")


# --- a turn is running ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flags", "title", "reason"),
    [
        ([], "⠇ Fix the tabs | project", PromptReason.BUSY),
        (["waitingOnApproval"], "[ . ] Action Required | Fix the tabs | project", "dialog"),
        (["waitingOnUserInput"], "Fix the tabs | project", PromptReason.DIALOG),
    ],
)
async def test_a_running_turn_is_never_joined(daemon, pane, flags, title, reason) -> None:
    """The daemon would take the message into the turn that runs."""
    daemon.thread(status={"type": "active", "activeFlags": flags})
    pane.title = title
    route = _route(daemon, pane)

    assert await route.ready(SESSION) == RouteState.ready(), "it is the send's to refuse"
    assert await route.send(SESSION, "hello", token=TOKEN) == PromptDelivery(
        PromptOutcome.REFUSED, PromptReason(reason)
    )
    assert daemon.started == []


def _refused(reason: PromptReason) -> PromptDelivery:
    return PromptDelivery(PromptOutcome.REFUSED, reason)


@pytest.fixture
def working(daemon) -> ThreadsDaemon:
    daemon.thread(status={"type": "active", "activeFlags": []})
    return daemon


async def test_a_message_is_steered_into_the_turn_that_was_seen_running(working, pane) -> None:
    pane.title = "⠇ Fix the tabs | project"
    route = _route(working, pane)
    assert route.steers

    assert await route.steer(SESSION, "hello\nthere", token=TOKEN) == SENT

    # Without the turn's id the message could land in a later turn.
    assert working.steered == [
        {
            "threadId": THREAD,
            "input": [{"type": "text", "text": "hello\nthere"}],
            "clientUserMessageId": TOKEN,
            "expectedTurnId": TURN,
        }
    ]
    assert working.started == []


async def test_an_idle_thread_has_nothing_to_steer(daemon, pane) -> None:
    assert await _route(daemon, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.NO_TURN
    )
    assert daemon.steered == []


@pytest.mark.parametrize("flag", ["waitingOnApproval", "waitingOnUserInput"])
async def test_a_turn_that_asks_something_is_not_steered(daemon, pane, flag) -> None:
    """The daemon would take the message, and the model would read it with the answer."""
    daemon.thread(status={"type": "active", "activeFlags": [flag]})
    assert await _route(daemon, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.DIALOG
    )
    assert daemon.steered == []


async def test_a_pane_that_draws_a_question_is_not_steered(working, pane) -> None:
    """A sub-agent's: the pane asks it, and the thread itself waits on nothing."""
    pane.title = "[ . ] Action Required | Fix the tabs | project"
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.DIALOG
    )
    assert working.steered == []


@pytest.mark.parametrize(
    ("turn", "reason"),
    [
        # A `!` command of the owner's: the daemon takes the message, and no model hears it.
        ({"items": []}, PromptReason.BUSY),
        ({"items": [{"type": "commandExecution"}]}, PromptReason.BUSY),
        # The turn ended after the thread was read.
        ({"status": "completed"}, PromptReason.NO_TURN),
    ],
)
async def test_only_a_turn_that_holds_the_owner_s_message_is_steered(
    working, pane, turn, reason
) -> None:
    working.turn |= turn
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(reason)
    assert working.steered == []


async def test_a_turn_that_ends_before_the_steer_arrives_took_nothing(working, pane) -> None:
    working.before_a_steer = lambda: working.thread(status={"type": "idle"})
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.NO_TURN
    )
    assert len(working.steered) == 1


async def test_a_message_for_a_turn_that_gave_way_to_another_is_not_sent(working, pane) -> None:
    def another() -> None:
        working.turn["id"] = "01a2c694-70f1-74e2-8e2d-f0781f112ce6"

    working.before_a_steer = another
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.BUSY
    )
    assert len(working.steered) == 1


async def test_a_compaction_takes_no_message(working, pane) -> None:
    working.how = refused("cannot steer a compact turn")
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.BUSY
    )


@pytest.mark.parametrize("how", ["other", "lost"])
async def test_a_steer_whose_answer_proves_nothing_is_unconfirmed(working, pane, how) -> None:
    working.how = how
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == UNCONFIRMED
    assert len(working.steered) == 1


async def test_a_refused_steer_whose_thread_cannot_be_read_again_still_sent_nothing(
    working, pane
) -> None:
    working.how = refused("no active turn to steer")
    working.before_a_steer = lambda: working.thread(status=None)
    assert await _route(working, pane).steer(SESSION, "hello", token=TOKEN) == _refused(
        PromptReason.BUSY
    )


@pytest.mark.parametrize("title", ["project", "Another task | project"])
async def test_a_pane_that_shows_another_conversation_steers_nothing(working, pane, title) -> None:
    pane.title = title
    with pytest.raises(RouteUnusable, match="another_conversation"):
        await _route(working, pane).steer(SESSION, "hello", token=TOKEN)
    assert working.steered == []


async def test_a_daemon_without_steer_still_takes_messages(working, pane, monkeypatch) -> None:
    async def server_identity() -> str:
        return "daemon-A"

    route = _route(working, pane)
    monkeypatch.setattr(route._daemon, "server_identity", server_identity)
    working.how = refused("Invalid request: unknown variant `turn/steer`, expected one of `x`")
    for _ in range(2):
        with pytest.raises(RouteUnusable, match="offer"):
            await route.steer(SESSION, "hello", token=TOKEN)
    assert len(working.steered) == 1, "the method was tried again"

    working.how = "taken"
    working.thread(status={"type": "idle"})
    assert await route.ready(SESSION) == RouteState.ready()
    assert await route.send(SESSION, "hello", token=TOKEN) == SENT


async def test_a_turn_that_failed_is_over(daemon, pane) -> None:
    daemon.thread(status={"type": "systemError"})
    assert await _route(daemon, pane).send(SESSION, "hello", token=TOKEN) == SENT


# --- what the daemon answers ------------------------------------------------------------------


@pytest.mark.parametrize("how", ["other", "lost"])
async def test_an_answer_that_proves_nothing_is_unconfirmed(daemon, pane, how) -> None:
    daemon.how = how
    assert await _route(daemon, pane).send(SESSION, "hello", token=TOKEN) == UNCONFIRMED
    assert len(daemon.started) == 1


async def test_no_answer_in_time_is_unconfirmed(daemon, pane, monkeypatch) -> None:
    answered = daemon.answer
    monkeypatch.setattr(
        daemon, "answer", lambda m: () if m.get("method") == "turn/start" else answered(m)
    )
    route = _route(daemon, pane, timeout=0.5)
    assert await route.send(SESSION, "hello", token=TOKEN) == UNCONFIRMED
    assert len(daemon.started) == 1


@pytest.mark.parametrize(
    "error",
    [
        NOT_OFFERED,
        {"code": -32602, "message": "missing field `model`"},
        {"code": -32600, "message": f"thread not found: {THREAD}"},
    ],
)
async def test_an_error_means_no_turn_was_started_so_the_message_is_pasted(
    daemon, pane, error
) -> None:
    daemon.how = error
    with pytest.raises(RouteUnusable, match="daemon|offer"):
        await _route(daemon, pane).send(SESSION, "hello", token=TOKEN)
    assert len(daemon.started) == 1, "it is asked once"


@pytest.mark.parametrize("strange", [{"status": None}, {"name": 3}, {"cwd": None}])
async def test_a_thread_that_reads_strangely_gets_nothing(daemon, pane, strange) -> None:
    daemon.thread(**strange)
    await _is_pasted(daemon, pane, "no_daemon")


async def test_a_pane_whose_title_cannot_be_read_gets_nothing(daemon, pane) -> None:
    async def gone(session_id: SessionId) -> str:
        raise RuntimeError("no such pane")

    pane.pane_title = gone
    with pytest.raises(RouteUnusable):
        await _route(daemon, pane).send(SESSION, "hello", token=TOKEN)
    assert daemon.started == []


# --- a daemon without the method --------------------------------------------------------------


async def test_a_daemon_without_the_method_is_asked_once(daemon, pane, monkeypatch) -> None:
    running = ["daemon-A"]

    async def server_identity() -> str:
        return running[0]

    route = _route(daemon, pane)
    monkeypatch.setattr(route._daemon, "server_identity", server_identity)
    daemon.how = NOT_OFFERED
    with pytest.raises(RouteUnusable, match="offer"):
        await route.send(SESSION, "hello", token=TOKEN)

    assert await route.ready(SESSION) == RouteState.unavailable("not_offered")
    with pytest.raises(RouteUnusable, match="not_offered"):
        await route.send(SESSION, "again", token=TOKEN)
    assert len(daemon.started) == 1, "the method was tried again"

    # Another daemon, as after an update of Codex, is asked afresh.
    running[0], daemon.how = "daemon-B", "taken"
    assert await route.ready(SESSION) == RouteState.ready()
    assert await route.send(SESSION, "hello", token=TOKEN) == SENT


@pytest.mark.parametrize(
    ("way", "method", "asked"), [("send", "start", "started"), ("steer", "steer", "steered")]
)
async def test_a_daemon_nobody_can_name_is_asked_again_at_the_next_message(
    daemon, pane, monkeypatch, way, method, asked
) -> None:
    """Its record cannot be read, so the next one may be another daemon, which has the method."""

    async def server_identity() -> None:
        return None

    route = _route(daemon, pane)
    monkeypatch.setattr(route._daemon, "server_identity", server_identity)
    if way == "steer":
        daemon.thread(status={"type": "active", "activeFlags": []})
    daemon.how = refused(f"Invalid request: unknown variant `turn/{method}`, expected one of `x`")
    for tries in (1, 2):
        with pytest.raises(RouteUnusable, match="offer"):
            await getattr(route, way)(SESSION, "hello", token=TOKEN)
        assert len(getattr(daemon, asked)) == tries, "the daemon was not asked again"
        assert await route.ready(SESSION) == RouteState.ready()

    daemon.how = "taken"
    assert await getattr(route, way)(SESSION, "hello", token=TOKEN) == SENT
    assert len(getattr(daemon, asked)) == 3


async def test_any_other_error_does_not_turn_the_route_off(daemon, pane, monkeypatch) -> None:
    async def server_identity() -> str:
        return "daemon-A"

    route = _route(daemon, pane)
    monkeypatch.setattr(route._daemon, "server_identity", server_identity)
    daemon.how = {"code": -32603, "message": "internal error"}
    with pytest.raises(RouteUnusable):
        await route.send(SESSION, "hello", token=TOKEN)

    daemon.how = "taken"
    assert await route.ready(SESSION) == RouteState.ready()


async def test_the_daemon_says_whether_it_takes_messages_and_starts_nothing(daemon) -> None:
    """What `doctor` asks: it runs apart from the service, so it cannot read what a route found."""
    client, _ = _client(daemon.path)
    assert await takes_messages(client) is True
    assert [message["params"] for message in daemon.received if "turn" in message["method"]] == [{}]

    daemon.how = NOT_OFFERED
    assert await takes_messages(client) is False
    daemon.path.unlink()
    assert await takes_messages(client) is None, "no daemon says nothing about the method"
