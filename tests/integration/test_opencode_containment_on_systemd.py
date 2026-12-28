"""The containment pass against the real systemd user manager.

A `sleep` stands in for the server: the process listing is relabelled so the pass takes it for
`opencode serve --service`, and everything after that -- the D-Bus call, the move, the cap,
the child born in the scope, the kill inside it -- is real. Skipped where there is no user
manager (hosted CI runners).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from remote_agents.adapters.agents.opencode.containment import (
    SharedServerContainment,
    read_processes,
    unit_name,
)

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux")
    or shutil.which("busctl") is None
    or subprocess.run(
        ["systemctl", "--user", "is-system-running"], capture_output=True, check=False
    ).returncode
    not in (0, 1),
    reason="needs the systemd user manager",
)

_CAP = 200 * 1024**2


def _cgroup(pid: int) -> str:
    return Path(f"/proc/{pid}/cgroup").read_text().strip().splitlines()[-1]


async def test_the_server_and_its_children_land_in_the_capped_scope(tmp_path: Path) -> None:
    server = subprocess.Popen(["bash", "-c", "sleep 600 & wait"])
    unit = unit_name(server.pid)
    try:
        # One pass is run, so the child must exist before it; a later fork is a straggler,
        # which the next pass moves (covered in the unit tests).
        deadline = time.monotonic() + 5
        while not any(p.ppid == server.pid for p in read_processes()):
            assert time.monotonic() < deadline, "the stand-in server never forked"
            time.sleep(0.05)

        def relabelled():
            return tuple(
                replace(p, argv=("/x/opencode.exe", "serve", "--service"), home=str(tmp_path))
                if p.pid == server.pid
                else p
                for p in read_processes()
            )

        await SharedServerContainment(tmp_path, memory_max=_CAP, processes=relabelled).run_once()

        # The D-Bus call queues a job; the move lands shortly after it answers.
        deadline = time.monotonic() + 5
        while not _cgroup(server.pid).endswith(f"/{unit}") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _cgroup(server.pid).endswith(f"/{unit}")
        (child,) = [p for p in read_processes() if p.ppid == server.pid]
        while not _cgroup(child.pid).endswith(f"/{unit}") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _cgroup(child.pid).endswith(f"/{unit}"), "the existing child was left behind"
        assert subprocess.run(
            ["systemctl", "--user", "show", "-P", "MemoryMax", unit],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip() == str(_CAP)

        # Past the cap only the allocator dies; the server and the scope stay. The hog's shell
        # moves itself into the scope before it execs, so pytest stays outside the cap.
        hog = subprocess.run(
            [
                "bash",
                "-c",
                "busctl --user call org.freedesktop.systemd1 /org/freedesktop/systemd1 "
                "org.freedesktop.systemd1.Manager AttachProcessesToUnit ssau "
                f"{unit} '' 1 $$ >/dev/null && exec {sys.executable} -c "
                "'b=bytearray(400*1024*1024)\nfor i in range(0,len(b),4096): b[i]=1'",
            ],
            check=False,
        )
        assert hog.returncode == -9, "the allocation past the cap was not killed"
        assert server.poll() is None, "the server died with the allocator"
    finally:
        server.kill()
        server.wait()
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, check=False)
        subprocess.run(
            ["systemctl", "--user", "reset-failed", unit], capture_output=True, check=False
        )


def _wait_pid(path: Path) -> int:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return int(path.read_text().strip())
        time.sleep(0.05)
    raise AssertionError(f"{path.name} was never written")


async def test_a_detached_child_of_a_stand_in_server_lands_in_the_scope(tmp_path: Path) -> None:
    """A daemon that left the process tree but stayed in the pane's scope follows the server.

    The stand-in server and a sibling root process run in a transient `tmux-spawn-*.scope`,
    standing in for a managed OpenCode pane and its client. The detached daemon is reparented
    to systemd and is no longer a descendant of the server; the first pass moves the server,
    the second finds the daemon in the managed pane's scope, started after the server.
    """
    unit = f"tmux-spawn-test-{uuid4().hex[:12]}"
    pids = tmp_path / "pids"
    pids.mkdir()
    server_script = tmp_path / "server.py"
    server_script.write_text(
        "import os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "out = Path(sys.argv[1])\n"
        "out.joinpath('server').write_text(str(os.getpid()))\n"
        "time.sleep(0.5)\n"
        "subprocess.run(\n"
        "    ['setsid', 'bash', '-c',\n"
        "     'sleep 600 </dev/null >/dev/null 2>&1 & echo $! > ' + str(out / 'detached')],\n"
        "    check=True,\n"
        ")\n"
        "time.sleep(600)\n",
        encoding="utf-8",
    )
    launcher = subprocess.Popen(
        [
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            "--unit",
            unit,
            "--",
            "bash",
            "-c",
            'sleep 600 & echo $! > "$1/root"; sleep 0.3; "$2" "$3" "$1" & wait',
            "_",
            str(pids),
            sys.executable,
            str(server_script),
        ]
    )
    target: str | None = None
    try:
        root_pid = _wait_pid(pids / "root")
        server_pid = _wait_pid(pids / "server")
        detached_pid = _wait_pid(pids / "detached")
        target = unit_name(server_pid)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            facts = {p.pid: p for p in read_processes()}
            if (
                detached_pid in facts
                and detached_pid != server_pid
                and Path(f"/proc/{facts[detached_pid].ppid}/comm").read_text().strip() == "systemd"
            ):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the detached child was never reparented to systemd")
        root, server, detached = facts[root_pid], facts[server_pid], facts[detached_pid]
        pane_scope = f"/{unit}.scope"
        assert root.cgroup.endswith(pane_scope) and server.cgroup.endswith(pane_scope)
        assert detached.cgroup == server.cgroup
        assert detached.ppid != server.pid
        assert root.started < server.started < detached.started

        def relabelled():
            return tuple(
                replace(
                    p,
                    argv=("/x/opencode.exe", "serve", "--service"),
                    home=str(tmp_path),
                )
                if p.pid == server_pid
                else p
                for p in read_processes()
            )

        containment = SharedServerContainment(tmp_path, memory_max=_CAP, processes=relabelled)
        await containment.run_once(managed_roots=(root_pid,))
        deadline = time.monotonic() + 5
        while not _cgroup(server_pid).endswith(f"/{target}") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _cgroup(server_pid).endswith(f"/{target}")

        await containment.run_once(managed_roots=(root_pid,))
        deadline = time.monotonic() + 5
        while not _cgroup(detached_pid).endswith(f"/{target}") and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _cgroup(detached_pid).endswith(f"/{target}"), "the detached daemon stayed behind"
    finally:
        for stopped in (f"{unit}.scope", target):
            if stopped is not None:
                subprocess.run(
                    ["systemctl", "--user", "stop", stopped], capture_output=True, check=False
                )
                subprocess.run(
                    ["systemctl", "--user", "reset-failed", stopped],
                    capture_output=True,
                    check=False,
                )
        if launcher.poll() is None:
            launcher.kill()
        launcher.wait()
