"""Teardown stops the server a launch started, and only that one.

The launch side needs tmux; the stop side does not, so this pins what is checkable without a
pane: cleanup and force-stop tell the owned server to stop, a session that never had one is a
no-op, and the registry offers a server only for the generation this adapter can serve.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.registry import profile_servers
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.ports.agent_server import AgentServerAddress, ServerHold
from remote_agents.ports.terminal import (
    OWNERSHIP_LOST,
    OWNERSHIP_LOST_TURN_MAY_CONTINUE,
    SERVER_UNAVAILABLE,
    TURN_MAY_CONTINUE,
    TerminalObservation,
)


class FakeGateway:
    def __init__(self, directory: Path) -> None:
        self.intent_directory = directory
        self.destroyed: list[SessionId] = []
        self.calls: list[str] = []

    async def destroy(self, session_id: SessionId) -> None:
        self.calls.append("destroy")
        self.destroyed.append(session_id)


class FakeServers:
    def __init__(self) -> None:
        self.stopped: list[SessionId] = []
        #: The sessions this owner holds a server record for; a real owner stops only those.
        self.records: set[SessionId] = set()
        self.hold: ServerHold | None = None
        #: What ending a session's turn answers, and the order the calls arrived in.
        self.ends: bool | Exception = True
        self.calls: list[str] = []
        self.failed_launches: list[bool] = []

    async def end_turn(self, session_id: SessionId) -> bool:
        self.calls.append("end_turn")
        if isinstance(self.ends, Exception):
            raise self.ends
        return self.ends

    def held(self, session_id: SessionId) -> ServerHold | None:
        return self.hold

    def shares(self, session_id: SessionId) -> bool | None:
        return None

    async def ensure(self, session_id, folder, environment, *, live=None):  # noqa: ANN001
        return None

    async def address(self, session_id):  # noqa: ANN001 - test double
        return None

    def set_work_probe(self, probe) -> None:  # noqa: ANN001 - test double
        self.work_probe = probe

    async def stop(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        self.failed_launches.append(failed_launch)
        if session_id in self.records:
            self.records.discard(session_id)
            self.stopped.append(session_id)

    async def sweep(self, live) -> None:  # noqa: ANN001 - test double
        self.swept = None if live is None else sorted(hex(session.value.int) for session in live)


def _terminal(tmp_path: Path, servers: FakeServers) -> TmuxTerminal:
    return TmuxTerminal(
        FakeGateway(tmp_path),
        {},
        {},
        startup_timeout=1.0,
        servers={"opencode": servers},
    )


def test_cleanup_stops_the_server_that_session_was_launched_onto(tmp_path: Path) -> None:
    servers = FakeServers()
    terminal = _terminal(tmp_path, servers)
    session = SessionId.new()
    servers.records.add(session)

    asyncio.run(terminal.cleanup(session))

    assert servers.stopped == [session], "the server outlived the pane it served"
    assert session not in terminal._server_sessions


def test_cleanup_leaves_a_session_with_no_server_alone(tmp_path: Path) -> None:
    servers = FakeServers()
    terminal = _terminal(tmp_path, servers)

    asyncio.run(terminal.cleanup(SessionId.new()))

    assert servers.stopped == []


def test_force_stop_stops_the_server_too(tmp_path: Path) -> None:
    servers = FakeServers()
    terminal = _terminal(tmp_path, servers)
    session = SessionId.new()
    servers.records.add(session)

    async def inventory():
        class Pane:
            session_id = session

        class Inventory:
            managed = (Pane(),)

        return Inventory()

    terminal._gateway.inventory = inventory  # type: ignore[attr-defined]
    asyncio.run(terminal.force_stop(session))

    assert servers.stopped == [session]


def test_the_registry_offers_a_server_only_for_the_generation_it_serves(
    tmp_path: Path,
) -> None:
    opencode = ProfileId("opencode")
    executable = Path("/tools/opencode")

    served = profile_servers(
        {opencode: executable}, {opencode: "opencode v2.5.1"}, tmp_path, {}, tmp_path
    )
    unserved = profile_servers(
        {opencode: executable}, {opencode: "opencode v1.18.32"}, tmp_path, {}, tmp_path
    )
    absent = profile_servers({}, {}, tmp_path, {}, tmp_path)

    assert set(served) == {"opencode"}
    assert unserved == {} and absent == {}


@pytest.mark.parametrize(
    ("hold", "said"), [*((hold, hold) for hold in ServerHold), (None, ServerHold.UNREADABLE)]
)
def test_an_owned_server_hold_never_falls_back_to_an_unmanaged_launch(
    tmp_path: Path, hold: ServerHold | None, said: ServerHold
) -> None:
    """The reason goes with the refusal; an owner that names none could not verify a server."""
    servers = FakeServers()
    servers.hold = hold
    session = SessionId.new()
    project = ProjectId("p" * 24)

    async def folder_for(_session, _project):
        return tmp_path

    terminal = TmuxTerminal(
        FakeGateway(tmp_path),
        {},
        {},
        startup_timeout=1.0,
        servers={"opencode": servers},
        folder_for=folder_for,
    )

    observation = asyncio.run(
        terminal._launch_profile(
            session,
            project,
            ProfileId("opencode"),
            None,
            resolve=lambda _server: LaunchProfile(
                "/usr/bin/opencode", ("/usr/bin/opencode",), {}, None
            ),
        )
    )

    assert observation.live is False
    assert observation.detail == SERVER_UNAVAILABLE
    assert observation.server_hold is said
    assert not (tmp_path / f"{session}.json").exists(), "a held launch must write no intent"
    assert not terminal._server_sessions


def test_a_reconcile_pass_asks_the_owner_to_sweep(tmp_path: Path) -> None:
    servers = FakeServers()
    terminal = _terminal(tmp_path, servers)
    live = SessionId.new()

    asyncio.run(terminal.sweep_servers({live}))

    assert servers.swept == [hex(live.value.int)]


async def test_failed_pane_reaps_server_and_intent_only_with_complete_inventory(tmp_path):
    from types import SimpleNamespace

    for incomplete in (True, False):
        servers = FakeServers()
        session = SessionId.new()
        terminal = _terminal(tmp_path, servers)

        async def folder(*_):
            return tmp_path

        async def start(*_, **_kwargs):
            servers.records.add(session)
            return AgentServerAddress("http://127.0.0.1:1234", "unused")

        async def fail(*_):
            raise RuntimeError("pane start failed")

        async def inventory():
            return SimpleNamespace(managed=(), orphans=("partial",) if incomplete else ())

        terminal._gateway.inventory = inventory
        terminal._gateway.launch = fail
        terminal._folder_for = folder
        servers.ensure = start
        result = await terminal._launch_profile(
            session,
            ProjectId("p" * 24),
            ProfileId("opencode"),
            None,
            resolve=lambda _: LaunchProfile("/bin/true", ("/bin/true",), {}, None),
        )
        assert result.detail == "launch_failed"
        assert (session in servers.records) == incomplete
        assert (tmp_path / f"{session}.json").exists() == incomplete


async def test_failed_launch_never_unlinks_an_intent_through_a_refused_directory(tmp_path):
    from types import SimpleNamespace

    session = SessionId.new()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    intent = elsewhere / f"{session}.json"
    intent.write_text("unrelated")
    linked = tmp_path / "link"
    linked.symlink_to(elsewhere, target_is_directory=True)
    terminal = _terminal(linked, FakeServers())

    async def inventory():
        return SimpleNamespace(managed=(), orphans=())

    terminal._gateway.inventory = inventory
    await terminal._release_failed_launch(session)
    assert intent.read_text() == "unrelated"


def _managed(terminal: TmuxTerminal, *sessions: SessionId) -> None:
    """Make the fake gateway's inventory hold these sessions' panes."""

    async def inventory():
        panes = tuple(SimpleNamespace(session_id=session, live=True) for session in sessions)
        return SimpleNamespace(managed=panes, orphans=())

    terminal._gateway.inventory = inventory  # type: ignore[attr-defined]


@pytest.mark.parametrize("ends", (True, False, RuntimeError("unreachable")))
@pytest.mark.parametrize("action", ("cleanup", "force"))
def test_a_turn_is_ended_before_its_pane_and_an_unconfirmed_end_is_said(
    tmp_path: Path, action: str, ends
) -> None:
    servers = FakeServers()
    servers.ends = ends
    terminal = _terminal(tmp_path, servers)
    terminal._gateway.calls = servers.calls
    session = SessionId.new()
    _managed(terminal, session)

    if action == "cleanup":
        detail = asyncio.run(terminal.cleanup(session))
    else:
        detail = asyncio.run(terminal.force_stop(session)).detail

    assert servers.calls == ["end_turn", "destroy"]
    assert terminal._gateway.destroyed == [session], "the owner asked for the pane to close"
    assert detail == ("" if ends is True else TURN_MAY_CONTINUE)


@pytest.mark.parametrize(
    "ends,detail", ((True, OWNERSHIP_LOST), (False, OWNERSHIP_LOST_TURN_MAY_CONTINUE))
)
def test_a_force_stop_with_no_pane_left_still_ends_the_turn(tmp_path: Path, ends, detail) -> None:
    """The tmux server can be lost while the shared service keeps the turn running."""
    servers = FakeServers()
    servers.ends = ends
    terminal = _terminal(tmp_path, servers)
    _managed(terminal)

    assert asyncio.run(terminal.force_stop(SessionId.new())).detail == detail
    assert servers.calls == ["end_turn"]
    assert terminal._gateway.destroyed == []


def test_neither_a_sweep_nor_a_failed_launch_ends_a_turn(tmp_path: Path) -> None:
    servers = FakeServers()
    terminal = _terminal(tmp_path, servers)
    _managed(terminal)

    asyncio.run(terminal.sweep_servers(set()))
    asyncio.run(terminal._release_failed_launch(SessionId.new()))

    assert servers.calls == []
    assert servers.failed_launches == [True], "the owner must know nothing was interrupted"


@pytest.mark.parametrize(
    "orphans,complete,readable",
    (
        ((), True, True),
        ((), True, False),
        # A pane that decodes to nothing may hold the very agent the launch would replace.
        (("unidentified",), False, False),
        # The console's own parked slot does not.
        (("a console slot",), True, True),
    ),
)
async def test_a_launch_names_the_sessions_whose_agents_are_running(
    tmp_path, orphans, complete, readable
) -> None:
    """A server owner may take a conversation only from a session whose pane is gone."""
    seen = []

    class Servers(FakeServers):
        async def ensure(self, session_id, folder, environment, *, live=None):  # noqa: ANN001
            seen.append(live)

    running, preserved = SessionId.new(), SessionId.new()

    async def folder_for(_session, _project):
        return tmp_path

    async def inventory():
        if not readable and not orphans:
            raise RuntimeError("tmux did not answer")
        panes = (
            SimpleNamespace(session_id=running, live=True),
            SimpleNamespace(session_id=preserved, live=False),
        )
        return SimpleNamespace(managed=panes, orphans=orphans, complete=complete)

    terminal = _terminal(tmp_path, Servers())
    terminal._folder_for = folder_for
    terminal._gateway.inventory = inventory  # type: ignore[attr-defined]
    await terminal._launch_profile(
        SessionId.new(),
        ProjectId("p" * 24),
        ProfileId("opencode"),
        None,
        resolve=lambda _: LaunchProfile("/bin/true", ("/bin/true",), {}, None),
    )

    assert seen == [{running} if readable else None]


async def test_reopening_a_pane_keeps_its_conversation_and_its_server(tmp_path) -> None:
    """One pane is replaced in place. Nothing is destroyed, stopped or interrupted."""
    session, project, opencode = SessionId.new(), ProjectId("p" * 24), ProfileId("opencode")
    respawned, resumed = [], []

    class Servers(FakeServers):
        async def conversation(self, _session_id):  # noqa: ANN001
            return "ses_kept"

        async def ensure(self, session_id, folder, environment, *, live=None):  # noqa: ANN001
            self.calls.append("ensure")
            return AgentServerAddress("http://127.0.0.1:1234", "unused")

    def factory(session_id, source_id, server):  # noqa: ANN001, ANN202
        resumed.append((session_id, source_id.value, server is not None))
        return LaunchProfile("/bin/true", ("/bin/true",), {}, None)

    async def folder_for(_session, _project):
        return tmp_path

    async def respawn(*arguments):
        respawned.append(arguments)
        raise RuntimeError("the agent did not start")

    servers = Servers()
    terminal = _terminal(tmp_path, servers)
    terminal._resume_profile_factories = {opencode: factory}
    terminal._folder_for = folder_for
    terminal._gateway.respawn = respawn  # type: ignore[attr-defined]
    _managed(terminal, session)

    observation = await terminal.reopen(session, project, opencode)

    assert observation.detail == "launch_failed"
    assert respawned == [(session, project, opencode, tmp_path)]
    assert resumed == [(session, "ses_kept", False), (session, "ses_kept", True)]
    assert servers.calls == ["ensure"]
    assert (servers.stopped, terminal._gateway.destroyed) == ([], [])


async def test_a_session_with_no_recorded_conversation_is_not_reopened(tmp_path) -> None:
    class Servers(FakeServers):
        async def conversation(self, _session_id):  # noqa: ANN001
            return None

    terminal = _terminal(tmp_path, Servers())
    _managed(terminal)

    observation = await terminal.reopen(SessionId.new(), ProjectId("p"), ProfileId("opencode"))

    assert observation.detail == "invalid_intent"


@pytest.mark.parametrize(
    "screen,live,expected",
    (
        ("idle", True, (True, "")),
        ("blank", True, (False, "startup_timeout")),
        ("blank", False, (False, "")),
    ),
)
async def test_a_reopened_pane_counts_only_once_its_agent_has_drawn(
    tmp_path, monkeypatch, screen, live, expected
) -> None:
    """A pane is live the moment it is respawned, before its agent has started at all."""
    session, opencode = SessionId.new(), ProfileId("opencode")
    terminal = _terminal(tmp_path, FakeServers())
    terminal._startup_timeout = 0.05
    seen = TerminalObservation(session, live=live, preserved=not live)

    async def observed(_session):
        return seen

    async def drawn(_session, _profile):
        return screen == "idle"

    monkeypatch.setattr(terminal, "inspect", observed)
    monkeypatch.setattr(terminal, "_draws_a_known_screen", drawn)

    result = await terminal._await_screen(session, opencode, seen)

    assert (result.live, result.detail) == expected
