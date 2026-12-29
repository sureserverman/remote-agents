"""`docs/agent-parity.md` says what each agent can do here, and is true.

It is rendered from the registry by `scripts/dev/render_agent_parity.py`. Three things keep it so:
the page equals that output, every "no" names a decision or an open backlog entry that exists, and
the rows read every capability the provider contract pins.
"""

from __future__ import annotations

import re
import runpy
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors

_ROOT = Path(__file__).resolve().parents[2]
_RENDERER = runpy.run_path(str(_ROOT / "scripts" / "dev" / "render_agent_parity.py"))
_REGISTERS = Path("/home/user/vault/Portfolio/infra/remote-agents")
_AGAIN = "run `uv run --locked python scripts/dev/render_agent_parity.py --write`"


def _cells() -> list[tuple[str, str, str | None]]:
    return [
        (row.title, str(agent.profile_id), row.how(agent))
        for row in _RENDERER["ROWS"]
        for agent in provider_descriptors()
    ]


def test_the_page_is_what_the_registry_renders() -> None:
    page = (_ROOT / "docs" / "agent-parity.md").read_text(encoding="utf-8")
    assert page == _RENDERER["render"](), _AGAIN


def test_a_changed_descriptor_changes_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """One capability taken from one agent, for each field the rows read."""
    render = _RENDERER["render"]
    agents = provider_descriptors()
    before = render()
    unseen = []
    for name in sorted({field for row in _RENDERER["ROWS"] for field in row.fields}):
        (holder, *_rest) = [agent for agent in agents if getattr(agent, name)]
        without = replace(holder, **{name: False if name == "note_rollover" else None})
        changed = tuple(without if agent is holder else agent for agent in agents)
        monkeypatch.setitem(render.__globals__, "provider_descriptors", lambda now=changed: now)
        if render() == before:
            unseen.append(name)
    assert unseen == [], "no row's answer depends on these fields"


def test_the_rows_read_every_capability_the_contract_pins() -> None:
    sys.path.insert(0, str(_ROOT / "tests" / "provider_contract"))
    try:
        from requirements import DECLARATIONS
    finally:
        sys.path.pop(0)
    read = {field for row in _RENDERER["ROWS"] for field in row.fields}
    pinned = {field for declared in DECLARATIONS.values() for field in declared}
    # `message_route` until its row exists (message-routes Sub-plan 1 Task 3.1).
    assert pinned - read == {"message_route"}


def test_every_no_has_one_reason_and_no_reason_outlives_its_no() -> None:
    missing = {(title, profile) for title, profile, how in _cells() if how is None}
    explained = [(title, profile) for title, profiles in _RENDERER["GAPS"] for profile in profiles]
    assert sorted(explained) == sorted(missing)


def test_every_reason_names_an_entry_and_not_only_words() -> None:
    references = [reference for reference, _reason in _RENDERER["GAPS"].values()]
    assert [r for r in references if not re.fullmatch(r"DEC-\d{3}|BL-\d{3}", r)] == []


def _register(name: str) -> str:
    """One register's text. The vault is a network drive that can stop answering, and a read then
    never returns: so a process of its own reads it, which can be killed."""
    try:
        there = subprocess.run(["test", "-d", str(_REGISTERS)], timeout=20).returncode == 0
        ran = subprocess.run(["cat", str(_REGISTERS / name)], capture_output=True, timeout=20)
    except subprocess.TimeoutExpired:  # pragma: no cover - the drive did not answer
        pytest.skip("the drive that holds the decision and backlog registers does not answer")
    if not there:  # pragma: no cover - the vault is not always mounted
        pytest.skip("the decision and backlog registers are not mounted on this host")
    assert ran.returncode == 0, ran.stderr.decode()
    return ran.stdout.decode()


def test_every_named_entry_exists() -> None:
    headings = set()
    for register in ("decisions.md", "backlog.md"):
        text = _register(register)
        headings |= set(re.findall(r"^## ((?:DEC|BL)-\d{3}) ", text, re.MULTILINE))
    named = {reference for reference, _reason in _RENDERER["GAPS"].values()}
    assert named - headings == set()


_WAYS = {
    "remote_control": "one switch for this computer",
    "remote_control_default": "per session, with a default in Settings",
    "runtime": "by pairing this computer",
}


@pytest.mark.parametrize("pairs", [True, False])
@pytest.mark.parametrize("starts_connected", [True, False])
@pytest.mark.parametrize("switch", [True, False])
def test_the_cell_names_each_way_an_agent_can_be_reached(
    switch: bool, starts_connected: bool, pairs: bool
) -> None:
    agents = {str(agent.profile_id): agent for agent in provider_descriptors()}
    (row,) = [r for r in _RENDERER["ROWS"] if r.title == "Reach it from its maker's own app"]
    declared = {
        "remote_control": agents["agy"].remote_control if switch else None,
        "remote_control_default": agents["agy"].remote_control_default
        if starts_connected
        else None,
        "runtime": agents["opencode"].runtime if pairs else None,
    }
    named = ", and ".join(words for field, words in _WAYS.items() if declared[field] is not None)
    assert row.how(replace(agents["agy"], **declared)) == (f"yes, {named}" if named else None)
