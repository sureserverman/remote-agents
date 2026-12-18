"""The engine names no frontend (ARCH-08).

`composition/service.py` composes and runs `serve`'s passes. A frontend that runs inside
`serve` is an owner channel, wired by a builder; the engine module names none of them.

`_STILL_TIED` lists what still ties the module to a frontend, **exactly**, counting each
import statement: a tie added fails this test (a second import of a listed module included),
and a tie removed without its entry fails it too, so the list can only shrink by being edited
alongside the code. It is empty when the engine names no frontend.

The kinds of tie swept, and only these: an import of a `remote_agents.adapters.telegram` or
`remote_agents.adapters.tui` module, absolute or relative; an attribute reached into one
through an imported parent package (`adapters.telegram.service`); a string that is exactly one
of their module names (`importlib.import_module("...")`); the name `TelegramSecrets`; and a
`ServiceComposition` field named `boundary`, ending in `_notifier`, `_announcer` or
`_notice_flush`, or starting with `telegram` or `tui`. A frontend type re-exported through a
module outside those packages is not seen here; the fresh-interpreter check Task 3.2 adds
catches whatever such a route loads.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

_ENGINE = Path(__file__).resolve().parents[2] / "src/remote_agents/composition/service.py"
_ENGINE_PACKAGE = "remote_agents.composition"

_FRONTEND_PACKAGES = ("remote_agents.adapters.telegram", "remote_agents.adapters.tui")
_FRONTEND_NAMES = frozenset({"TelegramSecrets"})
_FIELD_SUFFIXES = ("_notifier", "_announcer", "_notice_flush")
_FIELD_PREFIXES = ("telegram", "tui")

_STILL_TIED: tuple[str, ...] = (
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
)


def _is_frontend(module: str) -> bool:
    return any(
        module == package or module.startswith(package + ".") for package in _FRONTEND_PACKAGES
    )


def _absolute(node: ast.ImportFrom, package: str) -> str:
    """The module an `ImportFrom` names, with a relative one resolved against `package`."""
    if node.level == 0:
        return node.module or ""
    parts = package.split(".")
    base = parts[: len(parts) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _dotted(node: ast.expr) -> list[str] | None:
    names: list[str] = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    names.append(node.id)
    return names[::-1]


def engine_ties(source: str, package: str = _ENGINE_PACKAGE) -> Counter[str]:
    """Every tie `source` has to a frontend, of the kinds the module docstring lists."""
    tree = ast.parse(source)
    imports: Counter[str] = Counter()
    once: set[str] = set()
    parents: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _absolute(node, package)
            if _is_frontend(module):
                imports[f"import {module}"] += 1
            for alias in node.names:
                full = f"{module}.{alias.name}"
                if _is_frontend(full) and not _is_frontend(module):
                    imports[f"import {full}"] += 1
                elif any(p.startswith(full + ".") for p in _FRONTEND_PACKAGES):
                    parents[alias.asname or alias.name] = full
                if alias.name in _FRONTEND_NAMES:
                    once.add(f"name {alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_frontend(alias.name):
                    imports[f"import {alias.name}"] += 1
                elif any(p.startswith(alias.name + ".") for p in _FRONTEND_PACKAGES):
                    parents[alias.asname or alias.name.split(".")[0]] = (
                        alias.name if alias.asname else alias.name.split(".")[0]
                    )
        elif isinstance(node, ast.Name) and node.id in _FRONTEND_NAMES:
            once.add(f"name {node.id}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _is_frontend(node.value):
                once.add(f"string {node.value}")
        elif isinstance(node, ast.ClassDef) and node.name == "ServiceComposition":
            for statement in node.body:
                if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
                    name = statement.target.id
                    if (
                        name == "boundary"
                        or name.endswith(_FIELD_SUFFIXES)
                        or name.startswith(_FIELD_PREFIXES)
                    ):
                        once.add(f"field {name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            chain = _dotted(node)
            if chain and chain[0] in parents:
                full = ".".join([parents[chain[0]], *chain[1:]])
                if _is_frontend(full):
                    once.add(f"use {full}")
    return imports + Counter(once)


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
    listed = Counter(_STILL_TIED)
    added = sorted((ties - listed).elements())
    removed = sorted((listed - ties).elements())
    assert not added, f"the engine gained a tie to a frontend: {added}"
    assert not removed, f"these ties are gone; remove them from _STILL_TIED too: {removed}"


def test_the_sweep_sees_each_kind_of_tie() -> None:
    planted = (
        "from remote_agents.adapters.telegram.service import PrivateBotBoundary\n"
        "from remote_agents.adapters import tui\n"
        "from remote_agents.adapters import telegram as bot\n"
        "import remote_agents.adapters.telegram.channel\n"
        "import remote_agents.adapters.telegram.notices as notices\n"
        "from ..adapters.telegram.schedule_notifications import ScheduleNotifier\n"
        "from .. import adapters\n"
        "from remote_agents.config import TelegramSecrets as Secrets\n"
        "import importlib\n"
        "importlib.import_module('remote_agents.adapters.tui.app')\n"
        "adapters.telegram.service.run_private_bot\n"
        "class ServiceComposition:\n"
        "    boundary: object\n"
        "    some_notifier: object = None\n"
        "    relay_announcer: object = None\n"
        "    relay_notice_flush: object = None\n"
        "    telegram_view: object = None\n"
        "    terminal: object = None\n"
        "def later():\n"
        "    from remote_agents.adapters.telegram.service import build_private_bot\n"
    )
    assert engine_ties(planted) == Counter(
        {
            "import remote_agents.adapters.telegram.service": 2,
            "import remote_agents.adapters.tui": 1,
            "import remote_agents.adapters.telegram": 1,
            "import remote_agents.adapters.telegram.channel": 1,
            "import remote_agents.adapters.telegram.notices": 1,
            "import remote_agents.adapters.telegram.schedule_notifications": 1,
            "string remote_agents.adapters.tui.app": 1,
            "use remote_agents.adapters.telegram": 1,
            "use remote_agents.adapters.telegram.service": 1,
            "use remote_agents.adapters.telegram.service.run_private_bot": 1,
            "name TelegramSecrets": 1,
            "field boundary": 1,
            "field some_notifier": 1,
            "field relay_announcer": 1,
            "field relay_notice_flush": 1,
            "field telegram_view": 1,
        }
    )


def test_a_module_naming_no_frontend_has_no_ties() -> None:
    assert not engine_ties("from remote_agents.application.owner_channel import OwnerChannels\n")
