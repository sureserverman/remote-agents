"""`Backend`'s field types, resolved, and whether a wired value meets one (ARCH-09).

`application/backend.py` imports the classes its fields name under `TYPE_CHECKING`, so that a
real annotation costs nothing at run time. `typing.get_type_hints` alone cannot resolve those
names: they are not in the module's globals. `backend_hints` reads the module's
`if TYPE_CHECKING:` imports and resolves against them too.

The project runs no type checker, so these helpers are what checks the annotations against
what composition actually wires.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import types
import typing
from typing import Any

#: The packages a `Backend` field may name a type from (ARCH-B1): never an adapter.
ALLOWED_PACKAGES = (
    "remote_agents.application.",
    "remote_agents.ports.",
    "remote_agents.domain.",
)


def _type_checking_names(module: types.ModuleType) -> dict[str, Any]:
    """Every name `module` imports inside an `if TYPE_CHECKING:` block, imported now."""
    tree = ast.parse(inspect.getsource(module))
    names: dict[str, Any] = {}
    for node in tree.body:
        if not (isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING"):
            continue
        for statement in node.body:
            if isinstance(statement, ast.ImportFrom) and statement.module:
                imported = importlib.import_module(statement.module)
                for alias in statement.names:
                    names[alias.asname or alias.name] = getattr(imported, alias.name)
    return names


def backend_hints() -> dict[str, Any]:
    """Each `Backend` field's annotation, resolved, by field name."""
    module = importlib.import_module("remote_agents.application.backend")
    namespace = {**vars(module), **_type_checking_names(module)}
    return typing.get_type_hints(module.Backend, globalns=namespace)


def named_class(hint: Any) -> type | None:
    """The one class of this project a hint names once `None` is set aside, or None for
    anything else: a `Callable`, a `tuple[...]`, a `Mapping[...]`, a union of two classes,
    `object`, or a builtin such as `int`, none of which says what a frontend may call."""
    args = typing.get_args(hint) if isinstance(hint, types.UnionType) else (hint,)
    rest = [arg for arg in args if arg is not type(None)]
    if len(rest) != 1 or not isinstance(rest[0], type):
        return None
    if not rest[0].__module__.startswith("remote_agents."):
        return None
    return rest[0]


def protocol_members(cls: type) -> frozenset[str]:
    """A protocol's members. `typing.get_protocol_members` is 3.13+; the project supports
    3.12, where the same set is the class's `__protocol_attrs__`."""
    getter = getattr(typing, "get_protocol_members", None)
    return frozenset(getter(cls) if getter else cls.__protocol_attrs__)


def meets(value: object, cls: type) -> bool:
    """Whether `value` is a `cls`, or, for a protocol, has every member it declares. Presence
    only: neither a signature nor sync against async is compared."""
    if getattr(cls, "_is_protocol", False):
        return all(hasattr(value, member) for member in protocol_members(cls))
    return isinstance(value, cls)
