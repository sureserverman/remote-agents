"""Pi's own way in for a message: a file that this project's extension hands to it.

Pi has no server, and its SDK starts a session with no pane. The one code of ours inside a pane's Pi
is the extension (`extension.py`), which looks into the session's inbox. Measured on 1.12.0
(`docs/acceptance-pi-message-route.md`): the message starts a turn in the conversation the pane
shows, drawn as if it were typed, and a draft stays.

**One message is one file**, `<token>.msg`. Whoever renames or removes it first has it: the
extension takes it to give it to Pi, or this route takes it back after the wait. So a message that
was taken back can be typed, and one that was not is never sent again.

**Pi's call answers nothing**, so the extension says `sent` only once Pi tells of that message. One
that Pi refused without a word (no login, say) has no answer, and is unconfirmed.

**A message for the turn that runs is `<token>.steer`** (`docs/acceptance-steer.md`). The extension
says `sent` once it waits in Pi, for the turn reads it only at its next step. An idle Pi would
start a turn with it, so the extension answers `idle` and does not hand it over.

**A pane keeps the extension it was started with.** After an upgrade that is an earlier one, or one
with no inbox at all, until Pi starts again. The extension's mark says which it is, and only this
release's own is used.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Literal

from remote_agents.adapters.agents.pi.extension import EXTENSION_VERSION, MESSAGE_BYTES
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.message_route import RouteState, RouteUnusable
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

INBOX_DIRECTORY = "pi-inbox"
"""Under the activity directory."""

_READY = "ready"
_WAIT_SECONDS = 5.0
_GRACE_SECONDS = 2.0
"""More for a message that was taken as the wait ended."""
_POLL_SECONDS = 0.05
_ANSWER_BYTES = 1024


class PiMessageRoute:
    """`MessageRoute` for Pi, over the sessions' inboxes."""

    words = "through this project's extension"
    steers = True

    def __init__(
        self,
        inboxes: MessageInboxes,
        *,
        wait: float = _WAIT_SECONDS,
        grace: float = _GRACE_SECONDS,
    ) -> None:
        self._inboxes = inboxes
        self._wait = wait
        self._grace = grace

    async def ready(self, session_id: SessionId) -> RouteState:
        with self._inboxes.opened(session_id) as inbox:
            closed = _closed(inbox)
        return RouteState.ready() if closed is None else RouteState.unavailable(closed)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._hand_over(session_id, text, token, "msg")

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        return await self._hand_over(session_id, text, token, "steer")

    async def _hand_over(
        self, session_id: SessionId, text: str, token: str, kind: Literal["msg", "steer"]
    ) -> PromptDelivery:
        with self._inboxes.opened(session_id) as inbox:
            closed = _closed(inbox)
            if inbox is None or closed is not None:
                raise RouteUnusable(closed)
            message, answer = f"{token}.{kind}", f"{token}.done"
            try:
                _put(inbox, message, text)
                word = await _answered(inbox, answer, self._wait)
                if word is None:
                    if _removed(inbox, message):
                        raise RouteUnusable("not_taken")
                    word = await _answered(inbox, answer, self._grace)
            finally:
                for name in (message, answer):
                    _removed(inbox, name)
        if word == "failed":
            raise RouteUnusable("not_accepted")
        if word == "busy":
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        if word == "idle":
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NO_TURN)
        if word == "sent":
            return PromptDelivery(PromptOutcome.SENT)
        return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


def _closed(inbox: int | None) -> str | None:
    """Why no message can be handed over now, or None when one can."""
    if inbox is None:
        return "no_inbox"
    try:
        said = json.loads(_read(inbox, _READY) or "")
        pid, version = said["pid"], said["version"]
    except (ValueError, TypeError, KeyError):
        return "not_loaded"
    if version != EXTENSION_VERSION:
        return "another_extension"
    return None if type(pid) is int and pid > 0 and _runs(pid) else "gone"


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


def _put(inbox: int, name: str, text: str) -> None:
    """Leave the message whole or not at all. Raises `RouteUnusable` when nothing was left."""
    part = f"{name}.part"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        content = text.encode()
        if len(content) > MESSAGE_BYTES:
            raise RouteUnusable("too_long")
        with os.fdopen(os.open(part, flags, 0o600, dir_fd=inbox), "wb") as file:
            file.write(content)
        os.rename(part, name, src_dir_fd=inbox, dst_dir_fd=inbox)
    except (OSError, UnicodeEncodeError) as error:
        _removed(inbox, part)
        raise RouteUnusable("not_written") from error


async def _answered(inbox: int, name: str, wait: float) -> str | None:
    loop = asyncio.get_running_loop()
    end = loop.time() + wait
    while (word := _read(inbox, name)) is None and loop.time() < end:
        await asyncio.sleep(_POLL_SECONDS)
    return word


def _read(inbox: int, name: str) -> str | None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with contextlib.suppress(OSError, UnicodeDecodeError):
        with os.fdopen(os.open(name, flags, dir_fd=inbox), "rb") as file:
            return file.read(_ANSWER_BYTES).decode()
    return None


def _removed(inbox: int, name: str) -> bool:
    try:
        os.unlink(name, dir_fd=inbox)
    except OSError:
        return False
    return True
