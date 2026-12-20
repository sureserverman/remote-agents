"""Read which CLI generation a live pane's process runs (measured 2026-12-07).

Two signals, each the only one its program offers:

- **Legacy Cursor** runs as a non-dumpable node process. Its `environ` and `exe` are
  root-owned, so neither can be read. Its launcher passes the versioned `index.js` on the
  command line, and `cmdline` stays readable: `…/cursor-agent/versions/<build>/index.js`.
- **Grok Build** keeps the alias name as argv[0], so its command line says nothing. Its
  executable is readable, and `--version` prints `grok <semver> (…)`. `/proc/<pid>/exe` runs
  the inode the pane runs, even after an update has deleted the file on disk.

Anything else -- a gone process, an unreadable executable, a version line of another shape,
a probe that does not answer in time -- is None: unverified. The probe is diagnosis
(DEC-002), run with an empty environment so nothing of the service's reaches it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from remote_agents.domain.cli_generation import CliGeneration

#: The two programs the `cursor-agent` alias may run, as stored and as shown (BL-154).
CURSOR = CliGeneration("cursor")
GROK = CliGeneration("grok")

_LEGACY_ENTRY = re.compile(r"/cursor-agent/versions/\d{4}\.\d{2}\.\d{2}-[0-9a-f]+/index\.js\Z")
#: The first line each program's `--version` prints: Grok `grok 2.0.15 (f5c6f2a85b5a, …)`,
#: legacy Cursor its build, `2026.12.04-3564be9` (both measured; `tests/unit/test_entry_routing`).
GROK_VERSION_LINE = r"grok \d+\.\d+\.\d+(?: \(|$)"
CURSOR_VERSION_LINE = r"\d{4}\.\d{2}\.\d{2}-[0-9a-f]+\Z"
_GROK_VERSION = re.compile(GROK_VERSION_LINE)
_PROBE_SECONDS = 5.0


def read_process_generation(
    pid: int, *, proc: Path = Path("/proc"), timeout: float = _PROBE_SECONDS
) -> CliGeneration | None:
    """The generation the process `pid` runs, or None when it cannot be verified."""
    if pid <= 0:
        return None
    process = proc / str(pid)
    try:
        arguments = (process / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return None
    if any(_LEGACY_ENTRY.search(_text(argument)) for argument in arguments[1:]):
        return CURSOR
    try:
        result = subprocess.run(  # noqa: S603 -- the pane's own executable, fixed argv
            (str(process / "exe"), "--version"),
            stdout=subprocess.PIPE,
            # Only stdout is read; stderr is not kept, and `/` is no folder anyone works in.
            stderr=subprocess.DEVNULL,
            cwd="/",
            timeout=timeout,
            env={},
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    if result.returncode == 0 and lines and _GROK_VERSION.match(lines[0].strip()):
        return GROK
    return None


def _text(argument: bytes) -> str:
    return argument.decode("utf-8", "replace")
