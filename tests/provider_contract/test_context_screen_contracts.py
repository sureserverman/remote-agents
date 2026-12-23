"""A `context_screen` reads its own agent's figures, and answers nothing for any other screen.

Driven through `drive_or_skip`. An agent that keeps its figures in files of its own declares None
and is never captured for them.
"""

from __future__ import annotations

from pathlib import Path

from kit import drive_or_skip

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
#: A captured conversation screen of each agent that declares one, and what a person reads on it.
_CAPTURED = {
    "cursor-agent": ("grok_migration/signed_in_quoted_prompt_50.txt", 17_000, 256_000),
    "pi": ("panes/pi/idle_after_turn_50.txt", 1_280, 128_000),
}


def test_context_screen_contract(descriptor) -> None:
    read = drive_or_skip(descriptor, "context_screen")
    name, used, limit = _CAPTURED[str(descriptor.profile_id)]

    context = read((_FIXTURES / name).read_text(encoding="utf-8"))

    assert (context.used_tokens, context.limit_tokens) == (used, limit)
    for other in sorted((_FIXTURES / "panes").rglob("*.txt")):
        if other.is_relative_to(_FIXTURES / "panes" / str(descriptor.profile_id)):
            continue
        assert read(other.read_text(encoding="utf-8")) is None, other
