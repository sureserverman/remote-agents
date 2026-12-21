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
