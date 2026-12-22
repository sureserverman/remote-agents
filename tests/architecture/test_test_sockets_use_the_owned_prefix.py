"""Every tmux server a test starts is named by the one helper, so it has an owner.

tmux never removes its socket file, and a killed test run never reaches its own cleanup, so
`tests/conftest.py` clears both: this run's at its finish, a dead run's at the next start. It can
only do that for a server that says whose it is, which is what `owned_sockets.owned_socket()`
builds into the name. Names made any other way escaped before: 5,206 dead files on 2026-10-07,
and eleven live servers on 2026-12-22.

So the rule is a property of the source, swept over every test file. A name nobody owns is
allowed only where no server is started: the unit tests hand literal names to a fake runner.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest
from owned_sockets import OWNER_VARIABLE, PREFIX, owned_socket, owner_of, this_process

#: Anchored to this file, so a run from another directory still sweeps the real tree.
_TESTS = Path(__file__).resolve().parents[1]
_HELPER = _TESTS / "support" / "owned_sockets.py"

#: These build names for a cleanup they drive with a fake tmux.
_FAKED = {_TESTS / "architecture" / "test_socket_cleanup_runs_once.py"}

_NAMES = (PREFIX, "ra-drill-")

#: A launchd label, not a server.
_LABEL = f"{PREFIX}launchd-drill"


def _offences(source: str, *, may_be_fake: bool) -> Iterator[int]:
    tree = ast.parse(source)
    prose = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    inside = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr)
              for part in node.values}  # fmt: skip
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            first = node.values[0] if node.values else None
            if isinstance(first, ast.Constant) and _is_name(first.value):
                yield node.lineno
        elif isinstance(node, ast.Constant) and id(node) not in prose | inside:
            if not may_be_fake and _is_name(node.value) and node.value not in (*_NAMES, _LABEL):
                yield node.lineno
        elif isinstance(node, ast.Call) and may_be_fake and _runs_a_program(node):
            yield from (
                part.lineno
                for argument in node.args
                for part in ast.walk(argument)
                if isinstance(part, ast.Constant) and _is_name(part.value)
            )


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_NAMES)


def _runs_a_program(call: ast.Call) -> bool:
    return ast.unparse(call.func).startswith(("subprocess.", "asyncio.create_subprocess_"))


def test_every_server_name_comes_from_the_helper() -> None:
    offenders = [
        f"{path.relative_to(_TESTS)}:{line}"
        for path in sorted(_TESTS.rglob("*.py"))
        if path != _HELPER and path not in _FAKED
        for line in _offences(
            path.read_text(encoding="utf-8"), may_be_fake=path.is_relative_to(_TESTS / "unit")
        )
    ]
    assert not offenders, "name these with owned_sockets.owned_socket():\n  " + "\n  ".join(
        offenders
    )


@pytest.mark.parametrize(
    ("source", "in_unit"),
    [
        (f'socket = "{PREFIX}mine"', False),
        (f'socket = f"{PREFIX}{{uuid4().hex}}"', False),
        (f'socket = f"{PREFIX}{{uuid4().hex}}"', True),
        (f'subprocess.run(["tmux", "-L", "{PREFIX}mine", "new-session"])', True),
    ],
)
def test_the_sweep_sees_a_name_made_by_hand(source: str, in_unit: bool) -> None:
    assert list(_offences(source, may_be_fake=in_unit)) == [1]


def test_the_sweep_reads_past_prose_and_a_fake_runners_name() -> None:
    assert not list(_offences(f'"""Sockets named `{PREFIX}…`."""', may_be_fake=False))
    assert not list(_offences(f'TmuxGateway("{PREFIX}fake", runner)', may_be_fake=True))


def test_a_name_from_the_helper_says_whose_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session's, in every worker and child; this process's own outside a session."""
    first, second = owned_socket("fkey"), owned_socket("fkey")
    assert first != second and "-fkey-" in first
    owner = owner_of(first)
    assert owner is not None
    assert owner == owner_of("", str(owner))

    monkeypatch.delenv(OWNER_VARIABLE)
    assert owner_of(owned_socket()) == this_process()


def test_a_name_leaves_room_for_the_socket_path() -> None:
    """A Unix socket path holds 104 bytes on macOS, where tmux resolves /tmp to /private/tmp."""
    assert len(f"/private/tmp/tmux-501/{owned_socket('attribution')}") < 104
