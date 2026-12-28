"""An account that takes a key, for a surface to draw: its switch and its keys, in memory."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.application.backend import Backend
from remote_agents.application.limit_accounts import KeysHeld, LimitAccountSetting
from remote_agents.ports.limit_account import AccountId, KeyFileFault

#: The places of the composed application, in its order.
PLACES = ("OpenCode's key", "Pi's key", "own key")


@dataclass
class FakeSwitch:
    value: str = "off"
    refuse: bool = False
    writes: list[str] = field(default_factory=list)

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        if not self.refuse:
            self.value = value


@dataclass
class FakeKeys:
    """`EnteredKeys` that keeps what it was given where a test can see it. `raises` is what the
    next `set` or `clear` meets."""

    kept: dict[str, str] = field(default_factory=dict)
    raises: Exception | None = None
    sets: int = 0

    async def held(self, account: AccountId) -> bool:
        return str(account) in self.kept

    async def set(self, account: AccountId, key: str) -> None:
        self.sets += 1
        if self.raises is not None:
            raise self.raises
        self.kept[str(account)] = key

    async def clear(self, account: AccountId) -> None:
        if self.raises is not None:
            raise self.raises
        self.kept.pop(str(account), None)


@dataclass
class KeyedAccount:
    """One registered account over a fake switch and fake keys. `agents` are the places, other
    than the owner's own, that hold a key."""

    id: str = "ollama-cloud"
    switch: FakeSwitch = field(default_factory=FakeSwitch)
    keys: FakeKeys = field(default_factory=FakeKeys)
    agents: tuple[str, ...] = ()
    fault: KeyFileFault | None = None

    @property
    def account(self) -> AccountId:
        return AccountId(self.id)

    async def held(self) -> KeysHeld:
        own = (PLACES[-1],) if self.id in self.keys.kept else ()
        return KeysHeld((*self.agents, *own), self.fault)

    @property
    def setting(self) -> LimitAccountSetting:
        found = next(d for d in account_descriptors() if d.id == self.account)
        return LimitAccountSetting(
            found.id,
            found.name,
            found.layout,
            found.switch,
            self.switch,
            keys=self.keys,
            key_labels=PLACES,
            keys_held=self.held,
        )

    def on(self, backend: Backend) -> Backend:
        """`backend` with this account after the ones it has."""
        return replace(
            backend, limit_accounts={**backend.limit_accounts, self.account: self.setting}
        )
