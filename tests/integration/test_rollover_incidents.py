"""Each rollover failure keeps what caused it (R12, rollover-root-causes Sub-plan 2).

The live store held rows whose failure said only `failed`, or nothing: a refused successor
launch, a predecessor that was not idle, a branch mismatch. Each test here drives one of those
through the real session store and service and reads back what the owner would read."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.adapters.agents.registry import adopt_templates
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.fake import FakeTerminal
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.rollover import RolloverPass
from remote_agents.application.services import SessionService
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.handoff_envelopes import HandoffEnvelope, HandoffEvent
from remote_agents.ports.terminal import (
    FOLDER_UNAVAILABLE,
    PromptDelivery,
    PromptOutcome,
    TerminalObservation,
)

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
HANDOFF = "h-0123456789abcdef0123"
PROJECT = ProjectId("remote-agents")
CLAUDE = ProfileId("claude")
ROOT = Path("/work/remote-agents")


class RefusingTerminal(FakeTerminal):
    """Starts the predecessor, then refuses every later launch as the tmux runtime does when
    the successor's folder cannot be resolved: before any pane, `folder_unavailable`."""

    def __init__(self) -> None:
        super().__init__()
        self.refuse_with: str | None = None

    async def launch(self, session_id, project_id, profile_id, **kw) -> TerminalObservation:
        if self.refuse_with is not None:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=self.refuse_with
            )
        return await super().launch(session_id, project_id, profile_id, **kw)

    async def pane_idle(self, session) -> bool:
        return True


class Envelopes:
    def __init__(self) -> None:
        self.files: list[HandoffEnvelope] = []
        self.request: str | None = None

    def events(self, project_dir: Path) -> tuple[HandoffEnvelope, ...]:
        return tuple(self.files)

    def write_request(self, project_dir: Path, managed_session_id: str) -> bool:
        self.request = managed_session_id
        return True

    def requested(self, project_dir: Path) -> str | None:
        return self.request

    def discard(self, project_dir: Path, handoff_id: str) -> None:
        self.files = [e for e in self.files if e.handoff_id != handoff_id]

    def clear_request(self, project_dir: Path, managed_session_id: str) -> None:
        if self.request == managed_session_id:
            self.request = None


async def _pass_over_a_refused_launch(tmp_path: Path, refusal: str):
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    rollovers = SQLiteRolloverStore(connection)
    terminal = RefusingTerminal()
    service = SessionService(store, terminal)
    predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
    terminal.refuse_with = refusal
    envelopes = Envelopes()
    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
        )
    )
    clock = [NOW]

    async def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)
        await asyncio.sleep(0)

    async def enabled() -> bool:
        return True

    async def send(session_id: SessionId, text: str) -> PromptDelivery:
        return PromptDelivery(PromptOutcome.SENT)

    async def told(report) -> None:
        return None

    async def owner_dialog(session_id: SessionId) -> str | None:
        return None

    rollover_pass = RolloverPass(
        rollovers,
        envelopes,
        adopt_templates={CLAUDE: adopt_templates()[CLAUDE]},
        sessions=service.list_sessions,
        handoff_root=lambda project: ROOT if project == PROJECT else None,
        enabled=enabled,
        idle=terminal.pane_idle,
        launch=service.launch,
        send=send,
        graceful_stop=service.graceful_stop,
        notify=told,
        now=lambda: clock[0],
        sleep=sleep,
        owner_dialog=owner_dialog,
    )
    await rollover_pass.run_once()
    (row,) = rollovers._select("1 = 1", ())
    return connection, store, row


async def test_R12_launch_detail_is_kept(tmp_path: Path) -> None:
    connection, store, row = await _pass_over_a_refused_launch(tmp_path, FOLDER_UNAVAILABLE)
    try:
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "successor-failed"
        assert row.failure_detail == FOLDER_UNAVAILABLE
        assert row.successor_session_id is not None
        events = await store.events(row.successor_session_id)
        startup = [e for e in events if e.event_type == "startup_error"]
        assert [e.error_code for e in startup] == [FOLDER_UNAVAILABLE]
    finally:
        connection.close()


class RefusingResumes(RefusingTerminal):
    async def resume(self, session_id, project_id, profile_id, source_id, **kw):
        return TerminalObservation(
            session_id, live=False, preserved=False, detail=self.refuse_with or ""
        )


async def test_R12_a_refused_start_names_its_code_on_its_event_for_launch_and_resume(
    tmp_path: Path,
) -> None:
    """The class beside the rollover: every start the terminal refused before any pane writes
    its code on the STARTUP_ERROR row, a launch and a resume alike."""
    from remote_agents.application.commands import ResumeCommand
    from remote_agents.domain.conversations import (
        ConversationReference,
        ConversationState,
        ConversationSummary,
        ProviderConversationId,
        ResolvedConversation,
    )

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        terminal = RefusingResumes()
        terminal.refuse_with = FOLDER_UNAVAILABLE
        service = SessionService(store, terminal)
        launched = await service.launch(LaunchCommand(PROJECT, CLAUDE, "refused-launch"))
        assert launched.refusal == FOLDER_UNAVAILABLE
        summary = ConversationSummary(
            ConversationReference("c-0123456789abcdef"),
            CLAUDE,
            PROJECT,
            ConversationState.RESUMABLE,
            NOW,
        )
        resumed = await service.resume(
            ResumeCommand(
                PROJECT,
                CLAUDE,
                ResolvedConversation(summary, ProviderConversationId("source-123")),
                "refused-resume",
            )
        )
        for record in (launched.record, resumed.record):
            events = await store.events(record.session_id)
            assert [e.error_code for e in events if e.event_type == "startup_error"] == [
                FOLDER_UNAVAILABLE
            ], record.session_id
    finally:
        connection.close()
