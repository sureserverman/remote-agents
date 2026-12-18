"""Every `Backend` field names its type: none is annotated with a bare `object` (ARCH-09).

`Backend` is the sealed set of use cases a frontend may drive. A field typed `object` tells a
frontend author nothing: they read the docstring, guess the type, and nothing checks the
guess. The project runs no type checker (ruff only), so an annotation alone checks nothing
either. This test is the first of three that stand in for one:

1. this file: no field's annotation holds the bare name `object`;
2. `tests/integration/test_composition_lifecycle.py`: what composition wires into each field
   is what its annotation says;
3. `tests/architecture/test_frontends_call_what_backend_declares.py`: a frontend calls only
   members a field's annotated type declares.

**The list of fields still typed `object` is exact, not an upper bound.** Typing a field
without taking its name out of `_STILL_UNTYPED` fails here, and so does a new field typed
`object`. The list only ever shrinks, to empty.

It parses `application/backend.py` rather than importing it: with
`from __future__ import annotations` an imported annotation is a string, and the shape that
matters, a bare `object` anywhere in it (`object | None` included), is plainest in the tree.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_BACKEND = (
    Path(__file__).resolve().parents[2] / "src" / "remote_agents" / "application" / "backend.py"
)

#: The fields still typed `object`, exactly. Each name leaves when its field is typed.
_STILL_UNTYPED = frozenset(
    {
        "sessions",
        "projects",
        "conversations",
        "pane_reconnect",
        "host_pairing",
        "host_remote_control",
        "claude_remote_control_default",
        "claude_limits_source",
        "cursor_limits_source",
        "opencode_limits_source",
        "resume_after_limit",
        "early_reset_notice",
        "auto_rollover",
        "resume_interrupted",
        "state_events",
        "schedules",
        "rollovers",
        "unbound_watch",
        "permission_failures",
    }
)

#: Fewer fields than this means the parse found the wrong class, or none.
_AT_LEAST = 30


def _fields(source: str) -> dict[str, ast.expr]:
    """Each field of `class Backend` in `source`, by name, with its annotation."""
    tree = ast.parse(source)
    classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Backend"]
    assert len(classes) == 1, "expected exactly one `class Backend`"
    return {
        node.target.id: node.annotation
        for node in classes[0].body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    }


def _untyped(source: str) -> frozenset[str]:
    """The fields whose annotation holds the bare name `object` anywhere."""
    return frozenset(
        name
        for name, annotation in _fields(source).items()
        if any(isinstance(n, ast.Name) and n.id == "object" for n in ast.walk(annotation))
    )


def test_the_fields_typed_object_are_exactly_the_listed_ones() -> None:
    source = _BACKEND.read_text(encoding="utf-8")
    fields = _fields(source)
    assert len(fields) >= _AT_LEAST, f"found {len(fields)} Backend fields; the parse is vacuous"
    untyped = _untyped(source)
    assert untyped - _STILL_UNTYPED == frozenset(), "a field typed `object` that is not listed"
    assert _STILL_UNTYPED - untyped == frozenset(), (
        "a listed field is typed now: take its name out of _STILL_UNTYPED"
    )


def test_every_listed_name_is_a_backend_field() -> None:
    fields = _fields(_BACKEND.read_text(encoding="utf-8"))
    assert _STILL_UNTYPED <= fields.keys(), "_STILL_UNTYPED names a field Backend does not have"


_SHAPES = """
from __future__ import annotations
class Backend:
    a: object | None = None
    b: object = None
    c: tuple[object, ...] = ()
    d: Callable[[], object] | None = None
    e: SessionService | None = None
    f: int = 0
"""


@pytest.mark.parametrize(
    ("name", "untyped"),
    [("a", True), ("b", True), ("c", True), ("d", True), ("e", False), ("f", False)],
)
def test_the_parse_sees_object_anywhere_in_an_annotation(name: str, untyped: bool) -> None:
    assert (name in _untyped(_SHAPES)) is untyped
