"""Presentation-side console operations the application arranges panes with.

A deliberately separate port from `terminal.py`: everything here is about *showing* sessions
— the console session, its panes, the keys it binds — and none of it may ever become
something a session's lifecycle depends on (DEC-006). The tmux adapter's gateway satisfies
this protocol structurally.

It described "composing tabs" until Sub-plan 3's Task 2.4 retired that mechanism. The
vocabulary is panes now: split them, mark them with what they are, exchange one for another.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol, runtime_checkable

from remote_agents.domain.models import SessionId


class ConsolePaneSlot(Enum):
    """Which of the console's panes a pane is — by what it *is*, not where it sits.

    **The count lives in this enum and is not written out anywhere.** It said "three" here
    while carrying four members, having gained `LIMITS` on 2026-08-31, and a live test that had
    spelled `3` out was red on `main` for four days behind the opt-in flag. Prose restating the
    size of the thing it is describing is a second declaration that nothing keeps true.

    Position answers "which pane is the left slot", which is the question an exchange asks.
    It cannot answer "which pane is missing", because a console down to two panes has two
    positions and three candidates. So each pane carries its slot as a pane-scoped mark, the
    same mechanism and the same reason as the projects surface's own (DEC-040): a pane is
    found by what it is, and an exchange carries the mark with it.

    `PROJECTS` keeps the value `surface`, which is what the mark already held when it named
    only one pane. That is a wire value, so a console already running on this host keeps
    decoding after an upgrade. Renaming it would strand such a console rather than damage it:
    its projects pane carries a mark, so nothing would adopt it, and nothing would rebuild
    beside it either — the slot would simply read as missing forever. A free compatibility win
    for the cost of one member whose name and value differ.
    """

    PROJECTS = "surface"
    SESSIONS = "sessions"
    LIMITS = "limits"
    FEED = "feed"


class ConsoleKeyTable(Enum):
    """Which tmux key table a console binding goes in — and it decides what the key costs.

    An enum rather than the two strings, beside `ConsolePaneSlot` and `ConsoleBindingAction`
    for the same reason they are enums: the value reaches tmux argv, so it is chosen from a
    closed set rather than passed as text (DEC-001's typed ports). The failure it forecloses is
    quiet — `"Prefix"` type-checks, passes every test that does not construct it, raises at
    install time, and is then swallowed by `ConsoleComposer`'s "the console stands without it",
    leaving a console that looks fine with a key that does nothing but a log line.
    """

    ROOT = "root"
    """`bind-key -n`, the table with no prefix, whose budget DEC-093 sets. The cost of each
    table is argued once, at `application/console.py` `ConsoleBinding.table`."""

    PREFIX = "prefix"
    """`bind-key -T prefix`, the table behind the prefix key. The cost of each table is argued
    once, at `application/console.py` `ConsoleBinding.table`."""


class ConsoleBindingAction(Enum):
    """What one console binding does — a closed set, not a description.

    Root *and* prefix: `SHOW_PROJECTS`, `SHOW_SETTINGS` and `FORWARD_FUNCTION_KEY` are
    root-only and `TOGGLE_PANES` is prefix-only, each refused in the other table where it is
    built. Which
    table a binding goes in is `ConsoleKeyTable`, not this.

    A binding's action decides tmux argv, so it is chosen from here rather than passed as
    free text (DEC-001).

    **Two members were removed.** The Alt layer's forwarding action bound one prefix key per
    Alt chord and retired with that layer: it existed because a chord typed inside a displayed
    agent reached the agent instead of the console, and a root function key does not have that
    problem. The other: A `FOCUS_NEXT_PANE` action bound a second root key
    to `select-pane -t :.+`, on the premise that a displayed agent consumes the prefix key
    along with everything else the owner types. That premise is false — tmux intercepts the
    prefix in the *client*, before any key reaches the pane, so `prefix + o` already cycles
    the console's panes and costs no agent anything. The action is removed rather than
    left unbound: an unbindable member invites the next author to spend a key on the argument
    that was just disproved.
    """

    CYCLE_SESSION = "cycle_session"
    PROVIDER_KEY = "provider_key"
    SHOW_HELP = "show_help"
    SHOW_ADD_PROJECT = "show_add_project"
    FORWARD_FUNCTION_KEY = "forward_function_key"
    """Deliver one function key to whichever pane should have it, decided at press time.

    The console's general forwarding action (`SHOW_SETTINGS` keeps its reservation branch for
    one key): a root key with three destinations, chosen from the marks on the pane the owner
    is actually in:

    * one of the console's own panes — the surface running there owns the key;
    * an agent whose provider declares the key in `reserved_keys` — the agent binds it already,
      so the console hands it over instead of stealing it;
    * anything else — the sessions pane, which is the position the layer exists for.

    **Root is what it costs and what it buys.** A root binding is a key every pane on this
    socket can never receive (DEC-041's currency), which is precisely why the second branch has
    to exist: without it, binding F2 here would take OpenCode's model switch away from an owner
    who never asked the console for anything. It is root rather than prefix because the one
    position the layer is for — inside a displayed agent, which owns that pane's keyboard
    (DEC-040) — is the one a prefix binding could only reach by being pressed twice.

    The reservation reaches this action from the provider's own descriptor through the registry
    (DEC-070); the codec never holds a list of its own.
    """

    SHOW_PROJECTS = "show_projects"
    """Return the projects surface to the console's left slot, wherever an exchange left it.

    It runs *our own program* rather than a tmux command, and that much is forced: tmux can
    select a window by itself, but it cannot read our pane marks and work out which exchange
    brings the surface home. Under the tab model this key was `select-window 0`, which under
    the swap model selects the window the owner is already on.
    """

    SHOW_WAITING = "show_waiting"
    """Bring Projects to the left and open the list of sessions awaiting input."""

    FRESH_SESSION = "fresh_session"
    CONFIRM_FORCE = "confirm_force"
    """Forward to the active console pane, focusing Sessions when invoked inside an agent."""

    SHOW_SETTINGS = "show_settings"
    """Open Settings in the projects pane, from whichever pane the owner pressed it in.

    The owner asked for it on 2026-10-01: Settings opened in whichever right-hand pane was
    active, squeezed into a third of the column, and they wanted it on the left only. So the
    key no longer goes back to the pane it was pressed in, as every forward does. It goes to
    the projects surface, which is brought home first when an agent holds the left slot, and
    that pane is selected so the owner's next key reaches the screen that just opened.

    It keeps the forward's reservation branch: an agent whose provider declares the key
    (OpenCode, `F2`, DEC-070) still receives it when its own pane is the active one.
    """

    TOGGLE_PANES = "toggle_panes"
    """Fold the console's right column off the edge, or bring it back — whichever it is not.

    Prefix-only, and refused in the root table: every root key is argued for one at a time
    against what it takes from the owner's agents, and a fold is a convenience the console
    works perfectly well without. A key that costs every agent on this server a
    keystroke forever has to be the difference between a usable console and a trap; this one
    is the difference between a wide agent and a full-width one.

    Like `SHOW_PROJECTS`, it runs *our own program*, and for a sharper version of the same
    reason. tmux can zoom a pane by itself — `prefix z` still does, instantly, and is left
    bound — but the fold is a measured slide, then a zoom, then a window option that every
    later exchange re-applies, because `swap-pane -d` silently unzooms the window. None of
    that is expressible as a key binding, so the key runs the composer that owns it.
    """


@dataclass(frozen=True, slots=True)
class HostedPane:
    """One pane, where it is being shown, and whose it is — the whole arrangement, per pane.

    The composer derives every answer it needs from a tuple of these rather than holding
    any of them: which pane is in the left slot, which agent is displayed there, and where
    the surface that used to be there is parked. That is not tidiness — a second writer can
    stop the displayed session and a crash can leave the panes anywhere, so an answer taken
    once is an answer nothing will correct.
    """

    host: SessionId | None
    """The **managed session** whose window is showing this pane, or None for any other host.

    Not necessarily the session that owns the pane — that is the point of the swap model: an
    agent's pane can be hosted by the console while its own session hosts the surface that was
    displaced. Decoded to an identity by the adapter rather than reported as a terminal's
    session name, because a composer that matched on names would be spelling one adapter's
    conventions in the application layer (DEC-001). Presentation only, never a lifecycle
    input, for the reason `TerminalObservation.host_session` states.
    """

    on_console: bool
    """Whether the console itself is the host. The third answer `host` cannot give: the
    console is not a managed session and never will be — its name is outside the managed
    namespace by construction, which is what keeps lifecycle code from addressing it."""

    window_index: int
    pane_index: int
    """Position within the window, which is what the left slot *is*. A pane id names a pane
    and follows it out of the console on the next exchange; the slot stays where it is."""

    pane_id: str

    session_id: SessionId | None
    """The identity this pane carries **in its own right**, or None.

    None covers the two cases a caller must not tell apart by guessing: a pane that is not a
    managed agent at all (a console surface, an operator's split), and a pane whose session
    is marked under the old session-scoped schema, which names no pane and cannot be
    displayed by exchange. An inherited mark is never reported here — it says which session's
    window a pane sits in, which `host` already answers (DEC-038).
    """

    surface: bool = False
    """Whether this pane is the console's own projects surface, by its own mark.

    The counterpart to `session_id` for the pane on the other end of every exchange. An agent
    is found by the identity it carries; the surface has to be findable the same way, because
    after an exchange it is living in some agent's window and "the pane with no identity" is
    not an answer there — an operator's split makes two of those. Marked, it is exactly one.
    """

    console_slot: str | None = None
    """Which of the console's panes this is, by its own mark, or None for anything else.

    Declared last because the adapter builds this dataclass positionally from one listing
    line, so field order here *is* the wire order there.

    A string rather than a `ConsolePaneSlot` on purpose: the value is decoded from a tmux
    option this process did not necessarily write. A console left running from an older
    version, or one a future version marks differently, has to decode as "not a slot I know"
    rather than raise in the middle of parsing a listing every caller depends on.
    """


PANES_HIDDEN_OPTION = "@remote_agents_panes_hidden"
"""Whether the console's right column is folded away, kept as a window option of ours.

**Not tmux's own zoom flag, and that is the load-bearing choice.** Measured on tmux 3.4:
`swap-pane -d` -- the console's agent exchange (DEC-040) -- and `split-window` -- its rebuild
-- both leave `window_zoomed_flag` at 0 without saying so. A hidden state stored as the zoom
flag would therefore pop the column back into view every time the owner displayed an agent,
which is precisely when they asked for the whole window. This option survives both, and the
composer re-applies the zoom from it.

Namespaced because the console window is not this project's alone to write options on: tmux
requires a user option to begin with `@`, and the rest says whose.
"""


SESSION_SELECTED_OPTION = "@remote_agents_session_selected"
"""`1` while the sessions pane's cursor rests on a row, `0` or unset otherwise (DEC-094 (2)).

Read by the console's status bar (DEC-105) to dim the session keys. A flag beside the selection
option rather than a test of it, because the bar's format can only compare, and an empty
selection and a stale one must both read as "nothing to act on"."""

PANE_PROTECTED_OPTION = "@remote_agents_protected"

TYPING_OPTION = "@remote_agents_typing"
"""`1` while a text entry holds the keyboard (the rename box, a new project's name).

The bar dims the keys the entry screens refuse there (the commitment check `_offers_session_key`
makes ahead of `_position_kind`), and its right end says how to get out: `esc cancels`."""

REMOTE_CONTROL_OPTION = "@remote_agents_remote_control"
"""The full bar's Remote Control words, styled, exactly as the limits pane reads them."""

REMOTE_CONTROL_COMPACT_OPTION = "@remote_agents_remote_control_compact"
"""The compact bar's `RC` and one mark per provider: `●` on, `○` off, `?` unknown, `!` broken."""

#: Every option the status bar reads and a pane publishes. A publisher must also clear what it
#: set, or the bar goes on stating a fact the pane that knew it is no longer there to correct.
STATUS_BAR_OPTIONS = (
    SESSION_SELECTED_OPTION,
    TYPING_OPTION,
    REMOTE_CONTROL_OPTION,
    REMOTE_CONTROL_COMPACT_OPTION,
)


@dataclass(frozen=True, slots=True)
class StatusBarKey:
    """One function key as the console's status bar draws it (DEC-105).

    A port value because the bar is built by the tmux adapter from the key table the TUI
    adapter owns, and adapters do not import each other: the composition root hands the table
    across in this shape.
    """

    number: int
    label: str
    """The full bar's words, with the console's own labels applied (`close console`)."""
    short: str
    """The compact bar's one word."""
    needs_selection: bool
    """Dimmed while the sessions cursor rests on nothing (F3 F4 F6 F8 F9)."""
    refused_while_typing: bool
    """Dimmed while a text entry holds the keyboard (F2 F7 F8 F9)."""
    bound: bool = True
    """False for F11 alone: drawn dim on the full bar, dropped from the compact one."""


_HEX_COLOUR = frozenset("0123456789abcdefABCDEF")


@dataclass(frozen=True, slots=True)
class StatusBarPalette:
    """The bar's colours, resolved from the active theme to `#RRGGBB`.

    tmux cannot read a Textual variable, so the theme is resolved on the TUI side and the
    values travel here. Each is checked, because each is interpolated into a tmux style.
    """

    bar: str
    text: str
    key: str
    dim: str
    muted: str
    on: str
    off: str
    #: The window behind the panes. Not drawn by the bar: the terminal is painted it while a
    #: client is attached, so the pixels below the last row match the console.
    window: str

    def __post_init__(self) -> None:
        for name in ("bar", "text", "key", "dim", "muted", "on", "off", "window"):
            value = getattr(self, name)
            if len(value) != 7 or value[0] != "#" or not set(value[1:]) <= _HEX_COLOUR:
                raise ValueError(f"a status bar colour is #RRGGBB, got {name}={value!r}")


class RemoteControlTone(Enum):
    """How one provider's Remote Control reading is marked on the bar (R6, DEC-010).

    The glyph carries the state and the colour repeats it, so neither is the only signal.
    """

    ON = "on"
    OFF = "off"
    BROKEN = "broken"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RemoteControlMark:
    """One provider's Remote Control reading, in the limits pane's own words."""

    provider: str
    word: str
    tone: RemoteControlTone


@runtime_checkable
class ConsolePort(Protocol):
    """Window-level operations on the one console session."""

    async def console_exists(self) -> bool: ...

    async def create_console(self, dashboard_command: tuple[str, ...], cwd: Path) -> None: ...

    async def kill_console(self) -> None:
        """Remove the console session, and nothing else (DEC-096).

        **The only destructive verb on this port**, and the reason it is safe to have one is
        that it is narrow rather than careful: it names the console container and takes no
        argument, so there is no target a caller could get wrong. What makes a *call* safe is
        upstream — `ConsoleComposer.close()` sends a displayed agent home, re-reads the
        arrangement, and refuses to reach this verb at all while a pane in the console window
        still carries a `session_id` (DEC-040, DEC-038).

        **A console that is already gone is not an error.** Two presses of F10, or a deploy
        running `console close` twice, both arrive here with nothing to kill and both mean the
        thing the verb exists to achieve. An absent server says the same: the dedicated server
        is what holds the console.

        No session record is read or written by this or by any caller of it — the console is
        presentation and nothing depends on it (DEC-036). Every managed session on the server
        outlives this call.
        """
        ...

    async def split_console_pane(
        self,
        target_pane: str,
        command: tuple[str, ...],
        cwd: Path,
        *,
        vertical: bool,
        percent: int,
        before: bool = False,
    ) -> str: ...

    async def install_console_binding(
        self,
        key: str,
        action: ConsoleBindingAction,
        command: tuple[str, ...] = (),
        table: ConsoleKeyTable = ConsoleKeyTable.ROOT,
        *,
        reserved_keys: Mapping[str, frozenset[str]] | None = None,
    ) -> None: ...

    async def tagged_console_bindings(self, table: ConsoleKeyTable) -> frozenset[str]:
        """The keys in `table` whose binding the console itself installed (its tagged note).

        An untagged binding -- tmux's own default or the owner's -- is never among them.
        """
        ...

    async def remove_console_binding(self, table: ConsoleKeyTable, key: str) -> None: ...

    async def console_zoomed_pane(self) -> str | None: ...

    async def display_message(self, text: str) -> None: ...

    async def pane_arrangement(self, *, live_only: bool = False) -> tuple[HostedPane, ...]: ...

    async def swap_panes(self, source_pane: str, target_pane: str) -> None: ...

    async def focus_pane(self, pane_id: str) -> None: ...

    async def press_in_console_pane(self, pane_id: str, key: str) -> None:
        """Select one of the console's own panes and hand it one function key.

        `send-keys` writes into the pane's pty and never consults a key table, so the key
        reaches the surface running there rather than re-entering the console's own binding.
        """
        ...

    async def rehome_agent_pane(self, session_id: SessionId, pane_id: str) -> None:
        """Recreate an agent's own session and move its pane there from the console window.

        For an agent whose home window is gone, so there is nothing to swap it with. The
        caller guarantees the console window keeps other panes, so the move empties nothing.
        """
        ...

    async def rejoin_console_pane(
        self,
        pane_id: str,
        beside_pane: str,
        *,
        vertical: bool,
        percent: int,
        before: bool = False,
    ) -> None:
        """Move one of the console's own panes back into the console window.

        The operation `swap_panes` cannot express, and the difference is the whole reason this
        exists: a swap *trades*, so it needs something on the far end worth having. When the
        agent that displaced a console pane has its pane **destroyed** -- a cleanup, a force
        stop -- there is nothing left in that window to trade with, and exchanging anyway would
        send a second console pane out to replace the first. The console then shrinks by one
        pane per stop, which is exactly what was observed.

        A move takes one pane and no partner, so it puts the console back together without
        exiling anything. What it leaves behind is a window with no panes, which tmux destroys
        along with the defunct session that held it -- the session being ended already, that is
        the wanted end state rather than a side effect.

        Sized and placed like a split (`vertical`, `percent`, `before`) because it is filling
        the position a split would have built, and the caller is `CONSOLE_LAYOUT` either way.
        """

    async def mark_console_slot(self, pane_id: str, slot: ConsolePaneSlot) -> None: ...

    async def publish_selection(self, session_id: SessionId | None) -> None:
        """Record which session the console's sessions pane has highlighted.

        Console state rather than pane identity, and session-scoped for that reason — the
        codec's `SELECTED_SESSION_OPTION` carries the argument against DEC-038. `None` means
        the cursor rests on nothing and must be published as such: an unpublished clear leaves
        the last selection standing, which is the one thing a key in another pane must never
        act on (DEC-052, DEC-062).
        """
        ...

    async def read_selection(self) -> SessionId | None:
        """The session the console has selected, or `None` when nothing is.

        Never cached. One read per key press is the price of never acting on a stale
        selection, and it is a `show-options` against a local socket.
        """
        ...

    async def holds_console_slot(self, pane_id: str) -> bool:
        """Whether this pane is, *right now*, one of the console's own.

        The read side's gate, and it is deliberately two facts rather than one. A pane holds a
        slot mark **and** is shown by the console session: the mark alone is not enough, because
        under DEC-040 the mark travels with the pane — an exchange parks the projects pane in the
        agent's own window and it keeps the mark it was given. Nor is the session alone enough:
        the console window hosts a displaced agent's pane, which is on `ra-console` and is not
        one of ours.

        Asked per press rather than once per process, because an exchange moves a pane while the
        process that owns it keeps running: an answer taken at start-up is wrong for exactly the
        case this exists to refuse.

        Why the read side needs a gate the write side did not: `hosting_mode` classifies by tmux
        socket name, so a plain `remote-agents tui` on the console's server is CONSOLE too, and
        would otherwise answer from the real console's selection from a window that is not one of
        its panes. Two of the keys that resolve through it end a session without asking
        (DEC-018), so who may read the selection is doing the job the confirmation is not.
        """
        ...

    async def normalize_console_layout(
        self, main_percent: int, column: Sequence[tuple[str, int]]
    ) -> None: ...

    async def console_pane_geometry(self) -> tuple[tuple[str, int], ...]:
        """Every console pane's id and width, plus the window's, as `(id, width)` pairs with
        the window under the id `""`.

        One read rather than a call per question, because a slide computed from two reads
        taken a moment apart is a slide computed from a layout that no longer exists.
        """
        ...

    async def resize_console_pane(self, pane_id: str, width: int) -> None:
        """Set one console pane's width in whole columns.

        Raises on failure; the composer catches and writes the log line, which is where
        DEC-036 puts it for every other console verb.
        """
        ...

    async def zoom_console_pane(self, pane_id: str, *, wanted: bool) -> None:
        """Put the window into the wanted zoom state on `pane_id`, or leave it alone.

        Takes the *wanted* state rather than "toggle", because every caller here knows which
        state it wants and tmux's own verb is a toggle -- the reassert after an exchange would
        otherwise undo itself whenever it was already right.
        """
        ...

    async def read_console_option(self, name: str) -> str:
        """One console window option's value, or the empty string when it was never set."""
        ...

    async def write_console_option(self, name: str, value: str) -> None:
        """Write one console window option. Raises; the composer owns the log line."""
        ...

    async def write_console_server_option(self, name: str, value: str) -> None:
        """Write one **global session** option on our own tmux server. Raises; composer logs.

        Separate from `write_console_option` rather than a flag on it, because the two differ
        in more than scope: that one writes `@`-namespaced user options against the console
        *window*, this one writes tmux's own options against the whole server, and the
        adapter guards them by different rules (a namespace prefix there, an allowlist here).
        One method taking a scope argument would have to carry both guards and pick between
        them, which is the shape that lets a caller reach the wrong one.
        """
        ...

    async def install_status_bar(
        self, keys: Sequence[StatusBarKey], palette: StatusBarPalette
    ) -> None:
        """Give the console session its function-key bar (DEC-105). Raises; the composer logs."""
        ...

    async def install_layout_hooks(
        self, main_percent: int, column: Sequence[tuple[str, int]]
    ) -> None:
        """Re-apply the console layout on every client attach and resize. Raises; logged."""
        ...

    async def publish_session_selected(self, selected: bool | None) -> None:
        """Tell the status bar whether the sessions cursor rests on a row; `None` unsets it."""
        ...

    async def publish_typing(self, typing: bool | None, *, pane_id: str | None = None) -> None:
        """Tell the status bar whether a text entry holds the keyboard; `None` unsets it."""
        ...

    async def publish_remote_control(
        self, marks: Sequence[RemoteControlMark] | None, palette: StatusBarPalette
    ) -> None:
        """Give the status bar the Remote Control readings, styled; `None` unsets them."""
        ...
