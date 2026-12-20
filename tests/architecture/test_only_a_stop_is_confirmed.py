"""Only a force stop asks before it acts (DEC-169).

The console asks through one kind of thing: a `ConfirmScreen` subclass, awaited through
`ask_to_confirm`. This file reads `src/remote_agents/adapters/tui/` with `ast` and pins both
sets — the subclasses that exist and the ones a call site passes — to `ForceConfirmModal` plus
`_STILL_ASKED`, the questions not yet removed. Each task of the one-press plan took its name
out of `_STILL_ASKED` as it removed the question; it has been empty since the plan's Task 3.2,
so both sets are the force stop alone, which `test_only_the_force_stop_is_a_question` states.

The equality is exact in both directions. A question added later fails here, and so does one
removed without leaving the list, so the list cannot drift into an upper bound.
"""

from __future__ import annotations

import ast
from pathlib import Path

TUI = Path(__file__).resolve().parents[2] / "src" / "remote_agents" / "adapters" / "tui"

#: The owner's one exception (DEC-169): it always asks.
ALWAYS_ASKED = "ForceConfirmModal"

#: Questions this plan has not removed yet. Empty since Task 3.2.
_STILL_ASKED: frozenset[str] = frozenset()


def _trees() -> list[tuple[Path, ast.Module]]:
    trees = [(path, ast.parse(path.read_text())) for path in sorted(TUI.rglob("*.py"))]
    assert trees, f"no source read under {TUI}"
    return trees


def _confirm_subclasses() -> set[str]:
    """Every class whose bases name `ConfirmScreen`, followed through subclasses of those."""
    bases: dict[str, set[str]] = {}
    for _path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases[node.name] = {
                    base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
                    for base in node.bases
                }
    found: set[str] = set()
    frontier = {"ConfirmScreen"}
    while frontier:
        frontier = {name for name, named in bases.items() if named & frontier} - found
        found |= frontier
    return found


def _modal_names(node: ast.AST) -> set[str]:
    return {
        inner.id
        for inner in ast.walk(node)
        if isinstance(inner, ast.Name) and inner.id.endswith("Modal")
    }


def _asked_names() -> set[str]:
    """The modal class each `ask_to_confirm(...)` call passes, by the name it is built from.

    A call that passes a variable is resolved through that variable's assignments in the
    same function, so `modal = SomeModal.for_record(record)` counts as `SomeModal`.
    """
    asked: set[str] = set()
    calls = 0
    for path, tree in _trees():
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "ask_to_confirm"
                ):
                    continue
                calls += 1
                (argument,) = node.args
                names = _modal_names(argument)
                if not names and isinstance(argument, ast.Name):
                    for assign in ast.walk(function):
                        if isinstance(assign, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == argument.id for t in assign.targets
                        ):
                            names |= _modal_names(assign.value)
                assert names, f"{path.name}:{node.lineno} asks with no modal class named"
                asked |= names
    assert calls, "no ask_to_confirm call found: the scan read nothing"
    return asked


def test_the_console_s_questions_are_exactly_the_force_stop_and_the_list() -> None:
    assert _confirm_subclasses() == {ALWAYS_ASKED} | _STILL_ASKED


def test_every_question_asked_is_the_force_stop_or_on_the_list() -> None:
    assert _asked_names() == {ALWAYS_ASKED} | _STILL_ASKED


def test_only_the_force_stop_is_a_question() -> None:
    """DEC-169's end state, stated rather than left to an empty list."""
    assert _STILL_ASKED == frozenset()
    assert _confirm_subclasses() == {"ForceConfirmModal"}
    assert _asked_names() == {"ForceConfirmModal"}
    from remote_agents.adapters.tui.screens import ALL_CONFIRMS, ForceConfirmModal

    assert ALL_CONFIRMS == (ForceConfirmModal,)


def test_the_force_stop_is_never_on_the_list() -> None:
    assert ALWAYS_ASKED not in _STILL_ASKED
