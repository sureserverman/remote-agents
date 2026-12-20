"""Where a session's CLI generation is bound, and where both surfaces read it.

The binder's own rules are `tests/unit/application/test_cli_generations.py`; the reader's are
`tests/unit/adapters/agents/cursor/test_generation.py`. This file holds the seams: a launch
asks after its pane is up, every reconciliation pass offers its observations, the identity
both surfaces draw names the generation, and a Grok pane counts as started.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.generation import CURSOR as CURSOR_PROGRAM
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.reconcile import ReconciliationService
from remote_agents.application.services import SessionService
from remote_agents.application.session_views import session_identity, session_row
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.terminal import TerminalObservation

PROJECT = ProjectId("editor")
CURSOR = ProfileId("cursor-agent")


class _Terminal:
    def __init__(self, live: bool = True) -> None:
        self.live = live

    async def launch(self, session_id, project_id, profile_id, *, remote_control):  # type: ignore[no-untyped-def]
        return TerminalObservation(
            session_id, self.live, False, detail="" if self.live else "startup_timeout"
        )

    async def resume(self, session_id, project_id, profile_id, source_id, **_):  # type: ignore[no-untyped-def]
        return TerminalObservation(
            session_id, self.live, False, detail="" if self.live else "startup_timeout"
        )

    async def inventory(self):  # type: ignore[no-untyped-def]
        return ()


def _store(tmp_path: Path) -> SQLiteSessionStore:
    return SQLiteSessionStore(open_database(tmp_path / "sessions.sqlite3"))


async def test_a_live_launch_asks_for_its_generation_after_the_pane_is_up(tmp_path) -> None:
    store = _store(tmp_path)
    asked: list[tuple[SessionId, ProfileId]] = []

    async def after_launch(session_id: SessionId, profile_id: ProfileId) -> None:
        assert (await store.get(session_id)) is not None
        asked.append((session_id, profile_id))

    service = SessionService(store, _Terminal(), after_launch=after_launch)  # type: ignore[arg-type]
    outcome = await service.launch(LaunchCommand(PROJECT, CURSOR, "k1"))

    assert asked == [(outcome.record.session_id, CURSOR)]


async def test_a_live_resume_asks_for_its_generation_after_the_pane_is_up(tmp_path) -> None:
    """Pass A and B, Stage 2 review: a resumed pane read as unverified until the next pass."""
    from remote_agents.application.commands import ResumeCommand
    from remote_agents.domain.conversations import (
        ConversationReference,
        ConversationState,
        ConversationSummary,
        ProviderConversationId,
        ResolvedConversation,
    )

    store = _store(tmp_path)
    asked: list[tuple[SessionId, ProfileId]] = []

    async def after_launch(session_id: SessionId, profile_id: ProfileId) -> None:
        assert (await store.get(session_id)) is not None
        asked.append((session_id, profile_id))

    conversation = ResolvedConversation(
        ConversationSummary(
            ConversationReference("c-" + "a" * 20),
            CURSOR,
            PROJECT,
            ConversationState.RESUMABLE,
            datetime.now(UTC),
        ),
        ProviderConversationId("source-123"),
    )
    service = SessionService(store, _Terminal(), after_launch=after_launch)  # type: ignore[arg-type]
    outcome = await service.resume(ResumeCommand(PROJECT, CURSOR, conversation, "r1"))

    assert asked == [(outcome.record.session_id, CURSOR)]


async def test_a_failed_launch_does_not_ask(tmp_path) -> None:
    asked: list[SessionId] = []

    async def after_launch(session_id: SessionId, profile_id: ProfileId) -> None:
        asked.append(session_id)

    service = SessionService(
        _store(tmp_path),
        _Terminal(live=False),
        after_launch=after_launch,  # type: ignore[arg-type]
    )
    await service.launch(LaunchCommand(PROJECT, CURSOR, "k1"))

    assert asked == []


async def test_a_failing_generation_read_costs_the_binding_never_the_launch(tmp_path) -> None:
    async def after_launch(session_id: SessionId, profile_id: ProfileId) -> None:
        raise RuntimeError("tmux went away")

    service = SessionService(_store(tmp_path), _Terminal(), after_launch=after_launch)  # type: ignore[arg-type]
    outcome = await service.launch(LaunchCommand(PROJECT, CURSOR, "k1"))

    assert outcome.record.state is SessionState.RUNNING


async def test_every_reconciliation_pass_offers_its_observations(tmp_path) -> None:
    offered: list[tuple[TerminalObservation, ...]] = []

    async def after_pass(observations: tuple[TerminalObservation, ...]) -> None:
        offered.append(observations)
        raise RuntimeError("a broken recovery must not end the pass")

    reconciler = ReconciliationService(_store(tmp_path), after_pass=after_pass)
    seen = (TerminalObservation(SessionId.new(), True, False, profile_id=CURSOR),)

    await reconciler.reconcile(seen)

    assert offered == [seen]


def _record(profile: str, generation: CliGeneration | None) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        PROJECT,
        ProfileId(profile),
        SessionDisplayIdentity("editor", profile, "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
        cli_generation=generation,
    )


def test_both_surfaces_name_the_generation_of_a_cursor_agent_session() -> None:
    # Named for the program the pane runs, not the profile id (owner's ruling, 2026-12-11).
    assert session_identity(_record("cursor-agent", GROK_PROGRAM)) == "editor · grok"
    assert session_identity(_record("cursor-agent", CURSOR_PROGRAM)) == "editor · cursor"
    assert session_identity(_record("cursor-agent", None)) == ("editor · cursor-agent (unverified)")
    assert session_row(_record("cursor-agent", GROK_PROGRAM)).startswith(
        "editor · grok · regular · #1 · "
    )
    # Every message that prints the whole identity (confirmations, launch notices) too.
    assert _record("cursor-agent", GROK_PROGRAM).display.rendered == (
        "editor · grok · regular · #1"
    )


def test_only_a_live_session_is_called_unverified() -> None:
    """An ended or failed row is never read again, so "unverified" there is an alarm on
    history (Stage 2 review, pass B)."""
    from dataclasses import replace

    for state in (SessionState.ENDED, SessionState.FAILED, SessionState.PRESERVED):
        ended = replace(_record("cursor-agent", None), state=state)
        assert session_identity(ended) == "editor · cursor-agent", state
    grok = replace(_record("cursor-agent", GROK_PROGRAM), state=SessionState.ENDED)
    assert session_identity(grok) == "editor · grok"
    for state in (SessionState.STARTING, SessionState.UNTRUSTED, SessionState.STOP_REQUESTED):
        live = replace(_record("cursor-agent", None), state=state)
        assert session_identity(live) == "editor · cursor-agent (unverified)", state


def test_other_agents_draw_exactly_as_before() -> None:
    assert session_identity(_record("claude", None)) == "editor · claude"
    assert session_row(_record("codex", None)).startswith("editor · codex · regular · #1 · ")


def _profile(name: str):
    (definition,) = [d for d in closed_profiles() if str(d.profile_id) == name]
    return build_launch_profile(definition, Path(f"/usr/bin/{name}"), SessionId.new(), {})


def test_a_grok_pane_counts_as_started_and_a_cursor_pane_still_does() -> None:
    profile = _profile("cursor-agent")
    grok_idle = (
        Path(__file__).parents[1] / "fixtures" / "grok_migration" / "signed_in_idle_100.txt"
    ).read_text()

    assert profile.shows_ready(grok_idle)
    assert profile.shows_ready("  Cursor Agent\n  → Plan, search, build anything")
    assert not profile.shows_ready("loading…")


def test_a_cursor_agent_launch_silences_grok_running_claude_hooks() -> None:
    """Stage 1: Grok also runs Claude-format hooks; this switch was measured to stop it."""
    assert _profile("cursor-agent").environment["GROK_CLAUDE_HOOKS_ENABLED"] == "0"
    assert "GROK_CLAUDE_HOOKS_ENABLED" not in _profile("claude").environment


def test_every_launch_profile_builder_adds_the_profile_variables(monkeypatch) -> None:
    """Both builders (`grep -n 'LaunchProfile(' src/remote_agents/adapters/tmux/profiles.py`):
    a resume of a `cursor-agent` conversation, once one is qualified, starts the same program."""
    from remote_agents.adapters.tmux import profiles
    from remote_agents.domain.conversations import ProviderConversationId

    monkeypatch.setitem(profiles._RESUME_ARGUMENTS, "cursor-agent", ("--resume",))
    (definition,) = [d for d in closed_profiles() if str(d.profile_id) == "cursor-agent"]
    resumed = profiles.build_resume_profile(
        definition,
        Path("/usr/bin/cursor-agent"),
        SessionId.new(),
        ProviderConversationId("01a1360a-d366-7913-abdc-27aa12faf338"),
        {},
    )

    assert resumed.environment["GROK_CLAUDE_HOOKS_ENABLED"] == "0"


def test_every_production_runtime_reads_each_pane_by_its_verified_program() -> None:
    """Task 2.2: a terminal built without the lookup would type Cursor's keys into Grok."""
    import ast
    from pathlib import Path

    import remote_agents.composition as composition

    calls = []
    for path in Path(composition.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "_local_runtime"
            ):
                calls.append((path.name, {keyword.arg for keyword in node.keywords}))

    assert len(calls) == 3, calls
    assert all("generation_of" in keywords for _name, keywords in calls), calls


def test_every_terminal_constructed_under_src_is_handed_a_lookup() -> None:
    """BL-151: a `TmuxTerminal(` built anywhere in `src` without `generation_of` would leave
    every `cursor-agent` pane unverified; this reads each construction, not only
    `_local_runtime`'s three callers."""
    import ast
    from pathlib import Path

    import remote_agents

    source = Path(remote_agents.__file__).parent
    constructions = []
    for path in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "TmuxTerminal"
            ):
                keywords = {keyword.arg for keyword in node.keywords}
                constructions.append((str(path.relative_to(source)), node.lineno, keywords))

    assert constructions, "the sweep found no TmuxTerminal construction; refusing to pass"
    assert all({"generation_of", "programs"} <= keywords for *_where, keywords in constructions), (
        constructions
    )
    for path in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "TmuxTerminal"
            ):
                literal_none = [
                    keyword.arg
                    for keyword in node.keywords
                    if keyword.arg in {"generation_of", "programs"}
                    and isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is None
                ]
                assert not literal_none, (path, node.lineno, literal_none)


def test_with_no_declared_table_a_terminal_and_a_stored_reading_refuse(monkeypatch) -> None:
    """BL-151's other door: a table nobody declared read every profile as one program, so a
    terminal composed before the declaration typed Cursor's keys into Grok. It raises now."""
    from remote_agents.adapters.sqlite.cli_generations import generation_from_row
    from remote_agents.adapters.tmux.gateway import TmuxGateway
    from remote_agents.adapters.tmux.runtime import TmuxTerminal
    from remote_agents.domain import cli_generation

    monkeypatch.setattr(cli_generation, "_DECLARED", [None])

    with pytest.raises(cli_generation.ProgramsUndeclared):
        TmuxTerminal(
            TmuxGateway("remote-agents-test-undeclared", object()), {}, {}, startup_timeout=1.0
        )
    with pytest.raises(cli_generation.ProgramsUndeclared):
        generation_from_row("grok", "cursor-agent")


def test_the_command_line_root_declares_the_table_before_any_command(monkeypatch) -> None:
    from remote_agents import bootstrap
    from remote_agents.domain import cli_generation

    monkeypatch.setattr(cli_generation, "_DECLARED", [None])

    with pytest.raises(SystemExit):
        bootstrap.main(["--help"])

    assert cli_generation.declared_programs().runs_several("cursor-agent")


def test_a_trust_question_names_the_program_that_asks() -> None:
    """The owner answers a dialog from this text, so it says Cursor or Grok (pass B, I3)."""
    from remote_agents.application.session_views import rendered_with_generation

    record = _record("cursor-agent", GROK_PROGRAM)
    assert rendered_with_generation(record).startswith("editor · grok")
    assert (
        rendered_with_generation(_record("claude", None))
        == _record("claude", None).display.rendered
    )
