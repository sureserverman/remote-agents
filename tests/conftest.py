"""Pytest controls for explicitly selected, side-effect-contained live profile checks."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import live_network_gate
import pytest
from codex_home import reap_abandoned_homes

_TEST_SOCKET_PREFIX = "remote-agents-test-"

#: Set by the one session that owns the test sockets, and inherited by everything it starts.
#: A session that finds it set -- a pytest a test runs in a child -- neither reaps nor tears
#: down: its finish used to kill every test server a sibling xdist worker had started while
#: it ran, which was BL-100 (`tests/contract/test_nested_pytest_spares_sibling_servers.py`).
_SOCKET_OWNER_VARIABLE = "REMOTE_AGENTS_TEST_SOCKET_OWNER"


def _socket_directory() -> Path:
    """Resolve the directory tmux puts its sockets in, the same way tmux does."""
    return Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"


def _test_sockets() -> set[Path]:
    directory = _socket_directory()
    if not directory.is_dir():
        return set()
    return {path for path in directory.glob(f"{_TEST_SOCKET_PREFIX}*") if path.is_socket()}


def _server_answers(socket: Path) -> bool:
    """Whether a real tmux server is still behind this socket file.

    `has-session` with no target asks whether the server has any session at all, which is the
    cheapest question that distinguishes a live server from an abandoned socket file. A server
    that is up but empty is vanishingly unlikely here -- every test server is created by
    `new-session` -- and treating one as live is the conservative direction anyway.
    """
    return (
        subprocess.run(
            ["tmux", "-L", socket.name, "has-session"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def pytest_sessionstart(session: pytest.Session) -> None:
    """Reap sockets no server is behind, then record the rest as not ours to remove.

    The recording half is what keeps `pytest_sessionfinish` from touching a concurrent run's
    server or the operator's own; that rule is unchanged.

    The reaping half closes the leak it left open. `sessionfinish` only removes what *this* run
    created, so a run that crashes, is interrupted, or is killed never reaches it and abandons its
    sockets for good. They accumulated: 185 of them on this host by 2026-08-27, dating back to
    2026-08-05, two still holding a live server from runs whose `tmp_path` had long since gone.

    Only **dead** sockets are reaped, and that is what makes this safe rather than a heuristic
    about age. A socket with no server behind it cannot belong to a concurrent run -- a running
    suite's server answers `has-session` -- so removing one can disturb nothing. A live orphan is
    left alone precisely because "live" and "somebody else's" are indistinguishable from here.

    The prefix is the whole guard on blast radius: `remote-agents-test-` cannot match the bare
    `remote-agents` socket the operator's own server uses, because that name has no such prefix.

    **Only the owning session does either half.** An xdist worker, or a pytest a test runs in a
    child, inherits `_SOCKET_OWNER_VARIABLE` from the session that owns the sockets and leaves
    them to it. Without that, a child's `before` was taken mid-run, so its finish killed every
    test server a sibling worker had started since -- whichever real-tmux test was mid-flight
    lost its server, in any file (BL-100). Its start could also unlink a socket whose server was
    still coming up and did not yet answer `has-session`.
    """
    if hasattr(session.config, "workerinput") or os.environ.get(_SOCKET_OWNER_VARIABLE):
        return
    os.environ[_SOCKET_OWNER_VARIABLE] = str(os.getpid())
    session.config._remote_agents_owns_sockets = True
    for socket in _test_sockets():
        if not _server_answers(socket):
            socket.unlink(missing_ok=True)
    session.config._remote_agents_sockets_before = _test_sockets()
    # A Codex drill killed before its own `finally` leaves its home and its logged-in daemon
    # (BL-133). Reaped here, so once per run: workers and child pytests returned above.
    # `reap_abandoned_homes` spares a home whose recorded owner is alive. A failure here must not
    # stop the run, whose own teardown is already armed above.
    try:
        reap_abandoned_homes()
    except Exception as error:  # noqa: BLE001 - the sweep is best effort; the run is not
        sys.stderr.write(f"remote-agents: drill-home sweep failed, homes kept: {error!r}\n")


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Tear down the dedicated tmux servers this run started.

    Every generated socket names a real server, and a test that ends without killing one
    leaves it and its socket behind for good: thousands accumulated in /tmp before this
    existed. A candidate must be absent at session start and its server must attest this
    pytest's inherited owner marker. A concurrent run's later server is left alone too;
    a name prefix and creation time cannot establish ownership.

    **Not from an xdist worker.** A worker's `before` is taken when *it* starts, so a server a
    sibling worker created since then looks like this run's, and a worker that finishes first
    would kill one still in use. The controller starts before every worker and finishes after
    all of them, so its `before` is the true one; it, or a plain run, does the teardown.
    """
    if not getattr(session.config, "_remote_agents_owns_sockets", False):
        # A worker, or a child pytest: the owning session tears down (`pytest_sessionstart`).
        return
    before = getattr(session.config, "_remote_agents_sockets_before", set())
    for socket in _test_sockets() - before:
        # An independent run may have started a server after our snapshot too. The
        # server inherits its creating pytest's owner marker; age alone proves nothing.
        try:
            owner = subprocess.run(
                ["tmux", "-L", socket.name, "show-environment", "-g", _SOCKET_OWNER_VARIABLE],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue  # Unreadable ownership never authorizes teardown.
        if owner.returncode or owner.stdout.strip() != f"{_SOCKET_OWNER_VARIABLE}={os.getpid()}":
            continue
        subprocess.run(
            ["tmux", "-L", socket.name, "kill-server"],
            capture_output=True,
            check=False,
        )
        socket.unlink(missing_ok=True)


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


@pytest.fixture(autouse=True)
def _no_operator_grok_home(monkeypatch):
    """`GROK_HOME` moves the Grok hook path out of a test's home; a developer shell may set it."""
    monkeypatch.delenv("GROK_HOME", raising=False)
