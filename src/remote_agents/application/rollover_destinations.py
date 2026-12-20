"""Map exact frozen destinations to one current registered project."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path

from remote_agents.application.session_folders import live_folder
from remote_agents.domain.models import ProjectId
from remote_agents.ports.handoff_envelopes import HandoffDestination
from remote_agents.ports.rollover_store import ResolvedRolloverDestination
from remote_agents.ports.worktree_store import Worktree, WorktreeStore


class DestinationRefused(ValueError):
    """A destination this service will not start a successor in: `code` is the rollover's
    failure code, `detail` what was seen, kept on the rollover (R12)."""

    def __init__(self, code: str, detail: str | None = None, *, branch: str | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail or code
        #: The branch the checkout is on, for a `branch-mismatch`.
        self.branch = branch


class RolloverDestinations:
    def __init__(
        self,
        projects: Mapping[ProjectId, Path],
        inspect_branch: Callable[[Path], Awaitable[str | None]],
        worktrees: WorktreeStore | None = None,
        *,
        refresh: Callable[[Path], Awaitable[None]] | None = None,
        repository_of: Callable[[Path], Awaitable[Path | None]] | None = None,
        branch_creatable: Callable[[Path, str], Awaitable[bool]] | None = None,
    ) -> None:
        self._projects = projects
        self._inspect = inspect_branch
        self._worktrees = worktrees
        self._refresh = refresh
        #: The main checkout a root is a git worktree of (R4); None in a composition without git.
        self._repository_of = repository_of
        #: Whether a branch could still be created in a root (R3); None refuses every absent one.
        self._branch_creatable = branch_creatable

    async def resolve(
        self, destination: HandoffDestination, *, source_root: Path | None = None
    ) -> ResolvedRolloverDestination:
        try:
            root = destination.root
            candidates = await self._candidates(root)
            if not candidates and self._refresh is not None:
                # A project made since the catalogue was last read is not unregistered.
                await self._refresh(root)
                candidates = await self._candidates(root)
            if not candidates:
                raise DestinationRefused(
                    "destination-unregistered", f"no registered project or worktree is {root}"
                )
            if len(candidates) != 1:
                named = ", ".join(sorted(str(project) for project, _ in candidates))
                raise DestinationRefused(
                    "ambiguous-destination", f"{root} is registered for {named}"
                )
            project, worktree = candidates[0]
            if worktree is not None and live_folder(worktree) is None:
                raise DestinationRefused("destination-root", f"the worktree {root} is gone")
            branch = await self._inspect(root)
            if branch == "" and destination.branch:
                raise DestinationRefused(
                    "branch-mismatch",
                    f"supervisor: {root} is on no branch; the handoff froze {destination.branch}",
                )
            if not branch:
                raise DestinationRefused("destination-root", f"{root} is not on a branch")
            if destination.branch and branch != destination.branch:
                if await self._new_branch(root, destination.branch, source_root):
                    # The successor creates it before it initializes its run (WF-CONT-003
                    # step 3); the frozen branch is kept, not the one checked out now.
                    return ResolvedRolloverDestination(project, destination)
                raise DestinationRefused(
                    "branch-mismatch", _mismatch(root, branch, destination), branch=branch
                )
            return ResolvedRolloverDestination(project, replace(destination, branch=branch))
        except (OSError, RuntimeError) as error:
            # Path.resolve raises on unavailable paths on supported Python3.12; newer
            # runtimes may instead return a path the Git inspector refuses. Both are
            # input refusals, so neither may disappear into the pass's retry logger.
            raise DestinationRefused(
                "destination-root", f"{destination.root} could not be read: {type(error).__name__}"
            ) from error

    async def _new_branch(self, root: Path, branch: str, source_root: Path | None) -> bool:
        """Whether an absent `branch` passes in `root` (R3, BL-161): only in another root than
        the source's, and only where git could create it. In the source's own root its
        successor resumes the run owned on the current branch, so that stays a mismatch."""
        if source_root is None or self._branch_creatable is None:
            return False
        if source_root.resolve() == root:
            return False
        return await self._branch_creatable(root, branch)

    async def _candidates(self, root: Path) -> list[tuple[ProjectId, Worktree | None]]:
        candidates: list[tuple[ProjectId, Worktree | None]] = []
        for project, registered in tuple(self._projects.items()):
            if registered.resolve() == root:
                candidates.append((project, None))
            if self._worktrees is not None:
                for worktree in await self._worktrees.live_for_project(project):
                    if worktree.path.resolve() == root:
                        candidates.append((project, worktree))
        if not candidates and self._repository_of is not None:
            # A plan's own git worktree of a registered repository, which no session made and
            # so no worktree row records (R4): it belongs to the project that repository is.
            repository = await self._repository_of(root)
            if repository is not None:
                candidates.extend(
                    (project, None)
                    for project, registered in tuple(self._projects.items())
                    if registered.resolve() == repository
                )
        return candidates

    async def resolve_legacy(
        self,
        project: ProjectId,
        destination: HandoffDestination,
    ) -> ResolvedRolloverDestination:
        """V1 continues in its validated source channel, under the project that root is.

        Before destination metadata existed, a writer could report a different top level
        without registering it. That source is already bound by the pass's per-session root
        check. A root that is one registered project's root, recorded worktree or listed git
        worktree (`_candidates`) is that project's (R1, R4, WF-CONT-003 step 1): launched as
        the predecessor's project it would bind another project's folder, and a folder two
        projects share is neither offered, resumed nor accepted by Fresh. A root several
        projects own stays the predecessor's when it is one of them, else refuses
        `ambiguous-destination`; any other root stays the predecessor's project. Either way it
        needs a live branch and project.
        """
        if project not in self._projects:
            raise DestinationRefused(
                "destination-unregistered", f"project {project} is no longer registered"
            )
        try:
            owners = await self._candidates(destination.root.resolve())
            own = [owner for owner in owners if owner[0] == project]
            if len(owners) > 1 and len(own) == 1:
                # The predecessor's own project among several keeps it, as before R1.
                owners = own
            if len(owners) == 1:
                project, worktree = owners[0]
                if worktree is not None and live_folder(worktree) is None:
                    raise DestinationRefused(
                        "destination-root", f"the worktree {destination.root} is gone"
                    )
            elif len(owners) > 1:
                named = ", ".join(sorted(str(owner) for owner, _ in owners))
                raise DestinationRefused(
                    "ambiguous-destination", f"{destination.root} is registered for {named}"
                )
            branch = await self._inspect(destination.root)
        except (OSError, RuntimeError) as error:
            raise DestinationRefused(
                "destination-root", f"{destination.root} could not be read: {type(error).__name__}"
            ) from error
        if not branch:
            raise DestinationRefused("destination-root", f"{destination.root} is not on a branch")
        if destination.branch and destination.branch != branch:
            raise DestinationRefused(
                "branch-mismatch", _mismatch(destination.root, branch, destination), branch=branch
            )
        return ResolvedRolloverDestination(project, replace(destination, branch=branch))


def _mismatch(root: Path, branch: str, destination: HandoffDestination) -> str:
    """The supervisor's own branch check, worded with both branches (R12)."""
    return f"supervisor: {root} is on {branch}; the handoff froze {destination.branch}"
