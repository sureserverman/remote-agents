"""What `scripts/dev/reap_drill_leftovers.py` calls a leftover, over fake sockets and processes.

Its verdict stops processes on the owner's host, so most of these say what it must never list.
"""

from __future__ import annotations

import importlib.util
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from owned_sockets import OWNER_VARIABLE, PREFIX, Owner, is_gone, namespace, started_at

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
    facts.setdefault("started", pid)
    facts.setdefault("environment", {"HOME": "/home/owner"})
    facts.setdefault("folder", "/home/owner")
    facts.setdefault("group", PANE)
    facts.setdefault("namespace", namespace())
    return Process(pid=pid, name=name, **facts)


def _server(pid: int, path: str, **facts) -> Process:
    return _process(pid, "tmux: server", socket=Path("/sockets") / path, **facts)


#: What every host has: the user's systemd, and the live tmux server its panes hang from.
_HOST = (
    _process(SYSTEMD, "systemd", group="/user.slice/init.scope", parent=1),
    _server(3, "remote-agents", group=SERVICE),
)


def _owned_by(pid: int) -> dict[str, str]:
    return {"HOME": "/home/owner", OWNER_VARIABLE: str(Owner(pid, pid, namespace()))}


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


def test_the_owner_in_a_servers_name_counts_as_the_one_it_inherited_does() -> None:
    named = _server(500, f"{PREFIX}{Owner(400, 400, namespace())}-fkey-1234abcd")

    assert _pids(named) == {500}
    assert _pids(named, _process(400, "python")) == set()


def test_a_run_in_another_pid_namespace_is_never_called_gone() -> None:
    """Codex runs the suite in a sandbox that shares /tmp: from here its pid means nothing."""
    sandboxed = {"HOME": "/home/owner", OWNER_VARIABLE: str(Owner(400, 400, namespace() + 1))}

    assert _pids(_server(500, "remote-agents-test-1", environment=sandboxed)) == set()


def test_an_owner_that_cannot_be_looked_up_is_not_called_gone() -> None:
    def fails(_pid: int) -> int | None:
        raise PermissionError

    assert is_gone(Owner(400, 400, namespace()), lambda _pid: None)
    assert not is_gone(Owner(400, 400, namespace()), fails)


def _stat(proc: Path, pid: str) -> Path:
    (proc / pid).mkdir(parents=True)
    (proc / pid / "stat").write_text(f"{pid} (a) b) S 1 " + " ".join(map(str, range(5, 53))))
    return proc / pid / "stat"


def test_a_start_time_the_system_will_not_give_is_an_error_and_no_process_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stat(tmp_path, "self")
    kept = _stat(tmp_path, "400")
    assert started_at(400, tmp_path) == 22
    assert started_at(401, tmp_path) is None

    whole = Path.read_text

    def refused(path: Path, *args, **kwargs) -> str:
        if path == kept:
            raise PermissionError(path)
        return whole(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refused)
    with pytest.raises(PermissionError):
        started_at(400, tmp_path)


@pytest.mark.parametrize(
    ("status", "out", "err", "shown"),
    [
        (0, "Mon Dec 22 09:00:00 2026\n", "", 1797930000),
        (1, "", "", None),
        (1, "", "ps: cannot read the process table\n", subprocess.CalledProcessError),
        (2, "", "", subprocess.CalledProcessError),
        (0, "", "", ValueError),
    ],
)
def test_where_there_is_no_proc_only_a_plain_no_from_ps_means_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status, out, err, shown
) -> None:
    answer = subprocess.CompletedProcess(["ps"], status, out, err)
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: answer)

    if isinstance(shown, type):
        with pytest.raises(shown):
            started_at(400, tmp_path)
    else:
        assert started_at(400, tmp_path) == shown


def test_a_process_that_cannot_be_read_stops_the_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Left out of the table, a live run would look gone, and its servers would be listed."""
    stat = _stat(tmp_path, "400")
    assert reap.read_process(401, tmp_path) is None

    def broken(path: Path, *_args, **_kwargs) -> str:
        assert path == stat
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(Path, "read_text", broken)
    with pytest.raises(OSError, match="Input/output"):
        reap.read_process(400, tmp_path)


def test_a_pid_given_to_somebody_else_since_is_not_the_run() -> None:
    reused = _process(400, "firefox", started=9000)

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


def test_what_the_service_owns_under_a_stray_server_is_spared_alone() -> None:
    server = _server(500, "remote-agents-test-1", environment=_owned_by(400))

    assert _pids(server, _process(501, parent=500, group=SERVICE)) == {500}


def test_without_control_groups_nothing_is_listed() -> None:
    """Without one there is no telling the service's own from the rest."""
    assert (
        _pids(_server(500, "remote-agents-test-1", environment=_owned_by(400), group="")) == set()
    )


@pytest.mark.parametrize("name", ["work", "tui-smoke-1", "remote-agents-test-1"])
def test_a_server_that_names_no_owner_is_never_listed(name: str) -> None:
    """The owner may have closed the terminal it came from, and works in /tmp like a drill."""
    server = _server(500, name, folder="/tmp/x (deleted)")
    pane = _process(
        501, parent=500, group=OTHER_PANE, folder="/tmp/x", environment={"HOME": "/tmp"}
    )

    assert _pids(server, pane) == set()


def test_a_server_that_names_its_drill_pid_goes_when_that_pid_does() -> None:
    server = _server(500, "ra-drill-400-limits")

    assert _pids(server) == {500}
    assert _pids(server, _process(400, "bash")) == set()
    assert _pids(server, _process(400, "firefox", started=9000)) == {500}, "the pid used again"


def test_an_unreadable_environment_lists_nothing() -> None:
    assert _pids(_server(500, "ra-drill-400-limits", environment=None)) == set()


_DRILL = {"RA_DRILL_SOCKET": "ra-drill-400-limits"}


@pytest.mark.parametrize("marks", [_DRILL, _owned_by(400)], ids=["drill", "test-run"])
def test_a_process_a_gone_drill_or_run_left_without_its_server_is_a_leftover(marks) -> None:
    """Seen on this host: a drill's command that ignored the stop ran on, and nothing listed it."""
    left = _process(500, "bash", environment={"HOME": "/home/owner"} | marks)
    below = _process(501, "sleep", parent=500, environment=left.environment)

    assert _pids(left, below) == {500, 501}
    assert _pids(left, below, _process(400, "bash")) == set(), "its drill still runs"


def test_a_marked_process_that_somebody_still_waits_for_is_not() -> None:
    shell = _process(300, "zsh")

    assert _pids(shell, _process(500, "bash", parent=300, environment=_DRILL)) == set()


def test_a_server_opened_from_a_drill_under_another_name_is_not_nor_what_runs_in_it() -> None:
    """It may be the owner's own by now: the mark is only what it was started from."""
    server = _server(500, "work", environment=_DRILL)

    assert _pids(server, _process(501, "claude", parent=500, environment=_DRILL)) == set()


def test_what_accepts_connections_may_be_shared_since_whoever_started_it() -> None:
    """A key agent, a Codex app server: the owner's sessions use the one that is there."""
    marked = {"HOME": "/home/owner"} | _DRILL
    shared = _process(500, "gpg-agent", environment=marked, serves=True)
    worker = _process(501, "node", parent=500, environment=marked)
    assert _pids(shared, worker) == set()

    left = _process(400 + 90, "bash", environment=marked)
    held = _process(500, "codex", parent=490, environment=marked, serves=True)
    assert _pids(left, held, worker) == set(), "nor what it runs under, which would end it"

    bot = _process(500, "python", environment=marked, arguments=("remote-agents", "serve"))
    assert _pids(bot) == {500}, "a drill's own bot, which accepts none"


def test_what_serves_inside_a_leftover_server_goes_with_it() -> None:
    server = _server(500, "ra-drill-400-limits", serves=True)

    pane = _process(501, "bash", parent=500)

    agents = _process(502, "opencode", parent=501, serves=True)

    assert _pids(server, pane, agents) == {500, 501, 502}


def test_a_drill_inside_a_sandbox_is_never_called_gone() -> None:
    """The pid in its name is one of the sandbox's own."""
    inside = {"namespace": namespace() + 1}

    assert _pids(_server(500, "ra-drill-400-limits", **inside)) == set()
    assert _pids(_process(500, "bash", environment=_DRILL, **inside)) == set()


def _opencode(home: str, **facts) -> Process:
    facts.setdefault("folder", "/tmp/drill/work (deleted)")
    return _process(
        500, "opencode", arguments=("/bin/opencode", "serve"), environment={"HOME": home}, **facts
    )


def test_an_opencode_server_is_a_leftover_only_with_a_temporary_home() -> None:
    assert _pids(_opencode("/tmp/drill")) == {500}
    assert _pids(_opencode("/home/owner")) == set()
    assert _pids(_opencode("/tmpfiles/drill")) == set()


def test_an_opencode_server_somebody_may_still_use_is_not() -> None:
    drill = _process(400, "python")

    assert _pids(_opencode("/tmp/drill", parent=400), drill) == set(), "its drill waits for it"
    assert _pids(_opencode("/tmp/drill", folder="/tmp/drill/work")) == set(), "its folder is there"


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
    os.utime(sockets / "note", (0, 0))
    (sockets / "link").symlink_to(sockets / "default")

    assert reap.dead_sockets(sockets, now=1000) == []


def test_a_missing_socket_folder_holds_nothing(tmp_path: Path) -> None:
    assert reap.dead_sockets(tmp_path / "absent", now=1000) == []


# --- the process table -----------------------------------------------------------------------


def _fake_proc(root: Path, pid: int, *, environment: bytes | None, state: str = "S") -> None:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    fields = [state, "1", *["0"] * 17, "12345", *["0"] * 5]
    (folder / "stat").write_text(f"{pid} (tmux: server) {' '.join(fields)}\n")
    (folder / "cmdline").write_bytes(b"tmux\0-L\0x\0")
    (folder / "cgroup").write_text("1:net_cls:/\n0::/user.slice/a.scope\n")
    (folder / "fd").mkdir()
    (folder / "fd" / "3").symlink_to("/dev/null")
    (folder / "fd" / "4").symlink_to(f"socket:[{pid}00]")
    (folder / "fd" / "5").symlink_to(f"socket:[{pid}01]")
    (folder / "cwd").symlink_to("/somewhere")
    if environment is not None:
        (folder / "environ").write_bytes(environment)


def test_the_table_is_read_by_pid_and_keeps_what_it_could_not_read(tmp_path: Path) -> None:
    _fake_proc(tmp_path, 7, environment=b"HOME=/tmp/x\0A=b=c\0")
    _fake_proc(tmp_path, 8, environment=None)
    _fake_proc(tmp_path, 6, environment=b"", state="Z")
    (tmp_path / "net").mkdir()
    (tmp_path / "net" / "unix").write_text(
        "Num RefCount Protocol Flags Type St Inode Path\n"
        "0: 00000003 00000000 00000000 0001 03 700 /tmp/tmux-1/a-client\n"
        "0: 00000002 00000000 00010000 0001 01 701 /tmp/tmux-1/a name\n"
    )
    (tmp_path / "self").mkdir()
    (tmp_path / "9").mkdir()  # gone between the listing and the read

    table = reap.read_processes(tmp_path)

    assert set(table) == {7, 8}
    assert table[7].name == "tmux: server" and table[7].parent == 1
    assert table[7].started == 12345 and table[7].group == "/user.slice/a.scope"
    assert table[7].environment == {"HOME": "/tmp/x", "A": "b=c"}
    assert table[7].socket == Path("/tmp/tmux-1/a name"), "the one it listens on"
    assert table[8].environment is None and table[8].socket is None
    assert table[7].serves and not table[8].serves
    assert reap._listening_paths(tmp_path) == {"701": Path("/tmp/tmux-1/a name")}


def test_whether_a_process_accepts_connections_is_read_for_tcp_too(tmp_path: Path) -> None:
    for pid in (7, 8, 9):
        _fake_proc(tmp_path, pid, environment=b"")
    (tmp_path / "net").mkdir()
    row = "  0: 0100007F:1F90 00000000:0000 {} 00000000:00000000 00:00000000 00000000 1000 0 {} 1\n"
    (tmp_path / "net" / "tcp6").write_text("  sl ...\n" + row.format("0A", 701))
    (tmp_path / "net" / "tcp").write_text("  sl ...\n" + row.format("01", 801))
    for entry in (tmp_path / "9" / "fd").iterdir():
        entry.unlink()
    (tmp_path / "9" / "fd").rmdir()

    table = reap.read_processes(tmp_path)

    assert table[7].serves
    assert not table[8].serves, "a connection it made is not one it accepts"
    assert table[9].serves, "what cannot be read is not called unshared"


@pytest.mark.parametrize("table", ["unix", "tcp"])
def test_a_socket_table_that_cannot_be_read_stops_the_tool(tmp_path: Path, table: str) -> None:
    """Without it everything would look like it accepts nothing."""
    _fake_proc(tmp_path, 7, environment=b"")
    (tmp_path / "net" / table).mkdir(parents=True)  # opens as no file does

    with pytest.raises(IsADirectoryError):
        reap.read_processes(tmp_path)


def test_an_unreadable_control_group_keeps_the_process_in_the_table(tmp_path: Path) -> None:
    """It may be somebody's owner: dropped, it would look gone."""
    _fake_proc(tmp_path, 7, environment=b"")
    (tmp_path / "7" / "cgroup").unlink()

    assert reap.read_processes(tmp_path)[7].group == ""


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
    monkeypatch.setattr(reap, "read_process", lambda pid: _process(pid, "firefox", started=9))

    assert reap.end(_server(500, "remote-agents-test-1")) is True
    assert sent == []


def test_a_name_opened_again_while_others_were_stopped_keeps_its_socket(
    host, sockets: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bound and not yet listening, it refuses a connection exactly as a dead one does."""
    dead, table, _ = host

    def end(process: Process) -> bool:
        dead.unlink()
        _dead_socket(dead, age=0)
        table.clear()
        return True

    monkeypatch.setattr(reap, "end", end)

    assert reap.main(["--apply"]) == 0
    assert dead.exists()


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="reads /proc")
@pytest.mark.parametrize("deaf", [False, True])
def test_end_stops_a_real_process_and_insists(deaf: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reap, "_STOP_SECONDS", 0.5)
    deafness = "signal.signal(signal.SIGTERM, signal.SIG_IGN);" if deaf else ""
    code = f"import signal, time; {deafness} print(flush=True); time.sleep(60)"
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) as child:
        assert child.stdout is not None
        child.stdout.readline()
        process = reap.read_process(child.pid)

        assert reap.end(process) is True
        assert child.wait(5) == -(signal.SIGKILL if deaf else signal.SIGTERM)


def test_a_process_it_may_not_stop_is_reported_and_the_rest_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_pid: int, _signal: int) -> None:
        raise PermissionError

    stray = _server(500, "remote-agents-test-1")
    monkeypatch.setattr(reap.os, "kill", refuse)
    monkeypatch.setattr(reap, "read_process", lambda _pid: stray)

    assert reap.end(stray) is False
