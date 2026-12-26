"""A provider account composed as production composes it: its switch, its keys, its reading.

The account is a stand-in put in the accounts' registry, so nothing here asks a provider; the
file, the stores and `compose_backend` are the real ones, in a scratch home.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.accounts import registry
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.application.backend import Backend
from remote_agents.application.session_views import limit_rows
from remote_agents.composition.backend import compose_backend
from remote_agents.config import load_config
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote, UsageWindow
from remote_agents.ports.limit_account import (
    AccountDescriptor,
    AccountId,
    AccountLimits,
    KeySource,
    RowLayout,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec
from remote_agents.production import ProductionPaths

#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-composed-000"

ACCOUNT = AccountId("stand-in")


@dataclass
class StandIn:
    """An account whose reader answers one window, or raises what it is told to."""

    fault: Exception | None = None
    sources: Sequence[KeySource] = ()
    built: int = 0
    keys: list[str | None] = field(default_factory=list)

    def reader(self, sources: Sequence[KeySource]) -> StandIn:
        self.sources = sources
        self.built += 1
        return self

    def limits(self) -> AccountLimits:
        self.keys.append(next(iter(self.sources)).read(("stand-in-entry",)))
        if self.fault is not None:
            raise self.fault
        return AccountLimits(
            ACCOUNT, (UsageWindow("5h", 12.0, None),), observed_at=datetime.now(UTC)
        )

    def descriptor(self) -> AccountDescriptor:
        return AccountDescriptor(
            ACCOUNT,
            "Stand In",
            RowLayout.WINDOWS,
            LimitsSourceSpec(
                title="Stand In limits",
                row="Stand In",
                labels={"off": "off", "on": "on (reads a key, calls nobody)"},
                short={"off": "off", "on": "on"},
                cycle=("off", "on"),
                config_key=str(ACCOUNT),
                default="off",
                report={"off": "off", "on": "on (reads a key, calls nobody)"},
            ),
            ("stand-in-entry",),
            self.reader,
        )


@dataclass
class Composed:
    account: StandIn
    config: Path
    backend: Backend

    async def readings(self) -> dict[AccountId, AccountLimits]:
        return {entry.account: entry for entry in await self.backend.account_limits()}

    async def press(self, value: str) -> None:
        await self.backend.limit_accounts[ACCOUNT].port.write(value)


@pytest.fixture
def composed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Composed]:
    home = tmp_path / "home"
    (home / "dev").mkdir(parents=True)
    store = home / ".local" / "share" / "opencode"
    store.mkdir(parents=True)
    (store / "auth.json").write_text(
        json.dumps({"stand-in-entry": {"type": "api", "key": KEY}}), encoding="utf-8"
    )
    paths = ProductionPaths.for_home(home)
    (home / "registry.yaml").write_text("version: 1\nprojects: []\n", encoding="utf-8")
    path = home / "config.toml"
    path.write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\nregistry_path = "{home / "registry.yaml"}"\n'
        f'database_path = "{paths.database_path}"\n\n[limits]\nmax_label_length = 40\n'
        "project_page_size = 10\nactivity_poll_seconds = 30\n",
        encoding="utf-8",
    )
    account = StandIn()
    monkeypatch.setattr(registry, "account_descriptors", lambda: (account.descriptor(),))
    connection = open_database(tmp_path / "sessions.sqlite3")
    try:
        yield Composed(account, path, compose_backend(load_config(path), connection, paths))
    finally:
        connection.close()


def test_provider_accounts_follow_the_agents_own_plans(composed: Composed) -> None:
    agents = [str(d.profile_id) for d in provider_descriptors() if d.limits_layout is not None]

    assert [str(account) for account in composed.backend.limit_accounts] == [*agents, "stand-in"]
    setting = composed.backend.limit_accounts[ACCOUNT]
    assert (setting.name, setting.layout) == ("Stand In", RowLayout.WINDOWS)
    assert setting.spec.row == "Stand In"


async def test_an_account_is_off_and_unasked_until_it_is_turned_on(composed: Composed) -> None:
    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "off"

    entry = (await composed.readings())[ACCOUNT]

    assert (entry.absence, entry.note) == (LimitsAbsence.NOT_REPORTED, LimitsNote.OFF)
    assert composed.account.keys == []
    rows = limit_rows([entry], [composed.backend.limit_accounts[ACCOUNT]])
    assert rows == ()


async def test_a_press_is_kept_in_the_accounts_table_and_read_at_the_next_reading(
    composed: Composed,
) -> None:
    before = composed.config.read_text()

    await composed.press("on")

    assert composed.config.read_text() == f'{before}\n[limit_accounts]\nstand-in = "on"\n'
    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "on"
    assert (await composed.readings())[ACCOUNT].windows[0].used_percent == 12.0

    await composed.press("off")

    assert composed.config.read_text() == f'{before}\n[limit_accounts]\nstand-in = "off"\n'
    assert (await composed.readings())[ACCOUNT].note is LimitsNote.OFF
    assert len(composed.account.keys) == composed.account.built == 1


async def test_a_value_outside_the_cycle_reads_as_the_default_and_is_never_written(
    composed: Composed,
) -> None:
    body = composed.config.read_text() + '\n[limit_accounts]\nstand-in = "later"\n'
    composed.config.write_text(body)

    assert await composed.backend.limit_accounts[ACCOUNT].port.read() == "off"
    assert (await composed.readings())[ACCOUNT].note is LimitsNote.OFF

    await composed.press("sideways")

    assert composed.config.read_text() == body


async def test_an_account_is_handed_the_store_of_every_agent_that_has_one(
    composed: Composed,
) -> None:
    await composed.press("on")
    await composed.readings()

    assert [source.label for source in composed.account.sources] == ["OpenCode's key"]
    assert composed.account.keys == [KEY]


async def test_a_reader_that_raises_costs_its_own_row_and_no_other(
    composed: Composed, caplog: pytest.LogCaptureFixture
) -> None:
    others = {k: v for k, v in (await composed.readings()).items() if k != ACCOUNT}
    await composed.press("on")
    composed.account.fault = RuntimeError(KEY)

    with caplog.at_level(logging.DEBUG):
        readings = await composed.readings()

    assert readings.pop(ACCOUNT) == AccountLimits(ACCOUNT, absence=LimitsAbsence.UNREADABLE)
    assert {k: (v.windows, v.absence) for k, v in readings.items()} == {
        k: (v.windows, v.absence) for k, v in others.items()
    }
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records if "stand-in" in record.msg)


async def test_a_file_that_cannot_be_read_is_told_and_asks_nobody(composed: Composed) -> None:
    await composed.press("on")
    composed.config.write_text("not toml = = =")

    entry = (await composed.readings())[ACCOUNT]

    assert (entry.absence, entry.note) == (LimitsAbsence.UNREADABLE, None)
    assert composed.account.keys == []


async def test_a_stop_and_a_lift_never_see_a_provider_account(composed: Composed) -> None:
    """`Backend.limits` is the agents' own plans (DEC-118)."""
    await composed.press("on")

    assert str(ACCOUNT) not in {str(entry.profile_id) for entry in await composed.backend.limits()}
