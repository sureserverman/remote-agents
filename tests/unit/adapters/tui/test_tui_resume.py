"""A project's earlier sessions resume from its screen on one press, and show no provider ID.

The agent is never asked for: each row belongs to one. Nor is a question asked first (DEC-169).
Which rows there are is `application/project_sessions.py`'s; how they are drawn and scrolled is
`test_project_sessions_screen.py`'s.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum

import pytest
from backends import SessionUseCaseDouble, backend_for
from textual.widgets import OptionList
from tui_feedback import announcements
from tui_feedback import status as _status
from tui_positions import position

from remote_agents.adapters.tui.app import AttachRequest, RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.commands import ResumeCommand
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import ResumeOutcome
from remote_agents.application.session_folders import (
    SERVER_HOLD_SENTENCES,
    WORKTREE_REMOVED_SENTENCE,
)
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProfileResumeCapability,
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
from remote_agents.ports.agent_server import ServerHold

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_SECRET_PATH = "/home/user/.claude/projects/opaque/abc123def456.jsonl"
_PROVIDER_ID = "abc123def456"


class _FutureConversationState(StrEnum):
    """A second conversation state, which the domain does not have yet.

    Borrowed from `tests/contract/test_resume_offer_parity.py`, which explains it at length:
    `ConversationState` is a `StrEnum` with one member, so there is no non-resumable value to
    hand a surface, and Python refuses to *extend* a populated enum — hence a sibling rather
    than a subclass. Being a `StrEnum` too, its member satisfies the same `str` contract
    `ConversationSummary.state` is carried as, while `is ConversationState.RESUMABLE` is false
    for it. That is what makes the refusal path reachable at all.
    """

    ARCHIVED = "archived"


def _summary(
    index: int,
    profile: str = "claude",
    state: ConversationState | _FutureConversationState = ConversationState.RESUMABLE,
) -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{'0' * 14}{index:02d}"),
        ProfileId(profile),
        ProjectId("opaque-existing"),
        state,
        datetime.now(UTC),
        description=f"conversation {index}",
    )


def _record() -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity("existing", "claude", "resumed", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


@dataclass(slots=True)
class _Conversations:
    pages: dict[int, tuple[ConversationSummary, ...]] = field(default_factory=dict)
    page_count: int = 1
    caps: tuple[ProfileResumeCapability, ...] = ()
    queries: list[object] = field(default_factory=list)

    async def catalogue(self, query) -> ConversationCataloguePage:
        self.queries.append(query)
        return ConversationCataloguePage(
            self.pages.get(query.page, ()), query.page, self.page_count
        )

    async def resolve_for_resume(self, reference: ConversationReference):
        for page in self.pages.values():
            for summary in page:
                if summary.reference == reference:
                    return ResolvedConversation(summary, ProviderConversationId(_PROVIDER_ID))
        return None

    async def capabilities(self) -> tuple[ProfileResumeCapability, ...]:
        return self.caps


@dataclass(slots=True)
class _Launcher(SessionUseCaseDouble):
    resumed: list[ResumeCommand] = field(default_factory=list)
    record: SessionRecord = field(default_factory=_record)

    async def refresh_readiness(self):
        return ()

    async def list_sessions(self):
        return ()

    async def copy_attach(self, _session_id):
        return None

    async def resume(self, command: ResumeCommand) -> ResumeOutcome:
        self.resumed.append(command)
        return ResumeOutcome(self.record, created=True)


class _Listing(_Launcher):
    """One whose own session is listed, until it is not."""

    listed = True
    unreadable = False

    async def list_sessions(self):
        if self.unreadable:
            raise OSError("the store is locked")
        return (self.record,) if self.listed else ()

    async def copy_attach(self, _session_id):
        return "tmux attach-session"


def _context(conversations: _Conversations, launcher: _Launcher) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=launcher,  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            conversations=conversations,  # type: ignore[arg-type]
        ),
        profiles=(ProfileAvailability("claude", True), ProfileAvailability("codex", True)),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


def _capable(*profiles: str) -> tuple[ProfileResumeCapability, ...]:
    return tuple(ProfileResumeCapability(ProfileId(profile), True, True) for profile in profiles)


async def _to_the_project(app: RemoteAgentsTui, pilot) -> None:
    """On a project's screen, once its sessions and history are drawn."""
    await pilot.pause()
    await app.screen.choose("opaque-existing")
    await app.workers.wait_for_complete()
    await pilot.pause()
    assert position(app) == "PROJECT_SESSIONS"


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


def _keys(app: RemoteAgentsTui) -> list[str]:
    return [option.id for option in app.screen.query_one("#choices", OptionList).options]


async def test_no_provider_id_or_path_is_ever_rendered() -> None:
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    app = RemoteAgentsTui(_context(conversations, _Launcher()))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        rendered = " ".join(_rows(app)) + _status(app) + " ".join(str(k) for k in _keys(app))

    assert _PROVIDER_ID not in rendered
    assert ".jsonl" not in rendered
    assert "/home/" not in rendered
    for fragment in _SECRET_PATH.split("/"):
        if len(fragment) > 6:
            assert fragment not in rendered


@pytest.mark.parametrize("agent", ["claude", "codex"])
async def test_a_history_row_resumes_at_once_with_its_own_agent(agent: str) -> None:
    """One press, and neither the agent nor a confirmation is asked for (DEC-033, DEC-169).

    Resuming is not destructive: it starts a session, and that session can be stopped."""
    rows = (_summary(1, "claude"), _summary(2, "codex"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(_Conversations({1: rows}), launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        chosen = next(row for row in rows if row.profile_id == ProfileId(agent))
        await app.screen.choose(str(chosen.reference))
        await pilot.pause()

    (command,) = launcher.resumed
    assert command.profile_id == ProfileId(agent)
    assert command.project_id == ProjectId("opaque-existing")
    assert command.conversation.summary == chosen
    assert command.permissions is None, "the default from Settings; this list picks none"
    assert command.idempotency_key.startswith("tui-")


async def test_a_running_row_opens_that_session() -> None:
    launcher = _Listing()
    app = RemoteAgentsTui(_context(_Conversations({1: (_summary(1),)}), launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(f"session:{launcher.record.session_id}")
        await pilot.pause()

    assert isinstance(app.return_value, AttachRequest)
    assert app.return_value.session_id == str(launcher.record.session_id)
    assert launcher.resumed == []


async def test_a_running_row_whose_session_is_gone_opens_nothing_and_says_so() -> None:
    launcher = _Listing()
    app = RemoteAgentsTui(_context(_Conversations({1: (_summary(1),)}), launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        launcher.listed = False
        await app.screen.choose(f"session:{launcher.record.session_id}")
        await app.workers.wait_for_complete()
        await pilot.pause()
        said = " ".join(announcements(app))
        keys = _keys(app)

    assert app.return_value is None
    assert "no longer available" in said
    assert not any(key.startswith("session:") for key in keys), "and its row is gone"


async def test_a_conversation_that_started_running_meanwhile_opens_that_session() -> None:
    """The service answers with the session that holds it and starts nothing."""

    class Bound(_Launcher):
        async def resume(self, command):
            self.resumed.append(command)
            return ResumeOutcome(self.record, created=False)

    launcher = Bound()
    app = RemoteAgentsTui(_context(_Conversations({1: (_summary(1),)}), launcher))
    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()

    assert isinstance(app.return_value, AttachRequest)
    assert app.return_value.session_id == str(launcher.record.session_id)


async def test_a_failed_resume_keeps_the_rows_and_rests_the_cursor_off_them() -> None:
    """The other rows still work. The cursor leaves the row that failed, so a second enter does
    not resume it again (DEC-007), and the command to reach the pane stays to be copied."""

    class Failed(_Listing):
        async def resume(self, command):
            self.resumed.append(command)
            self.record = replace(_record(), state=SessionState.FAILED)
            return ResumeOutcome(self.record, created=True)

    launcher = Failed()
    app = RemoteAgentsTui(_context(_Conversations({1: (_summary(1), _summary(2))}), launcher))
    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        assert str(_summary(2).reference) in _keys(app)
        assert _keys(app)[choices.highlighted] == "launch"
        assert "Attach with" in _status(app)

        await app.screen._reread_sessions()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert f"session:{launcher.record.session_id}" in _keys(app), "the new session is listed"
        assert "Attach with" in _status(app), "a timed re-read took the command away"

        launcher.unreadable = True
        app.screen._start_reading()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "Attach with" in _status(app), "and so did one that failed"

        launcher.unreadable = False
        await app.screen.refresh_contents()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert "Attach with" not in _status(app)


async def test_a_conversation_that_resolves_but_cannot_be_resumed_starts_nothing() -> None:
    """The one substantive check the confirmation carried, kept at the act rather than lost.

    The removed screen re-asked `resume_available` before issuing, and its comment is precise
    about what that catches: a `resolve_for_resume` that disagrees with the `catalogue` listing,
    since the two are independent reads of the provider and only the first was ever filtered. It
    is equally precise about what it does *not* catch — staleness while the owner deliberates —
    because `resolved` is a frozen snapshot, so a pure function of it cannot see anything move.

    Removing the screen removes the deliberation window entirely, so the half that was never
    covered stops existing; the half that was covered has to survive, and this is it.
    """
    unresumable = _summary(1, state=_FutureConversationState.ARCHIVED)  # type: ignore[arg-type]
    conversations = _Conversations({1: (unresumable,)}, caps=_capable("claude"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(unresumable.reference))
        await pilot.pause()
        warned = " ".join(announcements(app, severity="warning"))
        step = position(app)

    assert launcher.resumed == [], "an unresumable conversation was started anyway"
    assert "no longer be resumed" in warned or "not valid" in warned, warned
    assert step == "PROJECT_SESSIONS", "a refusal must leave the owner on the list"


async def test_a_ready_resume_ends_in_the_same_attach_handoff_as_a_launch() -> None:
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()

    assert isinstance(app.return_value, AttachRequest)
    assert app.return_value.session_id == str(launcher.record.session_id)


async def test_a_reference_that_no_longer_resolves_does_not_resume() -> None:
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        conversations.pages = {}
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        reported = " ".join(announcements(app)).casefold()

    assert launcher.resumed == []
    assert "no longer" in reported or "not available" in reported


@pytest.mark.parametrize("forged", ["../../etc/passwd", _SECRET_PATH, "c-notreal", ""])
async def test_a_forged_reference_is_refused(forged: str) -> None:
    """Only a reference the server issued may be resumed; nothing is accepted as input."""
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(forged)
        await pilot.pause()

    assert launcher.resumed == []


async def test_the_navigation_guard_still_spans_the_conversation_resolve() -> None:
    """The read between a press and its resume is held (DEC-024).

    **The property survives the confirmation's removal; the way it was asserted does not.**
    This used to record the stack depth at each guard flip and require the release to happen
    *deeper* than the take — a precise way of saying "the confirmation was already pushed", so
    a `finally` narrowed back to the resolve alone failed deterministically rather than racily.
    With no screen pushed there is no depth change left to observe, and keeping that shape
    would have been a test passing on its own vacuity.

    What replaces it asks the property directly instead of inferring it from the stack: the
    fake records whether the guard was held *at the moment `resolve_for_resume` was called*.
    That is what DEC-024 actually says, it cannot be satisfied by accident, and it fails the
    moment the `async with` is narrowed to exclude the fetch.
    """
    held_during_resolve: list[bool] = []

    class _WatchingConversations(_Conversations):
        async def resolve_for_resume(self, reference: ConversationReference):
            held_during_resolve.append(app.busy)
            return await super().resolve_for_resume(reference)

    summary = _summary(1)
    conversations = _WatchingConversations({1: (summary,)}, caps=_capable("claude"))
    launcher = _Launcher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        assert position(app) == "PROJECT_SESSIONS", "the flow did not reach the page"

        await app.screen.choose(str(summary.reference))
        await pilot.pause()

    assert held_during_resolve == [True], (
        "resolve_for_resume ran outside the navigation guard, which is exactly the exception "
        "DEC-024 removed: a second entry point arriving mid-resolve would reset the chosen "
        "project and the selection would silently do nothing"
    )
    assert len(launcher.resumed) == 1, (
        "the resume was never issued, so the guard assertion above proves nothing about the "
        "path that matters"
    )


@dataclass(slots=True)
class _RemovedWorktreeLauncher(_Launcher):
    """A resume the terminal refused because the session's worktree is gone."""

    async def resume(self, command: ResumeCommand) -> ResumeOutcome:
        self.resumed.append(command)
        failed = replace(self.record, state=SessionState.FAILED)
        return ResumeOutcome(failed, created=True, worktree_removed=True)


async def test_a_resume_refused_for_a_removed_worktree_says_so() -> None:
    """No pane was made, so an attach command for one would send the owner nowhere."""
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = _RemovedWorktreeLauncher()
    app = RemoteAgentsTui(_context(conversations, launcher))

    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        said = " ".join(announcements(app))
        line = str(_status(app))

    assert len(launcher.resumed) == 1
    assert WORKTREE_REMOVED_SENTENCE in said, said
    assert "Attach with" not in line, line
    assert app.return_value is None


async def test_an_existing_resume_without_a_verified_pane_stays_on_a_named_hold():
    class HeldLauncher(_Launcher):
        async def resume(self, command):
            self.resumed.append(command)
            return ResumeOutcome(self.record, created=False, pane_unavailable=True)

    launcher = HeldLauncher()
    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    app = RemoteAgentsTui(_context(conversations, launcher))
    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        assert app.return_value is None
        assert "resume is on hold" in _status(app).casefold()
        assert "nothing new was started" in _status(app).casefold()
        assert position(app) == "PROJECT_SESSIONS"
    assert len(launcher.resumed) == 1


async def test_an_unavailable_resume_folder_is_named_and_offers_no_attach_command():
    from remote_agents.application.session_folders import FOLDER_UNAVAILABLE_SENTENCE

    class FolderRefused(_Launcher):
        async def resume(self, command):
            self.resumed.append(command)
            return ResumeOutcome(
                replace(self.record, state=SessionState.FAILED),
                created=True,
                folder_unavailable=True,
            )

    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = FolderRefused()
    app = RemoteAgentsTui(_context(conversations, launcher))
    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        said, line = " ".join(announcements(app)), str(_status(app))

    assert len(launcher.resumed) == 1
    assert FOLDER_UNAVAILABLE_SENTENCE in said
    assert "No pane was started." in said
    assert "Attach with" not in line
    assert app.return_value is None


@pytest.mark.parametrize("hold", list(ServerHold))
async def test_a_resume_held_for_its_server_is_named_and_offers_no_attach_command(hold):
    class Held(_Launcher):
        async def resume(self, command):
            self.resumed.append(command)
            failed = replace(self.record, state=SessionState.FAILED)
            return ResumeOutcome(failed, created=True, server_hold=hold)

    conversations = _Conversations({1: (_summary(1),)}, caps=_capable("claude"))
    launcher = Held()
    app = RemoteAgentsTui(_context(conversations, launcher))
    async with app.run_test() as pilot:
        await _to_the_project(app, pilot)
        await app.screen.choose(str(_summary(1).reference))
        await pilot.pause()
        said, line = " ".join(announcements(app)), str(_status(app))

    assert len(launcher.resumed) == 1
    assert SERVER_HOLD_SENTENCES[hold] in said
    assert "Attach with" not in line
    assert app.return_value is None
