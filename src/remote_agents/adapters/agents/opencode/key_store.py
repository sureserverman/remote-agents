"""The keys OpenCode keeps in its own login store, read in place for one request (DEC-170).

`~/.local/share/opencode/auth.json` files one entry per provider, and an entry with a `key` is
that provider's API key. `agents/login_store.py` reads it, and says what it never does with it.
"""

from __future__ import annotations

from pathlib import Path

from remote_agents.adapters.agents.login_store import stored_key

_STORE_RELATIVE = Path(".local") / "share" / "opencode" / "auth.json"


class OpenCodeKeyStore:
    """`ports.limit_account.KeySource` over OpenCode's login store."""

    label = "OpenCode's key"

    def __init__(self, home: Path) -> None:
        self._path = home / _STORE_RELATIVE

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        return stored_key(self._path, entry_names, lambda entry: entry.get("key"))
