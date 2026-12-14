"""A conversation found in a worktree resumes into that worktree (BL-116).

Driven through the real stores and the real terminal's intent writer, with only tmux faked:
the claim is about the folder the resumed pane starts in, and that is the `cwd` the terminal
writes into the intent document before it asks tmux for anything.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.tmux.gateway import TmuxInventory
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.adapters.workflow.roots import acceptable_root
from remote_agents.application.commands import ResumeCommand
from remote_agents.application.services import SessionService
from remote_agents.application.session_folders import SessionFolders
from remote_agents.domain.conversations import (
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.worktree_store import Worktree

_PROJECT = ProjectId("opaque-editor")
_CLAUDE = ProfileId("claude")


class _Gateway:
    """No pane ever comes up; only the intent the terminal writes first is read."""

    def __init__(self, intent_directory: Path) -> None:
        self.intent_directory = intent_directory
        self.launched = 0

    async def inventory(self) -> TmuxInventory:
        return TmuxInventory((), ())

    async def capture(self, _session_id: SessionId) -> str:
        return ""

    async def launch(self, *_args: object) -> None:
        self.launched += 1


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.intents = tmp_path / "intents"
        connection = open_database(tmp_path / "sessions.sqlite3")
        self.sessions = SQLiteSessionStore(connection)
        self.worktrees = SQLiteWorktreeStore(connection)
        self.folders = SQLiteFolderBindings(connection, accept=acceptable_root)
        self.gateway = _Gateway(self.intents)
        folders = SessionFolders({_PROJECT: self.project}, self.worktrees, self.folders)
        terminal = TmuxTerminal(
            self.gateway,  # type: ignore[arg-type]
            {_PROJECT: self.project},
            {},
            startup_timeout=0.05,
            resume_profile_factories={
                _CLAUDE: lambda _s, _c, _server: LaunchProfile(
                    "/usr/bin/claude", ("/usr/bin/claude", "--resume", "x"), {}, None, ("C-c",)
                )
            },
            folder_for=folders.folder_for,
        )
        self.service = SessionService(
            self.sessions, terminal, worktrees=self.worktrees, folder_bindings=self.folders
        )

    async def worktree(self, path: Path, *, removed: bool = False) -> Path:
        """A worktree recorded by an earlier, ended session, as a rollover or resume finds it."""
        path.mkdir(parents=True, exist_ok=True)
        # Production folder validation requires a surviving owned git root, including
        # for a recorded worktree. A plain directory cannot model that premise.
        import subprocess

        subprocess.run(["git", "init", "-q", "--template=", str(path)], check=True, timeout=60)
        earlier = SessionRecord(
            SessionId.new(),
            _PROJECT,
            _CLAUDE,
            SessionDisplayIdentity("editor", "claude", "regular", 1),
            SessionState.ENDED,
            datetime(2026, 10, 10, tzinfo=UTC),
        )
        await self.sessions.save(earlier)
        await self.worktrees.record(
            Worktree(
                path=path,
                project_id=_PROJECT,
                branch="ra/earlier",
                base_branch="main",
                base_commit="a" * 40,
                copied={},
                created_at=datetime(2026, 10, 10, tzinfo=UTC),
                removed_at=None,
            ),
            bound_to=earlier.session_id,
        )
        if removed:
            await self.worktrees.mark_removed(path, at=datetime(2026, 10, 11, tzinfo=UTC))
        return path

    async def resume(self, folder: Path | None, key: str, conversation_of: str | None = None):
        conversation = ResolvedConversation(
            ConversationSummary(
                ConversationReference(f"c-{key:0>64}"[:66]),
                _CLAUDE,
                _PROJECT,
                ConversationState.RESUMABLE,
                datetime(2026, 10, 10, tzinfo=UTC),
                None,
            ),
            ProviderConversationId(f"conversation-{conversation_of or key}"),
            folder=folder,
        )
        return await self.service.resume(ResumeCommand(_PROJECT, _CLAUDE, conversation, key))

    def intent_cwd(self, session_id: SessionId) -> str:
        document = json.loads((self.intents / f"{session_id}.json").read_text(encoding="utf-8"))
        return document["cwd"]


@pytest.mark.asyncio
async def test_a_conversation_found_in_a_worktree_resumes_into_it(tmp_path) -> None:
    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")

    outcome = await harness.resume(worktree, "1")

    bound = await harness.worktrees.folder_for(outcome.record.session_id)
    assert bound is not None and bound.path == worktree
    assert harness.intent_cwd(outcome.record.session_id) == str(worktree.resolve())


@pytest.mark.asyncio
async def test_a_conversation_found_in_the_project_folder_resumes_there(tmp_path) -> None:
    harness = _Harness(tmp_path)

    outcome = await harness.resume(None, "2")

    assert await harness.worktrees.folder_for(outcome.record.session_id) is None
    assert harness.intent_cwd(outcome.record.session_id) == str(harness.project.resolve())


@pytest.mark.asyncio
async def test_a_conversation_whose_worktree_was_removed_is_refused(tmp_path) -> None:
    """Removed between the listing and the press: refused, never resumed in the project."""
    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "gone", removed=True)

    outcome = await harness.resume(worktree, "3")

    assert outcome.created
    assert outcome.worktree_removed
    assert outcome.record.state is SessionState.FAILED
    assert harness.gateway.launched == 0
    assert not (harness.intents / f"{outcome.record.session_id}.json").exists()


@pytest.mark.asyncio
async def test_a_worktree_conversation_with_no_store_wired_is_refused(tmp_path) -> None:
    """A service that cannot bind must not quietly resume a worktree conversation elsewhere."""
    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")
    harness.service = SessionService(harness.sessions, harness.service._terminal)

    outcome = await harness.resume(worktree, "4")

    assert outcome.worktree_removed
    assert harness.gateway.launched == 0


class _Readers:
    """Records the workspace each usage query is searched under."""

    def __init__(self) -> None:
        self.workspaces: list[Path] = []

    def read(self, query):
        self.workspaces.append(query.workspace)
        return None


@pytest.mark.asyncio
async def test_a_worktree_sessions_usage_is_read_under_its_worktree(tmp_path) -> None:
    """Its conversation is filed under the worktree's folder, not the project's."""
    from remote_agents.composition.backend import _usage_reader

    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")
    bound = await harness.resume(worktree, "5")
    regular = await harness.resume(None, "6")
    readers = _Readers()
    folders = SessionFolders({_PROJECT: harness.project}, harness.worktrees)
    read = _usage_reader(harness.sessions, folders.folder_for, readers)  # type: ignore[arg-type]

    await read(bound.record.session_id)
    await read(regular.record.session_id)

    assert readers.workspaces == [worktree, harness.project]


@pytest.mark.asyncio
async def test_a_removed_worktree_sessions_usage_is_not_read_anywhere(tmp_path) -> None:
    from remote_agents.composition.backend import _usage_reader

    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")
    bound = await harness.resume(worktree, "7")
    await harness.worktrees.mark_removed(worktree, at=datetime(2026, 10, 12, tzinfo=UTC))
    readers = _Readers()
    folders = SessionFolders({_PROJECT: harness.project}, harness.worktrees)
    read = _usage_reader(harness.sessions, folders.folder_for, readers)  # type: ignore[arg-type]

    assert await read(bound.record.session_id) is None
    assert readers.workspaces == []


@pytest.mark.asyncio
async def test_a_refused_resume_does_not_hold_the_conversation(tmp_path) -> None:
    """Refused before any pane existed (the folder was claimed for removal), then the claim is
    given back: the next press is a real attempt, not the dead record of the first."""
    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")
    assert await harness.worktrees.claim_for_removal(
        worktree, at=datetime(2026, 10, 11, tzinfo=UTC)
    )

    refused = await harness.resume(worktree, "8")
    await harness.worktrees.release_claim(worktree)
    again = await harness.resume(worktree, "9", conversation_of="8")

    assert refused.worktree_removed
    assert again.created
    assert again.record.session_id != refused.record.session_id
    bound = await harness.worktrees.folder_for(again.record.session_id)
    assert bound is not None and bound.path == worktree


@pytest.mark.asyncio
async def test_a_bind_that_fails_leaves_the_record_failed_not_starting(tmp_path) -> None:
    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")

    async def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    harness.worktrees.bind = locked  # type: ignore[method-assign]

    outcome = await harness.resume(worktree, "10")

    assert outcome.record.state is SessionState.FAILED
    assert not outcome.worktree_removed, "a locked store is not a removed worktree"
    assert harness.gateway.launched == 0


@pytest.mark.asyncio
async def test_a_successor_of_a_regular_predecessor_launches_in_the_project(tmp_path) -> None:
    """With the worktree rows wired, as production has them."""
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)
    harness.service._terminal._profile_factories[_CLAUDE] = lambda _s, _r, _server: LaunchProfile(
        "/usr/bin/claude", ("/usr/bin/claude",), {}, None, ("C-c",)
    )
    predecessor = await harness.resume(None, "11")

    successor = await harness.service.launch(
        LaunchCommand(
            _PROJECT, _CLAUDE, "rollover:x", reuse_folder_of=predecessor.record.session_id
        )
    )

    assert await harness.worktrees.folder_for(successor.record.session_id) is None
    assert harness.intent_cwd(successor.record.session_id) == str(harness.project.resolve())


@pytest.mark.asyncio
async def test_a_successor_whose_lookup_fails_is_failed_not_left_starting(tmp_path) -> None:
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)

    async def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    harness.worktrees.folder_for = locked  # type: ignore[method-assign]

    outcome = await harness.service.launch(
        LaunchCommand(_PROJECT, _CLAUDE, "rollover:y", reuse_folder_of=SessionId.new())
    )

    assert outcome.record.state is SessionState.FAILED
    assert harness.gateway.launched == 0


@pytest.mark.asyncio
async def test_a_resume_the_terminal_refused_before_any_pane_does_not_hold_it(tmp_path) -> None:
    """The row is live but its folder was deleted by hand: the bind succeeds, the terminal
    refuses (`worktree_removed`) before any pane exists. The next press is a real attempt."""
    import shutil

    harness = _Harness(tmp_path)
    worktree = await harness.worktree(tmp_path / "worktrees" / "one")
    shutil.rmtree(worktree)

    first = await harness.resume(worktree, "12")
    again = await harness.resume(worktree, "13", conversation_of="12")

    assert first.worktree_removed
    assert again.created
    assert again.record.session_id != first.record.session_id


@pytest.mark.asyncio
async def test_a_folder_deleted_by_hand_is_not_offered_for_resume(tmp_path) -> None:
    """The list and the lookup apply one rule: a worktree that is not a folder is gone."""
    import shutil

    harness = _Harness(tmp_path)
    kept = await harness.worktree(tmp_path / "worktrees" / "kept")
    deleted = await harness.worktree(tmp_path / "worktrees" / "deleted")
    shutil.rmtree(deleted)
    folders = SessionFolders({_PROJECT: harness.project}, harness.worktrees)

    assert await folders.worktree_folders(_PROJECT) == (kept,)


# -- a folder outside the project (DEC-131) --------------------------------------------------


def _git_top_level(path: Path) -> Path:
    import subprocess

    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", str(path)], check=True, timeout=60)
    return path.resolve()


def _launchable(harness: _Harness) -> None:
    harness.service._terminal._profile_factories[_CLAUDE] = lambda _s, _r, _server: LaunchProfile(
        "/usr/bin/claude", ("/usr/bin/claude",), {}, None, ("C-c",)
    )


@pytest.mark.asyncio
async def test_a_launch_with_a_folder_binds_it_before_its_pane_starts_there(tmp_path) -> None:
    """The pane's folder is asked of the lookup, so a pane in the folder is a binding that was
    persisted first (DEC-004); and it outlives the process, as every row does."""
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)
    _launchable(harness)
    there = _git_top_level(tmp_path / "there")

    outcome = await harness.service.launch(LaunchCommand(_PROJECT, _CLAUDE, "f-1", folder=there))

    assert harness.intent_cwd(outcome.record.session_id) == str(there)
    assert await harness.folders.folder_for(outcome.record.session_id) == there


@pytest.mark.asyncio
async def test_a_launch_whose_folder_vanished_is_refused_not_moved(tmp_path) -> None:
    """Never started in the project folder instead (DEC-123): no pane at all."""
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)
    _launchable(harness)

    outcome = await harness.service.launch(
        LaunchCommand(_PROJECT, _CLAUDE, "f-2", folder=tmp_path / "vanished")
    )

    assert outcome.record.state is SessionState.FAILED
    assert harness.gateway.launched == 0
    assert not (harness.intents / f"{outcome.record.session_id}.json").exists()
    assert not outcome.worktree_removed, "a refused folder is not a removed worktree"
    assert getattr(outcome, "folder_unavailable", False)


@pytest.mark.asyncio
async def test_a_successor_of_a_folder_bound_session_gets_the_same_folder(tmp_path) -> None:
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)
    _launchable(harness)
    there = _git_top_level(tmp_path / "there")
    first = await harness.service.launch(LaunchCommand(_PROJECT, _CLAUDE, "f-3", folder=there))

    successor = await harness.service.launch(
        LaunchCommand(_PROJECT, _CLAUDE, "f-4", reuse_folder_of=first.record.session_id)
    )

    assert await harness.folders.folder_for(successor.record.session_id) == there
    assert harness.intent_cwd(successor.record.session_id) == str(there)


def test_a_folder_cannot_be_combined_with_a_reused_folder_or_a_worktree() -> None:
    from remote_agents.application.commands import LaunchCommand

    with pytest.raises(ValueError):
        LaunchCommand(_PROJECT, _CLAUDE, "f-5", folder=Path("/x"), reuse_folder_of=SessionId.new())
    with pytest.raises(ValueError):
        LaunchCommand(_PROJECT, _CLAUDE, "f-6", folder=Path("/x"), mode="worktree")


@pytest.mark.parametrize("operation", ["launch", "resume"])
@pytest.mark.parametrize("target", ["missing", "file"])
async def test_unavailable_regular_folder_survives_into_outcome_and_allows_retry(
    tmp_path, operation, target
):
    from remote_agents.application.commands import LaunchCommand

    harness = _Harness(tmp_path)
    _launchable(harness)
    existing = SessionRecord(
        SessionId.new(),
        _PROJECT,
        _CLAUDE,
        SessionDisplayIdentity("editor", "claude", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 10, 10, tzinfo=UTC),
    )
    await harness.sessions.save(existing)
    harness.project.rmdir()
    if target == "file":
        harness.project.write_text("not a directory")

    async def attempt(key):
        if operation == "launch":
            return await harness.service.launch(LaunchCommand(_PROJECT, _CLAUDE, key))
        return await harness.resume(None, key, conversation_of="91")

    first = await attempt("91")
    again = await attempt("92")
    for outcome in (first, again):
        assert getattr(outcome, "folder_unavailable", False)
        assert not outcome.worktree_removed
        assert outcome.record.state is SessionState.FAILED
        if operation == "resume":
            assert outcome.created
            assert outcome.record.resume_source_id is None
    assert first.record.session_id != again.record.session_id
    assert await harness.sessions.get(existing.session_id) == existing
    assert harness.gateway.launched == 0
    assert not harness.intents.exists()


async def test_gone_outside_binding_is_not_reported_as_a_removed_worktree(tmp_path):
    import shutil

    harness = _Harness(tmp_path)
    _launchable(harness)
    there = _git_top_level(tmp_path / "outside")
    sid = SessionId.new()
    await harness.sessions.save(
        SessionRecord(
            sid,
            _PROJECT,
            _CLAUDE,
            SessionDisplayIdentity("editor", "claude", "regular", 1),
            SessionState.STARTING,
            datetime(2026, 10, 10, tzinfo=UTC),
        )
    )
    assert await harness.folders.bind(sid, there)
    shutil.rmtree(there)

    observation = await harness.service._terminal.launch(sid, _PROJECT, _CLAUDE)

    assert observation.detail == "folder_unavailable"
    assert harness.gateway.launched == 0
    assert not harness.intents.exists()
