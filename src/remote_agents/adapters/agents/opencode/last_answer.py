"""Read an OpenCode session's last answer from the server it runs on.

Measured on 2.6.7 (`docs/acceptance-last-answer.md`). One step of the model is one `assistant`
message, and only `finish: "stop"` closes an answer: one that runs holds the text written so far.
An answer cut by the output limit goes on in the next message, so those before it belong to it.
Its `text` parts are the words; what it thought and what its tools said are not.

The server answers for any conversation, so the pane is compared last, as for a message
(`message_route.not_shown`): the owner may have left the one the session was launched on.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.message_route import TITLE_PREFIX, not_shown
from remote_agents.domain.models import SessionId
from remote_agents.ports.last_answer import AnswerState, LastAnswer
from remote_agents.ports.message_route import MessageRouteContext, PaneRead

_MAX_PAGES = 100
"""Pages of ten messages looked through for an answer. Each took 1.2 ms."""


class _Unreadable(Exception):
    """The server did not give a page of messages."""


class OpenCodeLastAnswer:
    """`LastAnswerReader` for OpenCode, through each session's own server."""

    def __init__(self, control: OpenCodeControl | None, pane_title: PaneRead) -> None:
        self._control = control
        """None for a generation that runs no server."""
        self._pane_title = pane_title

    async def read(self, session_id: SessionId) -> LastAnswer:
        if self._control is None or await self._control.servers.address(session_id) is None:
            return LastAnswer.without(AnswerState.UNREACHABLE)
        target = await self._control.target(session_id)
        if target is None:
            return LastAnswer.without(AnswerState.UNPROVEN)
        api, conversation = target
        try:
            text = await _newest_answer(api, conversation)
        except _Unreadable:
            return LastAnswer.without(AnswerState.UNREACHABLE)
        if text is None and not (await self._pane_title(session_id)).startswith(TITLE_PREFIX):
            # The pane names no conversation: this one has no title yet, or is not created.
            return LastAnswer.without(AnswerState.NONE)
        status, held = await api.session(conversation)
        if status not in (200, 404):
            return LastAnswer.without(AnswerState.UNREACHABLE)
        if await not_shown(api, conversation, held, lambda: self._pane_title(session_id)):
            return LastAnswer.without(AnswerState.UNPROVEN)
        return LastAnswer.without(AnswerState.NONE) if text is None else LastAnswer.of(text)


def last_answer(context: MessageRouteContext) -> OpenCodeLastAnswer:
    servers = context.servers.get("opencode")
    control = None if servers is None else OpenCodeControl(servers, context.activity_directory)
    return OpenCodeLastAnswer(control, context.pane_title)


async def _newest_answer(api: OpenCodeApi, conversation: str) -> str | None:
    found: list[str] = []
    """The answer's messages, the last one first."""
    async for message in _newest_first(api, conversation):
        kind, finish = message.get("type"), message.get("finish")
        if found and kind == "synthetic":
            continue
        if found and not (kind == "assistant" and finish == "length"):
            break
        if kind != "assistant" or message.get("error") or finish not in ("stop", "length"):
            continue
        text = _text(message)
        if found or (finish == "stop" and text.strip()):
            found.append(text)
    return "".join(reversed(found)) if found else None


async def _newest_first(api: OpenCodeApi, conversation: str) -> AsyncIterator[Mapping[str, Any]]:
    cursor: str | None = None
    for _page in range(_MAX_PAGES):
        status, messages, cursor = await api.messages(conversation, cursor)
        if status == 404:
            return  # OpenCode creates the conversation at its first prompt
        if messages is None:
            raise _Unreadable
        for message in messages:
            yield message
        if cursor is None:
            return


def _text(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    return "\n\n".join(
        part["text"]
        for part in (content if isinstance(content, list) else ())
        if isinstance(part, Mapping)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    )
