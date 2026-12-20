"""Opt-in live acceptance for the Cursor -> Grok Build switch (grok-build-migration Task 5.1).

One journey, through the service's own composition, on a disposable copy of the owner's
install that `tests/live/grok_migration_sandbox.sh` mounts over `~` (the only destination this
harness runs against: `REMOTE_AGENTS_GROK_MIGRATION_DESTINATION=fixture`, checked against the
marker the script writes, so it can never switch the owner's own aliases):

1. **Legacy before.** `cursor-agent` runs legacy Cursor; a session L launches, is recorded as
   `cursor`, and one short turn completes through the legacy hook.
2. **The switch.** The real `cursor-agent update --channel grok`; every alias then says `grok`.
3. **Mixed generations.** A session G launches on Grok and is recorded as `grok`; L keeps
   running its own program.
4. **Canary.** G is given a long turn, a follow-up is queued, G's one parent completion
   releases it once into G; nothing of either is typed into L.
5. **Restart.** The private tmux server is killed. A fresh `serve` resumes G with `--resume
   <its mark>`, confirmed by Grok's own record; L, which has no Grok conversation, is skipped.
6. **Rollback.** The real `cursor-agent update --channel cursor`; a fresh session runs legacy
   Cursor again and completes a turn.

Each row is written to `REMOTE_AGENTS_GROK_MIGRATION_RESULTS` (JSON), passed or failed with its
detail, for the Stage 5 gate's matrix. A row is never skipped: one that did not run says so.

**What is real.** The legacy CLI and its updater, the Grok build the updater installs, the
owner's two logins (bound read-only by the script, DEC-145), the native hooks, tmux, and the
composition `_private_boundary` builds: launch, relay, drain, restart pass with its Grok
confirmation. **Stood in:** Telegram (the notice and completions go to lists the test reads;
no second poller on the owner's token), and the state directory (temporary). **Quota:** three
short turns and one long one, on the owner's account.

**Opt-in**, as every live acceptance test: `REMOTE_AGENTS_LIVE_ACCEPTANCE=1`. Once asked for, a
missing prerequisite FAILS, naming it -- never a skip.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from owner_channels import channels_over, recording_channels, served

from live.test_restart_resume_live import (
    _answer_trust,
    _diagnosis,
    _key,
    _Process,
    _until_gone,
)
from remote_agents.adapters.agents.cursor.generation import CURSOR as CURSOR_PROGRAM
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import (
    install_agent_hooks,
    profile_resume_checks,
    profiles_with_finished_events,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import open_database, open_ui_database
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.store_split import ui_database_path
from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.activity import drain_activity
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.interrupted_resume import resume_checks
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.application.session_folders import SessionFolders
from remote_agents.composition.service import (
    ReconciliationService,
    ServiceComposition,
    _retry_waiting_messages,
    _serve_with_reconciliation,
    build_restart_resume,
)
from remote_agents.config import TelegramSecrets, load_config, read_resume_interrupted
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.domain.trust import TrustState
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.production import ProductionPaths

CURSOR = ProfileId("cursor-agent")
MARKER = ".ra-grok-migration-fixture"
_SHORT = "Reply with only the word ok. Use no tools."
_LONG = (
    "Write the integers from 1 to 1500 separated by single spaces, with no other text. "
    "Use no tools."
)
_FOLLOW_UP = "migration-follow-up: reply with only the word ack"
_STARTUP_SECONDS = 120.0
#: What legacy Cursor's `--version` prints (`2026.12.04-3564be9`); Grok prints `grok 2.0.15 (…)`.
_LEGACY_VERSION = re.compile(r"20\d{2}\.\d{2}\.\d{2}-[0-9a-f]+")
_TURN_SECONDS = 240.0
_SWITCH_SECONDS = 600.0


def _blocked(reason: str) -> None:
    pytest.fail(f"BLOCKED: {reason}", pytrace=False)


def _prerequisites() -> Path:
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1":
        pytest.skip(
            "BLOCKED: not asked for; run tests/live/grok_migration_sandbox.sh, which sets "
            "REMOTE_AGENTS_LIVE_ACCEPTANCE=1 inside a disposable install"
        )
    destination = os.environ.get("REMOTE_AGENTS_GROK_MIGRATION_DESTINATION")
    if destination != "fixture":
        _blocked(
            "REMOTE_AGENTS_GROK_MIGRATION_DESTINATION must name the destination: `fixture` "
            "(the disposable install of grok_migration_sandbox.sh). The owner's own aliases "
            "are switched only by the operator, at the approved cutover."
        )
    home = Path.home()
    if not (home / MARKER).is_file():
        _blocked(f"{home} is not a disposable install (no {MARKER}); refusing to switch it")
    for needed in ("tmux", "git", "script"):
        if shutil.which(needed) is None:
            _blocked(f"executable_missing: {needed}")
    if shutil.which("cursor-agent") is None:
        _blocked("executable_missing: cursor-agent")
    for login in (home / ".config" / "cursor" / "auth.json", home / ".grok" / "auth.json"):
        if not login.is_file() or login.stat().st_size == 0:
            _blocked(f"login missing: {login} (the script binds the owner's read-only)")
    results = os.environ.get("REMOTE_AGENTS_GROK_MIGRATION_RESULTS")
    if not results:
        _blocked("REMOTE_AGENTS_GROK_MIGRATION_RESULTS must name the results file")
    return Path(results)


def _alias_version() -> str:
    found = subprocess.run(
        ["cursor-agent", "--version"], capture_output=True, text=True, timeout=30, check=False
    )
    return found.stdout.strip().splitlines()[0] if found.stdout.strip() else ""


def _switch(channel: str) -> tuple[int, str]:
    """The operator's own command, on a terminal (`script` gives it one), as typed."""
    done = subprocess.run(
        ["script", "-qec", f"cursor-agent update --channel {channel}", "/dev/null"],
        capture_output=True,
        text=True,
        timeout=_SWITCH_SECONDS,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    words = [line.strip() for line in done.stdout.splitlines() if line.strip()]
    return done.returncode, (words[-1] if words else "")


def _paths(root: Path, repo: Path) -> ProductionPaths:
    paths = ProductionPaths.for_home(root)
    paths.ensure_directories(include_unit_directory=False)
    (root / "dev").mkdir(exist_ok=True)
    registry = root / "registry.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "projects": [
                    {
                        "path": str(repo),
                        "name": "grok-migration-fixture",
                        "area": "live",
                        "enabled": True,
                        "added": str(date.today()),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    paths.config_path.write_text(
        "\n".join(
            (
                "[paths]",
                f"dev_root = {json.dumps(str(root / 'dev'))}",
                f"registry_path = {json.dumps(str(registry))}",
                f"database_path = {json.dumps(str(paths.database_path))}",
                "",
                "[limits]",
                "max_label_length = 40",
                "project_page_size = 10",
                "activity_poll_seconds = 30",
                "",
            )
        ),
        encoding="utf-8",
    )
    spool = paths.activity_directory
    home = Path.home()
    install_agent_hooks(
        home / ".cursor" / "hooks.json", provider="cursor", activity_directory=spool
    )
    install_agent_hooks(
        home / ".grok" / "hooks" / "remote-agents.json", provider="grok", activity_directory=spool
    )
    return paths


class _Migration(_Process):
    """`_Process`, with the restart pass wired as `_private_boundary` wires it since Task 4.2
    (Grok's own record confirms a conversation), and the prompt relay with its drain."""

    def __init__(self, config, connection, ui_connection, paths: ProductionPaths) -> None:
        # As `_private_boundary` builds it: Grok's trust answer and composer are chosen by the
        # program each pane was verified to run.
        super().__init__(
            config, connection, paths, generation_of=SQLiteCliGenerations(connection).generation_of
        )
        self.relay = PromptRelay(
            self.terminal,
            SQLiteQueuedPromptStore(ui_connection),
            self.store,
            queues_for=lambda profile: str(profile) in profiles_with_finished_events(),
            turn_markers=FileTurnMarkers(paths.activity_directory),
        )
        self.completions: list[str] = []
        self.drained: list[str] = []
        self.drain_error: str | None = None
        self.announced: list[tuple[SessionId, str]] = []

        async def announce(session_id, result) -> None:
            self.announced.append((session_id, str(result.outcome)))

        self._relay_composition = SimpleNamespace(
            prompt_relay=self.relay,
            relay_rechecks={},
            channels=recording_channels(announce=announce),
        )

    async def drain(self) -> None:
        try:
            while True:
                activities = list(drain_activity(self.paths.activity_directory))
                self.drained.extend(f"{item.session_id}:{item.kind.value}" for item in activities)
                # Kept as text: the store's ids are UUIDs, the hook's are the strings it read.
                self.completions.extend(
                    str(item.session_id)
                    for item in activities
                    if item.kind is ActivityKind.COMPLETED
                )
                await _retry_waiting_messages(self._relay_composition, activities)
                await asyncio.sleep(0.3)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # surfaced by `_diagnosis`, never swallowed
            self.drain_error = repr(error)
            raise

    def composition(self) -> ServiceComposition:
        async def enabled() -> bool:
            path = self.config.path or self.paths.config_path
            return await asyncio.to_thread(read_resume_interrupted, path, when_unsure=False)

        async def notify(reports, unchecked: int) -> None:
            self.notices.append((reports, unchecked))

        restart = build_restart_resume(
            store=self.store,
            terminal=self.terminal,
            turn_markers=FileTurnMarkers(self.paths.activity_directory),
            conversation_marks=FileConversationMarks(self.paths.activity_directory),
            started_marks=FileStartedMarks(self.paths.activity_directory),
            rollovers=SQLiteRolloverStore(self.connection),
            capabilities=self.backend.conversations.capabilities,
            outcomes=SQLiteInterruptedResumes(self.connection),
            resume=self.backend.sessions.resume,
            folder_of=SQLiteWorktreeStore(self.connection).folder_for,
            confirm=resume_checks(
                profile_resume_checks(tuple(self.descriptors.values())),
                SessionFolders(self.projects.paths, None).folder_for,
            ),
            enabled=enabled,
            notify=notify,
            stopping=lambda: self.locks.draining,
            lock_path=self.config.database_path.with_name("restart-resume.lock"),
        )
        return ServiceComposition(
            channels_over(build_private_bot(7, 11)),
            self.terminal,
            ReconciliationService(
                self.store, confirm_ready=self.terminal.confirm_ready, locks=self.locks
            ),
            restart_resume=restart,
            drain=self.locks.drain,
            thread_binder=self.binder,
        )


class _Rows:
    """The matrix rows, written whatever happens."""

    def __init__(self, path: Path, rows: tuple[str, ...]) -> None:
        self.path = path
        self.rows: dict[str, str] = dict.fromkeys(rows, "not run")

    def check(self, row: str, passed: bool, detail: object = "") -> None:
        self.rows[row] = "passed" if passed else f"failed: {detail}"
        self.write()
        assert passed, f"{row}: {detail}"

    def write(self) -> None:
        self.path.write_text(json.dumps(self.rows, indent=2, default=str) + "\n", encoding="utf-8")


ROWS = (
    "legacy: alias runs legacy Cursor before the switch",
    "legacy: launch, guarded trust, recorded generation cursor",
    "legacy: one completion for one short turn",
    "switch: update --channel grok exits 0 and every alias runs Grok",
    "grok: launch, guarded trust, recorded generation grok",
    "mixed: the legacy pane survives the switch on its own program",
    "grok: one parent completion for the canary turn",
    "grok: the queued follow-up is typed once, into its own pane",
    "isolation: nothing of either prompt reaches the legacy pane",
    "restart: Grok resumed with --resume <its mark>, confirmed by Grok's record",
    "restart: the legacy session is skipped, not resumed",
    "rollback: update --channel cursor exits 0 and the alias runs legacy Cursor",
    "rollback: a fresh legacy session completes a turn",
)


async def _frames(socket: Path, seconds: float, into: list[tuple[float, str]]) -> None:
    """Every managed pane's screen, every 30 ms, for the launch's first seconds."""
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        names = subprocess.run(
            ["tmux", "-S", str(socket), "list-panes", "-a", "-F", "#{session_name}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout.split()
        for name in names:
            shown = subprocess.run(
                ["tmux", "-S", str(socket), "capture-pane", "-p", "-t", f"={name}:"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout
            into.append((round(time.monotonic() - started, 2), f"{name}\n{shown}"))
        await asyncio.sleep(0.03)


def _changes(frames: list[tuple[float, str]]) -> str:
    """Each distinct frame once: its time, the start markers it holds, its first lines."""
    lines: list[str] = []
    previous = None
    for at, shown in frames:
        drawn = [line.rstrip() for line in shown.splitlines() if line.strip()]
        if drawn != previous:
            hits = [marker for marker in ("Cursor", "Grok Build", "Trust") if marker in shown]
            lines.append(f"t={at}s {hits} " + " / ".join(item.strip()[:60] for item in drawn[:7]))
            previous = drawn
    return "\n".join(lines)


async def _launch(
    process: _Migration, project, label: str, socket: Path, *, untrusted: bool
) -> tuple[SessionId, str | None]:
    """Launched and running, and anything that contradicts it: a record that says running
    while the pane still asks its trust question, with the frames the launch saw."""
    frames: list[tuple[float, str]] = []
    watcher = asyncio.create_task(_frames(socket, 4.0, frames))
    outcome = await process.backend.sessions.launch(
        LaunchCommand(project, CURSOR, _key(f"grok-migration-{label}"), f"migration-{label}")
    )
    session_id = outcome.record.session_id
    launched_as = outcome.record.state
    if untrusted and launched_as is SessionState.RUNNING:
        # The program has never trusted this folder: a launch recorded running skipped the
        # question, whatever a later read says (DEC-081: a read never sets `untrusted` again).
        await watcher
        return session_id, f"launch recorded RUNNING in an untrusted folder\n{_changes(frames)}"
    answered = False
    started = time.monotonic()
    while True:
        records = await process.backend.sessions.refresh_readiness()
        record = next(item for item in records if item.session_id == session_id)
        if record.state is SessionState.RUNNING:
            break
        if record.state is SessionState.UNTRUSTED:
            await _answer_trust(process, session_id)
            answered = True
        assert time.monotonic() - started < _STARTUP_SECONDS, await _diagnosis(
            process, f"{label} is {record.state}, not running"
        )
        await asyncio.sleep(1.0)
    await watcher
    if untrusted and not answered:
        # The question must have been asked and answered through the product's own guarded
        # path (`_answer_trust`), not merely be absent from the screen now.
        return session_id, f"{label} never stopped on its trust question\n{_changes(frames)}"
    # A launch that did not stop on the question and a pane that still shows it are the same
    # defect seen twice.
    if not answered:
        for _ in range(6):
            if await process.terminal.trust_state(session_id) is TrustState.AWAITING:
                return session_id, (
                    f"launch recorded {launched_as} and RUNNING while the trust question is "
                    f"on screen\n{_changes(frames)}"
                )
            await asyncio.sleep(0.5)
    return session_id, None


async def _drain_diagnosis(process: _Migration, headline: str) -> str:
    spool = sorted(path.name for path in process.paths.activity_directory.glob("*.json"))
    return (
        f"drained: {process.drained}; drain error: {process.drain_error}; spool: {spool}\n"
        + await _diagnosis(process, headline)
    )


async def _completions(process: _Migration, session_id: SessionId, count: int) -> bool:
    started = time.monotonic()
    while time.monotonic() - started < _TURN_SECONDS:
        if process.completions.count(str(session_id)) >= count:
            return True
        await asyncio.sleep(0.5)
    return False


async def _submit(process: _Migration, session_id: SessionId, text: str) -> str:
    """Through the relay, waiting out an agent still settling after its launch. Returns
    `sent` or `queued`, or the last refusal with its reason and the pane's end."""
    started = time.monotonic()
    # An owner types once the input box is drawn. Submitted earlier, a starting pane is
    # "not idle", which the relay rightly queues -- behind a completion that never comes.
    while not await process.terminal.pane_idle(session_id):
        if time.monotonic() - started > _STARTUP_SECONDS:
            return "never idle " + await _diagnosis(process, "pane never idle")
        await asyncio.sleep(1.0)
    seen: list[str] = []
    while True:
        result = await process.relay.submit(session_id, text)
        outcome = str(result.outcome)
        if outcome in ("sent", "queued"):
            return outcome
        said = f"{outcome}:{result.reason}"
        if not seen or seen[-1] != said:
            seen.append(said)
        if time.monotonic() - started > _STARTUP_SECONDS:
            return f"{seen} " + await _diagnosis(process, "relay refused")
        await asyncio.sleep(2.0)


def _scrollback_count(socket: Path, session_id: SessionId, needle: str) -> int:
    shown = subprocess.run(
        [
            "tmux",
            "-S",
            str(socket),
            "capture-pane",
            "-p",
            "-S",
            "-2000",
            "-t",
            f"=ra-{session_id}:",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    # A pane that cannot be read is not a pane that shows nothing: a vanished pane would
    # otherwise pass every "nothing reached it" row.
    assert shown.returncode == 0, f"capture of {session_id} failed: {shown.stderr.strip()}"
    return shown.stdout.count(needle)


@pytest.mark.live_acceptance
async def test_the_switch_keeps_legacy_working_and_drives_grok_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _Rows(_prerequisites(), ROWS)
    rows.write()
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-gm-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    repo = Path(tempfile.mkdtemp(prefix="ra-gm-repo-", dir=Path.home())).resolve()
    subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True, timeout=30)
    connections = []
    drainers: list[asyncio.Task] = []
    try:
        # The disposable `~` itself, as production roots its state at `~`: the Cursor vertical
        # reads Grok's records and resolves the alias under that same home.
        paths = _paths(Path.home(), repo)
        config = load_config(paths.config_path)
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        connections.append(open_ui_database(ui_database_path(paths.database_path)))
        first = _Migration(config, connections[0], connections[1], paths)
        drainers.append(asyncio.create_task(first.drain()))
        project = first.project(repo)
        generations = SQLiteCliGenerations(connections[0])

        # 1. Legacy before the switch.
        version = _alias_version()
        rows.check(ROWS[0], _LEGACY_VERSION.fullmatch(version) is not None, version)
        legacy, contradiction = await _launch(first, project, "legacy", socket, untrusted=True)
        recorded = await generations.generation_of(legacy)
        rows.check(
            ROWS[1],
            recorded == CURSOR_PROGRAM and contradiction is None,
            contradiction or recorded,
        )
        sent = await _submit(first, legacy, _SHORT)
        rows.check(ROWS[2], sent == "sent", sent)
        done = await _completions(first, legacy, 1)
        rows.check(ROWS[2], done, await _drain_diagnosis(first, "no legacy completion"))

        # 2. The switch, as the operator types it.
        code, said = _switch("grok")
        version = _alias_version()
        rows.check(ROWS[3], code == 0 and version.startswith("grok"), (code, said, version))

        # 3. A Grok session beside the surviving legacy one.
        grok, contradiction = await _launch(first, project, "grok", socket, untrusted=True)
        recorded = await generations.generation_of(grok)
        rows.check(
            ROWS[4],
            recorded == GROK_PROGRAM and contradiction is None,
            contradiction or recorded,
        )
        legacy_record = await first.store.get(legacy)
        legacy_generation = await generations.generation_of(legacy)
        rows.check(
            ROWS[5],
            legacy_record is not None
            and legacy_record.state is SessionState.RUNNING
            and legacy_generation == CURSOR_PROGRAM,
            (legacy_record, legacy_generation),
        )

        # 4. The canary: a long turn, a queued follow-up, one completion releases it once.
        before = first.completions.count(str(grok))
        assert await _submit(first, grok, _LONG) == "sent", await _diagnosis(first, "not sent")
        queued = str((await first.relay.submit(grok, _FOLLOW_UP)).outcome)
        rows.check(
            ROWS[6],
            await _completions(first, grok, before + 1),
            await _drain_diagnosis(first, "no Grok completion"),
        )
        delivered = await _completions(first, grok, before + 2)
        follow_ups = _scrollback_count(socket, grok, _FOLLOW_UP)
        rows.check(
            ROWS[7],
            queued == "queued" and delivered and follow_ups == 1,
            (queued, delivered, follow_ups, first.announced),
        )
        # Read from the legacy pane itself, which must still show its own turn: neither prompt
        # nor the long turn's output may appear there.
        own = _scrollback_count(socket, legacy, _SHORT)
        stray = sum(
            _scrollback_count(socket, legacy, needle)
            for needle in (_FOLLOW_UP, _LONG[:40], "1 2 3 4 5")
        )
        rows.check(ROWS[8], own == 1 and stray == 0, (own, stray))

        # 5. The lost server and a fresh `serve`.
        mark = FileConversationMarks(paths.activity_directory).latest(str(grok))
        subprocess.run(["tmux", "-S", str(socket), "kill-server"], capture_output=True, timeout=30)
        await _until_gone(first)
        for task in drainers:
            task.cancel()
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        connections.append(open_ui_database(ui_database_path(paths.database_path)))
        second = _Migration(config, connections[2], connections[3], paths)

        async def poll(_secrets, _boundary) -> None:
            deadline = time.monotonic() + _TURN_SECONDS
            while not second.notices and time.monotonic() < deadline:
                await asyncio.sleep(1.0)

        await _serve_with_reconciliation(
            served(second.composition(), poll, secrets=TelegramSecrets("token", 7, 11)), 3600
        )
        outcomes = {
            report.record.session_id: report.outcome
            for reports, _unchecked in second.notices
            for report in reports
        }
        records = await second.backend.sessions.list_sessions()
        resumed = [
            record
            for record in records
            if record.profile_id == CURSOR
            and record.state is SessionState.RUNNING
            and record.resume_source_id == mark
        ]
        argv = ""
        if resumed:
            intent = paths.intent_directory / f"{resumed[0].session_id}.json"
            argv = intent.read_text(encoding="utf-8")
        rows.check(
            ROWS[9],
            mark is not None
            and outcomes.get(grok, "").startswith("resumed:")
            and len(resumed) == 1
            and f'"--resume", "{mark}"' in argv,
            (mark, outcomes, [r.session_id for r in resumed]),
        )
        rows.check(
            ROWS[10],
            # Legacy Cursor records no conversation (no mark, no resume source), so this is
            # the one skip it may get; `not-held` is for a Grok conversation Grok lost.
            outcomes.get(legacy) == "skipped:no-conversation"
            and all(record.session_id != legacy for record in resumed),
            outcomes.get(legacy),
        )

        # 6. Rollback.
        code, said = _switch("cursor")
        version = _alias_version()
        rows.check(
            ROWS[11],
            code == 0 and _LEGACY_VERSION.fullmatch(version) is not None,
            (code, said, version),
        )
        # The restarted process has stopped (`serve` returned and drained its locks): the
        # rollback's launch is a third service start, as the operator's would be.
        connections.append(open_database(paths.database_path, migrations=MIGRATIONS))
        connections.append(open_ui_database(ui_database_path(paths.database_path)))
        third = _Migration(config, connections[4], connections[5], paths)
        drainers.append(asyncio.create_task(third.drain()))
        # Legacy Cursor trusted this folder in step 1.
        fresh, contradiction = await _launch(third, project, "rollback", socket, untrusted=False)
        assert contradiction is None, contradiction
        sent = await _submit(third, fresh, _SHORT)
        assert sent == "sent", sent
        rows.check(
            ROWS[12],
            await _completions(third, fresh, 1)
            and await SQLiteCliGenerations(connections[4]).generation_of(fresh) == CURSOR_PROGRAM,
            await _drain_diagnosis(third, "no legacy completion after the rollback"),
        )
    finally:
        rows.write()
        for task in drainers:
            task.cancel()
        with contextlib.suppress(Exception):
            subprocess.run(
                ["tmux", "-S", str(socket), "kill-server"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        for connection in connections:
            with contextlib.suppress(Exception):
                connection.close()
        shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)
