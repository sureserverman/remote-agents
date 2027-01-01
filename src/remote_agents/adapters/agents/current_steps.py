"""`CurrentSteps` as one 0600 file for each session, under `<activity directory>/steps/`.

Three kinds of program write here: the service, our hooks, and the files we generate for OpenCode
and Pi, which write the same JSON themselves:

    {"step": {"kind": "command", "text": "make test", "began_ms": 1798751700250, "call": "c1"},
     "plan": {"done": 3, "total": 7}}

Either half may be missing. A program that writes it cuts the text to 160 characters first,
because a file over `_FILE_BYTES` is not read at all. It writes under a name that starts with
`.pending-` and renames that, because only those are collected when it is killed. A session
has one writer, or two that name the same calls: Claude's hook, and the service for its export.

Nothing a file says is believed as it stands: the text is cleaned and cut again as it is read, and
a file that makes no sense is no step. The rules of the turn markers (`turn_markers`) hold for
every open: no link is followed and nothing waits. A turn's end removes the file there, in
`FileTurnMarkers.end`, and so does the start of the next turn.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.adapters.agents.turn_markers import (
    STEPS_DIRECTORY,
    _clear_abandoned,
    _is_real_directory,
)
from remote_agents.ports.current_step import (
    CurrentStep,
    CurrentWork,
    PlanProgress,
    StepKind,
    step_text,
)
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

#: More than 160 characters take with every one escaped, beside an id and a plan.
_FILE_BYTES = 8192
_CALL_CHARACTERS = 256
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class FileCurrentSteps:
    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / STEPS_DIRECTORY

    def put(self, session_id: str, said: CurrentStep | PlanProgress) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        before = self.read(name)
        step, plan = (None, None) if before is None else (before.step, before.plan)
        if isinstance(said, PlanProgress):
            plan = said
        else:
            step = said
        self._write(name, step, plan)

    def read(self, session_id: str) -> CurrentWork | None:
        name = safe_session_id(session_id)
        if name is None or not _is_real_directory(self._directory):
            return None
        try:
            file = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            about = os.fstat(file)
            private = stat.S_ISREG(about.st_mode) and stat.S_IMODE(about.st_mode) == 0o600
            if not private or about.st_uid != os.getuid():
                return None
            raw = os.read(file, _FILE_BYTES + 1)
        except OSError:
            return None
        finally:
            os.close(file)
        if len(raw) > _FILE_BYTES:
            return None
        try:
            document = json.loads(raw)
        except (ValueError, RecursionError):
            return None
        if not isinstance(document, dict):
            return None
        step, plan = _step(document.get("step")), _plan(document.get("plan"))
        if step is None and plan is None:
            return None
        return CurrentWork(step, plan, datetime.fromtimestamp(about.st_mtime, UTC))

    def clear(self, session_id: str, *, call: str | None = None) -> None:
        name = safe_session_id(session_id)
        if name is None or not _is_real_directory(self._directory):
            return
        if call is not None:
            now = self.read(name)
            if now is None or now.step is None or now.step.call != call[:_CALL_CHARACTERS]:
                return
            if now.plan is not None:
                self._write(name, None, now.plan)
                return
        self._remove(name)

    def forget_except(self, kept: frozenset[str]) -> None:
        """Remove the file of every session not in `kept`, and what a killed writer left."""
        if not _is_real_directory(self._directory):
            return
        try:
            entries = list(os.scandir(self._directory))
        except OSError:
            return
        _clear_abandoned(entries)
        for entry in entries:
            if safe_session_id(entry.name) is not None and entry.name not in kept:
                self._remove(entry.name)

    def _remove(self, name: str) -> None:
        try:
            os.unlink(self._directory / name)
        except OSError:
            return

    def _write(self, name: str, step: CurrentStep | None, plan: PlanProgress | None) -> None:
        document: dict[str, object] = {}
        if step is not None:
            document["step"] = {
                "kind": step.kind.value,
                "text": step_text(step.text),
                "began_ms": (step.began_at - _EPOCH) // timedelta(milliseconds=1),
                "call": step.call[:_CALL_CHARACTERS],
            }
        if plan is not None:
            document["plan"] = {"done": plan.done, "total": plan.total}
        directory = open_private_directory(self._directory)
        if directory is None:
            return
        temporary = directory / f".pending-{os.urandom(6).hex()}"
        try:
            file = os.open(temporary, _CREATE, 0o600)
        except OSError:
            return
        try:
            try:
                os.write(file, json.dumps(document).encode())
            finally:
                os.close(file)
            os.replace(temporary, directory / name)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                return


def _step(said: object) -> CurrentStep | None:
    if not isinstance(said, dict):
        return None
    text, began, call = said.get("text", ""), said.get("began_ms"), said.get("call", "")
    if type(began) is not int or not isinstance(text, str) or not isinstance(call, str):
        return None
    try:
        began_at = _EPOCH + timedelta(milliseconds=began)
        return CurrentStep(StepKind(said.get("kind")), step_text(text), began_at, call)
    except (ValueError, OverflowError):
        return None


def _plan(said: object) -> PlanProgress | None:
    if not isinstance(said, dict):
        return None
    done, total = said.get("done"), said.get("total")
    if type(done) is not int or type(total) is not int or not 0 <= done <= total or total < 1:
        return None
    return PlanProgress(done, total)
