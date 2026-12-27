"""Claude's permission ask, held by its own hook until the owner answers it.

Claude draws its question and runs the `PermissionRequest` hook at the same moment, and takes
whichever answer comes first: the owner's in the pane, or the decision the hook prints (2.1.357,
`docs/acceptance-2026-12-21-claude-ask-answer.md`). So the hook writes down what is asked, waits,
and prints a decision only when the service hands it the owner's press (`ask_answer`). It prints
nothing in every other case, and the question stays in the pane.

Files per asker, in a private directory, all the owner's alone. The main conversation has
`<session>.ask` and `<session>.answer`. A helper agent has files named by the asker's name,
`<session>.<asker>.ask`, `<session>.<asker>.answer`, and `<session>.<asker>.ack`, where the
asker is a digest of its `agent_id` and never the id itself:

- `<session>.ask` (or `<session>.<asker>.ask`), written by the hook and kept locked while it
  waits. A file nobody locks is an ask nobody waits on. A newer ask from the same asker takes
  its older file away, even when it is not itself held here, and the service takes away one
  whose question has left the pane; its hook then leaves.
- `<session>.answer` (or `<session>.<asker>.answer`), written by the service for one ask, named
  by that ask's own token. Whoever removes it owns it: the hook takes the answer, or the service
  takes it back.
- `<session>.<asker>.ack`, only for a helper, written by the service when it has seen the
  helper's question. A helper's hook waits for this acknowledgement for `HELPER_ACK_SECONDS`;
  without it the hook leaves at once. With it the hook waits at most `HELPER_WAIT_SECONDS` for
  an answer to its own name.

The hook loads this module only for an ask, so it imports nothing the hook does not need.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import select
import signal
import stat
import time
from collections.abc import Mapping
from pathlib import Path

from remote_agents.adapters.agents.claude.hooks import ASK_TIMEOUT_SECONDS
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

ASKS_DIRECTORY = "asks"
#: The hook leaves by itself this long before Claude would end it (`hooks.ASK_TIMEOUT_SECONDS`).
_LEAVES_BEFORE = 60
_POLL_SECONDS = 0.25
#: How long a helper's hook waits for an answer once the service has acknowledged its question.
HELPER_WAIT_SECONDS = 30
#: How long a helper's hook waits for the service's acknowledgement before it leaves at once.
HELPER_ACK_SECONDS = 3.0
_ASKER_NAME = re.compile(r"[0-9a-f]{16}")


def asker_name(agent_id: str) -> str:
    """A helper's name in its file names: a digest of its `agent_id`, never the id itself."""
    return hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:16]


def is_asker_name(value: str) -> bool:
    """Whether `value` is the shape `asker_name` returns."""
    return bool(_ASKER_NAME.fullmatch(value))


#: Tools whose question is a choice of its own. `allow` left the first one open; the second was
#: never measured. Their hook reports the ask and does not wait.
_NOT_ANSWERED = frozenset({"AskUserQuestion", "ExitPlanMode"})
#: What a `Bash` ask may carry and still be only its command: Claude's description of it, how long
#: it may run and whether in the background. Anything else is shown.
_PLAIN_BASH = frozenset({"command", "description", "timeout", "run_in_background"})

_MAXIMUM_BYTES = 64 * 1024
_DECISIONS = ("allow", "deny")
_ENDINGS = (signal.SIGTERM, signal.SIGHUP)


def asked_for(tool: object, given: object) -> tuple[str, ...] | None:
    """Everything the ask is about, as the owner reads it, or None for one not answered here.

    A command is shown as it is. Any other tool's input is shown as its own JSON, whole: a line
    break inside a file's new text then cannot pass for another field."""
    if not isinstance(tool, str) or tool in _NOT_ANSWERED or not isinstance(given, Mapping):
        return None
    command = given.get("command")
    if tool == "Bash" and isinstance(command, str) and set(given) <= _PLAIN_BASH:
        return (command,)
    return (json.dumps(given, ensure_ascii=False, indent=1),) if given else None


class WaitingHook:
    """The hook's side: one ask written down, and the wait for its answer."""

    def __init__(
        self,
        directory: Path,
        session: str,
        token: str,
        descriptor: int,
        asker: str | None = None,
    ) -> None:
        self._asker = asker
        stem = session if asker is None else f"{session}.{asker}"
        self._ask = directory / f"{stem}.ask"
        self._answer = directory / f"{stem}.answer"
        self._ack = directory / f"{stem}.ack" if asker is not None else None
        self._token = token
        self._descriptor = descriptor
        self._turns = FileTurnMarkers(directory.parent)
        self._session = session
        self._turn = self._turns.started_at(session)
        self._parent = os.getppid()
        self._started = time.monotonic()
        # Claude ends the hook with SIGTERM when the owner presses `Esc`, and a pane that is
        # closed sends SIGHUP. Only noted: the event is still recorded, and the wait then ends
        # as on any other end, taking what was asked off the disk.
        self._ended = False
        self._previous = {one: signal.signal(one, self._end) for one in _ENDINGS}

    @classmethod
    def open(
        cls, activity_directory: Path, session_id: str, document: Mapping[str, object]
    ) -> WaitingHook | None:
        """Write the ask down and lock it, or None when it is not answered from outside.

        `document` may be only the ids of a payload too long to read: then there is nothing to
        show, and nothing to answer."""
        session = safe_session_id(session_id)
        if session is None or not _asks_in_the_pane(activity_directory, session, document):
            return None
        directory = open_private_directory(activity_directory / ASKS_DIRECTORY)
        if directory is None:
            return None
        asker: str | None = None
        if "agent_id" in document:
            agent_id = document.get("agent_id")
            if not isinstance(agent_id, str) or not agent_id:
                return None
            asker = asker_name(agent_id)
            stem = f"{session}.{asker}"
        else:
            stem = session
        # A newer question than the one an earlier hook may be waiting on, held or not. Only
        # the same asker's: a helper's question never replaces the main conversation's or
        # another helper's.
        _remove(directory / f"{stem}.ask")
        tool = document.get("tool_name")
        text = asked_for(tool, document.get("tool_input"))
        if text is None:
            return None
        token = os.urandom(16).hex()
        content = json.dumps({"ask": token, "tool": tool, "text": text}).encode()
        if len(content) > _MAXIMUM_BYTES:
            return None
        pending = directory / f".pending-{token}"
        descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.write(descriptor, content)
            waiting = cls(directory, session, token, descriptor, asker)
            os.replace(pending, directory / f"{stem}.ask")
        except BaseException:
            _remove(pending)
            os.close(descriptor)
            raise
        return waiting

    def wait(self, seconds: float = ASK_TIMEOUT_SECONDS - _LEAVES_BEFORE) -> str | None:
        """What to print: the owner's decision in Claude's words, or None to print nothing."""
        started = time.monotonic()
        if self._asker is None:
            deadline = started + seconds
        else:
            deadline = min(started + seconds, self._started + HELPER_WAIT_SECONDS)
        try:
            if self._asker is not None and not self._acknowledged():
                ack_deadline = min(started + HELPER_ACK_SECONDS, deadline)
                while not self._acknowledged():
                    if time.monotonic() >= ack_deadline or not self._still_asked():
                        return None
                    time.sleep(_POLL_SECONDS)
            while time.monotonic() < deadline and self._still_asked():
                decision = self._taken()
                if decision is not None:
                    return _printed(decision)
                time.sleep(_POLL_SECONDS)
            return None
        finally:
            if self._is_ours():
                _remove(self._ask)
                if self._ack is not None:
                    _remove(self._ack)
            os.close(self._descriptor)
            for one, handler in self._previous.items():
                signal.signal(one, handler)

    def _end(self, *_: object) -> None:
        self._ended = True

    def _acknowledged(self) -> bool:
        if self._ack is None:
            return True
        said = private_document(self._ack)
        return isinstance(said, dict) and set(said) == {"ask"} and said["ask"] == self._token

    def _still_asked(self) -> bool:
        """False once the ask is over or nobody is left to read an answer: a newer ask took its
        place, the turn ended or another began, or Claude itself has gone."""
        return (
            not self._ended
            and self._is_ours()
            and self._turns.started_at(self._session) == self._turn
            and os.getppid() == self._parent
            and not _reader_gone()
        )

    def _is_ours(self) -> bool:
        try:
            return os.path.samestat(os.lstat(self._ask), os.fstat(self._descriptor))
        except OSError:
            return False

    def _taken(self) -> str | None:
        """The decision left for this very ask, taken by removing it. One left for another ask is
        the service's to take back; anything else there is removed and answers nothing."""
        said = private_document(self._answer)
        if said is _ABSENT:
            return None
        left_for = said.get("ask") if isinstance(said, dict) else None
        if isinstance(left_for, str) and left_for != self._token:
            return None
        try:
            os.unlink(self._answer)
        except OSError:
            return None  # the service took it back
        if not isinstance(said, dict) or set(said) != {"ask", "decision"}:
            return None
        decision = said["decision"]
        return decision if said["ask"] == self._token and decision in _DECISIONS else None


def _asks_in_the_pane(
    activity_directory: Path, session: str, document: Mapping[str, object]
) -> bool:
    """Whether the asking Claude is the one this pane runs, and not one a tool started inside it.

    A nested one inherits the pane's session and draws no question there: waiting would only hold
    it up, and take the pane's own ask away (as DEC-104 and DEC-127 tell the two apart)."""
    agent = safe_session_id(document.get("session_id"))
    owner = FileTurnMarkers(activity_directory).owner(session)
    if owner is None:  # no turn marked, or one nobody named
        owner = FileConversationMarks(activity_directory).latest(session)
    return agent is not None and agent == owner


def _printed(decision: str) -> str:
    chosen: dict[str, str] = {"behavior": decision}
    if decision == "deny":
        chosen["message"] = "The owner refused this from their phone."
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": chosen}}
    )


def _reader_gone() -> bool:
    """Whether the other end of the hook's own output is closed: Claude is not there any more."""
    try:
        poller = select.poll()
        poller.register(1, select.POLLHUP)  # macOS tells of a hang-up only when asked
        return bool(poller.poll(0))
    except (OSError, ValueError):
        return True


#: No file at all, which is not the same as one that says nothing usable.
_ABSENT = object()


def private_document(path: Path) -> object:
    """The JSON in one owner-only regular file, `_ABSENT` with no file, None for anything else."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return _ABSENT
    except OSError:
        return None
    try:
        return document_in(descriptor)
    finally:
        os.close(descriptor)


def document_in(descriptor: int) -> object:
    status = os.fstat(descriptor)
    if (
        not stat.S_ISREG(status.st_mode)
        or status.st_uid != os.getuid()
        or status.st_mode & 0o077
        or status.st_size > _MAXIMUM_BYTES
    ):
        return None
    try:
        return json.loads(os.read(descriptor, _MAXIMUM_BYTES))
    except (OSError, ValueError, RecursionError):
        return None


def _remove(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass
