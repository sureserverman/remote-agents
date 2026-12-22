#!/usr/bin/env python3
"""List, and on `--apply` remove, what dead test runs and drills left on this host.

    python3 scripts/dev/reap_drill_leftovers.py            list, change nothing
    python3 scripts/dev/reap_drill_leftovers.py --check    list, exit 1 when there is anything
    python3 scripts/dev/reap_drill_leftovers.py --apply    stop and remove what is listed

A leftover is a tmux server that names its owner, once that owner is gone, with what runs in it;
a process nobody waits for whose environment names a drill or a test run that is gone; an
`opencode serve` nobody waits for, with a temporary home and its working folder deleted; and a
tmux socket nobody listens on.

**A tmux server that names no owner is never listed**, however old or idle it looks: it may be
the owner's, with its terminal closed. Never listed either: the sockets `remote-agents` and
`default`, anything in the control group of `remote-agents.service` or of a shared OpenCode
server, and what runs under one of those. A process whose control group cannot be read is not
listed, so a host without them lists sockets alone; nor is a server whose environment cannot.

A shared OpenCode server that a drill's own service started is in such a control group too, so
it is not listed: `ss` and its `HOME` find that one. Nor is a process that accepts connections, by
the drill it was started from alone: a key agent or an app server is started by whoever needs it
first, and the owner's sessions may share it since.

Standard library only. What is stopped is chosen by pid from `/proc`, never by `pkill`.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "support"))
from owned_sockets import OWNER_VARIABLE, PREFIX, is_gone, namespace, owner_of  # noqa: E402

_PROTECTED_SOCKETS = frozenset({"remote-agents", "default"})
_PROTECTED_GROUP = re.compile(r"/(remote-agents\.service|ra-opencode-shared-[^/]*)(/|$)")
_DRILL_SOCKET = re.compile(r"ra-drill-(\d+)-")
_DRILL_VARIABLE = "RA_DRILL_SOCKET"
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
    started: int
    """In the kernel's own ticks since boot: only ever compared with another one."""
    environment: Mapping[str, str] | None
    folder: str
    group: str
    """Its control group, or empty when that could not be read."""
    arguments: tuple[str, ...] = ()
    socket: Path | None = None
    """What a tmux server listens on."""
    namespace: int = 0
    """The pid namespace its own pids are counted in, or 0 when that could not be read."""
    serves: bool = False
    """Whether it accepts connections, or that could not be told."""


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
        why = (
            _stray_server(process, table)
            or _stray_opencode(process, table)
            or _stray_orphan(process, table)
        )
        if why:
            found[process.pid] = why
    for process in table.values():
        above = next((up for up in _ancestors(process, table) if up.pid in found), None)
        if above is None or _protected(process, table):
            continue
        if above.name != _TMUX_SERVER and _is_served(process, above, table):
            continue
        found.setdefault(process.pid, f"runs under {above.pid}")
    return [Leftover(pid, why) for pid, why in found.items()]


def _ancestors(process: Process, table: Mapping[int, Process]) -> Iterator[Process]:
    seen = {process.pid}
    while (above := table.get(process.parent)) is not None and above.pid not in seen:
        seen.add(above.pid)
        yield above
        process = above


def _is_served(process: Process, above: Process, table: Mapping[int, Process]) -> bool:
    """Whether it, or what it runs in below `above`, accepts connections."""
    for each in (process, *_ancestors(process, table)):
        if each.pid == above.pid:
            return False
        if each.serves:
            return True
    return False


def _protected(process: Process, table: Mapping[int, Process]) -> bool:
    return not process.group or any(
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
    if drill := _DRILL_SOCKET.match(name):
        pid = _gone_drill(int(drill[1]), process, table)
    else:
        pid = _gone_run(name, process, table)
    return None if pid is None else f"tmux server {name}: its owner {pid} is gone"


def _stray_orphan(process: Process, table: Mapping[int, Process]) -> str | None:
    """What outlived the server it ran beside or in. A tmux server is judged by its name alone."""
    if process.name == _TMUX_SERVER or not _is_orphan(process, table) or process.serves:
        return None
    environment = process.environment or {}
    if drill := _DRILL_SOCKET.match(environment.get(_DRILL_VARIABLE, "")):
        if (pid := _gone_drill(int(drill[1]), process, table)) is not None:
            return f"{process.name}, left by the drill {pid}, which is gone"
    if (pid := _gone_run(PREFIX, process, table)) is not None:
        return f"{process.name}, left by the test run {pid}, which is gone"
    return None


def _gone_drill(pid: int, process: Process, table: Mapping[int, Process]) -> int | None:
    """`pid` when it is no longer the drill that started `process`: pids are used again."""
    if process.namespace != namespace():
        return None
    found = table.get(pid)
    return None if found is not None and found.started <= process.started else pid


def _gone_run(name: str, process: Process, table: Mapping[int, Process]) -> int | None:
    owner = owner_of(name, (process.environment or {}).get(OWNER_VARIABLE, ""))
    started = {pid: each.started for pid, each in table.items()}
    return owner.pid if owner is not None and is_gone(owner, started.get) else None


def _is_orphan(process: Process, table: Mapping[int, Process]) -> bool:
    parent = table.get(process.parent)
    return parent is None or parent.pid == 1 or parent.name == "systemd"


def _stray_opencode(process: Process, table: Mapping[int, Process]) -> str | None:
    home = (process.environment or {}).get("HOME", "")
    if (
        "serve" not in process.arguments[1:]
        or not Path(process.arguments[0]).name.startswith("opencode")
        or not home.startswith("/tmp/")
        or not process.folder.endswith(" (deleted)")
    ):
        return None
    if not _is_orphan(process, table):
        return None  # whatever started it is still there
    return f"opencode serve of a drill in {home}"


def read_processes(proc: Path = Path("/proc")) -> dict[int, Process]:
    if not proc.is_dir():
        return {}
    paths, ports = _listening_paths(proc), _listening_ports(proc)
    pids = [int(entry.name) for entry in proc.iterdir() if entry.name.isdigit()]
    return {
        pid: process
        for pid in pids
        if (process := read_process(pid, proc, paths=paths, ports=ports)) is not None
    }


def read_process(
    pid: int,
    proc: Path = Path("/proc"),
    *,
    paths: Mapping[str, Path] | None = None,
    ports: frozenset[str] = frozenset(),
) -> Process | None:
    """One process, or None when it is gone, only waits to be collected, or is another user's.

    Any other failure stops the tool: a process left out here is one whose servers look ownerless.
    """
    folder = proc / str(pid)
    try:
        head, _, rest = (folder / "stat").read_text(errors="replace").rpartition(")")
        fields = rest.split()
        arguments = (folder / "cmdline").read_bytes().decode(errors="replace").split("\0")
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    if fields[0] in "ZX":
        return None
    name = head.partition("(")[2]
    paths = paths or {}
    sockets = _sockets(folder / "fd")
    return Process(
        pid=pid,
        name=name,
        parent=int(fields[1]),
        started=int(fields[19]),
        environment=_environment(folder / "environ"),
        folder=_link(folder / "cwd"),
        group=_group(folder / "cgroup"),
        arguments=tuple(argument for argument in arguments if argument) or ("",),
        socket=next((paths[each] for each in sockets or () if each in paths), None)
        if name == _TMUX_SERVER
        else None,
        namespace=_namespace(folder / "ns" / "pid"),
        serves=sockets is None or any(each in paths or each in ports for each in sockets),
    )


def _namespace(path: Path) -> int:
    try:
        return path.stat().st_ino
    except OSError:
        return 0


def _group(path: Path) -> str:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return ""
    return next((line[3:] for line in lines if line.startswith("0::")), "")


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


def _listening_ports(proc: Path) -> frozenset[str]:
    """The inode of each TCP socket on the host that accepts connections."""
    found: set[str] = set()
    for name in ("tcp", "tcp6"):
        try:
            lines = (proc / "net" / name).read_text(errors="replace").splitlines()[1:]
        except OSError:
            continue
        rows = (line.split() for line in lines)
        found.update(row[9] for row in rows if len(row) > 9 and row[3] == "0A")
    return frozenset(found)


def _sockets(descriptors: Path) -> list[str] | None:
    """The inode of each socket it holds, or None when that could not be read."""
    try:
        targets = [_link(entry) for entry in descriptors.iterdir()]
    except OSError:
        return None
    return [target[8:-1] for target in targets if target.startswith("socket:[")]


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
    except OSError:
        return False
    return now - found.st_mtime >= _SOCKET_AGE_SECONDS and _refuses(path)


def _refuses(path: Path) -> bool:
    try:
        if not stat.S_ISSOCK(path.lstat().st_mode):
            return False
        with socket.socket(socket.AF_UNIX) as probe:
            probe.setblocking(False)
            probe.connect(os.fspath(path))
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def _identity(path: Path) -> tuple[int, int, int] | None:
    """Tells a socket from a later one of the same name."""
    try:
        found = path.lstat()
    except OSError:
        return None
    return found.st_dev, found.st_ino, found.st_mtime_ns


def end(process: Process) -> bool:
    """Stop this very process, and say whether it is gone. Its pid is read again first."""
    for each in (signal.SIGTERM, signal.SIGKILL):
        if not _still(process):
            return True
        try:
            os.kill(process.pid, each)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False  # another user's, started from the server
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

    servers = (table[stray.pid].socket for stray in strays)
    listed = {path: _identity(path) for path in (*sockets, *filter(None, servers))}
    left = [stray.pid for stray in strays if not end(table[stray.pid])]
    for path, identity in listed.items():
        # Only the very socket that was listed: a drill may have opened its name again since.
        if identity is not None and _identity(path) == identity and _refuses(path):
            path.unlink(missing_ok=True)
    for pid in left:
        print(f"process {pid} did not stop", file=sys.stderr)
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
