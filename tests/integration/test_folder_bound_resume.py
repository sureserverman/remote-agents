"""Durable folder ownership through catalogue, manual selection and restart recovery."""

import asyncio
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_permission_presets import CODEX, PROJECT, Rig, conversation

from remote_agents.adapters.agents.codex.sessions import CodexSessionCatalogue
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.workflow.roots import acceptable_root
from remote_agents.application.commands import LaunchCommand, ResumeCommand
from remote_agents.application.interrupted_resume import (
    InterruptedResumePass,
    RestartSnapshot,
    SessionAtRestart,
)
from remote_agents.application.session_folders import FreshTarget, SessionFolders
from remote_agents.domain.models import ProjectId, SessionId, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.state_machine import LifecycleEvent

OTHER = ProjectId("other-project")
NOW = datetime(2026, 10, 28, tzinfo=UTC)


def checkout(path):
    path.mkdir()
    subprocess.run(["git", "init", "-q", "--template=", str(path)], check=True)
    return path.resolve()


@pytest.fixture
def rig(tmp_path):
    value = Rig(tmp_path)
    value.project = checkout(tmp_path / "project")
    value.outside = checkout(tmp_path / "outside")
    value.worktrees = SQLiteWorktreeStore(value.connection)
    value.folders = SQLiteFolderBindings(value.connection, accept=acceptable_root)
    value.authority = SessionFolders({PROJECT: value.project}, value.worktrees, value.folders)
    value.service._project_paths = value.authority._project_paths
    value.service._worktrees = value.worktrees
    value.service._folder_bindings = value.folders
    value.launched_folders = []
    original = value.terminal.resume

    async def resume(session_id, project_id, profile_id, source_id, **kwargs):
        value.launched_folders.append(await value.authority.folder_for(session_id, project_id))
        return await original(session_id, project_id, profile_id, source_id, **kwargs)

    value.terminal.resume = resume
    yield value
    value.connection.close()


async def ended_binding(rig, *, project=PROJECT, preset=PermissionPreset.ASK):
    original = await rig.service.resume(
        ResumeCommand(project, CODEX, conversation(), "original", permissions=preset)
    )
    await rig.folders.bind(original.record.session_id, rig.outside)
    await rig.store.record_event(
        original.record.session_id, LifecycleEvent.RECONCILED_TERMINAL_MISSING
    )
    rig.launched_folders.clear()
    return original.record


class Threads:
    def __init__(self, folder):
        self.folder = folder

    async def list_threads(self, *, cwd, cursor, limit):
        rows = [{"id": "source-123", "updatedAt": 1793145600}] if cwd == self.folder else []
        return {"data": rows, "nextCursor": None}


async def catalogue(rig, client=None):
    return CodexSessionCatalogue(
        {PROJECT: rig.project},
        client or Threads(rig.outside),
        worktree_folders=rig.authority.worktree_folders,
    )


async def test_ended_outside_binding_is_discovered_and_resumed_with_the_current_default(rig):
    await ended_binding(rig)
    await rig.settings.set(PermissionPreset.FULL_ACCESS)
    catalog = await catalogue(rig)
    page = await catalog.list_conversations(
        profile_id=CODEX, project_id=PROJECT, page=1, page_size=10
    )
    assert len(page.conversations) == 1
    resolved = await catalog.resolve_conversation(page.conversations[0].reference)
    assert resolved.folder == rig.outside
    resumed = await rig.service.resume(ResumeCommand(PROJECT, CODEX, resolved, "manual"))
    assert resumed.record.project_id == PROJECT
    assert rig.launched_folders == [rig.outside]

    # A resume with no pick takes the current default, not the ended session's ASK (DEC-139).
    assert await rig.bindings.for_session(resumed.record.session_id) == PermissionPreset.FULL_ACCESS
    replay = await rig.service.resume(ResumeCommand(PROJECT, CODEX, resolved, "replay"))
    assert replay.record.session_id == resumed.record.session_id
    assert rig.launched_folders == [rig.outside]


@pytest.mark.parametrize("kind", ["explicit", "reuse"])
@pytest.mark.parametrize("change", ["alias", "retarget"])
async def test_launch_and_rollover_reuse_refuse_noncanonical_worktree_bindings(rig, kind, change):
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.ports.worktree_store import Worktree

    owner = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "owner"))
    recorded = rig.outside
    if change == "alias":
        recorded = rig.outside.with_name("worktree-link")
        recorded.symlink_to(rig.outside, target_is_directory=True)
    await rig.worktrees.record(
        Worktree(recorded, PROJECT, "work", "main", "base", {}, NOW, None),
        bound_to=owner.record.session_id,
    )
    if change == "retarget":
        moved = rig.outside.with_name("moved-worktree")
        rig.outside.rename(moved)
        recorded.symlink_to(moved, target_is_directory=True)
    before = list(rig.terminal.argv)
    command = LaunchCommand(
        PROJECT,
        CODEX,
        "unavailable-worktree",
        folder=recorded if kind == "explicit" else None,
        reuse_folder_of=owner.record.session_id if kind == "reuse" else None,
    )
    outcome = await rig.service.launch(command)
    assert outcome.worktree_removed
    assert outcome.record.state is SessionState.FAILED
    assert rig.terminal.argv == before
    assert await rig.worktrees.folder_for(outcome.record.session_id) is None


@pytest.mark.parametrize("change", ["deleted", "moved", "symlink", "not-git"])
async def test_stale_selection_refuses_changed_folder_without_launching_in_project(rig, change):
    await ended_binding(rig)
    selected = replace(conversation(), folder=rig.outside)
    if change == "not-git":
        (rig.outside / ".git").rename(rig.outside / "old-git")
    else:
        moved = rig.outside.with_name("moved")
        rig.outside.rename(moved)
        if change == "symlink":
            rig.outside.symlink_to(moved, target_is_directory=True)
    outcome = await rig.service.resume(ResumeCommand(PROJECT, CODEX, selected, "stale"))
    assert outcome.record.state == SessionState.FAILED
    assert not rig.launched_folders
    assert await rig.authority.worktree_folders(PROJECT) == ()


async def test_persisted_folder_cannot_be_resumed_as_another_project(rig):
    await ended_binding(rig)
    selected = replace(
        conversation(),
        summary=replace(conversation().summary, project_id=OTHER),
        folder=rig.outside,
    )
    outcome = await rig.service.resume(ResumeCommand(OTHER, CODEX, selected, "wrong-project"))
    assert outcome.record.state == SessionState.FAILED
    assert not rig.launched_folders


async def test_duplicate_bindings_and_provider_rows_offer_one_conversation(rig):
    record = await ended_binding(rig)
    duplicate = replace(record, session_id=SessionId.new())
    await rig.store.save(duplicate)
    await rig.folders.bind(duplicate.session_id, rig.outside)
    assert await rig.authority.worktree_folders(PROJECT) == (rig.outside,)

    class DuplicateThreads(Threads):
        async def list_threads(self, **kwargs):
            data = await super().list_threads(**kwargs)
            data["data"] *= 2
            return data

    catalog = await catalogue(rig, DuplicateThreads(rig.outside))
    page = await catalog.list_conversations(
        profile_id=CODEX, project_id=PROJECT, page=1, page_size=10
    )
    assert len(page.conversations) == 1


@pytest.mark.parametrize("preset", list(PermissionPreset))
async def test_restart_reopens_exact_bound_folder_once_with_recorded_preset(rig, preset):
    record = await ended_binding(rig, preset=preset)
    snapshot = RestartSnapshot(
        (SessionAtRestart(replace(record, state=SessionState.RUNNING), False),),
        None,
        True,
        frozenset(),
        {str(record.session_id): "source-123"},
        (),
        frozenset({CODEX}),
    )
    await rig.settings.set(
        PermissionPreset.FULL_ACCESS
        if preset != PermissionPreset.FULL_ACCESS
        else PermissionPreset.ASK
    )
    outcomes = SQLiteInterruptedResumes(rig.connection)
    runner = InterruptedResumePass(
        outcomes,
        resume=rig.service.resume,
        folder_of=rig.worktrees.folder_for,
        bound_folder_of=rig.folders.folder_for,
        key_claimed=rig.store.idempotency_key_claimed,
        send=rig.terminal.send_prompt,
        now=lambda: NOW,
    )
    (report,) = await runner.run(snapshot)
    assert report.outcome.startswith("resumed:")
    assert report.new_session_id is not None
    assert rig.launched_folders == [rig.outside]
    assert await rig.bindings.for_session(report.new_session_id) == preset
    assert await runner.run(snapshot) == ()
    assert rig.launched_folders == [rig.outside]


async def test_reopened_database_retains_legacy_session_project_association(rig, tmp_path):
    record = await ended_binding(rig)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        bindings = SQLiteFolderBindings(connection, accept=acceptable_root)
        authority = SessionFolders(
            {PROJECT: rig.project, OTHER: rig.outside}, SQLiteWorktreeStore(connection), bindings
        )
        assert await authority.worktree_folders(PROJECT) == (rig.outside,)
        assert await authority.worktree_folders(OTHER) == ()
        assert await bindings.folder_for(record.session_id) == rig.outside
    finally:
        connection.close()


@pytest.mark.parametrize("surface", ["telegram", "tui"])
async def test_both_resume_surfaces_offer_the_real_folder_catalogue(rig, surface):
    from backends import backend_for

    from remote_agents.application.conversations import ConversationService
    from remote_agents.application.project_catalog import CatalogProject

    await ended_binding(rig)
    catalog = await catalogue(rig)
    conversations = ConversationService(catalog)
    project = CatalogProject(str(PROJECT), "fixture", "infra", "Registered")
    backend = backend_for(
        sessions=rig.service,
        projects=object(),
        refresh_catalogue=lambda: (project,),
        conversations=conversations,
        catalogue=(project,),
    )
    if surface == "telegram":
        from remote_agents.adapters.telegram.service import build_private_bot

        boundary = build_private_bot(7, 11, backend=backend)
        reply = await boundary.launch_resume._resume_catalogue_reply(f"{PROJECT}|codex|1")
        boundary.callbacks.bind_pending(11, 100)
        offered = set()
        for row in reply.keyboard:
            for button in row:
                state = boundary.callbacks.resolve(
                    button.callback_data, owner_id=7, chat_id=11, message_id=100
                )
                if state is not None and state.action == "resume.confirm":
                    offered.add(state.entity_id)
    else:
        from textual.widgets import OptionList

        from remote_agents.adapters.tui.app import RemoteAgentsTui
        from remote_agents.adapters.tui.context import TuiContext
        from remote_agents.application.profiles import ProfileAvailability

        app = RemoteAgentsTui(
            TuiContext(
                backend=backend,
                profiles=(ProfileAvailability("codex", True),),
                attach_argv=lambda session: ("tmux", "attach-session", "-t", f"={session}"),
            )
        )
        async with app.run_test() as pilot:
            await app.action_resume()
            await pilot.pause()
            await app.screen.choose(str(PROJECT))
            await pilot.pause()
            await app.screen.choose("codex")
            await pilot.pause()
            offered = {
                option.id
                for option in app.screen.query_one("#choices", OptionList).options
                if option.id and option.id.startswith("c-")
            }
    assert len(offered) == 1
    from remote_agents.domain.conversations import ConversationReference

    resolved = await conversations.resolve_for_resume(ConversationReference(next(iter(offered))))
    assert resolved.folder == rig.outside


async def test_restart_with_a_deleted_folder_records_named_refusal_and_no_pane(rig):
    record = await ended_binding(rig)
    rig.outside.rename(rig.outside.with_name("moved"))
    runner = InterruptedResumePass(
        SQLiteInterruptedResumes(rig.connection),
        resume=rig.service.resume,
        folder_of=rig.worktrees.folder_for,
        bound_folder_of=rig.folders.folder_for,
        key_claimed=rig.store.idempotency_key_claimed,
        send=rig.terminal.send_prompt,
        now=lambda: NOW,
    )
    snapshot = RestartSnapshot(
        (SessionAtRestart(replace(record, state=SessionState.RUNNING), False),),
        None,
        True,
        frozenset(),
        {str(record.session_id): "source-123"},
        (),
        frozenset({CODEX}),
    )
    (report,) = await runner.run(snapshot)
    assert report.outcome == "skipped:folder_unavailable"
    assert not rig.launched_folders
    assert await runner.run(snapshot) == ()


async def test_regular_catalogue_selection_refuses_a_moved_project_root(rig):
    catalog = await catalogue(rig, Threads(rig.project))
    page = await catalog.list_conversations(
        profile_id=CODEX, project_id=PROJECT, page=1, page_size=10
    )
    selected = await catalog.resolve_conversation(page.conversations[0].reference)
    assert selected.project_root == rig.project
    rig.authority._project_paths[PROJECT] = checkout(rig.project.with_name("new-project"))
    outcome = await rig.service.resume(ResumeCommand(PROJECT, CODEX, selected, "moved-project"))
    assert outcome.record.state == SessionState.FAILED
    assert outcome.folder_unavailable
    assert not rig.launched_folders


@pytest.mark.parametrize("mode", ["manual", "restart"])
@pytest.mark.parametrize("change", ["deleted", "moved", "symlink", "not-git"])
async def test_worktree_replacement_is_refused_before_manual_or_restart_launch(rig, mode, change):
    from remote_agents.ports.worktree_store import Worktree

    record = await ended_binding(rig)
    await rig.worktrees.record(
        Worktree(rig.outside, PROJECT, "feature", "main", "a" * 40, {}, NOW, None),
        bound_to=record.session_id,
    )
    if change == "not-git":
        (rig.outside / ".git").rename(rig.outside / "old-git")
    else:
        moved = rig.outside.with_name("moved")
        rig.outside.rename(moved)
        if change == "symlink":
            rig.outside.symlink_to(moved, target_is_directory=True)
    if mode == "manual":
        result = await rig.service.resume(
            ResumeCommand(PROJECT, CODEX, replace(conversation(), folder=rig.outside), "worktree")
        )
        assert result.record.state == SessionState.FAILED
        assert result.worktree_removed
    else:
        runner = InterruptedResumePass(
            SQLiteInterruptedResumes(rig.connection),
            resume=rig.service.resume,
            folder_of=rig.worktrees.folder_for,
            bound_folder_of=rig.folders.folder_for,
            key_claimed=rig.store.idempotency_key_claimed,
            send=rig.terminal.send_prompt,
            now=lambda: NOW,
        )
        snapshot = RestartSnapshot(
            (SessionAtRestart(replace(record, state=SessionState.RUNNING), False),),
            None,
            True,
            frozenset(),
            {str(record.session_id): "source-123"},
            (),
            frozenset({CODEX}),
        )
        (report,) = await runner.run(snapshot)
        assert report.outcome == "skipped:worktree_removed"
    assert not rig.launched_folders
    assert await rig.authority.folder_for(record.session_id, PROJECT) is None
    assert await rig.authority.worktree_folders(PROJECT) == ()


@pytest.mark.parametrize("mode", ["outside", "regular"])
@pytest.mark.parametrize("change", ["removed", "moved", "retargeted"])
async def test_restart_refuses_changed_registered_project_even_with_surviving_folder(
    rig, mode, change
):
    record = await ended_binding(rig)
    if mode == "regular":
        rig.connection.execute(
            "DELETE FROM session_folders WHERE session_id = ?", (str(record.session_id),)
        )
        rig.connection.commit()
    if change == "removed":
        del rig.authority._project_paths[PROJECT]
    elif change == "moved":
        rig.project.rename(rig.project.with_name("moved-project"))
    else:
        rig.authority._project_paths[PROJECT] = checkout(rig.project.with_name("replacement"))
    runner = InterruptedResumePass(
        SQLiteInterruptedResumes(rig.connection),
        resume=rig.service.resume,
        folder_of=rig.worktrees.folder_for,
        bound_folder_of=rig.folders.folder_for,
        key_claimed=rig.store.idempotency_key_claimed,
        send=rig.terminal.send_prompt,
        now=lambda: NOW,
    )
    snapshot = RestartSnapshot(
        (SessionAtRestart(replace(record, state=SessionState.RUNNING), False),),
        None,
        True,
        frozenset(),
        {str(record.session_id): "source-123"},
        (),
        frozenset({CODEX}),
    )
    (report,) = await runner.run(snapshot)
    assert report.outcome == "skipped:folder_unavailable"
    assert not rig.launched_folders


async def test_a_folder_with_multiple_recorded_project_owners_is_not_offered_or_resumed(rig):
    record = await ended_binding(rig)
    duplicate = replace(
        record, session_id=SessionId.new(), project_id=OTHER, state=SessionState.ENDED
    )
    await rig.store.save(duplicate)
    await rig.folders.bind(duplicate.session_id, rig.outside)
    assert await rig.authority.worktree_folders(PROJECT) == ()
    assert await rig.authority.worktree_folders(OTHER) == ()
    result = await rig.service.resume(
        ResumeCommand(PROJECT, CODEX, replace(conversation(), folder=rig.outside), "ambiguous")
    )
    assert result.folder_unavailable
    assert not rig.launched_folders


async def test_legacy_restart_without_registered_root_provenance_holds(rig):
    record = await ended_binding(rig)
    rig.connection.execute(
        "DELETE FROM session_project_roots WHERE session_id = ?", (str(record.session_id),)
    )
    rig.connection.commit()
    runner = InterruptedResumePass(
        SQLiteInterruptedResumes(rig.connection),
        resume=rig.service.resume,
        folder_of=rig.worktrees.folder_for,
        bound_folder_of=rig.folders.folder_for,
        key_claimed=rig.store.idempotency_key_claimed,
        send=rig.terminal.send_prompt,
        now=lambda: NOW,
    )
    snapshot = RestartSnapshot(
        (SessionAtRestart(replace(record, state=SessionState.RUNNING), False),),
        None,
        True,
        frozenset(),
        {str(record.session_id): "source-123"},
        (),
        frozenset({CODEX}),
    )
    (report,) = await runner.run(snapshot)
    assert report.outcome == "skipped:folder_unavailable"
    assert not rig.launched_folders
    assert await rig.folders.folder_for(record.session_id) == rig.outside


async def test_registered_root_snapshot_is_atomic_and_immutable(rig):
    import sqlite3

    record = await ended_binding(rig)
    assert await rig.store.project_root_for(record.session_id) == rig.project
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        rig.connection.execute(
            "UPDATE session_project_roots SET project_root = ? WHERE session_id = ?",
            (str(rig.outside), str(record.session_id)),
        )
    rig.connection.rollback()
    rig.connection.execute(
        "CREATE TRIGGER refuse_root BEFORE INSERT ON session_project_roots "
        "BEGIN SELECT RAISE(ABORT, 'fixture root refused'); END"
    )
    count = rig.connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="fixture root refused"):
        await rig.service.resume(
            ResumeCommand(PROJECT, CODEX, conversation("new-source"), "atomic")
        )
    assert rig.connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == count
    assert not rig.launched_folders


async def test_upgrade_adds_no_fabricated_root_provenance(tmp_path):
    from remote_agents.adapters.sqlite.migrations import MIGRATIONS, current_version
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore

    path = tmp_path / "legacy.sqlite3"
    old = open_database(path, migrations=tuple(m for m in MIGRATIONS if m[0] <= 24))
    from remote_agents.domain.models import SessionDisplayIdentity, SessionRecord

    record = SessionRecord(
        SessionId.new(),
        PROJECT,
        CODEX,
        SessionDisplayIdentity(str(PROJECT), str(CODEX), "regular", 1),
        SessionState.ENDED,
        NOW,
    )
    # As that build saved it: the session and its preset snapshot. Today's save also writes
    # the permission state row, a table this schema does not have yet.
    await SQLiteSessionStore(old).save(record)
    old.execute(
        "INSERT INTO session_permissions(session_id, preset) VALUES (?, ?)",
        (str(record.session_id), PermissionPreset.ASK.value),
    )
    old.commit()
    old.close()
    upgraded = open_database(path)
    try:
        store = SQLiteSessionStore(upgraded)
        assert current_version(upgraded) == MIGRATIONS[-1][0]
        assert await store.get(record.session_id) == record
        assert await store.project_root_for(record.session_id) is None
    finally:
        upgraded.close()


@pytest.mark.parametrize("evidence", ["native_capture", "not_live", "unreadable"])
async def test_existing_resume_with_unavailable_pane_holds_and_preserves_identity(rig, evidence):
    import json

    from remote_agents.ports.terminal import TerminalObservation

    original = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "first"))
    saved = await rig.store.get(original.record.session_id)
    before = tuple(rig.terminal.presets)
    capture = json.loads(
        (Path(__file__).parents[1] / "fixtures/resume/native-stale-pane.json").read_text()
    )
    assert capture["record_state"] == saved.state.value

    async def unavailable(session):
        if evidence == "unreadable":
            raise RuntimeError("fixture inventory could not be read")
        if evidence == "not_live":
            return TerminalObservation(session, live=False, preserved=False)
        assert capture["terminal_observation"] is None
        return None

    rig.terminal.inspect = unavailable
    outcome = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "retry"))
    assert getattr(outcome, "pane_unavailable", False)
    assert not outcome.created
    assert outcome.record == saved
    assert await rig.store.get(saved.session_id) == saved
    assert tuple(rig.terminal.presets) == before
    assert len(await rig.store.list()) == 1


@pytest.mark.parametrize("live,preserved", [(True, False), (False, True)])
async def test_existing_verified_pane_remains_attachable_without_second_launch(
    rig, live, preserved
):
    from remote_agents.ports.terminal import TerminalObservation

    original = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "first"))

    async def available(session):
        return TerminalObservation(
            session, live=live, preserved=preserved, project_id=PROJECT, profile_id=CODEX
        )

    rig.terminal.inspect = available
    outcome = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "retry"))
    assert not getattr(outcome, "pane_unavailable", False)
    assert not outcome.created
    assert outcome.record.session_id == original.record.session_id
    assert len(rig.terminal.presets) == 1


@pytest.mark.parametrize("live,preserved", [(True, False), (False, True)])
@pytest.mark.parametrize("ownership", ["wrong_project", "wrong_profile", "missing"])
async def test_existing_resume_holds_mismatched_or_missing_pane_ownership(
    rig, live, preserved, ownership
):
    from remote_agents.ports.terminal import TerminalObservation

    first = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "first"))
    before = await rig.store.get(first.record.session_id)

    async def observed(session):
        return TerminalObservation(
            session,
            live=live,
            preserved=preserved,
            project_id=OTHER
            if ownership == "wrong_project"
            else (None if ownership == "missing" else PROJECT),
            profile_id=CODEX
            if ownership == "wrong_project"
            else (None if ownership == "missing" else type(CODEX)("claude")),
        )

    rig.terminal.inspect = observed
    result = await rig.service.resume(ResumeCommand(PROJECT, CODEX, conversation(), "retry"))
    assert result.pane_unavailable
    assert not result.created
    assert result.record == before
    assert await rig.store.get(before.session_id) == before
    assert len(rig.terminal.presets) == 1


@pytest.mark.parametrize("outside", [True, False])
async def test_fresh_launch_keeps_folder_preset_and_durable_identity(rig, outside):
    folder = rig.outside if outside else rig.project
    source = (
        await rig.service.launch(
            LaunchCommand(
                PROJECT,
                CODEX,
                "plan",
                permissions=PermissionPreset.ASK,
                folder=folder if outside else None,
            )
        )
    ).record
    assert await rig.service.fresh_folder(source) == folder
    one, two = await asyncio.gather(
        rig.service.fresh_successor(source.session_id, folder),
        rig.service.fresh_successor(source.session_id, folder),
    )
    assert one.session_id == two.session_id != source.session_id
    assert one.project_id == source.project_id and one.profile_id == source.profile_id
    assert await rig.service.fresh_folder(one) == folder
    assert await rig.bindings.for_session(one.session_id) == PermissionPreset.ASK
    assert (await rig.store.get(source.session_id)).state is SessionState.RUNNING
    assert len(rig.terminal.argv) == 2
    assert len(await rig.store.list()) == 2


@pytest.mark.parametrize("outside", [True, False])
async def test_fresh_for_a_cursor_agent_session_keeps_its_folder_and_profile(rig, outside):
    """WF-CONT-008 for the profile the Grok channel switch moves (grok-build-migration 4.2):
    no permission presets, the same folder, the same `cursor-agent` profile, one launch."""
    from remote_agents.domain.models import ProfileId

    cursor = ProfileId("cursor-agent")
    folder = rig.outside if outside else rig.project
    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, cursor, "plan", folder=folder if outside else None)
        )
    ).record
    assert await rig.service.fresh_folder(source) == folder

    successor = await rig.service.fresh_successor(source.session_id, folder)

    assert successor.session_id != source.session_id
    assert (successor.project_id, successor.profile_id) == (source.project_id, cursor)
    assert await rig.service.fresh_folder(successor) == folder
    assert (await rig.store.get(source.session_id)).state is SessionState.RUNNING
    assert len(rig.terminal.argv) == 2


async def test_fresh_after_an_ended_replacement_with_another_origin_opens_a_new_one(
    rig, monkeypatch
):
    """A spent replacement is skipped whatever origin it recorded. Its saved origin used to be
    compared first, so changing the source's permissions after the first replacement ended made
    Fresh refuse that source for good (release review, 2026-12-05)."""
    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK)
        )
    ).record
    first = await rig.service.fresh_successor(source.session_id, rig.project)
    await rig.store.record_event(first.session_id, LifecycleEvent.RECONCILED_TERMINAL_MISSING)
    assert (await rig.store.get(first.session_id)).state is SessionState.ENDED
    # The owner changes the source's permissions after the first replacement ended.
    resolve = rig.service._resolve_permissions  # noqa: SLF001

    async def full_access(profile_id, requested, inherit_of):
        if inherit_of == source.session_id:
            return PermissionPreset.FULL_ACCESS
        return await resolve(profile_id, requested, inherit_of)

    monkeypatch.setattr(rig.service, "_resolve_permissions", full_access)

    second = await rig.service.fresh_successor(source.session_id, rig.project)

    assert second.session_id not in {source.session_id, first.session_id}
    assert (await rig.service.fresh_origin(second.session_id)).permissions is (
        PermissionPreset.FULL_ACCESS
    )


async def test_an_unknown_stored_preset_reads_as_no_origin_and_fresh_fails_closed(rig):
    """A preset this build does not know used to raise out of `fresh_origin`, which every
    session's detail calls, so one bad row broke them all (release review, 2026-12-05)."""
    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK)
        )
    ).record
    first = await rig.service.fresh_successor(source.session_id, rig.project)
    with rig.connection:
        rig.connection.execute(
            "UPDATE fresh_replacements SET permissions = 'from_a_newer_release' "
            "WHERE successor = ?",
            (str(first.session_id),),
        )

    assert await rig.service.fresh_origin(first.session_id) is None
    with pytest.raises(ValueError, match="different confirmed source"):
        await rig.service.fresh_successor(source.session_id, rig.project)
    assert len(await rig.store.list()) == 2


async def test_fresh_refuses_changed_folder_before_launch(rig):
    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK)
        )
    ).record
    with pytest.raises(ValueError, match="working folder"):
        await rig.service.fresh_successor(source.session_id, rig.outside)
    assert len(await rig.store.list()) == 1


@pytest.mark.parametrize("replacement_disappears", [True, False])
async def test_fresh_closes_only_after_live_replacement_and_keeps_shared_folder(
    rig, replacement_disappears
):
    source = (
        await rig.service.launch(
            LaunchCommand(
                PROJECT, CODEX, "planning", permissions=PermissionPreset.ASK, folder=rig.outside
            )
        )
    ).record
    replacement = await rig.service.fresh_successor(source.session_id, rig.outside)
    if replacement_disappears:
        await rig.terminal.force_stop(replacement.session_id)
        with pytest.raises(ValueError, match="replacement pane"):
            await rig.service.close_fresh_predecessor(source, replacement, rig.outside)
        assert (await rig.store.get(source.session_id)).state is SessionState.RUNNING
    else:
        await rig.service.close_fresh_predecessor(source, replacement, rig.outside)
        assert (await rig.store.get(source.session_id)).state is SessionState.ENDED
        assert await rig.service.fresh_folder(replacement) == rig.outside
    assert not rig.terminal.prompts


async def test_fresh_cleanup_failure_identifies_preserved_source_and_allows_cleanup(
    rig, monkeypatch
):
    from unittest.mock import AsyncMock

    from remote_agents.application.commands import CleanupCommand
    from remote_agents.application.services import FreshCleanupRequired

    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK)
        )
    ).record
    successor = await rig.service.fresh_successor(source.session_id, rig.project)
    with monkeypatch.context() as patch:
        patch.setattr(rig.terminal, "cleanup", AsyncMock(side_effect=OSError("pane busy")))
        with pytest.raises(FreshCleanupRequired, match="cleanup"):
            await rig.service.close_fresh_predecessor(source, successor, rig.project)
    assert (await rig.store.get(source.session_id)).state is SessionState.PRESERVED
    await rig.service.cleanup(CleanupCommand(source.session_id))
    assert (await rig.store.get(source.session_id)).state is SessionState.ENDED
    assert (await rig.store.get(successor.session_id)).state is SessionState.RUNNING
    assert len(rig.terminal.argv) == 2


async def test_fresh_rechecks_idle_and_refuses_an_unrelated_same_project_session(rig, monkeypatch):
    from unittest.mock import AsyncMock

    source, neighbor = [
        (await rig.service.launch(LaunchCommand(PROJECT, CODEX, key))).record
        for key in ("source", "neighbor")
    ]
    idle = AsyncMock(return_value=False)
    monkeypatch.setattr(rig.terminal, "pane_idle", idle, raising=False)
    with pytest.raises(ValueError, match="idle"):
        await rig.service.fresh_successor(source.session_id, rig.project)
    assert len(await rig.store.list()) == 2
    idle.return_value = True
    successor = await rig.service.fresh_successor(source.session_id, rig.project)
    with pytest.raises(ValueError, match="identity"):
        await rig.service.close_fresh_predecessor(source, neighbor, rig.project)
    idle.side_effect = lambda sid: sid != successor.session_id
    with pytest.raises(ValueError, match="replacement"):
        await rig.service.close_fresh_predecessor(source, successor, rig.project)
    assert all(row.state is SessionState.RUNNING for row in await rig.store.list())


async def _fresh_source(rig, saved):
    """A running source whose saved folder is a recorded worktree or a folder outside the
    project, with that folder."""
    from remote_agents.ports.worktree_store import Worktree

    if saved == "outside":
        command = LaunchCommand(
            PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK, folder=rig.outside
        )
        return (await rig.service.launch(command)).record, rig.outside
    source = (
        await rig.service.launch(
            LaunchCommand(PROJECT, CODEX, "plan", permissions=PermissionPreset.ASK)
        )
    ).record
    worktree = checkout(rig.project.with_name("worktree"))
    await rig.worktrees.record(
        Worktree(worktree, PROJECT, "work", "main", "base", {}, NOW, None),
        bound_to=source.session_id,
    )
    return source, worktree


async def _gone(rig, saved, folder):
    """Take the saved folder away: deleted from disk, or (a worktree) also marked removed."""
    import shutil

    shutil.rmtree(folder)
    if saved == "worktree-marked":
        await rig.worktrees.mark_removed(folder, at=NOW)


@pytest.mark.parametrize("saved", ["worktree", "worktree-marked", "outside"])
async def test_fresh_falls_back_to_the_project_when_the_saved_folder_is_gone(rig, saved):
    """A removed worktree or deleted outside folder no longer blocks Fresh for good: a fresh
    conversation carries nothing of the old one, so the verified project folder is offered."""
    source, folder = await _fresh_source(rig, "outside" if saved == "outside" else "worktree")
    assert await rig.service.fresh_folder(source) == folder
    assert await rig.service.gone_folder(source) is None
    assert await rig.service.fresh_target(source) == FreshTarget(folder)
    await _gone(rig, saved, folder)

    assert await rig.service.gone_folder(source) == folder
    assert await rig.service.fresh_folder(source) == rig.project
    # One reading answers both: where Fresh opens, and the folder that is gone (BL-166).
    assert await rig.service.fresh_target(source) == FreshTarget(rig.project, folder)
    successor = await rig.service.fresh_successor(source.session_id, rig.project)
    assert successor.session_id != source.session_id
    assert successor.state is SessionState.RUNNING
    assert await rig.service.fresh_folder(successor) == rig.project
    assert await rig.service.gone_folder(successor) is None
    assert await rig.bindings.for_session(successor.session_id) == PermissionPreset.ASK
    assert len(rig.terminal.argv) == 2


@pytest.mark.parametrize(
    "change",
    [
        "symlink",
        "worktree-symlink",
        "unreadable",
        "other-project",
        "moved-root",
        "removed-root",
    ],
)
async def test_fresh_still_refuses_a_folder_it_cannot_verify(rig, change, monkeypatch):
    """The fallback is for a folder that is gone, nothing else: a saved folder swapped for a
    link, one that cannot be read, one another project also uses, or a project root that
    changed still refuse."""
    source, folder = await _fresh_source(
        rig, "worktree" if change == "worktree-symlink" else "outside"
    )
    if change in ("symlink", "worktree-symlink"):
        moved = folder.rename(folder.with_name("moved-saved"))
        folder.symlink_to(moved, target_is_directory=True)
    elif change == "unreadable":
        import os

        real = os.lstat

        def lstat(path, *args, **kwargs):
            if Path(path) == folder:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr("remote_agents.application.services.os.lstat", lstat)
    elif change == "other-project":
        other = replace(source, session_id=SessionId.new(), project_id=OTHER)
        await rig.store.save(other)
        await rig.folders.bind(other.session_id, folder)
    else:
        await _gone(rig, "outside", folder)
        if change == "moved-root":
            rig.authority._project_paths[PROJECT] = checkout(rig.project.with_name("replacement"))
        else:
            del rig.authority._project_paths[PROJECT]
    with pytest.raises((KeyError, ValueError, OSError)):
        await rig.service.fresh_folder(source)
    with pytest.raises((KeyError, ValueError, OSError)):
        await rig.service.fresh_successor(source.session_id, rig.project)
    assert len(rig.terminal.argv) == 1


async def test_R1_a_resume_refused_before_any_pane_leaves_no_binding(rig):
    """A resume the terminal refuses before any pane lets go of its folder as a refused
    launch does: its row would count its project among the folder's owners."""
    from remote_agents.ports.terminal import FOLDER_UNAVAILABLE, TerminalObservation

    await ended_binding(rig)

    async def refuse(session_id, project_id, profile_id, source_id, **kwargs):
        return TerminalObservation(
            session_id, live=False, preserved=False, detail=FOLDER_UNAVAILABLE
        )

    rig.terminal.resume = refuse
    result = await rig.service.resume(
        ResumeCommand(PROJECT, CODEX, replace(conversation(), folder=rig.outside), "refused")
    )
    assert result.folder_unavailable
    assert await rig.folders.folder_for(result.record.session_id) is None


async def test_R1_a_resume_in_the_project_root_binds_no_outside_folder(rig):
    """A legacy row bound a session to its own project's root; resuming a conversation
    there starts as a regular session rather than writing another such row."""
    original = await ended_binding(rig)
    await rig.folders.release(original.session_id)
    await rig.folders.bind(original.session_id, rig.project)
    result = await rig.service.resume(
        ResumeCommand(PROJECT, CODEX, replace(conversation(), folder=rig.project), "own")
    )
    assert result.record.state is SessionState.RUNNING
    assert rig.launched_folders == [rig.project]
    assert await rig.folders.folder_for(result.record.session_id) is None


async def test_R10_fresh_cancels_an_open_rollover_before_its_replacement_starts(rig):
    """An open "Rollover now" would start a successor of its own beside Fresh's replacement:
    Fresh ends it first, named as the owner's (R10)."""
    from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.domain.rollover import RolloverState

    rollovers = SQLiteRolloverStore(rig.connection)
    book = RolloverBook(rollovers, rollable=frozenset({CODEX}))
    rig.service._cancel_rollover = book.cancel_for_owner
    source = (await rig.service.launch(LaunchCommand(PROJECT, CODEX, "plan"))).record
    assert await book.request(source.session_id, project_id=PROJECT, profile_id=CODEX)
    at_launch = []
    original = rig.terminal.launch

    async def launch(*args, **kwargs):
        at_launch.append([row.state for row in rollovers._select("1 = 1", ())])
        return await original(*args, **kwargs)

    rig.terminal.launch = launch

    await rig.service.fresh_successor(source.session_id, rig.project)

    assert at_launch == [[RolloverState.CANCELLED]], "cancelled before the replacement started"
    (row,) = rollovers._select("1 = 1", ())
    details = [event.detail for event in await rollovers.events(row.id)]
    assert "owner pressed Fresh" in details, details


async def test_R10_a_second_fresh_that_finds_its_replacement_still_cancels(rig):
    """Fresh launched, its close failed, a `ready` then opened a rollover of the original, and
    Fresh is pressed again: it finds the same replacement, and still ends that rollover."""
    from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.domain.rollover import RolloverState

    rollovers = SQLiteRolloverStore(rig.connection)
    book = RolloverBook(rollovers, rollable=frozenset({CODEX}))
    rig.service._cancel_rollover = book.cancel_for_owner
    source = (await rig.service.launch(LaunchCommand(PROJECT, CODEX, "plan"))).record
    first = await rig.service.fresh_successor(source.session_id, rig.project)
    assert await book.request(source.session_id, project_id=PROJECT, profile_id=CODEX)

    again = await rig.service.fresh_successor(source.session_id, rig.project)

    assert again.session_id == first.session_id
    assert [row.state for row in rollovers._select("1 = 1", ())] == [RolloverState.CANCELLED]
