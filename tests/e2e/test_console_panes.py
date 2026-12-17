"""The fold, against a real tmux server with a real four-pane console window.

Everything the composer does to fold the column is measured against tmux's own answers here,
because the unit tests can only pin the argv we *send*. Three things in this feature are true
only of real tmux and were measured rather than reasoned about:

- `resize-pane -Z` is a toggle, so re-sending it in the state you want undoes it;
- `swap-pane -d` silently unzooms the window, which is why the hidden state is an option of
  ours and gets re-applied after every exchange;
- a pane's floor is one column, so "slid off the edge" means the window's width minus one.

Run alone. It starts and kills its own server on a `remote-agents-test-` socket and never
touches `-L remote-agents`, where the owner's live agents are.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from pathlib import Path

import pytest

from remote_agents.adapters.tmux.codec import console_target
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner
from remote_agents.application.console import ConsoleComposer, console_panes_binding
from remote_agents.ports.console import PANES_HIDDEN_OPTION, ConsolePaneSlot

WINDOW_WIDTH = 183
WINDOW_HEIGHT = 44


@pytest.fixture
async def console(tmp_path):
    """A four-pane console window on a throwaway server, in the shape the real one has."""
    socket = f"remote-agents-test-panes-{uuid.uuid4().hex[:8]}"
    runner = AsyncTmuxRunner()
    gateway = TmuxGateway(socket, runner)
    session = console_target().rstrip(":")
    await runner.run(
        "tmux",
        "-L",
        socket,
        "new-session",
        "-d",
        "-s",
        session,
        "-x",
        str(WINDOW_WIDTH),
        "-y",
        str(WINDOW_HEIGHT),
        "sleep 300",
    )
    # projects | (sessions / limits / feed) -- the console's own shape.
    for direction in ("-h", "-v", "-v"):
        await runner.run(
            "tmux", "-L", socket, "split-window", direction, "-t", console_target(), "sleep 300"
        )
    await runner.run(
        "tmux",
        "-L",
        socket,
        "set-window-option",
        "-t",
        console_target(),
        "main-pane-width",
        "60%",
    )
    await runner.run("tmux", "-L", socket, "select-layout", "-t", console_target(), "main-vertical")
    try:
        yield gateway, runner, socket
    finally:
        await runner.run("tmux", "-L", socket, "kill-server")


async def _widths(runner, socket) -> list[int]:
    output = await runner.run(
        "tmux", "-L", socket, "list-panes", "-t", console_target(), "-F", "#{pane_width}"
    )
    return [int(line) for line in output.split()]


async def _zoomed(runner, socket) -> str:
    output = await runner.run(
        "tmux",
        "-L",
        socket,
        "display-message",
        "-p",
        "-t",
        console_target(),
        "#{window_zoomed_flag}",
    )
    return output.strip()


async def test_the_gateway_reads_a_real_console_window_and_moves_its_split(console) -> None:
    """The four verbs against tmux: geometry, resize, zoom, option -- each answered for real."""
    gateway, runner, socket = console

    geometry = await gateway.console_pane_geometry()
    panes = [entry for entry in geometry if entry[0]]
    window = next(width for pane_id, width in geometry if not pane_id)
    assert len(panes) == 4, geometry
    assert window == WINDOW_WIDTH

    left = max(panes, key=lambda entry: entry[1])
    assert left[1] == 109, f"60% of 183 is 109 columns to tmux, not {left[1]}"

    # Window minus two: the right column keeps one column and the divider takes one. Asking
    # for 182 is silently clamped to 181, which is how the composer's first version came to
    # record a width it never reached.
    await gateway.resize_console_pane(left[0], WINDOW_WIDTH - 2)
    assert max(await _widths(runner, socket)) == WINDOW_WIDTH - 2

    assert await _zoomed(runner, socket) == "0"
    await gateway.zoom_console_pane(left[0], wanted=True)
    assert await _zoomed(runner, socket) == "1"

    # Idempotent: the verb reads the flag first, so asking again does not toggle it back.
    await gateway.zoom_console_pane(left[0], wanted=True)
    assert await _zoomed(runner, socket) == "1", (
        "the second call unzoomed; the reassert after every exchange would do this"
    )

    await gateway.zoom_console_pane(left[0], wanted=False)
    assert await _zoomed(runner, socket) == "0"


async def test_an_owner_rebind_drops_our_note(console) -> None:
    """Measured 2026-10-10 on tmux 3.4 (Sub-plan 2, Task 3.1, BL-096).

    The composer will tag its bindings with a `remote-agents:` note and unbind tagged keys it
    no longer emits. That is safe only if an owner who rebinds one of those keys *without* `-N`
    loses our note -- otherwise our tag would mark the owner's binding as ours, and the next
    console entry would unbind it. tmux drops the note: the rebound key is not listed by
    `list-keys -N` at all, and the owner's command is the one bound.
    """
    _gateway, _runner, socket = console
    tmux = ("tmux", "-L", socket)
    await _run(
        *tmux, "bind-key", "-n", "-N", "remote-agents: forward F3", "M-q", "display-message", "ours"
    )
    tagged = await _run(*tmux, "list-keys", "-N", "-T", "root")
    assert ["M-q", "remote-agents: forward F3"] in [
        line.split(None, 1) for line in tagged.splitlines()
    ]

    await _run(*tmux, "bind-key", "-n", "M-q", "display-message", "owner")

    noted = await _run(*tmux, "list-keys", "-N", "-T", "root")
    assert "M-q" not in [line.split(None, 1)[0] for line in noted.splitlines() if line.strip()]
    assert "owner" in await _run(*tmux, "list-keys", "-T", "root", "M-q")


async def test_a_retired_tagged_key_is_unbound_and_an_owner_key_survives_a_console_entry(
    console, tmp_path
) -> None:
    """BL-096 on a real server: a key an older release tagged and this one no longer emits is
    unbound on the next console entry; a key the owner bound, untagged, is not; and tmux's own
    noted defaults are not read as ours (a reconcile that read "has a note" would unbind them).
    """
    gateway, _runner, socket = console
    tmux = ("tmux", "-L", socket)
    await _run(
        *tmux, "bind-key", "-n", "-N", "remote-agents: retired", "M-q", "display-message", "x"
    )
    await _run(*tmux, "bind-key", "-n", "M-w", "display-message", "owner")
    composer = ConsoleComposer(
        gateway,
        ("sleep", "600"),
        tmp_path,
        panes_command=("true",),
        projects_command=("true",),
        reserved_keys={},
    )

    assert await composer.ensure() is True

    root = await _run(*tmux, "list-keys", "-T", "root")
    assert "M-q" not in [line.split()[3] for line in root.splitlines() if line.strip()]
    assert "owner" in await _run(*tmux, "list-keys", "-T", "root", "M-w")
    assert "send-prefix" in await _run(*tmux, "list-keys", "-T", "prefix", "C-b")
    noted = await _run(*tmux, "list-keys", "-N", "-T", "root")
    assert "F12" in [line.split()[0] for line in noted.splitlines() if line.strip()], (
        "the console's own keys are tagged on install"
    )


async def test_a_swap_unzooms_the_window_which_is_why_the_option_exists(console) -> None:
    """The measurement the whole design rests on, asserted rather than remembered.

    If a future tmux stopped unzooming on `swap-pane -d`, the option and the reassert would be
    belt and braces rather than the mechanism -- and this test is where that would be noticed.
    """
    gateway, runner, socket = console

    geometry = await gateway.console_pane_geometry()
    panes = [entry for entry in geometry if entry[0]]
    left = max(panes, key=lambda entry: entry[1])
    other = min(panes, key=lambda entry: entry[1])

    await gateway.zoom_console_pane(left[0], wanted=True)
    assert await _zoomed(runner, socket) == "1"

    await runner.run("tmux", "-L", socket, "swap-pane", "-d", "-s", left[0], "-t", other[0])

    assert await _zoomed(runner, socket) == "0", (
        "tmux no longer unzooms on swap-pane -d; the hidden-state option may now be redundant"
    )
    # And ours survived it, which is the half that makes the reassert possible.
    assert await gateway.read_console_option(PANES_HIDDEN_OPTION) == ""
    await gateway.write_console_option(PANES_HIDDEN_OPTION, "1")
    await runner.run("tmux", "-L", socket, "swap-pane", "-d", "-s", left[0], "-t", other[0])
    assert await gateway.read_console_option(PANES_HIDDEN_OPTION) == "1", (
        "the option did not survive an exchange, so nothing could re-apply the fold"
    )


# --- Task 2.2: ten toggles at a real client, on the four surfaces the console really runs ----

_REGISTRY = """version: 1
projects:
  - path: {project}
    name: qualification
    area: infra
    enabled: true
    added: 2026-09-08
"""

#: What a pane must have drawn before the toggles start, and must still draw after them.
_SESSIONS_PANE_TEXT = "No managed sessions"


def _fabricated_home(root: Path) -> Path:
    """A complete production HOME under tmp_path, so this reads nothing of the owner's."""
    home = root / "home"
    project = home / "dev" / "infra" / "qualification"
    project.mkdir(parents=True)
    registry = home / "projects-registry.yaml"
    registry.write_text(_REGISTRY.format(project=project), encoding="utf-8")
    config_directory = home / ".config" / "remote-agents"
    config_directory.mkdir(parents=True)
    state = home / ".local" / "state" / "remote-agents"
    state.mkdir(parents=True)
    (config_directory / "config.toml").write_text(
        f'[paths]\ndev_root = "{home / "dev"}"\n'
        f'registry_path = "{registry}"\n'
        f'database_path = "{state / "sessions.sqlite3"}"\n\n'
        "[limits]\nmax_label_length = 40\nproject_page_size = 10\n"
        "activity_poll_seconds = 30\nactivity_quiet_polls = 3\n",
        encoding="utf-8",
    )
    return home


def _venv_python() -> str:
    """The venv's interpreter, **not** `uv run`.

    Four surfaces start at once, and four concurrent `uv run` invocations contend on uv's own
    lock: one loses, exits, tmux closes its pane, and the console comes up three panes. That
    was diagnosed twice in the live suite before it was written down; this is the same fix.
    """
    return str(Path(__file__).resolve().parents[2] / ".venv" / "bin" / "python3")


def _fold_script(root: Path) -> Path:
    """What `prefix h` runs here — the production composer, aimed at *this* socket.

    Not `remote_agents console panes` itself, though since DEC-144 that verb would follow
    `$TMUX` to this server: the fixture's composer takes its own lock file and pane commands,
    and the script builds that composer. So the key runs the same `toggle_panes()` through
    the same gateway, with the socket the fixture made -- the binding, the argv and the
    composer are production's; only the server is disposable.
    """
    script = root / "fold.py"
    script.write_text(
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from remote_agents.adapters.tmux.gateway import TmuxGateway\n"
        "from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner\n"
        "from remote_agents.application.console import ConsoleComposer\n"
        "composer = ConsoleComposer(\n"
        "    TmuxGateway(sys.argv[1], AsyncTmuxRunner()),\n"
        '    ("true",),\n'
        "    Path(sys.argv[2]),\n"
        '    projects_command=("true",),\n'
        "    arrangement_lock=Path(sys.argv[3]),\n"
        # Stated, not defaulted: a composer that forwards function keys refuses to be built
        # without knowing which keys the agents already bind, and this subprocess has none.
        "    reserved_keys={},\n"
        ")\n"
        "asyncio.run(composer.toggle_panes())\n",
        encoding="utf-8",
    )
    return script


async def _run(*argv: str) -> str:
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(f"{argv} failed: {err.decode()}")
    return out.decode()


@contextlib.contextmanager
def _server_home(home: Path):
    """Start the test server under `home`, which every later child of it inherits.

    A tmux server copies its environment when it starts, and every pane and `run-shell` child
    it spawns afterwards gets that copy. The pane commands here name `HOME` themselves, but a
    console-hosted surface re-runs `ensure` and rebuilds a missing pane with production's own
    command, and its root bindings run `remote-agents console ...` -- neither naming one. So
    the server is started with the fabricated `HOME`, and `_assert_server_home` proves it.
    Without this they read and lock the owner's real files (DEC-144's review, round 1).
    """
    saved = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = saved


async def _assert_server_home(socket: str, home: Path) -> None:
    shown = (await _run("tmux", "-L", socket, "show-environment", "-g", "HOME")).strip()
    assert shown == f"HOME={home}", f"the test server runs with {shown!r}, not the fabricated HOME"


async def _cpu_seconds(pid: str) -> float:
    """Cumulative CPU time for one process, in seconds, asked the way both platforms answer.

    `ps -o cputime=` and not `/proc/<pid>/stat`: this suite runs on Ubuntu and on macOS, and a
    `/proc` reader asks Linux a real question and macOS nothing at all — the shape
    `tests/support/process_state.py` was written to stop repeating. Nor `%cpu`, which is an
    average over the process's *whole life*: a pane that pegged a core for ten seconds during
    the toggles and then went quiet reads as a small number once it has been alive a minute,
    which is precisely the reading this test must not accept.
    """
    raw = (await _run("ps", "-o", "cputime=", "-p", pid)).strip()
    if not raw:
        raise RuntimeError(f"pid {pid} is gone; a console pane died during the toggles")
    parts = [float(piece) for piece in raw.replace("-", ":").split(":")]
    seconds = 0.0
    for piece in parts:
        seconds = seconds * 60.0 + piece
    return seconds


async def _capture(socket: str, pane: str) -> str:
    return await _run("tmux", "-L", socket, "capture-pane", "-p", "-t", pane)


@pytest.fixture
async def console_with_surfaces(tmp_path):
    """The console as the owner really runs it: four Textual processes, and a real client.

    Two sockets, for the reason `tests/live/test_three_pane_console.py` states: a key binding
    is only meaningful to an attached *client*, so a second disposable server provides one — a
    pane running `tmux -L <console> attach-session`. Headless calls would prove the composer,
    which the unit tests already do; they would not prove the key.
    """
    home = _fabricated_home(tmp_path)
    console_socket = f"remote-agents-test-panes-{uuid.uuid4().hex[:8]}"
    host_socket = f"remote-agents-test-host-{uuid.uuid4().hex[:8]}"
    gateway = TmuxGateway(console_socket, AsyncTmuxRunner())
    composer = ConsoleComposer(
        gateway,
        ("sleep", "600"),
        home,
        projects_command=("true",),
        panes_command=(
            _venv_python(),
            str(_fold_script(tmp_path)),
            console_socket,
            str(home),
            str(tmp_path / "console.lock"),
        ),
        # The cross-process lock production always supplies. Without it the drive would differ
        # from the shipped path in exactly the dimension the toggles are about -- two presses
        # arriving at once -- and the fold script below names the same file for the same reason.
        arrangement_lock=tmp_path / "console.lock",
        bindings=(console_panes_binding(),),
        pane_commands={
            slot: (
                "env",
                f"HOME={home}",
                _venv_python(),
                "-m",
                "remote_agents",
                "pane",
                slot.name.lower(),
            )
            for slot in ConsolePaneSlot
        },
        reserved_keys={},
    )
    try:
        with _server_home(home):
            assert await composer.ensure() is True
        await _assert_server_home(console_socket, home)
        await _run(
            "tmux",
            "-L",
            host_socket,
            "new-session",
            "-d",
            "-s",
            "host",
            "-x",
            str(WINDOW_WIDTH),
            "-y",
            str(WINDOW_HEIGHT),
            "tmux",
            "-L",
            console_socket,
            "attach-session",
            "-t",
            console_target(),
        )
        yield gateway, console_socket, host_socket
    finally:
        for socket in (host_socket, console_socket):
            try:
                await _run("tmux", "-L", socket, "kill-server")
            except RuntimeError:
                pass


async def test_ten_toggles_at_a_real_client_leave_every_pane_idle(console_with_surfaces) -> None:
    """BL-039's hazard, measured rather than assumed — on the four surfaces, not on `sleep`.

    A console rebuild once locked the sessions pane into Textual's resize loop at 100 % CPU,
    and a fold is eight resizes in a quarter of a second. Ten of them is what the owner will
    do while making up their mind, so ten is what this presses — at a real attached client,
    through the real prefix binding, into the real composer.

    Two assertions and they are not the same one twice: **idle** (no pane accrues CPU time
    once the toggles stop) and **alive** (the sessions pane still draws its own text). A pane
    wedged in a redraw loop fails the first; a pane that crashed, or froze on the frame it
    had, fails the second while passing the first perfectly.
    """
    gateway, console_socket, host_socket = console_with_surfaces

    arrangement = await gateway.pane_arrangement()
    by_slot = {pane.console_slot: pane for pane in arrangement if pane.console_slot}
    assert len(by_slot) == 4, arrangement
    sessions = by_slot[ConsolePaneSlot.SESSIONS.value]

    # Textual apps starting four interpreters: polled rather than slept, so a fast host is
    # not made to wait and a slow one is not failed for being slow.
    for _ in range(40):
        if _SESSIONS_PANE_TEXT in await _capture(console_socket, sessions.pane_id):
            break
        await asyncio.sleep(1.0)
    else:
        raise AssertionError(
            f"the sessions pane never drew {_SESSIONS_PANE_TEXT!r}: "
            f"{await _capture(console_socket, sessions.pane_id)!r}"
        )

    async def press() -> None:
        # Two send-keys, never one batch: a TUI mid-redraw drops the tail of a batched send.
        await _run("tmux", "-L", host_socket, "send-keys", "-t", "host:", "C-b")
        await _run("tmux", "-L", host_socket, "send-keys", "-t", "host:", "h")

    async def folding() -> bool:
        # This test's own presses only: each runs `fold.py <console socket>` (`_fold_script`).
        probe = await asyncio.create_subprocess_exec(
            "pgrep",
            "-f",
            f"fold\\.py {console_socket}",
            stdout=asyncio.subprocess.DEVNULL,
        )
        return await probe.wait() == 0

    async def settled(hidden: str, zoomed: str) -> tuple[str, str]:
        # Each press is a fresh fold process that writes the option and then zooms in a second
        # tmux call, and a loaded host can be read between the two -- or while a later press
        # still waits on the lock, in a state an earlier press left (every even press leaves
        # ("", "0")). So the pair counts only with no press in flight, on two reads running.
        # Bounded: a fold that never lands still fails.
        state, held = ("", ""), 0
        for _ in range(20):
            busy = await folding()
            state = (
                await gateway.read_console_option(PANES_HIDDEN_OPTION),
                await _zoomed(AsyncTmuxRunner(), console_socket),
            )
            held = held + 1 if state == (hidden, zoomed) and not busy else 0
            if held == 2:
                break
            await asyncio.sleep(0.5)
        return state

    await press()
    await asyncio.sleep(1.0)
    hidden, zoomed = await settled("1", "1")
    assert hidden == "1", (
        "the first press did not fold the column, so the binding never reached the composer"
    )
    assert zoomed == "1"

    for _ in range(9):
        await press()
        await asyncio.sleep(1.0)

    hidden, zoomed = await settled("", "0")
    assert hidden == "", "ten toggles left the column folded; an even number must return it"
    assert zoomed == "0"

    pids = (
        await _run(
            "tmux",
            "-L",
            console_socket,
            "list-panes",
            "-t",
            console_target(),
            "-F",
            "#{pane_id}|#{pane_pid}",
        )
    ).split()
    before = {entry: await _cpu_seconds(entry.split("|")[1]) for entry in pids}
    await asyncio.sleep(6.0)
    after = {entry: await _cpu_seconds(entry.split("|")[1]) for entry in pids}
    burned = {entry: after[entry] - before[entry] for entry in pids}

    # **A second of CPU over six, per pane, and the threshold is the instrument's floor
    # rather than a judgement.** `ps` reports cumulative CPU time to the second on both
    # platforms, so a percentage under about 17 % cannot be resolved over a window this size;
    # asserting "under 5 %" against a tool with one-second granularity would be asserting
    # nothing. What it must catch it catches with room to spare: BL-039's signature is a
    # pegged core, which is six seconds here, and even a third of a core is two.
    assert all(seconds <= 1.0 for seconds in burned.values()), (
        f"a console pane is still working six seconds after the last toggle: {burned}"
    )
    assert _SESSIONS_PANE_TEXT in await _capture(console_socket, sessions.pane_id), (
        "the sessions pane stopped drawing its own text; it is idle because it is stuck"
    )


async def test_a_transient_wide_split_then_narrow_leaves_the_sessions_pane_idle(
    console_with_surfaces,
) -> None:
    """BL-039's own shape, ten times: the incident pane was briefly 183x22, then 73x24.

    The 2026-09-03 sessions pane looped in Textual's `Screen._refresh_layout` -> `Resize` for
    13 hours after a console rebuild drew it full width for a moment and then narrowed it. That
    transient is made here on the real four-surface console with a real client attached: the
    sessions pane is broken out into a window of its own, sized 183x22, and joined back beside
    the limits pane, where the layout narrows it. A pane caught in the loop pegs a core, which
    is six seconds over the six-second window; one second is the instrument's floor (see
    `test_ten_toggles_at_a_real_client_leave_every_pane_idle`).
    """
    gateway, console_socket, _host_socket = console_with_surfaces
    tmux = ("tmux", "-L", console_socket)

    arrangement = await gateway.pane_arrangement()
    by_slot = {pane.console_slot: pane for pane in arrangement if pane.console_slot}
    sessions = by_slot[ConsolePaneSlot.SESSIONS.value].pane_id
    limits = by_slot[ConsolePaneSlot.LIMITS.value].pane_id
    for _ in range(40):
        if _SESSIONS_PANE_TEXT in await _capture(console_socket, sessions):
            break
        await asyncio.sleep(1.0)
    else:
        raise AssertionError("the sessions pane never drew its own text")
    pid = (await _run(*tmux, "display-message", "-p", "-t", sessions, "#{pane_pid}")).strip()

    burned: list[float] = []
    for _ in range(10):
        await _run(*tmux, "break-pane", "-d", "-s", sessions, "-n", "transient")
        await _run(*tmux, "resize-window", "-t", "transient", "-x", "183", "-y", "22")
        await asyncio.sleep(0.3)
        assert (
            await _run(
                *tmux, "display-message", "-p", "-t", sessions, "#{pane_width}x#{pane_height}"
            )
        ).strip() == "183x22"
        await _run(*tmux, "join-pane", "-d", "-v", "-s", sessions, "-t", limits)
        await asyncio.sleep(2.0)
        width = (
            await _run(*tmux, "display-message", "-p", "-t", sessions, "#{pane_width}")
        ).strip()
        assert int(width) < 183, f"the pane was never narrowed: {width} columns"
        before = await _cpu_seconds(pid)
        await asyncio.sleep(6.0)
        burned.append(await _cpu_seconds(pid) - before)

    print(f"BL-039 transient, CPU seconds over 6 s per repetition: {burned}")
    assert all(seconds <= 1.0 for seconds in burned), (
        f"the sessions pane kept working after a wide-then-narrow transient: {burned}"
    )
    # Given rows back first. Its neighbours are console-hosted since DEC-144 and fit their own
    # heights on every join, so ten joins beneath the limits pane leave this one a row tall --
    # too short to draw any text, stuck or not. A redraw at a usable height is the proof it is
    # still drawing at all. Idleness itself is the CPU check above, which runs before this.
    await _run(*tmux, "resize-pane", "-t", sessions, "-y", "12")
    for _ in range(20):
        if _SESSIONS_PANE_TEXT in await _capture(console_socket, sessions):
            break
        await asyncio.sleep(0.5)
    assert _SESSIONS_PANE_TEXT in await _capture(console_socket, sessions), (
        "the sessions pane did not redraw its own text at a usable height; it is stuck"
    )


async def test_waiting_to_fresh_with_live_panes_and_no_conversation_handoff(console, tmp_path):
    """Drive the app, real pane classifier and session service with a disposable provider."""
    import re
    import sys
    from functools import partial

    from backends import backend_for

    from remote_agents.adapters.sqlite.database import open_database
    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.adapters.tui.panes import ProjectsPane
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.project_catalog import CatalogProject
    from remote_agents.application.services import SessionService
    from remote_agents.domain.models import ProfileId, ProjectId, SessionId, SessionState
    from remote_agents.ports.provider_descriptor import ComposerScreen, ProviderDescriptor

    _, runner, socket = console
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    folder = tmp_path / "planning"
    folder.mkdir()
    project, profile = ProjectId("qualification"), ProfileId("fake")
    agent = tmp_path / "fixture.py"
    agent.write_text(
        "import sys\nfrom pathlib import Path\n"
        "with Path(sys.argv[1]).open('w', buffering=1) as log:\n"
        " print('READY', flush=True)\n"
        " print('cwd=' + str(Path.cwd()), flush=True)\n"
        " while True:\n"
        "  print('─' * 30, flush=True)\n"
        "  try: line = input('❯ ')\n"
        "  except (KeyboardInterrupt, EOFError): break\n"
        "  print(line, file=log)\n"
        "  if line == 'yes': print('\\x1b]2;Ready\\x07', end='', flush=True)\n",
        encoding="utf8",
    )
    terminal = TmuxTerminal(
        gateway,
        {project: folder},
        {},
        startup_timeout=5.0,
        profile_factories={
            profile: lambda identity, remote, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), str(tmp_path / str(identity))),
                {"PATH": os.environ["PATH"]},
                "READY",
            )
        },
        composers={
            str(profile): ProviderDescriptor(
                profile,
                "F",
                "Fixture",
                action_required_title=re.compile(r"^Approval required$"),
                composer=ComposerScreen(
                    composer=r"^─{10,}\n❯ ?(?P<draft>[^\n]*)\Z",
                    command_menu=r"(?!)",
                    menu_absent=r"─{10,}\n❯",
                ),
            )
        },
    )
    db = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteSessionStore(db)
    sessions = SessionService(store, terminal, project_paths={project: folder})
    view = ConsoleComposer(
        gateway,
        ("true",),
        tmp_path,
        panes_command=("true",),
        projects_command=("true",),
        reserved_keys={},
    )
    surface = next(
        p for p in await gateway.pane_arrangement() if p.on_console and p.pane_index == 0
    )
    await gateway.mark_console_slot(surface.pane_id, ConsolePaneSlot.PROJECTS)
    cat = (CatalogProject(str(project), "Qualification", "infra", "Registered"),)

    async def open_pane(identity):
        return await view.show(SessionId.parse(identity))

    try:
        source = (await sessions.launch(LaunchCommand(project, profile, "planning"))).record
        other = (await sessions.launch(LaunchCommand(project, profile, "other"))).record
        assert source.state is SessionState.RUNNING
        assert await view.show(other.session_id) is None
        pane = next(
            p.pane_id for p in await gateway.pane_arrangement() if p.session_id == source.session_id
        )
        await runner.run("tmux", "-L", socket, "select-pane", "-t", pane, "-T", "Approval required")
        app = ProjectsPane(
            TuiContext(
                backend=backend_for(
                    sessions=sessions,
                    projects=object(),
                    catalogue=cat,
                    refresh_catalogue=lambda: cat,
                ),
                profiles=(),
                attach_argv=lambda _: (),
                open_in_console=open_pane,
                console_holds_slot=partial(gateway.holds_console_slot, surface.pane_id),
                console_present_overlay=partial(view.present_overlay, surface.pane_id),
                console_displayed_session=view.displayed_session,
                console_focus_session=view.focus_session,
                waiting_reason=terminal.waiting_reason,
                pane_idle=terminal.pane_idle,
            )
        )
        async with app.run_test() as pilot:
            await pilot.press("f4")
            assert app.screen._waiting_reasons == {str(source.session_id): "Approval requested"}
            await pilot.press("enter")
            assert await view.displayed_session() == source.session_id
            await gateway.send_keys(source.session_id, ("yes", "Enter"))
            for _ in range(50):
                if await terminal.waiting_reason(source.session_id) is None:
                    break
                await asyncio.sleep(0.05)
            assert (tmp_path / str(source.session_id)).read_text() == "yes\n"
            assert await terminal.waiting_reason(source.session_id) is None
            await pilot.press("f6")
            assert app.screen.position == "FRESH_SESSION_CONFIRM"
            assert str(folder) in app.screen._question
            await pilot.press("down", "enter")
            for _ in range(100):
                if (await store.get(source.session_id)).state is SessionState.ENDED:
                    break
                await asyncio.sleep(0.1)
            assert (await store.get(source.session_id)).state is SessionState.ENDED
            replacement = await view.displayed_session()
            assert replacement and replacement != source.session_id
            assert await terminal.pane_idle(replacement)
            assert f"cwd={folder}" in await gateway.capture(replacement)
            assert (tmp_path / str(replacement)).read_text() == ""
            records = tuple(await store.list())
            assert len(records) == 3
            assert await view.cycle_session(records, 1) is None
            assert await view.displayed_session() == other.session_id
            assert await view.cycle_session(records, -1) is None
            assert await view.displayed_session() == replacement
            assert (tmp_path / str(other.session_id)).read_text() == ""
    finally:
        db.close()


@pytest.mark.parametrize(("table", "key"), [("root", "M-Left"), ("prefix", "F2"), ("root", "F3")])
async def test_ensure_preserves_existing_shortcuts_in_both_tables(console, tmp_path, table, key):
    from remote_agents.application.console import CONSOLE_BINDINGS

    gateway, runner, socket = console
    await runner.run("tmux", "-L", socket, "bind-key", "-T", table, key, "display-message", "owner")
    view = ConsoleComposer(
        gateway,
        ("true",),
        tmp_path,
        projects_command=("true",),
        panes_command=("true",),
        bindings=CONSOLE_BINDINGS,
        reserved_keys={},
    )
    for _ in range(2):
        await view.ensure()
    listing = await runner.run("tmux", "-L", socket, "list-keys", "-T", table, key)
    assert "display-message owner" in listing
