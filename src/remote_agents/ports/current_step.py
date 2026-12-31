"""What a session's agent is doing now: the step it runs, and how far its plan is.

An agent names a step as it begins: a command, a file it changes, a tool, a helper agent. The
latest one is kept in one private file for each session, because the console is another program and
reads no memory of the service. It is replaced at each step and gone when the turn or the session
ends. It is shown on the session's page and goes nowhere else: no record, feed row, log or store.

What each agent says, and what hearing it costs, was measured in
docs/acceptance-codex-live-items.md, docs/acceptance-opencode-live-steps.md,
docs/acceptance-pi-live-steps.md and docs/acceptance-claude-live-steps.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from remote_agents.ports.terminal_text import encodable_text, sanitize_terminal_text

MAXIMUM_STEP_CHARACTERS = 160

#: How much of an agent's text is looked at. A command can hold a whole script.
_LOOKED_AT = 4096


class StepKind(StrEnum):
    COMMAND = "command"
    FILE = "file"
    """A file the agent changes."""
    TOOL = "tool"
    HELPER = "helper"
    """A helper agent works. Its text is empty: what a helper was told is never shown."""


@dataclass(frozen=True, slots=True)
class CurrentStep:
    kind: StepKind
    text: str = field(repr=False)
    """The command, the path or the tool's name. Empty where the agent named none."""
    began_at: datetime
    call: str = ""
    """The agent's own id of the call. Calls overlap and end out of order, so an end clears the
    step only when it names the same call."""


@dataclass(frozen=True, slots=True)
class PlanProgress:
    done: int
    total: int


@dataclass(frozen=True, slots=True)
class CurrentWork:
    """What one session's file said when it was read."""

    step: CurrentStep | None
    plan: PlanProgress | None
    written_at: datetime


class CurrentSteps(Protocol):
    """The one place a session's step sits; never raises."""

    def put(self, session_id: str, said: CurrentStep | PlanProgress) -> None:
        """Replace the session's step, or its plan's progress; the other stays as it is."""
        ...

    def read(self, session_id: str) -> CurrentWork | None:
        """What the session does now, or None when nothing says so."""
        ...

    def clear(self, session_id: str, *, call: str | None = None) -> None:
        """Forget the step of `call`, unless a newer one took its place. With no call: forget
        everything, because the turn or the session is over."""
        ...


def step_text(value: object) -> str:
    """An agent's own text as one clean line of at most `MAXIMUM_STEP_CHARACTERS`."""
    if not isinstance(value, str):
        return ""
    text = encodable_text(value[:_LOOKED_AT]).replace("\r", "\n").encode()
    text = sanitize_terminal_text(text, max_lines=_LOOKED_AT, max_bytes=len(text) or 1)
    line = "".join(character for character in " ".join(text.split()) if character.isprintable())
    if len(line) <= MAXIMUM_STEP_CHARACTERS:
        return line
    return line[: MAXIMUM_STEP_CHARACTERS - 1] + "…"
