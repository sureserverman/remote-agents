"""Bounded OpenCode JSON catalogue adapter; titles and transcript text are discarded."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from remote_agents.adapters.agents.catalogue import (
    KnownConversations,
    project_folders,
    unique_conversations,
)
from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.adapters.agents.opencode.server import servable_version
from remote_agents.adapters.agents.protocols import ProtocolError
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProfileResumeCapability,
    ProviderConversationId,
    ResolvedConversation,
    display_description,
)
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

_MAX_CATALOGUE_ITEMS = 250

#: One budget for the whole read, not one per folder. Ten folders that each hang cost ten
#: timeouts before this existed, and the surface waiting on the catalogue paid all of them.
#: Below the limit a project's history puts on each agent (`catalogue.ANSWER_SECONDS`): cut off
#: from outside, a read loses the folders it had already listed.
CATALOGUE_BUDGET_SECONDS = 4.0

#: How much of a listing is kept. A machine-readable list of 250 sessions is far inside this;
#: a run that exceeds it is not one of ours and is refused rather than parsed.
MAXIMUM_CATALOGUE_BYTES = 4 * 1024 * 1024


class OpenCodeSessionRunner(Protocol):
    async def list_sessions(
        self, limit: int, directory: Path, *, timeout: float | None = None
    ) -> str: ...


class OpenCodeCliRunner:
    """Run the one reviewed machine-readable OpenCode catalogue argv.

    `version` decides one argument: v2 is listed on a private server (`--standalone`), because
    an unqualified read starts the machine-wide service and leaves it running; v1 has no such
    flag and its argv is preserved exactly. An unknown version is treated as v1 -- no flag --
    since guessing the newer behaviour is how a generation gains a switch it never had.
    """

    def __init__(self, version: str | None = None) -> None:
        self._standalone = servable_version(version)

    async def list_sessions(
        self, limit: int, directory: Path, *, timeout: float | None = None
    ) -> str:
        if limit < 1 or limit > _MAX_CATALOGUE_ITEMS:
            raise ValueError("OpenCode catalogue limit is outside the reviewed bound")
        executable = resolve_profile_executable("opencode", Path.home())
        if executable is None:
            raise ProtocolError("OpenCode executable unavailable")
        private = ("--standalone",) if self._standalone else ()
        process = await asyncio.create_subprocess_exec(
            str(executable),
            # A private server, never the shared one. Measured 2026-12-14: an unqualified
            # `session list` starts the machine-wide service on its fixed port and leaves it
            # running; in a private home it cannot even start, because the owner's service
            # already holds that port (BL-160). `private` is empty for v1 on purpose.
            *private,
            "session",
            "list",
            "--format",
            "json",
            "--max-count",
            str(limit),
            cwd=directory,
            env=_catalogue_environment(executable),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout or CATALOGUE_BUDGET_SECONDS
            )
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode:
            raise ProtocolError("OpenCode session catalogue command failed")
        if len(stdout) > MAXIMUM_CATALOGUE_BYTES:
            raise ProtocolError("OpenCode session catalogue output is outside the bound")
        return stdout.decode("utf-8", errors="replace")


class OpenCodeSessionCatalogue:
    """Expose only project-bound opaque references from OpenCode's JSON list."""

    def __init__(
        self,
        project_paths: Mapping[ProjectId, Path],
        runner: OpenCodeSessionRunner,
        *,
        worktree_folders: ProjectWorktreeFolders | None = None,
        budget_seconds: float = CATALOGUE_BUDGET_SECONDS,
    ) -> None:
        self._project_paths = project_paths
        #: One deadline for every folder in one read. A slow or hung folder costs the rest of
        #: the budget, not a fresh one, and whatever was read before it is still returned.
        self._budget_seconds = budget_seconds
        # A project's worktree folders: a row whose `directory` is one of them belongs to the
        # project, filed under that worktree. None maps the project folders alone (BL-116).
        self._worktree_folders = worktree_folders
        self._runner = runner
        self._known = KnownConversations()

    async def list_conversations(
        self,
        *,
        profile_id: ProfileId | None,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
    ) -> ConversationCataloguePage:
        if profile_id is not None and profile_id != ProfileId("opencode"):
            return ConversationCataloguePage((), page, 1, "profile_not_supported")
        if page < 1 or page_size < 1:
            raise ValueError("catalogue page bounds are invalid")
        projects = tuple(
            (key, path)
            for key, path in self._project_paths.items()
            if project_id is None or key == project_id
        )
        folders = await project_folders(projects, self._worktree_folders)
        entries: list[ResolvedConversation] = []
        read_any = False
        deadline = time.monotonic() + self._budget_seconds
        for directory in dict.fromkeys(folder[1] for folder in folders):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                payload = json.loads(
                    await self._runner.list_sessions(
                        _MAX_CATALOGUE_ITEMS, directory, timeout=remaining
                    )
                )
                entries.extend(_entries(payload, folders, project_id))
                read_any = True
            except (OSError, ProtocolError, ValueError, TimeoutError):
                # One folder's failure is not the whole read: what answered before it is still
                # worth showing, and the budget is already spent by the time a timeout lands.
                continue
        if folders and not read_any:
            self._known.replace([key for key, _path in projects], ())
            return ConversationCataloguePage((), page, 1, "catalogue_unavailable")
        entries = unique_conversations(entries, self._project_paths)[:_MAX_CATALOGUE_ITEMS]
        self._known.replace([key for key, _path in projects], entries)
        return _page(entries, page, page_size)

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        return self._known.get(reference)

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        return (ProfileResumeCapability(ProfileId("opencode"), True, True),)


def _entries(
    payload: object,
    folders: tuple[tuple[ProjectId, Path, Path | None], ...],
    project_id: ProjectId | None,
) -> list[ResolvedConversation]:
    rows = payload.get("sessions") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("OpenCode session list did not return an array")
    resolved_paths = {
        path.resolve(strict=False): (candidate, worktree) for candidate, path, worktree in folders
    }
    entries: list[ResolvedConversation] = []
    for row in rows[:_MAX_CATALOGUE_ITEMS]:
        if not isinstance(row, dict):
            continue
        mapped = _project_for(row.get("directory"), resolved_paths)
        if mapped is None:
            continue
        mapped_project, worktree = mapped
        if project_id is not None and mapped_project != project_id:
            continue
        source_value = row.get("id")
        updated = row.get("updated")
        updated_at = (
            _timestamp(updated, milliseconds=True)
            if updated is not None
            else _timestamp(row.get("updatedAt"))
        )
        if not isinstance(source_value, str) or updated_at is None:
            continue
        try:
            source = ProviderConversationId(source_value)
        except ValueError:
            continue
        digest = sha256(f"opencode\0{mapped_project}\0{source.value}".encode()).hexdigest()
        summary = ConversationSummary(
            ConversationReference(f"c-{digest}"),
            ProfileId("opencode"),
            mapped_project,
            ConversationState.RESUMABLE,
            updated_at,
            display_description(row.get("title") or row.get("name")),
        )
        entries.append(ResolvedConversation(summary, source, worktree))
    return entries


def _project_for(
    value: object, folders: Mapping[Path, tuple[ProjectId, Path | None]]
) -> tuple[ProjectId, Path | None] | None:
    """The project a row's directory belongs to, and the worktree it is, if it is one."""
    if not isinstance(value, str):
        return None
    return folders.get(Path(value).resolve(strict=False))


def _timestamp(value: object, *, milliseconds: bool = False) -> datetime | None:
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000 if milliseconds else value, UTC)
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _page(
    entries: list[ResolvedConversation], page: int, page_size: int
) -> ConversationCataloguePage:
    page_count = max(1, (len(entries) + page_size - 1) // page_size)
    if page > page_count:
        raise ValueError("catalogue page is out of range")
    start = (page - 1) * page_size
    return ConversationCataloguePage(
        tuple(entry.summary for entry in entries[start : start + page_size]), page, page_count
    )


#: What an OpenCode catalogue command needs from the service's own environment, and nothing
#: else. The daemon's whole environment held credentials for every agent it launches (BL-159);
#: a listing needs to know where home is, how to find its own program, and which XDG roots the
#: caller was using.
_CATALOGUE_ENVIRONMENT = (
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
)


def _catalogue_environment(executable: Path) -> dict[str, str]:
    environment = {name: os.environ[name] for name in _CATALOGUE_ENVIRONMENT if name in os.environ}
    environment["PATH"] = os.pathsep.join([str(executable.parent), *os.get_exec_path()])
    return environment
