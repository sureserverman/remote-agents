"""What `scripts/dev/reap_drill_leftovers.py` calls a leftover, over fake sockets and processes.

Its verdict stops processes on the owner's host, so most of these say what it must never list.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "reap_drill_leftovers.py"
_spec = importlib.util.spec_from_file_location("reap_drill_leftovers", _SCRIPT)
assert _spec is not None and _spec.loader is not None
reap = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = reap
_spec.loader.exec_module(reap)

Process = reap.Process
SERVICE = "/user.slice/app.slice/remote-agents.service"
PANE = "/user.slice/app.slice/tmux-spawn-aaaa.scope"
OTHER_PANE = "/user.slice/app.slice/tmux-spawn-bbbb.scope"
SYSTEMD = 2


def _process(pid: int, name: str = "sleep", **facts) -> Process:
    facts.setdefault("parent", SYSTEMD)
    facts.setdefault("started", float(pid))
    facts.setdefault("environment", {"HOME": "/home/owner"})
    facts.setdefault("folder", "/home/owner")
    facts.setdefault("group", PANE)
    return Process(pid=pid, name=name, **facts)


def _server(pid: int, path: str, **facts) -> Process:
    return _process(pid, "tmux: server", socket=Path("/sockets") / path, **facts)


#: What every host has: the user's systemd, and the live tmux server its panes hang from.
_HOST = (
    _process(SYSTEMD, "systemd", group="/user.slice/init.scope", parent=1),
    _server(3, "remote-agents", group=SERVICE),
)


def _open_pane() -> Process:
    """An agent still running in the pane the drills of these tests came from."""
    return _process(600, "claude", parent=3)


def _owned_by(pid: int) -> dict[str, str]:
    return {"HOME": "/home/owner", "REMOTE_AGENTS_TEST_SOCKET_OWNER": str(pid)}


def _pids(*processes: Process) -> set[int]:
    table = {process.pid: process for process in (*_HOST, *processes)}
    return {leftover.pid for leftover in reap.stray_processes(table)}


def test_a_test_server_whose_run_is_gone_is_a_leftover_with_everything_in_it() -> None:
    server = _server(500, "remote-agents-test-1", environment=_owned_by(400))
    agent = _process(501, "python", parent=500, group=OTHER_PANE)

    assert _pids(server, agent) == {500, 501}


def test_a_test_server_whose_run_is_alive_is_not() -> None:
    run = _process(400, "python")

    assert _pids(run, _server(500, "remote-agents-test-1", environment=_owned_by(400))) == set()


def test_a_pid_given_to_somebody_else_since_is_not_the_run() -> None:
    reused = _process(400, "firefox", started=9000.0)

    assert _pids(reused, _server(500, "remote-agents-test-1", environment=_owned_by(400))) == {500}


@pytest.mark.parametrize("name", ["remote-agents", "default"])
def test_the_live_socket_and_the_owners_default_one_are_never_listed(name: str) -> None:
    """Whatever else is true of them: the owner gone, the folder gone, a home under /tmp."""
    server = _server(
        500, name, environment=_owned_by(400) | {"HOME": "/tmp/x"}, folder="/tmp/x (deleted)"
    )

    assert _pids(server, _process(501, parent=500, folder="/tmp/x")) == set()


@pytest.mark.parametrize(
    "group", [SERVICE, f"{SERVICE}/child", "/user.slice/app.slice/ra-opencode-shared-7.scope"]
)
def test_nothing_the_service_owns_is_listed_nor_anything_started_from_it(group: str) -> None:
    """A name pattern alone must not decide: this one is named like a test's."""
    server = _server(500, "remote-agents-test-1", environment=_owned_by(400), group=group)
    pane = _process(501, "opencode", parent=500, arguments=("opencode", "serve"), group=OTHER_PANE,
                    environment={"HOME": "/tmp/x"}, folder="/tmp/x (deleted)")  # fmt: skip

    assert _pids(server, pane) == set()


def test_what_runs_under_the_live_server_is_spared_in_a_scope_of_its_own() -> None:
    live = _server(500, "remote-agents", group="/somewhere/else.scope")
    agent = _process(501, parent=500, group=OTHER_PANE)
    drill = _server(502, "remote-agents-test-1", parent=501, environment=_owned_by(400))

    assert _pids(live, agent, drill) == set()


def test_a_drill_server_nobody_marked_needs_its_pane_gone_and_temporary_work() -> None:
    drill = _server(500, "tui-smoke-1")
    pane = _process(501, parent=500, group=OTHER_PANE, environment={"HOME": "/tmp/smoke"})

    assert _pids(drill, pane) == {500, 501}
    assert _pids(drill, pane, _open_pane()) == set(), "the pane it came from is open"


def test_another_orphan_of_the_same_drill_does_not_hold_the_pane_open() -> None:
    drill = _server(500, "shape")
    pane = _process(501, parent=500, group=OTHER_PANE, folder="/tmp/drill/project")
    script = _process(502, "python3", folder="/tmp/drill")

    assert _pids(drill, pane, script) == {500, 501}


def test_a_server_the_owner_opened_for_real_work_is_not_a_drill() -> None:
    """Its terminal may be long closed. Nothing about it is temporary."""
    work = _server(500, "work")

    assert _pids(work, _process(501, "vim", parent=500, folder="/home/owner/dev")) == set()
    assert _pids(work) == set(), "nothing in it to tell by"


def test_a_server_that_names_its_drill_pid_goes_when_that_pid_does() -> None:
    server = _server(500, "ra-drill-400-limits")

    assert _pids(server) == {500}
    assert _pids(server, _process(400, "bash")) == set()


def test_an_unreadable_environment_lists_nothing() -> None:
    assert _pids(_server(500, "remote-agents-test-1", environment=None)) == set()
    assert (
        _pids(_process(500, "opencode", arguments=("opencode", "serve"), environment=None)) == set()
    )


def _opencode(home: str, **facts) -> Process:
    facts.setdefault("folder", "/tmp/drill/work (deleted)")
    return _process(
        500, "opencode", arguments=("/bin/opencode", "serve"), environment={"HOME": home}, **facts
    )


def test_an_opencode_server_is_a_leftover_only_with_a_temporary_home() -> None:
    assert _pids(_opencode("/tmp/drill")) == {500}
    assert _pids(_opencode("/home/owner")) == set()
    assert _pids(_opencode("/tmpfiles/drill")) == set()


def test_an_opencode_server_a_running_drill_uses_is_not() -> None:
    drill = _process(400, "python")

    assert _pids(_opencode("/tmp/drill", parent=400), drill) == set(), "its drill waits for it"
    kept = _opencode("/tmp/drill", folder="/tmp/drill/work")
    assert _pids(kept, _open_pane()) == set(), "started from a pane that is open"


def test_any_other_process_with_a_temporary_home_is_nobodys_business() -> None:
    assert _pids(_process(500, "python", environment={"HOME": "/tmp/x"}, folder="/tmp/x")) == set()


# --- sockets ---------------------------------------------------------------------------------


def _dead_socket(path: Path, age: float) -> Path:
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(os.fspath(path))
    os.utime(path, (1000 - age, 1000 - age))
    return path


@pytest.fixture
def sockets(tmp_path_factory: pytest.TempPathFactory) -> Path:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ra-reap-", dir="/tmp") as folder:  # short enough
        yield Path(folder)


def test_a_socket_nobody_listens_on_is_a_leftover_after_a_minute(sockets: Path) -> None:
    old = _dead_socket(sockets / "tui-smoke-1", age=61)
    _dead_socket(sockets / "starting", age=59)

    assert reap.dead_sockets(sockets, now=1000) == [old]


def test_a_socket_somebody_listens_on_is_not(sockets: Path) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(os.fspath(sockets / "answering"))
        listener.listen()
        os.utime(sockets / "answering", (0, 0))

        assert reap.dead_sockets(sockets, now=1000) == []


def test_the_protected_names_links_and_plain_files_are_left(sockets: Path) -> None:
    for name in ("remote-agents", "default"):
        _dead_socket(sockets / name, age=500)
    (sockets / "note").write_text("not a socket")
    (sockets / "link").symlink_to(sockets / "default")

    assert reap.dead_sockets(sockets, now=1000) == []


def test_a_missing_socket_folder_holds_nothing(tmp_path: Path) -> None:
    assert reap.dead_sockets(tmp_path / "absent", now=1000) == []


# --- the process table -----------------------------------------------------------------------


def _fake_proc(root: Path, pid: int, *, environment: bytes | None) -> None:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    fields = ["S", "1", *["0"] * 17, "12345", *["0"] * 5]
    (folder / "stat").write_text(f"{pid} (tmux: server) {' '.join(fields)}\n")
    (folder / "cmdline").write_bytes(b"tmux\0-L\0x\0")
    (folder / "cgroup").write_text("1:net_cls:/\n0::/user.slice/a.scope\n")
    (folder / "fd").mkdir()
    (folder / "cwd").symlink_to("/somewhere")
    if environment is not None:
        (folder / "environ").write_bytes(environment)


def test_the_table_is_read_by_pid_and_keeps_what_it_could_not_read(tmp_path: Path) -> None:
    _fake_proc(tmp_path, 7, environment=b"HOME=/tmp/x\0A=b=c\0")
    _fake_proc(tmp_path, 8, environment=None)
    (tmp_path / "self").mkdir()
    (tmp_path / "9").mkdir()  # gone between the listing and the read

    table = reap.read_processes(tmp_path)

    assert set(table) == {7, 8}
    assert table[7].name == "tmux: server" and table[7].parent == 1
    assert table[7].started == 12345 and table[7].group == "/user.slice/a.scope"
    assert table[7].environment == {"HOME": "/tmp/x", "A": "b=c"}
    assert table[8].environment is None


# --- the command -----------------------------------------------------------------------------


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, sockets: Path):
    """A host with one stray server and one dead socket; what is signalled is only noted."""
    dead = _dead_socket(sockets / "tui-smoke-1", age=500)
    stray = _server(500, "remote-agents-test-1", environment=_owned_by(400))
    table = {500: stray}
    signalled: list[int] = []

    def end(process: Process) -> bool:
        signalled.append(process.pid)
        table.pop(process.pid, None)
        return True

    monkeypatch.setattr(reap, "read_processes", lambda: dict(table))
    monkeypatch.setattr(reap, "socket_folder", lambda: sockets)
    monkeypatch.setattr(reap, "end", end)
    monkeypatch.setattr(reap, "TEMPORARY_TREES", (sockets / "tree",))
    return dead, table, signalled


@pytest.mark.parametrize("flags", [[], ["--check"]])
def test_without_apply_nothing_is_stopped_or_deleted(host, flags, capsys) -> None:
    dead, table, signalled = host

    assert reap.main(flags) == (1 if flags else 0)

    assert dead.exists() and signalled == [] and 500 in table
    said = capsys.readouterr().out
    assert "500" in said and "tui-smoke-1" in said


def test_apply_removes_what_was_listed_and_then_there_is_nothing(host, capsys) -> None:
    dead, _, signalled = host

    assert reap.main(["--apply"]) == 0
    assert signalled == [500] and not dead.exists()

    capsys.readouterr()
    assert reap.main(["--check"]) == 0
    assert capsys.readouterr().out.strip() == "nothing to reap"


def test_the_temporary_trees_are_listed_on_request_and_never_deleted(host, capsys) -> None:
    dead, _, _ = host
    tree = dead.parent / "tree"
    tree.mkdir()
    reap.main(["--apply"])
    assert reap.main(["--check"]) == 0, "not asked about"

    assert reap.main(["--check", "--temp-trees"]) == 1
    assert str(tree) in capsys.readouterr().out
    reap.main(["--apply", "--temp-trees"])
    assert tree.is_dir()


def test_a_process_that_changed_hands_is_not_signalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pid is read again at the moment of the signal."""
    sent: list[int] = []
    monkeypatch.setattr(reap.os, "kill", lambda pid, _signal: sent.append(pid))
    monkeypatch.setattr(reap, "read_process", lambda pid: _process(pid, "firefox", started=9.0))

    assert reap.end(_server(500, "remote-agents-test-1")) is True
    assert sent == []
