"""Antigravity's earlier conversations, listed from the database it keeps of them.

One row per conversation, in `~/.gemini/antigravity-cli/conversation_summaries.db`
(`docs/acceptance-agy-files.md`, 1.6.3). The database itself is never opened: while an `agy` runs
its newest rows are in the write-ahead log alone, so a read that leaves nothing behind misses them,
and one that sees them shares a file with Antigravity. Both files are copied, and the copy is read.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

from remote_agents.adapters.agents.catalogue import (
    KnownConversations,
    project_folders,
    unique_conversations,
)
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

_PROFILE = ProfileId("agy")
#: The newest rows kept, as every catalogue keeps (`catalogue.py`).
_MAX_CATALOGUE_ITEMS = 250
#: A checkpoint between the two copies loses rows, so files that changed are copied again.
_COPIES = 5
#: It becomes an argument of a launch, where a leading dash would be read as an option.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}")
#: A subagent has a parent, and a session where only a command was typed has no step. The same
#: database holds every conversation's words, in tables that are not read.
_CONVERSATIONS = """
SELECT conversation_id, title, preview, last_modified_time, workspace_uris
FROM conversation_summaries
WHERE coalesce(parent_conversation_id, '') = '' AND coalesce(nesting_depth, 0) = 0
AND step_count > 0
"""


class _Held(NamedTuple):
    """One conversation, and the folder it was begun in."""

    conversation: ProviderConversationId
    description: str | None
    updated_at: datetime
    folder: str


class _Unread(NamedTuple):
    """A conversation that cannot be listed: its id as it is written, and its folder if known."""

    conversation: object
    folder: str | None


class AgyConversationCatalogue:
    """List the conversations held in a project's folder, by the title Antigravity shows."""

    def __init__(
        self,
        project_paths: Mapping[ProjectId, Path],
        *,
        database: Path,
        worktree_folders: ProjectWorktreeFolders | None = None,
    ) -> None:
        self._project_paths = project_paths
        self._database = database
        self._worktree_folders = worktree_folders
        self._known = KnownConversations()
        #: The rows last read, with the state both files were in.
        self._last: tuple[object, tuple[_Held | _Unread, ...]] | None = None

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
            # Off the event loop: every other agent is being listed on it at the same time.
            entries = await asyncio.to_thread(self._read, folders)
        except (OSError, sqlite3.Error):
            return ConversationCataloguePage((), page, 1, "catalogue_unavailable")
        self._known.replace([key for key, _path in projects], entries)
        return _page(entries, page, page_size)

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        known = self._known.get(reference)
        if known is None:
            return None
        try:
            rows = await asyncio.to_thread(self._rows)
        except (OSError, sqlite3.Error):
            return known  # nothing says that it is gone
        # Antigravity opens a new, empty conversation for an id it no longer holds, without a word.
        source = known.provider_conversation_id
        return known if any(row.conversation in (source, source.value) for row in rows) else None

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        # A host where it was never used has no database: an empty history, not an unreadable one.
        return (ProfileResumeCapability(_PROFILE, True, True),)

    def _read(
        self, folders: tuple[tuple[ProjectId, Path, Path | None], ...]
    ) -> list[ResolvedConversation]:
        rows = self._rows()
        begun_in = {
            folder: _real(Path(folder)) for folder in {row.folder for row in rows} if folder
        }
        found = [
            ResolvedConversation(
                ConversationSummary(
                    _reference(project_id, row.conversation),
                    _PROFILE,
                    project_id,
                    ConversationState.RESUMABLE,
                    row.updated_at,
                    description=row.description,
                ),
                row.conversation,
                worktree,
            )
            for project_id, path, worktree in folders
            for folder in (_real(path),)
            for row in rows
            if isinstance(row, _Held) and begun_in[row.folder] == folder
        ]
        wanted = {_real(path) for _project_id, path, _worktree in folders}
        if not found and any(
            isinstance(row, _Unread) and (row.folder is None or begun_in[row.folder] in wanted)
            for row in rows
        ):
            raise OSError("a conversation that may be this project's cannot be read")
        return unique_conversations(found, self._project_paths)[:_MAX_CATALOGUE_ITEMS]

    def _rows(self) -> tuple[_Held | _Unread, ...]:
        """Every conversation, read again only once Antigravity has written."""
        files = (self._database, self._database.with_name(f"{self._database.name}-wal"))
        for _ in range(_COPIES):
            before = [_state(file) for file in files]
            if before[0] is None:
                return ()
            if self._last is not None and self._last[0] == before:
                return self._last[1]
            with tempfile.TemporaryDirectory(prefix="remote-agents-agy-") as private:
                copies = [Path(private) / file.name for file in files]
                try:
                    for file, copy, state in zip(files, copies, before, strict=True):
                        if state is not None:
                            shutil.copyfile(file, copy)
                except FileNotFoundError:
                    continue
                if [_state(file) for file in files] != before:
                    continue
                rows = _conversations(copies[0])
            self._last = before, rows
            return rows
        raise OSError("Antigravity's list kept changing while it was copied")

    def _projects_for(
        self, project_id: ProjectId | None
    ) -> tuple[tuple[ProjectId, Path], ...] | None:
        if project_id is None:
            return tuple(self._project_paths.items())
        path = self._project_paths.get(project_id)
        return None if path is None else ((project_id, path),)


def _real(folder: Path) -> Path:
    """The folder behind any link, or as it is written where its links lead nowhere."""
    try:
        return folder.resolve()
    except (OSError, RuntimeError):
        return folder


def _state(file: Path) -> tuple[int, int, int] | None:
    """What tells one state of a file from the next; None for a file that is not there."""
    try:
        status = file.stat()
    except FileNotFoundError:
        return None
    # A named pipe under this name would hold its reader for ever.
    if not stat.S_ISREG(status.st_mode):
        raise OSError(f"{file.name} is not a file")
    return status.st_ino, status.st_size, status.st_mtime_ns


def _conversations(copy: Path) -> tuple[_Held | _Unread, ...]:
    with closing(sqlite3.connect(copy)) as connection:
        # Text that is not UTF-8 spoils its own row, not the whole read.
        connection.text_factory = lambda raw: raw.decode("utf-8", "replace")
        rows = connection.execute(_CONVERSATIONS).fetchall()
    return tuple(each for row in rows if (each := _held(*row)) is not None)


def _held(
    conversation: object, title: object, preview: object, modified: object, folders: object
) -> _Held | _Unread | None:
    """One row as it is listed, or None for one begun in no folder."""
    try:
        listed = json.loads(str(folders))
        first = listed[0] if listed else None
    except (ValueError, LookupError, TypeError, RecursionError):
        return _Unread(conversation, None)
    if listed == []:
        return None
    if not isinstance(first, str) or not first.startswith("file:///") or "%00" in first:
        return _Unread(conversation, None)
    folder = unquote(first.removeprefix("file://"))
    if not isinstance(conversation, str) or _ID.fullmatch(conversation) is None:
        return _Unread(conversation, folder)
    # A number of seconds can read as a day of another century.
    if not isinstance(modified, str):
        return _Unread(conversation, folder)
    try:
        updated_at = datetime.fromisoformat(modified)
    except ValueError:
        return _Unread(conversation, folder)
    return _Held(
        ProviderConversationId(conversation),
        display_description(title) or display_description(preview),
        updated_at if updated_at.tzinfo is not None else updated_at.replace(tzinfo=UTC),
        folder,
    )


def _reference(project_id: ProjectId, source: ProviderConversationId) -> ConversationReference:
    digest = sha256(f"agy\0{project_id}\0{source.value}".encode()).hexdigest()
    return ConversationReference(f"c-{digest}")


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
