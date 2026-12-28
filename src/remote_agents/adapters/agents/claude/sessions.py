"""Claude session catalogue using UUID paths, mtimes, and bounded resume descriptions."""

from __future__ import annotations

import asyncio
import json
import stat
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from remote_agents.adapters.agents.catalogue import (
    KnownConversations,
    project_folders,
    unique_conversations,
)
from remote_agents.adapters.agents.claude.paths import project_directory_name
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

#: The newest transcripts kept, as every catalogue keeps (`catalogue.py`); only these are opened.
_MAX_CATALOGUE_ITEMS = 250


class ClaudeSessionCatalogue:
    """List UUID sessions with a bounded resume description.

    Not "owner-approved", which is what this said before BL-007: nothing approves the
    description. It is the owner's own last prompt or the provider's generated title,
    bounded and printable-checked and screened for nothing.
    """

    def __init__(
        self,
        project_paths: Mapping[ProjectId, Path],
        *,
        sessions_root: Path = Path.home() / ".claude" / "projects",
        worktree_folders: ProjectWorktreeFolders | None = None,
    ) -> None:
        self._project_paths = project_paths
        # A project's worktree folders, each of which files its conversations under its own
        # directory. None lists the project folders alone (BL-116).
        self._worktree_folders = worktree_folders
        self._sessions_root = sessions_root
        self._known = KnownConversations()

    async def list_conversations(
        self,
        *,
        profile_id: ProfileId | None,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
    ) -> ConversationCataloguePage:
        if profile_id is not None and profile_id != ProfileId("claude"):
            return ConversationCataloguePage((), page, 1, "profile_not_supported")
        if page < 1 or page_size < 1:
            raise ValueError("catalogue page bounds are invalid")
        projects = self._projects_for(project_id)
        if projects is None:
            return ConversationCataloguePage((), page, 1, "project_not_available")
        folders = await project_folders(projects, self._worktree_folders)
        try:
            # Off the event loop: every other agent is being listed on it at the same time.
            entries = await asyncio.to_thread(self._read, folders)
        except OSError:
            return ConversationCataloguePage((), page, 1, "catalogue_unavailable")
        self._known.replace([key for key, _path in projects], entries)
        return _page(entries, page, page_size)

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        return self._known.get(reference)

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        available = self._sessions_root.is_dir()
        return (
            ProfileResumeCapability(
                ProfileId("claude"),
                available,
                available,
                None if available else "catalogue_unavailable",
            ),
        )

    def _read(
        self, folders: tuple[tuple[ProjectId, Path, Path | None], ...]
    ) -> list[ResolvedConversation]:
        found: list[ResolvedConversation] = []
        transcripts: dict[tuple[ConversationReference, Path | None], Path] = {}
        for project_id, project_path, worktree in folders:
            directory = self._sessions_root / _claude_project_directory(project_path)
            if not directory.is_dir():
                continue
            for transcript in directory.glob("*.jsonl"):
                source = _uuid_filename(transcript)
                if source is None:
                    continue
                try:
                    status = transcript.stat()
                except FileNotFoundError:
                    continue
                # A named pipe under a transcript's name would hold its reader for ever.
                if not stat.S_ISREG(status.st_mode):
                    continue
                summary = ConversationSummary(
                    _reference(project_id, source),
                    ProfileId("claude"),
                    project_id,
                    ConversationState.RESUMABLE,
                    datetime.fromtimestamp(status.st_mtime, UTC),
                )
                found.append(ResolvedConversation(summary, source, worktree))
                transcripts[summary.reference, worktree] = transcript
        kept = unique_conversations(found, self._project_paths)[:_MAX_CATALOGUE_ITEMS]
        return [
            replace(
                entry,
                summary=replace(
                    entry.summary,
                    description=_resume_description(
                        transcripts[entry.summary.reference, entry.folder]
                    ),
                ),
            )
            for entry in kept
        ]

    def _projects_for(
        self, project_id: ProjectId | None
    ) -> tuple[tuple[ProjectId, Path], ...] | None:
        if project_id is None:
            return tuple(self._project_paths.items())
        path = self._project_paths.get(project_id)
        return None if path is None else ((project_id, path),)


def _claude_project_directory(path: Path) -> str:
    return project_directory_name(path.resolve(strict=False))


def _uuid_filename(path: Path) -> ProviderConversationId | None:
    try:
        parsed = UUID(path.stem)
    except ValueError:
        return None
    return ProviderConversationId(str(parsed)) if str(parsed) == path.stem else None


def _reference(project_id: ProjectId, source: ProviderConversationId) -> ConversationReference:
    digest = sha256(f"claude\0{project_id}\0{source.value}".encode()).hexdigest()
    return ConversationReference(f"c-{digest}")


def _resume_description(transcript: Path) -> str | None:
    """Read at most 256 records for a generated title or Claude's resume description."""
    last_prompt: str | None = None
    try:
        with transcript.open(encoding="utf-8") as records:
            for _ in range(256):
                line = records.readline(16_385)
                if not line:
                    return last_prompt
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                if record.get("type") == "ai-title":
                    return display_description(record.get("aiTitle"))
                if record.get("type") == "last-prompt":
                    last_prompt = display_description(record.get("lastPrompt"))
    except OSError:
        return None
    return last_prompt


def _page(
    entries: list[ResolvedConversation], page: int, page_size: int
) -> ConversationCataloguePage:
    page_count = max(1, (len(entries) + page_size - 1) // page_size)
    if page > page_count:
        raise ValueError("catalogue page is out of range")
    start = (page - 1) * page_size
    selected = entries[start : start + page_size]
    return ConversationCataloguePage(tuple(entry.summary for entry in selected), page, page_count)
