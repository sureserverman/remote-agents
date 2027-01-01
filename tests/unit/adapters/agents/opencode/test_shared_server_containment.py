"""Which processes the containment pass moves into the capped scope, and which it leaves."""

from __future__ import annotations

import json
from pathlib import Path

from remote_agents.adapters.agents.opencode.containment import (
    ProcessInfo,
    SharedServerContainment,
    is_shared_server,
)

_HOME = Path("/home/owner")
_PANE = "/user.slice/user-1000.slice/user@1000.service/app.slice/tmux-spawn-aaaa.scope"
_PANE_B = "/user.slice/user-1000.slice/user@1000.service/app.slice/tmux-spawn-bbbb.scope"
_SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/ra-opencode-shared-100.scope"
_OWN = "/user.slice/user-1000.slice/user@1000.service/app.slice/run-agent-own.scope"
_SERVICE = "/user.slice/user-1000.slice/user@1000.service/app.slice/remote-agents.service"


def _server(cgroup: str = _PANE, home: str = str(_HOME), started: int = 1000) -> ProcessInfo:
    return ProcessInfo(100, 50, ("/x/opencode.exe", "serve", "--service"), cgroup, home, started)


def _child(pid: int, ppid: int, cgroup: str = _PANE, started: int = 2000) -> ProcessInfo:
    return ProcessInfo(pid, ppid, ("bash",), cgroup, None, started)


def _detached(pid: int, cgroup: str = _PANE, started: int = 1500) -> ProcessInfo:
    return ProcessInfo(pid, 1, ("java",), cgroup, None, started)


def _pane_root(pid: int = 90, cgroup: str = _PANE, started: int = 500) -> ProcessInfo:
    return ProcessInfo(pid, 1, ("opencode",), cgroup, str(_HOME), started)


class _Calls:
    def __init__(self) -> None:
        self.argv: list[tuple[str, ...]] = []

    async def __call__(self, argv) -> None:
        self.argv.append(tuple(argv))


def test_only_the_owners_shared_server_matches() -> None:
    assert is_shared_server(_server(), _HOME)
    assert not is_shared_server(_server(home="/tmp/drill/home"), _HOME)
    standalone = ProcessInfo(
        100, 50, ("/x/opencode.exe", "serve", "--port", "0"), _PANE, str(_HOME), 1000
    )
    assert not is_shared_server(standalone, _HOME)
    client = ProcessInfo(100, 50, ("/x/opencode", "--session", "s"), _PANE, str(_HOME), 1000)
    assert not is_shared_server(client, _HOME)


async def test_a_server_outside_the_scope_is_moved_with_the_commands_beside_it() -> None:
    calls = _Calls()
    processes = (_server(), _child(101, 100), _child(102, 101), _child(103, 101, _OWN))
    containment = SharedServerContainment(_HOME, processes=lambda: processes, run=calls)

    await containment.run_once()

    (argv,) = calls.argv
    assert "StartTransientUnit" in argv and "ra-opencode-shared-100.scope" in argv
    at = argv.index("PIDs")
    assert argv[at + 1 : at + 6] == ("au", "3", "100", "101", "102"), (
        "a command an agent put in a scope of its own was pulled in"
    )
    for name, kind, value in (
        ("MemorySwapMax", "t", "0"),
        ("OOMPolicy", "s", "continue"),
        ("Delegate", "b", "true"),
    ):
        at = argv.index(name)
        assert argv[at + 1 : at + 3] == (kind, value), name


async def test_a_contained_server_is_left_alone_and_only_stragglers_follow() -> None:
    calls = _Calls()
    state = {"processes": (_server(), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once()
    calls.argv.clear()

    state["processes"] = (
        _server(_SCOPE),
        _child(101, 100, _SCOPE),
        _child(104, 101),  # forked in the old cgroup during the move
        _child(105, 101, _OWN),
    )
    await containment.run_once()

    (argv,) = calls.argv
    assert argv[-3:] == ("", "1", "104") and "AttachProcessesToUnit" in argv

    calls.argv.clear()
    state["processes"] = (_server(_SCOPE), _child(101, 100, _SCOPE), _child(104, 101, _SCOPE))
    await containment.run_once()
    assert calls.argv == []


async def test_a_detached_daemon_follows_its_server_out_of_a_managed_panes_scope() -> None:
    calls = _Calls()
    state = {"processes": (_pane_root(), _server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _detached(200, _PANE, started=1500),
    )
    await containment.run_once(managed_roots=(90,))

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-3:] == ("", "1", "200")


async def test_an_already_contained_server_keeps_its_origin_across_a_restart(tmp_path) -> None:
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    state = {"processes": (_pane_root(), _server(started=1000), _child(101, 100))}
    first = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, origin_file=origin_file
    )
    await first.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _detached(200, _PANE, started=1500),
    )
    restarted = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, origin_file=origin_file
    )
    await restarted.run_once(managed_roots=(90,))

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-3:] == ("", "1", "200")


async def test_an_already_contained_server_with_no_recorded_origin_adopts_one_scope(
    tmp_path,
) -> None:
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    state = {
        "processes": (
            _pane_root(),
            _server(_SCOPE, started=1000),
            _detached(200, _PANE, started=1500),
        )
    }
    containment = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, origin_file=origin_file
    )
    await containment.run_once(managed_roots=(90,))

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-3:] == ("", "1", "200")
    assert _PANE in origin_file.read_text()


async def test_a_reused_pid_different_start_does_not_inherit_the_origin(tmp_path) -> None:
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    state = {"processes": (_pane_root(), _server(started=1000))}
    first = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, origin_file=origin_file
    )
    await first.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(),
        _pane_root(pid=91, cgroup=_PANE_B),
        _server(_SCOPE, started=9000),
        _detached(200, _PANE, started=9500),
        _detached(201, _PANE_B, started=9600),
    )
    restarted = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, origin_file=origin_file
    )
    await restarted.run_once(managed_roots=(90, 91))

    assert calls.argv == []
    assert '"100"' not in origin_file.read_text()


async def test_an_adopted_origin_is_saved_even_when_the_attach_fails(tmp_path) -> None:
    origin_file = tmp_path / "origins.json"
    state = {
        "processes": (
            _pane_root(),
            _server(_SCOPE, started=1000),
            _detached(200, _PANE, started=1500),
        )
    }

    async def failing(argv) -> None:
        if "AttachProcessesToUnit" in argv:
            raise TimeoutError("attach timed out")

    first = SharedServerContainment(
        _HOME,
        processes=lambda: state["processes"],
        run=failing,
        origin_file=origin_file,
    )
    await first.run_once(managed_roots=(90,))
    assert _PANE in origin_file.read_text()

    calls = _Calls()
    state["processes"] = (
        _pane_root(),
        _pane_root(pid=91, cgroup=_PANE_B),
        _server(_SCOPE, started=1000),
        _detached(200, _PANE, started=1500),
        _detached(201, _PANE_B, started=1600),
    )
    restarted = SharedServerContainment(
        _HOME,
        processes=lambda: state["processes"],
        run=calls,
        origin_file=origin_file,
    )
    await restarted.run_once(managed_roots=(90, 91))

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-3:] == ("", "1", "200")


async def test_a_process_started_before_the_server_stays() -> None:
    calls = _Calls()
    state = {"processes": (_pane_root(), _server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _detached(200, _PANE, started=500),
    )
    await containment.run_once(managed_roots=(90,))

    assert calls.argv == []


async def test_a_pane_younger_than_the_server_is_never_its_origin(tmp_path) -> None:
    """BL-205: the client of a pane opened later was moved under the shared cap."""
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    processes = (
        _server(_SCOPE, started=1000),
        _pane_root(91, _PANE_B, started=3000),
        _child(92, 91, _PANE_B, started=3001),
        _detached(200, _PANE_B, started=3500),
    )
    containment = SharedServerContainment(
        _HOME, processes=lambda: processes, run=calls, origin_file=origin_file
    )

    await containment.run_once(managed_roots=(91,))

    assert calls.argv == []
    assert not origin_file.exists()


async def test_a_pane_with_nothing_but_its_own_processes_is_no_origin(tmp_path) -> None:
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    processes = (
        _pane_root(started=500),
        _child(92, 90, started=1500),
        _server(_SCOPE, started=1000),
    )
    containment = SharedServerContainment(
        _HOME, processes=lambda: processes, run=calls, origin_file=origin_file
    )

    await containment.run_once(managed_roots=(90,))

    assert calls.argv == []
    assert not origin_file.exists()


async def test_the_panes_own_processes_stay_when_detached_ones_are_swept() -> None:
    """The client that started the server, and what that client runs itself, are the pane's."""
    calls = _Calls()
    state = {"processes": (_pane_root(50), _server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once(managed_roots=(50,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(50),
        _child(51, 50, started=2000),
        _child(52, 51, started=2001),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _child(104, 101, started=2000),
        _detached(200, _PANE, started=1500),
    )
    await containment.run_once(managed_roots=(50,))

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-4:] == ("", "2", "104", "200")


async def test_a_wrong_origin_already_saved_is_dropped_and_not_followed(tmp_path) -> None:
    calls = _Calls()
    origin_file = tmp_path / "origins.json"
    origin_file.write_text(json.dumps({"100": {"started": 1000, "origin": _PANE_B}}))
    processes = (
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _pane_root(91, _PANE_B, started=3000),
        _child(92, 91, _PANE_B, started=3001),
        _detached(200, _PANE_B, started=3500),
    )
    containment = SharedServerContainment(
        _HOME, processes=lambda: processes, run=calls, origin_file=origin_file
    )

    await containment.run_once(managed_roots=(91,))

    assert calls.argv == []
    assert json.loads(origin_file.read_text()) == {}


async def test_a_straggler_goes_to_the_group_its_server_sits_in() -> None:
    """A scope divided into groups refuses a process at its root: "Device or resource busy"."""
    calls = _Calls()
    state = {"processes": (_server(), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once()
    calls.argv.clear()

    inside = f"{_SCOPE}/init.scope"
    state["processes"] = (_server(inside), _child(101, 100, inside), _child(104, 101))
    await containment.run_once()

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-3:] == ("/init.scope", "1", "104")


async def test_nothing_is_moved_from_the_services_own_group() -> None:
    calls = _Calls()
    state = {"processes": (_pane_root(cgroup=_SERVICE), _server(_SERVICE, started=1000))}
    containment = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, own_group=_SERVICE
    )
    await containment.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(cgroup=_SERVICE),
        _server(_SCOPE, started=1000),
        ProcessInfo(300, 1, ("/opt/bin/remote-agents",), _SERVICE, None, started=1500),
    )
    await containment.run_once(managed_roots=(90,))

    assert calls.argv == []


async def test_a_detached_process_in_an_unmanaged_origin_stays() -> None:
    calls = _Calls()
    state = {"processes": (_server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once()
    calls.argv.clear()

    state["processes"] = (
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _detached(200, _PANE, started=1500),
    )
    await containment.run_once()

    assert calls.argv == []


async def test_a_managed_root_outside_a_tmux_spawn_scope_does_not_widen_the_sweep() -> None:
    calls = _Calls()
    state = {"processes": (_pane_root(cgroup=_OWN), _server(_OWN, started=1000))}
    containment = SharedServerContainment(_HOME, processes=lambda: state["processes"], run=calls)
    await containment.run_once(managed_roots=(90,))
    calls.argv.clear()

    state["processes"] = (
        _pane_root(cgroup=_OWN),
        _server(_SCOPE, started=1000),
        _detached(200, _OWN, started=1500),
    )
    await containment.run_once(managed_roots=(90,))

    assert calls.argv == []


async def test_a_drill_server_in_a_private_home_is_never_touched() -> None:
    calls = _Calls()
    processes = (_server(home="/tmp/drill/home"),)
    await SharedServerContainment(_HOME, processes=lambda: processes, run=calls).run_once()
    assert calls.argv == []


async def test_a_move_that_never_lands_is_reported_once_and_retried_later(caplog) -> None:
    calls = _Calls()
    now = {"t": 0.0}
    processes = (_server(),)
    containment = SharedServerContainment(
        _HOME, processes=lambda: processes, run=calls, clock=lambda: now["t"]
    )

    await containment.run_once()
    assert len(calls.argv) == 1

    now["t"] = 5.0
    with caplog.at_level("WARNING"):
        await containment.run_once()
    assert len(calls.argv) == 1, "asked again while the first job may still be landing"
    assert not any("did not land" in record.message for record in caplog.records), (
        "reported as failed while the job may still be landing"
    )

    now["t"] = 20.0
    with caplog.at_level("WARNING"):
        await containment.run_once()
        await containment.run_once()
    assert len(calls.argv) == 1
    assert sum("did not land" in record.message for record in caplog.records) == 1

    now["t"] = 400.0
    await containment.run_once()
    assert len(calls.argv) == 2, "a failed move was never asked for again"


async def test_a_move_that_lands_late_still_brings_its_stragglers() -> None:
    calls = _Calls()
    now = {"t": 0.0}
    state = {"processes": (_server(), _child(101, 100))}
    containment = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=calls, clock=lambda: now["t"]
    )
    await containment.run_once()
    now["t"] = 20.0
    await containment.run_once()  # past the grace: reported as not landed

    state["processes"] = (_server(_SCOPE), _child(101, 100, _SCOPE), _child(104, 101))
    calls.argv.clear()
    await containment.run_once()

    (argv,) = calls.argv
    assert "AttachProcessesToUnit" in argv and argv[-1] == "104"


async def test_a_call_that_raises_waits_out_the_backoff() -> None:
    attempts: list[tuple[str, ...]] = []
    now = {"t": 0.0}

    async def broken(argv) -> None:
        attempts.append(tuple(argv))
        raise RuntimeError("Failed to connect to bus")

    processes = (_server(),)
    containment = SharedServerContainment(
        _HOME, processes=lambda: processes, run=broken, clock=lambda: now["t"]
    )
    for t in (0.0, 5.0, 20.0, 60.0):
        now["t"] = t
        try:
            await containment.run_once()
        except RuntimeError:
            pass

    assert len(attempts) == 1, "a failing call was retried every pass"


async def test_a_start_that_raised_is_reported_as_refused_with_its_error(caplog) -> None:
    attempts = 0
    now = {"t": 0.0}

    async def broken(argv) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("Failed to connect to bus")

    containment = SharedServerContainment(
        _HOME, processes=lambda: (_server(),), run=broken, clock=lambda: now["t"]
    )
    with caplog.at_level("WARNING"):
        await containment.run_once()

    assert attempts == 1
    assert any(
        "refused" in record.message and "Failed to connect to bus" in record.message
        for record in caplog.records
    )
    assert not any("did not land" in record.message for record in caplog.records)

    caplog.clear()
    now["t"] = 20.0
    with caplog.at_level("WARNING"):
        await containment.run_once()

    assert attempts == 1, "a refused start was retried inside its backoff"
    assert not any("did not land" in record.message for record in caplog.records), (
        "a refused start was later reported as a move that did not land"
    )

    now["t"] = 400.0
    with caplog.at_level("WARNING"):
        await containment.run_once()
    assert attempts == 2, "a refused start was never asked for again"


async def test_a_start_that_timed_out_is_reported_as_refused(caplog) -> None:
    attempts = 0
    now = {"t": 0.0}

    async def timed_out(argv) -> None:
        nonlocal attempts
        attempts += 1
        raise TimeoutError("busctl timed out")

    containment = SharedServerContainment(
        _HOME, processes=lambda: (_server(),), run=timed_out, clock=lambda: now["t"]
    )
    with caplog.at_level("WARNING"):
        await containment.run_once()

    assert attempts == 1
    assert any(
        "refused" in record.message and "timed out" in record.message for record in caplog.records
    )
    assert not any("did not land" in record.message for record in caplog.records)

    caplog.clear()
    now["t"] = 20.0
    with caplog.at_level("WARNING"):
        await containment.run_once()
    assert attempts == 1
    assert not any("did not land" in record.message for record in caplog.records)


async def test_a_straggler_attach_that_timed_out_is_backed_off(caplog) -> None:
    now = {"t": 0.0}
    attempts = 0

    async def run(argv) -> None:
        nonlocal attempts
        if "AttachProcessesToUnit" in argv:
            attempts += 1
            raise TimeoutError("busctl timed out")

    state = {"processes": (_pane_root(), _server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=run, clock=lambda: now["t"]
    )
    await containment.run_once(managed_roots=(90,))
    state["processes"] = (
        _pane_root(),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _child(104, 101),
    )
    now["t"] = 20.0
    with caplog.at_level("WARNING"):
        await containment.run_once(managed_roots=(90,))
    assert attempts == 1
    assert any("timed out" in record.message for record in caplog.records)

    caplog.clear()
    now["t"] = 25.0
    with caplog.at_level("WARNING"):
        await containment.run_once(managed_roots=(90,))
    assert attempts == 1
    assert not any("timed out" in record.message for record in caplog.records)


async def test_a_failing_straggler_attach_is_reported_once_and_retried_later(caplog) -> None:
    now = {"t": 0.0}
    attempts = 0

    async def run(argv) -> None:
        nonlocal attempts
        if "AttachProcessesToUnit" in argv:
            attempts += 1
            raise RuntimeError("Failed to attach: no such process")

    state = {"processes": (_pane_root(), _server(started=1000), _child(101, 100))}
    containment = SharedServerContainment(
        _HOME, processes=lambda: state["processes"], run=run, clock=lambda: now["t"]
    )
    await containment.run_once(managed_roots=(90,))
    state["processes"] = (
        _pane_root(),
        _server(_SCOPE, started=1000),
        _child(101, 100, _SCOPE),
        _child(104, 101),
    )

    now["t"] = 20.0
    with caplog.at_level("WARNING"):
        await containment.run_once(managed_roots=(90,))
    assert attempts == 1
    assert sum("Failed to attach" in record.message for record in caplog.records) == 1

    caplog.clear()
    now["t"] = 25.0
    with caplog.at_level("WARNING"):
        await containment.run_once(managed_roots=(90,))
    assert attempts == 1, "a failed straggler attach was retried before the retry time"
    assert not any("Failed to attach" in record.message for record in caplog.records)

    now["t"] = 321.0
    with caplog.at_level("WARNING"):
        await containment.run_once(managed_roots=(90,))
    assert attempts == 2, "a failed straggler attach was never retried"
    assert sum("Failed to attach" in record.message for record in caplog.records) == 1
