"""A lost tmux server, on a real socket: `serve` brings each session back once, in its conversation.

Task 3.3 of the restart-resume plan (DEC-127). Two harmless fake-agent sessions run on an isolated
tmux server, one of them mid-turn. `serve` starts and stops once with nothing lost, the server is
killed, and `serve` starts again over the real SQLite stores, the real `SessionService` and the
real `TmuxTerminal`: the snapshot, the reconcile, the resume launch, the guarded send's idle
check, the paste and the `Enter` are all the production ones. The fake agent draws a one-line
composer (a rule, then `❯ `) and echoes each line it is given as `GOT: <line>`, so the nudge is
read off the resumed pane's own screen. Run alone: real-tmux tests fail spuriously beside
another uv/pytest.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from owned_sockets import owned_socket
from owner_channels import channels_over, served

from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.telegram.restart_notifications import restart_message
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_resume_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.application.interrupted_resume import ResumeReport
from remote_agents.application.limit_resume import NUDGE
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.services import SessionService
from remote_agents.composition.service import (
    ServiceComposition,
    _serve_with_reconciliation,
    build_restart_resume,
)
from remote_agents.config import TelegramSecrets
from remote_agents.domain.conversations import ProfileResumeCapability, ProviderConversationId
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import ProfileDefinition
from remote_agents.ports.provider_descriptor import ComposerScreen, ProviderDescriptor

_SECRETS = TelegramSecrets("token", 7, 11)
PROJECT = ProjectId("opaque-editor")
PROFILE = ProfileId("fake")
PROJECT_B = ProjectId("b" * 24)
#: Resumed through the real OpenCode argv (`--session <id>`), over the same fake agent.
OPENCODE = ProfileId("opencode")

#: The agent draws its composer this long after its readiness marker -- which is when the resume
#: returns -- so the first try of the nudge meets a screen with no composer on it yet.
BOOT_DELAY = 1.0

#: How long `serve` is kept polling while the pass resumes and nudges. The nudge retries every
#: 3 s and the composer is up after `BOOT_DELAY`, so it lands well inside this.
PASS_BUDGET = 30.0

_AGENT = f"""
import time
print("READY", flush=True)
time.sleep({BOOT_DELAY})
while True:
    print("─" * 24, flush=True)
    try:
        line = input("❯ ")
    except EOFError:
        break
    print("GOT: " + line, flush=True)
"""

_COMPOSER = ComposerScreen(composer=r"^─{10,}\n❯ ?(?P<draft>[^\n]*)\Z")


class Rig:
    def __init__(self, tmp_path: Path, *, socket: str | None = None) -> None:
        self.root = tmp_path
        agent = tmp_path / "fake_agent.py"
        agent.write_text(_AGENT, encoding="utf-8")
        opencode = tmp_path / "fake_opencode"
        opencode.write_text(f"#!{sys.executable}\n{_AGENT}", encoding="utf-8")
        opencode.chmod(0o755)
        # The curated definition; only the executable it resolves to is the fake agent.
        opencode_definition = ProfileDefinition(
            OPENCODE, "opencode", ("opencode",), ("--version",), ("C-c",)
        )
        self.intents = tmp_path / "intents"
        # Fixed by a caller that rebuilds this rig in another process over the same server.
        self.socket = socket or owned_socket()
        gateway = TmuxGateway(self.socket, AsyncTmuxRunner(), intent_directory=self.intents)
        environment = {"PATH": os.environ["PATH"]}

        def resume_profile(
            _session: SessionId, source: ProviderConversationId, _server=None
        ) -> LaunchProfile:
            return LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), "--resume", source.value),
                environment,
                "READY",
            )

        def opencode_resume(
            session: SessionId, source: ProviderConversationId, server=None
        ) -> LaunchProfile:
            return build_resume_profile(
                opencode_definition, opencode, session, source, environment, server=server
            )

        launch = LaunchProfile(sys.executable, (sys.executable, str(agent)), environment, "READY")
        self.project_b = tmp_path / "project-b"
        self.project_b.mkdir(exist_ok=True)
        self.terminal = TmuxTerminal(
            gateway,
            {PROJECT: tmp_path, PROJECT_B: self.project_b},
            {PROFILE: launch, OPENCODE: launch},
            startup_timeout=10.0,
            resume_profile_factories={PROFILE: resume_profile, OPENCODE: opencode_resume},
            composers={
                "fake": ProviderDescriptor(PROFILE, "F", "Fake", composer=_COMPOSER),
                "opencode": ProviderDescriptor(OPENCODE, "O", "OpenCode", composer=_COMPOSER),
            },
        )
        self.connection = open_database(tmp_path / "sessions.sqlite3")
        self.store = SQLiteSessionStore(self.connection)
        self.worktrees = SQLiteWorktreeStore(self.connection)
        self.outcomes = SQLiteInterruptedResumes(self.connection)
        self.locks = SessionLocks()
        activity = tmp_path / "activity"
        activity.mkdir(exist_ok=True)
        self.markers = FileTurnMarkers(activity)
        self.marks = FileConversationMarks(activity)
        self.started = FileStartedMarks(activity)
        self.switch = True
        self.notices: list[tuple[tuple[ResumeReport, ...], int]] = []
        self.passes = 0
        #: Whether a session's work survives, as its provider's control would answer.
        self.working: dict[str, bool | None] = {}

    async def launched(
        self, sequence: int, profile: ProfileId = PROFILE, project: ProjectId = PROJECT
    ) -> SessionRecord:
        """A fake-agent session launched on the real server, then reconciled to RUNNING."""
        session_id = SessionId.new()
        await self.store.save(
            SessionRecord(
                session_id,
                project,
                profile,
                SessionDisplayIdentity(str(PROJECT), str(profile), "regular", sequence),
                SessionState.STARTING,
                datetime.now(UTC),
            )
        )
        assert (await self.terminal.launch(session_id, project, profile)).live
        await ReconciliationService(self.store, settle_after=timedelta(0)).reconcile(
            await self.terminal.managed_observations()
        )
        record = await self.store.get(session_id)
        assert record is not None and record.state is SessionState.RUNNING
        return record

    def composition(self) -> ServiceComposition:
        """A fresh process's composition. The locks are new each time: a `serve` that stopped
        drained its own, and a restarted process never inherits that shut gate."""
        self.locks = locks = SessionLocks()
        sessions = SessionService(self.store, self.terminal, locks=locks, worktrees=self.worktrees)

        async def enabled() -> bool:
            return self.switch

        async def capabilities() -> tuple[ProfileResumeCapability, ...]:
            return (
                ProfileResumeCapability(PROFILE, True, True),
                ProfileResumeCapability(OPENCODE, True, True),
            )

        async def notify(reports: tuple[ResumeReport, ...], unchecked: int) -> None:
            self.notices.append((reports, unchecked))

        restart = build_restart_resume(
            store=self.store,
            terminal=self.terminal,
            turn_markers=self.markers,
            conversation_marks=self.marks,
            started_marks=self.started,
            rollovers=SQLiteRolloverStore(self.connection),
            capabilities=capabilities,
            outcomes=self.outcomes,
            resume=sessions.resume,
            folder_of=self.worktrees.folder_for,
            enabled=enabled,
            notify=notify,
            stopping=lambda: locks.draining,
            working=self.working_for,
        )
        run = restart.resume.run

        async def counted(snapshot):
            try:
                return await run(snapshot)
            finally:
                self.passes += 1

        object.__setattr__(restart.resume, "run", counted)
        return ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            self.terminal,
            ReconciliationService(self.store, locks=locks),
            restart_resume=restart,
            drain=locks.drain,
        )

    async def working_for(self, session_id: SessionId) -> bool | None:
        """This session's surviving work; unset means "the fake agent says nothing runs"."""
        return self.working.get(str(session_id), False)

    async def serve(self, until: Callable[[], bool], *, budget: float = PASS_BUDGET) -> None:
        """One `serve` run, polling until `until()` holds or `budget` runs out, then stopping."""

        async def poll(secrets: TelegramSecrets, boundary: PrivateBotBoundary) -> None:
            deadline = asyncio.get_running_loop().time() + budget
            while not until() and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.1)

        await _serve_with_reconciliation(served(self.composition(), poll, secrets=_SECRETS), 3600)

    async def kill_server(self) -> None:
        """Kill the server and wait until it is gone, as it is once a reboot has finished.

        `kill-server` returns before the server has exited, and a `list-sessions` in that moment
        answers "server exited unexpectedly", which the gateway does not read as absent -- so
        a start that raced it would see an unreadable server and resume nothing (DEC-127)."""
        try:
            await AsyncTmuxRunner().run("tmux", "-L", self.socket, "kill-server")
        except RuntimeError:
            pass  # no server to kill
        for _ in range(50):
            try:
                if await self.terminal.server_started_at() is None:
                    return
            except RuntimeError:
                pass
            await asyncio.sleep(0.1)
        raise AssertionError("the tmux server did not go away")

    async def running(self) -> list[SessionRecord]:
        return [
            record for record in await self.store.list() if record.state is SessionState.RUNNING
        ]

    def intent(self, session_id: SessionId) -> str:
        return (self.intents / f"{session_id}.json").read_text(encoding="utf-8")


@pytest.fixture
async def rig(tmp_path: Path):
    rig = Rig(tmp_path)
    try:
        yield rig
    finally:
        rig.connection.close()
        await rig.kill_server()


async def _screen_settled(rig: Rig, session_id: SessionId, expected: str) -> str:
    screen = ""
    for _ in range(50):
        screen = await rig.terminal.capture(session_id)
        if expected in screen:
            return screen
        await asyncio.sleep(0.1)
    return screen


async def test_a_killed_server_resumes_each_session_once_and_nudges_the_mid_turn_one(
    rig: Rig,
) -> None:
    idle = await rig.launched(1)
    mid_turn = await rig.launched(2)
    rig.marks.record(str(idle.session_id), "conv-idle")
    rig.marks.record(str(mid_turn.session_id), "conv-mid-turn")

    # A service-only restart first: the panes are alive, so nothing is lost and nothing is said.
    await rig.serve(until=lambda: rig.passes == 1)
    assert rig.passes == 1, "the pass judged the start; a silent run proves nothing"
    assert rig.notices == []
    assert await rig.outcomes.outcomes() == {}
    assert {record.session_id for record in await rig.running()} == {
        idle.session_id,
        mid_turn.session_id,
    }

    # A turn starts in one of them, and the server goes with every pane on it.
    rig.markers.start(str(mid_turn.session_id), owner="fake")
    await rig.kill_server()

    await rig.serve(until=lambda: bool(rig.notices))

    assert rig.passes == 2
    running = await rig.running()
    sources = sorted(str(record.resume_source_id) for record in running)
    assert sources == ["conv-idle", "conv-mid-turn"], "one session per conversation, no more"
    resumed = {record.resume_source_id: record for record in running}
    listed = {observation.session_id for observation in await rig.terminal.managed_observations()}
    assert {record.session_id for record in resumed.values()} <= listed
    assert '"--resume", "conv-idle"' in rig.intent(resumed["conv-idle"].session_id)
    assert '"--resume", "conv-mid-turn"' in rig.intent(resumed["conv-mid-turn"].session_id)
    for lost in (idle, mid_turn):
        ended = await rig.store.get(lost.session_id)
        assert ended is not None and ended.state is SessionState.ENDED

    nudged = await _screen_settled(rig, resumed["conv-mid-turn"].session_id, f"GOT: {NUDGE}")
    assert nudged.count(f"GOT: {NUDGE}") == 1, nudged
    await asyncio.sleep(0.5)
    assert "GOT:" not in await rig.terminal.capture(resumed["conv-idle"].session_id)

    ((reports, unchecked),) = rig.notices
    assert unchecked == 0
    assert {report.record.session_id for report in reports} == {
        idle.session_id,
        mid_turn.session_id,
    }
    assert all(report.outcome.startswith("resumed:") for report in reports), reports
    assert "; not nudged:" not in "".join(report.outcome for report in reports)
    notice = restart_message(reports, unchecked=unchecked, project_name=str)
    assert notice.startswith("♻️ <b>Resumed 2 sessions after restart</b>"), notice
    outcomes = await rig.outcomes.outcomes()
    assert set(outcomes.values()) == {
        f"resumed:{resumed['conv-idle'].session_id}",
        f"resumed:{resumed['conv-mid-turn'].session_id}",
    }

    # A third start over the same store, the resumed panes alive: a restart never acts twice.
    await rig.serve(until=lambda: rig.passes == 3)
    assert rig.passes == 3
    again = await rig.running()
    assert {record.session_id for record in again} == {r.session_id for r in running}
    assert await rig.outcomes.outcomes() == outcomes
    assert len(rig.notices) == 1
    screen = await rig.terminal.capture(resumed["conv-mid-turn"].session_id)
    assert screen.count(f"GOT: {NUDGE}") == 1, screen


async def test_with_the_switch_off_a_killed_server_brings_nothing_back(rig: Rig) -> None:
    first = await rig.launched(1)
    second = await rig.launched(2)
    rig.marks.record(str(first.session_id), "conv-first")
    rig.marks.record(str(second.session_id), "conv-second")
    rig.markers.start(str(first.session_id), owner="fake")
    await rig.kill_server()
    rig.switch = False

    # Nothing to wait for, so the run is given a fixed second to do anything it would.
    await rig.serve(until=lambda: rig.passes > 0, budget=1.0)

    assert await rig.running() == []
    assert rig.notices == [] and rig.passes == 0
    assert await rig.outcomes.outcomes() == {}
    assert await rig.terminal.server_started_at() is None, "nothing was launched"


async def test_a_killed_server_resumes_an_opencode_session_by_its_own_id(rig: Rig) -> None:
    """The mark the OpenCode plugin leaves on `session.idle` brings the session back with
    `opencode --session <id>` (BL-134): it is not skipped as `no-conversation`."""
    lost = await rig.launched(1, profile=OPENCODE)
    rig.marks.record(str(lost.session_id), "ses_01e2eOPENCODE")
    await rig.kill_server()

    await rig.serve(until=lambda: bool(rig.notices))

    ((reports, _unchecked),) = rig.notices
    (report,) = reports
    assert report.outcome.startswith("resumed:"), report
    (resumed,) = await rig.running()
    assert resumed.profile_id == OPENCODE
    assert '"--session", "ses_01e2eOPENCODE"' in rig.intent(resumed.session_id)


async def test_a_second_project_keeps_its_surviving_work_while_the_first_is_resumed(rig) -> None:
    """Two projects, two outcomes: one turn was cut off, the other never stopped.

    The composed pass is rebuilt over the same stores, as a restarted `serve` is; the busy
    session keeps its conversation, its mark and its work, and nothing is typed into it.
    """
    project_a = await rig.launched(1)
    project_b = await rig.launched(2, project=PROJECT_B)
    rig.markers.start(str(project_a.session_id), owner="fake")
    rig.markers.start(str(project_b.session_id), owner="fake")
    rig.marks.record(str(project_a.session_id), "conv-a")
    rig.marks.record(str(project_b.session_id), "conv-b")
    await rig.kill_server()

    # A is idle in its agent's server; B's turn is still running there.
    rig.working[str(project_a.session_id)] = False
    rig.working[str(project_b.session_id)] = True

    await rig.serve(until=lambda: len(rig.notices) == 1)

    ((reports, _unchecked),) = rig.notices
    by_source = {report.record.session_id: report for report in reports}
    a_report = next(r for r in reports if r.record.project_id == PROJECT)
    b_report = next(r for r in reports if r.record.project_id == PROJECT_B)
    assert a_report.outcome.startswith("resumed:") and "not nudged" not in a_report.outcome
    assert b_report.outcome.endswith("not nudged:work survived")
    assert b_report.record.session_id in by_source
    assert b_report.new_session_id is not None, "the busy session was still reattached"
    successor_b = await rig.store.get(b_report.new_session_id)
    assert successor_b is not None and successor_b.resume_source_id == "conv-b", (
        "the surviving work keeps its conversation"
    )


_CHILD = """\
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, os.environ["RA_E2E_DIR"])
sys.path.insert(0, str(Path(os.environ["RA_E2E_DIR"]).parent / "support"))
from test_terminal_restart_resume import Rig
from remote_agents.adapters.agents.registry import program_table
from remote_agents.domain.cli_generation import declare_programs

# A fresh interpreter, as a restarted `serve` is: it declares the program table as every
# composition root does, before the terminal and the store read it (BL-151).
declare_programs(program_table())

async def main() -> None:
    rig = Rig(Path(os.environ["RA_ROOT"]), socket=os.environ["RA_SOCKET"])
    for key, value in json.loads(os.environ["RA_WORKING"]).items():
        rig.working[key] = None if value is None else bool(value)
    await rig.serve(until=lambda: bool(rig.notices))
    ((reports, _unchecked),) = rig.notices
    print(
        json.dumps(
            [
                {
                    "session": str(report.record.session_id),
                    "project": str(report.record.project_id),
                    "outcome": report.outcome,
                    "successor": None
                    if report.new_session_id is None
                    else str(report.new_session_id),
                }
                for report in reports
            ]
        )
    )

asyncio.run(main())
"""


async def test_two_projects_restart_in_a_fresh_process(rig) -> None:
    """The gate's composed case, with the backend rebuilt in another interpreter.

    A resumes and is nudged; B's turn is still running in its own server, so B is reattached
    and not typed into. The stores and the tmux server are the only things the two processes
    share -- which is exactly the boundary a restarted `serve` crosses.
    """
    project_a = await rig.launched(1)
    project_b = await rig.launched(2, project=PROJECT_B)
    rig.markers.start(str(project_a.session_id), owner="fake")
    rig.markers.start(str(project_b.session_id), owner="fake")
    rig.marks.record(str(project_a.session_id), "conv-a")
    rig.marks.record(str(project_b.session_id), "conv-b")
    await rig.kill_server()

    working = {
        str(project_a.session_id): False,
        str(project_b.session_id): True,
    }
    environment = {
        **os.environ,
        "RA_ROOT": str(rig.root),
        "RA_SOCKET": rig.socket,
        "RA_E2E_DIR": str(Path(__file__).resolve().parent),
        "RA_WORKING": json.dumps(working),
    }
    finished = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _CHILD,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await finished.communicate()

    assert finished.returncode == 0, stderr.decode()
    reports = json.loads(stdout.decode().strip().splitlines()[-1])
    by_project = {report["project"]: report for report in reports}
    assert by_project[str(PROJECT)]["outcome"].startswith("resumed:")
    assert "not nudged" not in by_project[str(PROJECT)]["outcome"]
    assert by_project[str(PROJECT_B)]["outcome"].endswith("not nudged:work survived")
    successor_b = await rig.store.get(SessionId.parse(by_project[str(PROJECT_B)]["successor"]))
    assert successor_b is not None and successor_b.resume_source_id == "conv-b"
