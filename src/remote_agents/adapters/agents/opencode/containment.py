"""Keep OpenCode's shared server, and every command it runs, in one memory-capped scope.

**Why.** OpenCode 2's shared background server runs every OpenCode agent's shell commands as
its own descendants (`opencode-pty` -> `bash` -> `java`, `qemu`, `Xvfb` ...). It is started by
whichever process first finds it missing -- a pane's client, this service's `service start`,
the console's projects pane -- and a process stays in its parent's cgroup even after it
detaches. So all of that work was charged to a random cgroup. On 2026-12-21 systemd-oomd
killed whole cgroups five times: this service at 8.6 GB (and with it the tmux server and every
session), two agent panes at about 9 GB, and the console's projects pane at 12.8 GB.

**What this does.** Each pass finds the owner's shared server and moves it, with its
descendants, into `ra-opencode-shared-<pid>.scope`:

- `MemoryMax` with `MemorySwapMax=0`: past the cap the kernel kills the biggest process inside
  the scope -- a runaway build -- and nothing outside it. `MemoryHigh` was measured and
  rejected: it throttled a 400 MB allocation in a 150 MB scope for minutes without a kill.
- `OOMPolicy=continue`: one killed command does not stop the server. systemd's default,
  `stop`, would end the scope and every agent's work with it.
- The cap bounds what the scope charges *after* the move. Memory a process already holds stays
  charged to the cgroup it came from until it is freed (cgroup v2 does not migrate charges),
  so a server moved while already large is fully capped only once that memory turns over.
- `Delegate=yes`: without it systemd refuses `AttachProcessesToUnit` ("Process migration not
  available on non-delegated units"), which a straggler needs -- a child forked between the
  listing and the move stays in the old cgroup.

Measured on systemd 255 (2026-12-21): a running process moved into a new scope by
`StartTransientUnit(PIDs=...)` keeps running, its later children are born in the scope, and an
allocation past `MemoryMax` killed only the allocator while the scope and its neighbours stayed.

Linux and the systemd user manager only. Only a server whose `HOME` is the owner's is touched,
so a test or drill server in a private home is left alone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from remote_agents.domain.models import ProfileId
from remote_agents.ports.private_directory import open_private_directory

_LOG = logging.getLogger(__name__)

PROFILE_ID = ProfileId("opencode")
_PANE_SCOPE = re.compile(r"/tmux-spawn-[^/]+\.scope$")

#: The cap. The host has 30 GB, of which the desktop, browsers and VMs hold about 15.
MEMORY_MAX_BYTES = 12 * 1024**3

UNIT_PREFIX = "ra-opencode-shared-"

_BUSCTL_TIMEOUT_SECONDS = 10.0
#: How long a requested move may take to land before it is reported as failed and left alone.
_MOVE_GRACE_SECONDS = 15.0
#: How long a failed move is left before it is asked for again.
_RETRY_SECONDS = 300.0
_SERVER_NAMES = frozenset({"opencode", "opencode.exe"})

Runner = Callable[[Sequence[str]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    pid: int
    ppid: int
    argv: tuple[str, ...]
    cgroup: str
    home: str | None
    started: int
    """Its start time in kernel clock ticks since boot, for ordering against the server."""


def read_processes(proc: Path = Path("/proc"), uid: int | None = None) -> tuple[ProcessInfo, ...]:
    """Every process of this user, with what containment needs. Vanishing ones are skipped."""
    owner = os.getuid() if uid is None else uid
    found: list[ProcessInfo] = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != owner:
                continue
            stat = (entry / "stat").read_text()
            fields = stat.rsplit(")", 1)[1].split()
            ppid = int(fields[1])
            started = int(fields[19])
            argv = tuple(
                part
                for part in (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
                if part
            )
            cgroup = next(
                (
                    line[3:]
                    for line in (entry / "cgroup").read_text().splitlines()
                    if line.startswith("0::")
                ),
                "",
            )
            home = None
            if argv and Path(argv[0]).name in _SERVER_NAMES:
                for item in (entry / "environ").read_bytes().split(b"\0"):
                    if item.startswith(b"HOME="):
                        home = item[5:].decode(errors="replace")
                        break
        except (OSError, ValueError, IndexError):
            continue
        found.append(ProcessInfo(int(entry.name), ppid, argv, cgroup, home, started))
    return tuple(found)


def _current_cgroup() -> str:
    """The cgroup this process runs in, or empty when it cannot be read."""
    try:
        lines = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        return ""
    return next((line[3:] for line in lines if line.startswith("0::")), "")


def is_shared_server(process: ProcessInfo, home: Path) -> bool:
    """The owner's shared background server: `opencode serve --service` with the owner's HOME."""
    return (
        len(process.argv) == 3
        and Path(process.argv[0]).name in _SERVER_NAMES
        and process.argv[1:] == ("serve", "--service")
        and process.home == str(home)
    )


def descendants(processes: Sequence[ProcessInfo], root: int) -> tuple[ProcessInfo, ...]:
    children: dict[int, list[ProcessInfo]] = {}
    for process in processes:
        children.setdefault(process.ppid, []).append(process)
    out: list[ProcessInfo] = []
    stack = [root]
    while stack:
        for child in children.get(stack.pop(), ()):
            out.append(child)
            stack.append(child.pid)
    return tuple(out)


def unit_name(server_pid: int) -> str:
    return f"{UNIT_PREFIX}{server_pid}.scope"


def contained(process: ProcessInfo, unit: str) -> bool:
    return process.cgroup.endswith(f"/{unit}") or f"/{unit}/" in process.cgroup


def start_scope_argv(unit: str, pids: Sequence[int], memory_max: int) -> tuple[str, ...]:
    return (
        "busctl",
        "--user",
        "call",
        "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager",
        "StartTransientUnit",
        "ssa(sv)a(sa(sv))",
        unit,
        "fail",
        "6",
        "PIDs",
        "au",
        str(len(pids)),
        *(str(pid) for pid in pids),
        "MemoryMax",
        "t",
        str(memory_max),
        "MemorySwapMax",
        "t",
        "0",
        "OOMPolicy",
        "s",
        "continue",
        "Delegate",
        "b",
        "true",
        "Description",
        "s",
        "OpenCode shared server and its commands (remote-agents)",
        "0",
    )


def _group_inside(process: ProcessInfo, unit: str) -> str:
    """The group of `unit` the process sits in: empty for the unit itself, else `/init.scope`."""
    return process.cgroup.partition(f"/{unit}")[2]


def attach_argv(unit: str, pids: Sequence[int], group: str = "") -> tuple[str, ...]:
    """Move `pids` into `unit`, or into the `group` inside it. A scope that was divided into
    groups refuses a process at its root with "Device or resource busy"."""
    return (
        "busctl",
        "--user",
        "call",
        "org.freedesktop.systemd1",
        "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager",
        "AttachProcessesToUnit",
        "ssau",
        unit,
        group,
        str(len(pids)),
        *(str(pid) for pid in pids),
    )


async def _run_busctl(argv: Sequence[str]) -> None:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _out, err = await asyncio.wait_for(process.communicate(), _BUSCTL_TIMEOUT_SECONDS)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode != 0:
        raise RuntimeError(
            err.decode(errors="replace").strip() or f"busctl exited {process.returncode}"
        )


class SharedServerContainment:
    """One pass: put the owner's shared server and its descendants in the capped scope."""

    def __init__(
        self,
        home: Path,
        *,
        memory_max: int = MEMORY_MAX_BYTES,
        processes: Callable[[], Sequence[ProcessInfo]] = read_processes,
        run: Runner = _run_busctl,
        clock: Callable[[], float] = time.monotonic,
        own_group: str | None = None,
        profile_id: ProfileId = PROFILE_ID,
        origin_file: Path | None = None,
    ) -> None:
        self._home = home
        self._memory_max = memory_max
        self._processes = processes
        self._run = run
        self._own_group = _current_cgroup() if own_group is None else own_group
        self.profile_id = profile_id
        self._origin_file = origin_file
        #: The cgroup each adopted server came from and its start ticks, so a straggler forked
        #: there during or before the move is recognised across service restarts too -- and
        #: nothing an agent put in a scope of its own is pulled in.
        self._origins: dict[int, tuple[int, str]] = {}
        if origin_file is not None:
            self._load_origins()
        #: When a move was asked for, per server. `StartTransientUnit` answers once the job is
        #: queued, so success is only known when a later pass finds the server in the scope.
        self._asked: dict[int, float] = {}
        #: Servers whose current attempt has already been reported as not landed.
        self._warned: set[int] = set()
        #: The error text of a start that was refused, per server, so a later pass does not
        #: report the same refusal as a move that never landed.
        self._refused: dict[int, str] = {}
        #: When a failed straggler attach may be tried again, per server.
        self._attach_refused: dict[int, float] = {}
        self._clock = clock

    def _load_origins(self) -> None:
        assert self._origin_file is not None
        try:
            document = json.loads(self._origin_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(document, dict):
            return
        for key, value in document.items():
            try:
                pid = int(key)
                started = int(value["started"])
                origin = str(value["origin"])
            except (ValueError, TypeError, KeyError):
                continue
            if pid > 0 and started >= 0 and origin:
                self._origins[pid] = (started, origin)

    def _save_origins(self) -> None:
        if self._origin_file is None:
            return
        directory = open_private_directory(self._origin_file.parent)
        if directory is None:
            return
        document = {
            str(pid): {"started": started, "origin": origin}
            for pid, (started, origin) in self._origins.items()
        }
        temporary = directory / f".pending-{os.urandom(6).hex()}"
        try:
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(document, handle, sort_keys=True)
                    handle.write("\n")
                os.replace(temporary, self._origin_file)
            except OSError:
                temporary.unlink(missing_ok=True)
        except OSError:
            _LOG.debug("could not save OpenCode containment origins", exc_info=True)

    async def run_once(self, managed_roots: Collection[int] = ()) -> None:
        # Off the event loop: the scan reads three files per process of this user.
        processes = await asyncio.to_thread(self._processes)
        managed_pids = set(managed_roots)
        managed_scopes = {
            p.cgroup for p in processes if p.pid in managed_pids and _PANE_SCOPE.search(p.cgroup)
        }
        # A pane's client and whatever that client runs are the pane's, under its own limit. A
        # server it started is among them, and is told apart below as the server's family.
        pane_pids = managed_pids.union(
            *({p.pid for p in descendants(processes, root)} for root in managed_pids)
        )
        origins_changed = False
        for server in (p for p in processes if is_shared_server(p, self._home)):
            unit = unit_name(server.pid)
            family = descendants(processes, server.pid)
            if not contained(server, unit):
                asked = self._asked.get(server.pid)
                if asked is not None:
                    waited = self._clock() - asked
                    if waited < _MOVE_GRACE_SECONDS:
                        continue  # the queued job may still be landing
                    if server.pid not in self._warned and server.pid not in self._refused:
                        # Once per attempt. The origin is kept: a move that lands late still
                        # needs it to recognise stragglers.
                        self._warned.add(server.pid)
                        _LOG.warning(
                            "OpenCode's shared server %d is still in %s, not %s; the move did "
                            "not land and is asked for again in %d s",
                            server.pid,
                            server.cgroup,
                            unit,
                            int(_RETRY_SECONDS),
                        )
                    if waited < _MOVE_GRACE_SECONDS + _RETRY_SECONDS:
                        continue
                origin = server.cgroup
                pids = [server.pid, *(p.pid for p in family if p.cgroup == origin)]
                # Recorded before the call, so a call that raises waits out the backoff too
                # rather than being retried, with a traceback, every pass.
                self._origins[server.pid] = (server.started, origin)
                self._save_origins()
                self._asked[server.pid] = self._clock()
                self._warned.discard(server.pid)
                self._refused.pop(server.pid, None)
                try:
                    await self._run(start_scope_argv(unit, pids, self._memory_max))
                except (RuntimeError, OSError) as error:
                    # `StartTransientUnit` queues a job and answers before the move lands, so
                    # a pass can meet a scope it already asked for. Moving in is still right.
                    if "already exists" not in str(error):
                        self._refused[server.pid] = str(error)
                        _LOG.warning(
                            "OpenCode's shared server %d move was refused: %s",
                            server.pid,
                            error,
                        )
                        continue
                    try:
                        await self._run(attach_argv(unit, pids))
                    except (RuntimeError, OSError) as attach_error:
                        self._attach_refused[server.pid] = self._clock() + _RETRY_SECONDS
                        _LOG.warning(
                            "moving stragglers into %s for OpenCode's shared server %d was "
                            "refused: %s",
                            unit,
                            server.pid,
                            attach_error,
                        )
                        continue
                _LOG.info(
                    "asked to move OpenCode's shared server %d and %d command(s) from %s into %s",
                    server.pid,
                    len(pids) - 1,
                    origin,
                    unit,
                )
                continue
            self._warned.discard(server.pid)
            self._refused.pop(server.pid, None)
            # A server cannot have been started in a pane that is younger than it is (BL-205).
            younger_scopes = {
                p.cgroup for p in processes if p.pid in managed_pids and p.started > server.started
            }
            adopted = self._origins.get(server.pid)
            origin = adopted[1] if adopted is not None and adopted[0] == server.started else None
            if origin in younger_scopes:
                origin = None
            if adopted is not None and origin is None:
                del self._origins[server.pid]
                origins_changed = True
            if origin is None:
                # An older release contained a server without recording its origin. If exactly
                # one managed OpenCode pane scope older than it holds a process started after it
                # that is neither's descendant, that scope is its origin; record it so later
                # passes and restarts keep following.
                family_pids = {p.pid for p in family}
                scopes = {
                    p.cgroup
                    for p in processes
                    if p.cgroup in managed_scopes - younger_scopes
                    and p.cgroup != self._own_group
                    and p.pid != server.pid
                    and p.pid not in pane_pids
                    and p.pid not in family_pids
                    and p.started > server.started
                }
                if len(scopes) == 1:
                    origin = next(iter(scopes))
                    self._origins[server.pid] = (server.started, origin)
                    self._save_origins()
                    origins_changed = False
                    _LOG.info(
                        "adopted %s as the origin of already-contained OpenCode server %d",
                        origin,
                        server.pid,
                    )
            stragglers = [p.pid for p in family if origin is not None and p.cgroup == origin]
            if origin is not None and origin in managed_scopes and origin != self._own_group:
                family_pids = {p.pid for p in family}
                stragglers.extend(
                    p.pid
                    for p in processes
                    if p.cgroup == origin
                    and p.pid != server.pid
                    and p.pid not in pane_pids
                    and p.pid not in family_pids
                    and p.started > server.started
                )
            if stragglers:
                retry_at = self._attach_refused.get(server.pid)
                if retry_at is not None and self._clock() < retry_at:
                    continue
                try:
                    await self._run(attach_argv(unit, stragglers, _group_inside(server, unit)))
                except (RuntimeError, OSError) as error:
                    self._attach_refused[server.pid] = self._clock() + _RETRY_SECONDS
                    _LOG.warning(
                        "moving stragglers into %s for OpenCode's shared server %d was refused: %s",
                        unit,
                        server.pid,
                        error,
                    )
                    continue
                self._attach_refused.pop(server.pid, None)
                _LOG.info("moved %d straggler(s) into %s", len(stragglers), unit)
            else:
                self._attach_refused.pop(server.pid, None)
        live = {p.pid for p in processes}
        for pid in [pid for pid in self._origins if pid not in live]:
            del self._origins[pid]
            origins_changed = True
        if origins_changed:
            self._save_origins()
        for pid in [pid for pid in self._asked if pid not in live]:
            del self._asked[pid]
        for pid in [pid for pid in self._refused if pid not in live]:
            del self._refused[pid]
        for pid in [pid for pid in self._attach_refused if pid not in live]:
            del self._attach_refused[pid]
        self._warned &= live
