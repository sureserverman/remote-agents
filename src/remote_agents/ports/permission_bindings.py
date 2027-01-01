"""Read launch snapshots and track what the daemon confirmed."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset


@dataclass(frozen=True, slots=True)
class PermissionState:
    """What a session asked for and what its daemon last confirmed."""

    requested: PermissionPreset
    applied: PermissionPreset | None
    """The preset known to be on the session now. None after a failure: an apply that timed out
    may still have landed, so what the session holds is then unknown and is applied again."""
    daemon: str | None
    """The identity of the daemon that confirmed `applied`."""
    failure: str | None
    """Why the last apply failed; cleared by a success or a new request."""
    model_decided: bool = False
    """Whether the session's stored default model was decided -- sent, refused, or none owed."""
    model_failure: str | None = None
    """Why the default model was refused. It says nothing about the permissions, and stays
    through every later permission change: the session still runs on the agent's own model."""
    awaiting: str | None = None
    """What the session's conversation waits for before anything is applied to it. Read afresh for
    a page, never stored."""
    confirmed: PermissionPreset | None = None
    """The last preset that was confirmed, kept through a failure or an undone change: what a
    continuation starts on. Never a reason to skip an apply; that is `applied`."""


class PermissionBindings(Protocol):
    async def for_session(self, session_id: SessionId) -> PermissionPreset | None: ...

    async def requested(self, session_id: SessionId) -> PermissionPreset | None: ...

    async def state(self, session_id: SessionId) -> PermissionState | None:
        """None for a session launched before presets were applied on the daemon."""
        ...

    async def applied_at(self, session_id: SessionId) -> datetime | None:
        """When `applied` was last confirmed, or None when nothing is confirmed. Used to tell
        a conversation mark written after the last apply from one it already covers."""
        ...

    async def mark_applied(
        self, session_id: SessionId, preset: PermissionPreset, daemon: str
    ) -> bool:
        """Record that the server confirmed `preset`. False, and nothing written, when the
        session asks for another preset by now: a late confirmation of an abandoned request
        must not read as the confirmation of the current one."""
        ...

    async def mark_failed(
        self,
        session_id: SessionId,
        reason: str,
        *,
        requested: PermissionPreset,
        daemon: str | None = None,
    ) -> bool:
        """Record why applying `requested` failed, and under which server (`daemon`, None when
        unknown and "" when none could be named). False, and nothing written, when the session asks
        for another preset by now: that failure is not about what it asks for."""
        ...

    async def mark_model_failed(
        self, session_id: SessionId, reason: str, *, requested: PermissionPreset
    ) -> bool:
        """Record why giving the session its default model failed, beside any `failure`.

        False, and nothing written, for a session with no permission state row or when the
        session asks for another preset by now: a late refusal must not land on a newer request.
        """
        ...

    async def mark_model_applied(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        """Record that the session's stored default model was given, once after launch."""
        ...

    async def mark_model_decided(
        self, session_id: SessionId, *, requested: PermissionPreset
    ) -> bool:
        """Record that no default model was owed at launch (absent or `own`), so a later
        Settings change cannot alter an already-running session."""
        ...

    async def set_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        """Raises `LookupError` for a session with no state: its request cannot be kept."""
        ...

    async def seed_requested(self, session_id: SessionId, preset: PermissionPreset) -> None:
        """Start a state row for a session launched before a live change was recorded.

        The session-addressed first change has no earlier confirmed mode to restore; write
        `preset` as the row's request so the pass applies it. A row that exists already keeps
        any confirmation it has and only takes the new request."""
        ...

    async def restore_requested(
        self, session_id: SessionId, preset: PermissionPreset, *, replacing: PermissionPreset
    ) -> bool:
        """Ask for `preset` again after a change to `replacing` did not take, and apply it
        afresh: `applied` reads None, and only `confirmed` is kept. False, and nothing
        written, when the session asks for something other than `replacing` by now."""
        ...

    async def ask_again(self, session_id: SessionId, preset: PermissionPreset) -> bool:
        """Have `preset`, which is confirmed, applied afresh: `applied` reads None until the
        pass confirms it, and `confirmed` is kept. False, and nothing written, when `preset` is
        not what the session asks for and was confirmed on."""
        ...

    async def keep_confirmed(
        self,
        session_id: SessionId,
        preset: PermissionPreset,
        *,
        daemon: str,
        applied_at: datetime | None,
    ) -> bool:
        """Put back the confirmation `ask_again` set aside, after the fresh apply did not take:
        under the server and at the time it was made, with the apply's failure dropped. False,
        and nothing written, when the session asks for another preset or was confirmed since."""
        ...
