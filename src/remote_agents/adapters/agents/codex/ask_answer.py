"""Codex's permission asks, read and answered over the shared daemon.

Measured on 0.180.0 (`docs/acceptance-2026-12-21-codex-ask-answer.md`,
`docs/acceptance-codex-questions.md`): a client that resumes a thread which waits on an approval is
sent that approval again, under the same id. Its reply is taken as the pane's own answer is, the
pane's question closes, and `serverRequest/resolved` tells every client. So no connection is kept:
one reads the ask, a second one reads it again and answers.

Three kinds are answered: a command, a file edit and wider permissions. An edit's request names no
file; the resume sends the edit itself first, under the item id the request has. A request that
carries more than is read here is left to the pane: network access beside a command, a field this
version did not have, an edit whose files did not come. A question of Codex's own is read as a form,
all of its questions in one. Every other thing the daemon may ask a client is the pane's.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import (
    FormField,
    FormOption,
    PendingForm,
    PendingPermission,
    PermissionAnswer,
    Touch,
    TouchKind,
)
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import PresentConversation

_COMMAND = "item/commandExecution/requestApproval"
_EDIT = "item/fileChange/requestApproval"
_ACCESS = "item/permissions/requestApproval"
_QUESTION = "item/tool/requestUserInput"


@dataclass(frozen=True, slots=True)
class _Kind:
    """What a thread waits on: the flag it has meanwhile, and how the requests of it end. The first
    one sent is the one shown."""

    flag: str
    ends: str


_APPROVAL = _Kind("waitingOnApproval", "/requestApproval")
_WORDS = _Kind("waitingOnUserInput", _QUESTION)
#: `cancel` refuses too, and ends the turn; the owner said no to one request.
_DECISIONS = {PermissionAnswer.ONCE: "accept", PermissionAnswer.REJECT: "decline"}
#: How long the daemon has to send a waiting approval again (it follows the resume's own reply).
_REPLAY_SECONDS = 1.5

#: The request's fields that change nothing about what is approved: ids, a parse of the command
#: for display, and lasting rules that neither of our two answers accepts.
_ABOUT = frozenset(
    {
        "approvalId",
        "commandActions",
        "itemId",
        "proposedExecpolicyAmendment",
        "proposedNetworkPolicyAmendments",
        "startedAtMs",
        "threadId",
        "turnId",
    }
)


#: The fields read of each kind. With any other set, this is not a request that is understood.
_READ = {
    _COMMAND: frozenset(
        {"availableDecisions", "command", "cwd", "environmentId", "kind", "reason"}
    ),
    _EDIT: frozenset({"reason"}),
    _ACCESS: frozenset({"cwd", "environmentId", "permissions", "reason"}),
    # Whether Codex waits for the answer, and how long: neither changes what is asked.
    _QUESTION: frozenset({"autoResolutionMs", "isBlocking", "questions"}),
}
#: What the pane sends for words of the owner's own.
_OTHER, _NOTE = "None of the above", "user_note: "
#: The longest question and the longest words of an option that a surface is given.
_QUESTION_CHARS, _LABEL_CHARS = 800, 200


@dataclass(frozen=True, slots=True)
class _Asked:
    """One request of the daemon's, and what else says what it is about."""

    request: dict
    changes: object
    """The files of the edit the request is about, or None when the daemon did not send them."""
    folder: str | None
    """Where the thread works."""


class CodexAskAnswers:
    """`AskAnswers` for Codex. The thread comes from `present_conversation`: the
    conversation the pane has proven, or none (as `CodexTurnInterrupt`)."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation

    asks = "a command, a file edit or wider permissions"
    served = True

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        return await self._read(session_id, _APPROVAL, _shown)

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        if answer not in _DECISIONS or request_id != expected.request_id:
            return AskDelivery.NOT_SENT
        return await self._answer(
            session_id, _APPROVAL, _shown, expected, lambda request: _reply(request, answer)
        )

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        return await self._read(session_id, _WORDS, _form)

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: Mapping[str, str] | None,
        *,
        expected: PendingForm,
    ) -> AskDelivery:
        """No answer closes the question, too: Codex is told that there was none and goes on."""
        if form_id != expected.form_id:
            return AskDelivery.NOT_SENT
        given = {} if answer is None else _words(expected, answer)
        return await self._answer(
            session_id, _WORDS, _form, expected, lambda _request: {"answers": given}
        )

    async def _read[Shown](
        self, session_id: SessionId, kind: _Kind, shown: Callable[[_Asked], Shown | None]
    ) -> Shown | None:
        thread = await self._thread(session_id)
        if thread is None:
            return None
        try:
            async with self._daemon.connected(thread) as line:
                asked = await _waiting(line, thread, kind)
        except ThreadPermissionsError as error:
            if error.not_loaded:
                return None  # off the daemon, or let go by it: only the pane asks
            raise AskUnreadable(error.reason) from None
        return None if asked is None else await asyncio.to_thread(shown, asked)

    async def _answer(
        self,
        session_id: SessionId,
        kind: _Kind,
        shown: Callable[[_Asked], object],
        expected: object,
        reply: Callable[[Mapping[str, object]], Mapping[str, object]],
    ) -> AskDelivery:
        """`TAKEN` is the daemon closing this request after our reply. An answer the pane gives
        while that reply is on its way closes it too, and cannot be told from ours."""
        thread = await self._thread(session_id)
        if thread is None:
            return AskDelivery.NOT_SENT
        sent = False
        try:
            async with self._daemon.connected(thread) as line:
                asked = await _waiting(line, thread, kind)
                if asked is None or await asyncio.to_thread(shown, asked) != expected:
                    return AskDelivery.NOT_SENT
                request = asked.request
                # One more round trip, so that a pane's answer the daemon has already told of is
                # heard before the reply, and its closing is not taken for ours.
                if not await _waits(line, thread, kind) or any(
                    _closes(said, thread, request) for said in line.kept
                ):
                    return AskDelivery.NOT_SENT
                answer = reply(request)
                sent = True
                await line.reply(request["id"], answer)
                while not _closes(await line.next(), thread, request):
                    pass
                return AskDelivery.TAKEN
        except ThreadPermissionsError as error:
            if sent:
                return AskDelivery.UNCONFIRMED
            raise AskUnreadable(error.reason) from None

    async def _thread(self, session_id: SessionId) -> str | None:
        try:
            return await self._present_conversation(session_id)
        except Exception:
            raise AskUnreadable("the session's thread could not be read") from None


def _reply(request: Mapping[str, object], answer: PermissionAnswer) -> dict[str, object]:
    """The answer in the words of its kind, never one that lasts. Permissions are given as they
    were asked for, or none of them, and `turn` is the shortest time Codex has for them."""
    if request["method"] != _ACCESS:
        return {"decision": _DECISIONS[answer]}
    wanted = _access(request["params"]["permissions"]) if answer is PermissionAnswer.ONCE else None
    return {"permissions": {} if wanted is None else _granted(wanted), "scope": "turn"}


def _words(form: PendingForm, answer: Mapping[str, str]) -> dict[str, object]:
    """The answers as the pane sends them: an option by its label, other words as a note."""
    return {
        field.key: {
            "answers": [said]
            if (said := answer[field.key]) in {option.value for option in field.options}
            else [_OTHER, f"{_NOTE}{said}"]
        }
        for field in form.fields
    }


async def _waiting(line: DaemonLine, thread: str, kind: _Kind) -> _Asked | None:
    """What of this kind `thread` waits on, as the daemon sends it again, or None when it waits on
    none. The thread is asked first, so that one at rest is never resumed."""
    folder = await _folder_if_waiting(line, thread, kind)
    if folder is None:
        return None
    items: dict[object, object] = {}
    await line.call("thread/resume", {"threadId": thread, "excludeTurns": True})
    try:
        async with asyncio.timeout(_REPLAY_SECONDS):
            while True:
                said = await line.next()
                params = said.get("params")
                if not isinstance(params, dict) or params.get("threadId") != thread:
                    continue
                if said["method"] == "item/started" and isinstance(params.get("item"), dict):
                    item = params["item"]
                    items[item.get("id")] = (
                        item.get("changes") if item.get("type") == "fileChange" else None
                    )
                elif "id" in said and str(said["method"]).endswith(kind.ends):
                    return _Asked(said, items.get(params.get("itemId")), folder or None)
    except TimeoutError:
        pass
    if await _waits(line, thread, kind):
        raise ThreadPermissionsError("the Codex daemon did not say what it asks")
    return None  # answered between the look and the resume


async def _waits(line: DaemonLine, thread: str, kind: _Kind) -> bool:
    """Whether `thread` waits on something of this kind now."""
    return await _folder_if_waiting(line, thread, kind) is not None


async def _folder_if_waiting(line: DaemonLine, thread: str, kind: _Kind) -> str | None:
    """The folder of a thread that waits on something of this kind now, or None for one that does
    not. Empty when the daemon names none."""
    result = await line.call("thread/read", {"threadId": thread, "includeTurns": False})
    about = result.get("thread") if isinstance(result, dict) else None
    status = about.get("status") if isinstance(about, dict) else None
    if not isinstance(status, dict):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    flags = status.get("activeFlags")
    if status.get("type") != "active" or not isinstance(flags, list) or kind.flag not in flags:
        return None
    folder = about.get("cwd")
    return folder if isinstance(folder, str) else ""


def _closes(said: Mapping[str, object], thread: str, request: Mapping[str, object]) -> bool:
    """Whether the daemon says here that this very request is over."""
    about = said.get("params")
    return (
        said.get("method") == "serverRequest/resolved"
        and isinstance(about, Mapping)
        and about.get("threadId") == thread
        and _same_id(about.get("requestId"), request["id"])
    )


def _shown(asked: _Asked) -> PendingPermission | None:
    """The request as the owner reads it, or None when it asks for more than is understood.

    A command comes last, so that a line break in it cannot pass for the folder or the reason.
    The reason is on one line for the same cause. Codex gives its own there too, not only the
    model's: the pane shows it, and so does the bot."""
    request, params = asked.request, asked.request["params"]
    reason = params.get("reason")
    if (
        not _understood(request)
        or not isinstance(reason, str | None)
        or params.get("environmentId") not in (None, "local")
    ):
        return None
    touches: tuple[Touch, ...] | None = ()
    before: tuple[str, ...] = ()
    command: tuple[str, ...] = ()
    if request["method"] == _COMMAND:
        folder, text = params.get("cwd"), params.get("command")
        offered = params.get("availableDecisions")
        if (
            params.get("kind", "command") != "command"
            or not isinstance(text, str)
            or not text
            or not isinstance(folder, str)
            or "\n" in folder  # it would pass for the lines below it
            or (offered is not None and not (isinstance(offered, list) and "accept" in offered))
        ):
            return None
        action, before, command = "Command", (f"in {folder}",), (text,)
    elif request["method"] == _EDIT:
        action, touches = "File edit", _edited(asked.changes, asked.folder)
    else:
        action, touches = "Wider permissions", _wanted(params.get("permissions"), asked.folder)
    if touches is None:
        return None
    why = " ".join((reason or "").split())
    payload = params if asked.changes is None else [params, asked.changes]
    return PendingPermission(
        request_id=json.dumps(request["id"]),
        action=action,
        resources=(*before, *((f"Reason: {why}",) if why else ()), *command),
        touches=touches,
        generation=_generation(params),
        payload_digest=_digest(payload),
    )


def _understood(request: Mapping[str, object]) -> bool:
    """Whether every field that is set is one that is read here or changes nothing."""
    params, known = request["params"], _READ.get(request["method"])
    return known is not None and all(
        value is None or name in _ABOUT or name in known for name, value in params.items()
    )


def _generation(params: Mapping[str, object]) -> str:
    names = ("threadId", "turnId", "itemId", "approvalId", "startedAtMs")
    return _digest([params.get(name) for name in names])


def _digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _form(asked: _Asked) -> PendingForm | None:
    """Codex's own questions as the owner reads them, or None when one cannot be drawn whole."""
    request, params = asked.request, asked.request["params"]
    questions = params.get("questions")
    if not _understood(request) or not isinstance(questions, list) or not questions:
        return None
    fields = [_field(question) for question in questions]
    if None in fields or len({field.key for field in fields}) != len(fields):
        return None
    return PendingForm(
        form_id=json.dumps(request["id"]),
        title="Question",
        fields=tuple(fields),
        generation=_generation(params),
        payload_digest=_digest(params),
    )


def _field(question: object) -> FormField | None:
    """One question. A secret is typed where nobody keeps it, so not here."""
    asked = _set_fields(question, {"id", "header", "question", "options", "isOther", "isSecret"})
    if asked is None or asked.get("isSecret", False) is not False:
        return None
    key, other, raw = asked.get("id"), asked.get("isOther", False), asked.get("options")
    title = _line(asked.get("header"), _LABEL_CHARS)
    words = _line(asked.get("question"), _QUESTION_CHARS)
    if not isinstance(key, str) or not key or not words or not isinstance(other, bool):
        return None
    if title is None or not isinstance(raw, list) or not raw:
        return None
    options = [_option(option) for option in raw]
    if None in options or len({option.value for option in options}) != len(options):
        return None
    return FormField(key, "string", title or None, words, tuple(options), custom=other)


def _option(raw: object) -> FormOption | None:
    option = _set_fields(raw, {"label", "description"})
    if option is None:
        return None
    label = _line(option.get("label"), _LABEL_CHARS)
    about = _line(option.get("description", ""), _LABEL_CHARS)
    # The label is what is sent, so it is shown as it is or not at all.
    if not label or about is None or label != option["label"]:
        return None
    return FormOption(label, label, about or None)


def _line(text: object, limit: int) -> str | None:
    """`text` on one line, or None when that line cannot be shown whole."""
    if not isinstance(text, str):
        return None
    line = " ".join(text.split())
    return line if len(line) <= limit and line.isprintable() else None


def _edited(changes: object, folder: str | None) -> tuple[Touch, ...] | None:
    """Every file of an edit, or None when one of them cannot be read."""
    if not isinstance(changes, list) or not changes:
        return None
    touches = [_change(change, folder) for change in changes]
    return None if None in touches else tuple(touches)  # type: ignore[arg-type]


def _change(change: object, folder: str | None) -> Touch | None:
    if not isinstance(change, dict) or set(change) != {"path", "kind", "diff"}:
        return None
    how, diff = change["kind"], change["diff"]
    if not isinstance(how, dict) or not set(how) <= {"type", "move_path"}:
        return None
    kind, target = how.get("type"), how.get("move_path")
    if kind not in ("add", "delete", "update") or not isinstance(diff, str):
        return None
    if target is not None and kind != "update":
        return None
    # What is deleted or moved is the name itself, and not what a link of that name leads to.
    place = _place(change["path"], folder, follow=kind != "delete" and target is None)
    goal = None if target is None else _place(target, folder)
    if place is None or (target is not None and goal is None):
        return None
    # An edit writes over what is there without asking about it again.
    replaces = (kind == "add" and os.path.lexists(change["path"])) or (
        target is not None and os.path.lexists(target)
    )
    if kind == "update":
        lines = diff.split("\n")
        added = sum(line.startswith("+") for line in lines)
        removed = sum(line.startswith("-") for line in lines)
        return Touch(
            TouchKind.CHANGE if goal is None else TouchKind.MOVE,
            place[0],
            moved_to=None if goal is None else goal[0],
            outside=place[1] or (goal is not None and goal[1]),
            replaces=replaces,
            added=added,
            removed=removed,
        )
    count = diff.count("\n") + (diff != "" and not diff.endswith("\n"))
    if kind == "add":
        return Touch(TouchKind.ADD, place[0], outside=place[1], replaces=replaces, added=count)
    return Touch(TouchKind.DELETE, place[0], outside=place[1], removed=count)


def _place(path: object, folder: str | None, *, follow: bool = True) -> tuple[str, bool] | None:
    """Where `path` ends on the disk, and whether that is outside `folder`: from the folder when it
    is in it, else whole. None for one that cannot be told or drawn on one line."""
    if folder is None or not isinstance(path, str) or not path.isprintable():
        return None
    if not os.path.isabs(path) or not os.path.isabs(folder):
        return None
    root = os.path.realpath(folder)
    if follow:
        end = os.path.realpath(path)
    else:
        above, name = os.path.split(path.rstrip("/"))
        if name in ("", ".", ".."):
            return None
        end = os.path.join(os.path.realpath(above), name)
    if not end.isprintable():
        return None
    if os.path.commonpath((root, end)) != root:
        return end, True
    return (os.path.relpath(end, root) if end != root else end), False


type _Access = tuple[tuple[TouchKind, str | None], ...]


def _wanted(permissions: object, folder: str | None) -> tuple[Touch, ...] | None:
    """Every access a permissions request names, or None when it names one not understood."""
    touches: list[Touch] = []
    for kind, path in _access(permissions) or ():
        place = None if path is None else _place(path, folder)
        if path is not None and place is None:
            return None
        touches.append(Touch(kind) if place is None else Touch(kind, place[0], outside=place[1]))
    return tuple(touches) or None


def _access(permissions: object) -> _Access | None:
    """The network and each folder, or None when there is anything else in it."""
    asked = _set_fields(permissions, {"network", "fileSystem"})
    if asked is None:
        return None
    network = _set_fields(asked.get("network", {}), {"enabled"})
    files = _set_fields(asked.get("fileSystem", {}), {"read", "write", "entries"})
    if network is None or files is None or network.get("enabled", True) is not True:
        return None
    wanted: list[tuple[TouchKind, str | None]] = [(TouchKind.NETWORK, None)] if network else []
    entries: list[object] = []
    for name, kind in (("read", TouchKind.READ), ("write", TouchKind.WRITE)):
        paths = files.get(name, [])
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            return None
        wanted += [(kind, path) for path in paths]
        entries += [{"path": {"type": "path", "path": path}, "access": name} for path in paths]
    said = files.get("entries", entries)
    # Codex names each folder twice, and either list may be the one that counts.
    if (
        not isinstance(said, list)
        or any(entry not in entries for entry in said)
        or any(entry not in said for entry in entries)
    ):
        return None
    return tuple(wanted) or None


def _set_fields(value: object, known: set[str]) -> dict[str, object] | None:
    """The fields that are set, or None when one of them is not `known`."""
    if not isinstance(value, dict):
        return None
    found = {name: one for name, one in value.items() if one is not None}
    return found if set(found) <= known else None


def _granted(wanted: _Access) -> dict[str, object]:
    files = {
        name: paths
        for name, kind in (("read", TouchKind.READ), ("write", TouchKind.WRITE))
        if (paths := [path for one, path in wanted if one is kind])
    }
    network = {"network": {"enabled": True}} if (TouchKind.NETWORK, None) in wanted else {}
    return network | ({"fileSystem": files} if files else {})


def _same_id(one: object, other: object) -> bool:
    return type(one) is type(other) and one == other
