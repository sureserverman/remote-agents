"""Sessions bound to a folder outside their project (DEC-131); technology-neutral."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pathlib import Path

    from remote_agents.domain.models import ProjectId, SessionId


class FolderBindings(Protocol):
    """Which folder outside its project a session works in, when it works in one.

    A rollover successor of a session whose handoff writer reported another git top level is
    started there. Only a folder the one acceptance rule passes is ever bound, and a binding is
    written before the session's pane starts (DEC-004).
    """

    async def bind(self, session_id: SessionId, folder: Path) -> bool:
        """Bind the session to `folder`; False when the rule refused it, and nothing was bound.

        A session is bound once, when it is created; a second binding for it raises."""
        ...

    async def folder_for(self, session_id: SessionId) -> Path | None:
        """The session's bound folder, or None when it has none."""
        ...

    async def release(self, session_id: SessionId) -> None:
        """Remove the session's binding, if it has one.

        Only a launch that ended before any pane releases it: a row left by a session that
        never ran would count its project among the folder's owners (R1)."""
        ...

    async def bound_folders(self) -> dict[SessionId, Path]:
        """Every binding, in one read."""
        ...

    async def for_project(self, project_id: ProjectId) -> tuple[Path, ...]:
        """Distinct persisted folders associated with the session's recorded project.

        Ended sessions remain provenance. A folder associated with multiple project IDs
        is omitted/refused. Worktree rows have their own binding authority and cannot be
        revived through an outside binding. Legacy outside bindings keep their recorded
        session association; registry edits never rewrite historical ownership.
        """
        ...

    def available(self, folder: Path) -> bool:
        """Whether the exact persisted root still passes the binding acceptance rule."""
        ...
