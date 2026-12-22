"""Which test run a tmux server belongs to, and whether that run is gone.

A test's server is named after the pytest session that owns it, so a later session, or
`scripts/dev/reap_drill_leftovers.py`, can tell a server a killed run left from one in use.
A server a test starts through the product, which names it itself, carries the same owner in
the environment variable every process of the run inherits.

Standard library only: the script runs without this project's environment.
"""

from __future__ import annotations

import calendar
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

PREFIX = "remote-agents-test-"

#: Set by the one session that owns the test servers, and inherited by everything it starts.
OWNER_VARIABLE = "REMOTE_AGENTS_TEST_SOCKET_OWNER"

_OWNER = re.compile(r"(\d+)-(\d+)-([0-9a-f]+)(?=-|$)")


@dataclass(frozen=True)
class Owner:
    pid: int
    started: int
    namespace: int
    """A pid means nothing outside its namespace: a sandboxed run's looks dead from the host."""

    def __str__(self) -> str:
        return f"{self.pid}-{self.started}-{self.namespace:x}"


def this_process() -> Owner:
    started = started_at(os.getpid())
    assert started is not None
    return Owner(os.getpid(), started, namespace())


def owned_socket(tag: str = "") -> str:
    """A new socket name, owned by the session this runs in."""
    owner = os.environ.get(OWNER_VARIABLE) or this_process()
    return "-".join(filter(None, (f"{PREFIX}{owner}", tag, uuid.uuid4().hex[:8])))


def owner_of(name: str, marker: str = "") -> Owner | None:
    """The owner a server's name gives, or else its environment's `OWNER_VARIABLE`."""
    named = name.removeprefix(PREFIX) if name.startswith(PREFIX) else ""
    found = _OWNER.match(named) or _OWNER.fullmatch(marker)
    if found is None:
        return None
    return Owner(int(found[1]), int(found[2]), int(found[3], 16))


def is_gone(owner: Owner, started: Callable[[int], int | None] | None = None) -> bool:
    """Whether that very process has ended. False wherever it cannot be told from here."""
    if owner.namespace != namespace():
        return False
    try:
        return (started or started_at)(owner.pid) != owner.started
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def namespace() -> int:
    """This process's pid namespace, or 0 on a system without them."""
    try:
        return Path("/proc/self/ns/pid").stat().st_ino
    except OSError:
        return 0


def started_at(pid: int, proc: Path = Path("/proc")) -> int | None:
    """When a process started, in the system's own unit, or None when there is none.

    Raises where the system would not say, which is no sign that the process is gone.
    """
    if (proc / "self/stat").is_file():
        try:
            fields = (proc / f"{pid}/stat").read_text(errors="replace").rpartition(")")[2]
        except (FileNotFoundError, ProcessLookupError):
            return None
        state, *rest = fields.split()
        return None if state in "ZX" else int(rest[18])
    asked = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    if asked.returncode == 1 and not asked.stdout.strip() and not asked.stderr.strip():
        return None
    asked.check_returncode()
    return int(calendar.timegm(time.strptime(" ".join(asked.stdout.split()))))
