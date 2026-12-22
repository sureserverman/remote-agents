"""Grok Build's past sessions, listed from the record Grok keeps of each one.

Grok lists nothing in a structured form (`sessions list` has no `--json`, 2.0.25), so the list
is read from its session records (`grok_conversations`), and never from its interactive picker.
A listed session is reopened by its exact id, measured on 2.0.25 in
`docs/acceptance-2026-12-21-grok-session-list.md`. Both hold only while the `cursor-agent` alias
runs Grok, which is what the capability reports: another program would read the id as its own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path

from remote_agents.adapters.agents.catalogue import (
    KnownConversations,
    project_folders,
    unique_conversations,
)
from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations, GrokSession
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

_PROFILE = ProfileId("cursor-agent")
_MAX_CATALOGUE_ITEMS = 250


class CursorSessionCatalogue:
    """List the sessions Grok finished a turn in, for the project whose folder each names."""

    def __init__(
        self,
        conversations: GrokConversations,
        project_paths: Mapping[ProjectId, Path],
        *,
        worktree_folders: ProjectWorktreeFolders | None = None,
    ) -> None:
        self._conversations = conversations
        self._project_paths = project_paths
        # A project's worktree folders, each a folder of its own to Grok. None lists the
        # project folders alone (BL-116).
        self._worktree_folders = worktree_folders
        self._known = KnownConversations()

    async def list_conversations(
        self,
        *,
        profile_id: ProfileId | None,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
    ) -> ConversationCataloguePage:
        if profile_id is not None and profile_id != _PROFILE:
            return ConversationCataloguePage((), page, 1, "profile_not_supported")
        if page < 1 or page_size < 1:
            raise ValueError("catalogue page bounds are invalid")
        projects = self._projects_for(project_id)
        if projects is None:
            return ConversationCataloguePage((), page, 1, "project_not_available")
        folders = await project_folders(projects, self._worktree_folders)
        try:
            sessions = await asyncio.to_thread(self._read)
        except OSError:
            sessions = None
        if sessions is None:
            return ConversationCataloguePage((), page, 1, "catalogue_unavailable")
        entries = unique_conversations(_entries(sessions, folders), self._project_paths)
        entries = entries[:_MAX_CATALOGUE_ITEMS]
        self._known.replace([key for key, _path in projects], entries)
        return _page(entries, page, page_size)

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        return self._known.get(reference)

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        reopens = await asyncio.to_thread(self._conversations.alias_is_grok)
        return (
            ProfileResumeCapability(
                _PROFILE, reopens, reopens, None if reopens else "catalogue_unavailable"
            ),
        )

    def _read(self) -> tuple[GrokSession, ...] | None:
        """The records; none while the alias runs another program, and None when it could not
        be asked what it runs."""
        grok = self._conversations.alias_answer()
        if grok is None:
            return None
        if not grok:
            return ()
        return self._conversations.finished_sessions()

    def _projects_for(
        self, project_id: ProjectId | None
    ) -> tuple[tuple[ProjectId, Path], ...] | None:
        if project_id is None:
            return tuple(self._project_paths.items())
        path = self._project_paths.get(project_id)
        return None if path is None else ((project_id, path),)


def _entries(
    sessions: tuple[GrokSession, ...],
    folders: tuple[tuple[ProjectId, Path, Path | None], ...],
) -> list[ResolvedConversation]:
    wanted = {
        path.resolve(strict=False): (project_id, worktree) for project_id, path, worktree in folders
    }
    entries = []
    for session in sessions:
        try:
            filed = wanted.get(session.folder.resolve(strict=False))
        except (OSError, RuntimeError, ValueError):
            continue
        if filed is None:
            continue
        project_id, worktree = filed
        digest = sha256(f"cursor-agent\0{project_id}\0{session.session_id}".encode()).hexdigest()
        summary = ConversationSummary(
            ConversationReference(f"c-{digest}"),
            _PROFILE,
            project_id,
            ConversationState.RESUMABLE,
            session.updated_at,
            display_description(session.title),
        )
        entries.append(
            ResolvedConversation(summary, ProviderConversationId(session.session_id), worktree)
        )
    return entries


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
