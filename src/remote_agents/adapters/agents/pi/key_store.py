"""The keys Pi keeps in its own login store, read in place for one request (DEC-200).

`auth.json` in Pi's agent folder files one entry per provider; one of type `api_key` holds that
provider's key. Pi 1.11.0 runs a key that starts with `!` as a command, and puts an environment
variable in place of a `$NAME` anywhere in it. Neither is a key as it stands, so neither is one
here: nothing is run, resolved or sent.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from remote_agents.adapters.agents.hook_settings import HookInstallError
from remote_agents.adapters.agents.login_store import stored_key
from remote_agents.adapters.agents.pi.hooks import _ROOT_VARIABLE, _agent_folder

_STORE_FILE = "auth.json"


class PiKeyStore:
    """`ports.limit_account.KeySource` over Pi's login store."""

    label = "Pi's key"

    def __init__(self, home: Path, *, environment: Mapping[str, str] | None = None) -> None:
        self._home = home
        self._environment = os.environ if environment is None else environment

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        named = self._environment.get(_ROOT_VARIABLE)
        try:
            folder = _agent_folder(named or "~/.pi/agent", self._home)
        except HookInstallError:
            # A relative folder is another one for each session, so it names no one store.
            return None
        return stored_key(folder / _STORE_FILE, entry_names, _key)


def _key(entry: dict) -> object:
    key = entry.get("key") if entry.get("type") == "api_key" else None
    return None if isinstance(key, str) and "$" in key else key
