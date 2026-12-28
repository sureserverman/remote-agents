"""The console composer arranges panes and keys, and never touches lifecycle.

Everything here is presentation over validated tmux operations: `ensure()` makes the console
exist as one window of three marked panes and installs the key budget; `_build_panes` rebuilds
exactly the pane that died and declines the two states it must not guess at; `open()` shows a
session by *exchanging* the console's left pane with that agent's own. The one hard rule is
DEC-006's: console failure degrades to nothing, it never raises into a path that manages
sessions, and the composer writes no record of any kind.

**This file used to describe tabs** — `sync()` linking one per live session, `open()` selecting
the linked window and falling back to a client switch. That mechanism retired with Task 2.4;
what survives of `sync` is noticing what the other writer did to the session on screen.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.application.console import (
    CONSOLE_BINDINGS,
    CloseOutcome,
    ConsoleComposer,
    console_panes_binding,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.console import (
    ConsoleBindingAction,
    ConsoleKeyTable,
    ConsolePaneSlot,
    HostedPane,
)

_RUNNING = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")
_STARTING = SessionId.parse("11234567-89ab-cdef-0123-456789abcdef")
_ENDED = SessionId.parse("21234567-89ab-cdef-0123-456789abcdef")


def _record(session_id: SessionId, state: SessionState) -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity("existing", "claude", "regular", 1),
        state,
        datetime.now(UTC),
    )


class RecordingConsole:
    def __init__(
        self,
        *,
        exists: bool = True,
        windows: tuple[tuple[int, SessionId | None], ...] = ((0, None),),
        arrangement: tuple[HostedPane, ...] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.exists = exists
        self.windows = windows
        self._arrangement = arrangement
        self._next_pane = 90
        self.error = error
        self.zoomed_pane: str | None = "%0"
        #: The console at rest, measured on the owner's own window: 183 columns, left 109.
        self.geometry: tuple[tuple[str, int], ...] = (("%0", 109), ("%1", 73), ("", 183))
        self.options: dict[str, str] = {}
        self.calls: list[tuple] = []
        #: The keys each table lists as tagged, and every unbind, kept apart from `calls` so the
        #: tests that read the whole call sequence of an entry are not about the reconcile.
        self.tagged: dict[ConsoleKeyTable, frozenset[str]] = {}
        self.unbound: list[tuple[ConsoleKeyTable, str]] = []

    def _raise_if_armed(self) -> None:
        if self.error is not None:
            raise self.error

    async def console_exists(self) -> bool:
        self.calls.append(("console_exists",))
        self._raise_if_armed()
        return self.exists

    async def create_console(self, command: tuple[str, ...], cwd: Path) -> None:
        self.calls.append(("create_console", command, cwd))
        self._raise_if_armed()
        self.exists = True
        self._arrangement = (
            HostedPane(
                host=None,
                on_console=True,
                window_index=0,
                pane_index=0,
                pane_id="%0",
                session_id=None,
            ),
        )

    async def split_console_pane(
        self,
        target_pane: str,
        command: tuple[str, ...],
        cwd: Path,
        *,
        vertical: bool,
        percent: int,
        before: bool = False,
    ) -> str:
        self._raise_if_armed()
        self._next_pane += 1
        pane_id = f"%{self._next_pane}"
        self.calls.append(
            (
                "split_console_pane",
                target_pane,
                command,
                cwd,
                vertical,
                percent,
                pane_id,
                before,
            )
        )
        return pane_id

    async def normalize_console_layout(self, main_percent: int, column) -> None:
        self.calls.append(("normalize_console_layout", main_percent, tuple(column)))
        self._raise_if_armed()

    async def mark_console_slot(self, pane_id: str, slot) -> None:
        self.calls.append(("mark_console_slot", pane_id, slot))
        self._raise_if_armed()
        self._arrangement = tuple(
            (
                HostedPane(
                    host=pane.host,
                    on_console=pane.on_console,
                    window_index=pane.window_index,
                    pane_index=pane.pane_index,
                    pane_id=pane.pane_id,
                    session_id=pane.session_id,
                    surface=pane.surface,
                    console_slot=slot.value,
                )
                if pane.pane_id == pane_id
                else pane
            )
            for pane in (self._arrangement or ())
        )

    async def install_console_binding(
        self,
        key: str,
        action,
        command: tuple[str, ...] = (),
        table: ConsoleKeyTable = ConsoleKeyTable.ROOT,
        *,
        reserved_keys=None,
    ) -> None:
        # `table` is recorded, not ignored: a forward installed into the wrong table has an
        # otherwise identical argv, so nothing else here would notice.
        #
        # **`reserved_keys` is accepted rather than absent, and the day it was added is why.**
        # The composer catches every exception a binding install raises, by design -- a key
        # that will not install must not cost the owner a console. So a double whose signature
        # has fallen behind the port does not fail loudly: every install raises `TypeError`
        # into that catch, and the recording is simply empty. These tests caught it because
        # they assert on what was installed rather than on the absence of an error, which is
        # the only reason it was a red rather than a silent hole.
        self.calls.append(("install_console_binding", key, action, command, table))
        self._raise_if_armed()

    async def tagged_console_bindings(self, table: ConsoleKeyTable) -> frozenset[str]:
        return self.tagged.get(table, frozenset())

    async def remove_console_binding(self, table: ConsoleKeyTable, key: str) -> None:
        self.unbound.append((table, key))

    async def kill_console(self) -> None:
        self.calls.append(("kill_console",))
        self._raise_if_armed()

    async def pane_arrangement(self) -> tuple[HostedPane, ...]:
        """A console already at rest: its left slot holds the marked projects surface.

        Answered rather than omitted, because `settle` repairs a missing surface mark and
        a double that raised here would have that repair swallowed — leaving these tests
        green on an exception rather than on the behaviour they name.
        """
        self.calls.append(("pane_arrangement",))
        self._raise_if_armed()
        if self._arrangement is not None:
            return self._arrangement
        return (HostedPane(None, True, 0, 0, "%0", None, True, ConsolePaneSlot.PROJECTS.value),)

    async def swap_panes(self, source_pane: str, target_pane: str) -> None:
        self.calls.append(("swap_panes", source_pane, target_pane))
        self._raise_if_armed()

    async def press_in_console_pane(self, pane_id: str, key: str) -> None:
        self.calls.append(("press_in_console_pane", pane_id, key))
        self._raise_if_armed()

    async def console_zoomed_pane(self) -> str | None:
        self.calls.append(("console_zoomed_pane",))
        self._raise_if_armed()
        return self.zoomed_pane

    async def console_pane_geometry(self) -> tuple[tuple[str, int], ...]:
        self.calls.append(("console_pane_geometry",))
        self._raise_if_armed()
        return self.geometry

    async def resize_console_pane(self, pane_id: str, width: int) -> None:
        self.calls.append(("resize_console_pane", pane_id, width))
        self._raise_if_armed()

    async def zoom_console_pane(self, pane_id: str, *, wanted: bool) -> None:
        self.calls.append(("zoom_console_pane", pane_id, wanted))
        self._raise_if_armed()

    async def read_console_option(self, name: str) -> str:
        self.calls.append(("read_console_option", name))
        self._raise_if_armed()
        return self.options.get(name, "")

    async def write_console_option(self, name: str, value: str) -> None:
        self.calls.append(("write_console_option", name, value))
        self._raise_if_armed()
        self.options[name] = value

    async def write_console_server_option(self, name: str, value: str) -> None:
        """The server option `ensure` sets (BL-098). Recorded, and armed like its sibling.

        Armed deliberately: `ensure` wraps this call in its own try/except so a tmux that
        refuses it costs the mouse and not the console, and a double that could never raise
        would leave that branch unexercised.
        """
        self.calls.append(("write_console_server_option", name, value))
        self._raise_if_armed()
        self.options[name] = value

    async def display_message(self, text: str) -> None:
        self.calls.append(("display_message", text))
        self._raise_if_armed()


#: What the projects key runs. The composition root supplies the real one; this is its shape.
_PROJECTS_COMMAND = ("remote-agents", "console", "projects")

#: What the fold key runs — the same shape, from the same place, for the same reason.
_PANES_COMMAND = ("remote-agents", "console", "panes")

#: One command per pane, exactly as the composition root supplies them.
_PANE_COMMANDS = {
    ConsolePaneSlot.PROJECTS: ("remote-agents", "pane", "projects"),
    ConsolePaneSlot.SESSIONS: ("remote-agents", "pane", "sessions"),
    ConsolePaneSlot.FEED: ("remote-agents", "pane", "feed"),
}


def _three_pane_console() -> tuple[HostedPane, ...]:
    """The console at rest: projects left, sessions right-top, feed right-bottom."""
    return tuple(
        HostedPane(
            host=None,
            on_console=True,
            window_index=0,
            pane_index=index,
            pane_id=f"%{index}",
            session_id=None,
            surface=slot is ConsolePaneSlot.PROJECTS,
            console_slot=slot.value,
        )
        for index, slot in enumerate(
            (ConsolePaneSlot.PROJECTS, ConsolePaneSlot.SESSIONS, ConsolePaneSlot.FEED)
        )
    )


def _composer(console: RecordingConsole, pane_commands=None) -> ConsoleComposer:
    # `reserved_keys={}` stated rather than omitted: the default root set forwards function
    # keys, and a composer that forwards them refuses to be built without knowing which keys
    # the agents already bind. Empty is the honest answer for a test with no providers in it,
    # and saying so is exactly the distinction the refusal draws -- between a value considered
    # and found empty, and one never considered at all.
    return ConsoleComposer(
        console,
        ("remote-agents", "tui"),
        Path("/tmp"),
        panes_command=("true",),
        projects_command=_PROJECTS_COMMAND,
        pane_commands=pane_commands or _PANE_COMMANDS,
        reserved_keys={},
    )


def named(console: RecordingConsole, name: str) -> list[tuple]:
    return [call for call in console.calls if call[0] == name]


async def test_ensure_creates_the_console_only_when_it_is_missing() -> None:
    absent = RecordingConsole(exists=False)
    assert await _composer(absent).ensure() is True
    assert len(named(absent, "create_console")) == 1

    present = RecordingConsole(exists=True)
    assert await _composer(present).ensure() is True
    assert named(present, "create_console") == []


# --- The console window is three panes (Sub-plan 3, Task 2.2) -------------------------
#
# A Textual app owns a terminal, so the three regions are three processes in three tmux
# panes. `ensure` is what builds that window, and it has to be idempotent against a console
# that already has it — a second `remote-agents` in a second terminal calls `ensure` too, and
# a fourth pane appearing because someone opened a second client would be a defect nobody
# would attribute to this method.


async def test_ensure_builds_three_panes_in_the_declared_proportions() -> None:
    console = RecordingConsole(exists=False)
    await _composer(console).ensure()

    assert named(console, "create_console") == [
        ("create_console", _PANE_COMMANDS[ConsolePaneSlot.PROJECTS], Path("/tmp"))
    ]
    splits = named(console, "split_console_pane")
    assert [(call[2], call[4], call[5]) for call in splits] == [
        (_PANE_COMMANDS[ConsolePaneSlot.SESSIONS], False, 40),
        (_PANE_COMMANDS[ConsolePaneSlot.FEED], True, 35),
    ]
    # The feed splits off the *sessions* pane, not the projects pane: splitting the left one
    # again would put the feed under projects and leave the sessions pane full height.
    assert splits[0][1] == "%0", "the sessions pane splits off the left slot"
    assert splits[1][1] == splits[0][6], "the feed splits off the pane sessions just made"


async def test_the_limits_pane_is_a_band_off_the_sessions_pane_not_a_third_of_the_feed() -> None:
    """It sits between sessions and the feed either way; where its rows come from is the point.

    Split off the **feed** it took a third of a third: probed on tmux 3.4 at 183x44 the column
    came out 29/4/9 rows -- and a third off the notifications underneath for it. Off the
    sessions pane, after the feed has already left, 15% lands 23/4/15: the same four content
    rows, taken from the list that has rows to spare rather than from the feed.
    """
    console = RecordingConsole(exists=False)
    commands = {**_PANE_COMMANDS, ConsolePaneSlot.LIMITS: ("remote-agents", "pane", "limits")}
    await _composer(console, pane_commands=commands).ensure()

    splits = named(console, "split_console_pane")
    limits = next(call for call in splits if call[2] == commands[ConsolePaneSlot.LIMITS])
    feed = next(call for call in splits if call[2] == _PANE_COMMANDS[ConsolePaneSlot.FEED])
    sessions = next(call for call in splits if call[2] == _PANE_COMMANDS[ConsolePaneSlot.SESSIONS])
    assert limits[1] == sessions[6], "the limits pane splits off the sessions pane"
    assert (limits[4], limits[5]) == (True, 15)
    assert limits[7] is False, "after the sessions pane, which is what lands it above the feed"
    assert splits.index(feed) < splits.index(limits), "the feed leaves the column's share first"


async def test_ensure_marks_every_pane_it_builds_with_the_slot_it_is() -> None:
    """Found by what it *is*, never by where it sits — DEC-040's rule for the surface,
    applied to all three. Position cannot say which pane is missing once one is gone."""
    console = RecordingConsole(exists=False)
    await _composer(console).ensure()

    assert [call[2] for call in named(console, "mark_console_slot")] == [
        ConsolePaneSlot.PROJECTS,
        ConsolePaneSlot.SESSIONS,
        ConsolePaneSlot.FEED,
    ]


async def test_re_ensure_adds_no_fourth_pane() -> None:
    console = RecordingConsole(arrangement=_three_pane_console())
    await _composer(console).ensure()

    assert named(console, "create_console") == []
    assert named(console, "split_console_pane") == []


async def test_a_console_missing_one_pane_regains_exactly_that_one() -> None:
    """Its process died, or a displayed agent's pane was killed with the console around it."""
    without_feed = tuple(
        pane for pane in _three_pane_console() if pane.console_slot != ConsolePaneSlot.FEED.value
    )
    console = RecordingConsole(arrangement=without_feed)
    await _composer(console).ensure()

    splits = named(console, "split_console_pane")
    assert len(splits) == 1, "exactly the missing one"
    assert splits[0][2] == _PANE_COMMANDS[ConsolePaneSlot.FEED]
    assert splits[0][1] == "%1", "and off the pane it belongs beside"


async def test_a_displayed_agent_does_not_make_the_console_build_a_second_surface() -> None:
    """The projects surface is not missing while an agent is displayed — it is *parked*.

    An exchange puts the agent's pane in the console's left slot and sends the surface to
    live in that agent's own window, carrying its mark with it. A check that looked only at
    the console would see no pane claiming the projects slot and split a second surface in
    beside the agent, leaving the owner with two and the original still parked elsewhere.
    """
    projects = ConsolePaneSlot.PROJECTS.value
    displayed = tuple(pane for pane in _three_pane_console() if pane.console_slot != projects) + (
        HostedPane(
            host=None,
            on_console=True,
            window_index=0,
            pane_index=0,
            pane_id="%9",
            session_id=_RUNNING,
        ),
        # The surface, parked in the displayed agent's own window, still marked.
        HostedPane(
            host=_RUNNING,
            on_console=False,
            window_index=0,
            pane_index=0,
            pane_id="%0",
            session_id=None,
            surface=True,
            console_slot=projects,
        ),
    )
    console = RecordingConsole(arrangement=displayed)
    await _composer(console).ensure()

    assert named(console, "split_console_pane") == []
    assert named(console, "mark_console_slot") == []


async def test_a_dead_projects_pane_is_rebuilt_rather_than_stolen_from_its_neighbour() -> None:
    """The Critical a Tier-1 review found, pinned.

    When the projects pane is the one that dies, the leftmost survivor is the *sessions*
    pane. Reading it as "the pane the window was created with, simply unmarked" re-marked a
    live sessions pane as the projects surface — losing the surface permanently, with no
    exception and no log line, and leaving a pane labelled `surface` still running the
    sessions program. Only an unmarked pane may be adopted; a marked one is rebuilt beside.
    """
    projects = ConsolePaneSlot.PROJECTS.value
    survivors = tuple(pane for pane in _three_pane_console() if pane.console_slot != projects)
    console = RecordingConsole(arrangement=survivors)
    await _composer(console).ensure()

    marked = named(console, "mark_console_slot")
    assert [call[1] for call in marked] != ["%1"], "the sessions pane must keep its own mark"
    splits = named(console, "split_console_pane")
    assert len(splits) == 1
    assert splits[0][2] == _PANE_COMMANDS[ConsolePaneSlot.PROJECTS]
    assert splits[0][1] == "%1", "split off the sessions pane, the only one left to split from"
    assert splits[0][7] is True, "and *before* it, or the surface lands on the wrong side"
    assert [call[2] for call in marked] == [ConsolePaneSlot.PROJECTS]


async def test_a_console_reduced_to_a_displayed_agent_is_reported_rather_than_rebuilt() -> None:
    """Both right panes gone and the surface parked: nothing console-side to split from.

    The parked surface is a valid parent by mark and a terrible one in fact — splitting off
    it would put a console pane inside the agent's own session.
    """
    console = RecordingConsole(
        arrangement=(
            HostedPane(None, True, 0, 0, "%9", _RUNNING),
            HostedPane(_RUNNING, False, 0, 0, "%0", None, True, ConsolePaneSlot.PROJECTS.value),
        )
    )
    await _composer(console).ensure()

    assert named(console, "split_console_pane") == []


# --- The tab mechanism is retired (Sub-plan 3, Task 2.4) ------------------------------


async def test_open_exchanges_the_left_pane_and_never_links_a_window() -> None:
    """`open` *is* `show` now: one meaning for "the console shows this session".

    Under the tab model this linked the session's window into the console and selected it,
    falling back to switching the client. All three are gone with the mechanism — a tab makes
    tmux list a linked window's panes twice, and both readers of that listing were caught
    disagreeing about where a pane was.
    """
    agent = HostedPane(None, False, 0, 0, "%7", _RUNNING)
    console = RecordingConsole(arrangement=(*_three_pane_console(), agent))
    await _composer(console).open(_RUNNING)

    assert [call[1:] for call in named(console, "swap_panes")] == [("%7", "%0")]


async def test_the_composer_has_no_tab_operations_left_to_call() -> None:
    """The retirement, asserted against the composer rather than against a grep.

    A method that survives with no caller is how a mechanism comes back: the next author
    finds it, assumes it is supported, and wires it up.
    """
    from remote_agents.application.console import ConsoleComposer

    retired = {
        "link_session_window",
        "unlink_console_window",
        "select_console_window",
        "switch_client_to_session",
        "console_windows",
        "console_active_window",
    }
    source = Path(ConsoleComposer.__module__.replace(".", "/") + ".py")
    text = (Path("src") / source).read_text(encoding="utf-8")
    for name in retired:
        assert f"self._console.{name}" not in text, f"the composer still calls {name}"
    # And the port no longer declares them, so this double could not grow them back either.
    from remote_agents.ports.console import ConsolePort

    assert retired.isdisjoint(vars(ConsolePort)), "the port still declares a retired operation"


async def test_a_rebuild_puts_the_window_back_in_its_declared_proportions() -> None:
    """A rebuilt pane inherits the shape of what it was split from, not its own.

    Measured on real tmux at the Stage 2 gate: kill the projects pane and the one that
    replaces it is a 48x16 box in the top-left with the feed running the **full width**
    beneath both — correct marks, correct side, wrong window. `-b` chooses a side; it cannot
    undo a layout tree that changed while the pane was missing.
    """
    projects = ConsolePaneSlot.PROJECTS.value
    survivors = tuple(pane for pane in _three_pane_console() if pane.console_slot != projects)
    console = RecordingConsole(arrangement=survivors)
    await _composer(console).ensure()

    # The sessions share alone since the console facelift: the limits pane sizes itself to
    # its content and the feed takes what is left, so neither is named.
    assert named(console, "normalize_console_layout") == [
        ("normalize_console_layout", 60, (("%1", 40),))
    ]


async def test_a_console_already_at_rest_is_never_resized_underneath_the_owner() -> None:
    """`ensure` runs every time a second terminal opens the console. Normalizing there would
    undo any resize the owner made on purpose, which is worse than the defect above."""
    console = RecordingConsole(arrangement=_three_pane_console())
    await _composer(console).ensure()

    assert named(console, "normalize_console_layout") == []


async def test_a_duplicated_pane_slot_is_reported_rather_than_left_silent() -> None:
    """Two panes claiming the same slot is reachable, and nothing here removes one.

    The composer's lock is per-process and every pane surface calls `ensure` at start, so two
    overlapping callers reading the same stale arrangement can each split for the same
    missing slot. The final gate's evaluator found a console with five panes in it that way.
    Repair would mean killing a pane this composer cannot be sure it created, so it says so
    instead — on the surface, where `settle`'s blocked notes are rendered.
    """
    doubled = (
        *_three_pane_console(),
        HostedPane(
            host=None,
            on_console=True,
            window_index=0,
            pane_index=3,
            pane_id="%7",
            session_id=None,
            console_slot=ConsolePaneSlot.SESSIONS.value,
        ),
    )
    console = RecordingConsole(arrangement=doubled)
    report = await _composer(console).settle()

    assert any("more than one sessions pane" in note for note in report.blocked), report.blocked
    assert named(console, "split_console_pane") == [], "reporting is not repairing"


# --- The key budget (Sub-plan 3, Task 2.1) --------------------------------------------
#
# Every root binding is a key the agent can never receive, on every session, forever. That
# makes the *size* of this set a decision rather than an implementation detail, so these
# assert the declared budget itself and not merely that installing works.


async def test_ensure_installs_exactly_the_declared_binding_budget() -> None:
    console = RecordingConsole()
    await _composer(console).ensure()

    installed = [(call[1], call[2]) for call in named(console, "install_console_binding")]
    assert installed == [(binding.key, binding.action) for binding in CONSOLE_BINDINGS]


async def test_the_binding_budget_is_one_key_and_it_says_why() -> None:
    """A second root binding should have to be argued for here, not appear silently.

    The plan allowed the projects key plus *at most* two for pane focus. What the layout
    actually needs is one. A focus key was declared and then removed at the Stage 2 gate: its
    argument was that a displayed agent consumes the prefix key, which is false — tmux
    intercepts the prefix in the client, so `prefix + o` already cycles the three panes at no
    cost to any agent. A key that buys one keystroke over an existing chord does not earn a
    permanent claim on every agent's keyboard.
    """
    assert len(CONSOLE_BINDINGS) == 14
    assert len({(binding.table, binding.key) for binding in CONSOLE_BINDINGS}) == 14
    for binding in CONSOLE_BINDINGS:
        assert binding.why.strip(), f"{binding.key} is spent forever and does not say why"


async def test_the_projects_binding_carries_our_own_command() -> None:
    """The route back from a displayed agent is a command, because a key cannot exchange panes.

    tmux can select a window on its own; it cannot read our pane marks and decide which
    exchange returns the surface. So the projects key runs *our* program, and it is the
    composition root's to supply — the same argument `create_console` already takes, for the
    same reason: which entry point is the console is composition policy, not adapter shape.
    """
    console = RecordingConsole()
    await _composer(console).ensure()

    by_action = {call[2]: call[3] for call in named(console, "install_console_binding")}
    assert by_action[ConsoleBindingAction.SHOW_PROJECTS] == _PROJECTS_COMMAND


async def test_the_fold_key_is_a_prefix_key_and_the_root_budget_is_untouched() -> None:
    """The fold takes a key, and it takes it from the table that costs an agent nothing.

    `CONSOLE_BINDINGS` is the root set a reader must not see grow without an argument per key
    (DEC-093, which supersedes DEC-041's budget of one), so the fold key is deliberately *not*
    in it: it is a separate declaration, in the prefix
    table, argued for on its own terms. A fold is a convenience — the console works without
    it — and a convenience does not earn a key every agent on this server can never receive.
    """
    binding = console_panes_binding()

    assert binding.key == "h"
    assert binding.action is ConsoleBindingAction.TOGGLE_PANES
    assert binding.table is ConsoleKeyTable.PREFIX, (
        "the fold key in the root table would spend a budget of one a second time"
    )
    assert binding.why.strip(), "a key is spent and does not say what it costs"
    assert binding not in CONSOLE_BINDINGS
    assert len(CONSOLE_BINDINGS) == 14


async def test_ensure_installs_the_fold_key_with_the_command_that_folds() -> None:
    """Which program the key runs is composition policy, exactly as the projects key is.

    Two actions now need a command of ours, so the composer maps action to command rather
    than answering "the projects one, or nothing" — a fold key installed with `()` would be
    refused by the codec, caught by `ensure`'s own handler, and cost the owner the key with
    nothing but a log line to say so.
    """
    console = RecordingConsole()
    composer = ConsoleComposer(
        console,
        ("remote-agents", "tui"),
        Path("/tmp"),
        projects_command=_PROJECTS_COMMAND,
        pane_commands=_PANE_COMMANDS,
        bindings=CONSOLE_BINDINGS + (console_panes_binding(),),
        panes_command=_PANES_COMMAND,
        reserved_keys={},
    )

    await composer.ensure()

    by_action = {call[2]: (call[3], call[4]) for call in named(console, "install_console_binding")}
    assert by_action[ConsoleBindingAction.TOGGLE_PANES] == (
        _PANES_COMMAND,
        ConsoleKeyTable.PREFIX,
    )
    assert by_action[ConsoleBindingAction.SHOW_PROJECTS] == (
        _PROJECTS_COMMAND,
        ConsoleKeyTable.ROOT,
    )


async def test_a_console_that_takes_the_fold_key_without_its_command_is_not_constructible() -> None:
    """Refused at construction, not at install — the lesson `projects_command` already paid for.

    A missing command reaches tmux as a refusal the composer catches and logs, so the console
    comes up looking perfectly well with a key that does nothing. That failure was found once,
    live, on this branch; it is not found a second time by reading a log.
    """
    with pytest.raises(ValueError, match="folds its panes"):
        ConsoleComposer(
            RecordingConsole(),
            ("remote-agents", "tui"),
            Path("/tmp"),
            projects_command=_PROJECTS_COMMAND,
            bindings=CONSOLE_BINDINGS + (console_panes_binding(),),
        )


async def test_a_tagged_key_the_console_no_longer_emits_is_unbound_on_entry() -> None:
    """BL-096: a release that drops a key used to leave it bound until tmux restarted."""
    console = RecordingConsole()
    console.tagged = {
        ConsoleKeyTable.ROOT: frozenset({"F2", "M-q"}),
        ConsoleKeyTable.PREFIX: frozenset({"z"}),
    }

    await _composer(console).ensure()

    assert set(console.unbound) == {(ConsoleKeyTable.ROOT, "M-q"), (ConsoleKeyTable.PREFIX, "z")}


async def test_a_default_built_composer_never_unbinds_the_fold_key() -> None:
    """The fold key is declared apart from the root budget, so a composer built without it must
    not take it from the one the composition root builds with it, on the same server."""
    console = RecordingConsole()
    console.tagged = {ConsoleKeyTable.PREFIX: frozenset({console_panes_binding().key})}

    await _composer(console).ensure()

    assert console.unbound == []


async def test_every_key_the_console_emits_is_kept() -> None:
    console = RecordingConsole()
    console.tagged = {
        table: frozenset(binding.key for binding in CONSOLE_BINDINGS if binding.table is table)
        for table in ConsoleKeyTable
    }

    await _composer(console).ensure()

    assert console.unbound == []


async def test_a_reconcile_that_fails_costs_the_console_nothing(caplog) -> None:
    class Unreadable(RecordingConsole):
        async def tagged_console_bindings(self, table):
            raise RuntimeError("tmux command failed: no server")

    class Unbindable(RecordingConsole):
        async def remove_console_binding(self, table, key):
            raise RuntimeError("tmux command failed: unknown key")

    unreadable = Unreadable()
    unbindable = Unbindable()
    unbindable.tagged = {ConsoleKeyTable.ROOT: frozenset({"M-q"})}

    assert await _composer(unreadable).ensure() is True
    assert await _composer(unbindable).ensure() is True
    assert "could not read its own" in caplog.text
    assert "could not be unbound" in caplog.text


async def test_re_ensure_does_not_stack_the_bindings() -> None:
    console = RecordingConsole()
    composer = _composer(console)
    await composer.ensure()
    await composer.ensure()

    # One bind per key per ensure; tmux overwrites a rebound key, so re-ensure cannot stack.
    installed = named(console, "install_console_binding")
    assert len(installed) == 2 * len(CONSOLE_BINDINGS)
    assert {call[1] for call in installed} == {binding.key for binding in CONSOLE_BINDINGS}


async def test_a_binding_that_cannot_be_installed_still_leaves_a_usable_console() -> None:
    """A missing key costs the owner a key, never a console.

    This test's name said so while its assertion said `ensure() is False` — and `False` is
    what `_enter_console` reads as "the console could not be prepared", so it refused to
    attach to a console whose three panes were built and running. Found by the Stage 2 gate
    evaluator, which noticed the name and the assertion contradicting each other.
    """
    console = RecordingConsole(arrangement=_three_pane_console())

    async def refuse(key, action, command=()):
        raise RuntimeError("tmux refused the bind")

    console.install_console_binding = refuse  # type: ignore[method-assign]
    assert await _composer(console).ensure() is True


async def test_a_console_that_cannot_be_built_is_still_a_failure() -> None:
    """The other side of the line above: panes are the console, keys are a convenience."""
    console = RecordingConsole(exists=False)

    async def refuse(command, cwd):
        raise RuntimeError("tmux refused the new-session")

    console.create_console = refuse  # type: ignore[method-assign]
    assert await _composer(console).ensure() is False


async def test_a_raising_console_degrades_to_nothing_and_raises_into_no_caller() -> None:
    broken = RecordingConsole(error=RuntimeError("tmux exploded"))
    composer = _composer(broken)
    assert await composer.ensure() is False
    await composer.sync((_record(_RUNNING, SessionState.RUNNING),))  # must not raise


async def test_flash_is_suppressed_while_the_feed_that_carries_it_is_on_screen() -> None:
    """Do not say one thing twice on one screen — the same rule, on a premise that still holds.

    It used to ask whether the console's current window was 0, meaning the client rested on
    the dashboard tab. With the tabs retired the console has exactly one window, so that
    question answers itself and the flash could never have fired again. Under three panes the
    feed is beside whatever the owner is doing, so the only arrangement that hides it is a
    zoomed pane — where tmux still draws the status bar, which is exactly when a one-line
    nudge earns its place.
    """
    console = RecordingConsole(arrangement=_three_pane_console())
    console.zoomed_pane = None
    await _composer(console).flash("the agent is waiting for an answer")
    assert named(console, "display_message") == [], "the feed is visible; it already says this"

    console.zoomed_pane = "%2"  # the feed itself, zoomed
    await _composer(console).flash("the agent is waiting for an answer")
    assert named(console, "display_message") == [], "still the feed on screen, larger"

    console.zoomed_pane = "%0"  # an agent, or the projects surface, zoomed over the feed
    await _composer(console).flash("the agent is waiting for an answer")
    assert named(console, "display_message") == [
        ("display_message", "the agent is waiting for an answer")
    ]


async def test_a_failing_flash_is_silence_never_an_exception() -> None:
    broken = RecordingConsole(error=RuntimeError("no server"))
    await _composer(broken).flash("news")  # must not raise


# --- the right column folds away and comes back ---------------------------------------------


def _slide_widths(gateway) -> list[int]:
    """Every width the composer asked for, in the order it asked."""
    return [call[2] for call in gateway.calls if call[0] == "resize_console_pane"]


async def test_hiding_slides_the_split_to_the_edge_then_zooms() -> None:
    """The motion is the point: eight measured steps, then the zoom that hides the divider.

    Ordered, and the order is load-bearing. Zooming first would make the slide invisible --
    the column is already gone -- so the owner would see a jump rather than a fold, which is
    the whole of what was asked for.
    """
    gateway = RecordingConsole(arrangement=_three_pane_console())
    composer = _composer(gateway)

    await composer.hide_panes()

    widths = _slide_widths(gateway)
    assert len(widths) == 8, widths
    assert widths == sorted(widths), f"the slide must move outward every step: {widths}"
    assert len(set(widths)) == 8, f"every step must be a new width: {widths}"
    assert widths[-1] == 181, (
        "the last step leaves the column its one-column floor *and* the divider its own: a "
        f"183-column window folds to 181, which is what tmux clamps 182 to anyway: {widths}"
    )
    assert widths[0] > 109, f"the first step must move: {widths}"

    names = [call[0] for call in gateway.calls]
    assert names.index("write_console_option") > names.index("resize_console_pane")
    assert names.index("zoom_console_pane") > names.index("write_console_option")


async def test_showing_unzooms_before_it_slides_back() -> None:
    """The mirror, and its order is the mirror too: unzoom first or the slide is invisible."""
    gateway = RecordingConsole(arrangement=_three_pane_console())
    gateway.geometry = (("%0", 181), ("%1", 1), ("", 183))
    gateway.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(gateway)

    await composer.show_panes()

    widths = _slide_widths(gateway)
    assert len(widths) == 8, widths
    assert widths == sorted(widths, reverse=True), f"the slide must come back inward: {widths}"
    assert widths[-1] == 109, f"it lands on the declared projects width: {widths}"

    names = [call[0] for call in gateway.calls]
    assert names.index("zoom_console_pane") < names.index("resize_console_pane")
    # The column's rows last, after the slide has landed (BL-148).
    last_slide = len(names) - 1 - names[::-1].index("resize_console_pane")
    assert "normalize_console_layout" in names[last_slide:], names


async def test_a_fold_whose_zoom_fails_records_the_state_the_next_exchange_will_reach() -> None:
    """The one place the record is deliberately ahead of the window, and the direction matters.

    `hide_panes` writes the option *before* the zoom. If the zoom raises, the record says
    folded over a window that is merely narrow -- and `_reassert_panes` zooms it on the next
    exchange, so the two agree again without anybody pressing anything. The other order would
    leave a failed zoom recorded as *showing* over a window slid to its last two columns, and
    nothing corrects that, because a reassert only ever zooms. Untested until the Stage 2
    review asked why the two methods order themselves differently.
    """
    gateway = RecordingConsole(arrangement=_three_pane_console())

    async def refuse(pane_id: str, *, wanted: bool) -> None:
        gateway.calls.append(("zoom_console_pane", pane_id, wanted))
        raise RuntimeError("the pane went away")

    gateway.zoom_console_pane = refuse  # type: ignore[method-assign]

    await _composer(gateway).hide_panes()

    assert gateway.options["@remote_agents_panes_hidden"] == "1", (
        "a failed zoom recorded the console as showing, which no reassert will ever repair"
    )


async def test_a_second_press_that_wants_what_is_already_done_moves_nothing() -> None:
    """The repeat as it really arrives: a *separate process*, so the in-process flag is clear.

    The key runs `remote-agents console panes`, a fresh interpreter per press, so
    `_PaneSlide.busy` — the guard the unit test below exercises — is always `False` when a real
    second press starts. What the two presses share is the console's file lock, and a lock
    serialises rather than drops: without the re-read under it, the second press re-runs the
    whole fold, unzooming on its first resize and re-zooming at the end. A flicker for nothing.

    Simulated the way it actually happens, by driving two composers that share no process
    state and letting the second start from the record the first left.
    """
    gateway = RecordingConsole(arrangement=_three_pane_console())

    await _composer(gateway).hide_panes()
    assert gateway.options["@remote_agents_panes_hidden"] == "1"
    moved = len(_slide_widths(gateway))

    # A second press, from a process that never saw the first: same record, new composer.
    await _composer(gateway).hide_panes()

    assert len(_slide_widths(gateway)) == moved, (
        "the second press folded an already-folded column, which is a visible flicker"
    )
    assert gateway.options["@remote_agents_panes_hidden"] == "1"


async def test_a_second_unfold_that_wants_what_is_already_done_moves_nothing() -> None:
    """The mirror, on a console that is already showing its column."""
    gateway = RecordingConsole(arrangement=_three_pane_console())
    gateway.options["@remote_agents_panes_hidden"] = ""

    await _composer(gateway).show_panes()

    assert _slide_widths(gateway) == [], "an unfold ran against a console that was not folded"


async def test_the_unfold_lands_where_tmux_puts_the_split_at_any_width() -> None:
    """Not at 183, which is the one width where the wrong formula is also right.

    `main-pane-width 60%` takes its percent of the window **minus the divider column**, so the
    layout the console is declared to have is `(w - 1) * 60 // 100`. At the owner's 183 that is
    109 and so is `w * 60 // 100` — which is why the first version of this arithmetic, and the
    test above it, agreed with tmux at exactly one width and were one column out at every other.
    Measured on tmux 3.4 at each width below, with the same `main-pane-width` +
    `select-layout main-vertical` the console itself sends.
    """
    for window, expected in ((180, 107), (185, 110), (200, 119), (100, 59)):
        gateway = RecordingConsole(arrangement=_three_pane_console())
        gateway.geometry = (("%0", window - 2), ("%1", 1), ("", window))
        gateway.options["@remote_agents_panes_hidden"] = "1"

        await _composer(gateway).show_panes()

        widths = _slide_widths(gateway)
        assert widths[-1] == expected, (
            f"a {window}-column console unfolds to {widths[-1]}, and tmux puts the split at "
            f"{expected}: the fold comes back a column wider than the console it left"
        )


async def test_a_toggle_reads_the_option_and_calls_the_other_one() -> None:
    gateway = RecordingConsole(arrangement=_three_pane_console())
    composer = _composer(gateway)

    await composer.toggle_panes()
    assert gateway.options["@remote_agents_panes_hidden"] == "1"

    gateway.geometry = (("%0", 181), ("%1", 1), ("", 183))
    await composer.toggle_panes()
    assert gateway.options["@remote_agents_panes_hidden"] == ""


async def test_a_toggle_arriving_mid_slide_is_dropped_rather_than_cancelling(caplog) -> None:
    """DEC-008: a repeat is dropped, never a cancel of the one in flight.

    A cancel here is worse than elsewhere: the motion it would interrupt is a sequence of
    resizes, so cancelling mid-slide leaves the split at whatever width the last step reached
    and the option describing a state the window is not in.
    """
    import asyncio

    gateway = RecordingConsole(arrangement=_three_pane_console())
    composer = _composer(gateway)

    first = asyncio.create_task(composer.hide_panes())
    await asyncio.sleep(0)
    second = asyncio.create_task(composer.toggle_panes())
    await asyncio.gather(first, second)

    assert len(_slide_widths(gateway)) == 8, (
        "a second toggle during a slide added resizes; it must be dropped whole"
    )


async def test_a_gateway_that_fails_mid_slide_leaves_the_option_telling_the_truth() -> None:
    """DEC-036: the motion ends in a log line, and the record matches the window.

    The option is what every later reassert believes, so an option written before a slide
    that then failed would fold a console the owner is looking at, on the next exchange, with
    no key pressed.
    """
    gateway = RecordingConsole(arrangement=_three_pane_console())
    composer = _composer(gateway)

    class _Exploding(Exception):
        pass

    calls = {"n": 0}
    original = gateway.resize_console_pane

    async def failing(pane_id: str, width: int) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise _Exploding("the pane went away mid-slide")
        await original(pane_id, width)

    gateway.resize_console_pane = failing  # type: ignore[method-assign]

    await composer.hide_panes()

    recorded = gateway.options.get("@remote_agents_panes_hidden", "")
    assert recorded == "", (
        "the console did not reach the hidden layout, so nothing may claim it did"
    )


# --- the fold survives every exchange -------------------------------------------------------
#
# `swap-pane -d` and `split-window` both unzoom the window silently (measured, tmux 3.4), so
# every path that rearranges panes has to put the fold back. Without this the column reappears
# exactly when the owner displays an agent -- which is the moment they asked for the whole
# window, so the feature would fail on its own use case.


def _zooms(console) -> list[tuple]:
    return [call for call in console.calls if call[0] == "zoom_console_pane"]


def _console_and_a_running_agent() -> tuple[HostedPane, ...]:
    """The console at rest, plus one agent living in its own window -- what `show` exchanges.

    Without the agent's own pane in the arrangement `show` declines before it swaps anything,
    which is correct and is why this fixture exists: a test that omitted it would assert the
    reassert never fired and pass for the wrong reason.
    """
    return _three_pane_console() + (
        HostedPane(
            host=_RUNNING,
            on_console=False,
            window_index=0,
            pane_index=0,
            pane_id="%9",
            session_id=_RUNNING,
        ),
    )


async def test_showing_an_agent_re_applies_the_fold_it_silently_undid() -> None:
    console = RecordingConsole(arrangement=_console_and_a_running_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.show(_RUNNING)

    assert _zooms(console), "the exchange left the console unfolded"
    assert _zooms(console)[-1][2] is True
    swapped = [index for index, call in enumerate(console.calls) if call[0] == "swap_panes"]
    zoomed = [index for index, call in enumerate(console.calls) if call[0] == "zoom_console_pane"]
    assert swapped and zoomed and zoomed[-1] > swapped[-1], (
        "the fold must be re-applied *after* the exchange that undid it"
    )


async def test_a_show_that_gives_up_part_way_still_re_applies_the_fold() -> None:
    """The early return after an exchange, which is the one path that skipped the reassert.

    `show` sends the agent already on screen home first — a real `swap_panes`, and therefore a
    real unzoom — then re-reads and gives up if the slot did not free up. Before this, that
    `return` went straight out past the tail call, so a folded console was left showing its
    column with the record still saying hidden until some later exchange happened to notice.
    The reassert is a `finally` now, which is why this passes.
    """
    other = SessionId.parse("fedcba98-7654-3210-fedc-ba9876543210")
    # The console is showing one agent while a second one waits in its own window: the shape
    # where `show` must send the first home before it can swap the second in.
    console = RecordingConsole(
        arrangement=(
            *_showing_an_agent(),
            HostedPane(
                host=other,
                on_console=False,
                window_index=0,
                pane_index=0,
                pane_id="%11",
                session_id=other,
            ),
        )
    )
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    async def sent_home_but_still_occupied(arrangement, slot) -> bool:
        console.calls.append(("swap_panes", "%pretend", slot.pane_id))
        return True

    composer._send_home = sent_home_but_still_occupied  # type: ignore[method-assign]
    # The re-read returns the same arrangement, so the slot is still an agent's and `show`
    # gives up with its "did not free up" -- the shape a stop landing in that instant makes.

    message = await composer.show(other)

    assert message == "The left pane did not free up. Try again."
    assert _zooms(console) and _zooms(console)[-1][2] is True, (
        "the console gave up after an exchange and left the fold undone"
    )


async def test_a_show_that_raises_after_an_exchange_still_re_applies_the_fold() -> None:
    """The same hole, on the exception path — where `recover` already knew to reassert."""
    console = RecordingConsole(arrangement=_console_and_a_running_agent())
    console.options["@remote_agents_panes_hidden"] = "1"

    async def raise_after_swapping(source: str, target: str) -> None:
        console.calls.append(("swap_panes", source, target))
        raise RuntimeError("the server went away mid-exchange")

    console.swap_panes = raise_after_swapping  # type: ignore[method-assign]

    message = await _composer(console).show(_RUNNING)

    assert message is not None and "could not show" in message
    assert _zooms(console) and _zooms(console)[-1][2] is True, (
        "an exchange that raised part-way left the window unzoomed and the record folded"
    )


def _showing_an_agent() -> tuple[HostedPane, ...]:
    """The console with an agent in its left slot and the surface parked in that agent's own
    window -- the arrangement `show_projects` exists to undo."""
    projects = ConsolePaneSlot.PROJECTS.value
    return tuple(pane for pane in _three_pane_console() if pane.console_slot != projects) + (
        HostedPane(
            host=None,
            on_console=True,
            window_index=0,
            pane_index=0,
            pane_id="%9",
            session_id=_RUNNING,
        ),
        HostedPane(
            host=_RUNNING,
            on_console=False,
            window_index=0,
            pane_index=0,
            pane_id="%0",
            session_id=None,
            surface=True,
            console_slot=projects,
        ),
    )


async def test_returning_the_surface_re_applies_the_fold() -> None:
    console = RecordingConsole(arrangement=_showing_an_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.show_projects()

    assert _zooms(console) and _zooms(console)[-1][2] is True


async def test_an_unfolded_console_is_not_zoomed_by_an_exchange() -> None:
    """The other direction, and the one a careless reassert breaks: no option, no zoom.

    A reassert that zoomed unconditionally would fold the column for an owner who never
    asked, on every agent they displayed.
    """
    console = RecordingConsole(arrangement=_console_and_a_running_agent())
    composer = _composer(console)

    await composer.show(_RUNNING)
    await composer.show_projects()

    assert not [call for call in _zooms(console) if call[2] is True], console.calls


async def test_the_reassert_does_not_slide_because_the_column_was_never_visible() -> None:
    """Folding again after an exchange is a zoom, not a motion.

    The column did not come back on screen -- tmux merely stopped hiding it behind the zoom
    while the panes were swapped -- so an animated slide here would draw a fold the owner
    never saw unfold.
    """
    console = RecordingConsole(arrangement=_console_and_a_running_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.show(_RUNNING)

    assert not [call for call in console.calls if call[0] == "resize_console_pane"], (
        "the reassert slid the panes; it must only re-zoom"
    )


async def test_a_stop_that_returns_the_surface_re_applies_the_fold() -> None:
    """`hide` is wired into every stop, so it is the exchange that fires without a keypress."""
    console = RecordingConsole(arrangement=_showing_an_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.hide(_RUNNING)

    assert _zooms(console) and _zooms(console)[-1][2] is True


async def test_recovery_re_applies_the_fold_it_exchanged_away() -> None:
    """Recovery is a run of exchanges, so it unzooms the window as surely as one does."""
    console = RecordingConsole(arrangement=_showing_an_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.recover()

    assert _zooms(console) and _zooms(console)[-1][2] is True


async def test_the_sessions_reload_re_applies_the_fold_when_it_moves_a_pane() -> None:
    """The exchange nobody pressed a key for: a displayed session dies and `sync` unwinds it.

    Named separately from the keypress paths because it is the one that can fold the console
    back on an owner who is not touching the console at all.
    """
    console = RecordingConsole(arrangement=_showing_an_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    await composer.sync(set())

    assert _zooms(console) and _zooms(console)[-1][2] is True


async def test_recovery_that_fails_part_way_still_re_applies_the_fold() -> None:
    """Its `except` path used to return before the reassert, so a partial recovery unfolded."""
    console = RecordingConsole(arrangement=_showing_an_agent())
    console.options["@remote_agents_panes_hidden"] = "1"
    composer = _composer(console)

    calls = {"n": 0}
    original = console.swap_panes

    async def failing(source_pane: str, target_pane: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("the pane went away mid-recovery")
        await original(source_pane, target_pane)

    console.swap_panes = failing  # type: ignore[method-assign]

    await composer.recover()

    assert _zooms(console) and _zooms(console)[-1][2] is True


async def test_a_show_that_cannot_measure_the_slot_leaves_the_record_describing_it() -> None:
    """The inverse lie: the record must never say "showing" over a window that is folded.

    `hide_panes` orders itself to avoid claiming a fold it did not reach. This is the same
    rule pointing the other way, and it was the direction that was wrong -- the option was
    cleared before anything had been read, so a failed read left the record showing and the
    window hidden, which nothing corrects because the reassert only ever zooms.
    """
    console = RecordingConsole(arrangement=_three_pane_console())
    console.options["@remote_agents_panes_hidden"] = "1"
    console.geometry = ()
    composer = _composer(console)

    await composer.show_panes()

    assert console.options["@remote_agents_panes_hidden"] == "1", (
        "the console is still folded, so the record must still say so"
    )


async def test_a_show_whose_unzoom_fails_leaves_the_record_saying_folded() -> None:
    """The ordering itself, not just the early return: unzoom first, then record.

    With the record cleared first, an unzoom that raises leaves the window folded and the
    option saying it is not -- and nothing corrects that, because `_reassert_panes` only ever
    zooms. The next press would then try to fold an already-folded console.
    """
    console = RecordingConsole(arrangement=_three_pane_console())
    console.options["@remote_agents_panes_hidden"] = "1"
    console.geometry = (("%0", 181), ("%1", 1), ("", 183))
    composer = _composer(console)

    async def failing(pane_id: str, *, wanted: bool) -> None:
        raise RuntimeError("the window went away")

    console.zoom_console_pane = failing  # type: ignore[method-assign]

    await composer.show_panes()

    assert console.options["@remote_agents_panes_hidden"] == "1", (
        "the window is still folded, so the record must still say folded"
    )
    assert "normalize_console_layout" not in [call[0] for call in console.calls]


async def test_ensure_turns_the_mouse_on_and_survives_a_server_that_refuses() -> None:
    """`ensure` sets the mouse, and a refusal costs the mouse rather than the console (BL-098).

    Two claims in one test because they are one decision. The call has to *happen* — the
    integration test proves the gateway's argv reaches a real tmux, and nothing else proves
    the composer ever asks. And it has to happen **outside the answer `ensure` returns**,
    beside the bindings loop and for that loop's stated reason: a key that will not install
    costs the owner that key, not the console, and a mouse setting is the same shape. A
    version that let this raise would turn a cosmetic tmux refusal into "the console could
    not be prepared", which `_enter_console` reads as a reason not to attach at all.

    Asserted on the recorded call rather than on `options`, because what is being checked is
    that the composer *asked* — a double that stored the value without recording the call
    would satisfy an `options["mouse"] == "on"` assertion while `ensure` had never run it.

    The refusing double overrides the one method rather than using `RecordingConsole(error=)`,
    which arms *every* call: that would make `console_exists` raise, `ensure` return False,
    and the test pass for the wrong reason entirely.
    """

    class RefusesTheMouse(RecordingConsole):
        async def write_console_server_option(self, name: str, value: str) -> None:
            self.calls.append(("write_console_server_option", name, value))
            raise RuntimeError("tmux refused the option")

    def _composer(console: RecordingConsole) -> ConsoleComposer:
        return ConsoleComposer(
            console,
            ("remote-agents", "tui"),
            Path("/tmp"),
            panes_command=("true",),
            projects_command=_PROJECTS_COMMAND,
            pane_commands=_PANE_COMMANDS,
            reserved_keys={},
        )

    console = RecordingConsole()
    assert await _composer(console).ensure() is True
    assert ("write_console_server_option", "mouse", "on") in console.calls, (
        "ensure did not turn the mouse on; a console whose active pane is an agent that does "
        "not request mouse then never has it reported at all"
    )

    refusing = RefusesTheMouse()
    assert await _composer(refusing).ensure() is True, (
        "a tmux that refused the mouse option cost the owner the whole console"
    )
    assert ("write_console_server_option", "mouse", "on") in refusing.calls


def _agent_console_window(session_id: SessionId) -> tuple[HostedPane, ...]:
    """The console window while an agent is displayed: its pane is in slot 0, ours parked."""
    return (
        HostedPane(None, True, 0, 0, "%7", session_id, False, ConsolePaneSlot.PROJECTS.value),
        HostedPane(None, True, 0, 1, "%1", None, False, ConsolePaneSlot.SESSIONS.value),
        HostedPane(None, True, 0, 2, "%2", None, False, ConsolePaneSlot.FEED.value),
        # Where the exchange parked our surface: the agent's own session, not the console.
        HostedPane(session_id, False, 0, 0, "%0", None, True, ConsolePaneSlot.PROJECTS.value),
    )


async def test_close_kills_a_resting_console_and_reports_closed() -> None:
    """The ordinary F10: nothing is displayed, so there is nothing to send home."""
    console = RecordingConsole()

    report = await _composer(console).close()

    assert report.outcome is CloseOutcome.CLOSED
    assert report.reason is None
    assert len(named(console, "kill_console")) == 1


class ExchangingConsole(RecordingConsole):
    """A double whose `swap_panes` actually exchanges the two panes' positions.

    The shared `RecordingConsole` records the call and leaves the arrangement alone, which is
    enough for every test that asks *whether* an exchange was ordered. It is not enough here:
    `close()` re-reads the arrangement precisely to find out whether the exchange worked, so
    against the recording double every close would refuse — the fake would be answering "the
    agent is still displayed" for every input, and the refusal test would pass for the wrong
    reason.

    `swap-pane` exchanges the panes, not the slots: each pane takes the other's window and
    position and keeps its own identity. So the two entries trade everything about *where*
    they are and keep everything about *what* they are.
    """

    async def swap_panes(self, source_pane: str, target_pane: str) -> None:
        self.calls.append(("swap_panes", source_pane, target_pane))
        self._raise_if_armed()
        panes = {pane.pane_id: pane for pane in (self._arrangement or ())}
        source, target = panes.get(source_pane), panes.get(target_pane)
        if source is None or target is None:
            return

        def moved(pane: HostedPane, to: HostedPane) -> HostedPane:
            return HostedPane(
                host=to.host,
                on_console=to.on_console,
                window_index=to.window_index,
                pane_index=to.pane_index,
                pane_id=pane.pane_id,
                session_id=pane.session_id,
                surface=pane.surface,
                console_slot=to.console_slot,
            )

        swapped = {source_pane: moved(source, target), target_pane: moved(target, source)}
        self._arrangement = tuple(
            swapped.get(pane.pane_id, pane) for pane in (self._arrangement or ())
        )


async def test_close_sends_a_displayed_agent_home_before_it_kills_the_console() -> None:
    """Order is the whole safety property (DEC-040): the swap must precede the kill.

    A displayed agent's pane lives in the console *window*, so killing the session takes the
    agent with it. Asserting both calls happened would pass on the sequence that destroys an
    agent, so this asserts their positions.
    """
    console = ExchangingConsole(arrangement=_agent_console_window(_RUNNING))

    report = await _composer(console).close()

    verbs = [call[0] for call in console.calls]
    assert report.outcome is CloseOutcome.CLOSED
    assert verbs.index("swap_panes") < verbs.index("kill_console")


async def test_close_refuses_while_an_agent_is_still_in_the_console_window() -> None:
    """Send-home swallows its own failure, so `close` may not trust it — it re-reads.

    `show_projects()` catches everything into a log line, which is right for a key and wrong
    for a teardown: the caller cannot tell a console it emptied from one it did not. So the
    arrangement is read again and any pane in the console's own window still carrying a
    `session_id` refuses the kill (DEC-038 — identity is read off the pane).
    """

    class SendHomeFails(RecordingConsole):
        async def swap_panes(self, source_pane: str, target_pane: str) -> None:
            self.calls.append(("swap_panes", source_pane, target_pane))
            raise RuntimeError("swap refused")

    console = SendHomeFails(arrangement=_agent_console_window(_RUNNING))

    report = await _composer(console).close()

    assert report.outcome is CloseOutcome.REFUSED
    assert report.reason and str(_RUNNING) in report.reason
    assert named(console, "kill_console") == []


async def test_close_reports_nothing_to_close_when_there_is_no_console() -> None:
    """Exit zero, no kill: the state the owner asked for is the state they are in."""
    console = RecordingConsole(exists=False)

    report = await _composer(console).close()

    assert report.outcome is CloseOutcome.NOTHING_TO_CLOSE
    assert named(console, "kill_console") == []


async def test_close_writes_no_record_because_the_composer_holds_no_store() -> None:
    """DEC-036, asserted on the seam rather than on a double that could not be called anyway.

    "The fake store records zero calls" is unreachable here: `ConsoleComposer` takes a
    `ConsolePort` and nothing else, so there is no store to hand it. That absence *is* the
    property, so it is asserted where it lives — on the constructor's signature, and on the
    complete record of what `close()` touched.
    """
    import inspect

    parameters = set(inspect.signature(ConsoleComposer.__init__).parameters)
    assert not {name for name in parameters if "store" in name or "repository" in name}

    console = ExchangingConsole(arrangement=_agent_console_window(_RUNNING))
    await _composer(console).close()

    # Every verb `close()` reached, and they are all on the console port.
    assert set(call[0] for call in console.calls) <= {
        "console_exists",
        "pane_arrangement",
        "swap_panes",
        "kill_console",
        "console_zoomed_pane",
        "console_pane_geometry",
        "resize_console_pane",
        "zoom_console_pane",
        "read_console_option",
    }


async def test_close_refuses_for_an_agent_anywhere_in_the_console_window() -> None:
    """ "Any pane" of the console window, which is the half a slot-shaped check would miss.

    Added because a mutant survived: narrowing `_displayed_agents` to `pane_index == 0` passed
    all 778 application tests, so nothing was holding the property the design actually states.
    The slot is where an *exchange* puts an agent; it is not the only place a pane can be. An
    operator can `split-window` by hand into the console window, and a crashed exchange can
    leave a marked pane at any index — and `kill-session` would take every one of them.
    """
    displaced = HostedPane(None, True, 0, 0, "%0", None, True, ConsolePaneSlot.PROJECTS.value)
    stray = HostedPane(None, True, 0, 3, "%9", _STARTING, False, None)
    console = ExchangingConsole(arrangement=(displaced, stray))

    report = await _composer(console).close()

    assert report.outcome is CloseOutcome.REFUSED
    assert report.reason and str(_STARTING) in report.reason
    assert named(console, "kill_console") == []


async def test_close_survives_a_console_that_vanishes_before_the_verify() -> None:
    """A console gone between the existence check and the verify is `closed`, never an error.

    `console_exists()` is read outside the arrangement lock, so a second `close()` or a
    hand-typed `kill-session` can remove the console in between. Nothing downstream can tell
    `closed` from `nothing to close` — both exit zero and neither flashes — so the label is
    left imprecise and the property that matters is pinned here instead: the race produces a
    clean answer rather than a traceback or a refusal.

    Raised as an Important by Task 1.3's Tier-1 review.
    """

    class VanishesAfterTheCheck(RecordingConsole):
        async def pane_arrangement(self) -> tuple[HostedPane, ...]:
            self.calls.append(("pane_arrangement",))
            # An absent server answers with an empty arrangement rather than raising, which
            # is the same shape as "the console is gone" (see the gateway's own tests).
            return ()

    console = VanishesAfterTheCheck()

    report = await _composer(console).close()

    assert report.outcome is CloseOutcome.CLOSED
    assert report.reason is None


# --- console facelift sub-plan 2 Task 2.1: the console wears the function-key bar ----------------


def _status_bar():
    from remote_agents.ports.console import StatusBarKey, StatusBarPalette

    keys = (StatusBarKey(1, "help", "help", needs_selection=False, refused_while_typing=False),)
    palette = StatusBarPalette(*(["#000000"] * 8))
    return keys, palette


def _barred_composer(console: RecordingConsole) -> ConsoleComposer:
    return ConsoleComposer(
        console,
        ("remote-agents", "tui"),
        Path("/tmp"),
        panes_command=("true",),
        projects_command=_PROJECTS_COMMAND,
        pane_commands=_PANE_COMMANDS,
        reserved_keys={},
        status_bar=_status_bar,
    )


class _BarConsole(RecordingConsole):
    async def install_status_bar(self, keys, palette) -> None:
        self.calls.append(("install_status_bar", keys, palette))


async def test_ensure_installs_the_status_bar_after_the_panes() -> None:
    console = _BarConsole(exists=False)

    assert await _barred_composer(console).ensure() is True

    names = [call[0] for call in console.calls]
    assert ("install_status_bar", *_status_bar()) in console.calls
    assert names.index("install_status_bar") > names.index("create_console")


async def test_a_status_bar_that_will_not_install_costs_the_bar_and_not_the_console(
    caplog,
) -> None:
    """The mouse's shape (BL-098): a refused setting is logged, never an unusable console."""

    class RefusesTheBar(_BarConsole):
        async def install_status_bar(self, keys, palette) -> None:
            self.calls.append(("install_status_bar", keys, palette))
            raise RuntimeError("tmux refused the status format")

    console = RefusesTheBar()

    assert await _barred_composer(console).ensure() is True
    assert any("status bar" in record.getMessage() for record in caplog.records)


async def test_a_composer_with_no_status_bar_installs_none() -> None:
    """The bot's hide-only composer and every scratch composition: nothing to draw, no call."""
    console = _BarConsole()

    assert await _composer(console).ensure() is True
    assert not named(console, "install_status_bar")


# --- console facelift sub-plan 3 Task 2.3: the layout follows the client (owner decision) -------


class _HookedConsole(RecordingConsole):
    async def install_layout_hooks(self, main_percent, column) -> None:
        self.calls.append(("install_layout_hooks", main_percent, tuple(column)))


async def test_ensure_installs_the_layout_hooks_against_the_sessions_pane() -> None:
    """Re-applied on every attach and resize: the console is often built at 80x24 before a
    client exists, and tmux then stretches the panes unevenly (107/92 at 200x50, measured)."""
    console = _HookedConsole(arrangement=_three_pane_console())

    assert await _composer(console).ensure() is True

    hooks = [call for call in console.calls if call[0] == "install_layout_hooks"]
    assert hooks == [("install_layout_hooks", 60, (("%1", 40),))], hooks


def test_the_column_names_only_the_sessions_share() -> None:
    """The limits pane sizes itself to its content; the feed takes what is left."""
    from remote_agents.application.console import CONSOLE_COLUMN
    from remote_agents.ports.console import ConsolePaneSlot

    assert CONSOLE_COLUMN == ((ConsolePaneSlot.SESSIONS, 40),)


async def test_layout_hooks_that_will_not_install_cost_the_hooks_and_not_the_console(
    caplog,
) -> None:
    class Refuses(RecordingConsole):
        async def install_layout_hooks(self, main_percent, column) -> None:
            raise RuntimeError("tmux said no")

    assert await _composer(Refuses(arrangement=_three_pane_console())).ensure() is True
    assert "layout" in caplog.text


async def test_a_rebuild_re_issues_the_layout_hooks_with_the_new_pane_ids() -> None:
    projects = ConsolePaneSlot.PROJECTS.value
    survivors = tuple(pane for pane in _three_pane_console() if pane.console_slot != projects)
    console = _HookedConsole(arrangement=survivors)

    await _composer(console).ensure()

    hooks = [call for call in console.calls if call[0] == "install_layout_hooks"]
    normalized = [call for call in console.calls if call[0] == "normalize_console_layout"]
    assert normalized and hooks, console.calls
    assert hooks[0][1:] == normalized[0][1:]


# --- F2 is Settings, opened in the projects pane (2026-10-01) ------------------------------


async def test_the_settings_key_runs_the_projects_command_to_fetch_the_surface_home() -> None:
    """F2 brings the surface home when an agent holds the left slot, as F12 does."""
    console = RecordingConsole()
    await _composer(console).ensure()

    by_key = {
        call[1]: (call[2], call[3])
        for call in named(console, "install_console_binding")
        if call[4] is ConsoleKeyTable.ROOT
    }
    assert by_key["F2"] == (ConsoleBindingAction.SHOW_SETTINGS, _PROJECTS_COMMAND)


async def test_show_settings_hands_the_key_to_the_projects_pane() -> None:
    """What `,` and the palette do in a right-hand pane: Settings opens on the left."""
    console = RecordingConsole(arrangement=_three_pane_console())

    await _composer(console).show_settings()

    assert named(console, "press_in_console_pane") == [("press_in_console_pane", "%0", "F2")]


async def test_show_settings_presses_nothing_without_a_settings_key() -> None:
    """A composer built without the Settings binding has no key to hand over."""
    console = RecordingConsole(arrangement=_three_pane_console())
    composer = ConsoleComposer(
        console,
        ("remote-agents", "tui"),
        Path("/tmp"),
        projects_command=_PROJECTS_COMMAND,
        pane_commands=_PANE_COMMANDS,
        bindings=(),
    )

    await composer.show_settings()

    assert named(console, "press_in_console_pane") == []


@pytest.mark.parametrize("standing", (True, False))
async def test_exists_answers_what_the_console_port_reads(standing: bool) -> None:
    assert await _composer(RecordingConsole(exists=standing)).exists() is standing


async def test_a_console_that_cannot_be_read_counts_as_absent() -> None:
    """`ensure` then meets the same fault and says so; a raise here would be a traceback."""

    class Unreadable(RecordingConsole):
        async def console_exists(self) -> bool:
            raise RuntimeError("tmux did not answer")

    assert await _composer(Unreadable()).exists() is False
