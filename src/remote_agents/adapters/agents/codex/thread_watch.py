"""Codex's turns and waits, heard from its shared daemon by a client that only listens.

Measured on 0.180.0 (`docs/acceptance-codex-thread-watch.md`). The daemon sends a client that has
resumed a thread each turn's start and end and each request it makes of the pane, and waits for no
answer from it: the pane asks and is answered as it is alone. **Nothing here answers a request.**
`ask_answer` is the only code that does.

What is not a turn of the agent's is one here: a `!` command, the line that binds a fresh session
among them, and a compaction. Neither ends with an answer of the agent's, so neither is `answered`.

A listener keeps the thread loaded for as long as it stays, and resuming one that is not loaded
loads it. So a thread is looked at first, and is left when the session shows another. The daemon is
asked to leave out what holds the agent's words and its work. What it still sends of those, in a
request and at a turn's end, is dropped here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.thread_watch import (
    Lost,
    TellEvent,
    ThreadEvent,
    TurnEnded,
    TurnStarted,
    Waiting,
    WaitKind,
)
from remote_agents.ports.turn_interrupt import PresentConversation

_LOG = logging.getLogger(__name__)

#: What makes the daemon tell a client of a thread.
RESUME = "thread/resume"

#: The requests that wait for the owner. An MCP server's own question is left to the pane's title:
#: it was not measured.
_ASKS: Mapping[str, WaitKind] = MappingProxyType(
    {
        "item/commandExecution/requestApproval": WaitKind.COMMAND,
        "item/fileChange/requestApproval": WaitKind.EDIT,
        "item/permissions/requestApproval": WaitKind.ACCESS,
        "item/tool/requestUserInput": WaitKind.QUESTION,
    }
)
_UNHEARD = (
    "account/rateLimits/updated",
    "command/exec/outputDelta",
    "error",
    "hook/completed",
    "hook/started",
    "item/agentMessage/delta",
    "item/autoApprovalReview/completed",
    "item/autoApprovalReview/started",
    "item/commandExecution/outputDelta",
    "item/commandExecution/terminalInteraction",
    "item/completed",
    "item/fileChange/outputDelta",
    "item/fileChange/patchUpdated",
    "item/mcpToolCall/progress",
    "item/plan/delta",
    "item/reasoning/summaryPartAdded",
    "item/reasoning/summaryTextDelta",
    "item/reasoning/textDelta",
    "item/started",
    "process/outputDelta",
    "thread/goal/updated",
    "thread/name/updated",
    "thread/prediction/updated",
    "thread/queue/changed",
    "thread/sample/textDelta",
    "thread/tokenUsage/updated",
    "turn/diff/updated",
    "turn/moderationMetadata",
    "turn/plan/updated",
    "warning",
)
"""The notifications that hold the agent's words or its work, or that nobody here reads."""

#: How often the session is asked which conversation it shows.
_LOOK_AGAIN_SECONDS = 5.0
#: The wait before the next connection: the first, and the longest it grows to.
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 1.0, 60.0
#: A connection that stood this long was a good one, and the wait starts from the first again.
_STEADY_SECONDS = 60.0
#: How long the daemon has to answer the questions a listener begins with.
_ANSWER_SECONDS = 10.0
#: How far back an end that nobody heard is looked for.
_TURNS_BACK = 5


@dataclass(slots=True)
class _Thread:
    """What is known of the thread listened to. It outlives a connection."""

    identity: str
    running: str | None = None
    """The turn that was heard to start and not to end."""
    stood: bool = False
    """Whether it still waits on what it waited on when this connection began."""
    ended: str | None = None
    """The turn whose end was told last. One that ends while a listener begins is listed as over
    and then heard to end."""
    unlisted: bool = False
    """Whether its turns could not be listed the last time. They are left out the next time, or a
    list too large to take would keep every later turn unheard."""


class CodexThreadWatch:
    """`ThreadWatch` for Codex. The thread comes from `present_conversation`: the conversation the
    pane has proven, or none (as `CodexTurnInterrupt`)."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation
        self._now = now
        self._sleep = sleep

    async def listen(self, session_id: SessionId, tell: TellEvent) -> None:
        async def told(event: ThreadEvent) -> None:
            try:
                await tell(event)
            except Exception:  # its own failure, and never one of the daemon's
                _LOG.exception("what a Codex session did could not be told")

        await self._listen(session_id, told)

    async def _listen(self, session_id: SessionId, tell: TellEvent) -> None:
        clock = asyncio.get_running_loop().time
        known: _Thread | None = None
        pause = _FIRST_PAUSE_SECONDS
        while True:
            shown = await self._shown(session_id, None)
            if shown is None:
                await self._sleep(_LOOK_AGAIN_SECONDS)
                continue
            if known is None or known.identity != shown:
                known, pause = _Thread(shown), _FIRST_PAUSE_SECONDS
            since: float | None = None
            try:
                async with self._daemon.connected(shown, stays=True, unheard=_UNHEARD) as line:
                    async with asyncio.timeout(_ANSWER_SECONDS):
                        loaded = await self._begin(line, known, tell)
                    if loaded:
                        since = clock()
                        await self._hear(line, session_id, known, tell)
                        continue  # the session shows another conversation
            except ThreadPermissionsError:
                if since is not None:
                    await tell(Lost(shown, self._now()))
            if since is not None and clock() - since >= _STEADY_SECONDS:
                pause = _FIRST_PAUSE_SECONDS
            await self._sleep(pause)
            pause = min(pause * 2, _LONGEST_PAUSE_SECONDS)

    async def _shown(self, session_id: SessionId, unread: str | None) -> str | None:
        """The conversation the session shows, or `unread` when that could not be read."""
        try:
            return await self._present_conversation(session_id)
        except Exception:
            return unread

    async def _begin(self, line: DaemonLine, thread: _Thread, tell: TellEvent) -> bool:
        """Resume the thread, and tell the end that was missed. False when it is not loaded."""
        about = {"threadId": thread.identity}
        if _status(await line.call("thread/read", {**about, "includeTurns": False}))[0] in (
            None,
            "notLoaded",
        ):
            return False
        status, thread.stood = _status(await line.call(RESUME, {**about, "excludeTurns": True}))
        if thread.unlisted or (thread.running is None and status != "active"):
            thread.running, thread.unlisted = None, False
            return True
        thread.unlisted = True
        listed = await line.call(
            "thread/turns/list", {**about, "limit": _TURNS_BACK, "itemsView": "summary"}
        )
        thread.unlisted = False
        turns = listed.get("data") if isinstance(listed, dict) else None
        turns = [each for each in turns if isinstance(each, dict)] if turns else []
        for turn in turns:
            if turn.get("id") == thread.running and turn.get("status") != "inProgress":
                await _tell_end(thread, turn, tell, self._now())
        now = turns[0] if turns and turns[0].get("status") == "inProgress" else {}
        thread.running = now["id"] if isinstance(now.get("id"), str) else None
        return True

    async def _hear(
        self, line: DaemonLine, session_id: SessionId, thread: _Thread, tell: TellEvent
    ) -> None:
        """Tell what the daemon says, until the session shows another conversation."""
        clock = asyncio.get_running_loop().time
        look = clock() + _LOOK_AGAIN_SECONDS
        said = asyncio.ensure_future(line.next())
        try:
            while True:
                await asyncio.wait({said}, timeout=max(0.0, look - clock()))
                if said.done():
                    message = said.result()
                    said = asyncio.ensure_future(line.next())
                    await self._told(message, thread, tell)
                if clock() >= look:
                    if await self._shown(session_id, thread.identity) != thread.identity:
                        return
                    look = clock() + _LOOK_AGAIN_SECONDS
        finally:
            said.cancel()
            await asyncio.gather(said, return_exceptions=True)

    async def _told(self, message: Mapping[str, object], thread: _Thread, tell: TellEvent) -> None:
        method, params = message.get("method"), message.get("params")
        if not isinstance(params, dict) or params.get("threadId") != thread.identity:
            return  # the connection hears of other threads too
        turn = params.get("turn")
        if method == "turn/started" and isinstance(turn, dict) and isinstance(turn.get("id"), str):
            thread.running = turn["id"]
            await tell(TurnStarted(thread.identity, turn["id"], self._now()))
        elif method == "turn/completed" and isinstance(turn, dict):
            if turn.get("id") != thread.ended:
                thread.running, thread.stood = None, False
                await _tell_end(thread, turn, tell, self._now())
        elif method == "thread/status/changed":
            status, waits = _status({"thread": params})
            thread.stood = thread.stood and waits
            if status == "notLoaded":
                raise ThreadPermissionsError("the Codex daemon let the thread go")
        elif "id" in message and method in _ASKS and isinstance(params.get("turnId"), str):
            kind = _ASKS[str(method)]
            await tell(Waiting(thread.identity, params["turnId"], self._now(), kind, thread.stood))


async def _tell_end(
    thread: _Thread, turn: Mapping[str, object], tell: TellEvent, at: datetime
) -> None:
    if not isinstance(turn.get("id"), str):
        return
    thread.ended = str(turn["id"])
    items = turn.get("items")
    spoke = isinstance(items, list) and any(
        isinstance(item, dict) and item.get("type") == "agentMessage" for item in items
    )
    answered = spoke and turn.get("status") == "completed"
    await tell(TurnEnded(thread.identity, thread.ended, at, answered))


def _status(result: object) -> tuple[str | None, bool]:
    """The status of the thread a reply is about, and whether it waits for an answer."""
    thread = result.get("thread") if isinstance(result, dict) else None
    status = thread.get("status") if isinstance(thread, dict) else None
    kind = status.get("type") if isinstance(status, dict) else None
    flags = status.get("activeFlags") if isinstance(status, dict) else None
    waits = isinstance(flags, list) and any(str(flag).startswith("waitingOn") for flag in flags)
    return (kind if isinstance(kind, str) else None), waits
