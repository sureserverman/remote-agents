"""A message reaches an agent through `application/message_delivery.py`, and nowhere else.

The chooser takes the agent's own route where it has one. A sender that named the paste itself
would keep typing into a session whose route is ready, and nothing it answers would show it. So
the paste, `send_prompt`, is named in three files: the port, the terminal, and the chooser.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_SOURCE = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_PASTE = "send_prompt"
_DOOR = frozenset(
    {"ports/terminal.py", "adapters/tmux/runtime.py", "application/message_delivery.py"}
)


def _names_the_paste(source: str) -> list[int]:
    """The lines that define, read or look up the paste. Prose may name it."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        named = (
            (isinstance(node, ast.Attribute) and node.attr == _PASTE)
            or (isinstance(node, ast.Name) and node.id == _PASTE)
            or (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == _PASTE)
            or (isinstance(node, ast.Constant) and node.value == _PASTE)
        )
        if named:
            lines.append(node.lineno)
    return lines


def test_no_sender_names_the_paste() -> None:
    found = {
        str(path.relative_to(_SOURCE))
        for path in _SOURCE.rglob("*.py")
        if _names_the_paste(path.read_text(encoding="utf-8"))
    }

    assert found == _DOOR


@pytest.mark.parametrize(
    "mutant",
    [
        "async def nudge(terminal, at):\n    return await terminal.send_prompt(at, 'go on')\n",
        "def wire(terminal):\n    return dict(send=terminal.send_prompt)\n",
        "def wire(terminal):\n    return getattr(terminal, 'send_prompt')\n",
    ],
)
def test_the_sweep_catches_a_sender_that_pastes(mutant: str) -> None:
    assert _names_the_paste(mutant)


def test_the_sweep_leaves_prose_and_the_binding_line_alone() -> None:
    source = (
        '"""Unlike `send_prompt`, this one types the service\'s own line."""\n'
        "async def bind(terminal, at, line):\n"
        "    return await terminal.send_binding_line(at, line)\n"
    )

    assert _names_the_paste(source) == []
