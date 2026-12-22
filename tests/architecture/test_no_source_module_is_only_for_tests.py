"""What ships is what runs: a module only tests import belongs under `tests/`.

An authorization gate and a runtime coordinator sat in `src/` for months with their own tests,
and a security test asserted the gate rather than the check the bot makes. Code like that reads
as a guarantee the product does not give.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = _ROOT / "src" / "remote_agents"

#: Modules started by name rather than imported, and the file that starts each.
_STARTED_BY_NAME = {
    "remote_agents.__main__": "pyproject.toml",
    "remote_agents.adapters.tmux.session_runner": "src/remote_agents/adapters/tmux/gateway.py",
    "remote_agents.service_probe": "systemd/remote-agents-test.service",
}


def _modules(package: Path) -> dict[str, Path]:
    return {
        ".".join((package.name, *path.relative_to(package).with_suffix("").parts)).removesuffix(
            ".__init__"
        ): path
        for path in package.rglob("*.py")
    }


def _never_imported(package: Path) -> set[str]:
    """Every module no other module of the package imports, wherever the import is written."""
    modules = _modules(package)
    imported: set[str] = set()
    for name, path in modules.items():
        here = name.split(".") if path.name == "__init__.py" else name.split(".")[:-1]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found = {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                above = here[: len(here) - node.level + 1] if node.level else []
                source = ".".join([*above, *filter(None, [node.module])])
                found = {source, *(f"{source}.{alias.name}" for alias in node.names)}
            else:
                continue
            imported |= found - {name}
    return {
        name
        for name, path in modules.items()
        if name not in imported and path.name != "__init__.py"
    }


def test_every_source_module_is_imported_or_started_by_production() -> None:
    assert _never_imported(_PACKAGE) == set(_STARTED_BY_NAME)


def test_every_module_started_by_name_is_named_where_it_is_started() -> None:
    for module, starter in _STARTED_BY_NAME.items():
        assert module in (_ROOT / starter).read_text(encoding="utf-8"), (module, starter)


def test_a_module_nothing_imports_is_found(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text("from pkg import used\n", encoding="utf-8")
    (package / "used.py").write_text(
        "def f():\n    from .sub import deep\n    return deep\n", encoding="utf-8"
    )
    (package / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (package / "sub" / "deep.py").write_text("", encoding="utf-8")
    (package / "sub" / "dead.py").write_text("import pkg.sub.dead\n", encoding="utf-8")

    assert _never_imported(package) == {"pkg.sub.dead"}
