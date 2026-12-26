"""The accounts whose limits are shown, composed: each with its switch, its keys and its reader.

An agent's own plan comes first, under its profile id, then each account of `adapters/accounts/`
(DEC-200). An account's package knows neither where its switch is kept nor which agent stores its
key, so both are handed to it here: the switch is a key of `[limit_accounts]` under the account's
id, and its key sources are the login stores the agents declare, in registry order.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from remote_agents.adapters.accounts import registry
from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.application.limit_accounts import LimitAccountSetting, agent_account
from remote_agents.composition.limits_source import (
    ConfigChoiceSetting,
    limits_switch_from_config,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence, LimitsNote
from remote_agents.ports.limit_account import AccountDescriptor, AccountId, AccountLimits
from remote_agents.ports.provider_descriptor import LimitsSourceSpec, ProviderDescriptor

_LOG = logging.getLogger(__name__)

_TABLE = "limit_accounts"


def limit_accounts(
    path: Path, agents: Iterable[ProviderDescriptor]
) -> dict[AccountId, LimitAccountSetting]:
    """Every account a row may stand for, in the order of the rows, each with its live switch.

    `path` is the file the config was loaded from, which is the one the readers' switches are
    read from: a press that wrote another would flip a switch no reader consults.
    """

    def port(spec: LimitsSourceSpec, table: str) -> ConfigChoiceSetting:
        return ConfigChoiceSetting(path, spec.config_key, spec.cycle, spec.default, table=table)

    settings = [
        LimitAccountSetting(
            AccountId(str(agent.profile_id)),
            agent.name,
            agent.limits_layout,
            agent.limits_source,
            None if agent.limits_source is None else port(agent.limits_source, "limits"),
        )
        for agent in agents
        if agent.limits_layout is not None
    ]
    settings += [
        LimitAccountSetting(
            account.id, account.name, account.layout, account.switch, port(account.switch, _TABLE)
        )
        for account in registry.account_descriptors()
    ]
    return {setting.account: setting for setting in settings}


def account_limits_reader(
    path: Path,
    agents: Iterable[ProviderDescriptor],
    read_agents: Callable[[], Awaitable[tuple[AgentLimits, ...]]],
    keys: EnteredKeyFile,
) -> Callable[[], Awaitable[tuple[AccountLimits, ...]]]:
    """Every account's reading: the agents' plans as `read_agents` answers them, then each
    provider account's, all asked at once."""
    stores = tuple(agent.key_store for agent in agents if agent.key_store is not None)
    switch_for = limits_switch_from_config(path, _TABLE)
    asks = tuple(
        _reading(
            account,
            switch_for(account.switch),
            account.reader((*stores, keys.source(account.id))).limits,
        )
        for account in registry.account_descriptors()
    )

    async def read() -> tuple[AccountLimits, ...]:
        plans, *readings = await asyncio.gather(
            read_agents(), *(asyncio.to_thread(ask) for ask in asks)
        )
        return (*map(agent_account, plans), *readings)

    return read


def rollover_limits(
    agents: Iterable[ProviderDescriptor],
    read_accounts: Callable[[], Awaitable[tuple[AccountLimits, ...]]],
) -> Callable[[], Awaitable[tuple[AgentLimits, ...]]]:
    """Every account's windows, by the agents that may spend it: what a rollover waits on.

    An agent's plan is under its own profile, and a provider account under each agent whose store
    holds its key. Which model a session runs is not asked, so a spent account holds a rollover
    of any session of that agent, as it did while it was a value of that agent's switch. For the
    rollover's hold alone: stops and lifts read the agents' plans (DEC-118).
    """
    agents = tuple(agents)
    entries = {account.id: account.entry_names for account in registry.account_descriptors()}

    def spent_by(account: AccountId) -> list[ProfileId]:
        if account not in entries:
            return [agent.profile_id for agent in agents if str(agent.profile_id) == str(account)]
        return [
            agent.profile_id
            for agent in agents
            if agent.key_store is not None and agent.key_store.read(entries[account]) is not None
        ]

    def by_agent(readings: tuple[AccountLimits, ...]) -> tuple[AgentLimits, ...]:
        return tuple(
            AgentLimits(
                profile,
                reading.windows,
                observed_at=reading.observed_at,
                absence=reading.absence,
                stale_source=reading.stale_source,
                live=reading.live,
            )
            for reading in readings
            if reading.windows
            for profile in spent_by(reading.account)
        )

    async def read() -> tuple[AgentLimits, ...]:
        return await asyncio.to_thread(by_agent, await read_accounts())

    return read


def _reading(
    account: AccountDescriptor, switch: Callable[[], str], limits: Callable[[], AccountLimits]
) -> Callable[[], AccountLimits]:
    """One account's read behind its switch. Never raises, so no other row pays for this one."""

    def ask() -> AccountLimits:
        try:
            if switch() == account.switch.default:
                return AccountLimits(
                    account.id, absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
                )
            return limits()
        except Exception as error:  # noqa: BLE001 -- a reader that breaks its contract
            # The type alone: a fault's text and its frames could hold the key.
            _LOG.warning("the %s limits could not be read: %s", account.id, type(error).__name__)
            return AccountLimits(account.id, absence=LimitsAbsence.UNREADABLE)

    return ask
