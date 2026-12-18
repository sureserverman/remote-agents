"""The engine names no frontend (ARCH-08).

`composition/service.py` composes and runs `serve`'s passes. A frontend that runs inside
`serve` is an owner channel, wired by a builder; the engine module imports none of them.

`_STILL_TIED` lists what still ties the module to a frontend, **exactly**: a tie added fails
this test, and a tie removed without its entry fails it too, so the list can only shrink by
being edited alongside the code. It is empty when the engine names no frontend.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ENGINE = Path(__file__).resolve().parents[2] / "src/remote_agents/composition/service.py"

_FRONTEND_PACKAGES = ("remote_agents.adapters.telegram", "remote_agents.adapters.tui")
_FRONTEND_NAMES = frozenset({"TelegramSecrets"})
_FIELD_SUFFIXES = ("_notifier", "_announcer", "_notice_flush")

_STILL_TIED: frozenset[str] = frozenset(
    {
        "import remote_agents.adapters.telegram.limit_reset_notifications",
        "import remote_agents.adapters.telegram.rollover_notifications",
        "import remote_agents.adapters.telegram.schedule_notifications",
        "import remote_agents.adapters.telegram.service",
        "import remote_agents.adapters.telegram.trust_notifications",
        "name TelegramSecrets",
        "field boundary",
        "field binding_notifier",
        "field limit_reset_notifier",
        "field relay_announcer",
        "field relay_notice_flush",
        "field restart_notifier",
        "field rollover_notifier",
        "field schedule_notifier",
        "field screen_check_notifier",
        "field trust_notifier",
    }
)


def _is_frontend(module: str) -> bool:
    return any(
        module == package or module.startswith(package + ".") for package in _FRONTEND_PACKAGES
    )


def engine_ties(source: str) -> frozenset[str]:
    """Every tie `source` has to a frontend: imports, frontend names, and channel-shaped fields."""
    tree = ast.parse(source)
    ties: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if _is_frontend(node.module):
                ties.add(f"import {node.module}")
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                if _is_frontend(full) and not _is_frontend(node.module):
                    ties.add(f"import {full}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_frontend(alias.name):
                    ties.add(f"import {alias.name}")
        elif isinstance(node, ast.Name) and node.id in _FRONTEND_NAMES:
            ties.add(f"name {node.id}")
        elif isinstance(node, ast.alias) and node.name in _FRONTEND_NAMES:
            ties.add(f"name {node.name}")
        elif isinstance(node, ast.ClassDef) and node.name == "ServiceComposition":
            for statement in node.body:
                if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                    name = statement.target.id
                    if name == "boundary" or name.endswith(_FIELD_SUFFIXES):
                        ties.add(f"field {name}")
    return frozenset(ties)


def _parsed() -> ast.Module:
    tree = ast.parse(_ENGINE.read_text(encoding="utf-8"))
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    assert any(node.name == "ServiceComposition" for node in classes), (
        f"{_ENGINE} parsed to no ServiceComposition; this test would pass vacuously"
    )
    return tree


def test_the_engine_ties_are_exactly_the_listed_ones() -> None:
    _parsed()
    ties = engine_ties(_ENGINE.read_text(encoding="utf-8"))
    added = sorted(ties - _STILL_TIED)
    removed = sorted(_STILL_TIED - ties)
    assert not added, f"the engine gained a tie to a frontend: {added}"
    assert not removed, f"these ties are gone; remove them from _STILL_TIED too: {removed}"


def test_the_sweep_sees_each_kind_of_tie() -> None:
    planted = (
        "from remote_agents.adapters.telegram.service import PrivateBotBoundary\n"
        "from remote_agents.adapters import tui\n"
        "import remote_agents.adapters.telegram.channel\n"
        "from remote_agents.config import TelegramSecrets\n"
        "class ServiceComposition:\n"
        "    boundary: object\n"
        "    some_notifier: object = None\n"
        "    relay_announcer: object = None\n"
        "    relay_notice_flush: object = None\n"
        "    terminal: object = None\n"
    )
    assert engine_ties(planted) == {
        "import remote_agents.adapters.telegram.service",
        "import remote_agents.adapters.tui",
        "import remote_agents.adapters.telegram.channel",
        "name TelegramSecrets",
        "field boundary",
        "field some_notifier",
        "field relay_announcer",
        "field relay_notice_flush",
    }


def test_a_module_naming_no_frontend_has_no_ties() -> None:
    assert (
        engine_ties("from remote_agents.application.owner_channel import OwnerChannels\n") == set()
    )
