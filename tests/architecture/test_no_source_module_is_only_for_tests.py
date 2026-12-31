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

#: Modules started by name rather than imported, and the file that starts each. `service_probe` is
#: not production: a test unit and a restart drill start it, and it ships so they can.
_STARTED_BY_NAME = {
    "remote_agents.__main__": "pyproject.toml",
    "remote_agents.adapters.tmux.session_runner": "src/remote_agents/adapters/tmux/gateway.py",
    "remote_agents.step_event": "src/remote_agents/adapters/agents/hook_settings.py",
    "remote_agents.service_probe": "systemd/remote-agents-test.service",
}


def _modules(package: Path) -> dict[str, Path]:
    return {
        ".".join((package.name, *path.relative_to(package).with_suffix("").parts)).removesuffix(
            ".__init__"
        ): path
        for path in package.rglob("*.py")
    }


def _unreachable(package: Path, entries: set[str]) -> set[str]:
    """Every module no entry point reaches, wherever along the way an import is written."""
    modules = _modules(package)
    imports: dict[str, set[str]] = {}
    for name, path in modules.items():
        imports[name] = set()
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
            imports[name] |= found
    reached: set[str] = set()
    waiting = set(entries)
    while waiting:
        name = waiting.pop()
        if name in modules and name not in reached:
            reached.add(name)
            # Importing `a.b.c` runs `a` and `a.b` first.
            waiting |= imports[name] | {name.rpartition(".")[0]}
    return {
        name for name, path in modules.items() if name not in reached and path.name != "__init__.py"
    }


def test_every_source_module_is_reached_from_an_entry_point() -> None:
    assert _unreachable(_PACKAGE, set(_STARTED_BY_NAME)) == set()


def test_every_module_started_by_name_is_named_where_it_is_started() -> None:
    for module, starter in _STARTED_BY_NAME.items():
        assert module in (_ROOT / starter).read_text(encoding="utf-8"), (module, starter)


def test_a_module_nothing_reaches_is_found(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    (package / "sub").mkdir(parents=True)
    (package / "__init__.py").write_text("from pkg import used\n", encoding="utf-8")
    (package / "used.py").write_text(
        "def f():\n    from .sub import deep\n    return deep\n", encoding="utf-8"
    )
    (package / "sub" / "__init__.py").write_text("", encoding="utf-8")
    (package / "sub" / "deep.py").write_text("", encoding="utf-8")
    (package / "sub" / "dead.py").write_text("import pkg.sub.pair\n", encoding="utf-8")
    (package / "sub" / "pair.py").write_text("import pkg.sub.dead\n", encoding="utf-8")

    assert _unreachable(package, {"pkg"}) == {"pkg.sub.dead", "pkg.sub.pair"}
