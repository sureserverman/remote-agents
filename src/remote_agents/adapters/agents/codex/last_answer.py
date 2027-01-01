"""Read a Codex session's last answer from the shared daemon.

Measured on 0.180.0 (`docs/acceptance-last-answer.md`). `thread/turns/list` gives a thread's turns,
the newest first, to a client that has not resumed it, and the pane draws as it does alone. Only a
turn's `status` tells a finished answer: one that runs, failed or was interrupted can hold text too.
The thread is looked at first, as for a message (`message_route.look`): it must be the one the pane
has proven and still shows. Whether it is busy does not matter.
"""

from __future__ import annotations

from collections.abc import Mapping

from remote_agents.adapters.agents.codex.message_route import look
from remote_agents.adapters.agents.codex.thread_settings import CodexThreadPermissions, DaemonLine
from remote_agents.domain.models import SessionId
from remote_agents.ports.last_answer import AnswerState, LastAnswer
from remote_agents.ports.message_route import MessageRouteContext, PaneRead
from remote_agents.ports.thread_permissions import ThreadPermissionsError
from remote_agents.ports.turn_interrupt import PresentConversation

_MAX_TURNS = 100
"""Turns looked through for one with an answer. Each took 2 ms, and 14 in an older thread."""
_MAX_REPLY_BYTES = 16 << 20
"""An answer of 1.2 million characters was 1.25 MB, and a whole turn of an older thread can hold
each of its commands' output."""
_ANSWER_PHASES = (None, "final_answer")
"""A model that names no phases gives none. The others are what it says on the way."""
_NOT_WRITTEN_TO = "not materialized"


class CodexLastAnswer:
    """`LastAnswerReader` for Codex. The thread comes from `present_conversation`: the conversation
    the pane has proven, or none."""

    def __init__(
        self,
        daemon: CodexThreadPermissions,
        present_conversation: PresentConversation,
        pane_title: PaneRead,
    ) -> None:
        self._daemon = daemon
        self._present_conversation = present_conversation
        self._pane_title = pane_title

    async def read(self, session_id: SessionId) -> LastAnswer:
        thread = await self._present_conversation(session_id)
        if thread is None:
            return LastAnswer.without(AnswerState.UNPROVEN)
        try:
            async with self._daemon.connected(thread, longest=_MAX_REPLY_BYTES) as line:
                closed, _busy = await look(line, session_id, thread, self._pane_title)
                if closed is not None:
                    return LastAnswer.without(AnswerState.UNPROVEN)
                text = await _newest_answer(line, thread)
        except ThreadPermissionsError as error:
            empty = _NOT_WRITTEN_TO in error.reason
            return LastAnswer.without(AnswerState.NONE if empty else AnswerState.UNREACHABLE)
        return LastAnswer.without(AnswerState.NONE) if text is None else LastAnswer.of(text)


def last_answer(context: MessageRouteContext) -> CodexLastAnswer:
    return CodexLastAnswer(
        CodexThreadPermissions(timeout=4.0), context.present_conversation, context.pane_title
    )


async def _newest_answer(line: DaemonLine, thread: str) -> str | None:
    cursor: str | None = None
    for _turn in range(_MAX_TURNS):
        said, cursor_after = await _messages(line, thread, "summary", cursor)
        answers = _answers(said)
        if said and not answers:
            # An older thread's summary holds the turn's last message, of any phase.
            answers = _answers((await _messages(line, thread, "full", cursor))[0])
        if answers:
            return answers[-1]
        if cursor_after is None:
            return None
        cursor = cursor_after
    return None


def _answers(messages: list[Mapping[str, object]]) -> list[str]:
    return [
        text
        for each in messages
        if each.get("phase") in _ANSWER_PHASES and isinstance(text := each.get("text"), str)
    ]


async def _messages(
    line: DaemonLine, thread: str, view: str, cursor: str | None
) -> tuple[list[Mapping[str, object]], str | None]:
    """What the agent said in the one turn at `cursor`, nothing for one that did not complete, and
    where the turn before it is."""
    asked: dict[str, object] = {"threadId": thread, "limit": 1, "itemsView": view}
    if cursor is not None:
        asked["cursor"] = cursor
    listed = await line.call("thread/turns/list", asked)
    turns = listed.get("data") if isinstance(listed, Mapping) else None
    if not isinstance(turns, list) or not all(isinstance(turn, Mapping) for turn in turns):
        raise ThreadPermissionsError("unexpected reply from the Codex daemon")
    after = listed.get("nextCursor")
    items = turns[0].get("items") if turns and turns[0].get("status") == "completed" else None
    said = [
        item
        for item in (items if isinstance(items, list) else ())
        if isinstance(item, Mapping) and item.get("type") == "agentMessage"
    ]
    return said, after if isinstance(after, str) and after else None
