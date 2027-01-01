"""Route a selection to its one provider catalogue, or a project's history to every one."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path

from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ProfileResumeCapability,
    ResolvedConversation,
)
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.ports.conversation_catalog import ConversationCatalog
from remote_agents.ports.loaded_threads import LoadedThreads
from remote_agents.ports.worktree_store import ProjectWorktreeFolders

_LOG = logging.getLogger(__name__)

#: How long one agent may take when every agent is asked. Measured on 2026-12-22 on a host with
#: real histories, the slowest (OpenCode, a process per folder) answered in under 0.4 s.
ANSWER_SECONDS = 5.0

#: How long an agent's shared server may take to say what it has loaded. Shorter than an agent's
#: own answer: it only adds a warning, and the page waits for it.
LOADED_SECONDS = 2.0

#: The most each catalogue holds, so one read is all of it.
_MAX_CATALOGUE_ITEMS = 250

#: How many projects' listings one catalogue keeps resumable at a time.
_KNOWN_PROJECTS = 32


class KnownConversations:
    """What one agent's listings issued, by project, so an opaque reference can be resolved.

    By project because a surface holds several listings at once: the phone's chat keeps an older
    project's buttons above a newer one's, and both must still resume. Listing a project again
    replaces its own rows, so one that has gone stops resolving. The least recently listed
    projects are dropped past the bound, never one of the listing being recorded.
    """

    def __init__(self, projects: int = _KNOWN_PROJECTS) -> None:
        self._projects = projects
        self._known: dict[ProjectId, dict[ConversationReference, ResolvedConversation]] = {}

    def replace(
        self, projects: Iterable[ProjectId], entries: Iterable[ResolvedConversation]
    ) -> None:
        listed: dict[ProjectId, dict[ConversationReference, ResolvedConversation]] = {
            project_id: {} for project_id in projects
        }
        for entry in entries:
            listed[entry.summary.project_id][entry.summary.reference] = entry
        kept = [(key, rows) for key, rows in self._known.items() if key not in listed]
        room = max(0, self._projects - len(listed))
        self._known = dict(kept[len(kept) - room :] if room < len(kept) else kept) | listed

    def get(self, reference: ConversationReference) -> ResolvedConversation | None:
        for rows in self._known.values():
            if reference in rows:
                return rows[reference]
        return None


class ProfileConversationCatalogue:
    """Keep provider identities isolated while exposing one typed catalogue port."""

    def __init__(
        self,
        catalogues: Mapping[ProfileId, ConversationCatalog],
        *,
        answer_seconds: float = ANSWER_SECONDS,
        loaded: Mapping[ProfileId, LoadedThreads] | None = None,
        loaded_seconds: float = LOADED_SECONDS,
    ) -> None:
        self._catalogues = dict(catalogues)
        self._answer_seconds = answer_seconds
        self._loaded = dict(loaded or {})
        self._loaded_seconds = loaded_seconds

    async def list_conversations(
        self,
        *,
        profile_id: ProfileId | None,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
        held: frozenset[tuple[ProfileId, str]] = frozenset(),
    ) -> ConversationCataloguePage:
        if profile_id is None:
            return await self._every_agent(project_id, page, page_size, held)
        catalogue = self._catalogues.get(profile_id)
        if catalogue is None:
            return ConversationCataloguePage((), page, 1, "profile_not_supported")
        return await catalogue.list_conversations(
            profile_id=profile_id, project_id=project_id, page=page, page_size=page_size
        )

    async def _every_agent(
        self,
        project_id: ProjectId | None,
        page: int,
        page_size: int,
        held: frozenset[tuple[ProfileId, str]],
    ) -> ConversationCataloguePage:
        """One list of every agent's conversations, newest first, without the `held` ones.

        All are asked at once, each under its own limit. One that fails or runs out of time is
        named in `unanswered` and costs its own rows only. A page past the end answers the last
        one: the list is shorter when an agent that answered page 1 does not answer page 2.
        """
        if page < 1 or page_size < 1:
            raise ValueError("catalogue page bounds are invalid")
        profiles = tuple(self._catalogues)
        answers, threads = await asyncio.gather(
            asyncio.gather(*(self._ask(name, project_id, held) for name in profiles)),
            asyncio.gather(*(self._loaded_threads(name) for name in profiles)),
        )
        if any(
            answer is not None and answer.unavailable_reason == "project_not_available"
            for answer in answers
        ):
            return ConversationCataloguePage((), 1, 1, "project_not_available")
        rows = []
        unanswered = []
        loaded: set[ConversationReference] = set()
        for profile_id, answer, on_server in zip(profiles, answers, threads, strict=True):
            if answer is None or answer.unavailable_reason is not None:
                unanswered.append(profile_id)
            else:
                rows.extend(answer.conversations)
                loaded |= await self._among(profile_id, answer, on_server)
        # Stable, over the registry's order: rows of one instant keep their places.
        rows.sort(key=lambda row: row.updated_at, reverse=True)
        page_count = max(1, (len(rows) + page_size - 1) // page_size)
        page = min(page, page_count)
        start = (page - 1) * page_size
        return ConversationCataloguePage(
            tuple(rows[start : start + page_size]),
            page,
            page_count,
            unanswered=tuple(unanswered),
            loaded=frozenset(loaded),
        )

    async def _loaded_threads(self, profile_id: ProfileId) -> frozenset[str]:
        """What the agent's shared server has loaded; nothing when it has none or cannot say."""
        server = self._loaded.get(profile_id)
        if server is None:
            return frozenset()
        try:
            async with asyncio.timeout(self._loaded_seconds):
                return await server.loaded_threads()
        except Exception as error:
            # An agent with no server running is the ordinary case, so this is no warning.
            _LOG.debug("%s did not say what it has loaded: %s", profile_id, error)
        return frozenset()

    async def _among(
        self, profile_id: ProfileId, answer: ConversationCataloguePage, threads: frozenset[str]
    ) -> set[ConversationReference]:
        """The listed rows whose conversation is one of `threads`."""
        if not threads:
            return set()
        found = set()
        try:
            for row in answer.conversations:
                known = await self._catalogues[profile_id].resolve_conversation(row.reference)
                if known is not None and known.provider_conversation_id.value in threads:
                    found.add(row.reference)
        except Exception:
            _LOG.exception("%s could not match what it has loaded", profile_id)
        return found

    async def _ask(
        self,
        profile_id: ProfileId,
        project_id: ProjectId | None,
        held: frozenset[tuple[ProfileId, str]],
    ) -> ConversationCataloguePage | None:
        catalogue = self._catalogues[profile_id]
        mine = {conversation for owner, conversation in held if owner == profile_id}
        try:
            async with asyncio.timeout(self._answer_seconds):
                answer = await catalogue.list_conversations(
                    profile_id=profile_id,
                    project_id=project_id,
                    page=1,
                    page_size=_MAX_CATALOGUE_ITEMS,
                )
                if not mine:
                    return answer
                kept = []
                for row in answer.conversations:
                    # The page carries no provider id on purpose; its own catalogue knows it.
                    known = await catalogue.resolve_conversation(row.reference)
                    if known is None or known.provider_conversation_id.value not in mine:
                        kept.append(row)
                return replace(answer, conversations=tuple(kept))
        except TimeoutError:
            _LOG.warning("%s did not list its conversations in time", profile_id)
        except Exception:
            _LOG.exception("%s could not list its conversations", profile_id)
        return None

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        for catalogue in self._catalogues.values():
            resolved = await catalogue.resolve_conversation(reference)
            if resolved is not None:
                return resolved
        return None

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        capabilities = []
        for catalogue in self._catalogues.values():
            capabilities.extend(await catalogue.resume_capabilities())
        return tuple(capabilities)


async def project_folders(
    projects: tuple[tuple[ProjectId, Path], ...],
    worktree_folders: ProjectWorktreeFolders | None,
) -> tuple[tuple[ProjectId, Path, Path | None], ...]:
    """Every folder a project's conversations can be filed under: its own, then each live
    session worktree (BL-116). The second item is the folder to look in (resolved for a
    worktree); the third is the worktree as stored, None for the project's own folder, and is
    what a conversation found there carries into its resume."""
    folders: list[tuple[ProjectId, Path, Path | None]] = []
    for project_id, path in projects:
        folders.append((project_id, path, None))
        if worktree_folders is None:
            continue
        try:
            worktrees = await worktree_folders(project_id)
        except Exception:
            # The worktree rows are the domain store, which another process writes: a locked or
            # unreadable read costs this listing its worktree conversations, never the
            # project's own or another provider's.
            _LOG.exception("worktree folders of %s could not be read; listed without", project_id)
            continue
        # Asked for by the resolved path, as the pane's cwd is: that is the folder the agent
        # records its conversations under, and a provider that filters by exact cwd misses any
        # other spelling. Tagged with the path as stored, which is what a resume binds by and
        # what the store matches exactly.
        folders.extend(
            (project_id, worktree.resolve(strict=False), worktree) for worktree in worktrees
        )
    return tuple(folders)


def unique_conversations(
    entries: list[ResolvedConversation], project_paths: Mapping[ProjectId, Path]
) -> list[ResolvedConversation]:
    """One row per provider conversation, newest metadata first, before pagination."""
    seen = set()
    result = []
    for entry in sorted(entries, key=lambda entry: entry.summary.updated_at, reverse=True):
        key = (entry.summary.profile_id, entry.provider_conversation_id)
        if key not in seen:
            seen.add(key)
            root = project_paths.get(entry.summary.project_id)
            result.append(replace(entry, project_root=None if root is None else root.resolve()))
    return result
