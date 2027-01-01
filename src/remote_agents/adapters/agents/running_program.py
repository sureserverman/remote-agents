"""The file behind a running process, to ask it what it is.

On Linux `/proc/<pid>/exe` runs the very file the process runs, even one that an update has
deleted since. macOS has no `/proc`. There `ps` prints the name a process was started under,
which for a Grok pane is `cursor-agent`, so it proves nothing. `lsof` lists the file itself with
its device and inode (measured 2027-01-01, `docs/acceptance-grok-remote-control-macos.md`). The
name can lead to another file by now, so the one on disk must be the one that is listed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PROC = Path("/proc")
LSOF = "/usr/sbin/lsof"
_LSOF_SECONDS = 5.0


def running_program(pid: int, *, proc: Path = PROC) -> str | None:
    """A path that runs what `pid` runs, or None when that cannot be told."""
    if pid <= 0:
        return None
    if proc.is_dir():
        return str(proc / str(pid) / "exe")
    try:
        listed = subprocess.run(  # noqa: S603 -- the system's own tool, fixed argv
            (LSOF, "-nP", "-w", "-a", "-p", str(pid), "-d", "txt", "-FftDin"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            cwd="/",
            env={},
            timeout=_LSOF_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _first_file(os.fsdecode(listed.stdout))


def _first_file(listing: str) -> str | None:
    """The first file of the listing, which is the program; the loader and libraries follow."""
    fields: dict[str, str] = {}
    for line in listing.split("\n"):
        if line[:1] == "f" and "f" in fields:
            break
        fields[line[:1]] = line[1:]
    try:
        path, wanted = fields["n"], (int(fields["D"], 16), int(fields["i"]))
        about = os.stat(path)
    except (KeyError, ValueError, OSError):
        return None
    return path if os.path.isabs(path) and (about.st_dev, about.st_ino) == wanted else None
