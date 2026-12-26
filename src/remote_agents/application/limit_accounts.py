"""The accounts whose limits are shown, as `Backend` carries them to both surfaces (DEC-200).

An agent's own plan becomes an account here, under its profile id. The composition root pairs
each account with its switch and hands the pairs down; a surface draws them and names none.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, fields

from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.limit_account import (
    AccountId,
    AccountLimits,
    EnteredKeys,
    KeyFileFault,
    RowLayout,
)
from remote_agents.ports.limits_source import LimitsSourcePort
from remote_agents.ports.provider_descriptor import LimitsSourceSpec


@dataclass(frozen=True, slots=True)
class KeysHeld:
    """Where an account's key is kept now, by the places' names alone."""

    places: tuple[str, ...] = ()
    """The label of each place that holds one, in the order they are looked in."""

    fault: KeyFileFault | None = None
    """Why the file of the owner's own keys was not read, where it was not."""

    @property
    def used(self) -> str | None:
        """The place whose key a reading uses, or None with no key."""
        return self.places[0] if self.places else None


def key_line(held: KeysHeld) -> str:
    """Where an account's key comes from, for `doctor`."""
    said = f"uses {held.used}" if held.used else "no key found"
    return said if held.fault is None else f"{said}; the key file {held.fault.value}"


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

    keys: EnteredKeys | None = None
    """Where the owner's own key for it is entered, or None for an agent's plan, which takes no
    key. It cannot be read back here."""
    key_labels: tuple[str, ...] = ()
    """Every place its key may be kept, in the order they are looked in."""
    keys_held: Callable[[], Awaitable[KeysHeld]] | None = None
    """Which of those hold one now. Never raises."""

    def __post_init__(self) -> None:
        if (self.spec is None) != (self.port is None):
            raise ValueError("an account has a switch and its stored value, or neither")
        if len({self.keys is None, not self.key_labels, self.keys_held is None}) != 1:
            raise ValueError("an account says all there is to say of its key, or takes none")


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
