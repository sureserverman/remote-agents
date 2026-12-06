"""Decoration lines: a rule an agent draws around its composer changes nothing it means.

Codex 0.174 added a full-width rule above and below its composer, and no pane of it was read
until each pattern learned the rule (v0.76.3). Cursor's Build2026.10.22 band was the same
story. An agent that declares `ComposerScreen.decorations` has those whole lines removed
before any of its patterns is matched, so the next rule it adds, moves or drops leaves every
reading as it was. This sweeps every real capture of each such agent with rules inserted
around each of its bottom lines in turn.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import classify, composer_draft, unstyled

_PANES = Path(__file__).resolve().parents[3] / "fixtures" / "panes"

#: The fixture directory is named for the agent; the descriptor for its profile.
_PROFILE = {"codex": "codex", "opencode": "opencode", "cursor": "cursor-agent"}

#: The capture names whose reading is pinned by `test_composer.py` (their name says it).
_STATES = ("idle", "composed", "busy", "dialog")

#: How many rows from the bottom get a rule before and after them: the composer, its footer
#: and the hint and status lines all sit there.
_BOTTOM_ROWS = 8

_RULE = "─" * 80
_BAND = "▄" * 80


def _descriptor(profile: str):
    return next(d for d in provider_descriptors() if str(d.profile_id) == profile)


def _captures() -> list[tuple[str, Path]]:
    return [
        (agent, path)
        for agent in sorted(_PROFILE)
        for path in sorted((_PANES / agent).glob("*.txt"))
        if path.stem.startswith(_STATES)
    ]


def _with_line(screen: str, index: int, line: str) -> str:
    rows = unstyled(screen).rstrip("\n").splitlines()
    drawn = [i for i, row in enumerate(rows) if row.strip()]
    bottom = drawn[-_BOTTOM_ROWS:]
    # One more position than rows: the last one puts the line under the bottom row.
    at = bottom[index] if index < len(bottom) else len(rows)
    return "\n".join([*rows[:at], line, *rows[at:]]) + "\n"


def _reading(screen: str, descriptor) -> tuple[object, str | None]:
    return classify(screen, descriptor), composer_draft(screen, descriptor)


def test_there_are_captures_to_sweep() -> None:
    """Vacuity guard: an empty glob would pass the sweep below."""
    assert {agent for agent, _ in _captures()} == set(_PROFILE)


@pytest.mark.parametrize(
    ("agent", "path"), _captures(), ids=[f"{a}/{p.stem}" for a, p in _captures()]
)
def test_a_rule_anywhere_near_the_composer_changes_no_reading(agent: str, path: Path) -> None:
    descriptor = _descriptor(_PROFILE[agent])
    screen = path.read_text(encoding="utf-8")
    expected = _reading(screen, descriptor)
    lines = [_RULE, _BAND] if agent == "cursor" else [_RULE]

    for line in lines:
        for index in range(_BOTTOM_ROWS + 1):
            assert _reading(_with_line(screen, index, line), descriptor) == expected, (
                f"{line[:3]} inserted at bottom row {index}"
            )


def test_a_line_holding_a_rule_and_text_is_kept() -> None:
    """Only a line that is nothing but a rule is decoration; a rule beside words is content."""
    descriptor = _descriptor("codex")
    screen = (_PANES / "codex" / "idle_0174_wrapped.txt").read_text(encoding="utf-8")

    composer = "› Ask Codex to do anything\n"
    assert composer in screen
    altered = screen.replace(composer, composer + "──── not a rule ────\n")

    assert classify(screen, descriptor).value == "idle"
    assert classify(altered, descriptor).value == "unknown"


def test_claude_declares_no_decorations() -> None:
    """Claude's composer is found by the rules framing it, so they are not decoration there."""
    assert _descriptor("claude").composer.decorations == ()


@pytest.mark.parametrize("profile", sorted(_PROFILE.values()))
def test_decorations_declared_only_where_safe(profile: str) -> None:
    """An agent whose own patterns name a rule or band character cannot have that line removed
    from under them, so it may not declare decorations."""
    declared = _descriptor(profile).composer
    patterns = [
        declared.composer,
        declared.shell or "",
        *declared.dialogs,
        *declared.busy,
        *declared.running_turn,
        *declared.placeholders,
    ]

    # The characters this agent's own decorations remove: OpenCode's box edge `╹▀▀▀` is
    # structure its composer pattern needs, and it declares no band, so it keeps it.
    removed = set(re.findall("[─━═▄▀]", "".join(declared.decorations)))

    assert declared.decorations, f"{profile} declares no decorations"
    assert removed
    assert not [p for p in patterns if removed & set(p)]
