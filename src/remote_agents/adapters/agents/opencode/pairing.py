"""Reading and changing OpenCode's shared service, and minting one pairing link.

Measured 2026-12-14 (`docs/acceptance-2026-12-14-opencode-events.md`):

- `opencode service status` prints the service URL when it is running and `stopped` when it is
  not; the service listens on the fixed port 49374 whatever `HOME` a command runs under.
- `opencode service set disabled true` is stored in `$XDG_CONFIG_HOME/opencode/service.json`,
  beside an optional `remote.route` that records a set-up remote tunnel.
- `opencode pair` prints a one-time `http://127.0.0.1:49374/auth/connect/<token>` link that
  "works once and expires in 5 minutes"; `opencode pair --remote` refuses without `--yes` and
  says it exposes the server to the internet.

Nothing here stores a link, prints one, or logs one. The runner is injectable, so a test answers
without a service and without a network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from remote_agents.ports.host_pairing import PairingLink, PairingReading, PairingState

_LOG = logging.getLogger(__name__)

#: The bound on every call. `pair` reaches the loopback service only, but a wedged one must cost
#: one bounded call rather than a stuck surface.
CALL_TIMEOUT_SECONDS = 10.0

#: The connect URL and nothing else. The review's finding was a first-URL parse: any other URL
#: a newer CLI printed above the link would have been taken for it. The route is the contract.
_LINK = re.compile(r"https?://[^\s]*/auth/connect/[^\s]+")

#: Any URL at all: `service status` answers with the service's own address when it is up, and
#: that address is not a connect route. Kept apart from `_LINK` so tightening one cannot make
#: a running service read as stopped.
_ANY_URL = re.compile(r"https?://[^\s]+")


#: One command's (exit status, stdout+stderr), so a test can answer without a process.
Run = Callable[[tuple[str, ...]], Awaitable[tuple[int, str]]]


@dataclass
class OpenCodePairing:
    executable: Path
    settings_path: Path
    timeout: float = CALL_TIMEOUT_SECONDS
    run: Run | None = field(default=None)

    async def _run(self, *arguments: str) -> tuple[int, str]:
        argv = (str(self.executable), *arguments)
        if self.run is not None:
            return await self.run(argv)
        return await asyncio.to_thread(_run_sync, argv, self.timeout)

    def _settings(self) -> dict:
        try:
            document = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return document if isinstance(document, dict) else {}

    async def reading(self) -> PairingReading:
        settings = self._settings()
        remote_route = isinstance(settings.get("remote"), dict)
        if settings.get("disabled") is True:
            # Declared off by the operator, and that outranks a stale status: a service that
            # answered from an older start is not the answer to "is this host serving".
            return PairingReading(PairingState.DISABLED, remote_route)
        status, output = await self._run("service", "status")
        if status != 0:
            return PairingReading(PairingState.UNREACHABLE, remote_route)
        if _ANY_URL.search(output) is not None:
            return PairingReading(PairingState.SERVING, remote_route)
        if "stopped" in output.lower():
            return PairingReading(PairingState.STOPPED, remote_route)
        return PairingReading(PairingState.UNREACHABLE, remote_route)

    async def enable(self) -> bool:
        status, _ = await self._run("service", "start")
        return status == 0

    async def disable(self) -> bool:
        status, _ = await self._run("service", "stop")
        return status == 0

    async def pair(self, *, remote: bool) -> PairingLink | None:
        arguments = ("pair", "--remote", "--yes") if remote else ("pair",)
        status, output = await self._run(*arguments)
        if status != 0:
            return None
        found = _LINK.search(output)
        return None if found is None else PairingLink(found.group(0))


def _run_sync(argv: tuple[str, ...], timeout: float) -> tuple[int, str]:
    """One bounded command, its output captured. Never raises into a surface."""
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")
