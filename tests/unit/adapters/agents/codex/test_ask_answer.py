"""Codex's approval is answered on the daemon, by the request the owner was shown (Task 2.3)."""

from __future__ import annotations

import json
from os.path import realpath

import pytest
from codex_ask import (
    ADDED,
    ASK,
    EDIT_ASK,
    FOLDER,
    GRANT_ASK,
    QUESTION_ASK,
    QUESTIONS,
    WAITING_FOR_WORDS,
    AskingDaemon,
    asking,
    codex_answers,
    editing,
    questions,
)
from codex_daemon import THREAD, _client

from remote_agents.adapters.agents.codex import ask_answer
from remote_agents.adapters.agents.codex.ask_answer import CodexAskAnswers
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PermissionAnswer,
    Touch,
    TouchKind,
)
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable

SESSION = SessionId.new()


@pytest.fixture(autouse=True)
def _soon(monkeypatch) -> None:
    monkeypatch.setattr(ask_answer, "_REPLAY_SECONDS", 0.3)


@pytest.mark.parametrize(
    ("answer", "decision"),
    ((PermissionAnswer.ONCE, "accept"), (PermissionAnswer.REJECT, "decline")),
)
@pytest.mark.parametrize("first", (False, True), ids=("after the resume", "before its reply"))
async def test_the_owners_press_answers_the_request_that_was_shown(answer, decision, first) -> None:
    async with AskingDaemon(ASK, first=first) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        assert ask.resources == (
            "in /home/user/project",
            "Reason: Copy one file?",
            ASK["params"]["command"],
        )
        assert daemon.replies == [], "reading an ask answers nothing"
        said = await codex.answer_permission(SESSION, ask.request_id, answer, expected=ask)
        assert said is AskDelivery.TAKEN
        assert daemon.replies == [{"id": 3, "result": {"decision": decision}}]
        resumed = [m["params"] for m in daemon.received if m.get("method") == "thread/resume"]
        assert resumed == [{"threadId": THREAD, "excludeTurns": True}] * 2, "nothing is overridden"


async def test_no_line_of_a_command_or_a_reason_passes_for_another_part() -> None:
    """The folder is first, the reason keeps to one line, and all the rest is the command."""
    asked = asking(command="rm -r x\nin /home/user/safe", reason="retry\nwithout  sandbox?")
    async with AskingDaemon(asked) as daemon:
        ask = await codex_answers(daemon).pending_permission(SESSION)
        assert ask.resources == (
            "in /home/user/project",
            "Reason: retry without sandbox?",
            "rm -r x\nin /home/user/safe",
        )
        daemon.asks = [asking(reason=None)]
        ask = await codex_answers(daemon).pending_permission(SESSION)
        assert ask.resources == ("in /home/user/project", ASK["params"]["command"])


@pytest.mark.parametrize("first", (False, True), ids=("after the resume", "before its reply"))
async def test_an_answer_already_given_in_the_pane_is_not_answered_again(first) -> None:
    """Codex sends the ask and says it is over; that closing must not be read as our answer's."""
    async with AskingDaemon(ASK, first=first) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        over = {"threadId": THREAD, "requestId": ASK["id"]}
        # Another ask of the same thread is still open, so its status says nothing of this one.
        daemon.closed = ({"method": "serverRequest/resolved", "params": over},)
        said = await codex.answer_permission(
            SESSION, ask.request_id, PermissionAnswer.REJECT, expected=ask
        )
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


async def test_a_thread_that_stopped_waiting_gets_no_reply() -> None:
    async with AskingDaemon(ASK) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        daemon.waits_until = daemon.reads + 2
        said = await codex.answer_permission(
            SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


async def test_an_ask_answered_between_the_look_and_the_resume_is_none() -> None:
    async with AskingDaemon() as daemon:
        daemon.waits_until = 2
        assert await codex_answers(daemon).pending_permission(SESSION) is None


async def test_a_thread_nobody_can_name_is_unreadable_and_gets_no_reply() -> None:
    async with AskingDaemon(ASK) as daemon:
        ask = await codex_answers(daemon).pending_permission(SESSION)

        async def broken(_session):
            raise RuntimeError("the store is closed")

        codex = CodexAskAnswers(_client(daemon.path)[0], broken)
        with pytest.raises(AskUnreadable):
            await codex.pending_permission(SESSION)
        with pytest.raises(AskUnreadable):
            await codex.answer_permission(
                SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
            )
        assert daemon.replies == []


async def test_always_is_not_sent() -> None:
    async with AskingDaemon(ASK) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        said = await codex.answer_permission(
            SESSION, ask.request_id, PermissionAnswer.ALWAYS, expected=ask
        )
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


async def test_a_request_sent_again_is_the_same_ask_and_a_later_one_is_not() -> None:
    async with AskingDaemon(ASK) as daemon:
        codex = codex_answers(daemon)
        first = await codex.pending_permission(SESSION)
        assert await codex.pending_permission(SESSION) == first
        daemon.asks = [asking(itemId="c2", startedAtMs=1798007836999)]
        later = await codex.pending_permission(SESSION)
        assert later.resources == first.resources and later.generation != first.generation


@pytest.mark.parametrize(
    "now",
    (
        asking(command="/bin/bash -lc 'rm -r /'"),
        asking(cwd="/"),
        {**ASK, "id": 4},
        asking(itemId="c2"),
    ),
    ids=("another command", "another folder", "another id", "another item"),
)
async def test_a_request_the_owner_was_not_shown_gets_no_reply(now) -> None:
    async with AskingDaemon(ASK) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        daemon.asks = [now, ASK]
        said = await codex.answer_permission(
            SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


OTHER_REQUESTS = (
    {**ASK, "method": "item/somethingNew/requestApproval"},
    asking(kind="network"),
    asking(networkApprovalContext={"host": "example.invalid", "protocol": "https"}),
    asking(additionalPermissions={"network": {"enabled": True}}),
    asking(somethingNew={"root": True}),
    asking(command=None),
    asking(reason={"text": "sandbox"}),
    asking(cwd=None),
    asking(cwd="/p\nReason: list files\nls -la"),
    asking(environmentId="another-machine"),
    asking(availableDecisions=["cancel"]),
)


@pytest.mark.parametrize("asked", OTHER_REQUESTS, ids=range(len(OTHER_REQUESTS)))
async def test_a_request_that_is_more_than_one_command_is_left_to_the_pane(asked) -> None:
    async with AskingDaemon(asked, ASK) as daemon:
        assert await codex_answers(daemon).pending_permission(SESSION) is None
        assert daemon.replies == []


ONCE, REJECT = PermissionAnswer.ONCE, PermissionAnswer.REJECT


async def _press(daemon, answer) -> tuple[object, AskDelivery]:
    codex = codex_answers(daemon)
    ask = await codex.pending_permission(SESSION)
    assert ask is not None and daemon.replies == []
    return ask, await codex.answer_permission(SESSION, ask.request_id, answer, expected=ask)


@pytest.mark.parametrize(("answer", "decision"), ((ONCE, "accept"), (REJECT, "decline")))
async def test_a_file_edit_is_shown_as_its_files_and_answered_for_this_one_edit(
    answer, decision
) -> None:
    changes = (
        ADDED,
        {"path": f"{FOLDER}/a.py", "kind": {"type": "delete"}, "diff": "gone\n"},
        {
            "path": f"{FOLDER}/b.py",
            "kind": {"type": "update", "move_path": None},
            "diff": "@@ -1,3 +1,3 @@\n one\n-two\n+2\n three\n",
        },
        {
            "path": f"{FOLDER}/c.py",
            "kind": {"type": "update", "move_path": "/elsewhere/c.py"},
            "diff": "@@ -1 +1 @@\n-b\n+c\n\n\nMoved to: /elsewhere/c.py",
        },
        {"path": "/etc/hosts", "kind": {"type": "add"}, "diff": "x"},
    )
    async with AskingDaemon(editing(*changes), EDIT_ASK) as daemon:
        ask, said = await _press(daemon, answer)
        assert ask.action == "File edit" and ask.resources == ()
        assert ask.touches == (
            Touch(TouchKind.ADD, ".git/z.txt", added=2),
            Touch(TouchKind.DELETE, "a.py", removed=1),
            Touch(TouchKind.CHANGE, "b.py", added=1, removed=1),
            Touch(
                TouchKind.MOVE,
                "c.py",
                moved_to="/elsewhere/c.py",
                outside=True,
                added=1,
                removed=1,
            ),
            Touch(TouchKind.ADD, realpath("/etc/hosts"), outside=True, replaces=True, added=1),
        )
        assert said is AskDelivery.TAKEN
        assert daemon.replies == [{"id": 0, "result": {"decision": decision}}]


async def test_a_way_out_of_the_folder_is_marked_by_where_it_ends(tmp_path) -> None:
    """By the disk and not by its name: a link in the folder may lead out of it."""
    folder, away = tmp_path / "project", tmp_path / "away"
    (folder / "sub").mkdir(parents=True)
    away.mkdir()
    (folder / "link").symlink_to(away)
    paths = ("link/x", "sub/../../away/y", "sub/../z", "sub/z")
    changes = [ADDED | {"path": f"{folder}/{path}"} for path in paths]
    async with AskingDaemon(editing(*changes), EDIT_ASK, folder=str(folder)) as daemon:
        ask = await codex_answers(daemon).pending_permission(SESSION)
    assert [(touch.path, touch.outside) for touch in ask.touches] == [
        (f"{away}/x", True),
        (f"{away}/y", True),
        ("z", False),
        ("sub/z", False),
    ]


UNREADABLE_EDITS = {
    "no item": (),
    "another item": (editing(ADDED, id="call_2"),),
    "no list": (editing(ADDED, changes=None),),
    "no file": (editing(),),
    "one it cannot read": (editing(ADDED, {"path": f"{FOLDER}/b"}),),
    "a kind it does not know": (editing(ADDED | {"kind": {"type": "chmod"}}),),
    "a field it does not know": (editing(ADDED | {"mode": "0777"}),),
    "a path from nowhere": (editing(ADDED | {"path": "z.txt"}),),
    "a line break in a name": (editing(ADDED | {"path": f"{FOLDER}/a\nAdd b"}),),
}


@pytest.mark.parametrize("items", UNREADABLE_EDITS.values(), ids=UNREADABLE_EDITS)
async def test_an_edit_whose_files_cannot_be_read_is_left_to_the_pane(items) -> None:
    async with AskingDaemon(*items, EDIT_ASK) as daemon:
        assert await codex_answers(daemon).pending_permission(SESSION) is None
        assert daemon.replies == []


async def test_an_edit_that_changed_since_it_was_shown_gets_no_reply() -> None:
    async with AskingDaemon(editing(ADDED), EDIT_ASK) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        daemon.asks = [editing(ADDED | {"diff": "q\ny\n"}), EDIT_ASK]  # as many lines as before
        said = await codex.answer_permission(SESSION, ask.request_id, ONCE, expected=ask)
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


GRANTED = {
    "network": {"enabled": True},
    "fileSystem": {"read": ["/etc/ssl"], "write": [f"{FOLDER}/.git"]},
}


@pytest.mark.parametrize(("answer", "given"), ((ONCE, GRANTED), (REJECT, {})))
async def test_wider_permissions_are_shown_each_and_given_for_the_turn_alone(answer, given) -> None:
    async with AskingDaemon(GRANT_ASK) as daemon:
        ask, said = await _press(daemon, answer)
        assert ask.action == "Wider permissions" and ask.resources == ("Reason: Need a folder",)
        assert ask.touches == (
            Touch(TouchKind.NETWORK),
            Touch(TouchKind.READ, realpath("/etc/ssl"), outside=True),
            Touch(TouchKind.WRITE, ".git"),
        )
        assert said is AskDelivery.TAKEN
        assert daemon.replies == [{"id": 5, "result": {"permissions": given, "scope": "turn"}}]


def _wants(**permissions) -> dict:
    return asking(GRANT_ASK, permissions=permissions)


_ONE = {"path": {"type": "path", "path": "/w"}, "access": "write"}
LEFT_TO_THE_PANE = {
    "an edit with a folder for the session": (
        editing(ADDED),
        asking(EDIT_ASK, grantRoot=FOLDER),
    ),
    "an edit with a new field": (editing(ADDED), asking(EDIT_ASK, somethingNew=True)),
    "permissions with a new field": (asking(GRANT_ASK, somethingNew=True),),
    "nothing asked for": (_wants(),),
    "no network": (_wants(network={"enabled": False}),),
    "a new kind": (_wants(network={"enabled": True}, camera={"enabled": True}),),
    "a new network field": (_wants(network={"enabled": True, "hosts": ["a"]}),),
    "a new folder field": (_wants(fileSystem={"write": ["/w"], "globScanMaxDepth": 3}),),
    "a path from nowhere": (_wants(fileSystem={"write": ["w"]}),),
    "a pattern": (
        _wants(
            fileSystem={
                "entries": [{"path": {"type": "glob_pattern", "pattern": "/**"}, "access": "read"}]
            }
        ),
    ),
    "an entry its lists do not have": (_wants(fileSystem={"read": ["/w"], "entries": [_ONE]}),),
    "another machine": (asking(GRANT_ASK, environmentId="another-machine"),),
}


@pytest.mark.parametrize("asked", LEFT_TO_THE_PANE.values(), ids=LEFT_TO_THE_PANE)
async def test_a_request_with_more_than_is_understood_is_left_to_the_pane(asked) -> None:
    async with AskingDaemon(*asked) as daemon:
        assert await codex_answers(daemon).pending_permission(SESSION) is None
        assert daemon.replies == []


@pytest.mark.parametrize("asked", ((editing(ADDED), EDIT_ASK), (GRANT_ASK,)), ids=("edit", "grant"))
async def test_no_kind_is_read_on_a_thread_the_pane_has_not_proven(asked) -> None:
    async with AskingDaemon(*asked) as daemon:
        assert await codex_answers(daemon, thread=None).pending_permission(SESSION) is None
        assert daemon.connections == 0


async def test_no_other_thing_the_daemon_asks_a_client_is_answered_or_shown() -> None:
    others = (
        {"id": 8, "method": "item/tool/requestUserInput", "params": {"threadId": THREAD}},
        {"id": 9, "method": "mcpServer/elicitation/request", "params": {"threadId": THREAD}},
        {**asking(threadId="another"), "id": 10},
        {"id": 11, "method": "account/chatgptAuthTokens/refresh"},
        {"method": "item/commandExecution/requestApproval", "params": ASK["params"]},
    )
    async with AskingDaemon(*others) as daemon:
        with pytest.raises(AskUnreadable):
            await codex_answers(daemon).pending_permission(SESSION)
        daemon.asks.append(ASK)
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        await codex.answer_permission(SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask)
        assert [reply["id"] for reply in daemon.replies] == [3]


@pytest.mark.parametrize(
    "status",
    (
        {"type": "idle"},
        {"type": "notLoaded"},
        {"type": "active", "activeFlags": []},
        {"type": "active", "activeFlags": ["waitingOnUserInput"]},
        {"code": -32600, "message": f"thread not loaded: {THREAD}"},
    ),
    ids=("idle", "let go", "running", "a question", "off the daemon"),
)
async def test_a_thread_that_waits_on_no_approval_is_never_resumed(status) -> None:
    async with AskingDaemon(ASK, thread=status) as daemon:
        assert await codex_answers(daemon).pending_permission(SESSION) is None
        assert not [m for m in daemon.received if m.get("method") == "thread/resume"]


async def test_a_session_bound_to_no_thread_has_no_ask() -> None:
    async with AskingDaemon(ASK) as daemon:
        assert await codex_answers(daemon, thread=None).pending_permission(SESSION) is None
        assert daemon.connections == 0


async def test_a_resumed_sessions_ask_is_its_threads() -> None:
    async with AskingDaemon(ASK) as daemon:
        codex = codex_answers(daemon, thread=None, resumed=THREAD)
        assert await codex.pending_permission(SESSION) is not None


async def test_with_no_daemon_the_ask_cannot_be_read_and_nothing_is_sent(tmp_path) -> None:
    async with AskingDaemon(ASK) as daemon:
        ask = await codex_answers(daemon).pending_permission(SESSION)
    gone = codex_answers(daemon)
    with pytest.raises(AskUnreadable):
        await gone.pending_permission(SESSION)
    with pytest.raises(AskUnreadable):
        await gone.answer_permission(SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask)


@pytest.mark.parametrize("ends", (False, "close"), ids=("silence", "closed"))
async def test_a_reply_nobody_confirmed_is_not_called_taken(ends) -> None:
    async with AskingDaemon(ASK, resolves=ends) as daemon:
        codex = codex_answers(daemon)
        ask = await codex.pending_permission(SESSION)
        said = await codex.answer_permission(
            SESSION, ask.request_id, PermissionAnswer.ONCE, expected=ask
        )
        assert said is AskDelivery.UNCONFIRMED
        assert json.loads(ask.request_id) == 3 and len(daemon.replies) == 1


async def test_a_trusted_mark_addresses_the_marked_thread_not_the_resumed_one() -> None:
    marked = "01a2a19e-0000-7000-8000-000000000001"
    from codex_daemon import FakeDaemon, _cooperative

    def answer(message):
        if message.get("method") == "thread/read":
            return (
                {
                    "id": message["id"],
                    "error": {
                        "code": -32600,
                        "message": f"thread not loaded: {message['params']['threadId']}",
                    },
                },
            )
        return _cooperative(message)

    async with FakeDaemon(answer) as daemon:
        client, _ = _client(daemon.path, timeout=2.0)

        async def present(_session) -> str:
            return marked

        codex = CodexAskAnswers(client, present)
        assert await codex.pending_permission(SESSION) is None
        assert [m["params"] for m in daemon.received if m.get("method") == "thread/read"] == [
            {"threadId": marked, "includeTurns": False}
        ]
        assert not [
            m for m in daemon.received if str(m.get("params", {}).get("threadId")) == THREAD
        ]


async def test_a_mark_that_cannot_be_trusted_offers_nothing() -> None:
    async with AskingDaemon(ASK) as daemon:
        client, _ = _client(daemon.path, timeout=2.0)

        async def present(_session) -> None:
            return None

        codex = CodexAskAnswers(client, present)
        assert await codex.pending_permission(SESSION) is None
        assert daemon.connections == 0


# --- a question of Codex's own -------------------------------------------------------------


def _wondering(*asks, **how) -> AskingDaemon:
    return AskingDaemon(*(asks or (QUESTION_ASK,)), thread=WAITING_FOR_WORDS, **how)


async def test_its_own_questions_read_as_one_form() -> None:
    async with _wondering() as daemon:
        codex = codex_answers(daemon)
        form = await codex.pending_form(SESSION)
        assert form == await codex.pending_form(SESSION) and daemon.replies == []
        assert form.fields == (
            FormField(
                "colour",
                "string",
                "Colour",
                "Which colour?",
                (
                    FormOption("Red (Recommended)", "Red (Recommended)", "Warm"),
                    FormOption("Blue", "Blue", "Cold"),
                ),
                custom=True,
            ),
            FormField(
                "size",
                "string",
                "Size",
                "Which size?",
                (FormOption("Small", "Small"), FormOption("Large", "Large")),
            ),
        )
        assert form.generation and form.payload_digest
        assert await codex.pending_permission(SESSION) is None


@pytest.mark.parametrize(
    ("answer", "sent"),
    (
        ({"colour": "Blue", "size": "Large"}, {"colour": ["Blue"], "size": ["Large"]}),
        (
            {"colour": "green, please", "size": "Small"},
            {"colour": ["None of the above", "user_note: green, please"], "size": ["Small"]},
        ),
        (None, {}),
    ),
    ids=("chosen", "typed", "dismissed"),
)
async def test_an_answer_goes_once_and_as_the_pane_gives_it(answer, sent) -> None:
    async with _wondering() as daemon:
        codex = codex_answers(daemon)
        form = await codex.pending_form(SESSION)
        said = await codex.answer_form(SESSION, form.form_id, answer, expected=form)
        assert said is AskDelivery.TAKEN
        given = {key: {"answers": words} for key, words in sent.items()}
        assert daemon.replies == [{"id": 7, "result": {"answers": given}}]


ANSWER = {"colour": "Blue", "size": "Large"}


@pytest.mark.parametrize("first", (False, True), ids=("after the resume", "before its reply"))
async def test_a_question_the_pane_closed_is_never_reported_answered(first) -> None:
    async with _wondering(first=first) as daemon:
        codex = codex_answers(daemon)
        form = await codex.pending_form(SESSION)
        over = {"threadId": THREAD, "requestId": QUESTION_ASK["id"]}
        daemon.closed = ({"method": "serverRequest/resolved", "params": over},)
        said = await codex.answer_form(SESSION, form.form_id, ANSWER, expected=form)
        assert said is AskDelivery.NOT_SENT and daemon.replies == []

        daemon.closed, daemon.waits_until = (), daemon.reads + 1
        said = await codex.answer_form(SESSION, form.form_id, ANSWER, expected=form)
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


async def test_an_answer_to_a_form_nobody_confirmed_is_not_called_taken() -> None:
    async with _wondering(resolves=False) as daemon:
        codex = codex_answers(daemon)
        form = await codex.pending_form(SESSION)
        said = await codex.answer_form(SESSION, form.form_id, ANSWER, expected=form)
        assert said is AskDelivery.UNCONFIRMED and len(daemon.replies) == 1


async def test_another_question_than_the_one_shown_gets_no_reply() -> None:
    async with _wondering() as daemon:
        codex = codex_answers(daemon)
        form = await codex.pending_form(SESSION)
        daemon.asks = [questions(question="Delete which colour?"), QUESTION_ASK]
        said = await codex.answer_form(SESSION, form.form_id, ANSWER, expected=form)
        assert said is AskDelivery.NOT_SENT and daemon.replies == []


UNDRAWABLE = {
    "a secret": questions(isSecret=True),
    "no options": questions(options=[]),
    "an option without words": questions(options=[{"label": "", "description": "x"}]),
    "two options alike": questions(options=[QUESTIONS[0]["options"][0]] * 2),
    "an option with a new field": questions(
        options=[QUESTIONS[0]["options"][0] | {"preview": "x"}]
    ),
    "a new field": questions(multiple=True),
    "hidden letters": questions(question="Keep\u202eit?"),
    "too long to show": questions(question="why " * 300),
    "the same id twice": questions(id="size"),
    "nothing asked": asking(QUESTION_ASK, questions=[]),
    "a request with a new field": asking(QUESTION_ASK, somethingNew=True),
}


@pytest.mark.parametrize("asked", UNDRAWABLE.values(), ids=UNDRAWABLE)
async def test_a_question_that_cannot_be_drawn_is_left_to_the_pane(asked) -> None:
    async with _wondering(asked) as daemon:
        assert await codex_answers(daemon).pending_form(SESSION) is None
        assert daemon.replies == []


async def test_a_question_is_read_on_the_proven_thread_alone() -> None:
    async with _wondering() as daemon:
        assert await codex_answers(daemon, thread=None).pending_form(SESSION) is None
        assert daemon.connections == 0
    with pytest.raises(AskUnreadable):
        await codex_answers(daemon).pending_form(SESSION)


async def test_a_new_or_moved_file_says_when_it_replaces_one(tmp_path) -> None:
    (tmp_path / "there").write_text("kept?")
    (tmp_path / "from").write_text("moved")
    added = {"path": str(tmp_path / "there"), "kind": {"type": "add"}, "diff": "x\n"}
    fresh = added | {"path": str(tmp_path / "fresh")}
    moved = {
        "path": str(tmp_path / "from"),
        "kind": {"type": "update", "move_path": str(tmp_path / "there")},
        "diff": "",
    }
    async with AskingDaemon(editing(added, fresh, moved), EDIT_ASK, folder=str(tmp_path)) as daemon:
        pending = await codex_answers(daemon).pending_permission(SESSION)
        assert pending is not None
        assert [touch.replaces for touch in pending.touches] == [True, False, True]


async def test_a_link_that_leads_to_a_name_of_two_lines_is_left_to_the_pane(tmp_path) -> None:
    (tmp_path / "link").symlink_to(tmp_path / "a\nb")
    change = {"path": str(tmp_path / "link"), "kind": {"type": "add"}, "diff": "x\n"}
    async with AskingDaemon(editing(change), EDIT_ASK, folder=str(tmp_path)) as daemon:
        assert await codex_answers(daemon).pending_permission(SESSION) is None


async def test_a_way_through_a_link_and_up_again_is_followed_as_the_disk_does(tmp_path) -> None:
    project, other = tmp_path / "project", tmp_path / "other" / "deep"
    project.mkdir()
    other.mkdir(parents=True)
    (project / "link").symlink_to(other)
    change = {"path": f"{project}/link/../x", "kind": {"type": "delete"}, "diff": "x\n"}
    async with AskingDaemon(editing(change), EDIT_ASK, folder=str(project)) as daemon:
        pending = await codex_answers(daemon).pending_permission(SESSION)
        assert pending is not None
        assert pending.touches[0].outside
        assert pending.touches[0].path == str(tmp_path / "other" / "x")
