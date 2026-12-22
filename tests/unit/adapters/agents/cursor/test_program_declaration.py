"""The one program a `cursor-agent` pane must be verified to run is declared in its vertical.

The `cursor-agent` alias is Grok Build, and nothing else is driven under it. The alias can still
be repointed under a live pane, so the profile declares the program its panes are read for
(`ProviderDescriptor.program`), the registry folds the declaration into one `ProgramTable`, and
the shared layers read that table: a pane whose process is not that program is unverified and
gets no keys (DEC-177).

Two things are pinned here: what `cursor-agent` declares, and that a fake fifth descriptor
declaring a program is treated the same by the registry, the binder and the runtime, with no
edit outside the fake (DEC-122).
"""

from __future__ import annotations

import ast
import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

import remote_agents.adapters.tmux.profiles as tmux_profiles
from remote_agents.adapters.agents.cursor.grok_hooks import HOOK_LICENCE
from remote_agents.adapters.agents.cursor.grok_screens import (
    GROK_ADOPT_TEMPLATE,
    GROK_COMPOSER,
    GROK_SCREEN_CHECK,
    GROK_TRUST_DIALOG,
)
from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_trust_dialogs,
    program_table,
    provider_descriptors,
)
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.application.cli_generations import GenerationBinder
from remote_agents.domain.cli_generation import (
    CliGeneration,
    ProgramTable,
    agent_token,
    declared_programs,
)
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.provider_descriptor import VerifiedProgram
from remote_agents.ports.terminal import TerminalObservation

_CURSOR = ProfileId("cursor-agent")
_GROK = CliGeneration("grok")


def _cursor():
    return next(d for d in provider_descriptors() if d.profile_id == _CURSOR)


# --- the declaration --------------------------------------------------------------------


def test_the_cursor_agent_descriptor_is_grok_s_alone() -> None:
    descriptor = _cursor()
    assert descriptor.name == "Grok"
    assert descriptor.composer is GROK_COMPOSER
    assert descriptor.trust_dialog is GROK_TRUST_DIALOG
    assert descriptor.screen_check is GROK_SCREEN_CHECK
    assert descriptor.adopt_template == GROK_ADOPT_TEMPLATE
    assert (descriptor.hooks, descriptor.activity) == ("grok", HOOK_LICENCE)
    assert descriptor.limit_screen is None, "Grok's exhaustion screen is unmeasured (BL-112)"
    assert descriptor.program is not None
    assert (descriptor.program.name, descriptor.program.label) == ("grok", "Grok Build")


def test_grok_s_exit_is_the_profile_s_own() -> None:
    (cursor,) = [p for p in closed_profiles() if p.profile_id == _CURSOR]
    assert cursor.graceful_keys == ("C-d", "C-d")


def test_every_other_profile_is_read_by_its_id_alone() -> None:
    assert {str(d.profile_id) for d in provider_descriptors() if d.program is not None} == {
        "cursor-agent"
    }


def test_every_key_label_and_token_follows_the_verified_program() -> None:
    table = program_table()
    assert table.verifies(_CURSOR)
    assert table.controls_key(_CURSOR, _GROK) == "cursor-agent"
    assert table.controls_key(_CURSOR, None) is None
    assert table.generation_label(_CURSOR, None) == "unverified"
    assert table.generation_label(_CURSOR, _GROK) is None
    assert table.launch_token(_CURSOR) == "grok"
    assert (agent_token(_GROK), agent_token(None)) == ("grok", None)
    for one in ("claude", "codex", "opencode"):
        profile = ProfileId(one)
        assert not table.verifies(profile)
        assert table.controls_key(profile, None) == one
        assert table.generation_label(profile, None) is None
        assert table.launch_token(profile) == one


@pytest.mark.parametrize("stored", ["cursor", "vim"])
def test_a_stored_reading_the_profile_does_not_declare_reads_as_unverified(stored) -> None:
    """`cursor` is what a session of before 0.89.0 may have stored: no key, never Grok's."""
    table = program_table()
    assert table.knows(_CURSOR, _GROK)
    assert not table.knows(_CURSOR, CliGeneration(stored))
    assert table.controls_key(_CURSOR, CliGeneration(stored)) is None


def test_the_profile_s_screens_are_read_under_its_own_id() -> None:
    composers, dialogs = profile_composers(), profile_trust_dialogs()
    assert composers["cursor-agent"].composer is GROK_COMPOSER
    assert dialogs["cursor-agent"] is GROK_TRUST_DIALOG
    assert not [key for key in (*composers, *dialogs) if "@" in key]


def test_the_test_session_declares_the_production_table() -> None:
    assert declared_programs() == program_table()


# --- a fake fifth descriptor, with no edit outside it -------------------------------------

_FAKE = ProfileId("fake")


def _with_fake():
    base = next(d for d in provider_descriptors() if d.profile_id == ProfileId("codex"))
    fake = replace(
        base,
        profile_id=_FAKE,
        name="Fake",
        program=VerifiedProgram(name="one", label="One", version_line=r"one \d"),
    )
    return (*provider_descriptors(), fake)


def test_the_registry_reads_a_fake_program() -> None:
    table = program_table(_with_fake())
    assert table.verifies(_FAKE)
    assert table.launch_token(_FAKE) == "one"
    assert table.controls_key(_FAKE, CliGeneration("one")) == "fake"
    assert table.controls_key(_FAKE, _GROK) is None, "another profile's program"


class _Store:
    def __init__(self) -> None:
        self.bound: dict[SessionId, CliGeneration] = {}

    async def bind(self, session_id, generation, source):
        self.bound.setdefault(session_id, generation)
        return self.bound[session_id]

    async def generation_of(self, session_id):
        return self.bound.get(session_id)


def _bound(profile: ProfileId, read: str) -> dict[SessionId, CliGeneration]:
    store = _Store()

    async def pid(_session):
        return 42

    binder = GenerationBinder(
        store, pid, lambda _pid: CliGeneration(read), programs=program_table(_with_fake())
    )
    observation = TerminalObservation(
        session_id=SessionId("s-one"), live=True, preserved=False, profile_id=profile
    )
    asyncio.run(binder.recover([observation]))
    return store.bound


def test_the_binder_binds_only_the_program_the_profile_declares() -> None:
    assert _bound(_FAKE, "one") == {SessionId("s-one"): "one"}
    assert _bound(_FAKE, "grok") == {}
    assert _bound(ProfileId("codex"), "one") == {}, "a profile that declares none is not read"


def test_the_runtime_gives_a_fake_pane_no_key_until_it_is_verified() -> None:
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
    assert asyncio.run(terminal(CliGeneration("one"))._controls_key(session, _FAKE)) == "fake"
    assert asyncio.run(terminal(CliGeneration("two"))._controls_key(session, _FAKE)) is None
    assert asyncio.run(terminal(None)._controls_key(session, _FAKE)) is None


def test_an_empty_table_verifies_nothing() -> None:
    table = ProgramTable()
    assert not table.verifies(_CURSOR)
    assert table.controls_key(_CURSOR, None) == "cursor-agent"


def test_grok_s_launch_variable_is_declared_here_and_read_from_the_table() -> None:
    """A provider author finds it in `adapters/agents/cursor/`, not in the tmux adapter."""
    table = program_table()

    assert dict(table.launch_environment("cursor-agent")) == {"GROK_CLAUDE_HOOKS_ENABLED": "0"}
    assert dict(table.launch_environment("claude")) == {}
    tree = ast.parse(Path(tmux_profiles.__file__).read_text(encoding="utf-8"))
    literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "GROK_CLAUDE_HOOKS_ENABLED" not in literals
