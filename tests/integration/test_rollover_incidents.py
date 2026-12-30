"""Each rollover failure keeps what caused it (R12, rollover-root-causes Sub-plan 2).

The live store held rows whose failure said only `failed`, or nothing: a refused successor
launch, a predecessor that was not idle, a branch mismatch. Each test here drives one of those
through the real session store and service and reads back what the owner would read."""

from __future__ import annotations

import asyncio
import contextlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_tmux import FakeTerminal

from remote_agents.adapters.agents.registry import adopt_templates
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.application.commands import GracefulStopCommand, LaunchCommand
from remote_agents.application.rollover import RolloverPass
from remote_agents.application.services import SessionService
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.rollover import TERMINAL, RolloverState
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


# -- a not-idle verdict keeps the screen it judged ----------------------------------------


class BusyTerminal(FakeTerminal):
    """A predecessor whose pane never goes idle, showing a styled screen longer than any
    reader keeps."""

    SCREEN = "\n".join(
        f"\x1b[2mrow {n}\x1b[0m \x1b]8;;http://x\x07link\x1b]8;;\x07" for n in range(200)
    )

    async def pane_idle(self, session) -> bool:
        return False

    async def pane_look(self, session):
        from remote_agents.ports.terminal import PaneLook

        return PaneLook("busy", self.SCREEN)


async def test_R12_not_idle_keeps_screen(tmp_path: Path) -> None:
    from remote_agents.application.rollover import NOT_IDLE_PATIENCE
    from remote_agents.ports.terminal import PANE_EXCERPT_CHARS, PANE_EXCERPT_ROWS

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        terminal = BusyTerminal()
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
            )
        )
        clock = [NOW]
        rollover_pass = _pass(rollovers, envelopes, service, terminal, clock)
        await rollover_pass.run_once()
        clock[0] += NOT_IDLE_PATIENCE
        await rollover_pass.run_once()

        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "predecessor-not-idle"
        assert row.failure_detail and "busy" in row.failure_detail
        screens = [
            e.detail
            for e in await rollovers.events(row.id)
            if (e.detail or "").startswith("not-idle screen (busy)")
        ]
        assert len(screens) == 1, [e.detail for e in await rollovers.events(row.id)]
        screen = screens[0].split("\n", 1)[1]
        assert "\x1b" not in screen and "\x07" not in screen
        assert screen.splitlines()[-1] == "row 199 link"
        assert len(screen.splitlines()) <= PANE_EXCERPT_ROWS
        assert len(screen) <= PANE_EXCERPT_CHARS
        assert terminal.launched_remote_control == [(CLAUDE, False)], "no successor launched"
    finally:
        connection.close()


# -- R8: the predecessor's own Stop hook after `ready` decides; the screen only vetoes ------

R8_READY = datetime(2026, 12, 4, 12, 23, 16, tzinfo=UTC)
_CLAUDE_PANES = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "claude"
R8_ENDED = datetime(2026, 12, 4, 12, 23, 35, tzinfo=UTC)


class HookTerminal(FakeTerminal):
    """The predecessor of 2026-12-04 12:23: its screen never read idle, whatever it drew, while
    its Stop hook recorded the turn's end 19 s after `ready`. `state` is what the screen reads
    and `marker` the turn marker a newer prompt leaves; the verdict is the runtime's own rule."""

    def __init__(self, state=None, marker: datetime | None = None, screen: str = "") -> None:
        from remote_agents.adapters.tmux.composer import PaneState

        super().__init__()
        self.state = PaneState.BUSY if state is None else state
        self.marker = marker
        self.screen = screen or (_CLAUDE_PANES / "busy.txt").read_text(encoding="utf-8")

    async def pane_idle(self, session) -> bool:
        return False

    async def pane_idle_after_turn(self, session, turn_ended_at: datetime) -> bool:
        from remote_agents.adapters.agents.registry import provider_descriptors
        from remote_agents.adapters.tmux.composer import idle_by_agent_word

        claude = next(d for d in provider_descriptors() if str(d.profile_id) == "claude")
        return idle_by_agent_word(self.screen, claude, self.state, turn_ended_at, self.marker)


async def _r8_case(tmp_path: Path, terminal: HookTerminal, ended: datetime) -> tuple:
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY,
                HANDOFF,
                str(predecessor.session_id),
                R8_READY,
                "/abs/plan.md",
                None,
            )
        )
        clock = [R8_READY]

        async def turn_ends(session_id: SessionId) -> datetime | None:
            # The hook's row exists only once its moment has come.
            return ended if clock[0] >= ended else None

        rollover_pass = _pass(
            rollovers,
            envelopes,
            service,
            terminal,
            clock,
            turn_ends=turn_ends,
            idle_after_turn=terminal.pane_idle_after_turn,
        )
        await rollover_pass.run_once()
        (first,) = rollovers._select("1 = 1", ())
        clock[0] = R8_ENDED + timedelta(seconds=5)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        return first.state, row.state, list(terminal.launched_remote_control)
    finally:
        connection.close()


async def test_R8_hook_says_turn_ended(tmp_path: Path) -> None:
    """2026-12-04 12:23: `ready` at 12:23:16, the Stop hook's `completed` at 12:23:35, and a
    screen that read not idle until the rollover failed `predecessor-not-idle` ten minutes later.
    The hook's word after `ready` decides: the successor is launched on the next pass."""
    first, then, launched = await _r8_case(tmp_path, HookTerminal(), R8_ENDED)

    assert first is RolloverState.HANDOFF_READY, "the turn was still running at `ready`"
    assert then is not RolloverState.HANDOFF_READY
    assert then is not RolloverState.FAILED
    assert len(launched) == 2, "the successor launched beside its predecessor"


@pytest.mark.parametrize(
    ("why", "state", "marker", "ended"),
    [
        ("a dialog on screen", "DIALOG", None, R8_ENDED),
        ("a typed draft", "COMPOSING", None, R8_ENDED),
        ("a typed draft under a busy line", "BUSY", None, R8_ENDED),
        ("a newer prompt after the Stop", "BUSY", R8_ENDED + timedelta(seconds=2), R8_ENDED),
        ("a turn end before `ready`", "BUSY", None, R8_READY - timedelta(seconds=30)),
    ],
)
async def test_R8_hook_says_turn_ended_but_the_screen_vetoes(
    tmp_path: Path, why: str, state: str, marker: datetime | None, ended: datetime
) -> None:
    from remote_agents.adapters.tmux.composer import PaneState

    screen = ""
    if why == "a typed draft under a busy line":
        lines = (_CLAUDE_PANES / "busy.txt").read_text(encoding="utf-8").split("\n")
        last = max(i for i, line in enumerate(lines) if line.startswith("❯"))
        lines[last] = "❯\xa0a draft I typed myself"
        screen = "\n".join(lines)
    terminal = HookTerminal(PaneState[state], marker, screen)
    first, then, launched = await _r8_case(tmp_path, terminal, ended)

    assert then is RolloverState.HANDOFF_READY, why
    assert len(launched) == 1, f"no successor: {why}"


# -- OpenCode: its own `succeeded` edge after `ready` ends the turn (Sub-plan 5 Task 1.2) ----

OPENCODE = ProfileId("opencode")
_OPENCODE_PANES = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "opencode"
_OC_CONVERSATION = "ses_opencode_predecessor"


class OpenCodeTerminal(FakeTerminal):
    """An OpenCode predecessor under a footer plugin, whose spinner still reads busy after its
    turn ended (BL-166(1)). Both looks are the runtime's own rules over a real 2.6.4 capture,
    with OpenCode's own descriptor and the turn marker its plugin left in the spool."""

    def __init__(self, capture: str, activity: Path) -> None:
        super().__init__()
        name, _, draft = capture.partition("+")
        self.screen = (_OPENCODE_PANES / name).read_text(encoding="utf-8")
        if draft:
            # A draft the owner typed into the box while the spinner still runs below it.
            lines = self.screen.split("\n")
            first = next(i for i, line in enumerate(lines) if line.strip() == "┃")
            lines[first + 1] = lines[first + 1] + "  " + draft
            self.screen = "\n".join(lines)
        self.activity = activity

    def _read(self):
        from remote_agents.adapters.agents.opencode import descriptor
        from remote_agents.adapters.tmux.composer import classify

        opencode = descriptor()
        return opencode, classify(self.screen, opencode)

    async def pane_idle(self, session) -> bool:
        from remote_agents.adapters.tmux.composer import PaneState

        return self._read()[1] is PaneState.IDLE

    async def pane_idle_after_turn(self, session, turn_ended_at: datetime) -> bool:
        from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
        from remote_agents.adapters.tmux.composer import idle_by_agent_word

        opencode, state = self._read()
        marker = FileTurnMarkers(self.activity).started_at(str(session))
        return idle_by_agent_word(self.screen, opencode, state, turn_ended_at, marker)


def _spool_opencode(activity: Path, session: SessionId, event: str, at: datetime) -> None:
    """One v2 event as OpenCode's plugin hands it to the installed hook: named by OpenCode's own
    conversation, filed under the managed session through the service's roster."""
    import io
    import json

    from remote_agents.adapters.agents.activity_spool import spool_agent_event
    from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
    from remote_agents.adapters.agents.hook_licences import hook_licence

    write_roster(
        roster_path(activity, "opencode"),
        [RosterEntry(str(session), "/work", R8_READY - timedelta(hours=1), None, _OC_CONVERSATION)],
    )
    payload = {
        "hook_event_name": event,
        "session_id": _OC_CONVERSATION,
        "event_id": f"{event}@{at}",
    }
    assert (
        spool_agent_event(
            io.BytesIO(json.dumps(payload).encode("utf-8")),
            activity_directory=activity,
            environment={},
            licence=lambda: hook_licence("opencode"),
            hook_name="opencode",
            now=lambda: at,
        )
        == 0
    )
    from remote_agents.adapters.agents.turn_markers import TURNS_DIRECTORY

    marker = activity / TURNS_DIRECTORY / str(session)
    if event == "session.execution.started" and marker.exists():
        # The marker keeps the wall clock's moment; this case's clock is the event's own.
        os.utime(marker, (at.timestamp(), at.timestamp()))


async def _opencode_case(tmp_path: Path, capture: str, events: list[tuple[str, datetime]]) -> tuple:
    """`ready` at R8_READY; each event is spooled, drained into the real activity store and read
    by the pass's real reader only once its moment has come."""
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.application.activity import drain_activity

    activity = tmp_path / "activity"
    activity.mkdir(mode=0o700)
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        recorded = SQLiteActivityStore(connection)
        terminal = OpenCodeTerminal(capture, activity)
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, OPENCODE, "source"))).record
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY,
                HANDOFF,
                str(predecessor.session_id),
                R8_READY,
                "/abs/plan.md",
                None,
            )
        )
        clock = [R8_READY]
        pending = sorted(events, key=lambda pair: pair[1])

        async def record_until(moment: datetime) -> None:
            while pending and pending[0][1] <= moment:
                event, at = pending.pop(0)
                _spool_opencode(activity, predecessor.session_id, event, at)
            for observed in drain_activity(activity):
                await recorded.append(observed)

        async def turn_ends(session_id: SessionId) -> datetime | None:
            return await recorded.newest_finished_turn(str(session_id))

        rollover_pass = _pass(
            rollovers,
            envelopes,
            service,
            terminal,
            clock,
            templates={OPENCODE: adopt_templates()[OPENCODE]},
            turn_ends=turn_ends,
            idle_after_turn=terminal.pane_idle_after_turn,
        )
        await record_until(clock[0])
        await rollover_pass.run_once()
        (first,) = rollovers._select("1 = 1", ())
        clock[0] = R8_ENDED + timedelta(seconds=5)
        await record_until(clock[0])
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        return first.state, row.state, list(terminal.launched_remote_control)
    finally:
        connection.close()


async def test_opencode_turn_end_idle(tmp_path: Path) -> None:
    """OpenCode's plugin reports `session.execution.succeeded` 19 s after `ready`, while its
    footer plugin's spinner still reads busy: that succeeded edge decides, and the successor
    is launched on the next pass, as a Claude Stop hook's `completed` does (R8, DEC-174)."""
    started = R8_READY - timedelta(seconds=40)
    first, then, launched = await _opencode_case(
        tmp_path,
        "busy_plan_footer.txt",
        [("session.execution.started", started), ("session.execution.succeeded", R8_ENDED)],
    )

    assert first is RolloverState.HANDOFF_READY, "the turn was still running at `ready`"
    assert then is not RolloverState.HANDOFF_READY and then is not RolloverState.FAILED
    assert [profile for profile, _ in launched] == [OPENCODE, OPENCODE]


@pytest.mark.parametrize(
    ("why", "capture", "ending", "ended"),
    [
        ("an interrupted turn", "busy_plan_footer.txt", "session.execution.interrupted", R8_ENDED),
        (
            "a turn end before `ready`",
            "busy_plan_footer.txt",
            "session.execution.succeeded",
            R8_READY - timedelta(seconds=30),
        ),
        ("a dialog on screen", "dialog_permission.txt", "session.execution.succeeded", R8_ENDED),
        ("a typed draft", "composed.txt", "session.execution.succeeded", R8_ENDED),
        (
            "a typed draft under the busy footer",
            "busy_plan_footer.txt+a draft I typed myself",
            "session.execution.succeeded",
            R8_ENDED,
        ),
    ],
)
async def test_opencode_turn_end_idle_but_not_this_one(
    tmp_path: Path, why: str, capture: str, ending: str, ended: datetime
) -> None:
    started = R8_READY - timedelta(seconds=60)
    first, then, launched = await _opencode_case(
        tmp_path, capture, [("session.execution.started", started), (ending, ended)]
    )

    assert then is RolloverState.HANDOFF_READY, why
    assert len(launched) == 1, f"no successor: {why}"


async def test_opencode_turn_end_idle_but_a_newer_turn_started(tmp_path: Path) -> None:
    """A new prompt after the succeeded edge starts OpenCode's turn marker again: that turn is
    running, so the older end does not make the predecessor idle (the marker guard)."""
    first, then, launched = await _opencode_case(
        tmp_path,
        "busy_plan_footer.txt",
        [
            ("session.execution.started", R8_READY - timedelta(seconds=60)),
            ("session.execution.succeeded", R8_ENDED),
            ("session.execution.started", R8_ENDED + timedelta(seconds=2)),
        ],
    )

    assert then is RolloverState.HANDOFF_READY
    assert len(launched) == 1, "no successor while a newer turn runs"


# -- a branch mismatch names who saw it and both branches ----------------------------------


class Branches:
    """The checkout's branch, as `git` would answer it, changed by the test between looks."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)

    async def __call__(self, root: Path) -> str | None:
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def _pass(
    rollovers,
    envelopes,
    service,
    terminal,
    clock,
    destinations=None,
    reported=None,
    limit=None,
    templates=None,
    root: Path = ROOT,
    sender=None,
    **extra,
) -> RolloverPass:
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

    routing = (
        {}
        if destinations is None
        else {
            "resolve_destination": destinations.resolve,
            "resolve_legacy_destination": destinations.resolve_legacy,
        }
    )
    return RolloverPass(
        rollovers,
        envelopes,
        adopt_templates={CLAUDE: adopt_templates()[CLAUDE]} if templates is None else templates,
        sessions=service.list_sessions,
        handoff_root=lambda project: root if project == PROJECT else None,
        enabled=enabled,
        idle=terminal.pane_idle,
        look=terminal.pane_look,
        launch=service.launch,
        send=send if sender is None else sender,
        graceful_stop=service.graceful_stop,
        notify=told,
        now=lambda: clock[0],
        sleep=sleep,
        owner_dialog=owner_dialog,
        reported_roots=reported,
        limit_reset=limit,
        **routing,
        **extra,
    )


class IdleTerminal(FakeTerminal):
    async def pane_idle(self, session) -> bool:
        return True


async def _branch_case(tmp_path: Path, branches: Branches, *, successor_says: bool):
    from remote_agents.application.rollover_destinations import RolloverDestinations

    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    rollovers = SQLiteRolloverStore(connection)
    terminal = IdleTerminal()
    service = SessionService(store, terminal)
    predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
    envelopes = Envelopes()
    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
        )
    )
    destinations = RolloverDestinations({PROJECT: ROOT}, branches)
    clock = [NOW]
    rollover_pass = _pass(rollovers, envelopes, service, terminal, clock, destinations)
    await rollover_pass.run_once()
    if successor_says:
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, row
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.FAILED,
                HANDOFF,
                str(row.successor_session_id),
                NOW,
                "/abs/plan.md",
                "branch-mismatch",
            )
        )
        await rollover_pass.run_once()
    (row,) = rollovers._select("1 = 1", ())
    connection.close()
    return row


async def test_R12_branch_mismatch_names_both(tmp_path: Path) -> None:
    """The supervisor's own check: frozen on `main` when the handoff was read, the checkout
    is on `feature` when the successor would start."""
    row = await _branch_case(tmp_path, Branches("main", "feature"), successor_says=False)

    assert row.state is RolloverState.FAILED
    assert row.failure_code == "branch-mismatch"
    detail = row.failure_detail or ""
    assert detail.startswith("supervisor:"), detail
    assert "main" in detail and "feature" in detail, detail


async def test_R12_branch_mismatch_from_the_successor_names_it_and_both_branches(
    tmp_path: Path,
) -> None:
    """The successor's own `failed`: it names the successor, the branch the handoff froze and
    the branch the supervisor reads now."""
    row = await _branch_case(tmp_path, Branches("main"), successor_says=True)

    assert row.state is RolloverState.FAILED
    assert row.failure_code == "branch-mismatch"
    detail = row.failure_detail or ""
    assert detail.startswith(f"successor {row.successor_session_id}"), detail
    assert "its own branch is not carried" in detail, detail
    assert "froze main" in detail and "supervisor reads main" in detail, detail


# -- the owner reads the cause where the failure is told -----------------------------------


def _ended(state: RolloverState, code: str, detail: str):
    from remote_agents.application.rollover import RolloverReport
    from remote_agents.domain.models import SessionDisplayIdentity, SessionRecord, SessionState
    from remote_agents.ports.rollover_store import Rollover

    predecessor = SessionRecord(
        SessionId.new(),
        PROJECT,
        CLAUDE,
        SessionDisplayIdentity("remote-agents", "claude", "regular", 3, None),
        SessionState.RUNNING,
        NOW,
    )
    row = Rollover(
        id="r1",
        handoff_id=HANDOFF,
        predecessor_session_id=predecessor.session_id,
        successor_session_id=None,
        project_id=PROJECT,
        profile_id=CLAUDE,
        reason="workflow",
        plan=None,
        state=state,
        failure_code=code,
        failure_detail=detail,
        requested_at=NOW,
        updated_at=NOW,
    )
    return RolloverReport(row, predecessor, None)


_TOLD = [
    (RolloverState.FAILED, "successor-failed", FOLDER_UNAVAILABLE),
    (
        RolloverState.FAILED,
        "branch-mismatch",
        "supervisor: /work/remote-agents is on feat/x; the handoff froze main",
    ),
    (
        RolloverState.FAILED,
        "predecessor-not-idle",
        "the predecessor was not idle for 10 min before the launch; its pane read busy",
    ),
    (
        RolloverState.STOP_FAILED,
        "predecessor-not-idle",
        "the predecessor was not idle when its stop was judged; its pane read dialog",
    ),
]


@pytest.mark.parametrize(("state", "code", "detail"), _TOLD)
def test_R12_the_bot_and_the_console_name_the_stored_cause(
    state: RolloverState, code: str, detail: str
) -> None:
    from html import escape

    from remote_agents.adapters.telegram.rollover_notifications import rollover_message
    from remote_agents.application.session_views import _rollover_failure_reason

    report = _ended(state, code, detail)

    assert escape(detail) in rollover_message(report, project_name="remote-agents")
    assert detail in _rollover_failure_reason(code, detail)


@pytest.mark.parametrize(
    ("state", "code", "detail", "bot", "console"),
    [
        # Folder trust left unanswered: told as a trust timeout, never as a dialog's name.
        (
            RolloverState.FAILED,
            "successor-untrusted",
            "TRUST",
            "was not trusted within",
            "folder trust timed out",
        ),
        # A detail naming only its code adds nothing to the code's words.
        (
            RolloverState.STOP_FAILED,
            "graceful_timeout",
            "the stop was refused: graceful_timeout",
            "it did not exit in time",
            "graceful_timeout",
        ),
    ],
)
def test_R12_a_detail_that_adds_nothing_is_not_repeated(
    state: RolloverState, code: str, detail: str, bot: str, console: str
) -> None:
    from remote_agents.adapters.telegram.rollover_notifications import rollover_message
    from remote_agents.application.session_views import _rollover_failure_reason
    from remote_agents.ports.rollover_store import TRUST_UNANSWERED

    stored = TRUST_UNANSWERED if detail == "TRUST" else detail
    message = rollover_message(_ended(state, code, stored), project_name="remote-agents")
    reason = _rollover_failure_reason(code, stored)

    assert bot in message and stored not in message, message
    assert reason == console, reason


def test_R12_the_pass_stores_the_trust_detail_the_notices_read() -> None:
    """The pass's own source writes `TRUST_UNANSWERED` for a plain trust timeout: the detail
    the notices tell apart from a dialog's name is the one it stores."""
    import inspect

    from remote_agents.application import rollover

    source = inspect.getsource(rollover.RolloverPass)
    assert "SUCCESSOR_UNTRUSTED,\n                    waits or TRUST_UNANSWERED" in source


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("a\x1b[>4;2mb", "ab"),
        ("a\x1b[1 qb", "ab"),
        ("a\x1b(0b\x1b(Bc", "abc"),
        ("a\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\b", "alinkb"),
        ("a\x9bb\x85c", "abc"),
        ("a\x1b", "a"),
        ("tab\tkept", "tab\tkept"),
    ],
)
def test_R12_the_excerpt_keeps_no_control_sequence(raw: str, kept: str) -> None:
    from remote_agents.ports.terminal import screen_excerpt

    assert screen_excerpt(raw) == kept


def test_R12_the_excerpt_keeps_the_last_rows_within_its_bounds() -> None:
    from remote_agents.ports.terminal import (
        PANE_EXCERPT_CHARS,
        PANE_EXCERPT_ROWS,
        screen_excerpt,
    )

    wide = "\n".join(f"{n:03d}" + "x" * 300 for n in range(60)) + "\n\n   \n"
    excerpt = screen_excerpt(wide)

    assert len(excerpt) == PANE_EXCERPT_CHARS
    assert excerpt.endswith("059" + "x" * 300)
    assert len(screen_excerpt("\n".join(map(str, range(90)))).splitlines()) == PANE_EXCERPT_ROWS


async def test_R12_a_screen_that_cannot_be_kept_still_ends_the_rollover(
    tmp_path: Path, monkeypatch
) -> None:
    from remote_agents.application.rollover import NOT_IDLE_PATIENCE

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        real_note = rollovers.note

        async def note(rollover_id, detail, **kw):
            if detail.startswith("not-idle screen"):
                raise OSError("disk full")
            return await real_note(rollover_id, detail, **kw)

        monkeypatch.setattr(rollovers, "note", note)
        terminal = BusyTerminal()
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
            )
        )
        clock = [NOW]
        rollover_pass = _pass(rollovers, envelopes, service, terminal, clock)
        await rollover_pass.run_once()
        clock[0] += NOT_IDLE_PATIENCE
        await rollover_pass.run_once()

        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "predecessor-not-idle"
        assert "read busy" in (row.failure_detail or "")
    finally:
        connection.close()


def _git_root(path: Path) -> Path:
    import subprocess

    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--template=", str(path)], check=True)
    return path.resolve()


class FolderTerminal(FakeTerminal):
    """Resolves each launch's folder as the tmux runtime does (`runtime.py` `_folder_for`):
    an unresolvable one refuses before any pane, `folder_unavailable`."""

    def __init__(self, folders) -> None:
        super().__init__()
        self.folders = folders
        self.started: dict[SessionId, Path] = {}

    async def launch(self, session_id, project_id, profile_id, **kw) -> TerminalObservation:
        try:
            self.started[session_id] = await self.folders.folder_for(session_id, project_id)
        except KeyError:
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=FOLDER_UNAVAILABLE
            )
        return await super().launch(session_id, project_id, profile_id, **kw)


async def _own_root_rig(tmp_path: Path):
    from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
    from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
    from remote_agents.adapters.workflow.roots import acceptable_root
    from remote_agents.application.session_folders import SessionFolders

    multitor, gui = ProjectId("multitor"), ProjectId("multitor-gui")
    paths = {
        multitor: _git_root(tmp_path / "multitor"),
        gui: _git_root(tmp_path / "multitor-gui"),
    }
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    worktrees = SQLiteWorktreeStore(connection)
    bindings = SQLiteFolderBindings(connection, accept=acceptable_root)
    terminal = FolderTerminal(SessionFolders(paths, worktrees, bindings))
    service = SessionService(
        store, terminal, worktrees=worktrees, folder_bindings=bindings, project_paths=paths
    )
    # The live history: a multitor session bound multitor-gui's root as its outside folder,
    # and a multitor-gui session once bound its own root the same way.
    earlier = {}
    for project in (multitor, gui):
        earlier[project] = (
            await service.launch(LaunchCommand(project, CLAUDE, f"e-{project}"))
        ).record
        assert await bindings.bind(earlier[project].session_id, paths[gui])
    assert await bindings.for_project(gui) == ()
    return connection, service, terminal, bindings, paths, gui, earlier[gui]


async def test_R1_a_reused_folder_that_is_the_own_root_is_not_rebound(tmp_path: Path) -> None:
    """A legacy fallback reuses its predecessor's folder: a predecessor once bound to its own
    project's root, which another project shares, hands its successor a regular launch."""
    from remote_agents.domain.models import SessionState

    connection, service, terminal, bindings, paths, gui, predecessor = await _own_root_rig(tmp_path)
    try:
        outcome = await service.launch(
            LaunchCommand(
                gui, CLAUDE, f"rollover:{HANDOFF}", reuse_folder_of=predecessor.session_id
            )
        )

        assert outcome.record.state is SessionState.RUNNING, outcome
        assert terminal.started[outcome.record.session_id] == paths[gui]
        assert await bindings.folder_for(outcome.record.session_id) is None
    finally:
        connection.close()


async def test_R1_own_root_bound_by_another_project(tmp_path: Path) -> None:
    """2026-12-14 07:57: multitor-gui's successor, frozen into multitor-gui's own root, was
    refused `folder_unavailable` because sessions of multitor had bound that folder too."""
    from remote_agents.domain.models import SessionState

    connection, service, terminal, bindings, paths, gui, _ = await _own_root_rig(tmp_path)
    try:
        # The command the pass builds for a frozen destination in another project's session.
        outcome = await service.launch(
            LaunchCommand(gui, CLAUDE, f"rollover:{HANDOFF}", folder=paths[gui])
        )

        assert outcome.record.state is SessionState.RUNNING, outcome
        assert terminal.started[outcome.record.session_id] == paths[gui]
        assert await bindings.folder_for(outcome.record.session_id) is None
    finally:
        connection.close()


async def test_R1_legacy_root_of_other_project(tmp_path: Path) -> None:
    """2026-11-05 07:35: a multitor-gui session wrote a v1 `ready` from multitor's root. The
    successor launched as multitor-gui bound to multitor's folder, which sessions of both
    projects had bound, and was refused `folder_unavailable`. It launches as multitor."""
    from remote_agents.application.rollover_destinations import RolloverDestinations
    from remote_agents.domain.models import SessionState

    connection, service, terminal, bindings, paths, gui, _ = await _own_root_rig(tmp_path)
    multitor = ProjectId("multitor")
    try:
        # Multitor's root, too, was bound by sessions of both projects.
        for project in (multitor, gui):
            earlier = (await service.launch(LaunchCommand(project, CLAUDE, f"m-{project}"))).record
            assert await bindings.bind(earlier.session_id, paths[multitor])
        predecessor = (await service.launch(LaunchCommand(gui, CLAUDE, "source"))).record
        rollovers = SQLiteRolloverStore(connection)
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY,
                HANDOFF,
                str(predecessor.session_id),
                NOW,
                "/abs/multitor-gui/plans/sub-01-core-plan.md",
                None,
            )
        )

        async def branch(root: Path) -> str:
            return "multitor-manages-app-proxies"

        async def reported() -> dict[SessionId, Path]:
            return {predecessor.session_id: paths[multitor]}

        rollover_pass = _pass(
            rollovers,
            envelopes,
            service,
            terminal,
            [NOW],
            destinations=RolloverDestinations(paths, branch),
            reported=reported,
        )
        await rollover_pass.run_once()

        (row,) = rollovers._select("1 = 1", ())
        assert row.failure_code is None, (row.failure_code, row.failure_detail)
        assert row.target is not None and row.target.project_id == multitor
        successor = next(
            s for s in await service.list_sessions() if s.session_id == row.successor_session_id
        )
        assert successor.project_id == multitor
        assert successor.state is SessionState.RUNNING
        assert terminal.started[successor.session_id] == paths[multitor]
        assert await bindings.folder_for(successor.session_id) is None
    finally:
        connection.close()


async def test_R1_refused_launch_leaves_no_binding(tmp_path: Path) -> None:
    """2026-11-30: the 20:33 successor (another project) was refused in ssh-man's worktree
    folder and kept its binding row, so the folder had two projects and the 23:02 successor
    of ssh-man's own sessions was refused too. A refused launch now leaves no row."""
    from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
    from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
    from remote_agents.adapters.workflow.roots import acceptable_root
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.domain.models import SessionState

    ssh_man, macos = ProjectId("ssh-man"), ProjectId("ssh-man-macos")
    paths = {ssh_man: _git_root(tmp_path / "ssh-man"), macos: _git_root(tmp_path / "macos")}
    parity = _git_root(tmp_path / "ssh-man-macos-parity")
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        bindings = SQLiteFolderBindings(connection, accept=acceptable_root)
        worktrees = SQLiteWorktreeStore(connection)
        terminal = FolderTerminal(SessionFolders(paths, worktrees, bindings))
        service = SessionService(
            SQLiteSessionStore(connection),
            terminal,
            worktrees=worktrees,
            folder_bindings=bindings,
            project_paths=paths,
        )
        # 2026-11-29: three ssh-man sessions worked in the parity folder.
        for n in range(3):
            assert (
                await service.launch(LaunchCommand(ssh_man, CLAUDE, f"e-{n}", folder=parity))
            ).record.state is SessionState.RUNNING
        before = await bindings.bound_folders()

        refusing = terminal.launch

        async def refuse(session_id, project_id, profile_id, **kw):
            return TerminalObservation(
                session_id, live=False, preserved=False, detail=FOLDER_UNAVAILABLE
            )

        terminal.launch = refuse
        refused = await service.launch(
            LaunchCommand(macos, CLAUDE, "rollover:20:33", folder=parity)
        )
        terminal.launch = refusing

        assert refused.refusal == FOLDER_UNAVAILABLE
        assert await bindings.bound_folders() == before
        late = await service.launch(LaunchCommand(ssh_man, CLAUDE, "rollover:23:02", folder=parity))
        assert late.record.state is SessionState.RUNNING, late
        assert terminal.started[late.record.session_id] == parity
    finally:
        connection.close()


async def test_R1_launch_reads_its_own_binding(tmp_path: Path) -> None:
    """A just-written binding of a folder two projects share is where its own session
    starts; offering and Fresh keep the one-project rule (DEC-168)."""
    from remote_agents.domain.models import SessionState

    connection, service, terminal, bindings, paths, gui, _ = await _own_root_rig(tmp_path)
    multitor = ProjectId("multitor")
    try:
        shared = _git_root(tmp_path / "shared")
        for project in (multitor, gui):
            earlier = (await service.launch(LaunchCommand(project, CLAUDE, f"s-{project}"))).record
            assert await bindings.bind(earlier.session_id, shared)

        outcome = await service.launch(LaunchCommand(gui, CLAUDE, "rollover:x", folder=shared))

        assert outcome.record.state is SessionState.RUNNING, outcome
        assert terminal.started[outcome.record.session_id] == shared
        assert await terminal.folders.folder_for(outcome.record.session_id, gui) == shared
        assert shared not in await terminal.folders.worktree_folders(gui)
        with pytest.raises(ValueError):
            await service.fresh_folder(outcome.record)
    finally:
        connection.close()


def _committed_repo(path: Path) -> Path:
    import subprocess

    root = _git_root(path)
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "PATH": "/usr/bin:/bin",
    }
    subprocess.run(
        ["git", "-C", str(root), "commit", "-q", "--allow-empty", "-m", "base"],
        check=True,
        env=env,
    )
    return root


async def test_R4_plan_worktree_destination(tmp_path: Path) -> None:
    """2026-12-19: a handoff into `<registered repo>/.claude/worktrees/<topic>` failed
    `destination-unregistered`: git lists that worktree, the `worktrees` table does not."""
    import subprocess

    from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
    from remote_agents.adapters.workflow.destinations import (
        destination_branch,
        destination_repository,
    )
    from remote_agents.application.rollover_destinations import (
        DestinationRefused,
        RolloverDestinations,
    )
    from remote_agents.ports.handoff_envelopes import HandoffDestination

    project = ProjectId("remote-agents")
    repo = _committed_repo(tmp_path / "remote-agents")
    topic = repo / ".claude/worktrees/rollover-root-causes"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "rollover-root-causes", str(topic)],
        check=True,
    )
    stray = _committed_repo(tmp_path / "stray")
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        destinations = RolloverDestinations(
            {project: repo},
            destination_branch,
            SQLiteWorktreeStore(connection),
            repository_of=destination_repository,
        )

        def destination(root: Path) -> HandoffDestination:
            return HandoffDestination(
                root, "rollover-root-causes", "/abs/plan.md", "Task 2.1", None
            )

        resolved = await destinations.resolve(destination(topic.resolve()))
        assert resolved.project_id == project
        assert resolved.destination.root == topic.resolve()
        assert resolved.destination.branch == "rollover-root-causes"

        # A folder whose `.git` file points into the repository, but which git does not list.
        forged = tmp_path / "forged"
        forged.mkdir()
        (forged / ".git").write_text((topic / ".git").read_text())
        for root in (stray, forged.resolve()):
            with pytest.raises(DestinationRefused) as refused:
                await destinations.resolve(destination(root))
            assert refused.value.code == "destination-unregistered", root
    finally:
        connection.close()


async def test_R3_new_branch_in_other_root(tmp_path: Path) -> None:
    """2026-12-16 10:23: a handoff from staged-planning into another repository named a
    branch that did not exist there yet and failed `branch-mismatch` in 4 ms. The protocol
    lets it pass: the successor creates the branch before it initializes its run."""
    import subprocess

    from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
    from remote_agents.adapters.workflow.destinations import (
        destination_branch,
        destination_branch_creatable,
        destination_repository,
    )
    from remote_agents.application.rollover_destinations import (
        DestinationRefused,
        RolloverDestinations,
    )
    from remote_agents.ports.handoff_envelopes import HandoffDestination

    source = _committed_repo(tmp_path / "staged-planning")
    other = _committed_repo(tmp_path / "remote-agents")
    for repo in (source, other):
        subprocess.run(["git", "-C", str(repo), "branch", "-q", "-M", "main"], check=True)
    subprocess.run(["git", "-C", str(other), "branch", "-q", "existing"], check=True)
    subprocess.run(["git", "-C", str(other), "branch", "-q", "nested/leaf"], check=True)
    projects = {ProjectId("staged-planning"): source, ProjectId("remote-agents"): other}
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        destinations = RolloverDestinations(
            projects,
            destination_branch,
            SQLiteWorktreeStore(connection),
            repository_of=destination_repository,
            branch_creatable=destination_branch_creatable,
        )

        async def resolve(root: Path, branch: str):
            return await destinations.resolve(
                HandoffDestination(root, branch, "/abs/plan.md", "Task 1.1", None),
                source_root=source,
            )

        resolved = await resolve(other, "opencode2-grok")
        assert resolved.project_id == ProjectId("remote-agents")
        assert resolved.destination.branch == "opencode2-grok"

        refused_cases = {
            "an existing other branch": (other, "existing"),
            "a name beside an existing ref": (other, "nested"),
            "an invalid name": (other, "bad..name"),
            "the same root": (source, "opencode2-grok"),
        }
        refused_cases["a detached HEAD"] = (other, "opencode2-grok")
        for case, (root, branch) in refused_cases.items():
            if case != "a detached HEAD":
                subprocess.run(["git", "-C", str(other), "checkout", "-q", "main"], check=True)
            else:
                subprocess.run(["git", "-C", str(other), "checkout", "-q", "--detach"], check=True)
            with pytest.raises(DestinationRefused) as refused:
                await resolve(root, branch)
            assert refused.value.code == "branch-mismatch", case
    finally:
        connection.close()


async def test_R1_a_fresh_launch_refused_by_its_folder_check_keeps_no_binding(
    tmp_path: Path,
) -> None:
    """A fresh launch binds its source's folder, then confirms it; refused there, the
    binding it made goes with the refusal."""
    from remote_agents.domain.models import SessionState
    from remote_agents.ports.session_store import FreshOrigin

    connection, service, terminal, bindings, paths, gui, _ = await _own_root_rig(tmp_path)
    try:
        single = _git_root(tmp_path / "single")
        source = (await service.launch(LaunchCommand(gui, CLAUDE, "source", folder=single))).record
        assert source.state is SessionState.RUNNING
        replacement = SessionId.new()
        outcome = await service._launch(
            LaunchCommand(
                gui,
                CLAUDE,
                f"fresh-session:{replacement}",
                reuse_folder_of=source.session_id,
                inherit_permissions_of=source.session_id,
            ),
            replacement,
            fresh_origin=FreshOrigin(source.session_id, paths[gui], None),
        )
        assert outcome.refusal == FOLDER_UNAVAILABLE
        assert await bindings.folder_for(replacement) is None
    finally:
        connection.close()


async def test_R3_the_pass_hands_its_source_root_to_every_resolve(tmp_path: Path) -> None:
    """Freezing, revalidating and explaining a destination each ask the resolver with the
    source root, without which an absent branch in another root passes at freeze and fails
    `branch-mismatch` at revalidation."""
    from types import SimpleNamespace

    from remote_agents.application.rollover_destinations import DestinationRefused
    from remote_agents.ports.handoff_envelopes import HandoffDestination
    from remote_agents.ports.rollover_store import RolloverTarget

    source, other = tmp_path / "source", tmp_path / "other"
    asked: list[Path | None] = []

    async def resolve(destination, *, source_root=None):
        asked.append(source_root)
        raise DestinationRefused("branch-mismatch", "recorded", branch="main")

    async def resolve_legacy(project, destination):
        raise AssertionError("a v2 destination never takes the legacy resolver")

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        service = SessionService(SQLiteSessionStore(connection), FakeTerminal())
        rollover_pass = _pass(
            SQLiteRolloverStore(connection),
            Envelopes(),
            service,
            IdleTerminal(),
            [NOW],
            destinations=SimpleNamespace(resolve=resolve, resolve_legacy=resolve_legacy),
        )
        destination = HandoffDestination(other, "new-branch", "/abs/plan.md", "Task 1.1", None)
        ready = HandoffEnvelope(
            HandoffEvent.READY,
            HANDOFF,
            "s",
            NOW,
            "/abs/plan.md",
            None,
            version=2,
            source_root=source,
            destination=destination,
        )
        target = RolloverTarget(
            2, PROJECT, destination, "/abs/src.md", (False, None, None), "0" * 64, None
        )

        with pytest.raises(DestinationRefused):
            await rollover_pass._target_for(ready, SimpleNamespace(project_id=PROJECT), source)
        with pytest.raises(DestinationRefused):
            await rollover_pass._validate_target(SimpleNamespace(target=target, source_root=source))
        assert await rollover_pass._branch_now(target, source) == "main"
        assert asked == [source, source, source]
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("owners", "root", "expected"),
    [
        # Several owners, the predecessor's among them: it keeps its own project.
        ({"pred": "shared", "other": "shared"}, "shared", "pred"),
        # Several owners, none the predecessor's: refused.
        ({"a": "shared", "b": "shared", "pred": "home"}, "shared", "ambiguous-destination"),
        # A root no project owns stays the predecessor's.
        ({"pred": "home", "other": "elsewhere"}, "unowned", "pred"),
        # A git worktree another project's repository lists is that project's (R4).
        ({"pred": "home", "other": "elsewhere"}, "elsewhere-topic", "other"),
    ],
)
async def test_R1_a_legacy_root_resolves_to_its_owner(
    tmp_path: Path, owners: dict[str, str], root: str, expected: str
) -> None:
    from remote_agents.application.rollover_destinations import (
        DestinationRefused,
        RolloverDestinations,
    )
    from remote_agents.ports.handoff_envelopes import HandoffDestination

    folders = {name: tmp_path / name for name in {*owners.values(), root}}
    for folder in folders.values():
        folder.mkdir(exist_ok=True)

    async def branch(path: Path) -> str:
        return "main"

    async def repository_of(path: Path) -> Path | None:
        return folders["elsewhere"] if path == folders.get("elsewhere-topic") else None

    projects = {ProjectId(name): folders[folder] for name, folder in owners.items()}
    destinations = RolloverDestinations(projects, branch, repository_of=repository_of)
    destination = HandoffDestination(folders[root], "", "/abs/plan.md", "", None)
    try:
        resolved = await destinations.resolve_legacy(ProjectId("pred"), destination)
    except DestinationRefused as refused:
        assert refused.code == expected
    else:
        assert resolved.project_id == ProjectId(expected)


class SwitchTerminal(FakeTerminal):
    """A predecessor whose pane reads idle or not, as the test sets it."""

    def __init__(self) -> None:
        super().__init__()
        self.idle = True

    async def pane_idle(self, session) -> bool:
        return self.idle


async def _adopting(tmp_path: Path, branches: dict[str, str], terminal=None):
    """A v1 rollover in the predecessor's own root, through the pass to ADOPTING, with the
    destination's branch read from `branches`."""
    from remote_agents.application.rollover_destinations import RolloverDestinations

    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    rollovers = SQLiteRolloverStore(connection)
    terminal = SwitchTerminal() if terminal is None else terminal
    service = SessionService(store, terminal)
    predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
    envelopes = Envelopes()
    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
        )
    )

    async def branch(root: Path) -> str:
        return branches["now"]

    clock = [NOW]
    rollover_pass = _pass(
        rollovers,
        envelopes,
        service,
        terminal,
        clock,
        destinations=RolloverDestinations({PROJECT: ROOT}, branch),
    )
    for _ in range(4):
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        if row.state is RolloverState.ADOPTING:
            break
    assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code, row.failure_detail)
    return connection, service, rollovers, envelopes, rollover_pass, predecessor, row, terminal


@pytest.mark.parametrize("busy_at_accept", [False, True])
async def test_R2_branch_switch_after_accept(tmp_path: Path, busy_at_accept: bool) -> None:
    """2026-11-21: the successor accepted at 11:32:13 and switched to its new branch at
    11:32:28; the pass re-checked the frozen branch first and failed the rollover
    `branch-mismatch` at 11:32:34. An accepted handoff stays accepted."""
    from remote_agents.domain.models import SessionState

    branches = {"now": "main"}
    (
        connection,
        service,
        rollovers,
        envelopes,
        rollover_pass,
        predecessor,
        row,
        terminal,
    ) = await _adopting(tmp_path, branches)
    try:
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.ACCEPTED,
                HANDOFF,
                str(row.successor_session_id),
                NOW,
                "/abs/plan.md",
                None,
            )
        )
        if busy_at_accept:
            # The predecessor is mid-turn: the rollover waits in SUCCESSOR_ACCEPTED, and the
            # switch lands while it waits.
            terminal.idle = False
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            assert row.state is RolloverState.SUCCESSOR_ACCEPTED, row.state
            terminal.idle = True
        branches["now"] = "feature-next"
        seen = []
        for _ in range(4):
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            seen.append(row.state)
            if row.state in (RolloverState.COMPLETED, RolloverState.FAILED):
                break
        assert RolloverState.SUCCESSOR_ACCEPTED in seen or row.state is RolloverState.COMPLETED
        assert row.failure_code is None, (row.failure_code, row.failure_detail)
        stopped = next(
            s for s in await service.list_sessions() if s.session_id == predecessor.session_id
        )
        assert stopped.state is not SessionState.RUNNING
    finally:
        connection.close()


class ExitDialogTerminal(SwitchTerminal):
    """A predecessor that left background work running: its `/exit` raises Claude's exit
    dialog, and only a stop that answers it ("Exit and stop tasks") ends the pane. Any other
    stop times out on the dialog, as the 2026-10/11 `graceful_timeout` rollovers did (R9)."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: list[bool] = []

    async def graceful_stop(self, session_id, profile_id, **stop):
        from remote_agents.ports.terminal import GRACEFUL_TIMEOUT, TerminalObservation

        self.answers.append(stop.get("answer_exit_tasks", False))
        if not self.answers[-1]:
            return TerminalObservation(
                session_id, live=True, preserved=False, detail=GRACEFUL_TIMEOUT
            )
        return await super().graceful_stop(session_id, profile_id, **stop)


async def _accepted(rollovers, envelopes, rollover_pass, row):
    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.ACCEPTED, HANDOFF, str(row.successor_session_id), NOW, "/abs/plan.md", None
        )
    )
    for _ in range(4):
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        if row.state in TERMINAL:
            break
    return row


async def test_R9_exit_dialog_answered(tmp_path: Path) -> None:
    """The handoff procedure lets leftover background work run under a `running:` line, so the
    accepted predecessor's `/exit` raises "Background work is running" and the stop, never
    answering it, timed out (`graceful_timeout`, R9). The rollover's own stop answers it."""
    from remote_agents.domain.models import SessionState

    terminal = ExitDialogTerminal()
    connection, service, rollovers, envelopes, rollover_pass, predecessor, row, _ = await _adopting(
        tmp_path, {"now": "main"}, terminal
    )
    try:
        row = await _accepted(rollovers, envelopes, rollover_pass, row)

        assert terminal.answers == [True], "the rollover's stop, and it answers the dialog"
        assert row.state is RolloverState.COMPLETED, (row.state, row.failure_code)
        stopped = next(
            s for s in await service.list_sessions() if s.session_id == predecessor.session_id
        )
        assert stopped.state is not SessionState.RUNNING
    finally:
        connection.close()


async def test_R9_an_owner_stop_does_not_answer_the_exit_dialog(tmp_path: Path) -> None:
    """The owner's own Stop leaves background work to the owner: no answer is asked for."""
    terminal = ExitDialogTerminal()
    connection, service, _, _, _, predecessor, _, _ = await _adopting(
        tmp_path, {"now": "main"}, terminal
    )
    try:
        with contextlib.suppress(Exception):
            await service.graceful_stop(GracefulStopCommand(predecessor.session_id, CLAUDE))

        assert terminal.answers == [False]
    finally:
        connection.close()


async def test_R2_a_branch_change_before_any_accept_still_fails(tmp_path: Path) -> None:
    branches = {"now": "main"}
    connection, _, rollovers, _, rollover_pass, _, _, _ = await _adopting(tmp_path, branches)
    try:
        branches["now"] = "feature-next"
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "branch-mismatch"
    finally:
        connection.close()


def _limited(until: dict[str, datetime | None], clock: list[datetime], *, session=None):
    """A limit reading: spent until `until["at"]` for the profile (or, given `session`, only
    for that session), read against the pass's clock."""

    async def limit(profile_id: ProfileId, session_id: SessionId | None) -> datetime | None:
        at = until["at"]
        if at is None or clock[0] >= at:
            return None
        if session is not None and session_id != session():
            return None
        return at

    return limit


async def _ready_pass(tmp_path: Path, clock: list[datetime], limit, *, envelopes=None, **extra):
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    rollovers = SQLiteRolloverStore(connection)
    terminal = SwitchTerminal()
    service = SessionService(store, terminal)
    predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
    envelopes = Envelopes() if envelopes is None else envelopes
    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.READY, HANDOFF, str(predecessor.session_id), NOW, "/abs/plan.md", None
        )
    )

    def again() -> RolloverPass:
        return _pass(rollovers, envelopes, service, terminal, clock, limit=limit, **extra)

    return connection, rollovers, again(), terminal, again


async def _hold_notes(rollovers, row) -> list[str]:
    from remote_agents.ports.rollover_store import LIMIT_HOLD

    return [
        event.detail
        for event in await rollovers.events(row.id)
        if (event.detail or "").startswith(LIMIT_HOLD)
    ]


async def test_R7_limit_holds_launch(tmp_path: Path) -> None:
    """A handoff made with the profile's limit spent waits in HANDOFF_READY with one note
    naming the reset, launches after it, and its adoption wait starts at the typing."""
    from remote_agents.application.rollover import ADOPTION_PATIENCE

    clock = [NOW]
    until = {"at": NOW + timedelta(hours=2)}
    connection, rollovers, rollover_pass, terminal, again = await _ready_pass(
        tmp_path, clock, _limited(until, clock)
    )
    try:
        for _ in range(3):
            await rollover_pass.run_once()
            clock[0] += timedelta(minutes=20)
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.HANDOFF_READY, (row.state, row.failure_code)
        notes = await _hold_notes(rollovers, row)
        assert len(notes) == 1 and until["at"].isoformat() in notes[0], notes

        clock[0] = until["at"] + timedelta(minutes=1)
        for _ in range(4):
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            if row.state is RolloverState.ADOPTING:
                break
        assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code)
        assert row.updated_at >= until["at"]
        clock[0] = row.updated_at + ADOPTION_PATIENCE - timedelta(minutes=1)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING
    finally:
        connection.close()


async def test_R7_limit_reply_on_successor(tmp_path: Path) -> None:
    """2026-11-22 18:32: the successor answered "You've hit your 5-hour limit" to the adopt
    command and the rollover ended `adoption-timeout` at 19:02. It holds instead, types
    the command again after the reset, and completes on the `accepted` that follows."""
    from remote_agents.application.rollover import ADOPTION_PATIENCE
    from remote_agents.ports.rollover_store import TYPED_AGAIN

    clock = [NOW]
    until: dict[str, datetime | None] = {"at": None}
    holder: dict[str, SessionId | None] = {"successor": None}
    limit = _limited(until, clock, session=lambda: holder["successor"])
    envelopes = Envelopes()
    connection, rollovers, rollover_pass, terminal, again = await _ready_pass(
        tmp_path, clock, limit, envelopes=envelopes
    )
    try:
        for _ in range(4):
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            if row.state is RolloverState.ADOPTING:
                break
        assert row.state is RolloverState.ADOPTING
        holder["successor"] = row.successor_session_id
        typed = row.updated_at
        until["at"] = typed + timedelta(hours=5)

        clock[0] = typed + ADOPTION_PATIENCE + timedelta(minutes=1)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code)
        assert len(await _hold_notes(rollovers, row)) == 1

        clock[0] = until["at"] + ADOPTION_PATIENCE - timedelta(minutes=1)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code)
        details = [event.detail for event in await rollovers.events(row.id)]
        assert details.count(TYPED_AGAIN) == 1, details

        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.ACCEPTED,
                HANDOFF,
                str(row.successor_session_id),
                clock[0],
                "/abs/plan.md",
                None,
            )
        )
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.COMPLETED, (row.state, row.failure_code)
    finally:
        connection.close()


async def test_R7_the_session_row_names_the_reset(tmp_path: Path) -> None:
    from remote_agents.application.session_views import (
        expiry_label,
        rollover_marks,
        rollover_note,
    )
    from remote_agents.domain.models import SessionState

    clock = [NOW]
    until = {"at": NOW + timedelta(hours=2)}
    connection, rollovers, rollover_pass, terminal, again = await _ready_pass(
        tmp_path, clock, _limited(until, clock)
    )
    try:
        await rollover_pass.run_once()
        store = SQLiteSessionStore(connection)
        records = list(await store.list([SessionState.RUNNING]))
        from remote_agents.application.rollover_book import RolloverBook

        marks = await rollover_marks(RolloverBook(rollovers), records, now=clock[0])
        (mark,) = marks.values()
        note = rollover_note(mark)
        assert note is not None
        assert f"rollover waits for the limit reset at {expiry_label(until['at'], True)}" in note
        after = await rollover_marks(
            RolloverBook(rollovers), records, now=until["at"] + timedelta(minutes=1)
        )
        assert "limit reset" not in (rollover_note(next(iter(after.values()))) or "")
    finally:
        connection.close()


async def test_R7_a_busy_predecessor_gets_its_full_wait_after_the_reset(tmp_path: Path) -> None:
    """The not-idle wait before launch counts from the reset a hold waited for, not from the
    handoff: two hours behind a limit are not two hours of a busy predecessor."""
    from remote_agents.application.rollover import NOT_IDLE_PATIENCE

    clock = [NOW]
    until = {"at": NOW + timedelta(hours=2)}
    connection, rollovers, rollover_pass, terminal, again = await _ready_pass(
        tmp_path, clock, _limited(until, clock)
    )
    try:
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.HANDOFF_READY
        terminal.idle = False
        clock[0] = until["at"] + NOT_IDLE_PATIENCE - timedelta(minutes=1)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.HANDOFF_READY, (row.state, row.failure_code)
        clock[0] = until["at"] + NOT_IDLE_PATIENCE + timedelta(minutes=1)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.failure_code == "predecessor-not-idle"
    finally:
        connection.close()


async def test_R7_a_restart_after_the_reset_does_not_time_the_adoption_out(
    tmp_path: Path,
) -> None:
    """A pass that starts after a held reset reads the restart table with the same clock: the
    adoption wait runs from the reset, so a restart inside it is no timeout."""
    from remote_agents.application.rollover import ADOPTION_PATIENCE

    clock = [NOW]
    until: dict[str, datetime | None] = {"at": None}
    holder: dict[str, SessionId | None] = {"successor": None}
    limit = _limited(until, clock, session=lambda: holder["successor"])
    connection, rollovers, rollover_pass, terminal, again = await _ready_pass(
        tmp_path, clock, limit
    )
    try:
        for _ in range(4):
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            if row.state is RolloverState.ADOPTING:
                break
        holder["successor"] = row.successor_session_id
        until["at"] = row.updated_at + timedelta(hours=5)
        clock[0] = row.updated_at + ADOPTION_PATIENCE + timedelta(minutes=1)
        await rollover_pass.run_once()

        clock[0] = until["at"] + ADOPTION_PATIENCE - timedelta(minutes=1)
        await again().run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code)
        from remote_agents.domain.rollover import RecoveryAction

        restarts = [
            e.detail
            for e in await rollovers.events(row.id)
            if (e.detail or "").startswith("restart:")
        ]
        assert restarts == [f"restart: {RecoveryAction.WAIT.value}"], restarts
    finally:
        connection.close()


def _real_failed(tmp_path: Path, session: str, code: str, plan: str):
    """The `failed` envelope the staged-planning writer publishes for `code`, as this side's
    file reader reads it back -- None when the reader rejects the file."""
    import os
    import shlex
    import subprocess
    import sys

    from remote_agents.adapters.workflow.handoff_envelopes import FileHandoffEnvelopes

    checkout = os.environ.get("RA_STAGED_PLANNING", "")
    if not checkout:
        pytest.skip("RA_STAGED_PLANNING is unset: no checkout to run the writer")
    script = (
        Path(checkout)
        / "plugins/claude/planning/skills/executing-plans/scripts/handoff-envelope.py"
    )
    root = tmp_path / "writer-root"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
    stub = tmp_path / "id-stub"
    stub.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(session)}\n")
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "PLANNING_HANDOFF_ROOT"}
    env["PLANNING_SUPERVISOR_ID_CMD"] = shlex.join([str(stub), "session-id"])
    result = subprocess.run(
        [sys.executable, str(script), "fail", "--root", str(root), "--handoff-id", HANDOFF]
        + ["--code", code, "--plan", plan],
        capture_output=True,
        text=True,
        env=env,
        cwd=root,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (root / ".claude" / "handoffs" / f"{HANDOFF}.failed.json").is_file()
    return next(
        (e for e in FileHandoffEnvelopes().events(root) if e.event is HandoffEvent.FAILED), None
    )


async def test_R6_refused_accept_fails_at_once(tmp_path: Path) -> None:
    """2026-12-10 12:33: the successor's `accept` was refused `state-ownership`; the writer
    now publishes that refusal, and the rollover ends on it within one pass, not 30 minutes
    later as `adoption-timeout`."""
    connection, _, rollovers, envelopes, rollover_pass, predecessor, row, _ = await _adopting(
        tmp_path, {"now": "main"}
    )
    try:
        failed = _real_failed(
            tmp_path, str(row.successor_session_id), "state-ownership", "/abs/plan.md"
        )
        assert failed is not None, "the reader rejected the writer's state-ownership envelope"
        envelopes.files.append(failed)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "state-ownership", (row.failure_code, row.failure_detail)
    finally:
        connection.close()


@pytest.mark.parametrize("broken", ["hangs", "raises"])
async def test_R7_a_limit_read_that_hangs_or_raises_holds_nothing(
    tmp_path: Path, broken: str
) -> None:
    """A wedged or failing limits read is bounded: the pass goes on and launches as it would
    with no reader, never blocked behind it."""

    async def limit(profile_id, session_id):
        if broken == "hangs":
            await asyncio.Event().wait()
        raise RuntimeError("limits read failed")

    clock = [NOW]
    connection, rollovers, rollover_pass, _, _ = await _ready_pass(
        tmp_path, clock, limit, limit_read_timeout=0.05
    )
    try:
        for _ in range(4):
            await asyncio.wait_for(rollover_pass.run_once(), 5)
            (row,) = rollovers._select("1 = 1", ())
            if row.state is RolloverState.ADOPTING:
                break
        assert row.state is RolloverState.ADOPTING, (row.state, row.failure_code)
        assert await _hold_notes(rollovers, row) == []
    finally:
        connection.close()


async def test_R7_a_hold_the_rollover_moved_past_leaves_the_row(tmp_path: Path) -> None:
    """A hold noted in HANDOFF_READY whose reading went quiet before its reset: the launch
    goes ahead, and the adopting row no longer says it waits for the limit."""
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.application.session_views import rollover_marks, rollover_note
    from remote_agents.domain.models import SessionState

    clock = [NOW]
    until: dict[str, datetime | None] = {"at": NOW + timedelta(hours=2)}
    connection, rollovers, rollover_pass, _, _ = await _ready_pass(
        tmp_path, clock, _limited(until, clock)
    )
    try:
        await rollover_pass.run_once()
        until["at"] = None
        for _ in range(4):
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            if row.state is RolloverState.ADOPTING:
                break
        assert row.state is RolloverState.ADOPTING
        records = list(await SQLiteSessionStore(connection).list([SessionState.RUNNING]))
        marks = await rollover_marks(RolloverBook(rollovers), records, now=clock[0])
        notes = [rollover_note(mark) or "" for mark in marks.values()]
        assert not any("limit reset" in note for note in notes), notes
    finally:
        connection.close()


async def test_R2_a_refusal_keeps_its_code_over_a_changed_branch(tmp_path: Path) -> None:
    """A successor that refused and then left the branch: the rollover ends with its own
    code, not a `branch-mismatch` a re-check would put over it."""
    branches = {"now": "main"}
    connection, _, rollovers, envelopes, rollover_pass, _, row, _ = await _adopting(
        tmp_path, branches
    )
    try:
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.FAILED,
                HANDOFF,
                str(row.successor_session_id),
                NOW,
                "/abs/plan.md",
                "state-ownership",
            )
        )
        branches["now"] = "feature-next"
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.FAILED
        assert row.failure_code == "state-ownership", row.failure_code
    finally:
        connection.close()


async def test_R2_an_accept_written_during_the_branch_read_still_wins(tmp_path: Path) -> None:
    """The successor accepts and switches branch between the pass's envelope read and its
    git read: the accept read after the refusal still counts."""

    class Racing(dict):
        """Reads `main` until armed; armed, the read itself lands the successor's accept."""

        land = None

        def __getitem__(self, key):
            if self.land is None:
                return "main"
            self.land()
            return "feature-next"

    branches = Racing()
    connection, _, rollovers, envelopes, rollover_pass, _, row, _ = await _adopting(
        tmp_path, branches
    )
    try:
        successor = str(row.successor_session_id)
        branches.land = lambda: envelopes.files.append(
            HandoffEnvelope(HandoffEvent.ACCEPTED, HANDOFF, successor, NOW, "/abs/plan.md", None)
        )
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.failure_code is None, (row.failure_code, row.failure_detail)
    finally:
        connection.close()


# -- R10: an owner stop races an open rollover ---------------------------------------------

R10_REQUESTED = datetime(2026, 11, 27, 12, 23, 45, tzinfo=UTC)
R10_STOPPED = R10_REQUESTED + timedelta(seconds=19)


async def _owner_stop(service: SessionService, book, session: SessionId, how: str):
    """The press both surfaces make: the shared dispatch, with the book they hold."""
    from remote_agents.application.session_actions import FORCE, GRACEFUL
    from remote_agents.application.stops import execute_stop

    async def read():
        return await service._store.get(session)

    return await execute_stop(
        GRACEFUL if how == "Stop" else FORCE,
        session,
        sessions=service,
        read_record=read,
        rollovers=book,
    )


@pytest.mark.parametrize("how", ["Stop", "Force stop"])
async def test_R10_owner_stop_cancels_rollover(tmp_path: Path, how: str) -> None:
    """2026-11-27 12:23: "Rollover now" at 12:23:45, its request written to the agent at
    12:23:49, the owner's Stop at 12:24:08, and the pass then failed the rollover
    `predecessor-gone`. The owner's stop cancels the open rollover first, by name."""
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.domain.models import SessionState

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        clock = [R10_REQUESTED]
        book = RolloverBook(rollovers, rollable=frozenset({CLAUDE}), now=lambda: clock[0])
        terminal = IdleTerminal()
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
        assert await book.request(predecessor.session_id, project_id=PROJECT, profile_id=CLAUDE)
        rollover_pass = _pass(rollovers, Envelopes(), service, terminal, clock)
        await rollover_pass.run_once()

        clock[0] = R10_STOPPED
        outcome = await _owner_stop(service, book, predecessor.session_id, how)
        assert outcome.dispatched and outcome.rollover_cancelled, outcome
        clock[0] += timedelta(seconds=12)
        await rollover_pass.run_once()

        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.CANCELLED, (row.state, row.failure_code)
        assert row.failure_code is None
        details = [event.detail for event in await rollovers.events(row.id)]
        assert "owner stopped the session" in details, details
        stopped = next(
            s for s in await service.list_sessions() if s.session_id == predecessor.session_id
        )
        assert stopped.state is not SessionState.RUNNING, "the stop still ran"
    finally:
        connection.close()


R11_READY = datetime(2026, 12, 13, 17, 32, 3, tzinfo=UTC)
R11_REPUBLISHED = datetime(2026, 12, 13, 17, 59, 11, tzinfo=UTC)


class _SwitchOn:
    async def read(self) -> bool:
        return True

    async def write(self, value: bool) -> None:
        return None


async def _r11_rig(tmp_path: Path):
    """A v1 rollover from the predecessor's own root, as 2026-12-13 17:32: `ready` at 17:32:03,
    a predecessor whose pane never reads idle, and the owner's book both surfaces press."""
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.application.rollover_destinations import RolloverDestinations

    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    rollovers = SQLiteRolloverStore(connection)
    terminal = SwitchTerminal()
    terminal.idle = False
    service = SessionService(store, terminal)
    predecessor = (await service.launch(LaunchCommand(PROJECT, CLAUDE, "source"))).record
    envelopes = Envelopes()
    ready = HandoffEnvelope(
        HandoffEvent.READY, HANDOFF, str(predecessor.session_id), R11_READY, "/abs/plan.md", None
    )
    envelopes.files.append(ready)

    async def branch(root: Path) -> str:
        return "main"

    clock = [R11_READY]
    rollover_pass = _pass(
        rollovers,
        envelopes,
        service,
        terminal,
        clock,
        destinations=RolloverDestinations({PROJECT: ROOT}, branch),
    )
    book = RolloverBook(rollovers, rollable=frozenset({CLAUDE}), now=lambda: clock[0])
    return (
        connection,
        service,
        rollovers,
        envelopes,
        rollover_pass,
        predecessor,
        terminal,
        book,
        clock,
        ready,
    )


async def _passes_until(rollover_pass, rollovers, clock, states, *, step=timedelta(minutes=1)):
    for _ in range(60):
        await rollover_pass.run_once()
        rows = rollovers._select("1 = 1", ())
        if rows and rows[-1].state in states:
            return rows[-1]
        clock[0] += step
    raise AssertionError(f"never reached {states}: {rows}")


async def test_R11_retry_unspent_handoff(tmp_path: Path) -> None:
    """2026-12-13 17:32: no successor ever started, so nobody answered the handoff. Its `ready`
    survives the failure and a re-publish of it, and one press runs it again for the same id."""
    from remote_agents.application.session_actions import RETRY_ROLLOVER, rollover_outcome

    (
        _c,
        service,
        rollovers,
        envelopes,
        rollover_pass,
        predecessor,
        terminal,
        book,
        clock,
        ready,
    ) = await _r11_rig(tmp_path)
    failed = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.FAILED})
    assert (failed.failure_code, failed.successor_session_id) == ("predecessor-not-idle", None)
    assert ready in envelopes.files, "an unspent handoff's ready survives its failure"

    # 17:59:11: the owner re-published the same file; the service deleted it within 15 s.
    clock[0] = R11_REPUBLISHED
    envelopes.files = [ready]
    for _ in range(3):
        await rollover_pass.run_once()
        clock[0] += timedelta(seconds=5)
    assert ready in envelopes.files, "a re-published unspent ready is never deleted"
    assert [r.state for r in rollovers._select("1 = 1", ())] == [RolloverState.FAILED]

    record = await service._store.get(predecessor.session_id)
    assert RETRY_ROLLOVER in await book.offered(record, _SwitchOn())
    said = await book.press(RETRY_ROLLOVER, record, _SwitchOn())
    assert said == rollover_outcome(RETRY_ROLLOVER, done=True)

    terminal.idle = True
    row = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.ADOPTING})
    assert row.handoff_id == HANDOFF and row.id == failed.id
    successors = [
        s for s in await service.list_sessions() if s.session_id != predecessor.session_id
    ]
    assert [s.session_id for s in successors] == [row.successor_session_id], "one successor"
    done = await _accepted(rollovers, envelopes, rollover_pass, row)
    assert done.state is RolloverState.COMPLETED, (done.state, done.failure_code)


@pytest.mark.parametrize("outcome", ["accepted", "failed"])
async def test_R11_a_spent_handoff_offers_no_retry_and_says_so(
    tmp_path: Path, outcome: str
) -> None:
    """The writer allows one outcome per id, so a handoff any session answered is spent: no
    retry, its envelopes go as before, and the row names the code."""
    from remote_agents.application.session_actions import RETRY_ROLLOVER
    from remote_agents.application.session_views import rollover_marks, rollover_note

    (
        _c,
        service,
        rollovers,
        envelopes,
        rollover_pass,
        predecessor,
        terminal,
        book,
        clock,
        ready,
    ) = await _r11_rig(tmp_path)
    terminal.idle = True
    row = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.ADOPTING})
    if outcome == "failed":
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.FAILED,
                HANDOFF,
                str(row.successor_session_id),
                clock[0],
                "/abs/plan.md",
                "plan-missing",
            )
        )
        code = "plan-missing"
    else:
        # Another session took the id first: this rollover times out, and the id is spent.
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.ACCEPTED, HANDOFF, "elsewhere", clock[0], "/abs/plan.md", None
            )
        )
        code = "accepted"
    failed = await _passes_until(
        rollover_pass, rollovers, clock, {RolloverState.FAILED}, step=timedelta(minutes=5)
    )

    record = await service._store.get(predecessor.session_id)
    assert RETRY_ROLLOVER not in await book.offered(record, _SwitchOn()), "red if it is offered"
    assert not [e for e in envelopes.files if e.handoff_id == HANDOFF], "spent envelopes go"
    marks = await rollover_marks(book, [record])
    note = rollover_note(marks[str(record.session_id)]) or ""
    assert f"handoff spent: {code}" in note, (failed.failure_code, note)


async def test_R11_a_later_handoff_of_a_held_session_waits_for_the_owner(tmp_path: Path) -> None:
    """The session a failed rollover holds writes a later `ready` (this session, 2026-12-19
    20:20:47). It used to vanish after 5 minutes; it now waits, the row says so, and Rollover
    now starts it at once."""
    from remote_agents.application.session_actions import RETRY_ROLLOVER, ROLLOVER
    from remote_agents.application.session_views import rollover_marks, rollover_note

    (
        _c,
        service,
        rollovers,
        envelopes,
        rollover_pass,
        predecessor,
        terminal,
        book,
        clock,
        ready,
    ) = await _r11_rig(tmp_path)
    failed = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.FAILED})
    later = HandoffEnvelope(
        HandoffEvent.READY,
        "h-feedfacefeedfacefeed",
        str(predecessor.session_id),
        clock[0] + timedelta(minutes=1),
        "/abs/plan.md",
        None,
    )
    clock[0] += timedelta(minutes=1)
    envelopes.files.append(later)
    for _ in range(4):
        await rollover_pass.run_once()
        clock[0] += timedelta(minutes=5)

    assert later in envelopes.files, "a held session's later ready waits for the owner"
    assert ready not in envelopes.files, "the older handoff it supersedes goes"
    assert [r.state for r in rollovers._select("1 = 1", ())] == [RolloverState.FAILED]
    record = await service._store.get(predecessor.session_id)
    offered = await book.offered(record, _SwitchOn())
    assert RETRY_ROLLOVER not in offered and ROLLOVER in offered, offered
    note = rollover_note((await rollover_marks(book, [record]))[str(record.session_id)]) or ""
    assert "a later handoff waits" in note, note

    await book.press(ROLLOVER, record, _SwitchOn())
    terminal.idle = True
    row = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.ADOPTING})
    assert row.handoff_id == later.handoff_id and row.id != failed.id


async def _timed_out(tmp_path: Path):
    """The R11 rig run to `adoption-timeout`: a successor launched, typed, and never answered
    within ADOPTION_PATIENCE -- it is not stopped, so it may still answer later."""
    from remote_agents.application.rollover import ADOPTION_PATIENCE

    rig = await _r11_rig(tmp_path)
    _c, service, rollovers, envelopes, rollover_pass, predecessor, terminal, book, clock, ready = (
        rig
    )
    terminal.idle = True
    row = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.ADOPTING})
    clock[0] = row.updated_at + ADOPTION_PATIENCE + timedelta(minutes=1)
    failed = await _passes_until(rollover_pass, rollovers, clock, {RolloverState.FAILED})
    assert failed.failure_code == "adoption-timeout", failed
    assert ready in envelopes.files, "nobody answered yet: kept"
    return rig, row.successor_session_id


async def test_R11_an_answer_after_the_failure_spends_the_kept_handoff(tmp_path: Path) -> None:
    """Review C1: the timed-out successor accepts late. The id is spent from then on: the pass
    notes it, its envelopes go, and Retry rollover is no longer offered."""
    from remote_agents.application.session_actions import RETRY_ROLLOVER
    from remote_agents.application.session_views import rollover_marks, rollover_note

    rig, late = await _timed_out(tmp_path)
    _c, service, rollovers, envelopes, rollover_pass, predecessor, terminal, book, clock, _r = rig
    envelopes.files.append(
        HandoffEnvelope(HandoffEvent.ACCEPTED, HANDOFF, str(late), clock[0], "/abs/plan.md", None)
    )
    await rollover_pass.run_once()

    record = await service._store.get(predecessor.session_id)
    assert RETRY_ROLLOVER not in await book.offered(record, _SwitchOn()), "red if offered"
    assert not [e for e in envelopes.files if e.handoff_id == HANDOFF], "spent envelopes go"
    note = rollover_note((await rollover_marks(book, [record]))[str(record.session_id)]) or ""
    assert "handoff spent: accepted" in note, note


async def test_R11_a_retry_pressed_before_the_pass_saw_a_late_answer_launches_nothing(
    tmp_path: Path,
) -> None:
    """Review C1, the press's window: the late `accepted` lands and the owner presses Retry
    before the pass reads it. The retried attempt fails before any launch, naming the earlier
    successor, and the id is spent: one successor ever, never two on one plan."""
    from remote_agents.application.session_actions import RETRY_ROLLOVER

    rig, late = await _timed_out(tmp_path)
    _c, service, rollovers, envelopes, rollover_pass, predecessor, terminal, book, clock, _r = rig
    record = await service._store.get(predecessor.session_id)
    envelopes.files.append(
        HandoffEnvelope(HandoffEvent.ACCEPTED, HANDOFF, str(late), clock[0], "/abs/plan.md", None)
    )
    await book.press(RETRY_ROLLOVER, record, _SwitchOn())
    before = len(await service.list_sessions())
    for _ in range(3):
        await rollover_pass.run_once()
        clock[0] += timedelta(minutes=1)

    [row] = rollovers._select("1 = 1", ())
    assert (row.state, row.failure_code) == (RolloverState.FAILED, "successor-unknown"), row
    assert len(await service.list_sessions()) == before, "red if a second successor launched"
    assert RETRY_ROLLOVER not in await book.offered(record, _SwitchOn())


async def test_R11_a_republished_ready_of_a_spent_handoff_is_not_kept(tmp_path: Path) -> None:
    """Review I2: after the id is spent, a re-published copy of its `ready` goes like any
    finished handoff's, and the history gains no "kept" line."""
    from remote_agents.ports.rollover_store import HANDOFF_KEPT

    rig, late = await _timed_out(tmp_path)
    _c, service, rollovers, envelopes, rollover_pass, predecessor, terminal, book, clock, ready = (
        rig
    )
    envelopes.files.append(
        HandoffEnvelope(HandoffEvent.ACCEPTED, HANDOFF, str(late), clock[0], "/abs/plan.md", None)
    )
    await rollover_pass.run_once()
    [row] = rollovers._select("1 = 1", ())
    kept_before = [e for e in await rollovers.events(row.id) if e.detail == HANDOFF_KEPT]

    envelopes.files.append(
        HandoffEnvelope(
            HandoffEvent.READY, HANDOFF, ready.managed_session_id, clock[0], "/abs/plan.md", None
        )
    )
    for _ in range(3):
        await rollover_pass.run_once()
        clock[0] += timedelta(seconds=5)
    assert not [e for e in envelopes.files if e.handoff_id == HANDOFF], "red if it is kept"
    kept_after = [e for e in await rollovers.events(row.id) if e.detail == HANDOFF_KEPT]
    assert kept_after == kept_before, "no kept note after the id is spent"


async def test_R11_rollover_now_never_takes_a_stale_ready_written_before_it_asked(
    tmp_path: Path,
) -> None:
    """Review I3: the owner's request lifts the 5-minute freshness only for a `ready` written
    after the asking, or the later handoff the row told them waits. An hours-old leftover is
    still discarded, not adopted."""
    from remote_agents.application.session_actions import ROLLOVER

    rig = await _r11_rig(tmp_path)
    _c, service, rollovers, envelopes, rollover_pass, predecessor, terminal, book, clock, ready = (
        rig
    )
    envelopes.files.clear()
    record = await service._store.get(predecessor.session_id)
    await book.press(ROLLOVER, record, _SwitchOn())
    stale = HandoffEnvelope(
        HandoffEvent.READY,
        "h-5ca1ab1e5ca1ab1e5ca1",
        str(predecessor.session_id),
        clock[0] - timedelta(hours=3),
        "/abs/plan.md",
        None,
    )
    envelopes.files.append(stale)
    terminal.idle = True
    await rollover_pass.run_once()

    assert stale not in envelopes.files, "red if the leftover is kept for the request"
    assert [(r.state, r.handoff_id) for r in rollovers._select("1 = 1", ())] == [
        (RolloverState.REQUESTED, None)
    ]


async def test_R13_a_codex_successor_adopts_only_its_own_thread_turn(tmp_path: Path) -> None:
    """BL-169: a predecessor's late turn filed under the successor by the folder fallback
    must not adopt the note rollover; the successor's own bound thread does."""
    import io
    import json

    from remote_agents.adapters.agents.activity_spool import spool_agent_event
    from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
    from remote_agents.adapters.agents.hook_licences import hook_licence
    from remote_agents.adapters.agents.thread_binding import consume_nonce, mint_nonce
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.adapters.workflow.handoff_notes import FileHandoffNotes
    from remote_agents.application.activity import drain_activity
    from remote_agents.domain.models import SessionState
    from remote_agents.domain.rollover import RolloverKind
    from remote_agents.ports.agent_activity import ActivityKind

    codex = ProfileId("codex")
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        recorded = SQLiteActivityStore(connection)
        terminal = IdleTerminal()
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, codex, "source"))).record
        root = tmp_path / "checkout"
        root.mkdir()
        clock = [NOW]
        activity = tmp_path / "activity"
        activity.mkdir(mode=0o700)
        notes = FileHandoffNotes()

        async def finished_turn(session_id: SessionId, since: datetime) -> bool:
            return await recorded.finished_turn_since(str(session_id), since)

        rollover_pass = _pass(
            rollovers,
            Envelopes(),
            service,
            terminal,
            clock,
            templates={codex: adopt_templates()[codex]},
            root=root,
            note_rollable=frozenset({codex}),
            notes=notes,
            finished_turn=finished_turn,
        )
        asked = await rollovers.request(
            predecessor.session_id,
            project_id=PROJECT,
            profile_id=codex,
            at=clock[0],
            kind=RolloverKind.NOTE,
        )
        assert asked is not None
        await rollover_pass.run_once()
        note = notes.note_path(root, asked.id)
        assert note is not None
        note.write_bytes(b"# Handoff\nNext: finish it.\n")
        await rollover_pass.run_once()
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, row
        successor = row.successor_session_id
        assert successor is not None

        workspace = tmp_path / "works"
        workspace.mkdir()
        write_roster(
            roster_path(activity, "codex"),
            (RosterEntry(str(successor), str(workspace.resolve()), clock[0]),),
        )

        def codex_stop(thread: str, at: datetime) -> None:
            payload = {
                "hook_event_name": "Stop",
                "session_id": thread,
                "cwd": str(workspace),
                "last_assistant_message": "finished",
            }
            assert (
                spool_agent_event(
                    io.BytesIO(json.dumps(payload).encode("utf-8")),
                    activity_directory=activity,
                    environment={},
                    licence=lambda: hook_licence("codex"),
                    hook_name="codex",
                    now=lambda: at,
                )
                == 0
            )

        clock[0] += timedelta(seconds=5)
        codex_stop("01a1360a-d366-7913-abdc-27aa12faf338", clock[0])
        (late,) = drain_activity(activity)
        assert late.kind is ActivityKind.COMPLETED and late.exact is False
        await recorded.append(late)
        clock[0] += timedelta(seconds=5)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.ADOPTING, "red if the fallback-filed turn adopts"
        kept = {record.session_id: record for record in await store.list()}
        assert kept[predecessor.session_id].state is SessionState.RUNNING

        own = "01a1360a-d366-7913-abdc-27aa12faf339"
        assert (
            consume_nonce(activity, str(successor), mint_nonce(activity, str(successor)), own)
            is None
        )
        clock[0] += timedelta(seconds=5)
        codex_stop(own, clock[0])
        (bound,) = drain_activity(activity)
        assert bound.exact is True
        await recorded.append(bound)
        await rollover_pass.run_once()
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.COMPLETED, row
        assert (await store.get(predecessor.session_id)).state is SessionState.ENDED
    finally:
        connection.close()


async def test_R14_a_successor_stopped_in_its_first_seconds_is_adopted_after_the_lift(
    tmp_path: Path,
) -> None:
    """2026-12-29, project anon-pack: started 09:56:05, typed its adopt command at 09:56:10,
    stopped by its limit at 09:56:19 -- ahead of the watch's first look, so the stop was never
    recorded -- held to the reset at 14:24 and failed `adoption-timeout` at 14:54:31. The owner's
    own "Resume" at 15:00 finished it. Replayed with the service's own watch, classifier, stop
    store, lift pass and rollover pass over stand-in panes and one clock.

    Beside it a session of no rollover stops on the same limit: it is nudged, so the silence
    towards the successor is the rollover's doing and not a lift pass that did nothing."""
    from remote_agents.adapters.agents.codex.limit_screen import LIMIT_SCREEN
    from remote_agents.adapters.agents.registry import profile_reported_kinds
    from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
    from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
    from remote_agents.application.limit_lifts import LimitLiftWatcher
    from remote_agents.application.limit_resume import NUDGE, LimitResume
    from remote_agents.application.limit_stops import (
        LimitScreenWatcher,
        LimitStopClassifier,
        limit_reset_reader,
    )
    from remote_agents.composition.service import resumed_by_its_rollover
    from remote_agents.domain.models import SessionState
    from remote_agents.ports.agent_activity import ActivityKind
    from remote_agents.ports.agent_usage import AgentLimits, UsageWindow

    # The day is the host's own next one: the sessions' lifecycle rows carry the real time, and
    # a stop older than one of them is not this life's.
    day = (datetime.now(UTC) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)

    def at(hour: int, minute: int, second: int = 0) -> datetime:
        return day + timedelta(hours=hour, minutes=minute, seconds=second)

    codex, reset = ProfileId("codex"), at(14, 24)
    clock = [at(9, 56, 5)]
    panes = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "codex"
    idle_screen = (panes / "idle_0158.txt").read_text(encoding="utf-8")
    composer = next(line for line in idle_screen.split("\n") if line.startswith("›"))
    retry = reset.astimezone().strftime("%b %-d, %Y %-I:%M %p")
    stopped = idle_screen.replace(
        composer,
        "■ You’ve hit your usage limit. Upgrade to Plus to continue using Codex"
        f" (https://chatgpt.com/explore/plus), or try again at {retry}.\n\n{composer}",
        1,
    )

    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        store = SQLiteSessionStore(connection)
        rollovers = SQLiteRolloverStore(connection)
        recorded, stops = SQLiteActivityStore(connection), SQLiteLimitStopStore(connection)
        terminal = IdleTerminal()
        service = SessionService(store, terminal)
        predecessor = (await service.launch(LaunchCommand(PROJECT, codex, "source"))).record
        bystander = (await service.launch(LaunchCommand(PROJECT, codex, "other"))).record
        envelopes = Envelopes()
        envelopes.files.append(
            HandoffEnvelope(
                HandoffEvent.READY,
                HANDOFF,
                str(predecessor.session_id),
                clock[0],
                "/abs/plan.md",
                None,
            )
        )
        screens: dict[SessionId, str] = {}
        typed: list[tuple[SessionId, str]] = []

        async def send(session: SessionId, text: str) -> PromptDelivery:
            typed.append((session, text))
            if clock[0] < reset:
                screens[session] = stopped  # the limit is the agent's only answer
            elif HANDOFF in text:
                envelopes.files.append(
                    HandoffEnvelope(
                        HandoffEvent.ACCEPTED, HANDOFF, str(session), clock[0], "/abs/plan.md", None
                    )
                )
            return PromptDelivery(PromptOutcome.SENT)

        async def capture(session: SessionId) -> str:
            return screens.get(session, idle_screen)

        async def limits() -> tuple[AgentLimits, ...]:
            # The account's own reading, full from the moment the successor met it.
            spent = bool(screens) and clock[0] < reset
            used, ends = (100.0, reset) if spent else (4.0, reset + timedelta(hours=5))
            return (AgentLimits(codex, (UsageWindow("5h", used, ends),), observed_at=clock[0]),)

        async def yes(*_ignored) -> bool:
            return True

        watch = LimitScreenWatcher(
            store,
            capture,
            {"codex": LIMIT_SCREEN},
            reported=profile_reported_kinds(),
            history=recorded,
            now=lambda: clock[0],
        )
        classifier = LimitStopClassifier(
            store, limits, {"codex": LIMIT_SCREEN}, now=lambda: clock[0]
        )
        lifts = LimitLiftWatcher(
            store,
            stops,
            limits,
            yes,
            resume=LimitResume(send=send, enabled=yes, settled=yes, amend=yes),
            resumed_elsewhere=resumed_by_its_rollover(rollovers, yes),
            now=lambda: clock[0],
        )
        rollover_pass = _pass(
            rollovers,
            envelopes,
            service,
            terminal,
            clock,
            limit=limit_reset_reader(limits, stops, now=lambda: clock[0]),
            templates={codex: adopt_templates()[codex]},
            sender=send,
        )

        async def tick(moment: datetime):
            """What `serve` runs every half minute."""
            clock[0] = moment
            for activity in await classifier.classified(await watch.poll()):
                await recorded.append(activity)
            await lifts.pass_once()
            await rollover_pass.run_once()
            (row,) = rollovers._select("1 = 1", ())
            return row

        row = await tick(at(9, 56, 5))
        successor = row.successor_session_id
        assert row.state is RolloverState.ADOPTING and successor is not None, row
        screens[bystander.session_id] = idle_screen
        ((first_to, adopt),) = typed
        assert first_to == successor and HANDOFF in adopt

        await tick(at(9, 56, 35))
        assert await recorded.newest_kind(str(successor)) is ActivityKind.LIMIT_REACHED
        (undecided,) = await stops.unresolved([str(successor)])
        assert undecided.hit.resets_at == reset

        screens[bystander.session_id] = stopped
        for moment in (at(9, 57, 5), at(10, 30), at(12, 0), at(14, 23, 45)):
            row = await tick(moment)
            assert row.state is RolloverState.ADOPTING, (moment, row.failure_code)
        assert len(await _hold_notes(rollovers, row)) == 1
        assert len(typed) == 1, "nothing is typed behind the limit"

        for moment in (at(14, 24, 15), at(14, 24, 45), at(14, 25, 15), at(14, 25, 45)):
            row = await tick(moment)

        assert [text for to, text in typed if to == successor] == [adopt, adopt]
        assert [text for to, text in typed if to == bystander.session_id] == [NUDGE]
        assert row.state is RolloverState.COMPLETED, (row.state, row.failure_code)
        stopped_record = await store.get(predecessor.session_id)
        assert stopped_record is not None and stopped_record.state is SessionState.ENDED
        assert await stops.unresolved([str(successor)]) == ()
    finally:
        connection.close()
