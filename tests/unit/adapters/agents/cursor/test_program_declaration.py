"""The second program `cursor-agent` runs is declared in its vertical (BL-154, ARCH-02).

Before this, the fact that one profile id names two programs sat in four shared layers: the
domain's `GENERATIONAL_PROFILES` and `PROFILE_LAUNCH_TOKENS`, the binder, the runtime and the
registry, plus `"grok"` added by name to the hook command's choices. Now the cursor descriptor
declares its programs (`ProviderDescriptor.programs`), the registry folds every declaration
into one `ProgramTable`, and the shared layers read that table.

Two things are pinned here. Every key, label and token a `cursor-agent` pane got at v0.85.1
is unchanged. And a fake fifth descriptor declaring a second program is treated as
two-program by the registry, the binder and the runtime, with no edit outside the fake.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from remote_agents.adapters.agents.cursor.grok_screens import GROK_COMPOSER, GROK_TRUST_DIALOG
from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_trust_dialogs,
    program_hook_names,
    program_table,
    provider_descriptors,
)
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.agent_event import HOOK_COMMAND_PROVIDERS, HOOK_PROVIDERS
from remote_agents.application.cli_generations import GenerationBinder
from remote_agents.domain.cli_generation import (
    CliGeneration,
    ProgramTable,
    agent_token,
    declared_programs,
)
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.ports.provider_descriptor import DeclaredProgram, ProfilePrograms
from remote_agents.ports.terminal import TerminalObservation

_CURSOR = ProfileId("cursor-agent")


def _cursor():
    return next(d for d in provider_descriptors() if d.profile_id == _CURSOR)


# --- the declaration --------------------------------------------------------------------


def test_the_cursor_descriptor_declares_its_second_program() -> None:
    programs = _cursor().programs
    assert programs is not None
    assert (programs.own, programs.own_label, programs.launches) == ("cursor", "Cursor", "grok")
    (grok,) = programs.others
    assert (grok.name, grok.label, grok.hook) == ("grok", "Grok", "grok")
    assert grok.screens.composer is GROK_COMPOSER
    assert grok.screens.trust_dialog is GROK_TRUST_DIALOG
    assert grok.screens.limit_screen is None


def test_every_other_profile_declares_one_program() -> None:
    assert {str(d.profile_id) for d in provider_descriptors() if d.programs is not None} == {
        "cursor-agent"
    }


# --- what cursor-agent panes got at v0.85.1, unchanged ------------------------------------


def test_every_key_label_and_token_is_unchanged() -> None:
    table = program_table()
    cursor, grok = CliGeneration("cursor"), CliGeneration("grok")
    assert table.runs_several(_CURSOR)
    assert table.controls_key(_CURSOR, cursor) == "cursor-agent"
    assert table.controls_key(_CURSOR, grok) == "cursor-agent@grok"
    assert table.controls_key(_CURSOR, None) is None
    assert table.controls_keys(_CURSOR) == ("cursor-agent", "cursor-agent@grok")
    assert table.generation_label(_CURSOR, None) == "unverified"
    assert table.generation_label(_CURSOR, grok) is None
    assert table.generation_label(_CURSOR, cursor) is None
    assert table.launch_token(_CURSOR) == "grok"
    assert (agent_token(cursor), agent_token(grok), agent_token(None)) == ("cursor", "grok", None)
    for one in ("claude", "codex", "opencode"):
        profile = ProfileId(one)
        assert not table.runs_several(profile)
        assert table.controls_key(profile, None) == one
        assert table.controls_keys(profile) == (one,)
        assert table.generation_label(profile, None) is None
        assert table.launch_token(profile) == one


def test_a_stored_reading_no_program_declares_reads_as_unverified() -> None:
    table = program_table()
    assert table.knows(_CURSOR, CliGeneration("grok"))
    assert not table.knows(_CURSOR, CliGeneration("vim"))
    assert table.controls_key(_CURSOR, CliGeneration("vim")) is None


def test_grok_is_read_with_its_own_screens_under_its_key() -> None:
    assert profile_composers()["cursor-agent@grok"].composer is GROK_COMPOSER
    assert profile_trust_dialogs()["cursor-agent@grok"] is GROK_TRUST_DIALOG


def test_the_hook_command_still_takes_grok() -> None:
    assert "grok" in HOOK_COMMAND_PROVIDERS
    assert set(HOOK_COMMAND_PROVIDERS) == {*HOOK_PROVIDERS, *program_hook_names()}


def test_the_test_session_declares_the_production_table() -> None:
    assert declared_programs() == program_table()


# --- a fake fifth descriptor, with no edit outside it -------------------------------------

_FAKE = ProfileId("fake")


def _with_fake():
    base = next(d for d in provider_descriptors() if d.profile_id == ProfileId("codex"))
    other = replace(base, name="Fake Two")
    fake = replace(
        base,
        profile_id=_FAKE,
        name="Fake",
        programs=ProfilePrograms(
            own="one",
            own_label="One",
            others=(DeclaredProgram(name="two", label="Two", screens=other, hook="fake-two"),),
            launches="two",
        ),
    )
    return (*provider_descriptors(), fake)


def test_the_registry_reads_a_fake_second_program() -> None:
    built = _with_fake()
    table = program_table(built)
    assert table.runs_several(_FAKE)
    assert table.controls_keys(_FAKE) == ("fake", "fake@two")
    assert table.launch_token(_FAKE) == "two"
    assert profile_composers(built)["fake@two"].name == "Fake Two"
    assert "fake-two" in program_hook_names(built)


class _Store:
    def __init__(self) -> None:
        self.bound: dict[SessionId, CliGeneration] = {}

    async def bind(self, session_id, generation, source):
        self.bound.setdefault(session_id, generation)
        return self.bound[session_id]

    async def generation_of(self, session_id):
        return self.bound.get(session_id)


def test_the_binder_reads_a_fake_two_program_profile() -> None:
    store = _Store()
    session = SessionId("s-fake")

    async def pid(_session):
        return 42

    binder = GenerationBinder(
        store,
        pid,
        lambda _pid: CliGeneration("two"),
        programs=program_table(_with_fake()),
    )
    asyncio.run(
        binder.recover(
            [TerminalObservation(session_id=session, live=True, preserved=False, profile_id=_FAKE)]
        )
    )
    assert store.bound == {session: "two"}


def test_the_binder_leaves_a_one_program_profile_alone() -> None:
    store = _Store()

    async def pid(_session):
        return 42

    binder = GenerationBinder(
        store, pid, lambda _pid: CliGeneration("two"), programs=program_table(_with_fake())
    )
    observation = TerminalObservation(
        session_id=SessionId("s-codex"), live=True, preserved=False, profile_id=ProfileId("codex")
    )
    asyncio.run(binder.recover([observation]))
    assert store.bound == {}


def test_the_runtime_keys_a_fake_two_program_pane_by_its_program() -> None:
    built = _with_fake()

    def terminal(generation: CliGeneration | None) -> TmuxTerminal:
        async def generation_of(_session):
            return generation

        profile = LaunchProfile("/usr/bin/fake", ("/usr/bin/fake",), {}, "Fake")
        return TmuxTerminal(
            TmuxGateway("remote-agents-test-program-declaration", object()),  # never called
            {},
            {_FAKE: profile},
            startup_timeout=0.05,
            composers=profile_composers(built),
            generation_of=generation_of,
            programs=program_table(built),
        )

    session = SessionId("s-fake")
    key = asyncio.run(terminal(CliGeneration("two"))._controls_key(session, _FAKE))
    assert key == "fake@two"
    assert asyncio.run(terminal(CliGeneration("one"))._controls_key(session, _FAKE)) == "fake"
    assert asyncio.run(terminal(None)._controls_key(session, _FAKE)) is None


def test_an_empty_table_is_one_program_everywhere() -> None:
    table = ProgramTable()
    assert not table.runs_several(_CURSOR)
    assert table.controls_keys(_CURSOR) == ("cursor-agent",)


def test_grok_s_launch_facts_are_declared_here_and_read_from_the_table() -> None:
    """Stage 1's goal: a provider author finds everything about the second program in
    `adapters/agents/cursor/`. Grok's readiness banner and its launch variable used to sit in
    `adapters/tmux/profiles.py` (Stage 1 review, I4)."""
    import ast
    from pathlib import Path

    import remote_agents.adapters.tmux.profiles as tmux_profiles

    table = program_table()

    assert dict(table.launch_environment("cursor-agent")) == {"GROK_CLAUDE_HOOKS_ENABLED": "0"}
    assert table.other_banners("cursor-agent") == ("Grok Build",)
    assert dict(table.launch_environment("claude")) == {}
    assert table.other_banners("claude") == ()
    tree = ast.parse(Path(tmux_profiles.__file__).read_text(encoding="utf-8"))
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert not {"Grok Build", "GROK_CLAUDE_HOOKS_ENABLED"} & literals
