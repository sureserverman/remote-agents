"""A Codex daemon with one thread that waits on approvals, and the reader that answers them."""

from __future__ import annotations

import copy

from codex_daemon import THREAD, FakeDaemon, _client, _cooperative

from remote_agents.adapters.agents.codex.ask_answer import CodexAskAnswers

#: As Codex 0.180.0 sent it, ids and paths changed.
ASK = {
    "method": "item/commandExecution/requestApproval",
    "id": 3,
    "params": {
        "kind": "command",
        "threadId": THREAD,
        "turnId": "01a2a19e-50a1-75f1-9f38-d7aca1665cf7",
        "itemId": "c1798007836879194960",
        "startedAtMs": 1798007836883,
        "environmentId": "local",
        "reason": "Copy one file?",
        "command": "/bin/bash -lc 'cp /etc/hostname made.txt'",
        "cwd": "/home/user/project",
        "commandActions": [{"type": "unknown", "command": "cp /etc/hostname made.txt"}],
        "proposedExecpolicyAmendment": ["cp", "/etc/hostname", "made.txt"],
        "availableDecisions": [
            "accept",
            {"acceptWithExecpolicyAmendment": {"execpolicy_amendment": ["cp"]}},
            "cancel",
        ],
    },
}
WAITING = {"type": "active", "activeFlags": ["waitingOnApproval"]}
FOLDER = "/home/user/project"
"""Where the thread works, by the daemon."""

_IDS = {"threadId": THREAD, "turnId": "01a2c71a-2c01-7c93-a081-9356c3cfd213", "itemId": "call_1"}
#: The three others, as Codex 0.180.0 sent them (docs/acceptance-codex-questions.md).
EDIT_ASK = {
    "method": "item/fileChange/requestApproval",
    "id": 0,
    "params": {**_IDS, "startedAtMs": 1798636711329, "reason": None, "grantRoot": None},
}
ADDED = {"path": f"{FOLDER}/.git/z.txt", "kind": {"type": "add"}, "diff": "z\ny\n"}
GRANT_ASK = {
    "method": "item/permissions/requestApproval",
    "id": 5,
    "params": {
        **_IDS,
        "environmentId": "local",
        "startedAtMs": 1798636524018,
        "cwd": FOLDER,
        "reason": "Need a folder",
        "permissions": {
            "network": {"enabled": True},
            "fileSystem": {
                "read": ["/etc/ssl"],
                "write": [f"{FOLDER}/.git"],
                "entries": [
                    {"path": {"type": "path", "path": "/etc/ssl"}, "access": "read"},
                    {"path": {"type": "path", "path": f"{FOLDER}/.git"}, "access": "write"},
                ],
            },
        },
    },
}
QUESTIONS = [
    {
        "id": "colour",
        "header": "Colour",
        "question": "Which colour?",
        "isOther": True,
        "isSecret": False,
        "options": [
            {"label": "Red (Recommended)", "description": "Warm"},
            {"label": "Blue", "description": "Cold"},
        ],
    },
    {
        "id": "size",
        "header": "Size",
        "question": "Which size?",
        "isOther": False,
        "isSecret": False,
        "options": [{"label": "Small", "description": ""}, {"label": "Large", "description": ""}],
    },
]
QUESTION_ASK = {
    "method": "item/tool/requestUserInput",
    "id": 7,
    "params": {**_IDS, "questions": QUESTIONS, "isBlocking": False, "autoResolutionMs": None},
}
WAITING_FOR_WORDS = {"type": "active", "activeFlags": ["waitingOnUserInput"]}


def questions(**first) -> dict:
    """The two questions, with fields of the first one changed."""
    return asking(QUESTION_ASK, questions=[QUESTIONS[0] | first, QUESTIONS[1]])


def asking(ask: dict = ASK, **changed) -> dict:
    ask = copy.deepcopy(ask)
    ask["params"].update(changed)
    return ask


def editing(*changes, **changed) -> dict:
    """The edit's `item/started`, which a client that resumes is sent before the request."""
    item = {
        "type": "fileChange",
        "id": "call_1",
        "changes": list(changes),
        "status": "inProgress",
        "startedAtMs": 1798636711141,
        "completedAtMs": None,
    }
    about = {"threadId": THREAD, "turnId": _IDS["turnId"]}
    return {"method": "item/started", "params": {"item": item | changed, **about}}


class AskingDaemon(FakeDaemon):
    """A daemon with one thread: its status, and what it sends a client that resumes it."""

    def __init__(self, *asks, thread=WAITING, first=False, resolves=True, folder=FOLDER) -> None:
        super().__init__(self._said)
        #: From that many looks at the thread on, it waits on nothing; `closed` is told by then.
        self.waits_until, self.closed, self.reads = None, (), 0
        self.folder = folder
        self.asks, self.thread, self.first, self.resolves = list(asks), thread, first, resolves

    def _said(self, message):
        method = message.get("method")
        self.reads += method == "thread/read"
        if method is None:
            if self.resolves == "close":
                return ("close",)
            if not self.resolves:
                return ()
            told = {"threadId": THREAD, "requestId": message["id"]}
            others = ({**told, "requestId": 99}, {**told, "threadId": "another"})
            return tuple(
                {"method": "serverRequest/resolved", "params": params} for params in (*others, told)
            )
        if method == "thread/read":
            if "code" in self.thread:
                return ({"id": message["id"], "error": self.thread},)
            over = self.waits_until is not None and self.reads >= self.waits_until
            status = {"type": "active", "activeFlags": []} if over else self.thread
            return (
                {"id": message["id"], "result": {"thread": {"status": status, "cwd": self.folder}}},
            )
        if method == "thread/resume":
            answer = {"id": message["id"], "result": {"thread": {}}}
            asked = (*self.asks, *self.closed)
            return (*asked, answer) if self.first else (answer, *asked)
        return _cooperative(message)

    @property
    def replies(self) -> list[dict]:
        return [message for message in self.received if "method" not in message]


def codex_answers(
    daemon, thread: str | None = THREAD, resumed: str | None = None
) -> CodexAskAnswers:
    client, _ = _client(daemon.path, timeout=2.0)

    async def present_conversation(_session) -> str | None:
        return resumed if resumed is not None else thread

    return CodexAskAnswers(client, present_conversation)
