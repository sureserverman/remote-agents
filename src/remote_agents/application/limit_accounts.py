"""The accounts whose limits are shown, as `Backend` carries them to both surfaces (DEC-200).

An agent's own plan becomes an account here, under its profile id. The composition root pairs
each account with its switch and hands the pairs down; a surface draws them and names none.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields

from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import AccountId, AccountLimits, RowLayout
from remote_agents.ports.limits_source import LimitsSourcePort
from remote_agents.ports.provider_descriptor import LimitsSourceSpec


@dataclass(frozen=True, slots=True)
class LimitAccountSetting:
    """One account: how its row is named and laid out, and its switch where it has one."""

    account: AccountId
    name: str
    layout: RowLayout
    spec: LimitsSourceSpec | None = None
    """What the switch's owner declared, or None for an agent whose limits are always read."""
    port: LimitsSourcePort | None = None
    """The stored value behind `spec`, present exactly when it is."""

    def __post_init__(self) -> None:
        if (self.spec is None) != (self.port is None):
            raise ValueError("an account has a switch and its stored value, or neither")


def switched_accounts(
    accounts: Mapping[AccountId, LimitAccountSetting],
) -> tuple[LimitAccountSetting, ...]:
    """The accounts with a switch, in their order: the ones Settings has a row for."""
    return tuple(setting for setting in accounts.values() if setting.spec is not None)


_CARRIED = tuple(field.name for field in fields(AgentLimits) if field.name != "profile_id")


def agent_account(reading: AgentLimits) -> AccountLimits:
    """An agent's reading as its account's, with everything it says carried over."""
    return AccountLimits(
        AccountId(str(reading.profile_id)),
        **{name: getattr(reading, name) for name in _CARRIED},
    )
