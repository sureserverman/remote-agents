"""The service's side of Claude's permission ask: read what a hook waits on, hand it the answer.

The hook's side, and the two files both use, are `ask_hook`'s.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from remote_agents.adapters.agents.claude.ask_hook import (
    ASKS_DIRECTORY,
    document_in,
    is_asker_name,
)
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import (
    AskAnswerContext,
    AskDelivery,
    AskPane,
    AskUnreadable,
)
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

#: Claude draws the question as it starts the hook; by this many seconds it is there or over.
_DRAWN_WITHIN = 5.0
_DECISIONS = {PermissionAnswer.ONCE: "allow", PermissionAnswer.REJECT: "deny"}


#: A file older than this that its writer never put in place, or nobody took, is nobody's.
_ABANDONED_AFTER = 3600.0


def ask_answers(context: AskAnswerContext) -> ClaudeAskAnswers:
    answers = ClaudeAskAnswers(context.activity_directory, context.pane)
    answers.clear_abandoned()
    return answers


@dataclass(frozen=True, slots=True)
class ClaudeAskAnswers:
    """`AskAnswers` for Claude: the waiting hook's ask, while the pane still shows a question."""

    activity_directory: Path
    pane: AskPane
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    now: Callable[[], float] = time.time
    #: How long the hook has to take an answer (it looks four times a second), and the pane to
    #: close its question after that.
    taken_within: float = 3.0
    closed_within: float = 5.0

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        self.clear_abandoned()
        found = self._waiting_any(session_id)
        if found is None:
            return None
        waiting, asker = found
        token, tool, text = waiting
        if asker is None:
            # A Yes in the pane does not end the hook, so the ask is over once its question is
            # gone. A helper's question is not drawn until its hook has left, so its ask file
            # staying locked is what says the helper still waits.
            shown = await self.pane.shows_dialog(session_id)
            if shown is None:
                raise AskUnreadable("the pane could not be read")
            if not shown:
                self._end_if_over(session_id, token)
                return None
        return PendingPermission(
            request_id=token,
            action=tool,
            resources=text,
            generation=sha256(f"{session_id}\0{token}".encode()).hexdigest(),
            payload_digest=sha256(json.dumps([tool, *text]).encode()).hexdigest(),
        )

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        decision = _DECISIONS.get(answer)
        if decision is None or request_id != expected.request_id:
            return AskDelivery.NOT_SENT
        found = self._find_ask(session_id, request_id)
        if found is None:
            return AskDelivery.NOT_SENT
        _, asker = found
        try:
            left = self._leave(session_id, request_id, decision, asker)
        except OSError:
            left = None
        if left is None:
            return AskDelivery.NOT_SENT
        for _ in range(round(self.taken_within / 0.1)):
            if not left.exists():
                break
            await self.sleep(0.1)
        else:
            try:
                os.unlink(left)
                return AskDelivery.NOT_SENT  # taken back: no hook read it
            except FileNotFoundError:
                pass  # read at the last moment
        if asker is not None:
            for _ in range(round(self.closed_within / 0.2)):
                if self._find_ask(session_id, request_id) is None:
                    return AskDelivery.TAKEN
                await self.sleep(0.2)
            return AskDelivery.UNCONFIRMED
        for _ in range(round(self.closed_within / 0.2)):
            if await self.pane.shows_dialog(session_id) is False:
                return AskDelivery.TAKEN
            newer = self._waiting(session_id)
            if newer is not None and newer[0] != request_id:
                return AskDelivery.TAKEN
            await self.sleep(0.2)
        return AskDelivery.UNCONFIRMED

    def clear_abandoned(self) -> None:
        """Take what was asked off the disk where a hook was killed before it could, whichever
        session it was for. Done at every start and at every look for an ask."""
        directory = self.activity_directory / ASKS_DIRECTORY
        try:
            left = [Path(entry.path) for entry in os.scandir(directory)]
        except OSError:
            return
        for path in left:
            if path.suffix == ".ask":
                self._asked(path)
                continue
            try:
                if self.now() - path.lstat().st_mtime > _ABANDONED_AFTER:
                    path.unlink()
            except OSError:
                pass

    def _end_if_over(self, session_id: SessionId, token: str) -> None:
        """Take away an ask whose question is not on the pane, so that its hook leaves and no
        later dialog can pass for it. A young one may only not have been drawn yet."""
        path = self.activity_directory / ASKS_DIRECTORY / f"{session_id}.ask"
        try:
            if self.now() - path.stat().st_mtime < _DRAWN_WITHIN:
                return
            waiting = self._waiting(session_id)
            if waiting is not None and waiting[0] == token:
                path.unlink()
        except OSError:
            pass

    def _leave(
        self, session_id: SessionId, token: str, decision: str, asker: str | None = None
    ) -> Path | None:
        """Put the owner's decision where that ask's hook looks, whole and owner-only."""
        directory = open_private_directory(self.activity_directory / ASKS_DIRECTORY)
        if directory is None:
            return None
        pending = directory / f".pending-{os.urandom(16).hex()}"
        stem = f"{session_id}" if asker is None else f"{session_id}.{asker}"
        place = directory / f"{stem}.answer"
        descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.write(descriptor, json.dumps({"ask": token, "decision": decision}).encode())
        finally:
            os.close(descriptor)
        os.replace(pending, place)
        return place

    def _waiting(self, session_id: SessionId) -> tuple[str, str, tuple[str, ...]] | None:
        return self._asked(self.activity_directory / ASKS_DIRECTORY / f"{session_id}.ask")

    def _helper_asks(self, session_id: SessionId) -> list[tuple[str, Path]]:
        """Every helper ask file named for this session, by its asker's digest."""
        directory = self.activity_directory / ASKS_DIRECTORY
        try:
            names = [entry.name for entry in os.scandir(directory)]
        except OSError:
            return []
        prefix = f"{session_id}."
        found = []
        for name in names:
            if not name.startswith(prefix) or not name.endswith(".ask"):
                continue
            asker = name[len(prefix) : -len(".ask")]
            if is_asker_name(asker):
                found.append((asker, directory / name))
        return found

    def _waiting_any(
        self, session_id: SessionId
    ) -> tuple[tuple[str, str, tuple[str, ...]], str | None] | None:
        main = self._waiting(session_id)
        if main is not None:
            return main, None
        candidates = []
        for asker, path in self._helper_asks(session_id):
            asked = self._asked(path)
            if asked is None:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            candidates.append((mtime, asker, asked))
        if not candidates:
            return None
        _, asker, asked = max(candidates, key=lambda item: item[0])
        return asked, asker

    def _find_ask(
        self, session_id: SessionId, token: str
    ) -> tuple[tuple[str, str, tuple[str, ...]], str | None] | None:
        main = self._waiting(session_id)
        if main is not None and main[0] == token:
            return main, None
        for asker, path in self._helper_asks(session_id):
            asked = self._asked(path)
            if asked is not None and asked[0] == token:
                return asked, asker
        return None

    def _asked(self, path: Path) -> tuple[str, str, tuple[str, ...]] | None:
        return _waiting_ask(path)


def _waiting_ask(path: Path) -> tuple[str, str, tuple[str, ...]] | None:
    """The ask a live hook is waiting on. One whose hook has died is emptied: what it held is
    no longer needed, and through its own descriptor a newer ask is never touched."""
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            os.ftruncate(descriptor, 0)
            return None
        asked = document_in(descriptor)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if not isinstance(asked, dict) or set(asked) != {"ask", "tool", "text"}:
        return None
    token, tool, text = asked["ask"], asked["tool"], asked["text"]
    if (
        safe_session_id(token) is None
        or not isinstance(tool, str)
        or not isinstance(text, list)
        or not all(isinstance(line, str) for line in text)
    ):
        return None
    return token, tool, tuple(text)


def acknowledge_helper_asks(activity_directory: Path) -> tuple[Path, ...]:
    """Acknowledge every live helper ask under its own name, and return those ask files.

    A helper's hook waits for its `<session>.<asker>.ack` before it waits for an answer. One
    whose hook has died is emptied by `_waiting_ask` and acknowledges nothing."""
    directory = activity_directory / ASKS_DIRECTORY
    try:
        names = sorted(entry.name for entry in os.scandir(directory))
    except OSError:
        return ()
    acknowledged: list[Path] = []
    for name in names:
        if not name.endswith(".ask"):
            continue
        session, sep, asker = name[: -len(".ask")].partition(".")
        if not sep or safe_session_id(session) is None or not is_asker_name(asker):
            continue
        path = directory / name
        asked = _waiting_ask(path)
        if asked is None:
            continue
        token, _tool, _text = asked
        if not _acknowledge(path.with_suffix(".ack"), token):
            continue
        acknowledged.append(path)
    return tuple(acknowledged)


def _acknowledge(place: Path, token: str) -> bool:
    """Write the service's acknowledgement for one ask, whole and owner-only."""
    directory = open_private_directory(place.parent)
    if directory is None:
        return False
    pending = directory / f".pending-{os.urandom(16).hex()}"
    descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        os.write(descriptor, json.dumps({"ask": token}).encode())
    finally:
        os.close(descriptor)
    try:
        os.replace(pending, place)
    except OSError:
        try:
            os.unlink(pending)
        except OSError:
            pass
        return False
    return True
