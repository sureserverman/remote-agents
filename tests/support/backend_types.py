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
    """The one class a hint names once `None` is set aside, or None for anything else
    (a `Callable`, a `tuple[...]`, a `Mapping[...]`, a union of two classes, a builtin)."""
    args = typing.get_args(hint) if isinstance(hint, types.UnionType) else (hint,)
    rest = [arg for arg in args if arg is not type(None)]
    if len(rest) != 1 or not isinstance(rest[0], type):
        return None
    return rest[0]


def meets(value: object, cls: type) -> bool:
    """Whether `value` is a `cls`, or, for a protocol, has every member it declares."""
    if getattr(cls, "_is_protocol", False):
        return all(hasattr(value, member) for member in typing.get_protocol_members(cls))
    return isinstance(value, cls)
