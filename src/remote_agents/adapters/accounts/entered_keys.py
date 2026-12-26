"""The keys the owner entered, one for each provider account, in one private file (DEC-200).

`account-keys.json` maps an account's id to its key. It has two sides. An account's reader is
handed a `KeySource`, which the composition root alone builds. A frontend is handed
`EnteredKeys`, which stores a key, drops one and says whether one is held, and has no way to
read one back.

The file is read only while it is the owner's, no link, and closed to everybody else. One that
is not is refused with its reason, for reading and for writing alike: a write would replace what
could not be read. It is written whole to a new file of mode 0600 and renamed, under a lock the
bot's process and the console's share.

A key is never logged, and no fault raised here holds one.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import json
import os
import stat
from collections.abc import Iterator
from pathlib import Path

from remote_agents.ports.agent_usage_support import _loads
from remote_agents.ports.limit_account import (
    AccountId,
    KeyFileFault,
    KeyFileRefused,
    KeyNotAccepted,
    KeyNotStored,
)
from remote_agents.ports.private_directory import open_private_directory

#: Longer than any key a provider issues, and short of a pasted document.
MAX_KEY_CHARACTERS = 512

_MAX_FILE_BYTES = 64 * 1024

Mark = tuple[int, int, int, int]


class EnteredKeyFile:
    """The file, and what hands out its two sides."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def source(self, account: AccountId) -> _OwnKey:
        """The reading side, for `account` alone."""
        return _OwnKey(self, account)

    def owner_side(self) -> _OwnersKeys:
        """The side a frontend is given."""
        return _OwnersKeys(self)

    def mark(self) -> Mark | None:
        """What tells one state of the file from another without opening it; None with no file."""
        try:
            found = os.lstat(self._path)
        except OSError:
            return None
        return found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns

    def _key(self, account: AccountId) -> str | None:
        key = self._entries().get(str(account))
        return key if isinstance(key, str) and _why_no_key(key) is None else None

    def _change(self, account: AccountId, key: str | None) -> None:
        """Write the file with `key` for `account`, or without the account."""
        if open_private_directory(self._path.parent) is None:
            raise KeyNotStored("the folder of the key file cannot be opened privately")
        try:
            with self._locked():
                entries = self._entries()
                if entries.get(str(account)) == key:
                    return
                if key is None:
                    del entries[str(account)]
                else:
                    entries[str(account)] = key
                if entries:
                    self._replace(json.dumps(entries, indent=2) + "\n")
                else:
                    self._path.unlink()
        except KeyFileRefused as refused:
            raise KeyNotStored(str(refused)) from None
        except OSError as error:
            # Its reason alone: an error's text can quote what was being written.
            reason = os.strerror(error.errno) if error.errno else type(error).__name__
            raise KeyNotStored(f"the key file could not be written: {reason}") from None

    def _entries(self) -> dict[str, object]:
        """What the file holds, nothing where there is none, or `KeyFileRefused`."""
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        try:
            descriptor = os.open(self._path, flags)
        except FileNotFoundError:
            return {}
        except OSError as error:
            raise KeyFileRefused(self._why_not_opened(error)) from None
        try:
            # Asked of the open file, so what is judged is what is then read.
            found = os.fstat(descriptor)
            if not stat.S_ISREG(found.st_mode):
                raise KeyFileRefused(KeyFileFault.UNREADABLE)
            if found.st_uid != os.geteuid():
                raise KeyFileRefused(KeyFileFault.NOT_OWNED)
            if stat.S_IMODE(found.st_mode) & 0o077:
                raise KeyFileRefused(KeyFileFault.SHARED)
            with os.fdopen(descriptor, "rb", closefd=False) as handle:
                body = handle.read(_MAX_FILE_BYTES + 1)
        except OSError:
            raise KeyFileRefused(KeyFileFault.UNREADABLE) from None
        finally:
            os.close(descriptor)
        document = _loads(body) if len(body) <= _MAX_FILE_BYTES else None
        if not isinstance(document, dict):
            raise KeyFileRefused(KeyFileFault.UNREADABLE)
        return document

    def _why_not_opened(self, error: OSError) -> KeyFileFault:
        if error.errno in (errno.ELOOP, errno.EMLINK):
            return KeyFileFault.LINK
        with contextlib.suppress(OSError):
            # Another user's private file cannot be opened, so its owner is asked by name.
            if os.lstat(self._path).st_uid != os.geteuid():
                return KeyFileFault.NOT_OWNED
        return KeyFileFault.UNREADABLE

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """The sibling lock stays: unlinking it would let a waiting writer lock another file."""
        descriptor = os.open(
            self._path.with_name(f".{self._path.name}.lock"),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            0o600,
        )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            # What a writer killed before its rename left holds keys, and under the lock is no
            # one's work in hand.
            for left in self._path.parent.glob(f".{self._path.name}.*.tmp"):
                left.unlink(missing_ok=True)
            yield
        finally:
            os.close(descriptor)

    def _replace(self, text: str) -> None:
        temporary = self._path.with_name(f".{self._path.name}.{os.urandom(6).hex()}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)


class _OwnKey:
    """`ports.limit_account.KeySource` over one account's entry of the file."""

    label = "own key"

    def __init__(self, file: EnteredKeyFile, account: AccountId) -> None:
        self._file = file
        self._account = account

    def read(self, entry_names: tuple[str, ...]) -> str | None:
        """The account's key. The names are those agents' stores use, and this file's is its id."""
        return self._file._key(self._account)


class _OwnersKeys:
    """`ports.limit_account.EnteredKeys` over the file."""

    def __init__(self, file: EnteredKeyFile) -> None:
        self._file = file

    async def held(self, account: AccountId) -> bool:
        try:
            return await asyncio.to_thread(self._file._key, account) is not None
        except KeyFileRefused:
            return False

    async def set(self, account: AccountId, key: str) -> None:
        reason = _why_no_key(key)
        if reason is not None:
            raise KeyNotAccepted(reason)
        await asyncio.to_thread(self._file._change, account, key)

    async def clear(self, account: AccountId) -> None:
        await asyncio.to_thread(self._file._change, account, None)


def _why_no_key(value: str) -> str | None:
    """Why `value` cannot be sent as a key, or None for one that can: visible ASCII, no space.

    A control character must not reach `http.client`, whose refusal quotes the value it refused.
    """
    if not value.strip():
        return "it is empty"
    if len(value) > MAX_KEY_CHARACTERS:
        return f"it is longer than {MAX_KEY_CHARACTERS} characters"
    if value.splitlines() != [value]:
        return "it has a line break in it"
    if " " in value:
        return "it has a space in it"
    if not (value.isascii() and value.isprintable()):
        return "it has a character no key can hold"
    return None
