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


#: Lines as the agents draw their decorations, after normalisation.
_DRAWN = ("─" * 80, "━" * 80, "═" * 80, " " + "▄" * 79, " " + "▀" * 79)

#: Lines the owner can put in a draft: every continuation line is indented.
_TYPED = ("  " + "─" * 20, "    " + "▄" * 20, "  ═══", "› ────")


@pytest.mark.parametrize("profile", sorted(_PROFILE.values()))
def test_decorations_declared_only_where_safe(profile: str) -> None:
    """A removed line must be one none of the agent's own line patterns could want, and never a
    line the owner typed. The region patterns (composer, shell) match any indented line, so
    they are covered by the sweep above instead."""
    declared = _descriptor(profile).composer
    line_patterns = [
        *declared.dialogs,
        *declared.busy,
        *declared.running_turn,
        *(dialog.marker for dialog in declared.owner_dialogs),
        *declared.placeholders,
        *declared.folded,
        *declared.turn_ended,
        *declared.status_bands,
    ]
    removed = [
        line for line in _DRAWN if any(re.search(pattern, line) for pattern in declared.decorations)
    ]

    assert removed, f"{profile} removes none of the lines the agents draw"
    assert not [
        (pattern, line)
        for pattern in line_patterns
        for line in removed
        if re.search(pattern, line, re.MULTILINE)
    ]
    assert not [
        line for line in _TYPED if any(re.search(pattern, line) for pattern in declared.decorations)
    ]


def test_a_rule_above_and_below_together_changes_no_reading() -> None:
    """The real shape: a rule on each side of the composer at once, every pair of positions."""
    for agent, path in _captures():
        descriptor = _descriptor(_PROFILE[agent])
        screen = path.read_text(encoding="utf-8")
        expected = _reading(screen, descriptor)
        for upper in range(_BOTTOM_ROWS + 1):
            for lower in range(upper, _BOTTOM_ROWS + 1):
                once = _with_line(screen, lower, _RULE)
                twice = _with_line(once, upper, _RULE)
                assert _reading(twice, descriptor) == expected, (path.name, upper, lower)


def test_most_swept_captures_are_read_at_all() -> None:
    """An UNKNOWN capture passes the sweep whether or not removal works, so most must not be."""
    known = [
        path.name
        for agent, path in _captures()
        if classify(path.read_text(encoding="utf-8"), _descriptor(_PROFILE[agent])).value
        != "unknown"
    ]

    assert len(known) >= 30, known


def test_a_styled_codex_pane_with_coloured_rules_and_a_dim_placeholder_is_idle() -> None:
    """What the relay reads: `capture-pane -e`, the rules in colour 244 and the placeholder dim,
    as the owner's 0.174 pane drew them on 2026-12-06."""
    rule = "\x1b[38;5;244m" + "─" * 120 + "\x1b[0m"
    screen = (
        "  >_ OpenAI Codex (v0.174.0)\n\n"
        f"{rule}\n"
        "\x1b[1m\x1b[39m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m\n"
        f"{rule}\n"
        "  GPT-6.2-Astra high · ~/dev/ai-tools/triz · Ready · Read Only\n"
        "  \x1b[1m←\x1b[0m for agents · \x1b[1m?\x1b[0m for shortcuts\n"
    )
    descriptor = _descriptor("codex")

    assert classify(screen, descriptor).value == "idle"
    assert composer_draft(screen, descriptor) == ""
    assert classify(screen.replace(f"{rule}\n", ""), descriptor).value == "idle"


@pytest.mark.parametrize(
    ("agent", "name", "head", "line"),
    [
        ("codex", "composed_0174_wrapped", "› first line of a draft\n", "  ──────────"),
        ("cursor", "composed", None, "    ▄▄▄▄▄▄▄▄"),
    ],
)
def test_a_typed_rule_line_stays_in_the_draft(agent, name, head, line) -> None:
    """A draft line made only of rule characters is the owner's text, never decoration: an idle
    reading there would paste onto a held draft."""
    descriptor = _descriptor(_PROFILE[agent])
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")
    draft = composer_draft(screen, descriptor)
    assert draft
    first = (
        head
        if head is not None
        else next(row + "\n" for row in screen.splitlines() if row.startswith("  → "))
    )
    altered = screen.replace(first, first + line + "\n", 1)

    assert classify(altered, descriptor).value == "composing"
    assert line.strip() in composer_draft(altered, descriptor).splitlines()
