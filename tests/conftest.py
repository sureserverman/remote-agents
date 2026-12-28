"""Pytest controls for explicitly selected, side-effect-contained live profile checks."""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import pwd
import socket as unix_socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import live_network_gate
import owned_sockets
import pytest
from codex_home import reap_abandoned_homes

#: The servers a test may start: its own, and those the product and the drill helper name. One of
#: these that names no test run -- the owner's own drill -- is left alone.
_SERVER_PREFIXES = (owned_sockets.PREFIX, "ra-screen-check-", "ra-drill-")

#: Set by the one session that owns the test sockets, and inherited by everything it starts.
#: A session that finds it set -- a pytest a test runs in a child -- neither reaps nor tears
#: down: its finish used to kill every test server a sibling xdist worker had started while
#: it ran, which was BL-100 (`tests/contract/test_nested_pytest_spares_sibling_servers.py`).
_SOCKET_OWNER_VARIABLE = owned_sockets.OWNER_VARIABLE


def _socket_directory() -> Path:
    """Resolve the directory tmux puts its sockets in, the same way tmux does."""
    return Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"


def _test_sockets() -> set[Path]:
    directory = _socket_directory()
    if not directory.is_dir():
        return set()
    return {
        path
        for path in directory.iterdir()
        if path.name.startswith(_SERVER_PREFIXES) and path.is_socket()
    }


def _owner(path: Path) -> owned_sockets.Owner | None:
    """Whose server this is: by its name, or else by asking it."""
    if (named := owned_sockets.owner_of(path.name)) is not None:
        return named
    said = _tmux(path, "show-environment", "-g", _SOCKET_OWNER_VARIABLE)
    return owned_sockets.owner_of(path.name, said.strip().partition("=")[2])


def _tmux(path: Path, *command: str) -> str:
    """What the server answers, or nothing: a hung or dead one must not stop the run."""
    try:
        return subprocess.run(
            ["tmux", "-L", path.name, *command],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _end_server(path: Path) -> None:
    _tmux(path, "kill-server")
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _reap_abandoned_socket(path: Path) -> None:
    """Keep new sockets through tmux startup, and require a refused connection to reap."""
    try:
        original = path.stat()
        if time.time() - original.st_mtime < 60:
            return  # bind precedes listen. No session can answer yet.
        with unix_socket.socket(unix_socket.AF_UNIX) as probe:
            probe.setblocking(False)
            try:
                probe.connect(os.fspath(path))
            except ConnectionRefusedError:
                if os.path.samestat(original, path.stat()):
                    path.unlink(missing_ok=True)
    except OSError:
        # A disappearing socket, busy listener or unreadable path is not proof of death.
        return


@pytest.fixture(scope="session", autouse=True)
def _pi_never_opens_the_owners_folder(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Composing the service asks each installed agent for its version, and Pi 0.85.1 takes a lock
    file in its agent folder to answer. A test that means another folder names it itself."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PI_CODING_AGENT_DIR", str(tmp_path_factory.mktemp("pi-agent")))
        yield


def pytest_sessionstart(session: pytest.Session) -> None:
    """Claim the test sockets, and clear what earlier runs left.

    A server whose owning run is gone is ended: a killed run reaches no session finish, and its
    servers used to stay until somebody stopped them by hand. A server that names no owner, or
    whose owner cannot be told from here, is left alone. A socket no server answers on goes too.

    The prefixes are the guard on blast radius: none can match the bare `remote-agents`
    socket the operator's own server uses.

    **Only the owning session does either half.** An xdist worker, or a pytest a test runs in a
    child, inherits `_SOCKET_OWNER_VARIABLE` from the session that owns the sockets and leaves
    them to it (BL-100). Its start could also unlink a socket whose server was still coming up
    and did not yet answer `has-session`.
    """
    if hasattr(session.config, "workerinput") or os.environ.get(_SOCKET_OWNER_VARIABLE):
        return
    os.environ[_SOCKET_OWNER_VARIABLE] = str(owned_sockets.this_process())
    session.config._remote_agents_owns_sockets = True
    for socket in _test_sockets():
        _reap_abandoned_socket(socket)
        if socket.exists() and (owner := _owner(socket)) and owned_sockets.is_gone(owner):
            _end_server(socket)
    # A Codex drill killed before its own `finally` leaves its home and its logged-in daemon
    # (BL-133). Reaped here, so once per run: workers and child pytests returned above.
    # `reap_abandoned_homes` spares a home whose recorded owner is alive. A failure here must not
    # stop the run, whose own teardown is already armed above.
    try:
        reap_abandoned_homes()
    except Exception as error:  # noqa: BLE001 - the sweep is best effort; the run is not
        sys.stderr.write(f"remote-agents: drill-home sweep failed, homes kept: {error!r}\n")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Tear down the dedicated tmux servers this run started, and their socket files.

    tmux never removes its socket, so a test that ends its own server still leaves the file:
    thousands accumulated in /tmp before this existed. Only what names this run as its owner is
    touched; a concurrent run's server is left alone, whenever it was started.

    **Not from an xdist worker, nor a child pytest.** Those inherit this run's ownership, so
    whichever finished first would end servers the others are still using.
    """
    if not getattr(session.config, "_remote_agents_owns_sockets", False):
        return
    mine = owned_sockets.this_process()
    for socket in _test_sockets():
        if _owner(socket) == mine:
            _end_server(socket)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("remote-agents")
    group.addoption(
        "--profile",
        action="append",
        default=[],
        metavar="PROFILE_ID",
        help="run the selected opt-in live profile qualification (repeatable)",
    )


def pytest_configure(config: pytest.Config) -> None:
    # **No test speaks for the pane it runs in.** Run from a managed pane, the suite inherits
    # that pane's `REMOTE_AGENTS_SESSION_ID`, and every agent a live test launches inherits it
    # in turn: its hook then marks the *pane's* session as mid-turn and, never ending, holds it
    # busy for good (2026-10-08: a rollover against that pane failed `predecessor-not-idle`).
    # Removed for the whole run; a test that needs one sets it explicitly.
    os.environ.pop("REMOTE_AGENTS_SESSION_ID", None)
    # **Nor does any test inherit the pane's tmux server.** Run from a pane of the owner's
    # console, `$TMUX` names `remote-agents`, and since DEC-144 a surface composed in a test
    # builds on the server `$TMUX` names: `local_context` would classify as console-hosted
    # and run `ensure` and the start-time repair on the owner's real console. Removed for
    # the whole run, with `TMUX_PANE`; a test that needs one names a `remote-agents-test-`
    # server itself, and every pane a test server starts gets its own from tmux.
    os.environ.pop("TMUX", None)
    os.environ.pop("TMUX_PANE", None)
    config.addinivalue_line(
        "markers", "live_profile: opt-in qualification using a generated dedicated tmux socket"
    )
    config.addinivalue_line(
        "markers", "live_telegram: opt-in check against the configured private Telegram bot"
    )
    config.addinivalue_line(
        "markers", "live_acceptance: opt-in audit of owner-driven Telegram lifecycle traces"
    )
    config.addinivalue_line(
        "markers",
        "live_network: opt-in read of a provider's own server with the owner's own login; "
        "runs only when `-m` names it",
    )
    # **What a hosted CI runner cannot do, as a named set rather than an absence.**
    #
    # The meaning is narrow and deliberate: this marks a test whose blocker is a real
    # **login session**. A GitHub runner has no console login, so the `gui/<uid>` domain a
    # LaunchAgent bootstraps into does not exist there -- not "is empty", does not exist -- and
    # no amount of runner configuration creates one. That is the whole population.
    #
    # It is NOT the tree of `REMOTE_AGENTS_LIVE_ACCEPTANCE` tests. Those are held back by
    # credentials and by real agent CLIs, which a runner could in principle be given; they
    # already announce themselves with `BLOCKED:` skips, and folding them in here would make
    # this marker mean "does not run in CI", which is a description of a symptom rather than a
    # reason. A marker that means two things is a marker that can absorb a third, and the third
    # is always a test that started failing.
    config.addinivalue_line(
        "markers",
        "requires_session: needs a real login session (launchd's gui/<uid>), which no hosted "
        "CI runner has; excluded by name from the CI matrix so a green badge does not claim it",
    )
    # **A third named set, and the opposite case** (BL-049, DEC-059). These tests need a `node`
    # runtime and skip without one. CI runs them -- it asserts `node --version` first -- so the
    # marker excludes nothing there; it makes the set a developer machine may skip enumerable
    # with `--collect-only -m requires_node` instead of discoverable only by running it.
    config.addinivalue_line(
        "markers",
        "requires_node: needs a `node` runtime and skips without one; CI asserts node and runs "
        "these, so the marker names the set rather than excluding it",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep `live_network` tests out of every run that did not ask for them by name.

    A marker alone selects nothing out: the plain suite would send the owner's login to a
    provider's server on every run, and CI would try to. So these run only when the `-m`
    expression asks for the marker (`live_network_gate.asked_for`), and otherwise skip saying
    how to run them.
    """
    if live_network_gate.asked_for(config.getoption("markexpr", "")):
        return
    skip = pytest.mark.skip(reason="opt-in: run with `-m live_network`")
    for item in items:
        if item.get_closest_marker(live_network_gate.MARKER) is not None:
            item.add_marker(skip)


@pytest.fixture
def codex_home_scans_alone() -> Iterator[None]:
    """One test at a time on this host among those that retire or reap a Codex home.

    That scan reads every process of this user and refuses after two seconds of one it cannot
    read. Some tests start such a process, so beside another xdist worker, or another checkout's
    run, a home was kept that should have gone. The lock is on the home folder: it leaves no file,
    and nothing else waits for it, as systemd-tmpfiles would for one on /tmp.
    """
    held = os.open(pwd.getpwuid(os.getuid()).pw_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield
    finally:
        os.close(held)


@pytest.fixture(autouse=True)
def _logging_levels_put_back() -> Iterator[None]:
    """`serve` sets the levels of a whole process, and a worker runs many tests in one.

    Without this a test that runs `serve` leaves `remote_agents` at INFO, and a later one that
    reads a debug line finds none, in whatever order the workers happen to deal them.
    """
    loggers = [logging.getLogger(), logging.getLogger("remote_agents")]
    levels = [logger.level for logger in loggers]
    yield
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


@pytest.fixture(autouse=True)
def _no_operator_grok_home(monkeypatch):
    """`GROK_HOME` moves the Grok hook path out of a test's home; a developer shell may set it."""
    monkeypatch.delenv("GROK_HOME", raising=False)


@pytest.fixture(autouse=True, scope="session")
def _declared_programs():
    """Declare the production program table (BL-154), as each composition root does before a
    surface draws: the views and launch lists read it, and a test of them is handed nothing
    else. A test that needs another table passes one where the code takes it."""
    from remote_agents.adapters.agents.registry import program_table
    from remote_agents.domain.cli_generation import declare_programs

    declare_programs(program_table())
