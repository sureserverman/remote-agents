"""`TelemetryRecords` as one 0600 file for each session, under `<activity directory>/telemetry/`.

    {"event": "tool_result", "at_ms": 1798751700250, "tool": "Bash",
     "in": 1250, "out": 42, "cost": 0.25, "of": "<digest of the conversation's id>"}

The service writes it and the console reads it, so it is replaced whole. The sums are of one
conversation and start again with the next. They hold what was heard: a service that was stopped, or
a conversation that was resumed, leaves them too low, and the reader has to ask for more than them.

Nothing a file says is believed as it stands, and the rules of the turn markers (`turn_markers`)
hold for every open.
"""

from __future__ import annotations

import json
import math
import os
import stat
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.adapters.agents.turn_markers import _clear_abandoned, _is_real_directory
from remote_agents.ports.current_step import CurrentStep, CurrentSteps, StepKind
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id
from remote_agents.ports.session_telemetry import (
    AgentEvent,
    SessionTelemetry,
    TelemetryRecords,
    conversation_digest,
)

TELEMETRY_DIRECTORY = "telemetry"

_FILE_BYTES = 2048
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def take_events(
    records: TelemetryRecords,
    steps: CurrentSteps,
    session_id: str,
    events: Sequence[AgentEvent],
) -> None:
    """Keep what a session's export said, and make a call that runs the session's step.

    An agent's own hook names the command or the file, and the export only the tool, or `mcp_tool`
    for any tool of a server the owner added. So a step that says more stays, and so does the step
    of this call or of a newer one. One that ended before its events came is never begun."""
    records.add(session_id, events)
    over = {event.ends for event in events if event.ends}
    for event in events:
        if event.ends:
            steps.clear(session_id, call=event.ends)
        elif event.begins and event.begins not in over:
            work = steps.read(session_id)
            now = None if work is None else work.step
            older = now is None or (now.call != event.begins and now.began_at <= event.at)
            if older and (now is None or now.kind is StepKind.TOOL):
                step = CurrentStep(StepKind.TOOL, event.tool, event.at, event.begins)
                steps.put(session_id, step)


class FileTelemetryRecords:
    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / TELEMETRY_DIRECTORY

    def add(self, session_id: str, events: Sequence[AgentEvent]) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        now = self.read(name)
        for event in events:
            now = _after(now, event)
        if now is not None:
            self._write(name, now)

    def read(self, session_id: str) -> SessionTelemetry | None:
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
        return None if len(raw) > _FILE_BYTES else _said(raw)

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
                _remove(self._directory / entry.name)

    def _write(self, name: str, now: SessionTelemetry) -> None:
        directory = open_private_directory(self._directory)
        if directory is None:
            return
        document = {
            "event": now.event,
            "at_ms": (now.at - _EPOCH) // timedelta(milliseconds=1),
            "tool": now.tool,
            "in": now.tokens_in,
            "out": now.tokens_out,
            "cost": now.cost_usd,
            "of": now.conversation,
        }
        pending = directory / f".pending-{os.urandom(6).hex()}"
        try:
            file = os.open(pending, _CREATE, 0o600)
        except OSError:
            return
        try:
            try:
                os.write(file, json.dumps(document).encode())
            finally:
                os.close(file)
            os.replace(pending, directory / name)
        except OSError:
            _remove(pending)


def _remove(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        return


def _after(before: SessionTelemetry | None, event: AgentEvent) -> SessionTelemetry:
    conversation = conversation_digest(event.conversation)
    if before is None or before.conversation != conversation:
        before = SessionTelemetry(event.name, event.at, "", 0, 0, 0.0, conversation)
    newest = event.at >= before.at
    return SessionTelemetry(
        event.name if newest else before.event,
        event.at if newest else before.at,
        event.tool or before.tool,
        before.tokens_in + event.tokens_in,
        before.tokens_out + event.tokens_out,
        before.cost_usd + event.cost_usd,
        conversation,
    )


def _said(raw: bytes) -> SessionTelemetry | None:
    try:
        said = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(said, dict):
        return None
    words = [said.get(key) for key in ("event", "tool", "of")]
    counts = [said.get(key) for key in ("in", "out")]
    at, cost = said.get("at_ms"), said.get("cost")
    if not all(isinstance(word, str) for word in words) or type(at) is not int:
        return None
    if not all(type(count) is int and count >= 0 for count in counts):
        return None
    if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
        return None
    try:
        when = _EPOCH + timedelta(milliseconds=at)
    except OverflowError:
        return None
    return SessionTelemetry(words[0], when, words[1], *counts, float(cost), words[2])
