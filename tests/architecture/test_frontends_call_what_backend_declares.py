"""A frontend calls only what a `Backend` field's type declares (ARCH-09).

The third of the three tests that stand in for a type checker (see
`test_backend_fields_name_their_types.py`). Over every module under `adapters/telegram` and
`adapters/tui`, each access of the shape `<x>.backend.<field>.<member>` (or
`backend.<field>.<member>` on a local named `backend`), and each `<name>.<member>` on a local
bound from one (`book = self.backend.schedules`, then `book.add(...)`), must name a public
member the field's annotated class declares: a method, a property, a class attribute, an
attribute its `__init__` assigns, or, for a protocol, one of its members.

A local is followed in line order within its function: rebinding it to another field, or to
anything else, moves or ends what it stands for.

**What it cannot see**, said here because a reader will assume otherwise:
- a field passed as an argument (`owner_dialog(self.backend.sessions, ...)`) and used by the
  callee under a parameter name;
- a field kept on an attribute (`self._book = backend.schedules`) and used through it;
- a member reached by `getattr` with a string;
- a field whose annotation is not one class (a `Callable`, a `tuple[...]`, a `Mapping`).

A finding here is fixed in the frontend or in the annotation, whichever is wrong.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path

from backend_types import backend_hints, named_class, protocol_members

_SRC = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_FRONTENDS = (_SRC / "adapters" / "telegram", _SRC / "adapters" / "tui")

#: Fewer accesses than this means the sweep is blind (it found 203 when written: 77 through
#: `backend` itself and 126 through a local bound from a field).
_AT_LEAST = 150


def _assigned_in_init(cls: type) -> set[str]:
    """`self.<name>` targets assigned in `cls.__init__`, its bases' included."""
    names: set[str] = set()
    for klass in cls.__mro__:
        init = klass.__dict__.get("__init__")
        if init is None or not inspect.isfunction(init):
            continue
        try:
            tree = ast.parse(textwrap.dedent(inspect.getsource(init)))
        except (OSError, TypeError, SyntaxError):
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
    """Whether `cls` declares `member` for a caller to use: never a private or dunder name,
    which every class "has" and no frontend should reach."""
    if member.startswith("_"):
        return False
    if getattr(cls, "_is_protocol", False):
        return member in protocol_members(cls)
    return hasattr(cls, member) or member in _assigned_in_init(cls)


def _field_of(node: ast.AST) -> str | None:
    """The field `node` reads, when it is `<x>.backend.<field>` or `backend.<field>`."""
    if not isinstance(node, ast.Attribute):
        return None
    holder = node.value
    through_backend = (isinstance(holder, ast.Attribute) and holder.attr == "backend") or (
        isinstance(holder, ast.Name) and holder.id == "backend"
    )
    return node.attr if through_backend else None


def _bindings(function: ast.AST) -> list[tuple[int, str, str | None]]:
    """Each `(line, name, field)` a plain assignment in `function` makes, `field` None when
    the value is not a field read."""
    found = []
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            target, value = node.target, node.value
        else:
            continue
        if isinstance(target, ast.Name):
            found.append((node.lineno, target.id, _field_of(value)))
    return sorted(found)


def accesses(tree: ast.AST) -> list[tuple[str, str, int]]:
    """Each `(field, member, line)` read in `tree`: through `backend` directly, or through a
    local the same function bound from a field on an earlier line."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and (field := _field_of(node.value)) is not None:
            found.append((field, node.attr, node.lineno))
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        bindings = _bindings(function)
        if not any(field for _, _, field in bindings):
            continue
        for node in ast.walk(function):
            if not (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)):
                continue
            current = None
            for line, name, field in bindings:
                if name == node.value.id and line < node.lineno:
                    current = field
            if current is not None:
                found.append((current, node.attr, node.lineno))
    return sorted(set(found), key=lambda access: (access[2], access[0], access[1]))


def _sweep(sources: dict[str, str]) -> tuple[int, list[str]]:
    """How many typed accesses `sources` holds, and the ones naming an undeclared member."""
    classes = {name: named_class(hint) for name, hint in backend_hints().items()}
    seen = 0
    wrong = []
    for where, source in sources.items():
        for field, member, line in accesses(ast.parse(source)):
            cls = classes.get(field)
            if cls is None:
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


def test_a_local_bound_from_a_field_is_followed() -> None:
    source = (
        "def f(self):\n"
        "    book = self.backend.schedules\n"
        "    book.nope()\n"
        "    book = self.backend.rollovers\n"
        "    book.also_nope()\n"
        "    book = something_else()\n"
        "    book.anything()\n"
    )
    seen, wrong = _sweep({"bound.py": source})
    assert (seen, wrong) == (
        2,
        [
            "bound.py:3: backend.schedules.nope (ScheduleBook)",
            "bound.py:5: backend.rollovers.also_nope (RolloverBook)",
        ],
    )


def test_a_private_member_is_never_declared() -> None:
    seen, wrong = _sweep({"p.py": "def f(self):\n    return self.backend.sessions._store\n"})
    assert (seen, wrong) == (1, ["p.py:2: backend.sessions._store (SessionService)"])
