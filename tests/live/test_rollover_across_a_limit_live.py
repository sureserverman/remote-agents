"""Live drill: a rollover whose successor meets its usage limit completes after the lift.

The incident of 2026-12-29 on a real tmux pane. Real: the server and its panes, the launch, the
SQLite stores, the limit-screen watch reading the pane, the classifier, the lift pass, the
rollover pass, the guarded send, the graceful stop, and the service's own periodic loops, which
do all the typing here but the two cues that set the scene.

**What is not real is the agent.** Each pane runs a stub under the Codex profile that draws the
measured Codex composer (`tests/fixtures/panes/codex/idle_0158.txt`) and limit sentence. Typed
its adopt command, it answers with the limit; typed it again, it writes `accepted`. The limits
reader reads the window full from that moment until a reset a few seconds later, and the lift then
waits out its real grace minute, so the drill takes about 90 s.

A third session, of no rollover, stops on the same limit and is sent "carry on": the lift pass
was at work, and its silence towards the successor is the rule.

**Not opt-in**: it starts no agent program and spends no quota. It skips only when tmux is
missing. Boundaries: a `remote-agents-test-*` socket that is killed, and a scratch directory.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from owned_sockets import owned_socket
from owner_channels import RecordingChannel

from remote_agents.adapters.agents.codex import descriptor as codex_descriptor
from remote_agents.adapters.agents.registry import (
    adopt_templates,
    profile_composers,
    profile_limit_screens,
    profile_reported_kinds,
    provider_descriptors,
)
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import (
    AsyncTmuxRunner,
    LaunchProfile,
    TerminalWaits,
    TmuxTerminal,
)
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.limit_lifts import LimitLiftWatcher
from remote_agents.application.limit_resume import NUDGE, LimitResume
from remote_agents.application.limit_stops import (
    LimitScreenWatcher,
    LimitStopClassifier,
    limit_reset_reader,
)
from remote_agents.application.owner_channel import OwnerChannels
from remote_agents.application.services import SessionService
from remote_agents.composition.service import (
    ServiceComposition,
    _roll_over_periodically,
    _watch_activity_periodically,
    _watch_limit_stops_periodically,
    build_rollover_pass,
    resumed_by_its_rollover,
)
from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionState
from remote_agents.domain.profiles import closed_profiles
from remote_agents.domain.rollover import TERMINAL, RolloverState
from remote_agents.ports.agent_usage import AgentLimits, UsageWindow
from remote_agents.ports.rollover_store import TYPED_AGAIN, Rollover
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE
from remote_agents.ports.terminal import PromptOutcome

PROJECT = ProjectId("qualification")
CODEX = ProfileId("codex")
HANDOFF = "h-0123456789abcdef0123"
ADOPT = f"$planning:executing-plans --adopt-handoff {HANDOFF}"
_IDLE = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "codex" / "idle_0158.txt"
_PASS_SECONDS = 1.0
_RESET_AFTER = timedelta(seconds=8)

#: Arguments: the handoff id, the folder of submitted lines (one file a session), the file whose
#: birth says the limit was met, and the model and hint lines of the measured idle screen.
_STUB = r"""
import json, os, sys, time, tty
from pathlib import Path

HANDOFF, typed, met = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
model, hint = sys.argv[4], sys.argv[5]
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
log, adopts = ["READY"], 0


def envelope(event, suffix):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff", "version": 1, "event": event, "handoff_id": HANDOFF,
        "managed_session_id": me, "plan": "/work/plan.md",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def stop_on_the_limit():
    log.append("")
    log.append("■ You’ve hit your usage limit. Upgrade to Pro for more usage.")
    met.touch()


def draw(draft):
    rows = log[-12:] + ["", "› " + (draft or "Ask Codex to do anything"), "", model]
    rows += [] if draft else [hint]
    # Codex cuts its own lines to the pane; one that wrapped would not read as its composer.
    width = os.get_terminal_size(0).columns
    rows = [row if len(row) < width else row[: width - 2] + "…" for row in rows]
    os.write(1, ("\033[2J\033[H" + "\r\n".join(rows)).encode())


tty.setraw(0)
draft = ""
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    for key in data:
        if key in "\r\n":
            line, draft = draft, ""
            if not line:
                continue
            with (typed / me).open("a", encoding="utf-8") as lines:
                lines.write(line + "\n")
            log.append("• Heard: " + line)
            if line == "handoff":
                envelope("HANDOFF_READY", "ready")
            elif line == "work":
                stop_on_the_limit()
            elif line == "$planning:executing-plans --adopt-handoff " + HANDOFF:
                adopts += 1
                if adopts == 1:
                    stop_on_the_limit()
                else:
                    envelope("HANDOFF_ACCEPTED", "accepted")
            elif line == "/exit":
                sys.exit(0)
        elif key == "\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
def test_a_successor_stopped_by_its_limit_is_typed_again_and_adopts(tmp_path: Path) -> None:
    asyncio.run(_drill(tmp_path))


async def _drill(tmp_path: Path) -> None:
    project, typed, met = tmp_path / "project", tmp_path / "typed", tmp_path / "limit-met"
    typed.mkdir()
    _repository(project)
    stub = tmp_path / "stub_codex.py"
    stub.write_text(_STUB, encoding="utf-8")
    model, hint = _IDLE.read_text(encoding="utf-8").rstrip("\n").split("\n")[-2:]
    (codex,) = (profile for profile in closed_profiles() if profile.profile_id == CODEX)
    socket = owned_socket()
    terminal = TmuxTerminal(
        TmuxGateway(
            socket,
            AsyncTmuxRunner(),
            intent_directory=tmp_path / "intents",
            key_lock_directory=tmp_path / "locks",
        ),
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            CODEX: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(stub), HANDOFF, str(typed), str(met), model, hint),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
                codex.graceful_keys,
            )
        },
        composers=profile_composers((codex_descriptor(),)),
        waits=TerminalWaits(prompt_settle=0.5, prompt_bound=20.0),
    )
    connection = open_database(tmp_path / "state.sqlite3", migrations=MIGRATIONS)
    store = SQLiteSessionStore(connection)
    stops, rollovers = SQLiteLimitStopStore(connection), SQLiteRolloverStore(connection)
    sessions = SessionService(store, terminal)

    async def yes(*_ignored) -> bool:
        return True

    async def limits() -> tuple[AgentLimits, ...]:
        if not met.exists():
            return ()
        reset = datetime.fromtimestamp(first_met(), UTC) + _RESET_AFTER
        return (AgentLimits(CODEX, (UsageWindow("5h", 100, reset),), observed_at=_now()),)

    instants: list[float] = []

    def first_met() -> float:
        if not instants:
            instants.append(met.stat().st_mtime)
        return instants[0]

    def heard(session: SessionId) -> list[str]:
        lines = typed / str(session)
        return lines.read_text(encoding="utf-8").splitlines() if lines.exists() else []

    def row() -> Rollover | None:
        rows = rollovers._select("1 = 1", ())  # noqa: SLF001
        return rows[0] if rows else None

    screens = profile_limit_screens(provider_descriptors())
    composition = ServiceComposition(
        OwnerChannels((RecordingChannel(name="chat"),)),
        terminal,
        None,  # type: ignore[arg-type]
        None,
        None,
        SQLiteActivityStore(connection),
        limit_classifier=LimitStopClassifier(store, limits, screens),
        limit_screen_watcher=LimitScreenWatcher(
            store,
            terminal.capture,
            screens,
            reported=profile_reported_kinds(),
            history=SQLiteActivityStore(connection),
        ),
        limit_lift_watcher=LimitLiftWatcher(
            store,
            stops,
            limits,
            yes,
            resume=LimitResume(send=terminal.send_prompt, enabled=yes, settled=yes, amend=yes),
            resumed_elsewhere=resumed_by_its_rollover(rollovers, yes),
        ),
        rollover_pass=build_rollover_pass(
            connection=connection,
            sessions=sessions,
            terminal=terminal,
            enabled=yes,
            project_paths={PROJECT: project},
            adopt_templates=adopt_templates(),
            limit_reset=limit_reset_reader(limits, stops),
            limit_lifted_at=stops.last_lifted_at,
        ),
    )
    loops: list[asyncio.Task] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, CODEX, "old"))).record
        bystander = (await sessions.launch(LaunchCommand(PROJECT, CODEX, "other"))).record
        await _cue(terminal, predecessor.session_id, "handoff")
        loops = [
            asyncio.create_task(loop(composition, _PASS_SECONDS))
            for loop in (
                _watch_activity_periodically,
                _watch_limit_stops_periodically,
                _roll_over_periodically,
            )
        ]

        await _until(met.exists, 40, "no successor was typed its adopt command")
        await _cue(terminal, bystander.session_id, "work")
        adopting = row()
        assert adopting is not None and adopting.successor_session_id is not None
        successor = adopting.successor_session_id
        await _until(
            lambda: _stops(connection) == {str(successor), str(bystander.session_id)},
            20,
            "the limit stops were not both recorded",
        )
        await asyncio.sleep(_RESET_AFTER.total_seconds())
        held = row()
        assert held is not None and held.state is RolloverState.ADOPTING, held
        assert heard(successor) == [ADOPT], "nothing is typed behind the limit"

        def over() -> bool:
            now = row()
            return now is not None and now.state in TERMINAL

        await _until(over, 120, "the rollover never ended")
        await _until(lambda: NUDGE in heard(bystander.session_id), 30, "the lift pass was idle")
        await asyncio.sleep(4 * _PASS_SECONDS)

        ended = row()
        assert ended is not None and ended.state is RolloverState.COMPLETED, (
            ended,
            [event.detail for event in await rollovers.events(ended.id)] if ended else None,
        )
        assert heard(successor) == [ADOPT, ADOPT], "twice, and no carry on"
        assert heard(bystander.session_id) == ["work", NUDGE]
        details = [event.detail for event in await rollovers.events(ended.id)]
        assert details.count(TYPED_AGAIN) == 1, details
        stopped = await store.get(predecessor.session_id)
        assert stopped is not None and stopped.state is SessionState.ENDED
        assert heard(predecessor.session_id) == ["handoff", "/exit"]
    finally:
        for task in loops:
            task.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        subprocess.run(
            ["tmux", "-L", socket, "kill-server"], capture_output=True, timeout=30, check=False
        )
        connection.close()


def _now() -> datetime:
    return datetime.now(UTC)


def _repository(root: Path) -> None:
    root.mkdir()
    identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
    for arguments in (
        ("init", "-q", "--template=", "--initial-branch=main"),
        (*identity, "commit", "-q", "--allow-empty", "-m", "Fixture"),
    ):
        subprocess.run(["git", "-C", str(root), *arguments], check=True, timeout=30)


async def _cue(terminal: TmuxTerminal, session: SessionId, text: str) -> None:
    delivery = None
    for _ in range(50):
        delivery = await terminal.send_prompt(session, text)
        if delivery.outcome is PromptOutcome.SENT:
            return
        await asyncio.sleep(0.2)
    pytest.fail(f"the cue {text!r} was not typed: {delivery}")


def _stops(connection) -> set[str]:
    rows = connection.execute(
        "SELECT session_id FROM agent_activity WHERE kind = 'limit_reached'"
    ).fetchall()
    assert len(rows) == len(set(rows)), "one stop a session"
    return {session for (session,) in rows}


async def _until(condition, seconds: float, why: str) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        await asyncio.sleep(0.25)
    pytest.fail(why)
