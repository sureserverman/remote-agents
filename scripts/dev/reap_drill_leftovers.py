#!/usr/bin/env python3
"""List, and on `--apply` remove, what dead test runs and drills left on this host.

    python3 scripts/dev/reap_drill_leftovers.py            list, change nothing
    python3 scripts/dev/reap_drill_leftovers.py --check    list, exit 1 when there is anything
    python3 scripts/dev/reap_drill_leftovers.py --apply    stop and remove what is listed

A leftover is a private tmux server whose owner is gone, with what runs in it; an `opencode
serve` a drill started and did not stop; and a tmux socket nobody listens on.

**Never listed, whatever else is true:** the sockets `remote-agents` and `default`, anything in
the control group of `remote-agents.service` or of its shared OpenCode server, and anything
started from one of those. Where the facts cannot be read, nothing is listed.

Standard library only, and Linux only for the processes: without `/proc` it lists sockets alone.
Processes are read by pid; no command line is ever matched to pick one to stop.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import socket
import stat
import sys
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

OWNER_VARIABLE = "REMOTE_AGENTS_TEST_SOCKET_OWNER"
"""The pid of the test run a server belongs to, inherited by every server the run starts."""

_PROTECTED_SOCKETS = frozenset({"remote-agents", "default"})
_PROTECTED_GROUP = re.compile(r"/(remote-agents\.service|ra-opencode-shared-[^/]*)(/|$)")
_DRILL_SOCKET = re.compile(r"ra-drill-(\d+)-")
_TMUX_SERVER = "tmux: server"
_SOCKET_AGE_SECONDS = 60
_STOP_SECONDS = 5.0

TEMPORARY_TREES = (
    Path("/tmp") / f"pytest-of-{Path.home().name}",
    # A drill of 2026-12-15. The folder above it is where running OpenCode sessions work.
    Path("/tmp/opencode/stage1"),
)


@dataclass(frozen=True)
class Process:
    pid: int
    name: str
    parent: int
    started: float
    """In the kernel's own ticks since boot: only ever compared with another one."""
    environment: Mapping[str, str] | None
    folder: str
    group: str
    arguments: tuple[str, ...] = ()
    socket: Path | None = None
    """What a tmux server listens on."""


@dataclass(frozen=True)
class Leftover:
    pid: int
    why: str


def stray_processes(table: Mapping[int, Process]) -> list[Leftover]:
    """Each server first, then what runs in it."""
    found: dict[int, str] = {}
    for process in table.values():
        if _protected(process, table) or process.environment is None:
            continue
        why = _stray_server(process, table) or _stray_opencode(process, table)
        if why:
            found[process.pid] = why
    for process in table.values():
        above = next((up.pid for up in _ancestors(process, table) if up.pid in found), None)
        if above is not None and not _protected(process, table):
            found.setdefault(process.pid, f"runs under {above}")
    return [Leftover(pid, why) for pid, why in found.items()]


def _ancestors(process: Process, table: Mapping[int, Process]) -> Iterator[Process]:
    seen = {process.pid}
    while (above := table.get(process.parent)) is not None and above.pid not in seen:
        seen.add(above.pid)
        yield above
        process = above


def _protected(process: Process, table: Mapping[int, Process]) -> bool:
    return any(
        _PROTECTED_GROUP.search(each.group)
        or (each.name == _TMUX_SERVER and _socket_name(each) in _PROTECTED_SOCKETS)
        for each in (process, *_ancestors(process, table))
    )


def _socket_name(process: Process) -> str:
    return process.socket.name if process.socket is not None else ""


def _stray_server(process: Process, table: Mapping[int, Process]) -> str | None:
    if process.name != _TMUX_SERVER or process.socket is None:
        return None
    name = process.socket.name
    drill = _DRILL_SOCKET.match(name)
    owner = drill.group(1) if drill else (process.environment or {}).get(OWNER_VARIABLE, "")
    if owner:
        if not owner.isdigit() or _alive(int(owner), process, table):
            return None
        return f"tmux server {name}: its owner {owner} is gone"
    if _pane_is_open(process, table) or not _is_temporary_work(process, table):
        return None
    return f"tmux server {name}: a drill whose pane is gone"


def _alive(owner: int, server: Process, table: Mapping[int, Process]) -> bool:
    """Whether that pid is still the process that started the server: pids are used again."""
    found = table.get(owner)
    return found is not None and found.started <= server.started


def _is_temporary_work(server: Process, table: Mapping[int, Process]) -> bool:
    """Whether every pane works in a temporary place. A name proves nothing about a server."""
    panes = [process for process in table.values() if process.parent == server.pid]
    return bool(panes) and all(
        _temporary(pane.folder) or _temporary((pane.environment or {}).get("HOME", ""))
        for pane in panes
    )


def _temporary(path: str) -> bool:
    return path.startswith("/tmp/")


def _is_opencode_server(process: Process) -> bool:
    return (
        "serve" in process.arguments[1:]
        and Path(process.arguments[0]).name.startswith("opencode")
        and _temporary((process.environment or {}).get("HOME", ""))
    )


def _stray_opencode(process: Process, table: Mapping[int, Process]) -> str | None:
    if not _is_opencode_server(process):
        return None
    parent = table.get(process.parent)
    if parent is not None and not _adopts_orphans(parent):
        return None  # whatever started it is still there
    if not process.folder.endswith(" (deleted)") and _pane_is_open(process, table):
        return None
    return f"opencode serve of a drill in {(process.environment or {})['HOME']}"


def _pane_is_open(process: Process, table: Mapping[int, Process]) -> bool:
    """Whether the terminal it came from still runs something of its own.

    What a pane starts stays in the pane's control group. Of those, only what still hangs from
    the terminal counts: a process whose starter is gone is one more leftover, not the pane.
    """
    return any(
        each.group == process.group and not _is_orphaned(each, table) for each in table.values()
    )


def _is_orphaned(process: Process, table: Mapping[int, Process]) -> bool:
    top = process
    for above in _ancestors(process, table):
        if above.group != process.group:
            return _adopts_orphans(above)
        top = above
    return _adopts_orphans(top) or top.parent not in table


def _adopts_orphans(process: Process) -> bool:
    return process.pid == 1 or process.name == "systemd"


def read_processes(proc: Path = Path("/proc")) -> dict[int, Process]:
    if not proc.is_dir():
        return {}
    paths = _listening_paths(proc)
    pids = [int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()]
    return {
        pid: process
        for pid in pids
        if (process := read_process(pid, proc, paths=paths)) is not None
    }


def read_process(
    pid: int, proc: Path = Path("/proc"), *, paths: Mapping[str, Path] | None = None
) -> Process | None:
    """One process, or None when it is gone. An unreadable environment is another user's."""
    folder = proc / str(pid)
    try:
        head, _, rest = (folder / "stat").read_text(errors="replace").rpartition(")")
        fields = rest.split()
        groups = (folder / "cgroup").read_text().splitlines()
        arguments = (folder / "cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return None
    name = head.partition("(")[2]
    return Process(
        pid=pid,
        name=name,
        parent=int(fields[1]),
        started=float(fields[19]),
        environment=_environment(folder / "environ"),
        folder=_link(folder / "cwd"),
        group=next((line[3:] for line in groups if line.startswith("0::")), ""),
        arguments=tuple(argument for argument in arguments if argument) or ("",),
        socket=_socket_of(folder / "fd", paths or {}) if name == _TMUX_SERVER else None,
    )


def _environment(path: Path) -> dict[str, str] | None:
    try:
        entries = path.read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return None
    return dict(entry.split("=", 1) for entry in entries if "=" in entry)


def _link(path: Path) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return ""


def _listening_paths(proc: Path) -> dict[str, Path]:
    """The path of each unix socket on the host that accepts connections, by inode."""
    try:
        lines = (proc / "net" / "unix").read_text(errors="replace").splitlines()[1:]
    except OSError:
        return {}
    rows = (line.split(maxsplit=7) for line in lines)
    accepting = "00010000"
    return {row[6]: Path(row[7]) for row in rows if len(row) == 8 and row[3] == accepting}


def _socket_of(descriptors: Path, paths: Mapping[str, Path]) -> Path | None:
    try:
        targets = [_link(entry) for entry in descriptors.iterdir()]
    except OSError:
        return None
    inodes = (target[8:-1] for target in targets if target.startswith("socket:["))
    return next((paths[inode] for inode in inodes if inode in paths), None)


def socket_folder() -> Path:
    """Where tmux puts its sockets, found as tmux finds it."""
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"


def dead_sockets(folder: Path, *, now: float) -> list[Path]:
    if not folder.is_dir():
        return []
    return [
        path
        for path in sorted(folder.iterdir())
        if path.name not in _PROTECTED_SOCKETS and _nobody_listens(path, now)
    ]


def _nobody_listens(path: Path, now: float) -> bool:
    """A refused connection, on a socket old enough: a server binds first and listens after."""
    try:
        found = path.lstat()
        if not stat.S_ISSOCK(found.st_mode) or now - found.st_mtime < _SOCKET_AGE_SECONDS:
            return False
        with socket.socket(socket.AF_UNIX) as probe:
            probe.setblocking(False)
            probe.connect(os.fspath(path))
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def end(process: Process) -> bool:
    """Stop this very process, and say whether it is gone. Its pid is read again first."""
    for each in (signal.SIGTERM, signal.SIGKILL):
        if not _still(process):
            return True
        try:
            os.kill(process.pid, each)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + _STOP_SECONDS
        while _still(process) and time.monotonic() < deadline:
            time.sleep(0.05)
    return not _still(process)


def _still(process: Process) -> bool:
    current = read_process(process.pid)
    return current is not None and current.started == process.started


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="stop and remove what is listed")
    mode.add_argument("--check", action="store_true", help="exit 1 when anything is listed")
    parser.add_argument(
        "--temp-trees", action="store_true", help="also list the temporary folders; never deletes"
    )
    options = parser.parse_args(arguments)

    table = read_processes()
    strays = stray_processes(table)
    sockets = dead_sockets(socket_folder(), now=time.time())
    trees = [tree for tree in TEMPORARY_TREES if tree.is_dir()] if options.temp_trees else []
    for stray in strays:
        print(f"process {stray.pid}: {stray.why}")
    for path in sockets:
        print(f"socket {path}: nobody listens")
    for tree in trees:
        print(f"folder {tree}: delete it by hand")
    if not (strays or sockets or trees):
        print("nothing to reap")
        return 0
    if not options.apply:
        return 1 if options.check else 0

    left = [stray.pid for stray in strays if not end(table[stray.pid])]
    # Read again: a server that just stopped can leave its socket, and one can have come back.
    ended = {table[stray.pid].socket for stray in strays}
    for path in dead_sockets(socket_folder(), now=time.time() + _SOCKET_AGE_SECONDS):
        if path in sockets or path in ended:
            path.unlink(missing_ok=True)
    for pid in left:
        print(f"process {pid} did not stop", file=sys.stderr)
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
