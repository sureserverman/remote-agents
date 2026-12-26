"""An account a limits row stands for: its identity, its reading and what declares it (DEC-200)."""

from __future__ import annotations

import ast
import dataclasses
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.ports import limit_account
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import (
    AccountDescriptor,
    AccountId,
    AccountLimits,
    AccountReader,
    Count,
    EnteredKeys,
    KeySource,
    Money,
    RowLayout,
)


def _fields(kind: type) -> tuple[str, ...]:
    return tuple(field.name for field in dataclasses.fields(kind))


def _offers(protocol: type) -> set[str]:
    return {name for name in vars(protocol) if not name.startswith("_")}


@pytest.mark.parametrize("value", ["ollama-cloud", "claude", "a", "9router", "x" * 64])
def test_an_id_of_lower_case_letters_digits_and_hyphens_is_an_account(value: str) -> None:
    assert AccountId(value).value == value
    assert str(AccountId(value)) == value


@pytest.mark.parametrize(
    "value",
    ["", "Ollama", "ollama cloud", "ollama_cloud", "-ollama", "ollama.cloud", "x" * 65, "é"],
)
def test_any_other_id_is_refused(value: str) -> None:
    with pytest.raises(ValueError):
        AccountId(value)


def test_the_two_layouts() -> None:
    assert {layout.name for layout in RowLayout} == {"WINDOWS", "CELLS"}


def test_a_count_and_an_amount_carry_what_a_row_says() -> None:
    assert _fields(Count) == ("label", "used", "limit", "resets_at", "title")
    assert _fields(Money) == ("label", "spent", "total")
    midnight = datetime(2026, 12, 27, tzinfo=UTC)
    assert Count("free requests", 312, 1000, midnight).used == 312
    assert Count("free requests", 1000, 1000, None).limit == 1000
    assert Money("credit", 2.4, 10.0).total == 10.0
    assert Money("credit", 2.4, None).total is None


@pytest.mark.parametrize(("used", "limit"), [(1001, 1000), (-1, 1000), (0, 0), (0, -1)])
def test_a_count_outside_its_limit_is_refused(used: int, limit: int) -> None:
    with pytest.raises(ValueError):
        Count("free requests", used, limit, None)


@pytest.mark.parametrize(
    ("spent", "total"),
    [(-0.01, None), (1.0, -1.0), (float("nan"), None), (1.0, float("inf"))],
)
def test_an_amount_that_is_no_amount_is_refused(spent: float, total: float | None) -> None:
    with pytest.raises(ValueError):
        Money("credit", spent, total)


@pytest.mark.parametrize("label", ["", " free"])
def test_a_figure_needs_a_trimmed_label(label: str) -> None:
    with pytest.raises(ValueError):
        Count(label, 1, 2, None)
    with pytest.raises(ValueError):
        Money(label, 1.0, None)


def test_an_account_reading_carries_every_field_of_an_agents() -> None:
    """A field added to an agent's reading is one the account's reading would silently drop."""
    agent = set(_fields(AgentLimits)) - {"profile_id"}
    assert set(_fields(AccountLimits)) == agent | {
        "account",
        "figures",
        "key_label",
        "key_mark",
        "key_fault",
    }
    for field in dataclasses.fields(AccountLimits):
        if field.name in agent:
            assert field.default == AgentLimits.__dataclass_fields__[field.name].default


def test_a_descriptor_declares_the_account_and_builds_its_reader() -> None:
    assert _fields(AccountDescriptor) == (
        "id",
        "name",
        "layout",
        "switch",
        "entry_names",
        "reader",
    )


def test_the_protocols_offer_what_their_callers_may_ask() -> None:
    assert _offers(KeySource) >= {"read"}
    assert "label" in KeySource.__annotations__
    assert _offers(AccountReader) == {"limits"}


def test_a_frontend_cannot_read_an_entered_key_back() -> None:
    assert _offers(EnteredKeys) == {"held", "set", "clear"}


def test_the_port_imports_only_the_domain_and_the_ports() -> None:
    tree = ast.parse(Path(limit_account.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    ours = {name for name in imported if name.startswith("remote_agents")}
    assert ours
    assert all(name.startswith(("remote_agents.domain", "remote_agents.ports")) for name in ours)
