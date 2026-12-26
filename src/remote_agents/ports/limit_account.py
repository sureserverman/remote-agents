"""An account whose limits a row shows: an agent's own plan, or a provider's account (DEC-200).

The owner spends some accounts from more than one agent, so a limits row stands for an account
and not for an agent profile. An agent's plan is an account whose id is its profile id. A
provider's account is declared by its own package under `adapters/accounts/`, which knows
neither the agents nor where its key is kept: the composition root hands it `KeySource`s.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import KW_ONLY, dataclass, field
from datetime import datetime
from enum import Enum
from string import ascii_lowercase, digits
from typing import TYPE_CHECKING, Protocol

from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote, ResetInventory, UsageWindow

if TYPE_CHECKING:
    from remote_agents.ports.provider_descriptor import LimitsSourceSpec


@dataclass(frozen=True, slots=True)
class AccountId:
    """An account's stable name, spelled like a profile id: an agent's plan uses its own."""

    value: str

    def __post_init__(self) -> None:
        first = ascii_lowercase + digits
        if (
            not 1 <= len(self.value) <= 64
            or self.value[0] not in first
            or not set(self.value) <= set(first + "-")
        ):
            raise ValueError("an account id is 1 to 64 lower-case letters, digits and hyphens")

    def __str__(self) -> str:
        return self.value


class RowLayout(Enum):
    """How an account's row is laid out, declared and never derived from what was read."""

    WINDOWS = "windows"
    """The fixed `5h` / `week` columns every such row shares (DEC-100)."""

    CELLS = "cells"
    """Named cells under a small header of the row's own."""


class KeySource(Protocol):
    """One place an account's key may be kept.

    Read at each reading. What it answers is never cached, logged or put in an exception.
    """

    label: str
    """The place in the owner's words, as "OpenCode's key"."""

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        """The key of the first named entry this place holds, or None.

        Raises `KeyFileRefused`, and nothing else, for a file of ours that is not private.
        """
        ...


class KeyFileFault(Enum):
    """Why the file of the owner's own keys is not read. The value is what is said of the file."""

    LINK = "is a link"
    NOT_OWNED = "belongs to another user"
    SHARED = "is open to other users"
    UNREADABLE = "cannot be read"


class KeyFileRefused(Exception):
    """A `KeySource` whose file is there and is not one to take a key from. It names no key."""

    def __init__(self, fault: KeyFileFault) -> None:
        super().__init__(f"the key file {fault.value}")
        self.fault = fault


class KeyNotAccepted(Exception):
    """What was entered is no key. The text says why, and holds nothing of what was entered."""


class KeyNotStored(Exception):
    """The file of the owner's own keys was left as it was. The text says why, and names no key."""


class EnteredKeys(Protocol):
    """The keys the owner entered, as a frontend is given them: it cannot read one back."""

    async def held(self, account: AccountId) -> bool:
        """Whether a key is held that a reader could use now. Never raises."""
        ...

    async def set(self, account: AccountId, key: str) -> None:
        """Keep `key` for `account`, or raise `KeyNotAccepted` or `KeyNotStored`."""
        ...

    async def clear(self, account: AccountId) -> None:
        """Drop the account's key where one is held, or raise `KeyNotStored`."""
        ...


def _require_label(label: str) -> None:
    if not label or label != label.strip():
        raise ValueError("a figure needs a trimmed, non-empty label")


@dataclass(frozen=True, slots=True)
class Count:
    """A number of things used out of a stated limit, as free requests today."""

    label: str
    used: int
    limit: int
    resets_at: datetime | None
    title: str | None = None
    """What a sentence calls them, as "free requests used today", or None for `label`."""

    def __post_init__(self) -> None:
        _require_label(self.label)
        if self.limit < 1 or not 0 <= self.used <= self.limit:
            raise ValueError("a count falls between 0 and a positive limit")


@dataclass(frozen=True, slots=True)
class Money:
    """Dollars spent, and the total they come out of where the provider states one."""

    label: str
    spent: float
    total: float | None

    def __post_init__(self) -> None:
        _require_label(self.label)
        for amount in (self.spent, self.total):
            if amount is not None and not (math.isfinite(amount) and amount >= 0):
                raise ValueError("an amount is zero or more")


@dataclass(frozen=True, slots=True)
class AccountLimits:
    """One account's reading. Every field past `figures` means what `AgentLimits` says of it."""

    account: AccountId
    windows: tuple[UsageWindow, ...] = ()

    _: KW_ONLY

    figures: tuple[Count | Money, ...] = ()
    """What the account meters that is no percentage of a window."""

    observed_at: datetime | None = None
    absence: LimitsAbsence | None = None
    login: str | None = None
    stale_source: str | None = None
    inventory: ResetInventory | None = None
    reports_reset_inventory: bool = False
    note: LimitsNote | None = None
    setting: str | None = None
    live: bool = False
    qualified: bool = True

    key_label: str | None = None
    """The `KeySource.label` of the place whose key was used, or None when none was."""

    key_mark: str | None = field(default=None, repr=False, compare=False)
    """Tells one key from another within this process, or None when none was used. No key can be
    worked out from it."""

    key_fault: KeyFileFault | None = None
    """Why the file of the owner's own keys was not read, when no other place held a key."""


class AccountReader(Protocol):
    """Reads one provider account."""

    def limits(self) -> AccountLimits:
        """What the account answers now. Never raises: a failed read is an absence."""
        ...


@dataclass(frozen=True, slots=True)
class AccountDescriptor:
    """What one provider account's package declares."""

    id: AccountId
    name: str
    layout: RowLayout
    switch: LimitsSourceSpec
    entry_names: tuple[str, ...]
    """The names its key is stored under, in any store it is handed."""

    reader: Callable[[Sequence[KeySource]], AccountReader]
