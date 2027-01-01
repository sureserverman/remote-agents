"""Read whether a live `cursor-agent` pane's process is Grok Build (measured 2026-12-07).

Grok Build keeps the alias name as argv[0], so its command line says nothing. Its executable is
readable (`running_program`, on Linux and on macOS), and `--version` prints `grok <semver> (…)`.

Anything else -- a gone process, an unreadable executable, a version line of another shape,
a probe that does not answer in time -- is None: unverified, and the pane gets no keys
(DEC-177). The probe is diagnosis (DEC-002), run with an empty environment so nothing of the
service's reaches it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from remote_agents.adapters.agents.running_program import PROC, running_program
from remote_agents.domain.cli_generation import CliGeneration

#: The program a `cursor-agent` pane is verified to run, as stored and as shown.
GROK = CliGeneration("grok")

#: The first line its `--version` prints: `grok 2.0.15 (f5c6f2a85b5a, …)`.
GROK_VERSION_LINE = r"grok \d+\.\d+\.\d+(?: \(|$)"
_GROK_VERSION = re.compile(GROK_VERSION_LINE)
_PROBE_SECONDS = 5.0


def read_process_generation(
    pid: int, *, proc: Path = PROC, timeout: float = _PROBE_SECONDS
) -> CliGeneration | None:
    """The program the process `pid` runs, or None when it cannot be verified."""
    program = running_program(pid, proc=proc)
    if program is None:
        return None
    try:
        result = subprocess.run(  # noqa: S603 -- the pane's own executable, fixed argv
            (program, "--version"),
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
