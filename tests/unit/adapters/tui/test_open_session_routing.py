"""Opening a session routes by where the surface is hosted, and only one route exits.

Three hostings, three behaviors, none guessed at runtime by the flows themselves:

- **bare shell** — today's contract, byte for byte: the app exits with an `AttachRequest`
  and `attach_to` execs the attach command, the process becoming the attached client.
- **a client on our own tmux server** (the console) — the session is opened by switching
  the client, and the surface stays alive; nothing exits, nothing nests.
- **a foreign tmux client** — refused, exactly as before: the attach command is printed
  rather than nested, and a started session is never lost.

The app end of the seam is one method: `_open_or_leave` consumes the optional
`open_in_console` capability (DEC-007's widening pattern — a host wiring nothing gets the
exec contract unchanged), so `launch` and `issue_resume` cannot each invent their own
answer to "does opening a session end the surface".
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from backends import backend_for

from remote_agents.adapters.tmux.codec import switch_client_argv
from remote_agents.adapters.tui import screens
from remote_agents.adapters.tui.app import NO_PANE_TO_OPEN, AttachRequest, RemoteAgentsTui
from remote_agents.adapters.tui.attach import HostingMode, attach_to, hosting_mode
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import CreatedProject, CreateProjectCommand
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.projects import ProjectIdentity

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_SESSION = "01234567-89ab-cdef-0123-456789abcdef"
_OURS = {"TMUX": "/tmp/tmux-1000/remote-agents,12345,0"}
_FOREIGN = {"TMUX": "/tmp/tmux-1000/default,999,1"}


class _Creator:
    def available_areas(self) -> tuple[str, ...]:
        return ("dev-area", "infra")

    def create(self, command: CreateProjectCommand) -> CreatedProject:
        identity = ProjectIdentity(area=command.area, name=command.name)
        return CreatedProject(identity, Path("/dev") / command.area / command.name)


def _context(open_in_console=None) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=object(),  # type: ignore[arg-type]
            projects=_Creator(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        open_in_console=open_in_console,
    )


def test_hosting_mode_reads_the_tmux_socket_not_just_its_presence() -> None:
    assert hosting_mode({}) is HostingMode.BARE
    assert hosting_mode(_OURS) is HostingMode.CONSOLE
    assert hosting_mode(_FOREIGN) is HostingMode.FOREIGN
    # A malformed TMUX value is somebody's tmux, never ours: refuse to nest.
    assert hosting_mode({"TMUX": "garbage"}) is HostingMode.FOREIGN
    # A disposable server a live test made **is** console hosting now (DEC-144), and it is
    # safe only because of what came first: the composer is built on the socket the surface
    # runs on (`composition/tui.py::_surface_socket`), so a surface in a test console can reach
    # that console and nothing else. When the composer was built on the production socket,
    # this exact classification made a test console drive the owner's real one (DEC-042).
    assert (
        hosting_mode({"TMUX": "/tmp/tmux-1000/remote-agents-test-abc123,42,0"})
        is HostingMode.CONSOLE
    ), "a disposable test console is one of ours"
    # What stays foreign: a name that only contains ours, or only starts like it, and a path
    # with no directory part.
    for value in (
        "/tmp/tmux-1000/my-remote-agents,42,0",
        "/tmp/tmux-1000/remote-agents-lookalike,42,0",
        "/tmp/tmux-1000/remote-agents-test,42,0",
        "remote-agents-test-abc123,42,0",
    ):
        assert hosting_mode({"TMUX": value}) is HostingMode.FOREIGN, value


def test_bare_shell_execs_the_attach_command_unchanged() -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []
    request = AttachRequest(_SESSION, ("tmux", "-L", "remote-agents", "attach-session"))
    code = attach_to(
        request,
        switch_argv=switch_client_argv,
        environment={},
        exec_argv=lambda p, a: calls.append((p, a)),
    )
    assert code == 0
    assert calls == [("tmux", request.argv)]


def test_our_own_client_switches_instead_of_nesting() -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []
    request = AttachRequest(_SESSION, ("tmux", "-L", "remote-agents", "attach-session"))
    code = attach_to(
        request,
        switch_argv=switch_client_argv,
        environment=_OURS,
        exec_argv=lambda p, a: calls.append((p, a)),
    )
    assert code == 0
    assert calls == [
        (
            "tmux",
            ("tmux", "-L", "remote-agents", "switch-client", "-t", f"ra-{_SESSION}:"),
        )
    ]


def test_a_foreign_client_is_still_refused_with_the_command_printed() -> None:
    reported: list[str] = []
    request = AttachRequest(_SESSION, ("tmux", "-L", "remote-agents", "attach-session"))
    code = attach_to(
        request,
        switch_argv=switch_client_argv,
        environment=_FOREIGN,
        exec_argv=lambda p, a: pytest.fail("a foreign client must never exec"),
        report=reported.append,
    )
    assert code == 0
    assert len(reported) == 1 and request.command in reported[0]


async def test_the_app_opens_in_console_and_stays_alive_when_the_capability_is_wired() -> None:
    opened: list[str] = []

    async def opener(session_id: str) -> None:
        opened.append(session_id)

    app = RemoteAgentsTui(_context(open_in_console=opener))
    async with app.run_test() as pilot:
        await app._open_or_leave(_SESSION)
        await pilot.pause()
        assert opened == [_SESSION]
        assert app.is_running, "the surface must stay alive after a console open"
    assert app.return_value is None


async def test_the_surface_refuses_input_while_the_console_switch_is_in_flight() -> None:
    """The console route succeeds without leaving, so `_leave`'s permanent latch never
    fires — the busy guard must hold across the switch's await, or the queued second
    Enter of DEC-008's double-enter defect would issue a second real launch."""
    import asyncio

    gate = asyncio.Event()

    async def opener(session_id: str) -> None:
        await gate.wait()

    app = RemoteAgentsTui(_context(open_in_console=opener))
    async with app.run_test() as pilot:
        pending = asyncio.create_task(app._open_or_leave(_SESSION))
        await pilot.pause()
        assert app.busy is True, "input must be refused while the switch is in flight"
        gate.set()
        await pending
        assert app.busy is False


async def test_the_app_exits_with_an_attach_request_when_no_capability_is_wired() -> None:
    app = RemoteAgentsTui(_context())
    async with app.run_test() as pilot:
        await app._open_or_leave(_SESSION)
        await pilot.pause()
    result = app.return_value
    assert isinstance(result, AttachRequest) and result.session_id == _SESSION


class _Panes:
    """The one question a row asks: the command that reaches a session's pane, if it has one."""

    def __init__(self, answer: str | None | Exception) -> None:
        self.answer = answer

    async def copy_attach(self, session_id: object) -> str | None:
        assert str(session_id) == _SESSION
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _bare_app(answer: str | None | Exception) -> tuple[RemoteAgentsTui, list[str]]:
    context = _context()
    backend = replace(context.backend, sessions=_Panes(answer))  # type: ignore[arg-type]
    app = RemoteAgentsTui(replace(context, backend=backend))
    said: list[str] = []
    app.announce = lambda message, **_: said.append(message)  # type: ignore[method-assign]
    return app, said


@pytest.mark.parametrize(
    ("answer", "sentence"),
    [(None, NO_PANE_TO_OPEN), (RuntimeError("tmux is away"), "That session could not be opened: ")],
)
async def test_a_row_of_a_session_with_no_pane_keeps_the_surface(
    answer: str | None | Exception, sentence: str
) -> None:
    """A launch refused before any pane existed is still a row. Enter on it closed the surface
    and printed a command for a tmux session that was never made."""
    app, said = _bare_app(answer)
    async with app.run_test() as pilot:
        await app.open_session(_SESSION)
        await pilot.pause()
        assert app.is_running and not app.busy
    assert app.return_value is None
    assert len(said) == 1 and said[0].startswith(sentence)


async def test_a_row_of_a_session_with_a_pane_hands_the_terminal_over() -> None:
    app, said = _bare_app("tmux attach-session")
    async with app.run_test() as pilot:
        await app.open_session(_SESSION)
        await pilot.pause()
    assert isinstance(app.return_value, AttachRequest) and said == []


def test_every_row_asks_before_it_opens() -> None:
    """Only the app opens without asking, for a session it has just started."""
    sources = {
        path.name: path.read_text("utf-8") for path in Path(screens.__file__).parent.glob("*.py")
    }
    assert [name for name, text in sources.items() if "_open_or_leave(" in text] == []
    assert sum(text.count(".open_session(") for text in sources.values()) >= 4
