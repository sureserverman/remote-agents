"""Which folder a session works in: the one answer every session-meaning reader asks (BL-116).

A regular session works in its project's folder. A session bound to a worktree works in that
worktree -- for its pane, its usage, its history and its rollover root alike -- so the
question is asked here and nowhere else. Reading the project mapping directly answers it for
a regular session and silently answers it wrongly for a worktree one.

**A gone worktree has no folder.** Marked removed, or deleted by hand, the answer is None and
never the project folder: the session was given its own folder to keep its work out of the
main checkout, and falling back would put the agent exactly there (`WORKTREE_REMOVED`).
The one exception is a fresh conversation, which carries nothing of the old one:
`SessionService.fresh_target` offers the project folder when this answer's folder is gone
(DEC-168).

A session bound to a folder outside its project -- a rollover successor started where its
predecessor's handoff writer reported working (DEC-131) -- works in that folder, and once it is
gone it has no folder either, for the same reason.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from remote_agents.application.permission_presets import permission_label
from remote_agents.domain.models import ProjectId, SessionDisplayIdentity, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.agent_server import ServerHold
from remote_agents.ports.worktree_store import Worktree

FOLDER_UNAVAILABLE_SENTENCE = (
    "The selected folder is unavailable or no longer belongs to this project. No pane was started."
)

WORKTREE_REMOVED_SENTENCE = "This session's worktree has been removed."
"""How both surfaces word a launch or resume refused with `WORKTREE_REMOVED`."""

SERVER_HOLD_SENTENCES = {
    ServerHold.FOREIGN_LISTENER: (
        "Another program is using the port this agent's shared service needs. No pane was started."
    ),
    ServerHold.UNREADABLE: (
        "This agent's server could not be started or verified. No pane was started."
    ),
    ServerHold.STATE_UNREADABLE: (
        "The state or settings of this agent's shared service could not be read. "
        "No pane was started."
    ),
    ServerHold.CONFLICT: (
        "This conversation may still be running on another server or in another session. "
        "No pane was started."
    ),
    ServerHold.PERMISSIONS: (
        "This agent's server did not take the chosen permissions. No pane was started."
    ),
}
"""How both surfaces word a launch or resume refused with `SERVER_UNAVAILABLE`."""


@dataclass(frozen=True, slots=True)
class FreshTarget:
    """Where a fresh session opens, and the saved folder that is gone, from one reading.

    One answer rather than two calls (BL-166): read apart, the folder could still be the
    worktree while the gone check, a moment later, already found it removed, and the result
    would name a folder the session never opened in.
    """

    folder: Path
    gone: Path | None = None


def fresh_sentence(
    original: SessionDisplayIdentity, target: FreshTarget, permissions: PermissionPreset | None
) -> str:
    """What Fresh tells the owner at the press, on both surfaces (DEC-091, DEC-169).

    It carries the facts the removed question showed: the folder, the permissions, a gone
    folder, and that the original closes only once both are ready.
    """
    gone = (
        ""
        if target.gone is None
        else f"Its folder {target.gone} is gone, so it opens in the project folder. "
    )
    return (
        f"{gone}Opening a fresh {original.agent_label} session in {target.folder} with "
        f"{permission_label(permissions)} permissions. "
        f"{original.rendered} closes once both are ready."
    )


def live_folder(worktree: Worktree) -> Path | None:
    """The worktree's folder while it is there to work in: not marked removed, and still a
    folder. None otherwise -- the one rule every session-meaning reader applies, so none of
    them can disagree about whether a worktree is gone."""
    if (
        worktree.removed_at is not None
        or not worktree.path.is_dir()
        or worktree.path.resolve() != worktree.path
    ):
        return None
    return worktree.path


class _BoundFolders(Protocol):
    async def folder_for(self, session_id: SessionId) -> Worktree | None: ...

    async def live_for_project(self, project_id: ProjectId) -> tuple[Worktree, ...]: ...


class _OutsideFolders(Protocol):
    async def folder_for(self, session_id: SessionId) -> Path | None: ...

    async def for_project(self, project_id: ProjectId) -> tuple[Path, ...]: ...

    def available(self, folder: Path) -> bool: ...


class SessionFolders:
    """The session-folder lookup, over the live project mapping and the worktree rows."""

    def __init__(
        self,
        project_paths: Mapping[ProjectId, Path],
        store: _BoundFolders | None,
        folders: _OutsideFolders | None = None,
    ) -> None:
        # The catalogue's live view, never a copy: a refresh changes it in place, and a
        # project added since composition must be found.
        self._project_paths = project_paths
        # None in a composition that keeps no worktree rows; every session is then regular.
        self._store = store
        # The folder bindings outside the project (DEC-131); None where none are kept.
        self._folders = folders

    async def folder_for(self, session_id: SessionId, project_id: ProjectId) -> Path | None:
        """In order: the worktree when bound (None when it is gone); the folder outside the
        project when bound; else the project's folder. An unknown project or unavailable
        outside-folder binding raises `KeyError`; neither falls back to the project's folder.
        Only a removed worktree returns None, preserving its distinct refusal reason.

        The session's own outside binding answers also when sessions of another project bound
        the same folder (R1): the one-project rule decides what is offered and resumed
        (`worktree_folders`, `SessionService._bind_resume_folder`) and what Fresh accepts
        (`SessionService.fresh_folder`, DEC-168), never where a bound session already works."""
        worktree = None if self._store is None else await self._store.folder_for(session_id)
        if worktree is not None:
            folder = live_folder(worktree)
            if folder is not None and self._folders is not None:
                return folder if self._folders.available(folder) else None
            return folder
        folder = None if self._folders is None else await self._folders.folder_for(session_id)
        if folder is not None:
            if not self._folders.available(folder):
                raise KeyError("saved folder unavailable")
            return folder
        return self._project_paths[project_id]

    async def worktree_folders(self, project_id: ProjectId) -> tuple[Path, ...]:
        """Live recorded continuation folders beside the project root.

        Includes outside bindings from ended sessions under their recorded project. Keep
        the historical method name for the provider port; all providers use this authority.
        """
        worktrees = () if self._store is None else await self._store.live_for_project(project_id)
        folders = [
            folder
            for w in worktrees
            if (folder := live_folder(w)) is not None
            and (self._folders is None or self._folders.available(folder))
        ]
        if self._folders is not None:
            folders.extend(
                folder
                for folder in await self._folders.for_project(project_id)
                if self._folders.available(folder)
            )
        return tuple(dict.fromkeys(folders))
