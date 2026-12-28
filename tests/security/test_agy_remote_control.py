"""What Antigravity's program prints about the owner stays inside the reader.

`start` and `status` print the account's address and a link that opens this computer
(`docs/acceptance-agy-remote-control.md` § What it prints). The program here is a real one, a script
started through the real runner, so the check covers the argv, the process and the log.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import subprocess
import sys

import pytest

from remote_agents.adapters.agents.agy import remote_control
from remote_agents.adapters.agents.agy.remote_control import AgyRemoteControl
from remote_agents.domain.remote_control import HostConnection, RemoteControlState

ACCOUNT, LINK_ID = "private.person@example.com", "k3yOfThisHost"
LINK = f"https://antigravity.google.com/r/{LINK_ID}"
PRIVATE = (ACCOUNT, "private.person", LINK_ID, "antigravity.google")

_SCRIPT = f"""#!{sys.executable}
import json, os, pathlib, subprocess, sys, time
here = pathlib.Path({{here!r}})
mode = {{mode!r}}
with (here / "ran").open("a") as ran:
    ran.write(json.dumps(sys.argv[1:]) + "\\n")
verb = sys.argv[2]
said = "Signed in as: {ACCOUNT}\\nopen {LINK} to find it"
if mode == "fails" and verb != "status":
    print(said); print(said, file=sys.stderr); sys.exit(1)
if mode == "status fails":
    print(said); print(said, file=sys.stderr); sys.exit(1)
if mode == "late":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (here / "pids").write_text(f"{{{{os.getpid()}}}} {{{{child.pid}}}}")
    print(said, flush=True); time.sleep(60)
if verb == "start":
    (here / "on").touch(); print(said)
elif verb == "stop":
    (here / "on").unlink(missing_ok=True); print(said)
else:
    word = "active" if (here / "on").exists() else "inactive"
    if mode == "odd":
        word = "{ACCOUNT}"
    print(f"Daemon status: {{{{word}}}}")
    print("Instance name: example-host (find it at {LINK})")
    print("Signed in as: {ACCOUNT}")
"""


@pytest.fixture
def program(tmp_path, monkeypatch):
    def build(mode: str) -> AgyRemoteControl:
        script = tmp_path / "agy"
        text = _SCRIPT.format(here=str(tmp_path), mode=mode).replace("{{", "{").replace("}}", "}")
        script.write_text(text, encoding="utf-8")
        script.chmod(0o700)
        monkeypatch.setattr(remote_control, "_STATUS_SECONDS", 1.0 if mode == "late" else 10.0)
        monkeypatch.setattr(remote_control, "_CHANGE_SECONDS", 1.0 if mode == "late" else 10.0)
        return AgyRemoteControl(home=tmp_path, locate=lambda: str(script))

    return build


@pytest.mark.parametrize("mode", ["works", "odd", "fails", "status fails", "late"])
async def test_the_account_and_the_link_reach_no_reading_and_no_log(
    program, mode, caplog, capfd
) -> None:
    control = program(mode)
    readings = []
    with caplog.at_level(logging.DEBUG):
        readings.append(await control.status())
        readings.append(await control.set_state(RemoteControlState.ACTIVE))
        readings.append(await control.set_state(RemoteControlState.INACTIVE))
    printed = capfd.readouterr()
    kept = "\n".join(
        (*map(repr, readings), *(str(vars(r)) for r in caplog.records), caplog.text, *printed)
    )
    for private in PRIVATE:
        assert private not in kept, mode
    if mode == "works":
        assert [r.connection for r in readings] == [
            HostConnection.DISABLED,
            HostConnection.CONNECTED,
            HostConnection.DISABLED,
        ]
        assert readings[0].server_name == "example-host"
    else:
        assert readings[1].connection is HostConnection.UNREACHABLE


async def test_the_program_is_given_these_arguments_and_no_others(program, tmp_path) -> None:
    control = program("works")
    await control.set_state(RemoteControlState.ACTIVE)
    await control.set_state(RemoteControlState.INACTIVE)
    ran = [json.loads(line) for line in (tmp_path / "ran").read_text().splitlines()]
    assert ran == [
        ["remote-control", "status"],
        ["remote-control", "start", "--session"],
        ["remote-control", "status"],
        ["remote-control", "stop"],
        ["remote-control", "status"],
    ]


async def test_a_late_program_is_ended_with_its_children(program, tmp_path) -> None:
    control = program("late")
    await control.status()
    pids = [int(pid) for pid in (tmp_path / "pids").read_text().split()]
    assert len(pids) == 2
    for _ in range(100):
        if not any(map(_runs, pids)):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the program or its child outlived the time limit")


def _runs(pid: int) -> bool:
    """Whether `pid` is alive; one that ended and waits to be collected is not."""
    seen = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(seen.stdout.strip()) and not seen.stdout.strip().startswith("Z")


def test_the_module_writes_no_log() -> None:
    """Nothing here may log: the only words worth logging are the ones that must not be."""
    tree = ast.parse(inspect.getsource(remote_control))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    imported = {
        alias.name if isinstance(node, ast.Import) else node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert "logging" not in imported and not {"print", "_LOG"} & names
