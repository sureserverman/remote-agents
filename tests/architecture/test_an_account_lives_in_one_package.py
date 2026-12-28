"""A provider account is one package that knows no agent (ARCH-02, DEC-070, DEC-200).

Four rules, each a structural sweep:

- only `adapters/accounts/registry.py` imports an account's package;
- only the composition imports that registry;
- an account's module imports, of this project, `domain`, `ports` and `accounts/http.py`, and
  sends nothing and starts nothing of its own;
- it names no agent: which stores may hold its key is the composition's to know, and the words
  the owner reads must hold for an owner who uses another agent. A docstring may name one.

Each sweep refuses a root that yields no module, since a gate that examined nothing looks like
one that passed (DEC-010).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

_PACKAGE = Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_ACCOUNTS = "remote_agents.adapters.accounts"
_ALLOWED = ("remote_agents.domain", "remote_agents.ports", f"{_ACCOUNTS}.http")

#: Standard modules that would be a second way out: the shared request is the one that refuses a
#: redirect and bounds what it reads.
_WAYS_OUT = frozenset(
    {"asyncio", "ftplib", "http", "multiprocessing", "os", "socket", "subprocess", "urllib"}
)


def _modules(package: Path) -> list[tuple[str, ast.Module]]:
    found = [
        (str(path.relative_to(package)), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(package.rglob("*.py"))
        if "__pycache__" not in path.parts
    ]
    if not any(name.startswith("adapters/accounts/") for name, _tree in found):
        raise AssertionError(f"no module of adapters/accounts under {package}; refusing to pass")
    return found


def _account_of(relative: str) -> str | None:
    parts = Path(relative).parts
    return parts[2] if len(parts) > 3 and parts[:2] == ("adapters", "accounts") else None


def _imports(relative: str, tree: ast.Module) -> Iterator[str]:
    """Every name an import statement reaches, relative ones resolved, and every dotted path of
    this project spelled as a string, which `importlib` takes."""
    here = ["remote_agents", *Path(relative).parts[:-1]]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            above = here[: len(here) - node.level + 1] if node.level else []
            source = ".".join([*above, *filter(None, [node.module])])
            yield from (f"{source}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if re.fullmatch(r"remote_agents(\.\w+)+", node.value):
                yield node.value


def _within(name: str, *packages: str) -> bool:
    return any(name == package or name.startswith(package + ".") for package in packages)


def foreign_account_imports(package: Path) -> list[str]:
    modules = _modules(package)
    accounts = {account for name, _tree in modules if (account := _account_of(name))}
    return [
        f"{relative}: imports {name}"
        for relative, tree in modules
        if relative != "adapters/accounts/registry.py"
        for name in _imports(relative, tree)
        for account in sorted(accounts - {_account_of(relative)})
        if _within(name, f"{_ACCOUNTS}.{account}")
    ]


def foreign_registry_imports(package: Path) -> list[str]:
    return [
        f"{relative}: imports {name}"
        for relative, tree in _modules(package)
        if not relative.startswith("composition/") and relative != "bootstrap.py"
        for name in _imports(relative, tree)
        if _within(name, f"{_ACCOUNTS}.registry")
    ]


def account_reaches(package: Path) -> list[str]:
    """What an account's module imports beyond its bounds."""
    offenders = []
    for relative, tree in _modules(package):
        account = _account_of(relative)
        if account is None:
            continue
        for name in _imports(relative, tree):
            if _within(name, "remote_agents"):
                if not _within(name, *_ALLOWED, f"{_ACCOUNTS}.{account}"):
                    offenders.append(f"{relative}: imports {name}")
            elif name.partition(".")[0] in _WAYS_OUT:
                offenders.append(f"{relative}: imports {name}")
    return offenders


def _agent_names() -> tuple[str, ...]:
    from remote_agents.adapters.agents.registry import provider_descriptors

    names: set[str] = set()
    for descriptor in provider_descriptors():
        names |= {str(descriptor.profile_id), descriptor.name.lower()}
        if isinstance(descriptor.hooks, str):
            names.add(descriptor.hooks)
        if descriptor.program is not None:
            names |= {descriptor.program.name, descriptor.program.label.lower()}
    return tuple(sorted(names))


def named_agents(package: Path, names: tuple[str, ...]) -> list[str]:
    """Every agent named in a string of an account's module, docstrings aside.

    `OpenCode Go` is an account and `opencode.ai` a host: neither names the agent.
    """
    agent = re.compile(
        rf"(?<![\w-])({'|'.join(map(re.escape, names))})(?![\w-]|\.\w| go\b)", re.IGNORECASE
    )
    offenders = []
    for relative, tree in _modules(package):
        if _account_of(relative) is None:
            continue
        prose = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) not in prose and (hit := agent.search(node.value)):
                    offenders.append(f"{relative}:{node.lineno}: names {hit.group(1)}")
    return offenders


def test_only_the_registry_imports_an_account() -> None:
    assert foreign_account_imports(_PACKAGE) == []


def test_only_the_composition_imports_the_registry() -> None:
    assert foreign_registry_imports(_PACKAGE) == []


def test_an_account_imports_the_domain_the_ports_and_the_shared_request() -> None:
    assert account_reaches(_PACKAGE) == []


def test_an_account_names_no_agent() -> None:
    assert named_agents(_PACKAGE, _agent_names()) == []


def test_the_registry_lists_every_account_there_is_a_package_for() -> None:
    from remote_agents.adapters.accounts.registry import account_descriptors

    packages = {account for name, _ in _modules(_PACKAGE) if (account := _account_of(name))}
    listed = [str(account.id).replace("-", "_") for account in account_descriptors()]
    assert sorted(listed) == sorted(packages)


def _tree(root: Path, **files: str) -> Path:
    package = root / "remote_agents"
    for name, text in {"adapters/accounts/registry": "", **files}.items():
        path = package / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return package


def test_each_breach_is_found(tmp_path: Path) -> None:
    package = _tree(
        tmp_path,
        **{
            "adapters/accounts/registry": f"from {_ACCOUNTS} import one, two\n",
            "adapters/accounts/one/__init__": f"from {_ACCOUNTS} import http, two\n",
            "adapters/accounts/one/reader": (
                '"""Codex is prose here."""\n'
                "from ..two import reader\n"
                "from remote_agents.domain.models import ProfileId\n"
                "import urllib.request\n"
                "from remote_agents import config\n"
                'HOST = "https://opencode.ai/go"\n'
                'NAME = "OpenCode Go"\n'
                'WORDS = "reads the key OpenCode stores"\n'
                'WHO = ("claude",)\n'
            ),
            "adapters/accounts/two/__init__": "",
            "adapters/tui/rows": f'PATH = "{_ACCOUNTS}.one"\nimport {_ACCOUNTS}.registry\n',
            "composition/backend": f"from {_ACCOUNTS}.registry import account_descriptors\n",
        },
    )

    assert foreign_account_imports(package) == [
        f"adapters/accounts/one/__init__.py: imports {_ACCOUNTS}.two",
        f"adapters/accounts/one/reader.py: imports {_ACCOUNTS}.two.reader",
        f"adapters/tui/rows.py: imports {_ACCOUNTS}.one",
    ]
    assert foreign_registry_imports(package) == [
        f"adapters/tui/rows.py: imports {_ACCOUNTS}.registry"
    ]
    assert account_reaches(package) == [
        f"adapters/accounts/one/__init__.py: imports {_ACCOUNTS}.two",
        f"adapters/accounts/one/reader.py: imports {_ACCOUNTS}.two.reader",
        "adapters/accounts/one/reader.py: imports urllib.request",
        "adapters/accounts/one/reader.py: imports remote_agents.config",
    ]
    assert named_agents(package, _agent_names()) == [
        "adapters/accounts/one/reader.py:8: names OpenCode",
        "adapters/accounts/one/reader.py:9: names claude",
    ]


def test_a_tree_with_no_accounts_is_refused(tmp_path: Path) -> None:
    (tmp_path / "remote_agents").mkdir()
    with pytest.raises(AssertionError, match="refusing to pass"):
        foreign_account_imports(tmp_path / "remote_agents")
