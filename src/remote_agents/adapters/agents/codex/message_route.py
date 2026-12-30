"""Codex's own way in for a message: a turn started on the daemon its pane is attached to.

Measured on 0.180.0 (`docs/acceptance-codex-message-route.md`). The pane draws a turn a second
client starts as its own, runs it under the thread's preset and under what the owner picked in the
pane, and still asks its questions once that client has gone. A draft stays.

**Only the conversation the pane has proven is addressed** (DEC-207), and nothing else names one.
That proof can be out of date: a `/new` is noticed at the next look at the daemon, and a `/resume`
only at that conversation's next turn. A message sent to the one left behind runs where nobody
sees it. The pane's title changes at once, so one that does not read as the proven conversation, or
that another in the folder would share, closes the route. The message is then pasted into what the
owner sees.

**A turn is never joined.** The daemon takes a message sent during one into it, so a running turn is
looked for first. One that starts in the milliseconds between is joined.

The request holds the text and nothing that sets a model, a sandbox or an approval policy: each
would replace the owner's choice for every later turn too (DEC-139).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any

from remote_agents.adapters.agents.codex.hooks import ACTION_REQUIRED_TITLE
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import PaneRead, RouteState, RouteUnusable
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import PresentConversation

_SEPARATOR = " | "
_SPINNER = re.compile(r"^[\u2800-\u28ff] ")
"""What leads the title while a turn runs."""
_CUT_MARK = "..."
_CUT_AT_LEAST = 40
"""A long name is drawn as its first 45 characters or so and the mark. A shorter one that ends in
the mark is whole."""


class CodexMessageRoute:
    """`MessageRoute` for Codex. The thread comes from `present_conversation`: the conversation the
    pane has proven, or none (as `CodexTurnInterrupt`)."""

    words = "through its daemon"

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
        pane_title: PaneRead,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation
        self._pane_title = pane_title

    async def ready(self, session_id: SessionId) -> RouteState:
        thread = await self._present_conversation(session_id)
        if thread is None:
            return RouteState.unavailable("no_conversation")
        try:
            async with self._daemon.connected(thread) as line:
                closed, _busy = await self._look(line, session_id, thread)
        except ThreadPermissionsError:
            closed = "no_daemon"
        return RouteState.ready() if closed is None else RouteState.unavailable(closed)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        thread = await self._thread(session_id)
        closed: str | None = "no_daemon"
        delivery: PromptDelivery | None = None
        try:
            async with self._daemon.connected(thread) as line:
                closed, busy = await self._look(line, session_id, thread)
                if closed is None and busy is not None:
                    delivery = PromptDelivery(PromptOutcome.REFUSED, busy)
                elif closed is None:
                    # From here on, only a reply says what became of the message.
                    delivery = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)
                    try:
                        reply = await line.call("turn/start", _turn(thread, text, token))
                    except ThreadPermissionsError as refused:
                        # The daemon's own answer that it started nothing.
                        closed, delivery = refused.reason, None
                    else:
                        if _started(reply):
                            delivery = PromptDelivery(PromptOutcome.SENT)
        except ThreadPermissionsError:
            pass  # the connection ended: `delivery` says whether the message had left
        if delivery is None:
            raise RouteUnusable(closed)
        return delivery

    async def _thread(self, session_id: SessionId) -> str:
        try:
            thread = await self._present_conversation(session_id)
        except Exception as error:
            raise RouteUnusable("the session's thread could not be read") from error
        if thread is None:
            raise RouteUnusable("no_conversation")
        return thread

    async def _look(
        self, line: DaemonLine, session_id: SessionId, thread: str
    ) -> tuple[str | None, PromptReason | None]:
        """Why a turn started now would not be the pane's own, and what keeps one from starting.

        The title and then the thread come last, right before the turn: the owner may be at the
        pane."""
        others = await _others(line, thread)
        title = await self._pane_title(session_id)
        own = await _read(line, thread)
        if own is None:
            return "not_loaded", None
        if not _shows(title, own):
            return "another_conversation", None
        if others is None or any(
            other["cwd"] == own["cwd"] and _shows(title, other) for other in others
        ):
            return "ambiguous_title", None
        if own["status"]["type"] != "active":
            return None, None
        return None, PromptReason.DIALOG if own["status"].get("activeFlags") else PromptReason.BUSY


def _turn(thread: str, text: str, token: str) -> dict[str, object]:
    return {
        "threadId": thread,
        "input": [{"type": "text", "text": text}],
        "clientUserMessageId": token,
    }


def _started(reply: object) -> bool:
    turn = reply.get("turn") if isinstance(reply, Mapping) else None
    return isinstance(turn, Mapping) and isinstance(turn.get("id"), str) and bool(turn["id"])


async def _others(line: DaemonLine, thread: str) -> list[Mapping[str, Any]] | None:
    """Every other loaded thread a pane can show: no sub-agent's, and not the one that writes a
    title. None when the daemon has more than it listed."""
    listed = await line.call("thread/loaded/list", {})
    ids = listed.get("data") if isinstance(listed, Mapping) else None
    if not isinstance(ids, list):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    if listed.get("nextCursor"):
        return None
    read = [await _read(line, each) for each in ids if each != thread]
    return [
        each
        for each in read
        if each is not None and not each.get("parentThreadId") and not each.get("ephemeral")
    ]


async def _read(line: DaemonLine, thread: str) -> Mapping[str, Any] | None:
    """What the daemon says of `thread`, its folder resolved, or None once it has let it go."""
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
    return {**about, "cwd": os.path.realpath(about["cwd"])}


def _shows(title: str, thread: Mapping[str, Any]) -> bool:
    """Whether a pane titled `title` may show `thread`: `<name> | <project>`, or the project alone
    for a conversation nobody has written to."""
    drawn = _flat(title)
    drawn = _SPINNER.sub("", drawn)
    drawn = ACTION_REQUIRED_TITLE.sub("", drawn)
    name = _flat(thread["name"] or "")
    if not name:
        return drawn == _flat(os.path.basename(thread["cwd"]))
    shown = drawn.rpartition(_SEPARATOR)[0]
    if shown == name:
        return True
    cut = len(shown) > _CUT_AT_LEAST and shown.endswith(_CUT_MARK)
    return cut and name.startswith(shown.removesuffix(_CUT_MARK).rstrip())


def _flat(text: str) -> str:
    """A name as a terminal title draws it: a tab or two spaces are one."""
    return " ".join(text.split())
