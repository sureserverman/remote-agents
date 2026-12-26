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


@dataclass(frozen=True, slots=True)
class AccountState:
    """What one account that takes a key stands at: its switch, and where a key is held."""

    value: str
    held: KeysHeld
    own: bool
    """Whether the owner entered a key for it."""


async def account_state(setting: LimitAccountSetting, value: str | None = None) -> AccountState:
    """Read afresh, but for a `value` of the switch just read. Raises what reading it raises."""
    if value is None:
        value = await setting.port.read()
    return AccountState(value, await setting.keys_held(), await setting.keys.held(setting.account))


def is_on(setting: LimitAccountSetting, state: AccountState) -> bool:
    return state.value != setting.spec.default


def state_word(setting: LimitAccountSetting, state: AccountState) -> str:
    """The short value of the account's row: `off`, or `on` and whose key is read."""
    word = setting.spec.short.get(state.value, state.value)
    return f"{word} · {state.held.used or 'no key'}" if is_on(setting, state) else word


def key_places(setting: LimitAccountSetting, state: AccountState) -> tuple[tuple[str, str], ...]:
    """Each place the account's key may be kept, and what is to be said of it."""
    used = "read now" if is_on(setting, state) else "read when this is on"
    said = []
    for label in setting.key_labels:
        if label == state.held.used:
            word = used
        elif label in state.held.places:
            word = "held, not read: a place above comes first"
        else:
            word = "no key"
        said.append((label, word))
    if state.held.fault is not None:
        # The owner's own file is the last place, and the only one that is refused.
        said[-1] = (said[-1][0], f"not read: the key file {state.held.fault.value}")
    return tuple(said)


#: What Settings says of a key, on whichever surface says it.
KEY_PLACES_TITLE = "WHERE ITS KEY IS LOOKED FOR"
ENTER_KEY = "Enter a key of your own"
REPLACE_KEY = "Replace your own key"
REMOVE_KEY = "Remove your own key"
KEY_IN_CONSOLE = "A key of your own is entered in the console: Settings, Usage limits, {row}."
OPENS_ACCOUNT = "Enter opens it: turn it on or off, or enter a key of your own."


def key_in_use(held: KeysHeld) -> str:
    """The same as `key_line`, for the page a switch is on."""
    said = f"Key: {held.used or 'none found'}"
    return said if held.fault is None else f"{said}; the key file {held.fault.value}"


def ask_for_key(setting: LimitAccountSetting, state: AccountState) -> str:
    """What stands over the field the owner's key is typed into."""
    ask = f"Type or paste your {setting.spec.row} key, then press enter. Escape stores nothing."
    first = state.held.places[0] if state.held.places else None
    if first is None or first == setting.key_labels[-1]:
        return ask
    return f"{ask} {first} comes first, so yours is read only when that one is gone."


def key_kept(setting: LimitAccountSetting, state: AccountState) -> str:
    """What is said once the owner's key is stored."""
    if state.held.used != setting.key_labels[-1]:
        return f"Your own key is stored. {state.held.used} comes first, so it is not read now."
    return "Your own key is stored." + ("" if is_on(setting, state) else " This account is off.")


_CARRIED = tuple(field.name for field in fields(AgentLimits) if field.name != "profile_id")


def agent_account(reading: AgentLimits) -> AccountLimits:
    """An agent's reading as its account's, with everything it says carried over."""
    return AccountLimits(
        AccountId(str(reading.profile_id)),
        **{name: getattr(reading, name) for name in _CARRIED},
    )
