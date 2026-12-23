"""Pi's past sessions, listed from the files Pi keeps of them.

Pi writes one JSONL file per session under `~/.pi/agent/sessions/--<folder>--/`, when its first
answer ends (`docs/acceptance-pi-events.md`, 0.85.1). Files are read and never written, and
nothing is asked of Pi. A session the owner keeps elsewhere, by Pi's own `sessionDir` setting, is
not listed.
"""

from __future__ import annotations

import asyncio
import json
import re
import stat
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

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

_PROFILE = ProfileId("pi")
#: The newest files kept, as every catalogue keeps (`catalogue.py`); a name is looked for in
#: these alone.
_MAX_CATALOGUE_ITEMS = 250
_BLOCK = 262_144
#: How far back from its end a file is searched for the name. An older one reads as unnamed.
_NAME_SEARCH = 4 * 1024 * 1024
#: Pi opens anything with a slash or a `.jsonl` end as a file, wherever it is, and not as an id.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
#: How Pi begins a line that names the session. No message can hold it: inside a JSON string the
#: line break and the quotes are escaped.
_NAME_LINE = b'\n{"type":"session_info",'


class PiSessionCatalogue:
    """List the sessions held in a project's folder, by the name Pi shows for each."""

    def __init__(
        self,
        project_paths: Mapping[ProjectId, Path],
        *,
        sessions_root: Path,
        worktree_folders: ProjectWorktreeFolders | None = None,
    ) -> None:
        self._project_paths = project_paths
        self._sessions_root = sessions_root
        self._worktree_folders = worktree_folders
        self._known = KnownConversations()
        #: Each file's description, with the size and time it was read at.
        self._described: dict[Path, tuple[tuple[int, int], str | None]] = {}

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
        except OSError:
            return ConversationCataloguePage((), page, 1, "catalogue_unavailable")
        self._known.replace([key for key, _path in projects], entries)
        return _page(entries, page, page_size)

    async def resolve_conversation(
        self, reference: ConversationReference
    ) -> ResolvedConversation | None:
        return self._known.get(reference)

    async def resume_capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        # A host where Pi was never used has no folder: an empty history, not an unreadable one.
        return (ProfileResumeCapability(_PROFILE, True, True),)

    def _read(
        self, folders: tuple[tuple[ProjectId, Path, Path | None], ...]
    ) -> list[ResolvedConversation]:
        found: list[ResolvedConversation] = []
        files: dict[tuple[ConversationReference, Path | None], Path] = {}
        for project_id, path, worktree in folders:
            folder = path.resolve(strict=False)
            directory = self._sessions_root / _directory_name(folder)
            if not directory.is_dir():
                continue
            for file in directory.glob("*.jsonl"):
                source = _session_of(file, folder)
                if source is None:
                    continue
                conversation, updated_at = source
                summary = ConversationSummary(
                    _reference(project_id, conversation),
                    _PROFILE,
                    project_id,
                    ConversationState.RESUMABLE,
                    updated_at,
                )
                found.append(ResolvedConversation(summary, conversation, worktree))
                files[summary.reference, worktree] = file
        kept = unique_conversations(found, self._project_paths)[:_MAX_CATALOGUE_ITEMS]
        return [
            replace(
                entry,
                summary=replace(
                    entry.summary,
                    description=self._describe(files[entry.summary.reference, entry.folder]),
                ),
            )
            for entry in kept
        ]

    def _describe(self, file: Path) -> str | None:
        """`_description`, read again only once the file has changed."""
        try:
            status = file.stat()
        except OSError:
            return None
        written = status.st_size, status.st_mtime_ns
        before = self._described.get(file)
        if before is None or before[0] != written:
            before = self._described[file] = written, _description(file)
        return before[1]

    def _projects_for(
        self, project_id: ProjectId | None
    ) -> tuple[tuple[ProjectId, Path], ...] | None:
        if project_id is None:
            return tuple(self._project_paths.items())
        path = self._project_paths.get(project_id)
        return None if path is None else ((project_id, path),)


def _directory_name(folder: Path) -> str:
    """Pi's own rule (`getDefaultSessionDirPath`). Two folders can share one name."""
    return f"--{re.sub(r'[/:\\]', '-', str(folder).removeprefix('/'))}--"


def _session_of(file: Path, folder: Path) -> tuple[ProviderConversationId, datetime] | None:
    """The id of a session held in `folder` and when its file last changed, or None."""
    try:
        status = file.stat()
        # A named pipe under a session's name would hold its reader for ever.
        if not stat.S_ISREG(status.st_mode):
            return None
        with file.open("rb") as records:
            header = _record(records.readline(_BLOCK))
        if header.get("type") != "session" or header.get("cwd") != str(folder):
            return None
        conversation = header.get("id")
        if not isinstance(conversation, str) or _ID.fullmatch(conversation) is None:
            return None
        return ProviderConversationId(conversation), datetime.fromtimestamp(status.st_mtime, UTC)
    except (OSError, ValueError):
        return None


def _record(line: bytes) -> dict[str, object]:
    """One line as Pi wrote it; empty for a line that is not a whole record."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _description(file: Path) -> str | None:
    """The name Pi shows for the session: the one the owner gave it, else its first message."""
    try:
        with file.open("rb") as records:
            return display_description(_name(records)) or _first_message(records)
    except OSError:
        return None


def _name(records: BinaryIO) -> object:
    """What the newest naming line holds. An empty name takes the earlier one away."""
    end = records.seek(0, 2)
    stop = max(0, end - _NAME_SEARCH)
    after = b""
    while end > stop:
        start = max(stop, end - _BLOCK)
        records.seek(start)
        block = records.read(end - start) + after
        at = block.rfind(_NAME_LINE)
        if at >= 0:
            records.seek(start + at + 1)
            return _record(records.readline(_BLOCK)).get("name")
        after = block[: len(_NAME_LINE) - 1]
        end = start
    return None


def _first_message(records: BinaryIO) -> str | None:
    """The owner's first words, from the start of the file alone."""
    records.seek(0)
    for line in records.read(_BLOCK).splitlines():
        message = _record(line).get("message")
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
        said = [part.get("text") for part in parts if isinstance(part, dict)]
        words = display_description(" ".join(text for text in said if isinstance(text, str)))
        if words is not None:
            return words
    return None


def _reference(project_id: ProjectId, source: ProviderConversationId) -> ConversationReference:
    digest = sha256(f"pi\0{project_id}\0{source.value}".encode()).hexdigest()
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
