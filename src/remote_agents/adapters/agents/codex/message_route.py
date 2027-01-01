"""Codex's own way in for a message: a turn started on the daemon its pane is attached to.

Measured on 0.180.0 (`docs/acceptance-codex-message-route.md`). The pane draws a turn a second
client starts as its own, runs it under the thread's preset and under what the owner picked in the
pane, and still asks its questions once that client has gone. A draft stays.

**Only the conversation the pane has proven is addressed** (DEC-207), and nothing else names one.
That proof can be out of date: a `/new` is noticed at the next look at the daemon, and a `/resume`
only at that conversation's next turn. A message sent to the one left behind runs where nobody
sees it. The pane's title changes at once, so one that does not read as the proven conversation, or
that another conversation would share, closes the route. The message is then pasted into what the
owner sees.

**A turn is never joined.** The daemon takes a message sent during one into it, so a running turn is
looked for first. One that starts in the milliseconds between is joined.

**Unless it is steered** (`docs/acceptance-steer.md`). `turn/steer` names the turn that was seen
running, so the message cannot land in a later one. The daemon takes it beside an open question
and during a `!` command too, where the model hears it late or beside the answer. Both are looked
for first.

**A daemon without a method is asked once.** Its maker promises it to no second client, so a new
version may drop it. That way in is then closed until another daemon runs. A daemon nobody can name
is not remembered, and is asked again at the next message: the one after it may have the method.

The request holds the text and nothing that sets a model, a sandbox or an approval policy: each
would replace the owner's choice for every later turn too (DEC-139).
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from remote_agents.adapters.agents.codex.hooks import ACTION_REQUIRED_TITLE
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import PaneRead, RouteState, RouteUnusable
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import PresentConversation

_START = "turn/start"
_STEER = "turn/steer"
_SEPARATOR = " | "
_SPINNER = re.compile(r"^[\u2800-\u28ff] ")
"""What leads the title while a turn runs."""
_CUT_MARK = "..."
_CUT_AT_LEAST = 20
"""A name is cut at 48 characters and a project at 24, the mark included. A space before the mark
may be dropped. A shorter one that ends in the mark is whole."""


class CodexMessageRoute:
    """`MessageRoute` for Codex. The thread comes from `present_conversation`: the conversation the
    pane has proven, or none (as `CodexTurnInterrupt`)."""

    words = "through its daemon"
    steers = True

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
        pane_title: PaneRead,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation
        self._pane_title = pane_title
        self._without: set[tuple[str, str]] = set()
        """Each method a daemon said it does not have, with that daemon's identity."""

    async def ready(self, session_id: SessionId) -> RouteState:
        thread = await self._present_conversation(session_id)
        if thread is None:
            return RouteState.unavailable("no_conversation")
        if await self._is_without(_START):
            return RouteState.unavailable("not_offered")
        try:
            async with self._daemon.connected(thread) as line:
                closed, _busy = await look(line, session_id, thread, self._pane_title)
        except ThreadPermissionsError:
            closed = "no_daemon"
        return RouteState.ready() if closed is None else RouteState.unavailable(closed)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._put(_START, session_id, text, token)

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._put(_STEER, session_id, text, token)

    async def _put(
        self, method: str, session_id: SessionId, text: str, token: str
    ) -> PromptDelivery:
        thread = await self._thread(session_id)
        if await self._is_without(method):
            raise RouteUnusable("not_offered")
        closed: str | None = "no_daemon"
        delivery: PromptDelivery | None = None
        try:
            async with self._daemon.connected(thread) as line:
                unseen, busy = await look(line, session_id, thread, self._pane_title)
                message, turn = _message(thread, text, token), None
                if unseen is None and method == _STEER:
                    turn, busy = await _to_steer(line, thread, busy)
                    message["expectedTurnId"] = turn
                if unseen is not None:
                    closed = unseen
                elif busy is not None:
                    delivery = PromptDelivery(PromptOutcome.REFUSED, busy)
                else:
                    # From here on, only a reply says what became of the message.
                    delivery = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
                    try:
                        reply = await line.call(method, message)
                    except ThreadPermissionsError as refused:
                        # The daemon's own answer that it took nothing.
                        closed, delivery = refused.reason, None
                        if refused.not_offered:
                            await self._remember_without(method)
                        elif method == _STEER:
                            # Why is in its words only, so the thread is read again.
                            delivery = PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
                            own = await _read(line, thread)
                            if own is not None and own["status"]["type"] != "active":
                                delivery = PromptDelivery(
                                    PromptOutcome.REFUSED, PromptReason.NO_TURN
                                )
                    else:
                        if _started(reply) if turn is None else _steered(reply, turn):
                            delivery = PromptDelivery(PromptOutcome.SENT)
        except ThreadPermissionsError:
            pass  # the connection ended: `delivery` says whether the message had left
        if delivery is None:
            raise RouteUnusable(closed)
        return delivery

    async def _remember_without(self, method: str) -> None:
        identity = await self._daemon.server_identity()
        if identity is not None:
            self._without.add((method, identity))

    async def _is_without(self, method: str) -> bool:
        return (
            bool(self._without) and (method, await self._daemon.server_identity()) in self._without
        )

    async def _thread(self, session_id: SessionId) -> str:
        try:
            thread = await self._present_conversation(session_id)
        except Exception as error:
            raise RouteUnusable("the session's thread could not be read") from error
        if thread is None:
            raise RouteUnusable("no_conversation")
        return thread


async def look(
    line: DaemonLine, session_id: SessionId, thread: str, pane_title: PaneRead
) -> tuple[str | None, PromptReason | None]:
    """Why work started on `thread` now would not be the pane's own, and what keeps any from
    starting.

    The title and then the thread come last, right before the call: the owner may be at the
    pane."""
    others = await _others(line, thread)
    title = await pane_title(session_id)
    own = await _read(line, thread)
    if own is None:
        return "not_loaded", None
    # Apart from the service's loop: it looks at each folder, and one may be on a drive that
    # does not answer.
    other = await asyncio.to_thread(_not_only, title, own, others)
    if other is not None:
        return other, None
    if own["status"]["type"] != "active":
        return None, None
    # A sub-agent's question is drawn in this pane, and only the title may say so.
    asking = own["status"].get("activeFlags") or ACTION_REQUIRED_TITLE.match(title)
    return None, PromptReason.DIALOG if asking else PromptReason.BUSY


async def sub_agent_works(line: DaemonLine, thread: str) -> bool:
    """Whether a sub-agent of `thread` is at work, or a sub-agent of one. `thread` can read idle
    all the while (`docs/acceptance-codex-compact-subagent.md`)."""
    loaded = await _loaded(line, thread) or {}
    for about in loaded.values():
        if about["status"]["type"] != "active":
            continue
        above, seen = about.get("parentThreadId"), set()
        while above in loaded and above not in seen:
            seen.add(above)
            above = loaded[above].get("parentThreadId")
        if above == thread:
            return True
    return False


async def takes_messages(daemon: CodexThreadPermissions) -> bool | None:
    """Whether the running daemon has the method, or None when it does not say.

    It is asked for a turn of no conversation, which starts nothing: a daemon that has the method
    refuses what is missing from the request, and one that does not refuses its name."""
    return await daemon.offers(_START)


def _message(thread: str, text: str, token: str) -> dict[str, object]:
    return {
        "threadId": thread,
        "input": [{"type": "text", "text": text}],
        "clientUserMessageId": token,
    }


def _started(reply: object) -> bool:
    turn = reply.get("turn") if isinstance(reply, Mapping) else None
    return isinstance(turn, Mapping) and isinstance(turn.get("id"), str) and bool(turn["id"])


def _steered(reply: object, turn: str) -> bool:
    return isinstance(reply, Mapping) and reply.get("turnId") == turn


async def _to_steer(
    line: DaemonLine, thread: str, busy: PromptReason | None
) -> tuple[str | None, PromptReason | None]:
    """The turn a message can be put into, or what keeps it out."""
    if busy is None:
        return None, PromptReason.NO_TURN
    if busy is not PromptReason.BUSY:
        return None, busy
    listed = await line.call(
        "thread/turns/list", {"threadId": thread, "limit": 1, "itemsView": "summary"}
    )
    turns = listed.get("data") if isinstance(listed, Mapping) else None
    newest = turns[0] if isinstance(turns, list) and turns else None
    if not isinstance(newest, Mapping) or newest.get("status") != "inProgress":
        return None, PromptReason.NO_TURN
    turn, items = newest.get("id"), newest.get("items")
    # A `!` command of the owner's is a turn too, and it holds no message.
    heard = isinstance(items, list) and any(
        isinstance(item, Mapping) and item.get("type") == "userMessage" for item in items
    )
    if not isinstance(turn, str) or not turn or not heard:
        return None, PromptReason.BUSY
    return turn, None


async def _others(line: DaemonLine, thread: str) -> list[Mapping[str, Any]] | None:
    """Every other loaded thread a pane can show: no sub-agent's, and not the one that writes a
    title. None when the daemon has more than it listed."""
    loaded = await _loaded(line, thread)
    if loaded is None:
        return None
    return [
        each
        for each in loaded.values()
        if not each.get("parentThreadId") and not each.get("ephemeral")
    ]


async def _loaded(line: DaemonLine, thread: str) -> dict[str, Mapping[str, Any]] | None:
    """Every loaded thread but `thread`, by its id. None when the daemon has more than it
    listed."""
    listed = await line.call("thread/loaded/list", {})
    ids = listed.get("data") if isinstance(listed, Mapping) else None
    if not isinstance(ids, list):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    if listed.get("nextCursor"):
        return None
    read = {each: await _read(line, each) for each in ids if each != thread}
    return {each: about for each, about in read.items() if about is not None}


async def _read(line: DaemonLine, thread: str) -> Mapping[str, Any] | None:
    """What the daemon says of `thread`, or None once it has let it go."""
    try:
        said = await line.call("thread/read", {"threadId": thread, "includeTurns": False})
    except ThreadPermissionsError as error:
        if error.not_loaded:
            return None
        raise
    about = said.get("thread") if isinstance(said, Mapping) else None
    status = about.get("status") if isinstance(about, Mapping) else None
    if (
        not isinstance(about, Mapping)
        or not isinstance(status, Mapping)
        or not isinstance(about.get("cwd"), str)
        or not isinstance(about.get("name"), str | None)
    ):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    if status.get("type") == "notLoaded":
        return None
    return about


def _not_only(
    title: str, own: Mapping[str, Any], others: list[Mapping[str, Any]] | None
) -> str | None:
    """Why a pane titled `title` may show something else than `own`, or None when it cannot."""
    if not _shows(title, own):
        return "another_conversation"
    if others is None or any(_may_be(title, other) for other in others):
        return "ambiguous_title"
    return None


def _shows(title: str, thread: Mapping[str, Any]) -> bool:
    """Whether a pane titled `title` shows a conversation that reads as `thread` does."""
    name, project = _parts(title)
    return _drawn(name, thread["name"] or "") and _drawn(project, _project(thread["cwd"]))


def _may_be(title: str, other: Mapping[str, Any]) -> bool:
    """Whether what a pane titled `title` shows could be `other`. A named one can be resumed from
    any folder and then keep this one's project. One nobody has written to cannot be resumed."""
    return _drawn(_parts(title)[0], other["name"]) if other["name"] else _shows(title, other)


def _parts(title: str) -> tuple[str, str]:
    """The name, empty for a conversation nobody has written to, and the project."""
    drawn = ACTION_REQUIRED_TITLE.sub("", _SPINNER.sub("", _flat(title)))
    name, _separator, project = drawn.rpartition(_SEPARATOR)
    return name, project


def _project(folder: str) -> str:
    """The folder a title names: the root of the checkout `folder` is in, or `folder` itself."""
    here = Path(folder)
    for each in (here, *here.parents):
        if os.path.lexists(each / ".git"):
            return each.name
    return here.name


def _drawn(shown: str, whole: str) -> bool:
    """Whether a title draws `whole` as `shown`, which may be cut."""
    whole = _flat(whole)
    if shown == whole:
        return True
    cut = len(shown) >= _CUT_AT_LEAST and shown.endswith(_CUT_MARK)
    return cut and whole.startswith(shown.removesuffix(_CUT_MARK).rstrip())


def _flat(text: str) -> str:
    """A name as a terminal title draws it: a tab or two spaces are one."""
    return " ".join(text.split())
