"""A `composer` is a capability like any other: each declared one reads its own agent's screens.

Driven through `drive_or_skip`, the kit's rule, never an inline `if x is None`. The captures are
the ones `docs/acceptance-2026-09-22-composer-states.md` records, under `tests/fixtures/panes/`;
`tests/unit/adapters/tmux/test_composer.py` sweeps every one of them, and this file holds the
per-provider contract: a declared composer must find its own idle screen idle and its own busy
screen busy, and must not read any other agent's idle screen as idle.
"""

from __future__ import annotations

from pathlib import Path

from kit import drive_or_skip

from remote_agents.adapters.agents.registry import connected_resumes, provider_descriptors
from remote_agents.adapters.tmux.composer import PaneState, classify

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
#: Each agent's captures by name; Grok Build's are kept apart, signed in at 100 columns.
_CAPTURES = {
    "claude": "panes/claude/{}.txt",
    "codex": "panes/codex/{}.txt",
    "opencode": "panes/opencode/{}.txt",
    "pi": "panes/pi/{}.txt",
    "agy": "panes/agy/{}.txt",
    "cursor-agent": "grok_migration/signed_in_{}_100.txt",
}


def _screen(profile: str, name: str) -> str:
    return (_FIXTURES / _CAPTURES[profile].format(name)).read_text(encoding="utf-8")


def test_a_declared_composer_reads_its_own_idle_and_busy_screens(descriptor) -> None:
    drive_or_skip(descriptor, "composer")
    profile = str(descriptor.profile_id)

    assert classify(_screen(profile, "idle"), descriptor) is PaneState.IDLE
    assert classify(_screen(profile, "busy"), descriptor) is PaneState.BUSY


def test_an_agent_we_start_connected_is_read_the_same_when_it_is() -> None:
    """A connected session draws more than an ordinary one, and a relay still has to read it."""
    connected = connected_resumes()
    assert connected, "no agent is started connected, so this reads no screen"
    for descriptor in provider_descriptors():
        if descriptor.profile_id not in connected:
            continue
        for width in ("", "_50"):
            for name, state in (("idle", PaneState.IDLE), ("busy", PaneState.BUSY)):
                screen = _screen(str(descriptor.profile_id), f"remote_{name}{width}")
                assert classify(screen, descriptor) is state, (name, width)


def test_a_declared_composer_reads_no_other_agent_s_idle_screen_as_idle(descriptor) -> None:
    drive_or_skip(descriptor, "composer")
    profile = str(descriptor.profile_id)

    for other in (str(one.profile_id) for one in provider_descriptors()):
        if other != profile and other in _CAPTURES:
            assert classify(_screen(other, "idle"), descriptor) is not PaneState.IDLE, other
