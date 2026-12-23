"""Codex's permission ask, read and answered over the shared daemon.

Measured on 0.180.0 (`docs/acceptance-2026-12-21-codex-ask-answer.md`): a client that resumes a
thread which waits on an approval is sent that approval again, under the same id. Its reply is
taken as the pane's own answer is, the pane's question closes, and `serverRequest/resolved` tells
every client. So no connection is kept: one reads the ask, a second one reads it again and answers.

Only a command is answered. A file edit's request names no file, and any request that carries more
than a command -- network access, wider permissions, a field this version did not have -- is left
to the pane, as is every other thing the daemon may ask a client.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from hashlib import sha256

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import AskDelivery, AskUnreadable
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import ResumedFrom

_COMMAND = "item/commandExecution/requestApproval"
#: Every request that puts a question on this thread's pane. The first one sent is the one shown.
_ASKS = "/requestApproval"
_WAITING = "waitingOnApproval"
#: `cancel` refuses too, and ends the turn; the owner said no to one command.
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


#: The fields `_shown` reads. With any other set, this is not a request it understands.
_READ = frozenset({"availableDecisions", "command", "cwd", "environmentId", "kind", "reason"})


class CodexAskAnswers:
    """`AskAnswers` for Codex. `thread_of` is the service's own binding, which a resumed session
    is never asked for: its thread is the one it resumed (as `CodexTurnInterrupt`)."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        thread_of: Callable[[str], str | None],
        resumed_from: ResumedFrom,
    ) -> None:
        self._daemon = daemon
        self._thread_of = thread_of
        self._resumed_from = resumed_from

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        thread = await self._thread(session_id)
        if thread is None:
            return None
        try:
            async with self._daemon.connected(thread) as line:
                request = await _waiting(line, thread)
        except ThreadPermissionsError as error:
            if error.not_loaded:
                return None  # off the daemon, or let go by it: only the pane asks
            raise AskUnreadable(error.reason) from None
        return None if request is None else _shown(request)

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        """`TAKEN` is the daemon closing this request after our reply. An answer the pane gives
        while that reply is on its way closes it too, and cannot be told from ours."""
        decision = _DECISIONS.get(answer)
        thread = await self._thread(session_id)
        if decision is None or thread is None or request_id != expected.request_id:
            return AskDelivery.NOT_SENT
        sent = False
        try:
            async with self._daemon.connected(thread) as line:
                request = await _waiting(line, thread)
                if request is None or _shown(request) != expected:
                    return AskDelivery.NOT_SENT
                # One more round trip, so that a pane's answer the daemon has already told of is
                # heard before the reply, and its closing is not taken for ours.
                if not await _waits(line, thread) or any(
                    _closes(said, thread, request) for said in line.kept
                ):
                    return AskDelivery.NOT_SENT
                sent = True
                await line.reply(request["id"], {"decision": decision})
                while not _closes(await line.next(), thread, request):
                    pass
                return AskDelivery.TAKEN
        except ThreadPermissionsError as error:
            if sent:
                return AskDelivery.UNCONFIRMED
            raise AskUnreadable(error.reason) from None

    async def _thread(self, session_id: SessionId) -> str | None:
        try:
            return await self._resumed_from(session_id) or self._thread_of(str(session_id))
        except Exception:
            raise AskUnreadable("the session's thread could not be read") from None


async def _waiting(line: DaemonLine, thread: str) -> dict | None:
    """The approval `thread` waits on, as the daemon sends it again, or None when it waits on
    none. The thread is asked first, so that one at rest is never resumed."""
    if not await _waits(line, thread):
        return None
    await line.call("thread/resume", {"threadId": thread, "excludeTurns": True})
    try:
        async with asyncio.timeout(_REPLAY_SECONDS):
            while True:
                said = await line.next()
                params = said.get("params")
                if (
                    "id" in said
                    and str(said["method"]).endswith(_ASKS)
                    and isinstance(params, dict)
                    and params.get("threadId") == thread
                ):
                    return said
    except TimeoutError:
        pass
    if await _waits(line, thread):
        raise ThreadPermissionsError("the Codex daemon did not say what it asks")
    return None  # answered between the look and the resume


async def _waits(line: DaemonLine, thread: str) -> bool:
    """Whether `thread` waits on an approval now."""
    result = await line.call("thread/read", {"threadId": thread, "includeTurns": False})
    about = result.get("thread") if isinstance(result, dict) else None
    status = about.get("status") if isinstance(about, dict) else None
    if not isinstance(status, dict):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    flags = status.get("activeFlags")
    return status.get("type") == "active" and isinstance(flags, list) and _WAITING in flags


def _closes(said: Mapping[str, object], thread: str, request: Mapping[str, object]) -> bool:
    """Whether the daemon says here that this very request is over."""
    about = said.get("params")
    return (
        said.get("method") == "serverRequest/resolved"
        and isinstance(about, Mapping)
        and about.get("threadId") == thread
        and _same_id(about.get("requestId"), request["id"])
    )


def _shown(request: Mapping[str, object]) -> PendingPermission | None:
    """The request as the owner reads it, or None when it asks for more than one command.

    The command comes last, so that a line break in it cannot pass for the folder or the reason.
    The reason is on one line for the same cause. Codex gives its own there too, not only the
    model's: the pane shows it, and so does the bot."""
    params = request["params"]
    if request["method"] != _COMMAND or not isinstance(params, dict):
        return None
    command, folder, reason = (params.get(name) for name in ("command", "cwd", "reason"))
    offered = params.get("availableDecisions")
    rest = {
        name
        for name, value in params.items()
        if value is not None and name not in _ABOUT and name not in _READ
    }
    if (
        rest
        or params.get("kind", "command") != "command"
        or not isinstance(command, str)
        or not command
        or not isinstance(folder, str)
        or "\n" in folder  # it would pass for the lines below it
        or not isinstance(reason, str | None)
        or params.get("environmentId") not in (None, "local")
        or (offered is not None and not (isinstance(offered, list) and "accept" in offered))
    ):
        return None
    why = " ".join((reason or "").split())
    ids = [params.get(name) for name in ("threadId", "turnId", "itemId", "approvalId")]
    asked = json.dumps([*ids, params.get("startedAtMs")])
    return PendingPermission(
        request_id=json.dumps(request["id"]),
        action="Command",
        resources=(f"in {folder}", *((f"Reason: {why}",) if why else ()), command),
        generation=sha256(asked.encode()).hexdigest(),
        payload_digest=sha256(json.dumps(params, sort_keys=True).encode()).hexdigest(),
    )


def _same_id(one: object, other: object) -> bool:
    return type(one) is type(other) and one == other
