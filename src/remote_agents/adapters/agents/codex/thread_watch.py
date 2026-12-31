"""Codex's turns and waits, heard from its shared daemon by a client that only listens.

Measured on 0.180.0 (`docs/acceptance-codex-thread-watch.md`). The daemon sends a client that has
resumed a thread each turn's start and end and each request it makes of the pane, and waits for no
answer from it: the pane asks and is answered as it is alone. **Nothing here answers a request.**
`ask_answer` is the only code that does.

What is not a turn of the agent's is one here: a `!` command, the line that binds a fresh session
among them, and a compaction. Neither ends with an answer of the agent's, so neither is `answered`.

A turn may end while a command or a helper agent of it runs on, and nothing starts a turn when that
ends (`docs/acceptance-paused-turns-others.md`). So what runs is counted here, for the session's own
conversation and for each helper below it:

- A command has begun and has not ended: `item/started` with no `item/completed`. One that `/stop`
  ends is told as ended too, and Escape ends none.
- A helper is a conversation whose parent is the session's own or another helper's, and it works
  while the daemon calls it `active`. Codex's own conversations and other sessions' have no such
  parent.

When a listener begins, nobody told it what already runs, so it asks.

What the agent does now is told too (`Doing`), of the session's own conversation: the newest of its
items that has begun and not ended, and how many steps of its plan are done
(`docs/acceptance-codex-live-items.md`). A turn's end ends both, whatever still runs.

A listener keeps the thread loaded for as long as it stays, and resuming one that is not loaded
loads it. So a thread is looked at first, and is left when the session shows another. The daemon is
asked to leave out what holds the agent's words and its work. What it still sends of those, in an
item, in a request and at a turn's end, is dropped here: of an item only its id, its type, its
status, when it began, whether the owner ran it, and the command, the paths or the tool are read.
"""

from __future__ import annotations

import asyncio
import logging
import shlex
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from types import MappingProxyType

from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import BackgroundWork
from remote_agents.ports.current_step import CurrentStep, PlanProgress, StepKind
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.thread_watch import (
    Doing,
    Lost,
    TellEvent,
    ThreadEvent,
    TurnEnded,
    TurnStarted,
    Waiting,
    WaitKind,
    Working,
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
    "item/fileChange/outputDelta",
    "item/fileChange/patchUpdated",
    "item/mcpToolCall/progress",
    "item/plan/delta",
    "item/reasoning/summaryPartAdded",
    "item/reasoning/summaryTextDelta",
    "item/reasoning/textDelta",
    "process/outputDelta",
    "thread/goal/updated",
    "thread/name/updated",
    "thread/prediction/updated",
    "thread/queue/changed",
    "thread/sample/textDelta",
    "thread/tokenUsage/updated",
    "turn/diff/updated",
    "turn/moderationMetadata",
    "warning",
)
"""The notifications that hold the agent's words or its work, or that nobody here reads.

`item/started` and `item/completed` hold them too, and are heard: nothing else tells that a command
runs on after its turn, or what it is. So is `turn/plan/updated`. The pane is drawn the same, and as
fast, with a listener that hears them as with none (`docs/acceptance-codex-live-items.md`)."""

#: How much of a command is looked at: many times what a page shows of one, and little to split.
_COMMAND_CHARACTERS = 2048
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: How often the session is asked which conversation it shows.
_LOOK_AGAIN_SECONDS = 5.0
#: The wait before the next connection: the first, and the longest it grows to.
_FIRST_PAUSE_SECONDS, _LONGEST_PAUSE_SECONDS = 1.0, 60.0
#: A connection that stood this long was a good one, and the wait starts from the first again.
_STEADY_SECONDS = 60.0
#: How long the daemon has to answer the questions a listener begins with.
_ANSWER_SECONDS = 10.0
#: Pages of one list read before the rest is left.
_MAX_PAGES = 100
#: How far back an end that nobody heard is looked for.
_TURNS_BACK = 5
#: How long nobody has to be listening before what ran is taken as over. The first tries to connect
#: again are made in this time.
_GIVE_UP_SECONDS = 60.0
#: How long an idle session's work is believed to run before a new listener asks for it. No end of a
#: command was seen to go untold, and one that did would keep the session paused for ever.
_ASK_AGAIN_SECONDS = 300.0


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
    shells: dict[str, str] = field(default_factory=dict)
    """The commands that run, by their item's id, and the thread each belongs to."""
    helpers: set[str] = field(default_factory=set)
    """The helper agents at work."""
    kin: dict[str, bool] = field(default_factory=dict)
    """Of each other thread that was asked about, whether it is a helper's."""
    late: set[str] = field(default_factory=set)
    """The threads whose answer did not come in time. Each is asked about once more."""
    told: tuple[bool, BackgroundWork] | None = None
    """What `Working` said last on this connection."""
    steps: dict[str, CurrentStep] = field(default_factory=dict)
    """What the agent does in this turn, by the item's id: begun, and not heard to end."""
    plan: PlanProgress | None = None
    doing: tuple[CurrentStep | None, PlanProgress | None] | None = None
    """What `Doing` said last."""

    @property
    def work(self) -> BackgroundWork:
        return BackgroundWork(shells=len(self.shells), helpers=len(self.helpers))

    @property
    def step(self) -> CurrentStep | None:
        """The one that began last."""
        return max(reversed(self.steps.values()), key=lambda step: step.began_at, default=None)

    def does_nothing(self) -> None:
        self.steps.clear()
        self.plan = None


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
        unheard: float | None = clock()
        while True:
            if unheard is not None and clock() - unheard >= _GIVE_UP_SECONDS:
                unheard = None
                await self._tell_nothing_runs(known, tell)
            shown = await self._shown(session_id, None)
            if shown is None:
                await self._sleep(_LOOK_AGAIN_SECONDS)
                continue
            if known is None or known.identity != shown:
                if known is not None:
                    await self._tell_nothing_runs(known, tell)
                known, pause = _Thread(shown), _FIRST_PAUSE_SECONDS
            since: float | None = None
            try:
                async with self._daemon.connected(shown, stays=True, unheard=_UNHEARD) as line:
                    async with asyncio.timeout(_ANSWER_SECONDS):
                        loaded = await self._begin(line, known, tell)
                    if loaded:
                        since = clock()
                        await self._find_work(line, known)
                        await self._tell_work(known, tell)
                        await self._tell_doing(known, tell)
                        await self._hear(line, session_id, known, tell)
                        unheard = clock()
                        known.does_nothing()
                        await self._tell_doing(known, tell)
                        continue  # another conversation, or this one to be asked again
            except ThreadPermissionsError:
                if since is not None:
                    unheard = clock()
                    known.does_nothing()  # what still runs is told again, and the plan is not
                    await self._tell_doing(known, tell)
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
        """Tell what the daemon says, until the session shows another conversation or its work has
        run for long."""
        clock = asyncio.get_running_loop().time
        look, ask = clock() + _LOOK_AGAIN_SECONDS, clock() + _ASK_AGAIN_SECONDS
        said = asyncio.ensure_future(line.next())
        try:
            while True:
                await asyncio.wait({said}, timeout=max(0.0, look - clock()))
                if said.done():
                    # What it says may make this ask it something, so nobody else reads meanwhile.
                    await self._told(line, said.result(), thread, tell)
                    await self._tell_work(thread, tell)
                    await self._tell_doing(thread, tell)
                    said = asyncio.ensure_future(line.next())
                if clock() >= look:
                    if await self._shown(session_id, thread.identity) != thread.identity:
                        return
                    if clock() >= ask and thread.running is None and thread.work.total:
                        return
                    look = clock() + _LOOK_AGAIN_SECONDS
        finally:
            said.cancel()
            await asyncio.gather(said, return_exceptions=True)

    async def _find_work(self, line: DaemonLine, thread: _Thread) -> None:
        """Ask what runs already. What cannot be asked is taken as over.

        `thread/backgroundTerminals/list` is of the experimental schema, and names a command by its
        item's id (0.180.0, 2026-12-31)."""
        thread.told = None
        thread.shells.clear()
        thread.helpers.clear()
        for other in await _listed(line, "thread/loaded/list", {}):
            if other != thread.identity and await _is_kin(line, thread, other):
                if (await _about(line, other))[0] == "active":
                    thread.helpers.add(other)
        for each in (thread.identity, *(other for other, kin in thread.kin.items() if kin)):
            for row in await _listed(line, "thread/backgroundTerminals/list", {"threadId": each}):
                if isinstance(row, dict) and isinstance(row.get("itemId"), str):
                    thread.shells[row["itemId"]] = each

    async def _tell_work(self, thread: _Thread, tell: TellEvent) -> None:
        now = (thread.running is not None, thread.work)
        if now != thread.told:
            thread.told = now
            await tell(Working(thread.identity, self._now(), *now))

    async def _tell_doing(self, thread: _Thread, tell: TellEvent) -> None:
        now = (thread.step, thread.plan)
        if now != thread.doing:
            thread.doing = now
            await tell(Doing(thread.identity, self._now(), *now))

    async def _tell_nothing_runs(self, thread: _Thread | None, tell: TellEvent) -> None:
        identity = None if thread is None else thread.identity
        await tell(Working(identity, self._now(), False, BackgroundWork()))

    async def _told(
        self,
        line: DaemonLine,
        message: Mapping[str, object],
        thread: _Thread,
        tell: TellEvent,
    ) -> None:
        method, params = message.get("method"), message.get("params")
        if not isinstance(params, dict):
            return
        if method in ("item/started", "item/completed"):
            _note_step(thread, params, self._now(), ended=method == "item/completed")
            await _count_command(line, thread, params, ended=method == "item/completed")
            return
        if params.get("threadId") != thread.identity:  # the connection hears of other threads too
            if method == "thread/status/changed":
                await _count_helper(line, thread, params)
            return
        turn = params.get("turn")
        if method == "turn/started" and isinstance(turn, dict) and isinstance(turn.get("id"), str):
            thread.running = turn["id"]
            thread.does_nothing()
            await tell(TurnStarted(thread.identity, turn["id"], self._now()))
        elif method == "turn/plan/updated":
            thread.plan = _progress(params.get("plan"))
        elif method == "turn/completed" and isinstance(turn, dict):
            thread.does_nothing()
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


def _note_step(thread: _Thread, params: Mapping[str, object], at: datetime, *, ended: bool) -> None:
    """What the session's own agent has begun to do, or no longer does. A helper's is not it."""
    item = params.get("item")
    identity = item.get("id") if isinstance(item, dict) else None
    if not isinstance(item, dict) or not isinstance(identity, str):
        return
    if ended:
        thread.steps.pop(identity, None)  # one that was skimmed names no thread
        return
    said = _said_to_do(item) if params.get("threadId") == thread.identity else None
    if said is None:
        return
    began = params.get("startedAtMs")
    if type(began) is int:
        try:
            at = _EPOCH + timedelta(milliseconds=began)
        except OverflowError:
            pass
    thread.steps[identity] = CurrentStep(*said, at, identity)


def _said_to_do(item: Mapping[str, object]) -> tuple[StepKind, str] | None:
    """The kind and the words of a step, or None for an item that is none."""
    match item.get("type"):
        case "commandExecution" if item.get("source") != "userShell":  # the owner's own `!`
            return StepKind.COMMAND, _own_command(item.get("command"))
        case "fileChange":
            return StepKind.FILE, _changed(item.get("changes"))
        # The item that starts a helper is over at once; the one that waits for it stays open.
        case "collabAgentToolCall" if item.get("tool") == "wait":
            return StepKind.HELPER, ""
    return None


def _own_command(said: object) -> str:
    """The command as the agent wrote it, out of the shell call Codex wraps it in."""
    if not isinstance(said, str):
        return ""
    said = said[:_COMMAND_CHARACTERS]
    words = shlex.shlex(said, posix=True, punctuation_chars=False)
    words.whitespace_split, words.commenters = True, ""
    try:
        words.get_token()
        if words.get_token() not in ("-lc", "-c"):
            return said
    except ValueError:
        return said
    try:
        command = words.get_token() or ""
        return command if words.get_token() is None else said
    except ValueError:  # it was cut above, inside its quotes
        return words.token


def _changed(changes: object) -> str:
    """The first file's name, and how many more there are."""
    changes = changes if isinstance(changes, list) else []
    paths = [each.get("path") for each in changes if isinstance(each, dict)]
    names = [PurePosixPath(path).name for path in paths if isinstance(path, str)]
    if not names:
        return ""
    return names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"


def _progress(plan: object) -> PlanProgress | None:
    steps = [each for each in plan if isinstance(each, dict)] if isinstance(plan, list) else []
    done = sum(each.get("status") == "completed" for each in steps)
    return PlanProgress(done, len(steps)) if steps else None


async def _count_command(
    line: DaemonLine, thread: _Thread, params: Mapping[str, object], *, ended: bool
) -> None:
    item, owner = params.get("item"), params.get("threadId")
    if not isinstance(item, dict) or item.get("type") != "commandExecution":
        return
    identity = item.get("id")
    if not isinstance(identity, str):
        return
    if ended:
        thread.shells.pop(identity, None)  # one that was skimmed names no thread
    elif (
        item.get("status") == "inProgress"
        and item.get("source") != "userShell"  # a `!` command is a turn, and no work of one
        and isinstance(owner, str)
        and await _is_kin(line, thread, owner)
    ):
        thread.shells[identity] = owner


async def _count_helper(line: DaemonLine, thread: _Thread, params: Mapping[str, object]) -> None:
    other, status = params.get("threadId"), _status({"thread": params})[0]
    if status == "active" and await _is_kin(line, thread, other):
        thread.helpers.add(str(other))
        return
    thread.helpers.discard(str(other))
    if status == "notLoaded":
        thread.kin.pop(str(other), None)
        for command in [each for each, owner in thread.shells.items() if owner == other]:
            del thread.shells[command]


async def _is_kin(line: DaemonLine, thread: _Thread, other: object) -> bool:
    """Whether `other` is the thread listened to, or a helper's below it.

    One is asked about once, and is taken as no helper's before the answer: an answer too large to
    take ends the connection, and would end the next one too. One that was only late is asked about
    a second time."""
    asked: list[str] = []
    while isinstance(other, str) and other != thread.identity and other not in thread.kin:
        asked.append(other)
        thread.kin[other] = False
        try:
            _status_now, other = await _about(line, other)
        except TimeoutError:
            for each in set(asked) - thread.late:
                del thread.kin[each]
            thread.late.update(asked)
            raise
    found = other == thread.identity or (isinstance(other, str) and thread.kin[other])
    thread.kin.update(dict.fromkeys(asked, found))
    return found


async def _about(line: DaemonLine, identity: str) -> tuple[str | None, object]:
    """A thread's status, and the thread that started it."""
    read = await _asked(line, "thread/read", {"threadId": identity, "includeTurns": False})
    about = read.get("thread")
    return _status(read)[0], about.get("parentThreadId") if isinstance(about, dict) else None


async def _listed(line: DaemonLine, method: str, params: Mapping[str, object]) -> list[object]:
    """The rows of every page; those read so far when the daemon refuses one."""
    rows: list[object] = []
    cursor: Mapping[str, object] = {}
    for _page in range(_MAX_PAGES):
        listed = await _asked(line, method, {**params, **cursor})
        data, following = listed.get("data"), listed.get("nextCursor")
        rows.extend(data if isinstance(data, list) else ())
        if not isinstance(following, str) or not following or {"cursor": following} == cursor:
            break
        cursor = {"cursor": following}
    return rows


async def _asked(line: DaemonLine, method: str, params: Mapping[str, object]) -> dict:
    """What the daemon answers; empty when it refuses."""
    try:
        async with asyncio.timeout(_ANSWER_SECONDS):
            answer = await line.call(method, params)
    except ThreadPermissionsError:
        return {}
    return answer if isinstance(answer, dict) else {}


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
