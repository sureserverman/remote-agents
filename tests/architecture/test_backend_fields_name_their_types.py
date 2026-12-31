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

The list check parses `application/backend.py` rather than importing it: with
`from __future__ import annotations` an imported annotation is a string, and the shape that
matters, a bare `object` anywhere in it (`object | None` included), is plainest in the tree.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest
from backend_types import ALLOWED_PACKAGES, backend_hints, named_class

_BACKEND = (
    Path(__file__).resolve().parents[2] / "src" / "remote_agents" / "application" / "backend.py"
)

#: The fields still typed `object`, exactly. Each name leaves when its field is typed.
_STILL_UNTYPED: frozenset[str] = frozenset()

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


def test_every_annotation_resolves_to_a_type_in_application_ports_or_domain() -> None:
    """Each annotation resolves, its `TYPE_CHECKING` imports included, and every class it
    names from this project lives in `application/`, `ports/` or `domain/`, never an adapter
    (ARCH-B1). Red if a field names a type that is not imported, or an adapter's."""
    hints = backend_hints()
    assert len(hints) >= _AT_LEAST
    outside = {}
    for name, hint in hints.items():
        cls = named_class(hint)
        if cls is None or not cls.__module__.startswith("remote_agents"):
            continue
        if not cls.__module__.startswith(ALLOWED_PACKAGES):
            outside[name] = cls.__module__
    assert outside == {}


#: What importing `application.backend` loaded from this project before its fields were typed
#: (measured at 83554855). Typing a field imports its class under `TYPE_CHECKING` only, so
#: this set may not grow: a frontend's test double reading a `Backend` pulls in no more.
#: `ports.limit_account` is `session_views`' own, not a field's: a limits row holds a `RowLayout`.
#: `ports.session_compact` is `session_actions`' own: what a press on Compact came to.
#: `ports.current_step` is `session_views`' own: it words the kinds of a step.
_LOADED_BEFORE = frozenset(
    {
        "remote_agents",
        "remote_agents.application",
        "remote_agents.application.backend",
        "remote_agents.application.permission_presets",
        "remote_agents.application.profiles",
        "remote_agents.application.project_catalog",
        "remote_agents.application.relative_time",
        "remote_agents.application.session_actions",
        "remote_agents.application.session_views",
        "remote_agents.domain",
        "remote_agents.domain.cli_generation",
        "remote_agents.domain.conversations",
        "remote_agents.domain.model_defaults",
        "remote_agents.domain.models",
        "remote_agents.domain.profiles",
        "remote_agents.domain.projects",
        "remote_agents.domain.remote_control",
        "remote_agents.domain.rollover",
        "remote_agents.domain.state_machine",
        "remote_agents.domain.trust",
        "remote_agents.ports",
        "remote_agents.ports.agent_activity",
        "remote_agents.ports.agent_server",
        "remote_agents.ports.agent_usage",
        "remote_agents.ports.current_step",
        "remote_agents.ports.git_checkout",
        "remote_agents.ports.handoff_envelopes",
        "remote_agents.ports.hook_review",
        "remote_agents.ports.limit_account",
        "remote_agents.ports.permission_bindings",
        "remote_agents.ports.permission_setting",
        "remote_agents.ports.rollover_store",
        "remote_agents.ports.schedules",
        "remote_agents.ports.session_compact",
        "remote_agents.ports.session_store",
        "remote_agents.ports.terminal",
        "remote_agents.ports.terminal_text",
        "remote_agents.ports.turn_interrupt",
    }
)


def test_importing_the_backend_loads_nothing_it_did_not_load_before() -> None:
    """A fresh interpreter, so no other test's imports hide a new one."""
    probe = (
        "import sys; import remote_agents.application.backend; "
        "print('\\n'.join(m for m in sys.modules if m.startswith('remote_agents')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    loaded = frozenset(result.stdout.split())
    assert "remote_agents.application.backend" in loaded, "the probe imported nothing"
    assert loaded - _LOADED_BEFORE == frozenset()
