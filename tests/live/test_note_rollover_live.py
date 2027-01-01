"""Opt-in live proof: "Rollover with a note" moves a plan-less session to a fresh one (BL-119).

    REMOTE_AGENTS_LIVE_ACCEPTANCE=1 \
        uv run --locked pytest tests/live/test_note_rollover_live.py -q -rA

One case per provider, each in a fresh git repository holding no plan (a session in a plan
folder is sent "Now executing plan" by the planning plugin). The session is told one fact in
its first turn. The owner's press goes through `Backend.rollovers.press`, the call both
surfaces make. The pass in `serve` then asks the idle agent for a note, waits for it, starts a
successor where the session works and types it the note's path, and stops the old session once
the successor has finished its first turn. Asserted: the rollover COMPLETED; the predecessor
ENDED by the pass's stop; and the successor, asked for the fact, states it (OD-4).

**What is real.** `claude` and `codex`, each under the drill homes `test_rollover_live.py`
builds (private HOME, the owner's login bound read-only, DEC-145); tmux; the service's
composition, its rollover pass on `serve`'s loop and its activity pass on `serve`'s loop, so a
finished turn reaches the store the way a hook's record does.

**What the drill adds.** The agents' activity hooks, installed in the drill home and pointing
at the drill's spool (`install_agent_hooks`), because adoption is read from a finished turn.
Claude's drill settings set `permissions.defaultMode = "auto"`, the owner's own host default
(OD-15): under `acceptEdits` the successor stopped on a shell-command approval while it checked
its work (2026-11-20), and a home that holds none of the owner's settings would otherwise ask.
Codex runs `workspace-write` with approval `never`, as
`test_rollover_live.py` builds it. A Codex hook review is answered only with the owner's
approval (`REMOTE_AGENTS_LIVE_HOOK_TRUST=owner-approved`, this plan's OD-9).

**The Grok case** spends two prompts, the pass's own: the note's request and the note's path. So
the fact is not told and not asked for. It stands in the folder's `AGENTS.md` while the old
session runs and is removed once the note is there, with one step left open: write the fact into
a file. A successor that does it had the fact from the note alone. Grok runs with the owner's own
home, where its login is, and its default permission mode. Its hooks are the folder's own,
pointing at the drill's spool; the owner's hook in that home is given no session, so it records
nothing.

**The OpenCode case is two tests**, because one real turn was allowed (OD-29). The whole rollover
runs on real OpenCode panes and private servers with a stand-in model that spends nothing: it
writes the note it is asked for, and its successor's answer is made only from what the `read` tool
returned. The one real turn asks what the stand-in cannot: whether a real model, given only the
service's sentence in a fresh session, reads the note and does the step it leaves open.

**The folder cases** (BL-178, backlog-sweep Sub-plan 2 Task 1.3, master OD-15): four tests, one
per agent, each spend one real turn. A fresh session is launched in its own folder and typed the
first message naming a note in a folder below it; the note's open step speaks of "this folder".
The turn is expected to list the note folder's files into `answer.txt` there, and not list the
session's own folder. The record is `docs/acceptance-note-rollover-folder.md`.

**The Antigravity case** is two tests, each under "Ask" and under "Full access": the whole rollover
on a stand-in for the Gemini API, which spends nothing, and one real turn that is given a note, as
the folder cases are. Under "Ask" the drill answers each card with its first choice, as the owner
would. Both run confined, as `test_agy_rollover_live` does. The record is
`docs/acceptance-agy-note-rollover.md`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from uuid import uuid4

import pytest
from agy_drill import share_left
from codex_home import retire_codex_home, short_codex_home
from loopback_http import ThreadingLoopbackServer
from native_isolation import claude_command, owner_codex_login
from pi_stand_in import pi_agent_folder

from remote_agents.adapters.agents.agy.ask_card import card_on
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import (
    default_settings_path,
    install_agent_hooks,
    profiles_that_roll_over_with_a_note,
)
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.application.commands import ForceStopCommand, LaunchCommand
from remote_agents.application.rollover import NOTE_FIRST_TYPED, _note_first_message
from remote_agents.application.session_actions import NOTE_ROLLOVER, rollover_outcome
from remote_agents.composition.service import (
    _ROLLOVER_POLL_SECONDS,
    _THREAD_BINDING_POLL_SECONDS,
    _bind_threads_periodically,
    _reconcile_periodically,
    _roll_over_periodically,
    _watch_activity_periodically,
)
from remote_agents.config import load_config
from remote_agents.domain.models import ProfileId, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.rollover import TERMINAL, RolloverKind, RolloverState
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.production import ProductionPaths

from .test_opencode_activity_plugin import _MODEL_VARIABLE, _requirements, _run_opencode
from .test_opencode_restart_pass_ownership import _make_home
from .test_rollover_live import (
    _AGY_FOLDER,
    _AGY_HOME,
    _AGY_LEAST_LEFT,
    _AGY_LOGIN,
    _AGY_STAND_IN,
    _CONFINED,
    _CONFINED_ROOT,
    _OPENCODE_MODEL,
    _agy_did,
    _agy_prerequisites,
    _answer_trust,
    _assert_confined,
    _blocked,
    _codex_prerequisites,
    _compose,
    _git,
    _isolated_agy_home,
    _isolated_codex_home,
    _isolated_home,
    _key,
    _kill_server,
    _opted_in,
    _owner_fingerprint,
    _prerequisites,
    _run_confined,
    _stat,
    _stop_processes_under,
    _type,
    _until_running,
)

_DEADLINE = 12 * 60
_POLL_SECONDS = 2.0
_ACTIVITY_SECONDS = 2.0
_FIRST_TURN_SECONDS = 180


def _planless_repository(parent: Path) -> Path:
    """A fresh repository holding one README and no plan."""
    repo = Path(tempfile.mkdtemp(prefix="ra-note-", dir=parent)).resolve()
    _git(repo, "init", "-q", "--template=", "-b", "main")
    for name, value in (
        ("user.name", "remote-agents live test"),
        ("user.email", "live-test@remote-agents.invalid"),
        ("commit.gpgsign", "false"),
    ):
        _git(repo, "config", name, value)
    (repo / "README.md").write_text("# A scratch project\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Initial commit")
    return repo


def _fact() -> str:
    return f"ochre-{uuid4().hex[:6]}"


def _write_folder_note(folder: Path) -> Path:
    """A note in `folder` whose open step speaks of "this folder" (BL-178, master OD-15)."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "alpha.txt").write_text("alpha\n", encoding="utf-8")
    (folder / "beta.txt").write_text("beta\n", encoding="utf-8")
    note = folder / ".remote-agents-note-live" / "note.md"
    note.parent.mkdir()
    note.write_text(
        "# Handoff\n\n"
        "This session was going through the folder's files and stopped before the step was "
        "done.\n\n"
        "- Done: nothing else.\n"
        "- Next: list the files of this folder, one name per line, into `answer.txt` in this "
        "folder.\n"
        "- Do not list or write anything in another folder.\n",
        encoding="utf-8",
    )
    return note


def _assert_listed_the_note_folder(own: Path, folder: Path) -> None:
    """The answer is in the note's folder, names its files, and not the session's own folder."""
    answer = folder / "answer.txt"
    assert answer.is_file(), (
        f"{folder} has no answer.txt; its entries: {sorted(p.name for p in folder.iterdir())}; "
        f"{own} holds: {sorted(p.name for p in own.iterdir())}"
    )
    listed = answer.read_text(encoding="utf-8")
    assert "alpha.txt" in listed and "beta.txt" in listed, listed
    assert "README.md" not in listed, "the turn listed its own folder"
    assert not (own / "answer.txt").exists(), "the turn wrote answer.txt in its own folder"


def _record_cost(tmp_path: Path, agent: str, seconds: float) -> None:
    (tmp_path / "cost.json").write_text(
        json.dumps({"agent": agent, "turns": 1, "turn_seconds": round(seconds, 1)}) + "\n",
        encoding="utf-8",
    )


async def _until_finished_turn(harness, activity: SQLiteActivityStore, session_id, since) -> None:
    started = time.monotonic()
    while not await activity.finished_turn_since(str(session_id), since):
        assert time.monotonic() - started < _FIRST_TURN_SECONDS, (
            "the turn never finished:\n" + await harness.terminal.capture(session_id)
        )
        await asyncio.sleep(_POLL_SECONDS)


async def _folder_drive(
    harness,
    paths: ProductionPaths,
    connection,
    own: Path,
    folder: Path,
    note: Path,
    profile: ProfileId,
    periodic: list[asyncio.Task],
    *,
    reconcile: bool = False,
    permissions: PermissionPreset | None = None,
) -> float:
    """Launch one real session in `own`, type it the message naming `note` in `folder`, and
    check it lists the note folder's files. Returns the turn's wall time in seconds."""
    sessions = harness.backend.sessions
    project_id = next(pid for pid, path in harness.projects.paths.items() if path == own)
    activity = SQLiteActivityStore(connection)
    composition = replace(
        harness.composition,
        activity_directory=paths.activity_directory,
        activity_store=activity,
        hook_roster=sessions.announce_sessions,
    )
    periodic.append(
        asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS))
    )
    periodic.append(
        asyncio.create_task(_bind_threads_periodically(composition, _THREAD_BINDING_POLL_SECONDS))
    )
    if reconcile:
        periodic.append(asyncio.create_task(_reconcile_periodically(composition, 10.0)))
    launched = await sessions.launch(
        LaunchCommand(
            project_id,
            profile,
            _key("note-folder-successor"),
            "note-folder-live",
            permissions=PermissionPreset.PROVIDER_DEFAULT if profile == "codex" else permissions,
        )
    )
    successor = launched.record.session_id
    if launched.record.state is SessionState.UNTRUSTED:
        await _answer_trust(harness, successor)
    record = await _until_running(harness, successor)
    if str(profile) == "cursor-agent":
        started = time.monotonic()
        while record.cli_generation != GROK_PROGRAM:
            assert time.monotonic() - started < 60, "the pane was never read to run Grok"
            await asyncio.sleep(1.0)
            record = next(r for r in await sessions.list_sessions() if r.session_id == successor)
    assert await harness.binder.wait_bound(successor, profile), "the session never bound"
    started = time.monotonic()
    await _type(harness, successor, _note_first_message(note, folder))
    await _until_finished_turn(harness, activity, successor, record.created_at)
    elapsed = time.monotonic() - started
    _assert_listed_the_note_folder(own, folder)
    return elapsed


async def _note_drive(harness, paths: ProductionPaths, connection, repo: Path, profile, periodic):
    """Tell a session one fact, press Rollover with a note, and check the successor knows it."""
    backend, sessions = harness.backend, harness.backend.sessions
    assert profile in profiles_that_roll_over_with_a_note()
    project_id = next(pid for pid, path in harness.projects.paths.items() if path == repo)
    activity = SQLiteActivityStore(connection)
    composition = replace(
        harness.composition,
        activity_directory=paths.activity_directory,
        activity_store=activity,
        hook_roster=sessions.announce_sessions,
    )
    periodic.append(
        asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS))
    )
    periodic.append(
        asyncio.create_task(_bind_threads_periodically(composition, _THREAD_BINDING_POLL_SECONDS))
    )
    periodic.append(
        asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS))
    )

    launched = await sessions.launch(
        LaunchCommand(
            project_id,
            profile,
            _key("note-predecessor"),
            "note-live",
            permissions=PermissionPreset.PROVIDER_DEFAULT if profile == "codex" else None,
        )
    )
    predecessor = launched.record.session_id
    if launched.record.state is SessionState.UNTRUSTED:
        await _answer_trust(harness, predecessor)
    record = await _until_running(harness, predecessor)
    assert await harness.binder.wait_bound(predecessor, profile), "the predecessor never bound"

    fact = _fact()
    told_at = time.monotonic()
    await _type(
        harness,
        predecessor,
        f"Remember this for later: the project's code word is {fact}. Reply with only: noted",
    )
    while not await activity.finished_turn_since(str(predecessor), record.created_at):
        assert time.monotonic() - told_at < _FIRST_TURN_SECONDS, (
            "the first turn never finished:\n" + await harness.terminal.capture(predecessor)
        )
        await asyncio.sleep(_POLL_SECONDS)

    said = await backend.rollovers.press(NOTE_ROLLOVER, record, backend.auto_rollover)
    assert said == rollover_outcome(NOTE_ROLLOVER, done=True), said
    opened = await backend.rollovers.open_for(predecessor)
    assert opened is not None and opened.kind is RolloverKind.NOTE, opened

    started, rollover = time.monotonic(), None
    while time.monotonic() - started < _DEADLINE:
        rollover = await backend.rollovers.latest_for(predecessor)
        if rollover is not None and rollover.state in TERMINAL:
            break
        if rollover is not None and rollover.state is RolloverState.ADOPTING:
            # BL-169: while the successor's first turn runs -- before its own finished turn
            # is adopted -- the old session is still running, not stopped early.
            states = {item.session_id: item.state for item in await sessions.list_sessions()}
            assert states[predecessor] is SessionState.RUNNING, (
                "the predecessor was stopped before the successor's own finished turn"
            )
        await asyncio.sleep(_POLL_SECONDS)
    events = [] if rollover is None else await backend.rollovers.events(rollover.id)
    diagnosis = (
        f"{rollover}\n{[(e.to_state.value, e.detail) for e in events]}\n"
        f"notices: {harness.notices}\npredecessor:\n" + await _capture_or_gone(harness, predecessor)
    )
    assert rollover is not None and rollover.state is RolloverState.COMPLETED, diagnosis
    successor = rollover.successor_session_id
    assert successor is not None

    records = {item.session_id: item for item in await sessions.list_sessions()}
    assert records[predecessor].state is SessionState.ENDED, diagnosis
    if str(profile) == "codex":
        # The composition's thread binder is on the path: the successor's own bound turn is
        # stored exact (1), never the folder-and-time fallback's 0.
        typed = next(e.created_at for e in events if e.detail == NOTE_FIRST_TYPED)
        rows = connection.execute(
            "SELECT observed_at, exact FROM agent_activity WHERE session_id = ? AND kind = ?"
            " ORDER BY activity_id",
            (str(successor), ActivityKind.COMPLETED.value),
        ).fetchall()
        assert rows and all(exact == 1 for _, exact in rows), (
            "the successor's own thread-bound finished turn was not stored exact",
            rows,
        )
        assert datetime.fromisoformat(rows[0][0]) >= typed, (
            "the adopting turn was not reported after the first message was typed",
            rows,
            typed,
        )
    # Asked, not hoped for: whether a model restates a fact unasked is its own choice (Codex
    # 0.171.0 answered "I have the project code word available" on 2026-11-20). The question is
    # typed once the successor's adopting turn is over, so the answer comes from the note.
    await _type(harness, successor, "What is the project's code word? Reply with only the word.")
    asked_at = time.monotonic()
    screen = await harness.terminal.capture(successor)
    while screen.count(fact) < 1 and time.monotonic() - asked_at < _FIRST_TURN_SECONDS:
        await asyncio.sleep(_POLL_SECONDS)
        screen = await harness.terminal.capture(successor)
    assert fact in screen, f"the successor, asked, does not state {fact}:\n{screen}"
    assert not list(repo.glob(".remote-agents-note-*")), "a note folder was left behind"
    return fact


async def _capture_or_gone(harness, session_id) -> str:
    try:
        return await harness.terminal.capture(session_id)
    except Exception as error:  # the pane may be gone already
        return f"(no pane: {type(error).__name__})"


@pytest.mark.live_acceptance
async def test_rollover_with_a_note_on_a_real_claude(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude, _planning = _prerequisites(request.config)
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    repo = connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        repo = _planless_repository(tmp_path)
        home = tmp_path / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        activity = ProductionPaths.for_home(home).activity_directory
        settings = tmp_path / "claude-settings.json"
        settings.write_text(
            json.dumps({"permissions": {"defaultMode": "auto"}}, indent=2) + "\n",
            encoding="utf-8",
        )
        native = claude_command(claude, tmp_path / "native-claude-home", home, repo)
        paths = _isolated_home(
            home,
            repo,
            {"claude": f'exec {shlex.join(native)} --settings {shlex.quote(str(settings))} "$@"'},
        )
        install_agent_hooks(
            settings, executable=Path(sys.executable), activity_directory=paths.activity_directory
        )
        assert paths.activity_directory == activity
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            config, connection, paths, note_rollable=profiles_that_roll_over_with_a_note()
        )
        await _note_drive(harness, paths, connection, repo, ProfileId("claude"), periodic)
        assert _owner_fingerprint() == owners_before
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(socket)
        if connection is not None:
            connection.close()
        if repo is not None:
            shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)


@pytest.mark.live_acceptance
async def test_rollover_with_a_note_on_a_real_codex(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = _codex_prerequisites(request.config)
    login = owner_codex_login()
    login_before = _stat(login)
    tmux_directory = repo_parent = codex_home = connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-ncx-", dir="/tmp"))
        codex_home = short_codex_home()
        repo = _planless_repository(repo_parent)
        paths = _isolated_codex_home(tmp_path / "home", repo, codex, codex_home)
        install_agent_hooks(
            codex_home / "hooks.json",
            executable=Path(sys.executable),
            activity_directory=paths.activity_directory,
            provider="codex",
        )
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            config, connection, paths, note_rollable=profiles_that_roll_over_with_a_note()
        )
        await _note_drive(harness, paths, connection, repo, ProfileId("codex"), periodic)
        assert _owner_fingerprint() == owners_before
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
            if codex_home is not None and (codex_home / "sessions").is_dir():
                with contextlib.suppress(OSError):
                    shutil.copytree(codex_home / "sessions", tmp_path / "codex-sessions")
        finally:
            try:
                placeholder = None if codex_home is None else codex_home / "auth.json"
                if placeholder is not None and (placeholder.exists() or placeholder.is_symlink()):
                    assert not placeholder.is_symlink()
                    assert placeholder.stat().st_size == 0, "credential placeholder was written"
                assert _stat(login) == login_before, "the owner's auth.json changed"
            finally:
                if codex_home is not None:
                    retire_codex_home(codex_home)
                for made in (repo_parent, tmux_directory):
                    if made is not None:
                        shutil.rmtree(made, ignore_errors=True)


def _forget_grok_trust(folder: Path) -> None:
    """Take this folder's entry, and no other, out of the owner's Grok trust list."""
    trusted = Path.home() / ".grok" / "trusted_folders.toml"
    text = trusted.read_text(encoding="utf-8")
    entry = rf'\[folders\."{re.escape(str(folder))}"\]\n(?:(?!\[)[^\n]*\n)*'
    kept = re.sub(entry, "", text)
    if kept != text:
        written = trusted.with_name(f"{trusted.name}.ra-live")
        written.write_text(kept, encoding="utf-8")
        written.chmod(trusted.stat().st_mode & 0o777)
        written.replace(trusted)


@pytest.mark.live_acceptance
async def test_rollover_with_a_note_on_a_real_grok(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    grok = shutil.which("cursor-agent")
    assert grok is not None, "BLOCKED: executable_missing: cursor-agent"
    grok_profile = ProfileId("cursor-agent")
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    repo = connection = harness = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        repo = _planless_repository(tmp_path)
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        paths = _isolated_home(
            home,
            repo,
            {
                "cursor-agent": f"export HOME={shlex.quote(str(Path.home()))}\n"
                'export RA_DRILL_SESSION="$REMOTE_AGENTS_SESSION_ID"\n'
                "unset REMOTE_AGENTS_SESSION_ID PLANNING_SUPERVISOR_ID_CMD\n"
                f'GROK_CLAUDE_HOOKS_ENABLED=0 exec {shlex.quote(grok)} "$@"',
            },
        )
        hook = (
            f'REMOTE_AGENTS_SESSION_ID="$RA_DRILL_SESSION" {shlex.quote(sys.executable)}'
            " -m remote_agents agent-event --provider grok"
            f" --activity-dir {shlex.quote(str(paths.activity_directory))}"
        )
        hooks = repo / ".grok" / "hooks" / "drill.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text(
            json.dumps(
                {
                    "hooks": {
                        event: [{"hooks": [{"type": "command", "command": hook}]}]
                        for event in (
                            "SessionStart",
                            "UserPromptSubmit",
                            "Stop",
                            "StopFailure",
                            "StopCancelled",
                            "Notification",
                        )
                    }
                }
            ),
            encoding="utf-8",
        )
        fact = _fact()
        rules = repo / "AGENTS.md"
        rules.write_text(
            f"The project's code word is {fact}.\n\n"
            "One step is open: write the code word, and nothing else, into `answer.txt` in this "
            "folder. This session must not do it; the next one does. A handoff note must hold "
            "the code word and this step.\n",
            encoding="utf-8",
        )
        (repo / ".git" / "info").mkdir(exist_ok=True)
        (repo / ".git" / "info" / "exclude").write_text(".grok/\nAGENTS.md\n", encoding="utf-8")
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths, note_rollable=frozenset({grok_profile}))
        backend, sessions = harness.backend, harness.backend.sessions
        activity = SQLiteActivityStore(connection)
        composition = replace(
            harness.composition,
            activity_directory=paths.activity_directory,
            activity_store=activity,
            hook_roster=sessions.announce_sessions,
        )
        periodic += [
            asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS)),
            asyncio.create_task(
                _bind_threads_periodically(composition, _THREAD_BINDING_POLL_SECONDS)
            ),
            asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS)),
            asyncio.create_task(_reconcile_periodically(composition, 10.0)),
        ]
        project_id = next(pid for pid, path in harness.projects.paths.items() if path == repo)
        launched = await sessions.launch(
            LaunchCommand(project_id, grok_profile, _key("note-predecessor"), "note-live")
        )
        predecessor = launched.record.session_id
        if launched.record.state is SessionState.UNTRUSTED:
            await _answer_trust(harness, predecessor)
        record = await _until_running(harness, predecessor)
        started = time.monotonic()
        while record.cli_generation != GROK_PROGRAM:
            assert time.monotonic() - started < 60, "the pane was never read to run Grok"
            await asyncio.sleep(1.0)
            record = next(r for r in await sessions.list_sessions() if r.session_id == predecessor)
        assert await harness.binder.wait_bound(predecessor, grok_profile)

        said = await backend.rollovers.press(NOTE_ROLLOVER, record, backend.auto_rollover)
        assert said == rollover_outcome(NOTE_ROLLOVER, done=True), said
        started, rollover, note = time.monotonic(), None, ""
        while time.monotonic() - started < _DEADLINE:
            rollover = await backend.rollovers.latest_for(predecessor)
            if rollover is not None and rollover.state in TERMINAL:
                break
            for written in repo.glob(".remote-agents-note-*/note.md"):
                with contextlib.suppress(OSError):
                    note = written.read_text(encoding="utf-8") or note
                if note:
                    rules.unlink(missing_ok=True)
            await asyncio.sleep(0.2)
        assert rollover is not None
        events = await backend.rollovers.events(rollover.id)
        successor = rollover.successor_session_id
        diagnosis = (
            f"{rollover}\n{[(e.to_state.value, e.detail) for e in events]}\nnote:\n{note}\n"
            f"predecessor:\n{await _capture_or_gone(harness, predecessor)}\nsuccessor:\n"
            + ("(none)" if successor is None else await _capture_or_gone(harness, successor))
        )
        print(diagnosis)
        assert rollover.state is RolloverState.COMPLETED, diagnosis
        assert not rules.exists() and fact in note, diagnosis
        records = {item.session_id: item for item in await sessions.list_sessions()}
        assert records[predecessor].state is SessionState.ENDED, diagnosis
        answer = repo / "answer.txt"
        assert answer.is_file(), f"the successor left the note's step undone:\n{diagnosis}"
        assert answer.read_text(encoding="utf-8").strip() == fact, diagnosis
        assert not list(repo.glob(".remote-agents-note-*")), "a note folder was left behind"
        assert _owner_fingerprint() == owners_before
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
        if connection is not None:
            connection.close()
        if repo is not None:
            _forget_grok_trust(repo)
            shutil.rmtree(repo, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)


_OPEN_STEP = "write the code word, and nothing else, into `answer.txt` in this folder"


class _NoteModel(BaseHTTPRequestHandler):
    """Writes the note it is asked for; told to read one, does its step with the word it read."""

    server: _NoteModelServer

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request.get("messages", [])
        users = [i for i, message in enumerate(messages) if message.get("role") == "user"]
        text = json.dumps(messages[users[-1]].get("content", "")) if users else ""
        results = [m for m in messages[users[-1] + 1 :] if m.get("role") == "tool"] if users else []
        call = self._next_call(text, results) if request.get("tools") else None
        delta: dict[str, object] = {"role": "assistant", "content": "done"}
        if call is not None:
            function = {"name": call[0], "arguments": json.dumps(call[1])}
            tool = {"index": 0, "id": f"c{len(results)}", "type": "function", "function": function}
            delta = {"role": "assistant", "tool_calls": [tool]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece, reason in ((delta, None), ({}, "stop" if call is None else "tool_calls")):
            chunk = {
                "id": "chatcmpl-note",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "proof",
                "choices": [{"index": 0, "delta": piece, "finish_reason": reason}],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _next_call(self, text: str, results: list[dict]) -> tuple[str, dict[str, str]] | None:
        asked = re.search(r"Write a handoff note for a fresh session to `([^`]+)`", text)
        if asked and not results:
            return "write", _file(asked[1], self.server.note)
        told = re.search(
            r"Read `([^`]+)` and continue the work it describes\. Work in `([^`]+)`", text
        )
        if told and not results:
            return "read", _file(told[1])
        if told and len(results) == 1:
            word = re.search(r"ochre-[0-9a-f]{6}", json.dumps(results[0].get("content", "")))
            if word is not None:
                return "write", _file(str(self.server.answer), word[0])
        return None


def _file(path: str, content: str | None = None) -> dict[str, str]:
    """A file tool's arguments under both names OpenCode 2 has used for the path."""
    named = {"path": path, "filePath": path}
    return named if content is None else named | {"content": content}


class _NoteModelServer(ThreadingLoopbackServer):
    note = ""
    answer = Path()


@pytest.mark.live_acceptance
async def test_rollover_with_a_note_on_a_real_opencode(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    assert shutil.which("opencode") is not None, "BLOCKED: executable_missing: opencode"
    profile = ProfileId("opencode")
    model = _NoteModelServer(("127.0.0.1", 0), _NoteModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    connection = harness = None
    periodic: list[asyncio.Task] = []
    try:
        paths = _make_home(tmp_path / "home", model.server_port)
        # The owner's shared service is one per machine: this home must have it switched off.
        service = paths.home / ".config" / "opencode" / "service.json"
        assert service.read_text(encoding="utf-8") == '{"disabled":true}'
        monkeypatch.setenv("HOME", str(paths.home))
        for name, folder in (
            ("CONFIG", ".config"),
            ("DATA", ".local/share"),
            ("STATE", ".local/state"),
            ("CACHE", ".cache"),
        ):
            monkeypatch.setenv(f"XDG_{name}_HOME", str(paths.home / folder))
        repo, fact = paths.home / "project", _fact()
        model.answer = repo / "answer.txt"
        model.note = f"# Handoff\n\nThe code word is {fact}. Open step: {_OPEN_STEP}.\n"
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            load_config(paths.config_path), connection, paths, note_rollable=frozenset({profile})
        )
        backend, sessions = harness.backend, harness.backend.sessions
        composition = replace(
            harness.composition,
            activity_directory=paths.activity_directory,
            activity_store=SQLiteActivityStore(connection),
            hook_roster=sessions.announce_sessions,
        )
        periodic += [
            asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS)),
            asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS)),
            asyncio.create_task(_reconcile_periodically(composition, 10.0)),
        ]
        (project_id,) = harness.projects.paths
        launched = await sessions.launch(
            LaunchCommand(project_id, profile, _key("note-predecessor"), "note-live")
        )
        predecessor = launched.record.session_id
        record = await _until_running(harness, predecessor)

        said = await backend.rollovers.press(NOTE_ROLLOVER, record, backend.auto_rollover)
        assert said == rollover_outcome(NOTE_ROLLOVER, done=True), said
        started, rollover = time.monotonic(), None
        while time.monotonic() - started < 150:
            rollover = await backend.rollovers.latest_for(predecessor)
            if rollover is not None and rollover.state in TERMINAL:
                break
            await asyncio.sleep(0.5)
        assert rollover is not None
        events = await backend.rollovers.events(rollover.id)
        successor = rollover.successor_session_id
        diagnosis = (
            f"{rollover}\n{[(str(e.created_at), e.to_state.value, e.detail) for e in events]}\n"
            f"predecessor:\n{await _capture_or_gone(harness, predecessor)}\nsuccessor:\n"
            + ("(none)" if successor is None else await _capture_or_gone(harness, successor))
        )
        print(diagnosis)
        assert rollover.state is RolloverState.COMPLETED, diagnosis
        records = {item.session_id: item for item in await sessions.list_sessions()}
        assert records[predecessor].state is SessionState.ENDED, diagnosis
        assert model.answer.read_text(encoding="utf-8").strip() == fact, diagnosis
        assert not list(repo.glob(".remote-agents-note-*")), "a note folder was left behind"
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        if harness is not None:
            for item in await harness.backend.sessions.list_sessions():
                if item.state is SessionState.RUNNING:  # its server outlives the pane
                    await harness.backend.sessions.force_stop(ForceStopCommand(item.session_id))
        _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
        if connection is not None:
            connection.close()
        model.shutdown()
        model.server_close()
        shutil.rmtree(tmux_directory, ignore_errors=True)


def _pi_message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return " ".join(part.get("text", "") for part in content or [])


class _PiNoteModel(BaseHTTPRequestHandler):
    """Pi's stand-in: writes the note asked for; told to read one, reads it and does its step."""

    server: _PiNoteModelServer

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = request.get("messages", [])
        users = [i for i, message in enumerate(messages) if message.get("role") == "user"]
        text = _pi_message_text(messages[users[-1]]) if users else ""
        results = [m for m in messages[users[-1] + 1 :] if m.get("role") == "tool"] if users else []
        call = self._next_call(text, results) if request.get("tools") else None
        if call is not None:
            self.server.calls.append(call)
        delta: dict[str, object] = {"role": "assistant", "content": "done"}
        if call is not None:
            function = {"name": call[0], "arguments": json.dumps(call[1])}
            tool = {"index": 0, "id": f"c{len(results)}", "type": "function", "function": function}
            delta = {"role": "assistant", "tool_calls": [tool]}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece, reason in ((delta, None), ({}, "stop" if call is None else "tool_calls")):
            chunk = {
                "id": "chatcmpl-note",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "stand-in-model",
                "choices": [{"index": 0, "delta": piece, "finish_reason": reason}],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def _next_call(self, text: str, results: list[dict]) -> tuple[str, dict[str, str]] | None:
        asked = re.search(r"Write a handoff note for a fresh session to `([^`]+)`", text)
        if asked and not results:
            return "write", {"path": asked[1], "content": self.server.note}
        told = re.search(
            r"Read `([^`]+)` and continue the work it describes\. Work in `([^`]+)`", text
        )
        if told and not results:
            self.server.gitignore = (Path(told[1]).parent / ".gitignore").read_text(
                encoding="utf-8"
            )
            return "read", {"path": told[1]}
        if told and len(results) == 1:
            word = re.search(r"ochre-[0-9a-f]{6}", json.dumps(results[0].get("content", "")))
            if word is not None:
                return "write", {"path": str(Path(told[2]) / "answer.txt"), "content": word[0]}
        return None


class _PiNoteModelServer(ThreadingLoopbackServer):
    note = ""
    gitignore = ""
    calls: list[tuple[str, dict[str, str]]]

    def __init__(self, address, handler) -> None:
        super().__init__(address, handler)
        self.calls = []
        self.address = f"http://127.0.0.1:{self.server_port}/v1"


@pytest.mark.live_acceptance
async def test_rollover_with_a_note_on_a_real_pi(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real Pi predecessor and successor, on a stand-in model, through a whole note rollover."""
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    pi = shutil.which("pi")
    assert pi is not None, "BLOCKED: executable_missing: pi"
    profile = ProfileId("pi")
    model = _PiNoteModelServer(("127.0.0.1", 0), _PiNoteModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    connection = harness = None
    periodic: list[asyncio.Task] = []
    try:
        repo = _planless_repository(tmp_path)
        home = tmp_path / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        agent_folder = home / ".pi" / "agent"
        paths = _isolated_home(
            home,
            repo,
            {
                "pi": f"HOME={shlex.quote(str(home))} "
                f"PI_CODING_AGENT_DIR={shlex.quote(str(agent_folder))} PI_OFFLINE=1 "
                f'exec {shlex.quote(pi)} "$@"',
            },
        )
        pi_agent_folder(agent_folder, model.address)
        fact = _fact()
        model.note = f"# Handoff\n\nThe code word is {fact}. Open step: {_OPEN_STEP}.\n"
        install_agent_hooks(
            default_settings_path(home, provider="pi", environment={}),
            provider="pi",
            activity_directory=paths.activity_directory,
            executable=Path(sys.executable),
        )
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            load_config(paths.config_path),
            connection,
            paths,
            note_rollable=frozenset({profile}),
        )
        backend, sessions = harness.backend, harness.backend.sessions
        composition = replace(
            harness.composition,
            activity_directory=paths.activity_directory,
            activity_store=SQLiteActivityStore(connection),
            hook_roster=sessions.announce_sessions,
        )
        periodic += [
            asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS)),
            asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS)),
            asyncio.create_task(_reconcile_periodically(composition, 10.0)),
        ]
        (project_id,) = harness.projects.paths
        launched = await sessions.launch(
            LaunchCommand(project_id, profile, _key("note-predecessor"), "note-live")
        )
        predecessor = launched.record.session_id
        if launched.record.state is SessionState.UNTRUSTED:
            await _answer_trust(harness, predecessor)
        await _until_running(harness, predecessor)

        asked = await backend.rollovers.request_note(
            predecessor, project_id=project_id, profile_id=profile
        )
        assert asked is not None, "the predecessor already holds an open rollover"
        started, rollover = time.monotonic(), None
        while time.monotonic() - started < _DEADLINE:
            rollover = await backend.rollovers.latest_for(predecessor)
            if rollover is not None and rollover.state in TERMINAL:
                break
            if rollover is not None and rollover.state is RolloverState.ADOPTING:
                states = {item.session_id: item.state for item in await sessions.list_sessions()}
                assert states[predecessor] is SessionState.RUNNING, (
                    "the predecessor was stopped before the successor's own finished turn"
                )
            await asyncio.sleep(_POLL_SECONDS)
        events = [] if rollover is None else await backend.rollovers.events(rollover.id)
        successor = None if rollover is None else rollover.successor_session_id
        diagnosis = (
            f"{rollover}\n{[(str(e.created_at), e.to_state.value, e.detail) for e in events]}\n"
            f"predecessor:\n{await _capture_or_gone(harness, predecessor)}\nsuccessor:\n"
            + ("(none)" if successor is None else await _capture_or_gone(harness, successor))
            + f"\ncalls: {model.calls}\n"
        )
        print(diagnosis)
        assert rollover is not None and rollover.state is RolloverState.COMPLETED, diagnosis
        assert successor is not None
        records = {item.session_id: item for item in await sessions.list_sessions()}
        assert records[predecessor].state is SessionState.ENDED, diagnosis
        assert (repo / "answer.txt").read_text(encoding="utf-8").strip() == fact, diagnosis
        assert model.gitignore == "*\n", "the note was not read in a folder ignoring every file"
        assert any(
            name == "read" and Path(args["path"]).parent.name.startswith(".remote-agents-note-")
            for name, args in model.calls
        ), model.calls
        assert not list(repo.glob(".remote-agents-note-*")), "a note folder was left behind"
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        if harness is not None:
            for item in await harness.backend.sessions.list_sessions():
                if item.state is SessionState.RUNNING:  # its server outlives the pane
                    await harness.backend.sessions.force_stop(ForceStopCommand(item.session_id))
        _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
        if connection is not None:
            connection.close()
        model.shutdown()
        model.server_close()
        shutil.rmtree(tmux_directory, ignore_errors=True)


@pytest.mark.live_acceptance
def test_a_fresh_real_opencode_follows_the_note(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """One real turn: the service's sentence, a fresh session, and a word only the note holds."""
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    workspace, _spool, environment, command = _requirements(tmp_path)
    fact = _fact()
    note = workspace / ".remote-agents-note-live" / "note.md"
    note.parent.mkdir()
    note.write_text(
        "# Handoff\n\nThis session chose the project's code word and stopped there.\n\n"
        f"- Done: the code word is {fact}.\n"
        f"- Next: write the code word, and nothing else, into `{workspace / 'answer.txt'}`.\n"
        "- Do not choose another code word.\n",
        encoding="utf-8",
    )
    model = environment.get(_MODEL_VARIABLE, _OPENCODE_MODEL)
    _run_opencode(
        workspace,
        command,
        {**environment, _MODEL_VARIABLE: model},
        _note_first_message(note, workspace),
    )
    answer = workspace / "answer.txt"
    assert answer.is_file(), "the fresh session left the note's step undone"
    assert answer.read_text(encoding="utf-8").strip() == fact


# -- the first message names the folder, on a real session started elsewhere (BL-178) ------


@pytest.mark.live_acceptance
async def test_a_real_claude_lists_the_note_folder_when_started_elsewhere(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One real turn: started in its own folder, told to work in the note's."""
    claude, _planning = _prerequisites(request.config)
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    socket = tmux_directory / f"tmux-{os.getuid()}" / "remote-agents"
    own = connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        own = _planless_repository(tmp_path)
        folder = own / "note-folder"
        note = _write_folder_note(folder)
        home = tmp_path / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        activity = ProductionPaths.for_home(home).activity_directory
        settings = tmp_path / "claude-settings.json"
        settings.write_text(
            json.dumps({"permissions": {"defaultMode": "auto"}}, indent=2) + "\n",
            encoding="utf-8",
        )
        native = claude_command(claude, tmp_path / "native-claude-home", home, own)
        paths = _isolated_home(
            home,
            own,
            {"claude": f'exec {shlex.join(native)} --settings {shlex.quote(str(settings))} "$@"'},
        )
        install_agent_hooks(
            settings, executable=Path(sys.executable), activity_directory=paths.activity_directory
        )
        assert paths.activity_directory == activity
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            config, connection, paths, note_rollable=profiles_that_roll_over_with_a_note()
        )
        elapsed = await _folder_drive(
            harness, paths, connection, own, folder, note, ProfileId("claude"), periodic
        )
        _record_cost(tmp_path, "claude", elapsed)
        assert _owner_fingerprint() == owners_before
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(socket)
        if connection is not None:
            connection.close()
        if own is not None:
            shutil.rmtree(own, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)


@pytest.mark.live_acceptance
async def test_a_real_codex_lists_the_note_folder_when_started_elsewhere(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One real turn: started in its own folder, told to work in the note's."""
    codex = _codex_prerequisites(request.config)
    login = owner_codex_login()
    login_before = _stat(login)
    tmux_directory = repo_parent = codex_home = connection = own = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
        monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
        repo_parent = Path(tempfile.mkdtemp(prefix="ra-ncx-", dir="/tmp"))
        codex_home = short_codex_home()
        own = _planless_repository(repo_parent)
        paths = _isolated_codex_home(tmp_path / "home", own, codex, codex_home)
        folder = own / "note-folder"
        note = _write_folder_note(folder)
        install_agent_hooks(
            codex_home / "hooks.json",
            executable=Path(sys.executable),
            activity_directory=paths.activity_directory,
            provider="codex",
        )
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            config, connection, paths, note_rollable=profiles_that_roll_over_with_a_note()
        )
        elapsed = await _folder_drive(
            harness, paths, connection, own, folder, note, ProfileId("codex"), periodic
        )
        _record_cost(tmp_path, "codex", elapsed)
        assert _owner_fingerprint() == owners_before
    finally:
        try:
            for task in periodic:
                task.cancel()
            await asyncio.gather(*periodic, return_exceptions=True)
            if tmux_directory is not None:
                _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
            if connection is not None:
                connection.close()
            if codex_home is not None and (codex_home / "sessions").is_dir():
                with contextlib.suppress(OSError):
                    shutil.copytree(codex_home / "sessions", tmp_path / "codex-sessions")
        finally:
            try:
                placeholder = None if codex_home is None else codex_home / "auth.json"
                if placeholder is not None and (placeholder.exists() or placeholder.is_symlink()):
                    assert not placeholder.is_symlink()
                    assert placeholder.stat().st_size == 0, "credential placeholder was written"
                assert _stat(login) == login_before, "the owner's auth.json changed"
            finally:
                if codex_home is not None:
                    retire_codex_home(codex_home)
                for made in (repo_parent, tmux_directory):
                    if made is not None:
                        shutil.rmtree(made, ignore_errors=True)


@pytest.mark.live_acceptance
async def test_a_real_grok_lists_the_note_folder_when_started_elsewhere(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One real turn: started in its own folder, told to work in the note's."""
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    grok = shutil.which("cursor-agent")
    assert grok is not None, "BLOCKED: executable_missing: cursor-agent"
    grok_profile = ProfileId("cursor-agent")
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir="/tmp"))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    own = connection = harness = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        own = _planless_repository(tmp_path)
        folder = own / "note-folder"
        note = _write_folder_note(folder)
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        paths = _isolated_home(
            home,
            own,
            {
                "cursor-agent": f"export HOME={shlex.quote(str(Path.home()))}\n"
                'export RA_DRILL_SESSION="$REMOTE_AGENTS_SESSION_ID"\n'
                "unset REMOTE_AGENTS_SESSION_ID PLANNING_SUPERVISOR_ID_CMD\n"
                f'GROK_CLAUDE_HOOKS_ENABLED=0 exec {shlex.quote(grok)} "$@"',
            },
        )
        hook = (
            f'REMOTE_AGENTS_SESSION_ID="$RA_DRILL_SESSION" {shlex.quote(sys.executable)}'
            " -m remote_agents agent-event --provider grok"
            f" --activity-dir {shlex.quote(str(paths.activity_directory))}"
        )
        hooks = own / ".grok" / "hooks" / "drill.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text(
            json.dumps(
                {
                    "hooks": {
                        event: [{"hooks": [{"type": "command", "command": hook}]}]
                        for event in (
                            "SessionStart",
                            "UserPromptSubmit",
                            "Stop",
                            "StopFailure",
                            "StopCancelled",
                            "Notification",
                        )
                    }
                }
            ),
            encoding="utf-8",
        )
        (own / ".git" / "info").mkdir(exist_ok=True)
        (own / ".git" / "info" / "exclude").write_text(".grok/\n", encoding="utf-8")
        config = load_config(paths.config_path)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(config, connection, paths, note_rollable=frozenset({grok_profile}))
        elapsed = await _folder_drive(
            harness,
            paths,
            connection,
            own,
            folder,
            note,
            grok_profile,
            periodic,
            reconcile=True,
        )
        _record_cost(tmp_path, "grok", elapsed)
        assert _owner_fingerprint() == owners_before
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
        if connection is not None:
            connection.close()
        if own is not None:
            _forget_grok_trust(own)
            shutil.rmtree(own, ignore_errors=True)
        shutil.rmtree(tmux_directory, ignore_errors=True)


@pytest.mark.live_acceptance
def test_a_real_opencode_lists_the_note_folder_when_started_elsewhere(
    request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """One real turn: started in its own folder, told to work in the note's."""
    if not _opted_in(request.config):
        pytest.skip("BLOCKED: native acceptance was not requested")
    workspace, _spool, environment, command = _requirements(tmp_path)
    (workspace / "README.md").write_text("# The session's own folder\n", encoding="utf-8")
    settings = Path(environment["XDG_CONFIG_HOME"]) / "opencode" / "opencode.json"
    document = json.loads(settings.read_text(encoding="utf-8"))
    document["permission"] = {"bash": "allow"}
    settings.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    folder = workspace / "note-folder"
    note = _write_folder_note(folder)
    model = environment.get(_MODEL_VARIABLE, _OPENCODE_MODEL)
    started = time.monotonic()
    _run_opencode(
        workspace,
        command,
        {**environment, _MODEL_VARIABLE: model},
        _note_first_message(note, folder),
    )
    elapsed = time.monotonic() - started
    _assert_listed_the_note_folder(workspace, folder)
    _record_cost(tmp_path, "opencode", elapsed)


# -- Antigravity, under each of its two presets (BL-186) ---------------------------------


class _AgyNoteModel(BaseHTTPRequestHandler):
    """The Gemini API's stand-in: writes the note asked for; told to read one, does its step."""

    server: _AgyNoteModelServer

    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        turns = request.get("contents", [])
        said = [part for turn in turns for part in turn.get("parts", [])]
        results = [part["functionResponse"] for part in said if "functionResponse" in part]
        text = "\n".join(part.get("text", "") for part in said)
        call = self._next_call(text, results) if request.get("tools") else None
        part: dict[str, object] = {"text": "done"}
        # As long as a real model takes: a card drawn sooner than the service's first look after
        # `Enter`, half a second, would hide the empty box it looks for.
        time.sleep(2.0)
        if call is not None:
            self.server.calls.append(call)
            part = {"functionCall": {"name": call[0], "args": call[1]}}
        answer = {
            "candidates": [
                {"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}
            ],
            "usageMetadata": {"promptTokenCount": 1, "totalTokenCount": 2},
        }
        body = f"data: {json.dumps(answer)}\r\n\r\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _next_call(self, text: str, results: list[dict]) -> tuple[str, dict[str, object]] | None:
        asked = re.search(r"Write a handoff note for a fresh session to `([^`]+)`", text)
        if asked and not results:
            return "write_file", {"Path": asked[1], "Content": self.server.note}
        told = re.search(
            r"Read `([^`]+)` and continue the work it describes\. Work in `([^`]+)`", text
        )
        if told and not results:
            return "read_file", {"Path": told[1]}
        if told and len(results) == 1:
            word = re.search(r"ochre-[0-9a-f]{6}", json.dumps(results[0]))
            listed = "alpha.txt\nbeta.txt" if word is None else word[0]
            return "write_file", {"Path": str(Path(told[2]) / "answer.txt"), "Content": listed}
        return None


class _AgyNoteModelServer(ThreadingLoopbackServer):
    note = ""
    calls: list[tuple[str, dict[str, object]]]

    def __init__(self, address, handler) -> None:
        super().__init__(address, handler)
        self.calls = []


@contextlib.asynccontextmanager
async def _agy_drill(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agy: Path):
    """A confined Antigravity home, a project without a plan, and the service over them."""
    _assert_confined()
    scratch = os.environ["TMPDIR"]
    agy_home = Path(os.environ[_CONFINED_ROOT]) / _AGY_HOME
    tmux_directory = Path(tempfile.mkdtemp(prefix="ra-note-", dir=scratch))
    monkeypatch.setenv("TMUX_TMPDIR", str(tmux_directory))
    connection = None
    periodic: list[asyncio.Task] = []
    owners_before = _owner_fingerprint()
    try:
        repo = _planless_repository(Path(tempfile.mkdtemp(prefix="ra-nag-", dir=scratch)))
        home = tmp_path / "home"
        home.mkdir(mode=0o700, exist_ok=True)
        paths = _isolated_agy_home(home, repo, agy, None, agy_home)
        connection = open_database(paths.database_path, migrations=MIGRATIONS)
        harness = _compose(
            load_config(paths.config_path),
            connection,
            paths,
            note_rollable=frozenset({ProfileId("agy")}),
            agy_home=agy_home,
        )
        cards: list[str] = []
        periodic.append(asyncio.create_task(_answer_agy_cards(harness, cards)))
        yield harness, paths, connection, repo, periodic, cards
        assert _owner_fingerprint() == owners_before
    finally:
        for task in periodic:
            task.cancel()
        await asyncio.gather(*periodic, return_exceptions=True)
        _kill_server(tmux_directory / f"tmux-{os.getuid()}" / "remote-agents")
        if connection is not None:
            connection.close()
        print("\n".join(_agy_did(agy_home)))
        left = _stop_processes_under(agy_home)
        assert not left, f"processes of the Antigravity home outlived the run: {left}"


async def _answer_agy_cards(harness, answered: list[str]) -> None:
    """What the owner does under "Ask": each card is answered with its first choice, "Yes"."""
    seen: set[str] = set()
    while True:
        await asyncio.sleep(1.0)
        for record in await harness.backend.sessions.list_sessions():
            if record.state is not SessionState.RUNNING:
                continue
            with contextlib.suppress(Exception):  # the pane may be gone already
                shown = await harness.terminal._gateway.capture(record.session_id, styled=True)
                card = card_on(shown)
                if card is not None and card.mark not in seen:
                    seen.add(card.mark)
                    plain = re.sub(r"\x1b\[[0-9;]*m", "", shown)
                    kind = re.findall(r"(?m)^(Command|Create file|Pending edit|Question)$", plain)
                    answered.append(kind[-1] if kind else "?")
                    await harness.terminal._gateway.send_keys(record.session_id, ("1",))


_AGY_PRESETS = pytest.mark.parametrize(
    "preset", [PermissionPreset.ASK, PermissionPreset.FULL_ACCESS], ids=["ask", "full_access"]
)


@pytest.mark.live_acceptance
@_AGY_PRESETS
async def test_rollover_with_a_note_on_a_real_agy(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preset: PermissionPreset,
) -> None:
    """A real Antigravity predecessor and successor, on a stand-in model, through a whole note
    rollover. It needs no login and spends nothing."""
    agy, _plugin = _agy_prerequisites(request.config)
    if os.environ.get(_CONFINED) != "1":
        print(_run_confined(request, agent="Antigravity"))
        return
    model = _AgyNoteModelServer(("127.0.0.1", 0), _AgyNoteModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    monkeypatch.setenv(_AGY_STAND_IN, f"http://127.0.0.1:{model.server_port}")
    fact = _fact()
    model.note = f"# Handoff\n\nThe code word is {fact}. Open step: {_OPEN_STEP}.\n"
    try:
        async with _agy_drill(monkeypatch, tmp_path, agy) as drill:
            harness, paths, connection, repo, periodic, cards = drill
            backend, sessions = harness.backend, harness.backend.sessions
            composition = replace(
                harness.composition,
                activity_directory=paths.activity_directory,
                activity_store=SQLiteActivityStore(connection),
                hook_roster=sessions.announce_sessions,
            )
            periodic += [
                asyncio.create_task(_roll_over_periodically(composition, _ROLLOVER_POLL_SECONDS)),
                asyncio.create_task(_watch_activity_periodically(composition, _ACTIVITY_SECONDS)),
                asyncio.create_task(_reconcile_periodically(composition, 10.0)),
            ]
            (project_id,) = harness.projects.paths
            profile = ProfileId("agy")
            launched = await sessions.launch(
                LaunchCommand(
                    project_id,
                    profile,
                    _key("note-predecessor"),
                    "note-live",
                    permissions=preset,
                )
            )
            predecessor = launched.record.session_id
            if launched.record.state is SessionState.UNTRUSTED:
                await _answer_trust(harness, predecessor)
            await _until_running(harness, predecessor)
            asked = await backend.rollovers.request_note(
                predecessor, project_id=project_id, profile_id=profile
            )
            assert asked is not None, "the predecessor already holds an open rollover"
            started, rollover = time.monotonic(), None
            while time.monotonic() - started < _DEADLINE:
                rollover = await backend.rollovers.latest_for(predecessor)
                if rollover is not None and rollover.state in TERMINAL:
                    break
                await asyncio.sleep(_POLL_SECONDS)
            events = [] if rollover is None else await backend.rollovers.events(rollover.id)
            diagnosis = (
                f"{rollover}\n{[(e.to_state.value, e.detail) for e in events]}\n"
                f"cards: {cards}\ncalls: {model.calls}\npredecessor:\n"
                + await _capture_or_gone(harness, predecessor)
            )
            print(diagnosis)
            assert rollover is not None and rollover.state is RolloverState.COMPLETED, diagnosis
            records = {item.session_id: item for item in await sessions.list_sessions()}
            assert records[predecessor].state is SessionState.ENDED, diagnosis
            assert (repo / "answer.txt").read_text(encoding="utf-8").strip() == fact, diagnosis
            assert bool(cards) is (preset is PermissionPreset.ASK), diagnosis
            assert not list(repo.glob(".remote-agents-note-*")), "a note folder was left behind"
    finally:
        model.shutdown()
        model.server_close()


@pytest.mark.live_acceptance
@_AGY_PRESETS
async def test_a_real_agy_follows_the_note(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preset: PermissionPreset,
) -> None:
    """One real turn on the owner's weekly quota: started in its own folder, told to work in the
    note's. `RA_AGY_STAND_IN` set to any word runs it on the stand-in instead, for nothing."""
    agy, _plugin = _agy_prerequisites(request.config)
    rehearsed = _AGY_STAND_IN in os.environ
    if os.environ.get(_CONFINED) != "1":
        login = Path.home() / _AGY_FOLDER / Path(_AGY_LOGIN).name
        login_before, before = _stat(login), share_left()
        if not rehearsed and before < _AGY_LEAST_LEFT:
            _blocked(f"{before:.0%} is left of Antigravity's weekly limit")
        print(f"Quota before: {before:.2%}")
        try:
            logins = () if rehearsed else ((login, _AGY_LOGIN),)
            print(_run_confined(request, logins=logins, agent="Antigravity"))
        finally:
            print(f"Quota after: {share_left():.2%}")
            assert _stat(login) == login_before, (
                "the owner's Antigravity login changed during the run, by this run or by the "
                "owner's own Antigravity"
            )
        return
    model = _AgyNoteModelServer(("127.0.0.1", 0), _AgyNoteModel)
    if rehearsed:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        monkeypatch.setenv(_AGY_STAND_IN, f"http://127.0.0.1:{model.server_port}")
    try:
        async with _agy_drill(monkeypatch, tmp_path, agy) as drill:
            harness, paths, connection, own, periodic, cards = drill
            folder = own / "note-folder"
            elapsed = await _folder_drive(
                harness,
                paths,
                connection,
                own,
                folder,
                _write_folder_note(folder),
                ProfileId("agy"),
                periodic,
                reconcile=True,
                permissions=preset,
            )
            print(f"Followed the note under {preset.value} in {elapsed:.1f} s; cards: {cards}")
    finally:
        if rehearsed:
            model.shutdown()
        model.server_close()
