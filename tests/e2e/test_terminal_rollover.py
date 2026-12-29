"""A workflow rollover on a real tmux server: one `ready` becomes one successor, typed the
adoption template, and the predecessor is stopped only once that successor accepted.

A harmless fake agent draws a one-line composer (a rule, then `❯ `) and echoes each line as
`GOT: <line>`. Told `handoff`, it writes a `ready` envelope naming its own managed session, as
the planning plugin's executor does at a gate; shown the adoption template, it writes
`accepted` -- or `failed`, when the test says so -- naming its own. The pass is the one `serve`
builds (`build_rollover_pass`), over the real SQLite stores, the real `SessionService`, the real
`TmuxTerminal` and the real envelope reader, so the launch, the guarded send, the idle check and
the graceful stop are all the production ones. Run alone: real-tmux tests fail spuriously
beside another uv/pytest.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from owned_sockets import owned_socket

from remote_agents.adapters.agents.codex import descriptor as codex_descriptor
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import (
    adopt_templates,
    profile_composers,
    profile_trust_dialogs,
    profiles_that_roll_over_with_a_note,
)
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.application.commands import AnswerTrustCommand, LaunchCommand
from remote_agents.application.services import SessionService
from remote_agents.composition.service import build_rollover_pass
from remote_agents.domain.cli_generation import GenerationSource
from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionState
from remote_agents.domain.profiles import closed_profiles
from remote_agents.domain.rollover import TERMINAL, RolloverKind, RolloverState
from remote_agents.ports.provider_descriptor import (
    ComposerScreen,
    ProviderDescriptor,
    TrustDialog,
)
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE
from remote_agents.ports.terminal import PromptOutcome

PROJECT = ProjectId("opaque-editor")
PROFILE = ProfileId("fake")
HANDOFF = "h-0123456789abcdef0123"
#: The planning plugin's own spelling, which the fake agent answers to (`_AGENT`), kept apart
#: from the Claude vertical's `adopt_template` on purpose: the pass types the descriptor's value,
#: so a wrong vertical string is caught here by an agent that never adopts it.
TEMPLATE = f"/planning:executing-plans --adopt-handoff {HANDOFF}"
#: The id the planning writer stamps, and the only one the reader takes.
PROTOCOL = "planning-handoff"

_AGENT = """
import json, os, shlex, subprocess, sys, time
from pathlib import Path

HANDOFF, MODE, PROTOCOL = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
ASK = len(sys.argv) > 4 and Path(sys.argv[4]).read_text() == "ask"
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"


def envelope(event, suffix, under=None, **extra):
    there = handoffs if under is None else under / ".claude" / "handoffs"
    there.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": PROTOCOL,
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (there / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


if ASK:
    # A folder-trust question, drawn before anything else, as Claude draws its own; answered,
    # it is cleared, as Claude's redraw clears it.
    print("FAKE-TRUST-7f3", flush=True)
    print("Do you trust this fake folder?", flush=True)
    print("", flush=True)
    print("› Yes, trust it", flush=True)
    print("  No, exit", flush=True)
    if input() != "":
        sys.exit(0)
    print("\033[2J\033[H", end="", flush=True)

print("READY", flush=True)
while True:
    print("─" * 24, flush=True)
    try:
        line = input("❯ ")
    except (EOFError, KeyboardInterrupt):
        break
    print("GOT: " + line, flush=True)
    if line == "handoff":
        envelope("HANDOFF_READY", "ready")
    elif line == "handoff-elsewhere":
        # The planning writer working in another repo: it asks the identity command who it
        # is, telling it the root it writes under, then writes its `ready` there.
        root = Path(os.environ["FAKE_ELSEWHERE"])
        subprocess.run(
            shlex.split(os.environ["PLANNING_SUPERVISOR_ID_CMD"]),
            env=dict(os.environ, PLANNING_HANDOFF_ROOT=str(root)),
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True,
        )
        envelope("HANDOFF_READY", "ready", under=root)
    elif line == "unreported-handoff-elsewhere":
        envelope("HANDOFF_READY", "ready", under=Path(os.environ["FAKE_ELSEWHERE"]))
    elif line == "/planning:executing-plans --adopt-handoff " + HANDOFF:
        if MODE.read_text() == "accept":
            envelope("HANDOFF_ACCEPTED", "accepted")
        else:
            envelope("HANDOFF_FAILED", "failed", failure_code="branch-mismatch")
"""

#: The fake draws no command menu at all, as Claude draws none once arguments follow a `/`
#: command (2026-10-05 live run). So its `command_menu` never matches, and `menu_absent` -- the
#: composer's rule with nothing drawn above it that is a menu -- says so: the adoption template
#: goes in by the same rule real Claude's does. (It once read the command off the draft line,
#: a stand-in for a menu that agrees, which no real screen shows; that is what let the real
#: refusal through to the live run.)
_COMPOSER = ComposerScreen(
    composer=r"^─{10,}\n❯ ?(?P<draft>[^\n]*)\Z",
    command_menu=r"(?!)",
    menu_absent=r"─{10,}\n❯",
)


def _git_fixture(root: Path) -> None:
    root.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-q", "--template=", "--initial-branch=main", str(root)], check=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "Fixture",
        ],
        check=True,
    )


async def _type(terminal: TmuxTerminal, session_id: SessionId, text: str) -> None:
    """The test's own cue, through the guarded send, tried while the agent draws its composer."""
    delivery = None
    for _ in range(50):
        delivery = await terminal.send_prompt(session_id, text)
        if delivery.outcome is PromptOutcome.SENT:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"the cue was not typed: {delivery}")


@pytest.mark.parametrize("mode", ["accept", "fail"])
async def test_a_ready_rolls_over_to_one_successor_and_stops_only_on_accept(
    tmp_path: Path, mode: str
) -> None:
    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file = tmp_path / "fake_agent.py", tmp_path / "mode"
    agent.write_text(_AGENT, encoding="utf-8")
    mode_file.write_text(mode, encoding="utf-8")
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        # Per session, as production builds every profile: the session is named in its own
        # environment, which is how the agent knows whom its envelopes speak for.
        profile_factories={
            PROFILE: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), PROTOCOL),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
            )
        },
        composers={"fake": ProviderDescriptor(PROFILE, "F", "Fake", composer=_COMPOSER)},
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates={PROFILE: adopt_templates()[ProfileId("claude")]},
    )
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, PROFILE, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            row.state,
            row.failure_code,
            row.failure_detail,
        )
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        assert TEMPLATE in await terminal.capture(successor), "the template was typed into it"
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        states = {record.session_id: record.state for record in await sessions.list_sessions()}
        if mode == "accept":
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert states[predecessor.session_id] is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert row.failure_code == "branch-mismatch"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert states[predecessor.session_id] is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        # Finished envelopes are removed, so the directory does not fill.
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


async def test_a_worktree_sessions_successor_starts_in_the_same_worktree(tmp_path: Path) -> None:
    """BL-116: a session working in its own worktree writes its `ready` there, the pass reads
    it there, and the successor is bound to the same worktree -- its pane starts there, never
    in the project's main checkout."""
    from datetime import UTC, datetime

    from remote_agents.adapters.sqlite.worktree_store import SQLiteWorktreeStore
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.domain.models import SessionDisplayIdentity, SessionRecord
    from remote_agents.ports.worktree_store import Worktree

    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    worktree = tmp_path / "worktrees" / "wt"
    subprocess.run(
        ["git", "-C", str(project), "worktree", "add", "-q", "-b", "ra/wt", str(worktree)],
        check=True,
    )
    agent, mode_file = tmp_path / "fake_agent.py", tmp_path / "mode"
    agent.write_text(_AGENT, encoding="utf-8")
    mode_file.write_text("accept", encoding="utf-8")
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    worktrees = SQLiteWorktreeStore(connection)
    folders = SessionFolders({PROJECT: project}, worktrees)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            PROFILE: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), PROTOCOL),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
            )
        },
        composers={"fake": ProviderDescriptor(PROFILE, "F", "Fake", composer=_COMPOSER)},
        folder_for=folders.folder_for,
    )
    sessions = SessionService(store, terminal, worktrees=worktrees)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates={PROFILE: adopt_templates()[ProfileId("claude")]},
        worktrees=worktrees,
    )
    rollovers = SQLiteRolloverStore(connection)
    # The session that made the worktree, long ended: the predecessor reuses its folder, as a
    # resume or an earlier successor does.
    maker = SessionRecord(
        SessionId.new(),
        PROJECT,
        PROFILE,
        SessionDisplayIdentity("opaque-editor", "fake", "regular", 1),
        SessionState.ENDED,
        datetime(2026, 10, 10, tzinfo=UTC),
    )
    await store.save(maker)
    await worktrees.record(
        Worktree(worktree, PROJECT, "ra/wt", "main", "a" * 40, {}, maker.created_at, None),
        bound_to=maker.session_id,
    )
    launched: list[SessionId] = []
    try:
        predecessor = (
            await sessions.launch(
                LaunchCommand(PROJECT, PROFILE, "pred", reuse_folder_of=maker.session_id)
            )
        ).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched and record.session_id != maker.session_id
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is RolloverState.COMPLETED:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is RolloverState.COMPLETED, (
            None if row is None else (row.state, row.failure_code, row.failure_detail)
        )
        successor = row.successor_session_id
        assert successor is not None
        bound = await worktrees.folder_for(successor)
        assert bound is not None and bound.path == worktree
        intent = (tmp_path / "i" / f"{successor}.json").read_text(encoding="utf-8")
        assert f'"cwd": "{worktree.resolve()}"' in intent, intent
        assert not (project / ".claude").exists(), "nothing was written in the main checkout"
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


#: The fake's folder-trust question, declared as a vertical declares its own -- for the test's
#: profile only. Its cursor rests on the affirmative, so the production answer is one `Enter`.
_TRUST = TrustDialog(
    question="Do you trust this fake folder?",
    affirmative="Yes, trust it",
    negative="No, exit",
    cursor="›",
    identifies_by="FAKE-TRUST-7f3",
)


async def test_a_trust_held_successor_is_typed_once_after_the_owner_trusts_it(
    tmp_path: Path,
) -> None:
    """DEC-125: the successor comes up on its folder-trust question; the rollover holds, types
    nothing into it, and carries on to completion once the owner trusts it from the bot.

    The dialog is the fake's own, declared through the production `TrustDialog` for the test's
    profile, so the production classifier, launch settle and answer path all run on it. Claude's
    real dialog text is pinned against its capture in `tests/provider_contract`, not here."""
    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file, ask = tmp_path / "fake_agent.py", tmp_path / "mode", tmp_path / "ask"
    agent.write_text(_AGENT, encoding="utf-8")
    mode_file.write_text("accept", encoding="utf-8")
    ask.write_text("no", encoding="utf-8")
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            PROFILE: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), PROTOCOL, str(ask)),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
            )
        },
        composers={"fake": ProviderDescriptor(PROFILE, "F", "Fake", composer=_COMPOSER)},
        trust_dialogs={str(PROFILE): _TRUST},
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates={PROFILE: adopt_templates()[ProfileId("claude")]},
    )
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []

    async def walk(until: RolloverState, *, passes: int = 60) -> object:
        row = None
        for _ in range(passes):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is until and row.successor_session_id is not None:
                return row
            await asyncio.sleep(0.2)
        raise AssertionError(
            None if row is None else (row.state, row.failure_code, row.failure_detail)
        )

    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, PROFILE, "pred"))).record
        launched.append(predecessor.session_id)
        ask.write_text("ask", encoding="utf-8")  # only the successor is asked
        await _type(terminal, predecessor.session_id, "handoff")

        held = await walk(RolloverState.SUCCESSOR_STARTING)
        successor = held.successor_session_id
        for _ in range(5):  # the hold stands, pass after pass
            await rollover_pass.run_once()
            await asyncio.sleep(0.2)
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.SUCCESSOR_STARTING
        states = {record.session_id: record.state for record in await sessions.list_sessions()}
        assert states[successor] is SessionState.UNTRUSTED
        assert states[predecessor.session_id] is SessionState.RUNNING, "untouched while held"
        screen = await terminal.capture(successor)
        assert "GOT:" not in screen and TEMPLATE not in screen, "nothing typed onto the dialog"
        assert len(launched) == 2, "exactly one successor"

        # The owner presses Trust: the call the bot's button makes, then the readiness re-read
        # the service runs, which is how an answered dialog is noticed.
        answer = await sessions.answer_trust(AnswerTrustCommand(successor, "trust-press-1"))
        assert answer.pressed
        for _ in range(50):
            states = {r.session_id: r.state for r in await sessions.refresh_readiness()}
            if states[successor] is SessionState.RUNNING:
                break
            await asyncio.sleep(0.2)
        assert states[successor] is SessionState.RUNNING

        done = await walk(RolloverState.COMPLETED)
        assert done.successor_session_id == successor
        assert (await terminal.capture(successor)).count(f"GOT: {TEMPLATE}") == 1
        states = {record.session_id: record.state for record in await sessions.list_sessions()}
        assert states[predecessor.session_id] is SessionState.ENDED
        assert await rollovers.continued_as(predecessor.session_id) == successor
        assert len(launched) == 2, "still exactly one successor"
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


CODEX = ProfileId("codex")
#: The Codex planning plugin's own spelling (staged-planning's
#: `plugins/codex/planning/skills/executing-plans/SKILL.md`), which the fake answers to -- kept
#: apart from the Codex vertical's `adopt_template`, as `TEMPLATE` is from Claude's, so a wrong
#: vertical string is a rollover that never adopts.
CODEX_TEMPLATE = f"$planning:executing-plans --adopt-handoff {HANDOFF}"

#: A fake Codex: it draws Codex's composer -- the `› ` row, its placeholder while empty, the
#: model line under it -- and redraws the whole screen on every key, as a TUI does, so the
#: production Codex `ComposerScreen` reads it. Raw mode, so `Enter` arrives as `\r` and the
#: draft is read back exactly as typed. `/exit` leaves a mark in the exits folder named for the
#: session, so a stop is shown to have arrived as the curated keys, not a kill.
_CODEX_AGENT = """
import json, os, sys, time, tty
from pathlib import Path

HANDOFF, MODE, FAIL_CODE, EXITS = sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
# Sub-plan 5 Task 3.2: told to, it opens on the captured hook review (BL-146) instead.
HOOKS = len(sys.argv) > 5 and Path(sys.argv[5]).read_text() == "hooks"
SCREEN = Path(sys.argv[6]).read_text().rstrip() if HOOKS else ""
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
log = ["READY"]


def envelope(event, suffix, **extra):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff",
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def draw(draft):
    # As codex-cli 0.163.0 draws it (`composed_skill_mention.txt`, and its idle screen beside
    # it): the hint line shows under the model line only while the composer is empty.
    screen = "\\r\\n".join(log[-12:]) + "\\r\\n\\r\\n"
    screen += "› " + (draft or "Ask Codex to do anything") + "\\r\\n"
    screen += "  fake-model default · " + Path.cwd().name
    if not draft:
        screen += "\\r\\n  ← for agents · ? for shortcuts"
    os.write(1, ("\\033[2J\\033[H" + screen).encode())


tty.setraw(0)
draft = ""
if HOOKS:
    # The real 0.171.0 screen, until the owner's Esc ("esc skip") dismisses it. Every other
    # key that arrives meanwhile is logged, so a key typed onto the dialog shows on screen.
    os.write(1, ("\\033[2J\\033[H" + SCREEN.replace("\\n", "\\r\\n")).encode())
    while True:
        data = os.read(0, 1024).decode(errors="replace")
        if not data:
            sys.exit(0)
        if data == "\\x1b":
            log.append("HOOKS: skipped")
            break
        log.append("ON DIALOG: " + repr(data))
        os.write(1, ("\\033[2J\\033[H" + SCREEN.replace("\\n", "\\r\\n")).encode())
        os.write(1, ("\\r\\n" + log[-1]).encode())
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    for key in data:
        if key in "\\r\\n":
            line, draft = draft, ""
            log.append("GOT: " + line)
            if line == "handoff":
                envelope("HANDOFF_READY", "ready")
            elif line == "$planning:executing-plans --adopt-handoff " + HANDOFF:
                if MODE.read_text() == "accept":
                    envelope("HANDOFF_ACCEPTED", "accepted")
                else:
                    envelope("HANDOFF_FAILED", "failed", failure_code=FAIL_CODE)
            elif line == "/exit":
                (EXITS / me).write_text("exit")
                sys.exit(0)
        elif key == "\\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


@pytest.mark.parametrize("mode", ["accept", "id-mismatch"])
async def test_a_codex_ready_rolls_over_to_a_codex_successor_typed_the_dollar_template(
    tmp_path: Path, mode: str
) -> None:
    """BL-123 for Codex: a fake Codex writes `ready`; the pass launches one Codex successor and
    types it the Codex vertical's `$` adopt message through the production Codex composer rules;
    on `accepted` the predecessor gets the curated `/exit Enter Enter` onto its idle composer,
    and on `failed: id-mismatch` it is left running."""
    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file, exits = tmp_path / "fake_codex.py", tmp_path / "mode", tmp_path / "exits"
    agent.write_text(_CODEX_AGENT, encoding="utf-8")
    mode_file.write_text("accept" if mode == "accept" else "fail", encoding="utf-8")
    exits.mkdir()
    (codex_profile,) = (p for p in closed_profiles() if p.profile_id == CODEX)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            CODEX: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), mode, str(exits)),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
                codex_profile.graceful_keys,
            )
        },
        # Codex's own composer rules, so the guarded send and the idle stop are judged as they
        # are on a real Codex pane.
        composers={
            "codex": ProviderDescriptor(CODEX, "C", "Codex", composer=codex_descriptor().composer)
        },
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
    )
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, CODEX, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            None if row is None else (row.state, row.failure_code, row.failure_detail)
        )
        # First, so a failure for any other reason is told apart from the one this case drives.
        assert row.failure_code == (None if mode == "accept" else "id-mismatch"), row
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert records[successor].profile_id == CODEX, "a Codex successor"
        screen = await terminal.capture(successor)
        assert f"GOT: {CODEX_TEMPLATE}" in screen, "the $ template was typed and submitted"
        assert "/planning:executing-plans" not in screen, "never Claude's spelling"
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        if mode == "accept":
            assert (exits / str(predecessor.session_id)).exists(), "stopped by its /exit"
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert records[predecessor.session_id].state is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert not (exits / str(predecessor.session_id)).exists(), "never sent the stop"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert records[predecessor.session_id].state is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        assert not (exits / str(successor)).exists()
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


# -- OpenCode rolls over beside Codex (rollover-root-causes Sub-plan 5 Task 1.3) ---------------

OPENCODE = ProfileId("opencode")
#: What staged-planning's OpenCode host tells a session it is adopted by -- "a request to run
#: `executing-plans` with `--adopt-handoff <id>`" -- spelled here apart from the vertical's
#: `adopt_template`, as `CODEX_TEMPLATE` is, so a wrong vertical string is a rollover that never
#: adopts.
OPENCODE_TEMPLATE = f"run the executing-plans skill with --adopt-handoff {HANDOFF}"

#: A fake OpenCode: it draws OpenCode 2.6.4's composer as `tests/fixtures/panes/opencode/idle.txt`
#: and `composed.txt` show it -- the `┃` box with the placeholder while empty, the draft wrapped
#: over `┃` rows while typed, the `Build · <model>` line, the `╹▀▀▀` bottom and the folder footer --
#: and redraws the whole screen on every key, so the production OpenCode `ComposerScreen` reads
#: it. Raw mode, so `Enter` arrives as `\r`. Its graceful stop is `C-c`, which leaves a mark in the
#: exits folder named for the session, so a stop is shown to have arrived as the curated key.
_OPENCODE_AGENT = """
import json, os, re, sqlite3, sys, time, tty
from datetime import datetime, timezone
from pathlib import Path

HANDOFF, MODE, FAIL_CODE, EXITS = sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
log = ["READY"]
WIDTH = 56
ASK = re.compile(r"Write a handoff note for a fresh session to `([^`]+)`")
READ = re.compile(r"Read `([^`]+)` and continue the work it describes\\. Work in `([^`]+)`")


def finished_turn():
    with sqlite3.connect(os.environ["FAKE_DATABASE"]) as store:
        store.execute(
            "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'completed', NULL, 'reported', ?)",
            (me, datetime.now(timezone.utc).isoformat()),
        )


def envelope(event, suffix, **extra):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff",
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def draw(draft):
    rows = log[-10:] + ["", "┃"]
    if draft:
        rows += ["┃  " + draft[i : i + WIDTH] for i in range(0, len(draft), WIDTH)]
    else:
        rows.append('┃  Ask anything… "What is the tech stack of this project?"')
    rows += ["┃", "┃  Build · fake-model", "╹" + "▀" * 60, "", "  " + Path.cwd().name + ":main"]
    os.write(1, ("\\033[2J\\033[H" + "\\r\\n".join(rows)).encode())


tty.setraw(0)
draft = ""
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    for key in data:
        if key == "\\x03":
            (EXITS / me).write_text("exit")
            sys.exit(0)
        if key in "\\r\\n":
            line, draft = draft, ""
            log.append("GOT: " + line)
            if line == "handoff":
                envelope("HANDOFF_READY", "ready")
            elif line == "run the executing-plans skill with --adopt-handoff " + HANDOFF:
                if MODE.read_text() == "accept":
                    envelope("HANDOFF_ACCEPTED", "accepted")
                else:
                    envelope("HANDOFF_FAILED", "failed", failure_code=FAIL_CODE)
            elif ASK.search(line):
                Path(ASK.search(line).group(1)).write_text("# Handoff\\nochre-42\\n")
            elif READ.search(line):
                note = Path(READ.search(line).group(1)).read_text().split("\\n")[1]
                log.append("NOTE SAYS: " + note)
                finished_turn()
        elif key == "\\x15":
            draft = ""
        elif key == "\\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


async def _opencode_rig(tmp_path: Path, mode: str):
    """An OpenCode predecessor over the production pass, terminal and OpenCode composer."""
    from remote_agents.adapters.agents.opencode import descriptor as opencode_descriptor

    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file = tmp_path / "fake_opencode.py", tmp_path / "mode"
    exits = tmp_path / "exits"
    agent.write_text(_OPENCODE_AGENT, encoding="utf-8")
    mode_file.write_text("accept" if mode == "accept" else "fail", encoding="utf-8")
    exits.mkdir()
    (opencode_profile,) = (p for p in closed_profiles() if p.profile_id == OPENCODE)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            OPENCODE: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), mode, str(exits)),
                {
                    "PATH": os.environ["PATH"],
                    SESSION_ID_VARIABLE: str(session_id),
                    "FAKE_DATABASE": str(tmp_path / "sessions.sqlite3"),
                },
                "READY",
                opencode_profile.graceful_keys,
            )
        },
        # OpenCode's own composer rules, so the guarded send and the idle stop are judged as
        # they are on a real OpenCode pane.
        composers={
            "opencode": ProviderDescriptor(
                OPENCODE, "O", "OpenCode", composer=opencode_descriptor().composer
            )
        },
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
        note_rollable=profiles_that_roll_over_with_a_note(),
    )
    return project, exits, socket, gateway, connection, terminal, sessions, rollover_pass


@pytest.mark.parametrize("mode", ["accept", "id-mismatch"])
async def test_an_opencode_ready_rolls_over_to_an_opencode_successor_typed_plain_text(
    tmp_path: Path, mode: str
) -> None:
    """BL-123 for OpenCode: a fake OpenCode writes `ready`; the pass launches one OpenCode
    successor and types it the OpenCode vertical's plain-text adopt request through the
    production OpenCode composer rules; on `accepted` the predecessor gets its curated `C-c`
    onto its idle composer, and on `failed: id-mismatch` it is left running."""
    (
        project,
        exits,
        socket,
        gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _opencode_rig(tmp_path, mode)
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, OPENCODE, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            None if row is None else (row.state, row.failure_code, row.failure_detail)
        )
        # First, so a failure for any other reason is told apart from the one this case drives.
        assert row.failure_code == (None if mode == "accept" else "id-mismatch"), row
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert records[successor].profile_id == OPENCODE, "an OpenCode successor"
        screen = await terminal.capture(successor)
        assert f"GOT: {OPENCODE_TEMPLATE}" in screen, "the plain-text request was typed and sent"
        assert "/planning:" not in screen and "$planning:" not in screen, "no other agent's form"
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        if mode == "accept":
            assert (exits / str(predecessor.session_id)).exists(), "stopped by its C-c"
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert records[predecessor.session_id].state is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert not (exits / str(predecessor.session_id)).exists(), "never sent the stop"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert records[predecessor.session_id].state is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        assert not (exits / str(successor)).exists()
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


# -- a session whose writer works in another repo (DEC-131) ----------------------------------


async def _pane_path(socket: str, gateway: TmuxGateway, session_id: SessionId) -> Path:
    (pane,) = [p for p in (await gateway.inventory()).managed if p.session_id == session_id]
    shown = await asyncio.create_subprocess_exec(
        "tmux", "-L", socket, "display-message", "-p", "-t", pane.pane_id,
        "#{pane_current_path}", stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    out, _ = await shown.communicate()
    return Path(out.decode().strip()).resolve()


async def _reported_root_run(tmp_path: Path, cue: str, passes: int):
    """Two checkouts: A is the project, B is where the writer works. The fake agent asks the
    real identity command -- this checkout's interpreter, under a throwaway HOME -- so the root
    it reports lands where the pass reads it."""
    import subprocess

    from remote_agents.adapters.agents.reported_roots import FileReportedRoots
    from remote_agents.adapters.sqlite.folder_bindings import SQLiteFolderBindings
    from remote_agents.adapters.tmux.profiles import supervisor_id_command
    from remote_agents.adapters.workflow.roots import acceptable_root
    from remote_agents.application.session_folders import SessionFolders
    from remote_agents.ports.session_identity import SUPERVISOR_ID_COMMAND_VARIABLE
    from remote_agents.production import ProductionPaths

    project, elsewhere, home = tmp_path / "opaque-editor", tmp_path / "elsewhere", tmp_path / "home"
    for repo in (project, elsewhere):
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True, timeout=60)
    home.mkdir()
    elsewhere = elsewhere.resolve()
    agent, mode_file = tmp_path / "fake_agent.py", tmp_path / "mode"
    agent.write_text(_AGENT, encoding="utf-8")
    mode_file.write_text("accept", encoding="utf-8")
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(connection)
    folders = SQLiteFolderBindings(connection, accept=acceptable_root)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            PROFILE: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), PROTOCOL),
                {
                    "PATH": os.environ["PATH"],
                    "HOME": str(home),
                    # The other repo, named here: a path typed as a cue wraps the composer.
                    "FAKE_ELSEWHERE": str(elsewhere),
                    SESSION_ID_VARIABLE: str(session_id),
                    SUPERVISOR_ID_COMMAND_VARIABLE: supervisor_id_command(),
                },
                "READY",
            )
        },
        composers={"fake": ProviderDescriptor(PROFILE, "F", "Fake", composer=_COMPOSER)},
        folder_for=SessionFolders({PROJECT: project}, None, folders).folder_for,
    )
    sessions = SessionService(store, terminal, folder_bindings=folders)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates={PROFILE: adopt_templates()[ProfileId("claude")]},
        reported=FileReportedRoots(
            ProductionPaths.for_home(home).activity_directory, accept=acceptable_root
        ),
        folders=folders,
    )
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    result = {}
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, PROFILE, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, cue)
        row = None
        for _ in range(passes):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is RolloverState.COMPLETED:
                break
            await asyncio.sleep(0.2)
        states = {r.session_id: r.state for r in await sessions.list_sessions()}
        result = {
            "row": row,
            "launched": list(launched),
            "predecessor": predecessor.session_id,
            "states": states,
            "elsewhere": elsewhere,
            "project": project.resolve(),
            "successor_path": (
                await _pane_path(socket, gateway, row.successor_session_id)
                if row is not None and row.successor_session_id is not None
                else None
            ),
        }
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()
    return result


async def test_a_reported_root_rolls_over_to_one_successor_started_there(tmp_path: Path) -> None:
    """The writer worked in B and said so through the real verb: the `ready` under B opens the
    rollover, exactly one successor starts with its pane in B, and its `accepted` under B stops
    the predecessor."""
    run = await _reported_root_run(tmp_path, "handoff-elsewhere", passes=60)

    row = run["row"]
    assert row is not None and row.state is RolloverState.COMPLETED, row
    assert len(run["launched"]) == 2, "exactly one successor"
    assert run["successor_path"] == run["elsewhere"]
    assert run["states"][run["predecessor"]] is SessionState.ENDED
    assert not list((run["elsewhere"] / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))


async def test_a_ready_under_an_unreported_root_opens_nothing(tmp_path: Path) -> None:
    """The same `ready`, written under B by a session that never reported B: B is no root of
    its, so nothing opens and nothing launches (DEC-115)."""
    run = await _reported_root_run(tmp_path, "unreported-handoff-elsewhere", passes=10)

    assert run["row"] is None
    assert run["launched"] == [run["predecessor"]]
    assert run["states"][run["predecessor"]] is SessionState.RUNNING
    # It was there to be ignored, not missing: the fake wrote it.
    assert (run["elsewhere"] / ".claude" / "handoffs" / f"{HANDOFF}.ready.json").is_file()


# -- Sub-plan 5 Task 3.2: a Codex successor on the hook review (BL-146) -----------------------

_HOOKS_SCREEN = (
    Path(__file__).resolve().parents[1] / "fixtures/panes/codex/dialog_hooks_review_0171.txt"
)


async def test_a_codex_successor_on_a_hook_review_is_held_and_typed_once_after_it(
    tmp_path: Path,
) -> None:
    """The successor opens on "Hooks need review": nothing is typed, the predecessor's row says
    the rollover is held for it, and once the owner's Esc dismisses it in the pane the `$`
    template goes in once and the rollover completes. Codex's own composer and owner-dialog
    declarations, read by the production classifier, launch settle and pass."""
    from remote_agents.application.rollover_book import RolloverBook
    from remote_agents.application.session_views import rollover_marks, rollover_note

    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file, exits = tmp_path / "fake_codex.py", tmp_path / "mode", tmp_path / "exits"
    hooks = tmp_path / "hooks"
    agent.write_text(_CODEX_AGENT, encoding="utf-8")
    mode_file.write_text("accept", encoding="utf-8")
    hooks.write_text("no", encoding="utf-8")
    exits.mkdir()
    (codex_profile,) = (p for p in closed_profiles() if p.profile_id == CODEX)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            CODEX: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (
                    sys.executable,
                    str(agent),
                    HANDOFF,
                    str(mode_file),
                    "accept",
                    str(exits),
                    str(hooks),
                    str(_HOOKS_SCREEN),
                ),
                {"PATH": os.environ["PATH"], SESSION_ID_VARIABLE: str(session_id)},
                "READY",
                codex_profile.graceful_keys,
            )
        },
        composers={
            "codex": ProviderDescriptor(CODEX, "C", "Codex", composer=codex_descriptor().composer)
        },
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
    )
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []

    async def walk(until: RolloverState, *, passes: int = 60) -> object:
        row = None
        for _ in range(passes):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is until and row.successor_session_id is not None:
                return row
            await asyncio.sleep(0.2)
        raise AssertionError(
            None if row is None else (row.state, row.failure_code, row.failure_detail)
        )

    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, CODEX, "pred"))).record
        launched.append(predecessor.session_id)
        hooks.write_text("hooks", encoding="utf-8")  # only the successor opens on it
        await _type(terminal, predecessor.session_id, "handoff")

        held = await walk(RolloverState.SUCCESSOR_STARTING)
        successor = held.successor_session_id
        for _ in range(5):  # the hold stands, pass after pass
            await rollover_pass.run_once()
            await asyncio.sleep(0.2)
        (row,) = rollovers._select("1 = 1", ())
        assert row.state is RolloverState.SUCCESSOR_STARTING, (row.state, row.failure_code)
        listed = tuple(await sessions.list_sessions())
        states = {record.session_id: record.state for record in listed}
        assert states[predecessor.session_id] is SessionState.RUNNING, "untouched while held"
        assert states[successor] in (SessionState.RUNNING, SessionState.STARTING)
        marks = await rollover_marks(RolloverBook(rollovers), listed)
        note = rollover_note(marks[str(predecessor.session_id)])
        # Its first piece; the route (`<project> → <project>`) follows, as on every rollover row.
        assert note is not None and note.split(" · ")[0] == (
            "rollover held - successor waits on a hook review"
        ), note
        assert await terminal.owner_dialog(successor) == "a hook review"
        screen = await terminal.capture(successor)
        assert "Hooks need review" in screen
        assert "ON DIALOG" not in screen and "GOT:" not in screen, "nothing typed onto it"
        assert len(launched) == 2, "exactly one successor"

        # The owner answers in the pane: its Esc, "esc skip".
        await gateway.send_keys(successor, ("Escape",))

        done = await walk(RolloverState.COMPLETED)
        assert done.successor_session_id == successor
        screen = await terminal.capture(successor)
        assert "HOOKS: skipped" in screen
        assert "ON DIALOG" not in screen, "the template was never typed into the dialog"
        assert screen.count(f"GOT: {CODEX_TEMPLATE}") == 1
        states = {record.session_id: record.state for record in await sessions.list_sessions()}
        assert states[predecessor.session_id] is SessionState.ENDED
        assert await rollovers.continued_as(predecessor.session_id) == successor
        assert len(launched) == 2, "still exactly one successor"
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


# -- Grok rolls over beside Codex (backlog-sweep Sub-plan 3 Task 3.3) --------------------------

CURSOR_AGENT = ProfileId("cursor-agent")
#: What staged-planning's Grok host adopts by: Claude Code's command spelling, measured adopting
#: on Grok 2.0.25 (`docs/acceptance-2026-12-18-grok-rollover.md`). Spelled here apart from the
#: Grok program's `adopt_template`, as `CODEX_TEMPLATE` is, so a wrong declared string is a
#: rollover that never adopts.
GROK_TEMPLATE = f"/planning:executing-plans --adopt-handoff {HANDOFF}"
_GROK_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grok_migration"

#: A fake Grok Build: it draws Grok 2.0.25's composer -- the rounded box with its `│ ❯ ` row,
#: and the bottom border, status and hint rows taken from the recorded 50-column capture
#: (`adopt_line_pasted_50.txt`) -- sized to its pane, and redraws on every key. A `/` that
#: arrives alone on an empty draft, as one key typed by hand, opens Grok's command menu above
#: the box with `/memory` first (`command_menu_open_120.txt`), so `Enter` there runs that entry:
#: a send that typed the adopt line key by key would never adopt. A paste, as the guarded send
#: types, opens none. `Ctrl+D` shows Grok's `Ctrl+d:press again to quit` notice in place of the
#: hint row (`exit_confirm_50.txt`) and a second one quits, leaving a mark in the exits folder;
#: any other key clears the notice, so the two must arrive as Grok's curated stop sends them.
#: A draft wider than the box shows its end under a scroll bar, as Grok's welcome screen does at
#: 80x24 (`draft_scrolled_welcome_80.txt`). Asked for a handoff note it writes one, and told to
#: read one it reports a finished turn as the hook drain records it.
_GROK_AGENT = """
import json, os, re, shutil, sqlite3, sys, time, tty
from datetime import datetime, timezone
from pathlib import Path

HANDOFF, MODE, FAIL_CODE, EXITS, CAPTURE = (
    sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), Path(sys.argv[5])
)
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
recorded = CAPTURE.read_text(encoding="utf-8").rstrip("\\n").split("\\n")
bottom = next(line for line in recorded if line.startswith("  \\u2570"))
label = bottom[bottom.index(" Grok"):bottom.rindex("\\u2500\\u256f")]
below = recorded[recorded.index(bottom) + 1:]
log = ["READY"]
menu = False
quitting = False
ASK = re.compile(r"Write a handoff note for a fresh session to `([^`]+)`")
READ = re.compile(r"Read `([^`]+)` and continue the work it describes\\. Work in `([^`]+)`")


def finished_turn():
    with sqlite3.connect(os.environ["FAKE_DATABASE"]) as store:
        store.execute(
            "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'completed', NULL, 'reported', ?)",
            (me, datetime.now(timezone.utc).isoformat()),
        )


def envelope(event, suffix, **extra):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff",
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def draw(draft):
    width = shutil.get_terminal_size((80, 24)).columns
    inner = width - 4
    rows = list(log[-10:]) + [""]
    if menu:
        rows += ["  " + "\\u2500" * inner, "    \\u276f /memory   Edit memory",
                 "      /personas   Switch persona", "  " + "\\u2500" * inner]
    rows.append("  \\u256d" + "\\u2500" * (inner - 2) + "\\u256e")
    text = "\\u276f " + draft
    if len(text) > inner - 3:
        text = "\\u276f " + draft[-(inner - 9):].ljust(inner - 7) + "\\u2588 "
    rows.append("  \\u2502 " + text.ljust(inner - 3) + "\\u2502")
    rows.append("  \\u2570" + "\\u2500" * (inner - 3 - len(label)) + label + "\\u2500\\u256f")
    rows += ["", "  Ctrl+d:press again to quit"] if quitting else below
    os.write(1, ("\\033[2J\\033[H" + "\\r\\n".join(rows)).encode())


tty.setraw(0)
draft = ""
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    if data == "/" and not draft:
        menu = True
    for key in data:
        if key == "\\x04":
            if quitting:
                (EXITS / me).write_text("quit")
                sys.exit(0)
            quitting = True
            continue
        quitting = False
        if key in "\\r\\n":
            line, draft = ("/memory" if menu else draft), ""
            menu = False
            log.append("GOT: " + line)
            if line == "handoff":
                envelope("HANDOFF_READY", "ready")
            elif line == "/planning:executing-plans --adopt-handoff " + HANDOFF:
                if MODE.read_text() == "accept":
                    envelope("HANDOFF_ACCEPTED", "accepted")
                else:
                    envelope("HANDOFF_FAILED", "failed", failure_code=FAIL_CODE)
            elif ASK.search(line):
                Path(ASK.search(line).group(1)).write_text("# Handoff\\nochre-42\\n")
            elif READ.search(line):
                note = Path(READ.search(line).group(1)).read_text().split("\\n")[1]
                log.append("NOTE SAYS: " + note)
                finished_turn()
        elif key == "\\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


async def _grok_rig(tmp_path: Path, mode: str):
    """A Grok predecessor, ready to hand off, over the production pass and terminal."""
    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file, exits = tmp_path / "fake_grok.py", tmp_path / "mode", tmp_path / "exits"
    agent.write_text(_GROK_AGENT, encoding="utf-8")
    mode_file.write_text("accept" if mode == "accept" else "fail", encoding="utf-8")
    exits.mkdir()
    (cursor_profile,) = (p for p in closed_profiles() if p.profile_id == CURSOR_AGENT)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    connection = open_database(tmp_path / "sessions.sqlite3")
    generations = SQLiteCliGenerations(connection)
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            CURSOR_AGENT: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (
                    sys.executable,
                    str(agent),
                    HANDOFF,
                    str(mode_file),
                    mode,
                    str(exits),
                    str(_GROK_FIXTURES / "adopt_line_pasted_50.txt"),
                ),
                {
                    "PATH": os.environ["PATH"],
                    SESSION_ID_VARIABLE: str(session_id),
                    "FAKE_DATABASE": str(tmp_path / "sessions.sqlite3"),
                },
                "[unified]",
                cursor_profile.graceful_keys,
            )
        },
        # Every program's production screens, keyed as the pane's controls are: the pane is
        # typed into as Grok only once the store binds it to Grok.
        composers=profile_composers(),
        trust_dialogs=profile_trust_dialogs(),
        generation_of=generations.generation_of,
    )

    async def bind_grok(session_id: SessionId, _profile: ProfileId) -> None:
        # The fake runs as `python`, so the production reader would leave it unverified; the
        # binding it would make for a real `grok` binary is made here instead.
        await generations.bind(session_id, GROK_PROGRAM, GenerationSource.LAUNCH)

    sessions = SessionService(SQLiteSessionStore(connection), terminal, after_launch=bind_grok)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
        note_rollable=profiles_that_roll_over_with_a_note(),
    )
    return project, exits, socket, gateway, connection, terminal, sessions, rollover_pass


@pytest.mark.parametrize("mode", ["accept", "id-mismatch"])
async def test_a_grok_ready_rolls_over_to_a_grok_successor_typed_grok_s_line_once(
    tmp_path: Path, mode: str
) -> None:
    """BL-123 for Grok: a `cursor-agent` session bound to Grok writes `ready`; the pass launches
    one successor, bound to Grok, and types it Grok's adopt line once through Grok's production
    composer rules (a paste, which opens no command menu); on `accepted` the predecessor gets
    Grok's curated `Ctrl+D Ctrl+D` onto its idle composer, the second on the quit notice the first
    drew, and on `failed: id-mismatch` it is left running."""
    (
        project,
        exits,
        socket,
        gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _grok_rig(tmp_path, mode)
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, CURSOR_AGENT, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            None if row is None else (row.state, row.failure_code, row.failure_detail),
            await terminal.capture(predecessor.session_id),
        )
        assert row.failure_code == (None if mode == "accept" else "id-mismatch"), row
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert records[successor].profile_id == CURSOR_AGENT
        assert records[successor].cli_generation == GROK_PROGRAM, "a Grok successor"
        screen = await terminal.capture(successor)
        assert screen.count(f"GOT: {GROK_TEMPLATE}") == 1, "Grok's line, typed once"
        assert "GOT: /memory" not in screen, "no command menu ran in its place"
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        if mode == "accept":
            assert (exits / str(predecessor.session_id)).exists(), "stopped by Ctrl+D, twice"
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert records[predecessor.session_id].state is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert not (exits / str(predecessor.session_id)).exists(), "never sent the stop"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert records[predecessor.session_id].state is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        assert not (exits / str(successor)).exists()
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


async def test_a_note_rolls_a_grok_session_over_to_a_grok_successor(tmp_path: Path) -> None:
    """BL-170 for Grok: asked once, the predecessor writes its note; the successor is typed the
    note's path through a box that shows only its end, and its finished turn ends the predecessor
    by `Ctrl+D` twice. On the declared profiles, so Grok's own flag is what lets it start."""
    (
        project,
        exits,
        socket,
        gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _grok_rig(tmp_path, "note")
    rollovers = SQLiteRolloverStore(connection)
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, CURSOR_AGENT, "pred"))).record
        asked = await rollovers.request(
            predecessor.session_id,
            project_id=PROJECT,
            profile_id=CURSOR_AGENT,
            at=predecessor.created_at,
            kind=RolloverKind.NOTE,
        )
        assert asked is not None
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            row = await rollovers.get(asked.id)
            if row is not None and row.state in TERMINAL:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is RolloverState.COMPLETED, (
            row,
            await terminal.capture(predecessor.session_id),
        )
        successor = row.successor_session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert successor is not None and set(records) == {predecessor.session_id, successor}
        assert records[successor].cli_generation == GROK_PROGRAM
        assert "NOTE SAYS: ochre-42" in await terminal.capture(successor)
        assert records[predecessor.session_id].state is SessionState.ENDED
        assert (exits / str(predecessor.session_id)).exists(), "stopped by Ctrl+D, twice"
        assert not (exits / str(successor)).exists()
        assert not list(project.glob(".remote-agents-note-*")), "the note's folder is removed"
    finally:
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


async def test_a_note_rolls_an_opencode_session_over_to_an_opencode_successor(
    tmp_path: Path,
) -> None:
    """BL-170 for OpenCode, on its declared flag and its own composer: the request and the note's
    path are each typed once over several box rows, and `Ctrl+C` ends the predecessor only after
    the successor's finished turn."""
    (
        project,
        exits,
        socket,
        _gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _opencode_rig(tmp_path, "note")
    rollovers = SQLiteRolloverStore(connection)
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, OPENCODE, "pred"))).record
        asked = await rollovers.request(
            predecessor.session_id,
            project_id=PROJECT,
            profile_id=OPENCODE,
            at=predecessor.created_at,
            kind=RolloverKind.NOTE,
        )
        assert asked is not None
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            row = await rollovers.get(asked.id)
            if row is not None and row.state in TERMINAL:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is RolloverState.COMPLETED, (
            row,
            await terminal.capture(predecessor.session_id),
        )
        successor = row.successor_session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert successor is not None and set(records) == {predecessor.session_id, successor}
        assert records[successor].profile_id == OPENCODE
        assert "NOTE SAYS: ochre-42" in await terminal.capture(successor)
        assert records[predecessor.session_id].state is SessionState.ENDED
        assert (exits / str(predecessor.session_id)).exists(), "stopped by its Ctrl+C"
        assert not (exits / str(successor)).exists()
        assert not list(project.glob(".remote-agents-note-*")), "the note's folder is removed"
    finally:
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


# -- Pi rolls over beside the others (backlog-sweep Sub-plan 2 Task 3.2) ----------------------

PI = ProfileId("pi")

#: What staged-planning's Pi host adopts by: Pi's own `/skill:` invocation, measured adopting on
#: Pi 1.12.0 (`docs/acceptance-pi-plan-rollover.md`). Spelled here apart from the vertical's
#: `adopt_template`, as `CODEX_TEMPLATE` is, so a wrong declared string is a rollover that never
#: adopts.
PI_TEMPLATE = f"/skill:executing-plans --adopt-handoff {HANDOFF}"

#: A fake Pi: it draws Pi 0.85.1's prompt box as `tests/fixtures/panes/pi/idle_quiet.txt` shows
#: it -- a full-width rule, an empty row, a rule, the folder row and the context figure row -- and
#: redraws the whole screen on every key, so the production Pi `ComposerScreen` reads it. Raw
#: mode, so `Enter` arrives as `\r`. Its graceful stop is Pi's curated `C-c` then `C-d`: `C-c`
#: empties the box, and `C-d` ends Pi from an empty box, leaving a mark in the exits folder named
#: for the session. Asked for a handoff note it writes one, and told to read one it reports a
#: finished turn as the activity drain records it. Told `handoff` it writes a ready envelope, and
#: shown the plan adoption line it writes accepted or failed.
_PI_AGENT = """
import json, os, re, sqlite3, sys, time, tty
from datetime import datetime, timezone
from pathlib import Path

EXITS = Path(sys.argv[1])
HANDOFF = sys.argv[2] if len(sys.argv) > 2 else ""
MODE = Path(sys.argv[3]) if len(sys.argv) > 3 else None
FAIL_CODE = sys.argv[4] if len(sys.argv) > 4 else "id-mismatch"
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
log = ["READY"]
ASK = re.compile(r"Write a handoff note for a fresh session to `([^`]+)`")
READ = re.compile(r"Read `([^`]+)` and continue the work it describes\\. Work in `([^`]+)`")


def finished_turn():
    with sqlite3.connect(os.environ["FAKE_DATABASE"]) as store:
        store.execute(
            "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'completed', NULL, 'reported', ?)",
            (me, datetime.now(timezone.utc).isoformat()),
        )


def envelope(event, suffix, **extra):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff",
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def draw(draft):
    rule = "─" * 80
    rows = log[-10:] + ["", rule]
    rows.append(draft if draft else "")
    rows += [rule, "~/project", "0.0%/128k (auto)  fake-model"]
    os.write(1, ("\\033[2J\\033[H" + "\\r\\n".join(rows)).encode())


tty.setraw(0)
draft = ""
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    for key in data:
        if key == "\\x03":
            draft = ""
        elif key == "\\x04":
            (EXITS / me).write_text("quit")
            sys.exit(0)
        elif key in "\\r\\n":
            line, draft = draft, ""
            log.append("GOT: " + line)
            if line == "handoff" and HANDOFF:
                envelope("HANDOFF_READY", "ready")
            elif HANDOFF and line == "/skill:executing-plans --adopt-handoff " + HANDOFF:
                if MODE.read_text() == "accept":
                    envelope("HANDOFF_ACCEPTED", "accepted")
                else:
                    envelope("HANDOFF_FAILED", "failed", failure_code=FAIL_CODE)
            elif ASK.search(line):
                Path(ASK.search(line).group(1)).write_text("# Handoff\\nochre-42\\n")
            elif READ.search(line):
                note = Path(READ.search(line).group(1)).read_text().split("\\n")[1]
                log.append("NOTE SAYS: " + note)
                finished_turn()
        elif key == "\\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


async def _pi_rig(tmp_path: Path, mode: str | None = None):
    """A Pi predecessor over the production pass, terminal and Pi composer."""
    from remote_agents.adapters.agents.pi import descriptor as pi_descriptor

    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, exits = tmp_path / "fake_pi.py", tmp_path / "exits"
    agent.write_text(_PI_AGENT, encoding="utf-8")
    exits.mkdir()
    extra = ()
    if mode is not None:
        mode_file = tmp_path / "mode"
        mode_file.write_text("accept" if mode == "accept" else "fail", encoding="utf-8")
        extra = (HANDOFF, str(mode_file), mode)
    (pi_profile,) = (p for p in closed_profiles() if p.profile_id == PI)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            PI: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), str(exits), *extra),
                {
                    "PATH": os.environ["PATH"],
                    SESSION_ID_VARIABLE: str(session_id),
                    "FAKE_DATABASE": str(tmp_path / "sessions.sqlite3"),
                },
                "%/",
                pi_profile.graceful_keys,
            )
        },
        # Pi's own composer rules, so the guarded send and the idle stop are judged as they
        # are on a real Pi pane.
        composers={"pi": ProviderDescriptor(PI, "P", "Pi", composer=pi_descriptor().composer)},
        trust_dialogs=profile_trust_dialogs(),
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
        note_rollable=profiles_that_roll_over_with_a_note(),
    )
    return project, exits, socket, gateway, connection, terminal, sessions, rollover_pass


async def test_a_note_rolls_a_pi_session_over_to_a_pi_successor(tmp_path: Path) -> None:
    """BL-183's note half: asked once, the fake Pi writes its note; the successor is typed the
    note's path through Pi's production composer rules; its finished turn ends the predecessor by
    Pi's curated `C-c` then `C-d`. On the declared profiles, so Pi's own flag lets it start."""
    (
        project,
        exits,
        socket,
        _gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _pi_rig(tmp_path)
    rollovers = SQLiteRolloverStore(connection)
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, PI, "pred"))).record
        asked = await rollovers.request(
            predecessor.session_id,
            project_id=PROJECT,
            profile_id=PI,
            at=predecessor.created_at,
            kind=RolloverKind.NOTE,
        )
        assert asked is not None
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            row = await rollovers.get(asked.id)
            if row is not None and row.state in TERMINAL:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is RolloverState.COMPLETED, (
            row,
            await terminal.capture(predecessor.session_id),
        )
        successor = row.successor_session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert successor is not None and set(records) == {predecessor.session_id, successor}
        assert records[successor].profile_id == PI
        assert "NOTE SAYS: ochre-42" in await terminal.capture(successor)
        assert records[predecessor.session_id].state is SessionState.ENDED
        assert (exits / str(predecessor.session_id)).exists(), "stopped by Pi's Ctrl+D"
        assert not (exits / str(successor)).exists()
        assert not list(project.glob(".remote-agents-note-*")), "the note's folder is removed"
    finally:
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


@pytest.mark.parametrize("mode", ["accept", "id-mismatch"])
async def test_a_pi_ready_rolls_over_to_a_pi_successor_typed_pi_s_skill_line(
    tmp_path: Path, mode: str
) -> None:
    """BL-183's plan half: a fake Pi writes `ready`; the pass launches one Pi successor and types
    it the Pi vertical's `/skill:` adopt line once through Pi's production composer rules; on
    `accepted` the predecessor gets Pi's curated `C-c` then `C-d` and ends, and on `failed:
    id-mismatch` it is left running."""
    (
        project,
        exits,
        socket,
        gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _pi_rig(tmp_path, mode)
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, PI, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            None if row is None else (row.state, row.failure_code, row.failure_detail),
            await terminal.capture(predecessor.session_id),
        )
        assert row.failure_code == (None if mode == "accept" else "id-mismatch"), row
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert records[successor].profile_id == PI, "a Pi successor"
        screen = await terminal.capture(successor)
        assert screen.count(f"GOT: {PI_TEMPLATE}") == 1, "Pi's skill line, typed once"
        assert "GOT: /planning:" not in screen and "GOT: $planning:" not in screen
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        if mode == "accept":
            assert (exits / str(predecessor.session_id)).exists(), "stopped by Pi's Ctrl-D"
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert records[predecessor.session_id].state is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert not (exits / str(predecessor.session_id)).exists(), "never sent the stop"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert records[predecessor.session_id].state is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        assert not (exits / str(successor)).exists()
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


# -- Antigravity rolls over beside Pi (backlog-sweep Sub-plan 7 Task 2.2) ----------------------

AGY = ProfileId("agy")
#: What staged-planning's Antigravity host adopts by: its `/executing-plans` skill command,
#: measured adopting on Antigravity 1.6.4 (`docs/acceptance-agy-plan-rollover.md`). Spelled here
#: apart from the vertical's `adopt_template`, as `CODEX_TEMPLATE` is, so a wrong declared string
#: is a rollover that never adopts.
AGY_TEMPLATE = f"/executing-plans --adopt-handoff {HANDOFF}"

#: A fake Antigravity: it draws Antigravity 1.6.4's box from `tests/fixtures/panes/agy/idle.txt`
#: and `menu_arguments.txt` -- the rule, the `>` row with the draft, the rule carrying `ctx 0%`,
#: and the footer row -- and redraws the whole screen on every key, so the production Antigravity
#: `ComposerScreen` reads it. Raw mode, so `Enter` arrives as `\r`. `Ctrl+D` shows the exit notice
#: and a second `Ctrl+D` ends it from there, leaving a mark in the exits folder named for the
#: session. Told `handoff` it writes a ready envelope, and shown the plan adoption line it writes
#: accepted or failed.
_AGY_AGENT = """
import json, os, re, sqlite3, sys, time, tty
from datetime import datetime, timezone
from pathlib import Path

HANDOFF, MODE, FAIL_CODE, EXITS = sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
me = os.environ["REMOTE_AGENTS_SESSION_ID"]
handoffs = Path.cwd() / ".claude" / "handoffs"
log = ["READY"]
quitting = False
ASK = re.compile(r"Write a handoff note for a fresh session to `([^`]+)`")
READ = re.compile(r"Read `([^`]+)` and continue the work it describes\\. Work in `([^`]+)`")


def finished_turn():
    with sqlite3.connect(os.environ["FAKE_DATABASE"]) as store:
        store.execute(
            "INSERT INTO agent_activity(session_id, kind, detail, confidence, observed_at)"
            " VALUES (?, 'completed', NULL, 'reported', ?)",
            (me, datetime.now(timezone.utc).isoformat()),
        )


def envelope(event, suffix, **extra):
    handoffs.mkdir(parents=True, exist_ok=True)
    body = {
        "protocol": "planning-handoff",
        "version": 1,
        "event": event,
        "handoff_id": HANDOFF,
        "managed_session_id": me,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "plan": "/work/plan.md",
        **extra,
    }
    (handoffs / f"{HANDOFF}.{suffix}.json").write_text(json.dumps(body))


def draw(draft):
    rule = "\\u2500" * 50
    lower = "\\u2500" * 26 + " ctx 0% \\u2500\\u2500"
    rows = log[-10:] + ["", rule, "> " + draft if draft else ">", lower]
    if quitting:
        rows.append("press ctrl+d again to exit")
    else:
        rows.append("    Gemini Helium \\u00b7 high")
    os.write(1, ("\\033[2J\\033[H" + "\\r\\n".join(rows)).encode())


tty.setraw(0)
draft = ""
draw(draft)
while True:
    data = os.read(0, 1024).decode(errors="replace")
    if not data:
        break
    for key in data:
        if key == "\\x04":
            if quitting:
                (EXITS / me).write_text("quit")
                sys.exit(0)
            quitting = True
            continue
        quitting = False
        if key in "\\r\\n":
            line, draft = draft, ""
            log.append("GOT: " + line)
            if line == "handoff":
                envelope("HANDOFF_READY", "ready")
            elif line == "/executing-plans --adopt-handoff " + HANDOFF:
                if MODE.read_text() == "accept":
                    envelope("HANDOFF_ACCEPTED", "accepted")
                else:
                    envelope("HANDOFF_FAILED", "failed", failure_code=FAIL_CODE)
            elif ASK.search(line):
                Path(ASK.search(line).group(1)).write_text("# Handoff\\nochre-42\\n")
            elif READ.search(line):
                note = Path(READ.search(line).group(1)).read_text().split("\\n")[1]
                log.append("NOTE SAYS: " + note)
                finished_turn()
        elif key == "\\x15":
            draft = ""
        elif key == "\\x7f":
            draft = draft[:-1]
        elif key.isprintable():
            draft += key
    draw(draft)
"""


async def _agy_rig(tmp_path: Path, mode: str):
    """An Antigravity predecessor over the production pass, terminal and Antigravity composer."""
    from remote_agents.adapters.agents.agy import descriptor as agy_descriptor

    project = tmp_path / "opaque-editor"
    _git_fixture(project)
    agent, mode_file, exits = tmp_path / "fake_agy.py", tmp_path / "mode", tmp_path / "exits"
    agent.write_text(_AGY_AGENT, encoding="utf-8")
    mode_file.write_text("accept" if mode == "accept" else "fail", encoding="utf-8")
    exits.mkdir()
    (agy_profile,) = (p for p in closed_profiles() if p.profile_id == AGY)
    socket = owned_socket()
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "i")
    terminal = TmuxTerminal(
        gateway,
        {PROJECT: project},
        {},
        startup_timeout=10.0,
        profile_factories={
            AGY: lambda session_id, _remote_control, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), HANDOFF, str(mode_file), mode, str(exits)),
                {
                    "PATH": os.environ["PATH"],
                    SESSION_ID_VARIABLE: str(session_id),
                    "FAKE_DATABASE": str(tmp_path / "sessions.sqlite3"),
                },
                "READY",
                agy_profile.graceful_keys,
            )
        },
        # Antigravity's own composer rules, so the guarded send and the idle stop are judged as
        # they are on a real Antigravity pane.
        composers={"agy": agy_descriptor()},
        trust_dialogs=profile_trust_dialogs(),
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    sessions = SessionService(SQLiteSessionStore(connection), terminal)

    async def on() -> bool:
        return True

    rollover_pass = build_rollover_pass(
        connection=connection,
        sessions=sessions,
        terminal=terminal,
        enabled=on,
        project_paths={PROJECT: project},
        adopt_templates=adopt_templates(),
        note_rollable=profiles_that_roll_over_with_a_note(),
    )
    return project, exits, socket, gateway, connection, terminal, sessions, rollover_pass


@pytest.mark.parametrize("mode", ["accept", "id-mismatch"])
async def test_an_agy_ready_rolls_over_to_an_agy_successor_typed_its_executing_plans_line(
    tmp_path: Path, mode: str
) -> None:
    """BL-186's plan half: a fake Antigravity writes `ready`; the pass launches one Antigravity
    successor and types it the Antigravity vertical's `/executing-plans` adopt line once through
    Antigravity's production composer rules; on `accepted` the predecessor gets its curated
    `Ctrl+D Ctrl+D` onto its idle composer, the second on the quit notice the first drew, and on
    `failed: id-mismatch` it is left running."""
    (
        project,
        exits,
        socket,
        gateway,
        connection,
        terminal,
        sessions,
        rollover_pass,
    ) = await _agy_rig(tmp_path, mode)
    rollovers = SQLiteRolloverStore(connection)
    launched: list[SessionId] = []
    try:
        predecessor = (await sessions.launch(LaunchCommand(PROJECT, AGY, "pred"))).record
        launched.append(predecessor.session_id)
        await _type(terminal, predecessor.session_id, "handoff")

        want = RolloverState.COMPLETED if mode == "accept" else RolloverState.FAILED
        row = None
        for _ in range(60):
            await rollover_pass.run_once()
            launched.extend(
                record.session_id
                for record in await sessions.list_sessions()
                if record.session_id not in launched
            )
            rows = rollovers._select("1 = 1", ())
            row = rows[0] if rows else None
            if row is not None and row.state is want:
                break
            await asyncio.sleep(0.2)

        assert row is not None and row.state is want, (
            None if row is None else (row.state, row.failure_code, row.failure_detail),
            await terminal.capture(predecessor.session_id),
        )
        assert row.failure_code == (None if mode == "accept" else "id-mismatch"), row
        assert len(launched) == 2, "exactly one successor"
        successor = row.successor_session_id
        assert successor is not None and successor != predecessor.session_id
        records = {record.session_id: record for record in await sessions.list_sessions()}
        assert records[successor].profile_id == AGY, "an Antigravity successor"
        screen = await terminal.capture(successor)
        assert screen.count(f"GOT: {AGY_TEMPLATE}") == 1, "Antigravity's command, typed once"
        assert "GOT: /skill:" not in screen, "no other agent's spelling"
        managed = {pane.session_id for pane in (await gateway.inventory()).managed}
        if mode == "accept":
            assert (exits / str(predecessor.session_id)).exists(), "stopped by Ctrl+D, twice"
            assert predecessor.session_id not in managed, "the predecessor pane is gone"
            assert records[predecessor.session_id].state is SessionState.ENDED
            assert await rollovers.continued_as(predecessor.session_id) == successor
        else:
            assert not (exits / str(predecessor.session_id)).exists(), "never sent the stop"
            assert predecessor.session_id in managed, "the predecessor pane is still alive"
            assert records[predecessor.session_id].state is SessionState.RUNNING
            assert await rollovers.continued_as(predecessor.session_id) is None
        assert successor in managed
        assert not (exits / str(successor)).exists()
        assert not list((project / ".claude" / "handoffs").glob(f"{HANDOFF}.*.json"))
    finally:
        for session_id in launched:
            try:
                await gateway.destroy(session_id)
            except RuntimeError:
                pass
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()


async def test_the_fake_grok_runs_its_menu_entry_on_a_slash_typed_by_hand(tmp_path: Path) -> None:
    """The fake's menu is real enough to catch a send that types `/` as one key: `Enter` then
    runs `/memory`, as Grok 2.0.25 does. The guarded send never types it that way."""
    _project, exits, socket, gateway, connection, terminal, sessions, _pass = await _grok_rig(
        tmp_path, "accept"
    )
    try:
        record = (await sessions.launch(LaunchCommand(PROJECT, CURSOR_AGENT, "menu"))).record
        await _type(terminal, record.session_id, "warm")
        (pane,) = [
            p.pane_id
            for p in (await gateway.inventory()).managed
            if p.session_id == record.session_id
        ]
        for key in ("/", "Enter"):
            subprocess.run(["tmux", "-L", socket, "send-keys", "-t", pane, key], check=True)
            await asyncio.sleep(0.3)
        assert "GOT: /memory" in await terminal.capture(record.session_id)
        assert not list(exits.iterdir())
    finally:
        killing = await asyncio.create_subprocess_exec(
            "tmux", "-L", socket, "kill-server", stderr=asyncio.subprocess.DEVNULL
        )
        await killing.wait()
        connection.close()
