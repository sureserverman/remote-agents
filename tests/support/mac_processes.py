"""The macOS process table, as the drill Mac answered (27.3.1, 2027-01-01), for a host with `/proc`.

`lsof -d txt` lists a process's program first and the loader after it, each with its device and
inode. A file replaced or deleted after the start keeps its old inode in the list, and its name.
"""

from __future__ import annotations

from pathlib import Path

from remote_agents.adapters.agents import running_program

_LISTED = """\
p{pid}
ftxt
tREG
D{device:#x}
i{inode}
n{path}
ftxt
tREG
D0x1000012
i1152921500312490398
n/usr/lib/dyld
"""


def mac_process(monkeypatch, tmp_path: Path, pid: int, program: Path | None) -> Path:
    """Make `pid` a process that runs `program`, or none that lives. Returns a `/proc` to pass,
    which is not there."""
    listing = tmp_path / "lsof.out"
    asked = tmp_path / "lsof.asked"
    if program is not None:
        about = program.stat()
        listing.write_text(
            _LISTED.format(pid=pid, device=about.st_dev, inode=about.st_ino, path=program)
        )
    lsof = tmp_path / "lsof"
    lsof.write_text(f'#!/bin/sh\necho "$@" >> {asked}\nexec /bin/cat {listing} 2>/dev/null\n')
    lsof.chmod(0o755)
    monkeypatch.setattr(running_program, "LSOF", str(lsof))
    return tmp_path / "no-proc"
