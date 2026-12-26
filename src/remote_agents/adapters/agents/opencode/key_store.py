"""The keys OpenCode keeps in its own login store, read in place for one request (DEC-170).

`~/.local/share/opencode/auth.json` files one entry per provider, and an entry with a `key` is
that provider's API key. The store is opened for reading and nothing else, never through a link:
one that is a link is not the file OpenCode wrote. Nothing read here is kept, logged or raised.
Which provider's key is asked for is the caller's to say.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from remote_agents.ports.agent_usage_support import _loads

_STORE_RELATIVE = Path(".local") / "share" / "opencode" / "auth.json"

#: The most of the store this reader will hold.
_MAX_STORE_BYTES = 64 * 1024


class OpenCodeKeyStore:
    """`ports.limit_account.KeySource` over OpenCode's login store."""

    label = "OpenCode's key"

    def __init__(self, home: Path) -> None:
        self._path = home / _STORE_RELATIVE

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        document = _loads(_text(self._path))
        if not isinstance(document, dict):
            return None
        for name in entry_names:
            entry = document.get(name)
            key = entry.get("key") if isinstance(entry, dict) else None
            if isinstance(key, str) and _is_plain_key(key):
                return key
        return None


def _text(path: Path) -> str | None:
    """The store whole, or None for one that is absent, a link, no regular file or too large.

    `O_NOFOLLOW` refuses a link, and `O_NONBLOCK` keeps a FIFO at its path from holding the read.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except (OSError, ValueError):
        return None
    try:
        # Typed on the raw descriptor, which this block alone closes: `fdopen` raises on a
        # directory and keeps the descriptor, and `fstat` can fail before anything owns it.
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        with os.fdopen(descriptor, "r", encoding="utf-8", closefd=False) as handle:
            text = handle.read(_MAX_STORE_BYTES + 1)
    except (OSError, ValueError):
        return None
    finally:
        os.close(descriptor)
    return text if len(text) <= _MAX_STORE_BYTES else None


def _is_plain_key(value: str) -> bool:
    """Whether a value is a key that can be sent as it stands: visible ASCII with no space.

    One that starts with `!` or `$` is a command or a variable's name, in stores that allow
    them, and is never run or resolved. A control character must not reach `http.client`, whose
    refusal quotes the value it refused.
    """
    return (
        bool(value)
        and value[0] not in "!$"
        and value.isascii()
        and value.isprintable()
        and " " not in value
    )
