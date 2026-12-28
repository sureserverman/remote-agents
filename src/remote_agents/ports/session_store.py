"""Technology-neutral durable session-store contract."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.domain.state_machine import LifecycleEvent


class LaunchClaimTaken(ValueError):
    """A concurrent writer already saved the session for this launch claim."""


@dataclass(frozen=True, slots=True)
class FreshOrigin:
    """The confirmed source of a replacement. Saved atomically with the new session."""

    source: SessionId
    folder: Path
    permissions: PermissionPreset | None


@dataclass(frozen=True, slots=True)
class ProjectUsage:
    """How much one project has been used, counted over every session it ever had.

    Not a `SessionRecord` summary: the sessions it counts are mostly gone. A project earns its
    place in a ranking through launches that have long since ENDED, so this is deliberately a
    read over all rows rather than over the live ones, and it carries no lifecycle state — a
    ranking cannot ask a question about liveness that this answer would tempt it to answer.

    `last_used_at` is timezone-aware, because the only thing a caller does with it is subtract
    it from a clock. A naive value would make that subtraction raise at the point of use,
    which is far from the row that caused it.
    """

    project_id: ProjectId
    session_count: int
    last_used_at: datetime


@dataclass(frozen=True, slots=True)
class SessionEvent:
    """One row of the append-only lifecycle history, as an operator reads it.

    The table has been written since migration 1 and had no read path until BL-030: the
    operator docs described a durable audit trail that could only be retrieved by opening
    sqlite by hand. `error_code` is carried because `_append_event` already sanitizes it --
    it refuses anything containing token/prompt/pane/env -- so it is the one free-text field
    on the row that is safe to surface.
    """

    event_type: str
    created_at: datetime
    error_code: str | None


class SessionStore(Protocol):
    async def next_sequence(self, project_id: ProjectId, profile_id: ProfileId) -> int: ...
    async def save(
        self,
        record: SessionRecord,
        *,
        permissions: PermissionPreset | None = None,
        permissions_owed: bool = True,
        project_root: Path | None = None,
        fresh_origin: FreshOrigin | None = None,
        launch_claim: str | None = None,
    ) -> None: ...
    async def bind_legacy_fresh(self, successor: SessionId, origin: FreshOrigin) -> None: ...
    async def idempotency_key_claimed(self, key: str) -> bool: ...
    async def latest_fresh_replacement(self, source: SessionId) -> SessionId | None: ...
    async def fresh_origin(self, successor: SessionId) -> FreshOrigin | None: ...
    async def project_root_for(self, session_id: SessionId) -> Path | None: ...
    async def get(self, session_id: SessionId) -> SessionRecord | None: ...
    async def get_by_resume_source(
        self, profile_id: ProfileId, source_id: str
    ) -> SessionRecord | None: ...
    async def list(
        self, states: Collection[SessionState] | None = None
    ) -> Sequence[SessionRecord]: ...
    async def record_event(
        self, session_id: SessionId, event: LifecycleEvent, *, error_code: str | None = None
    ) -> SessionRecord:
        """Append `event` and refresh the projection; `error_code`, a sanitized code such as a
        launch refusal's, is stored on the event row."""
        ...

    async def set_label(self, session_id: SessionId, label: str | None) -> SessionRecord: ...
    async def release_resume_source(self, session_id: SessionId) -> SessionRecord:
        """Let go of the conversation a resume was recorded for, when that resume was refused
        before any pane existed: the record stays, but no longer answers for the conversation,
        so the next resume of it is a real attempt (BL-116)."""
        ...

    async def set_remote_control_state(
        self, session_id: SessionId, state: RemoteControlState
    ) -> SessionRecord: ...
    async def events(self, session_id: SessionId) -> Sequence[SessionEvent]: ...
    async def project_usage(self) -> Sequence[ProjectUsage]: ...
    async def claim_idempotency_key(self, key: str) -> bool: ...
