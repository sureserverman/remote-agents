"""A limits switch is built from its vertical's declared spec, never wired by name (BL-164).

Three composition modules each passed `claude_limits_switch=partial(read_claude_limits_source,
path)` and its two twins, so a fifth provider's switch would have cost an edit in every one of
them and a new wrapper in `config.py`. The registry now takes one factory: given a declared
`LimitsSourceSpec`, it answers the switch that reads that spec's key. Composition builds the
factory once from the config path (`limits_switch_from_config`), and names no provider.

The registry cannot take the path itself: `adapters/agents` may not import
`remote_agents.config` (ARCH-02, `check_imports.py`), so the reading half is composition's.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.composition.limits_source import (
    ConfigChoiceSetting,
    limits_switch_from_config,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

_COMPOSITION = Path(__file__).resolve().parents[2] / "src" / "remote_agents" / "composition"
_WRAPPER = re.compile(r"^read_[a-z]+_limits_source$")

_CONFIG = """
[paths]
dev_root = "/tmp/dev"

[limits]
claude_context_window = 200000
"""


def _declared_specs() -> list[LimitsSourceSpec]:
    return [d.limits_source for d in provider_descriptors() if d.limits_source is not None]


def test_every_declaring_vertical_is_given_the_switch_built_from_its_own_spec() -> None:
    """The factory is asked once for each declared spec, and for no other.

    Red if the registry builds a declaring vertical with no switch: that vertical's reader
    would read nothing, whatever the owner set.
    """
    asked: list[str] = []

    def factory(spec: LimitsSourceSpec) -> Callable[[], str]:
        asked.append(spec.config_key)
        return lambda: spec.default

    descriptors = provider_descriptors(limits_switch_for=factory)

    declared = sorted(d.limits_source.config_key for d in descriptors if d.limits_source)
    assert declared, "no vertical declares a limits switch; the test proves nothing"
    assert sorted(asked) == declared


@pytest.mark.parametrize("spec", _declared_specs(), ids=lambda spec: spec.config_key)
async def test_a_value_written_through_the_settings_port_is_what_the_switch_reads_next(
    tmp_path: Path, spec: LimitsSourceSpec
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(_CONFIG, encoding="utf-8")
    switch = limits_switch_from_config(path)(spec)
    setting = ConfigChoiceSetting(path, spec.config_key, spec.cycle, spec.default)
    assert switch() == spec.default

    chosen = next(value for value in spec.cycle if value != spec.default)
    await setting.write(chosen)

    assert switch() == chosen


def test_a_value_outside_the_spec_s_cycle_reads_as_its_default(tmp_path: Path) -> None:
    for spec in _declared_specs():
        path = tmp_path / f"{spec.config_key}.toml"
        path.write_text(_CONFIG + f'{spec.config_key} = "no-such-value"\n', encoding="utf-8")
        assert limits_switch_from_config(path)(spec)() == spec.default


@pytest.mark.parametrize("spec", _declared_specs(), ids=lambda spec: spec.config_key)
def test_every_declared_key_is_a_field_the_loader_fills(spec: LimitsSourceSpec) -> None:
    """`doctor` reads each switch off the loaded config by its key, falling back to the
    default; a spec whose `AppConfig` field was forgotten would be reported at its default
    whatever the owner set. The key's closed set is the spec's cycle, so the loader and the
    Settings row agree on which values exist."""
    from dataclasses import fields

    from remote_agents.config import AppConfig

    by_name = {field.name: field for field in fields(AppConfig)}
    assert spec.config_key in by_name
    assert by_name[spec.config_key].default == spec.default


def _offences(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg and node.arg.endswith("_limits_switch"):
            found.append(f"keyword {node.arg}")
        elif isinstance(node, ast.Name) and _WRAPPER.match(node.id):
            found.append(f"name {node.id}")
        elif isinstance(node, ast.alias) and _WRAPPER.match(node.asname or node.name):
            found.append(f"import {node.name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _WRAPPER.match(node.value) or node.value.endswith("_limits_switch"):
                found.append(f"string {node.value!r}")
    return found


def test_no_composition_module_names_a_provider_s_switch_or_wrapper() -> None:
    modules = sorted(_COMPOSITION.glob("*.py"))
    assert modules, f"no module parsed under {_COMPOSITION}; the check would pass vacuously"
    offences = {
        module.name: found
        for module in modules
        if (found := _offences(ast.parse(module.read_text(encoding="utf-8"))))
    }
    assert offences == {}
