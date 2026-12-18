"""A frontend calls only what a `Backend` field's type declares (ARCH-09).

The third of the three tests that stand in for a type checker (see
`test_backend_fields_name_their_types.py`). Over every module under `adapters/telegram` and
`adapters/tui`, each access of the shape `<x>.backend.<field>.<member>` (or
`backend.<field>.<member>` on a local named `backend`) must name a member the field's
annotated class declares: a method, a property, a class attribute, an attribute its
`__init__` assigns, or, for a protocol, one of its members.

**What it cannot see**, said here because a reader will assume otherwise:
- a field bound to a local name first (`sessions = self.backend.sessions`, then
  `sessions.stop(...)`): the access it checks is the one through `backend`;
- a member reached by `getattr` with a string;
- a field whose annotation is not one class (a `Callable`, a `tuple[...]`, a `Mapping`).

A finding here is fixed in the frontend or in the annotation, whichever is wrong.
"""

from __future__ import annotations

import ast
import inspect
import typing
from pathlib import Path

from backend_types import backend_hints, named_class

_SRC = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_FRONTENDS = (_SRC / "adapters" / "telegram", _SRC / "adapters" / "tui")

#: Fewer accesses than this means the sweep is blind (it found 77 when written).
_AT_LEAST = 50


def _assigned_in_init(cls: type) -> set[str]:
    """`self.<name>` targets assigned in `cls.__init__`, its bases' included."""
    names: set[str] = set()
    for klass in cls.__mro__:
        init = klass.__dict__.get("__init__")
        if init is None or not inspect.isfunction(init):
            continue
        try:
            tree = ast.parse(inspect.getsource(init).strip())
        except (OSError, TypeError):
            continue
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
            ):
                names.add(node.attr)
    return names


def declares(cls: type, member: str) -> bool:
    """Whether `cls` declares `member` for a caller to use."""
    if getattr(cls, "_is_protocol", False):
        return member in typing.get_protocol_members(cls)
    return hasattr(cls, member) or member in _assigned_in_init(cls)


def accesses(tree: ast.AST) -> list[tuple[str, str, int]]:
    """Each `(field, member, line)` read as `<x>.backend.<field>.<member>` in `tree`."""
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)):
            continue
        holder = node.value.value
        through_backend = (isinstance(holder, ast.Attribute) and holder.attr == "backend") or (
            isinstance(holder, ast.Name) and holder.id == "backend"
        )
        if through_backend:
            found.append((node.value.attr, node.attr, node.lineno))
    return found


def _sweep(sources: dict[str, str]) -> tuple[int, list[str]]:
    """How many typed accesses `sources` holds, and the ones naming an undeclared member."""
    classes = {name: named_class(hint) for name, hint in backend_hints().items()}
    seen = 0
    wrong = []
    for where, source in sources.items():
        for field, member, line in accesses(ast.parse(source)):
            cls = classes.get(field)
            if cls is None or not cls.__module__.startswith("remote_agents"):
                continue
            seen += 1
            if not declares(cls, member):
                wrong.append(f"{where}:{line}: backend.{field}.{member} ({cls.__name__})")
    return seen, wrong


def _frontend_sources() -> dict[str, str]:
    return {
        str(path.relative_to(_SRC)): path.read_text(encoding="utf-8")
        for root in _FRONTENDS
        for path in sorted(root.rglob("*.py"))
    }


def test_every_frontend_call_through_backend_names_a_declared_member() -> None:
    seen, wrong = _sweep(_frontend_sources())
    assert seen >= _AT_LEAST, f"only {seen} typed accesses through `backend`; the sweep is blind"
    assert wrong == []


def test_a_planted_undeclared_call_is_found() -> None:
    planted = {
        "planted.py": "async def f(self):\n    await self.backend.sessions.no_such_method()\n"
    }
    seen, wrong = _sweep(planted)
    assert seen == 1
    assert wrong == ["planted.py:2: backend.sessions.no_such_method (SessionService)"]


def test_a_local_named_backend_is_swept_too() -> None:
    seen, wrong = _sweep({"local.py": "def f(backend):\n    return backend.rollovers.nope\n"})
    assert (seen, wrong) == (1, ["local.py:2: backend.rollovers.nope (RolloverBook)"])
