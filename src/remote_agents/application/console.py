"""Show one agent beside the console's own panes, and never touch lifecycle.

The composer is pure presentation policy over `ConsolePort`: what the console window is
made of (three panes — projects, sessions, feed), how a session is shown (its pane is
**exchanged** into the left slot, and whatever was there goes to live in that agent's own
window until it is swapped back), how an interrupted arrangement is returned to rest, and
which root keys the console spends.

**It used to be about tabs.** A session was shown by linking its window into the console as
a tab; that mechanism retired with Sub-plan 3's Task 2.4, along with `sync`'s linking half,
`open`'s tab route and the direct client switch behind it. `open` is `show` now. An
architecture test keeps the verbs out of the codec so the mechanism cannot return quietly.

Two rules are load-bearing. **Console failure degrades, never dictates** — every method here
catches, logs and returns, and nothing that escapes is ever treated as lifecycle: a broken
console costs the owner the arrangement, never a launch, a stop, or a record (DEC-006 applied
to presentation). And **the composer writes no records** — it reads the caller's session
projections and moves panes.

The one thing the swap model added to that bargain is written down rather than discovered:
presentation now holds a pane a session's process lives in, so killing the console takes the
agent it is displaying with it (DEC-040's first accepted cost).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from remote_agents.application.console_lock import ConsoleArrangementLock, ConsoleBusy
from remote_agents.domain.models import SessionId, SessionRecord, SessionState
from remote_agents.ports.console import (
    PANES_HIDDEN_OPTION,
    ConsoleBindingAction,
    ConsoleKeyTable,
    ConsolePaneSlot,
    ConsolePort,
    HostedPane,
    StatusBarKey,
    StatusBarPalette,
)

_LOG = logging.getLogger(__name__)

#: The one root-table key the console takes. It brings the projects surface back to the left
#: slot; under the tab model it selected the dashboard window instead. A root binding costs
#: every agent this key, so it is a function key nothing curated uses.
JUMP_HOME_KEY = "F12"

#: The prefix-table key that folds the right column away and brings it back.
#:
#: Not part of the root budget above, and the distinction is the whole reason this key could be
#: taken at all: a prefix binding is invisible to every pane, because tmux intercepts the prefix
#: in the *client* (DEC-041's own finding). `h` for hide, unshifted, and it collides with
#: nothing: this is the only binding left in the prefix table and tmux's own defaults leave
#: `h` unbound.
#: `prefix z` — tmux's instant zoom — is deliberately left alone beside it: it is the same
#: destination without the motion, and it costs nothing to keep.
FOLD_PANES_KEY = "h"


@dataclass(frozen=True, slots=True)
class ConsolePane:
    """One of the console's panes: what it is, what runs in it, and where it goes.

    The count is `ConsolePaneSlot`'s and is not restated here; it was "three" in this file
    while the enum carried four."""

    slot: ConsolePaneSlot
    #: Which console pane this one splits off when it has to be built.
    splits_from: ConsolePaneSlot
    vertical: bool
    #: The share of the pane being split that the **new** pane takes, which is what `-l N%`
    #: means to tmux. Probed on 3.4: at 200x50 these give 119/80 columns and 33/16 rows.
    percent: int
    #: Whether the new pane goes before its target rather than after.
    before: bool = False
    #: Whether this pane may **adopt** the console's existing unmarked pane instead of being
    #: split. True for exactly one: the pane the window is created with, which is unmarked at
    #: that moment and is also what a console predating the slot marks consists of.
    adopts_the_created_pane: bool = False


#: The console window, declared once. Projects left at ~60% of the width, then the right-hand
#: column top to bottom: sessions, agent limits, feed.
#:
#: The feed splits off the **sessions** pane rather than the projects pane, and that is not
#: interchangeable: splitting the left one twice would put the feed underneath projects and
#: leave the sessions list running the full height of the right-hand column.
#:
#: **Limits sits between sessions and the feed, which is the position the owner asked for in
#: those words.** It splits off the *sessions* pane, after the feed has already left it, so the
#: new pane lands below sessions and above the feed. Splitting the **feed** put it in the same
#: place for a third of the feed's rows -- and the feed only has a third of the column, so the
#: pane the owner reads four short lines in came out four rows tall while the notifications
#: under it lost a third of theirs. Probed on tmux 3.4 at 183x44: `-l 33%` off sessions then
#: `-l 30%` off the feed gives 29/4/9 rows; 15% of what the feed left sessions gives 23/4/15.
#:
#: **The pane is as tall as its content, and it says so itself** (the console facelift). The
#: 15% split is only where it starts: once it has drawn, the limits pane asks tmux for exactly
#: the rows it measured (`console_fit_pane`), taking them from the feed below. Its content grew
#: when its border came back and when the stacked week bars arrived at narrow widths, so a
#: fixed share either clipped it (3 rows at 100x30, measured) or left it blank.
CONSOLE_LAYOUT: tuple[ConsolePane, ...] = (
    ConsolePane(
        ConsolePaneSlot.PROJECTS,
        # Normally the pane the window was created with, which it adopts. `splits_from` is
        # the *rebuild* route, for the console whose projects process died while the other
        # two panes lived: there is nothing to its left, so it is split off the sessions
        # pane with `-b` to land back on the correct side.
        ConsolePaneSlot.SESSIONS,
        vertical=False,
        percent=60,
        before=True,
        adopts_the_created_pane=True,
    ),
    ConsolePane(ConsolePaneSlot.SESSIONS, ConsolePaneSlot.PROJECTS, vertical=False, percent=40),
    ConsolePane(ConsolePaneSlot.FEED, ConsolePaneSlot.SESSIONS, vertical=True, percent=35),
    ConsolePane(ConsolePaneSlot.LIMITS, ConsolePaneSlot.SESSIONS, vertical=True, percent=15),
)


#: What the right-hand column is put back to after a **rebuild**, top pane first, as a share of
#: the window height -- `resize-pane -y`'s unit, which is not the split's `-l` unit, so these
#: numbers and `CONSOLE_LAYOUT`'s describe the same bands and cannot be swapped for each other.
#:
#: The limits pane is deliberately **absent**: the last pane named here takes its rows from the
#: ones below it, so what the two named panes leave is what the limits pane gets, and a
#: `resize-pane` aimed at the bottom pane of a column works against the pane *above* it instead
#: (probed on 3.4). That is exactly how a console rebuilt with a limits pane came out with an
#: even column -- `select-layout main-vertical` divides the right column evenly, only the feed
#: was named, and naming the bottom pane changed nothing at all: 14/15/13 rows on a 44-row
#: window, the limits pane as tall as the sessions list. Named top-down, it lands 23/4/15,
#: which is what a fresh build produces.
#:
#: **The sessions share alone since the console facelift.** The design's budget at 200x50 is
#: sessions 15 rows of the window's 49, the limits pane its content (7 rows), and the feed the
#: rest. The limits pane sizes its own tmux pane to what it draws, which takes its rows from the
#: feed below it, so the feed is what is left and neither of them is named here. *Was:* 31%
#: (15 of 49 rows), and before that sessions 53%, feed 35%.
#:
#: **40% since 2026-10-01**, at the owner's ask: a taller sessions list, paid for by the feed.
#: On a 44-row window that is 17 sessions rows instead of 13, and the feed gives up the four.
CONSOLE_COLUMN: tuple[tuple[ConsolePaneSlot, int], ...] = ((ConsolePaneSlot.SESSIONS, 40),)


@dataclass(frozen=True, slots=True)
class ConsoleBinding:
    """One key the console takes, and the argument for spending it."""

    key: str
    action: ConsoleBindingAction
    why: str
    """Why this key is worth what it costs, in the terms the cost is paid in.

    Not documentation for its own sake. A root binding is a key **every agent on this server
    can never receive**, in every session, for as long as it is bound — so a binding without
    an argument is a key taken from the owner's agents by accident. This field is what the
    plan's gate reads when it asks whether the budget is worth its price.
    """
    table: ConsoleKeyTable = ConsoleKeyTable.ROOT
    """Which tmux key table this goes in, and it decides what the key *costs*.

    `root` is `bind-key -n`: no prefix, so the key is one every agent on this server can never
    receive, for as long as it is bound. DEC-041 fixed that budget at one and this sub-plan
    extends it to the function row and session arrows. Each key carries its rationale above.

    `prefix` costs an agent **nothing**. tmux intercepts the prefix key in the client, before
    any key reaches a pane, so a prefix binding takes nothing from anybody — which is why the
    fold key is affordable and every root key has to be argued for. A `why` is still required
    here: the cost is not zero, it is paid in the owner's memory rather than in their agents'
    keyboards.
    """


#: F1–F10, F12 and both Alt arrows are the console's direct controls (DEC-150).
#: The provider's native F2 is reachable behind the configured tmux prefix.
_FORWARD_COST = "Use the console command from a displayed agent or any control pane."

_FORWARDED_FUNCTION_KEYS: tuple[str, ...] = (
    # F2 is Settings, bound below: it goes to the projects pane rather than the active one.
    "F5",
    "F8",
    "F10",
    # F11 is the terminal's. See the set's own note above.
)

CONSOLE_BINDINGS: tuple[ConsoleBinding, ...] = (
    ConsoleBinding(
        JUMP_HOME_KEY,
        ConsoleBindingAction.SHOW_PROJECTS,
        "The route back from a displayed agent, and the one console operation tmux cannot "
        "perform by itself: bringing the surface home is an exchange chosen from our own "
        "pane marks, so the key has to run our program. It is the one member of this row "
        "that is not a forward, and it keeps that shape now the rest of the row exists: F12 "
        "means *go home to the projects list* on both sides of the boundary -- the console "
        "exchanges the pane, and off a console the surface's own F12 returns to projects "
        "within the process. The owner presses one key and gets one idea either way.",
    ),
    ConsoleBinding(
        "F2",
        ConsoleBindingAction.SHOW_SETTINGS,
        "Open Settings on the left, including when OpenCode is focused.",
    ),
    ConsoleBinding("F1", ConsoleBindingAction.SHOW_HELP, "Open Help in the visible left pane."),
    ConsoleBinding("F3", ConsoleBindingAction.TOGGLE_PANES, "Hide or show the right column."),
    ConsoleBinding("F4", ConsoleBindingAction.SHOW_WAITING, "Show waiting sessions on the left."),
    ConsoleBinding(
        "F9", ConsoleBindingAction.CONFIRM_FORCE, "Show the stop confirmation on the left."
    ),
    ConsoleBinding("F6", ConsoleBindingAction.FRESH_SESSION, "Replace the current session."),
    ConsoleBinding("F7", ConsoleBindingAction.SHOW_ADD_PROJECT, "Open Add Project on the left."),
    ConsoleBinding("M-Left", ConsoleBindingAction.CYCLE_SESSION, "Show the previous session."),
    ConsoleBinding("M-Right", ConsoleBindingAction.CYCLE_SESSION, "Show the next session."),
    ConsoleBinding(
        "F2",
        ConsoleBindingAction.PROVIDER_KEY,
        "Send native F2 to the agent.",
        table=ConsoleKeyTable.PREFIX,
    ),
    *(
        ConsoleBinding(key, ConsoleBindingAction.FORWARD_FUNCTION_KEY, _FORWARD_COST)
        for key in _FORWARDED_FUNCTION_KEYS
    ),
)


def console_panes_binding() -> ConsoleBinding:
    """The fold key, declared apart from the root budget because it costs a different thing.

    **Deliberately not in `CONSOLE_BINDINGS`.** That tuple is the root set a reader must not
    see grow without an argument; folding the column is a convenience the console works
    perfectly well without, so it goes where a convenience can be afforded — the prefix table,
    which takes nothing from any agent. Declared as its own function rather than appended to
    the row for the same reason in the other direction: it is not a function key, carries no
    forwarding, and would be invisible inside a comprehension over that row.

    Like the projects key, the *command* it runs is the composition root's to supply — which
    entry point folds the panes is composition policy, exactly as which entry point is the
    dashboard is.
    """
    return ConsoleBinding(
        FOLD_PANES_KEY,
        ConsoleBindingAction.TOGGLE_PANES,
        "The whole window for the agent, and the dashboard back when it is wanted. Costs no "
        "agent a keystroke — tmux takes the prefix in the client — and costs the owner one "
        "letter behind the prefix they already press to detach. It is a prefix key rather "
        "than a root one because the console is entirely usable without it: the fold is the "
        "difference between a wide agent and a full-width one, which is not worth a key every "
        "agent on this server can never receive (DEC-041).",
        table=ConsoleKeyTable.PREFIX,
    )


#: How many exchanges `recover` will make before reporting that the console did not settle.
#: Each pass puts one pane where it belongs, so a console with a handful of agents settles in
#: a handful; the bound exists for the permutation that does not, which must end in a report
#: rather than in a loop.
_RECOVERY_PASSES = 8


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """What a recovery pass did, with what it could not do kept separately.

    Two tuples rather than one list of sentences, because a caller that has to tell "I moved
    this" from "I could not move this" by reading English will eventually get it wrong — and
    the wrong way round is an announcement telling the owner their console was repaired when
    it was not. `settled` is the single question most callers actually have.
    """

    moved: tuple[str, ...]

    blocked: tuple[str, ...]
    """What recovery could not put right, in words meant for the owner rather than a log.

    Not the complement of `moved`: it also carries things that need a *person* rather than an
    exchange — an orphaned session left holding a dead console's surface, say — which is why a
    report can be `settled` and still have entries here."""

    settled: bool
    """Whether the console's own arrangement is at rest. Says nothing about `blocked`."""


class CloseOutcome(StrEnum):
    """What `close()` did, in the three answers the owner can act on differently."""

    CLOSED = "closed"
    REFUSED = "refused"
    NOTHING_TO_CLOSE = "nothing to close"


@dataclass(frozen=True, slots=True)
class CloseReport:
    """The teardown's answer: what happened, and — when it refused — why.

    Three outcomes rather than a bool, because the caller spends them differently: `closed`
    and `nothing to close` are both exit zero and silent (the owner asked for a gone console
    and has one), while `refused` has to reach the owner's eyes, since the symptom otherwise
    is a key that did nothing.
    """

    outcome: CloseOutcome

    reason: str | None = None
    """Owner-facing words, set only on `refused`. Why the console is still standing."""


@dataclass(frozen=True, slots=True)
class _Unwind:
    """One exchange that moves the console towards rest, and how to describe it."""

    source: str
    target: str
    note: str


@dataclass(frozen=True, slots=True)
class _Reclaim:
    """One pane of the console's, moved back in rather than exchanged for something.

    The other kind of move, and it is a separate type because it is a separate operation: an
    `_Unwind` is a trade and needs a partner, this takes a pane and no partner. Carrying the
    layout's own placement (`vertical`, `percent`, `before`) because the pane is filling the
    position a split would have built.
    """

    pane_id: str
    beside: str
    vertical: bool
    percent: int
    before: bool
    note: str


@dataclass(frozen=True, slots=True)
class _Rehome:
    """One agent's pane, moved out of the console into its recreated home window.

    The third kind of move. An `_Unwind` trades and a `_Reclaim` brings a console pane in;
    this takes an agent out when its own window is gone, so there is nothing to trade with.
    """

    pane_id: str
    session_id: SessionId
    note: str


#: The states whose session is still worth having on screen, for `sync`'s stale check.
#:
#: **UNTRUSTED is here for the reason the whole state exists.** DEC-047 splits the trust
#: question by where the pane is: the bot asks it, and the local surface deliberately offers
#: no Trust row *because the console has the agent's pane in its left slot and the dialog is
#: already in front of the owner*. Leaving UNTRUSTED out of this set made `sync` read a
#: trust-blocked session as no longer live and unwind the surface back to the projects list
#: on the next sessions reload -- pulling the dialog off screen within ten seconds of the
#: launch that raised it, and taking the premise of DEC-047 with it.
_DISPLAYABLE = frozenset({SessionState.RUNNING, SessionState.STARTING, SessionState.UNTRUSTED})


class ConsoleComposer:
    """Build the console's panes, show one agent in the left slot; degrade on failure."""

    def __init__(
        self,
        console: ConsolePort,
        dashboard_command: tuple[str, ...],
        working_directory: Path,
        *,
        projects_command: tuple[str, ...],
        panes_command: tuple[str, ...] = (),
        pane_commands: Mapping[ConsolePaneSlot, tuple[str, ...]] | None = None,
        bindings: tuple[ConsoleBinding, ...] = CONSOLE_BINDINGS,
        reserved_keys: Mapping[str, frozenset[str]] | None = None,
        arrangement_lock: Path | None = None,
        status_bar: Callable[[], tuple[Sequence[StatusBarKey], StatusBarPalette]] | None = None,
    ) -> None:
        self._console = console
        self._dashboard_command = dashboard_command
        self._working_directory = working_directory
        # Which entry point returns the projects surface is composition policy, exactly as
        # which entry point *is* the dashboard is — so it arrives the same way rather than
        # being spelled inside the adapter that runs it.
        #
        # **Required, with no default**, and that is worth the churn it cost. It defaulted to
        # `()` for one release of this branch, and the console it produced could not be
        # ensured at all: `console_binding_args` refuses a projects binding with nothing to
        # run, so `ensure` raised, caught its own exception, and returned False. Every unit
        # test passed, because the composer helper supplied a command; six live tests failed,
        # because they did not. A console with no way back from a displayed agent is not a
        # degraded console, it is a trap — so it is not constructible.
        if not projects_command:
            raise ValueError("a console needs the command that returns its projects surface")
        self._projects_command = projects_command
        # What the fold key runs, on the same argument: which entry point folds the panes is
        # composition policy. **Optional, unlike the projects command, and checked against the
        # bindings rather than against nothing** — a composer that takes no fold key needs no
        # fold command, and most of them do not. But one that takes the key and has no command
        # is the trap `projects_command` already paid for: `console_binding_args` refuses it,
        # `ensure` catches the refusal by design (a key must not cost the owner a console), and
        # what the owner gets is a console that looks perfectly well with a key that answers
        # and does nothing. Refused here, where the contradiction is visible, rather than in a
        # log line nobody reads.
        if not panes_command and any(
            binding.action is ConsoleBindingAction.TOGGLE_PANES for binding in bindings
        ):
            raise ValueError(
                "a console that binds the fold key needs the command that folds its panes"
            )
        self._panes_command = panes_command
        # Which keys each provider's agent already binds, so a forward hands one over instead
        # of taking it (DEC-070: the declaration is the provider's, this only carries it).
        #
        # **Required the moment a forward is bound, and refused rather than defaulted**, which
        # is the same trap `projects_command` and `panes_command` each paid for once. The
        # default here would be `{}` -- a perfectly valid mapping meaning "no agent reserves
        # anything" -- so a composition root that forgot to pass it would build a console that
        # comes up, installs every key, and quietly steals OpenCode's F2 from the owner. No
        # exception, no log line, and the only symptom is a key doing the wrong thing in one
        # agent. This task's own Tier-1 review predicted exactly that, so the omission is made
        # loud where it is visible instead of silent where it is not.
        if reserved_keys is None and any(
            binding.action
            in (ConsoleBindingAction.FORWARD_FUNCTION_KEY, ConsoleBindingAction.SHOW_SETTINGS)
            for binding in bindings
        ):
            raise ValueError(
                "a console that forwards function keys needs the reservations to pass through; "
                "pass reserved_keys={} only to state that no provider reserves one"
            )
        self._reserved_keys = dict(reserved_keys or {})
        # One command per pane. Absent, `ensure` builds the **one-pane** console it always
        # built, running `dashboard_command` — which is still a real shape (a bare terminal
        # running the combined dashboard) and is what every caller that predates the layout
        # gets. Production supplies all three.
        self._pane_commands = dict(pane_commands or {})
        self._bindings = bindings
        # One lock over every arrangement decision. Each of them reads the arrangement and
        # then acts on it, two or more awaited round-trips apart, so two overlapping callers
        # can both decide against the same stale reading: `ensure` splitting a fourth pane for
        # a slot the other call is already building, or `show` exchanging against a slot that
        # has since been vacated. It was named `_links` when the decisions were about linking
        # windows, and the name has outlived the mechanism.
        #
        # **Cross-process once `arrangement_lock` names a file**, which production always does.
        # The bot's stop path now steps the console aside before destroying a pane, so there
        # are two processes arranging these panes rather than one — and an `asyncio.Lock` says
        # nothing about the other. `console_lock` carries the whole argument, including what
        # two stale readings produce, which is a live agent in a stranger's window rather than
        # an untidy screen. Without a path it is the in-process lock this always was, which is
        # what every test and every scratch composition gets.
        self._links = ConsoleArrangementLock(arrangement_lock)
        # The function-key bar (DEC-105): what to draw, asked for when `ensure` installs it.
        # A callable rather than values because both halves are the surface's -- the key table
        # and the owner's theme -- and the composition root that knows them is also the one the
        # bot composes through, which must never load the terminal library to build a composer
        # it only hides with. `None` draws nothing, which is every composer but the console's.
        self._status_bar = status_bar

    async def _unbind_retired_keys(self) -> None:
        """Unbind every key this console tagged that it no longer emits (BL-096).

        A release that drops a key used to leave it bound on the owner's long-lived server until
        tmux restarted. Each binding now carries a `remote-agents:` note, so after installing its
        own the composer reads the tagged keys in both tables and unbinds the rest. **Only
        tagged keys**: tmux's own defaults and anything the owner bound are untagged, and an
        owner who rebinds one of ours without `-N` drops our note (measured on tmux 3.4). Like
        the installs, a failure is logged and costs nothing else.

        The fold key is kept whether or not this composer binds it. It is declared apart from
        the root budget, so a composer built without it (the default) must not take it from the
        one the composition root builds with it, on the same server.
        """
        keep = {(binding.table, binding.key) for binding in self._bindings}
        fold = console_panes_binding()
        keep.add((fold.table, fold.key))
        for table in (ConsoleKeyTable.ROOT, ConsoleKeyTable.PREFIX):
            try:
                tagged = await self._console.tagged_console_bindings(table)
            except Exception:
                _LOG.exception("the console could not read its own %s keys", table.value)
                continue
            for key in sorted(tagged):
                if (table, key) in keep:
                    continue
                try:
                    await self._console.remove_console_binding(table, key)
                except Exception:
                    _LOG.exception("the retired console key %s could not be unbound", key)
                else:
                    _LOG.info("unbound the retired console key %s (%s)", key, table.value)

    async def exists(self) -> bool:
        """Whether a console is standing now. A read that fails is no: `ensure` then says why."""
        try:
            return await self._console.console_exists()
        except Exception:
            _LOG.exception("could not read whether the console exists")
            return False

    async def ensure(self) -> bool:
        """Make the console exist, with its panes and its keys; say whether it is usable.

        Idempotent, and it has to be: a second terminal running `remote-agents` calls this
        against a console that already exists, and so does every start after the first. What
        that costs is a read — the arrangement — because "does this console have its three
        panes" cannot be answered by whether the *session* exists.

        A missing pane is rebuilt off a pane that is still there. What is **not** rebuilt is a
        slot that is only apparently missing: while an agent is displayed, the projects
        surface is alive and parked in that agent's own window, so it is found there rather
        than built a second time — and a console reduced to nothing but a displayed agent has
        no console-side pane to split from at all, which `recover` reports rather than
        guessing at.
        """
        try:
            async with self._links:
                if not await self._console.console_exists():
                    first = self._pane_commands.get(
                        ConsolePaneSlot.PROJECTS, self._dashboard_command
                    )
                    await self._console.create_console(first, self._working_directory)
                await self._build_panes()
        except Exception:
            _LOG.exception("the console could not be ensured; the surface degrades")
            return False
        # Bindings after, and **outside** the answer this returns. A key that will not install
        # costs the owner that key; it does not cost them the console, whose three panes are
        # by now built and running. Inside the try above it did: `ensure` answered False, and
        # `_enter_console` reads False as "could not be prepared" and refuses to attach — so a
        # console standing perfectly well went unreachable because one `bind-key` failed.
        # Caught by the Stage 2 gate evaluator, against a test whose *name* already said this
        # was the intended behaviour while its assertion said the opposite.
        for binding in self._bindings:
            # Three actions run a program of ours, so this is a mapping rather than a
            # conditional: an action absent from it takes no command, which is what a
            # function-key forward needs (it derives its own from the key it is bound to).
            # The Settings key runs the projects command, to bring the surface home first.
            command = {
                ConsoleBindingAction.SHOW_PROJECTS: self._projects_command,
                ConsoleBindingAction.SHOW_SETTINGS: self._projects_command,
                ConsoleBindingAction.SHOW_WAITING: self._projects_command,
                ConsoleBindingAction.SHOW_ADD_PROJECT: self._projects_command,
                ConsoleBindingAction.SHOW_HELP: self._projects_command,
                ConsoleBindingAction.FRESH_SESSION: self._projects_command,
                ConsoleBindingAction.CONFIRM_FORCE: self._projects_command,
                ConsoleBindingAction.TOGGLE_PANES: self._panes_command,
            }.get(binding.action, ())
            try:
                await self._console.install_console_binding(
                    binding.key,
                    binding.action,
                    command,
                    binding.table,
                    reserved_keys=self._reserved_keys,
                )
            except Exception:
                _LOG.exception(
                    "the console key %s could not be installed; the console stands without it",
                    binding.key,
                )
        await self._unbind_retired_keys()
        # The mouse, here and **outside the answer** for exactly the reason the bindings are:
        # a setting that will not apply costs the owner the mouse, it does not cost them the
        # console. Idempotent, so it reaches a console built before this existed on the next
        # start rather than only a freshly created one -- which is the whole point, since the
        # consoles that need it most are the long-lived ones (BL-098).
        #
        # Why the console sets it at all, when tmux's default is `off`: with `off`, tmux
        # enables terminal mouse reporting only for the **active** pane's application, and
        # this console's resting state is an agent displayed in the left slot. An agent that
        # does not ask for mouse means tmux never asks the terminal to report it, so clicking
        # a surface pane does nothing at all. The three surfaces do ask for it.
        try:
            await self._console.write_console_server_option("mouse", "on")
        except Exception:
            _LOG.exception("the console mouse setting could not be applied; clicks may not land")
        # The bar, outside the answer for the mouse's reason: a status format tmux will not
        # take costs the owner the bar, never the console. Re-issued on every `ensure`, so a
        # console built before the bar existed wears it from the next entry on.
        if self._status_bar is not None:
            try:
                await self._console.install_status_bar(*self._status_bar())
            except Exception:
                _LOG.exception("the console status bar could not be installed; keys still work")
        # The layout hooks, outside the answer for the same reason: a hook tmux refuses costs
        # the owner an even layout after a resize, never the console. Issued with the pane ids
        # this console has now, so a rebuilt pane is named from the next entry on.
        try:
            column = _column_resizes(await self._console.pane_arrangement())
            projects = next(
                spec for spec in CONSOLE_LAYOUT if spec.slot is ConsolePaneSlot.PROJECTS
            )
            if column:
                await self._console.install_layout_hooks(projects.percent, column)
        except Exception:
            _LOG.exception("the console layout hooks could not be installed; resize by hand")
        return True

    async def _build_panes(self) -> tuple[str, ...]:
        """Bring the console window up to its declared layout, adding only what is missing.

        Works from **marks**, not positions. Position answers which pane is the left slot —
        the question an exchange asks — and it cannot answer which pane is *missing*, because
        a console down to two panes has two positions and three candidates. A Tier-1 review
        found what that costs: reading the leftmost survivor as "the created pane, simply
        unmarked" re-marked a live **sessions** pane as the projects surface whenever the
        projects pane was the one that died, losing the surface permanently and silently.
        Only a pane carrying no mark at all may be adopted.

        Three rules make the rest of it fall out:

        - **A slot is present if any pane anywhere carries its mark**, not just a pane in the
          console. While an agent is displayed the projects surface is alive and parked in
          that agent's own window, so looking only at the console would report it missing and
          build a second one beside the agent.
        - **Only the console's own unmarked left-slot pane is adopted.** That is the pane the
          window was created with, and it is also what a console predating the marks consists
          of. A pane carrying an agent's identity is never adopted, and neither is an
          operator's hand-split pane sitting somewhere other than the slot.
        - **A parent must be a pane in the console window.** The projects surface parked in an
          agent's window is a valid parent by mark and a terrible one in fact — splitting off
          it would put a console pane inside the agent's session.

        Returns what it cannot put right, in the owner's words. Today that is one thing: a
        **duplicated slot**. Two panes claiming to be the sessions list is not a state this
        method can reach on its own, but it is reachable — the lock is per-process, and every
        pane surface calls `ensure` at start, so two overlapping callers reading the same
        stale arrangement can each split for the same missing slot. It is reported rather
        than repaired because repairing means killing a pane, and a pane this composer did
        not certainly create is not its to kill. Found by the final gate's evaluator, on a
        console that had five panes in it.
        """
        if not self._pane_commands:
            return ()
        arrangement = await self._console.pane_arrangement()
        rebuilt = False
        # Every marked pane, wherever it is being hosted — see the first rule above.
        by_slot = {pane.console_slot: pane for pane in arrangement if pane.console_slot}
        left = _left_slot(arrangement)
        adoptable = (
            left
            if left is not None and left.console_slot is None and left.session_id is None
            else None
        )
        for spec in CONSOLE_LAYOUT:
            command = self._pane_commands.get(spec.slot)
            if command is None or spec.slot.value in by_slot:
                continue
            if spec.adopts_the_created_pane and adoptable is not None:
                await self._console.mark_console_slot(adoptable.pane_id, spec.slot)
                by_slot[spec.slot.value] = adoptable
                adoptable = None
                continue
            parent = by_slot.get(spec.splits_from.value)
            if parent is None or not parent.on_console:
                # Nothing console-side to split from. Either the neighbour is missing too, or
                # it is the surface parked in an agent's window. `recover` reports such a
                # console rather than this method guessing at it.
                continue
            pane_id = await self._console.split_console_pane(
                parent.pane_id,
                command,
                self._working_directory,
                vertical=spec.vertical,
                percent=spec.percent,
                before=spec.before,
            )
            await self._console.mark_console_slot(pane_id, spec.slot)
            rebuilt = True
            # Enough of a pane for the next iteration to split off. `pane_index` is
            # deliberately not synthesized: nothing downstream of this loop reads it, every
            # later call re-reads the arrangement from tmux, and a made-up index that looked
            # authoritative is how a future reader starts depending on it.
            by_slot[spec.slot.value] = HostedPane(
                host=None,
                on_console=True,
                window_index=parent.window_index,
                pane_index=-1,
                pane_id=pane_id,
                session_id=None,
                console_slot=spec.slot.value,
            )

        duplicated = sorted(
            slot.value
            for slot in ConsolePaneSlot
            if sum(1 for pane in arrangement if pane.on_console and pane.console_slot == slot.value)
            > 1
        )

        # Only after an actual rebuild, and that condition is the point. A rebuilt pane
        # inherits the shape of whatever it was split from, not the shape it is meant to
        # have — kill the projects pane and the one that replaces it is a box in the corner
        # with the feed running the full width beneath, which the Stage 2 gate evaluator
        # measured on real tmux. Normalizing on *every* `ensure` would fix that and undo any
        # resize the owner made on purpose, on a call that happens every time a second
        # terminal runs `remote-agents`.
        if rebuilt:
            column = _column_resizes(by_slot.values())
            projects = next(
                (spec for spec in CONSOLE_LAYOUT if spec.slot is ConsolePaneSlot.PROJECTS), None
            )
            if column and projects is not None:
                await self._relayout(projects.percent, column)
        return tuple(
            f"the console has more than one {slot} pane; nothing here removes one, so kill "
            f"the console and run `remote-agents` again to rebuild it"
            for slot in duplicated
        )

    async def settle(self, resident_pane: str | None = None) -> RecoveryReport:
        """Complete the console's panes, mark its surface, and return it to rest. **Start only.**

        `resident_pane` is the caller's own pane — `$TMUX_PANE` — and it is checked rather
        than trusted. "Hosted by the console" is decided by the socket name, which is true of
        *every* pane on this server: a second console pane, an operator's hand-split, or an
        agent's own. Any of them running the dashboard would call this, and the repair below
        would evict an agent the owner is reading in the real console. Only the process
        sitting in the left slot is the console's surface, and only it may settle the console.
        Passed `None`, the check is skipped — which is what the tests that drive the composer
        directly want, and what a caller that genuinely cannot know its pane gets.

        Separate from `ensure` because the two have different callers and only one of them is
        a start. `ensure` makes the console *exist* and is called by anything that needs it to
        — including a second terminal re-entering an already-running console, which is not a
        start at all. `recover`'s whole premise is that nothing has been displayed yet, so
        running it on a re-entry would evict an agent the owner in the other terminal is
        deliberately looking at, reported as a log line and nothing else. Folded into `ensure`
        that is exactly what happened.

        So this belongs to the process that is *resident in the console's window* — the one
        for which "console start" is true — and to nothing else.

        Neither half can fail a caller: a console whose surface cannot be marked, or whose
        arrangement cannot be unwound, is still a console. The report is returned so the
        caller can tell the owner what could not be put right; discarding it is what makes an
        unsettled console a log-file secret.
        """
        if resident_pane is not None:
            slot = _left_slot(await self._console.pane_arrangement())
            if slot is None or slot.pane_id != resident_pane:
                _LOG.debug(
                    "not settling: this process is in pane %s, not the console's left slot",
                    resident_pane,
                )
                return RecoveryReport((), (), settled=False)
        adopted: tuple[str, ...] = ()
        try:
            # Panes first: a console short of one cannot be returned to rest around it, and a
            # duplicated slot is something only this pass ever notices. Deliberately **not**
            # under `self._links` — unlike `ensure`'s call — because only the process resident
            # in the left slot reaches here, so there is one caller by construction rather
            # than by locking. If that guard is ever relaxed, this needs the lock.
            adopted = (*await self._build_panes(), *await self._adopt_surface())
        except Exception:
            _LOG.exception("the console could not be built or marked; recovery may not find it")
        # A rebuild is `split-window`, which unzooms the window as surely as an exchange does.
        # `recover` below re-asserts too, and the double is free: the zoom verb reads the flag
        # first and issues nothing when the window is already where it should be.
        await self._reassert_panes()
        report = await self.recover()
        for note in report.moved:
            _LOG.info("console recovery: %s", note)
        for note in adopted:
            _LOG.warning("console: %s", note)
        # Carried in `blocked` rather than flipping `settled`: the console's own arrangement
        # genuinely is at rest, and saying otherwise would make every later start report a
        # problem the console cannot fix. `blocked` is what the owner is shown, which is the
        # point — `settled` is about the arrangement, `blocked` is about what needs a person.
        return RecoveryReport(report.moved, (*report.blocked, *adopted), settled=report.settled)

    async def sync(self, records: tuple[SessionRecord, ...]) -> None:
        """Notice what the other writer did to the session the console is displaying.

        All that is left of what used to keep a tab per live session. The tabs are gone, and
        with them the linking and unlinking; what remains is the half that matters under the
        swap model — a session can stop displaying without this process being told. The bot
        does step the console aside before its own stops (DEC-005, and
        `bootstrap._private_boundary`, which builds it a composer for that one operation), so
        the common case is covered at the source. What reaches here is the residue: a hide
        that hit its cap, a console too degraded to arrange, or a pane that ended without
        either writer asking. This pass is where the console finds out, and
        `_restore_stale_display` is what puts the projects surface back.
        """
        try:
            live = {record.session_id for record in records if record.state in _DISPLAYABLE}
            await self._restore_stale_display(live)
        except Exception:
            _LOG.exception("the console could not be reconciled; it may lag by one pass")

    async def _restore_stale_display(self, live: set[SessionId]) -> None:
        """Bring the surface back when the session it stepped aside for is no longer live.

        **The other writer's half of the stop story (DEC-005).** Both writers ask the console
        to move first (`hide`) — the local surface through its own composer, the bot through
        the one `bootstrap._private_boundary` builds it for that single operation. Neither
        ask is guaranteed to land: it is capped at 2s, it degrades to nothing on a host whose
        console cannot be arranged, and a pane can end without either surface asking at all.
        In those cases the session ends and the console is left displaying the result with
        nothing to tell it, so the console has to notice — and `sync` already runs on every
        sessions reload, which makes it the pass that notices.

        **What says "not at rest" is where the surface is, not what the slot holds.** The
        obvious rule — "the slot holds a session that has ended" — only catches the graceful
        case, where `remain-on-exit` leaves a dead pane still carrying its mark. A force stop
        removes the pane outright, so tmux shifts a console pane of its own into position 0
        and the slot reads as unremarkable while the surface sits in a window whose session is
        gone. Asking after the surface catches both.

        The refusal is what makes this safe to run on every reload: a slot holding a **live**
        displayed session is left alone. Without it the console would yank itself back to the
        projects list under an owner who was reading an agent.

        **The rule itself is `_slot_unwind`'s, not a second copy of it.** This method decides
        only the one thing that is its own: whether the slot's occupant is still *live*, which
        `recover` never has to ask because at start nothing is legitimately displayed. What
        counts as rest, and which arrangements can be exchanged away without exiling a pane,
        is one rule with one home — written twice, the copies drifted, and the copy here was
        the one that would trade a console pane away into a defunct session.

        **Read, decide and act under one lock hold**, like every other method here that moves
        a pane. Deciding outside it and swapping inside is a stale read, and the stale answer
        is not merely useless — it is dangerous: `show` can complete in the gap, after which
        the two remembered pane ids name entirely different places, and swapping them blindly
        puts a **live agent's pane into another session's window**. From there a stop of that
        other session destroys its window and takes the displaced agent with it. The pane ids
        this method holds are only true for as long as nothing else is exchanging.
        """
        async with self._links:
            arrangement = await self._console.pane_arrangement()
            # Before the live check, because it never touches the slot: an agent stranded in
            # the column with no window of its own is wrong whatever the slot is showing.
            rehome = _rehome_plan(arrangement)
            if rehome is not None:
                await self._rehome(rehome)
                arrangement = await self._console.pane_arrangement()
            slot = _left_slot(arrangement)
            if slot is not None and slot.session_id is not None and slot.session_id in live:
                return
            # The stop that destroyed what the console was displaying is exactly what this
            # pass exists to notice, and until now it could only notice the half a swap can
            # fix. A pane the other writer destroyed leaves nothing to swap *with*, so the
            # console stayed a pane short until it was restarted -- reported once, at debug,
            # by the branch below, which is to say not reported. It is put back here instead.
            reclaim = _reclaim_plan(arrangement)
            if reclaim is not None:
                await self._reclaim(reclaim)
                _LOG.info("console: %s", reclaim.note)
                arrangement = await self._console.pane_arrangement()
            step, blocked = _slot_unwind(arrangement)
            if step is not None:
                await self._console.swap_panes(step.source, step.target)
                _LOG.info("console: %s", step.note)
        for note in blocked:
            # Debug, not warning: `sync` runs on the surface's own refresh timer, so a console
            # that is permanently a pane short would otherwise repeat the same line for as
            # long as it is open. `settle` reports the same state once, at start, where the
            # owner can act on it.
            _LOG.debug("console: %s", note)
        # This path exchanges panes without anybody pressing anything -- it runs on the
        # sessions reload whenever a displayed session dies -- so it unzooms the window like
        # any other exchange and has to put the fold back.
        await self._reassert_panes()

    async def open(self, session_id: SessionId) -> str | None:
        """Show one session in the console — which, under the swap model, *is* `show`.

        Kept as a name rather than folded away because it is what the surface's one open seam
        calls, and "open this session" is the caller's vocabulary. What it used to mean —
        link the session's window into the console as a tab, select it, and fall back to
        switching the client — went with the tab mechanism (DEC-040). The fallback went with
        it too: DEC-039 recorded that a client switch lands on whatever occupies the vacated
        window rather than on the agent, so it was never a degraded route to the same place.
        """
        return await self.show(session_id)

    async def show(self, session_id: SessionId) -> str | None:
        """Put one agent's pane in the console's left slot; answer with why, if it could not.

        **The return value is the whole point of this signature.** Everything here degrades to
        a log line by design (DEC-040), and the TUI process configures no logging at all —
        so a session that could not be displayed was a click that did nothing, with no
        explanation on screen. The commonest cause is not a fault at all: a session that has
        just ended names no pane, so there is nothing to exchange. Saying so is worth more
        than the log line nobody reads.


        **Two exchanges when an agent is already shown, never one.** Swapping the slot's
        current occupant straight against the incoming agent would leave the outgoing agent
        hosted by the incoming one's session: two identities crossed, both processes still
        running, and nothing raising. So the shown agent goes home first — which is exactly
        `show_projects`' exchange — and only then does the new one come in.

        **The slot is re-read between them.** It is a position, not a pane: after the first
        exchange the pane that was in the slot is living in the outgoing agent's window, so
        a remembered id names the wrong place. Sub-plan 1's live drive made this mistake and
        landed its second agent in the first agent's home window.

        Presentation, like everything else here (DEC-036): a session with no pane of its own
        cannot be displayed and is left alone rather than refused loudly, and every failure
        degrades to a log line. Nothing on this path writes a record or touches lifecycle.
        """
        # **`finally`, not a tail call, and the difference is a defect this had.** Every
        # `return` below is reached with panes possibly already moved: the send-home path
        # exchanges and *then* re-reads, and returns early when the slot did not free up --
        # so a tail call after the `try` was skipped exactly when an exchange had just
        # unzoomed the window, leaving a folded console showing its column with the record
        # still saying hidden until some later exchange happened to reassert. The exception
        # handlers have the same shape, which is why `recover` already reasserts in its own.
        # Outside the lock in every case: the `async with` is inside the `try`, so the lock is
        # released before this runs, and `_reassert_panes` takes none of its own.
        try:
            async with self._links:
                arrangement = await self._console.pane_arrangement()
                return await self._show_locked(session_id, arrangement)
        except ConsoleBusy:
            # Not a fault, and not worth a traceback: the other surface is mid-exchange and
            # this one declined to decide from a reading that is about to be wrong. Pressing
            # again is the whole remedy, so that is what it says.
            _LOG.info("the console was busy; %s was not shown", session_id)
            return "The console is busy rearranging itself. Try that again."
        except Exception as error:
            _LOG.exception(
                "showing %s in the console failed; the arrangement is unchanged", session_id
            )
            return f"The console could not show this session: {error}"
        finally:
            await self._reassert_panes()
        return None

    async def _show_locked(
        self, session_id: SessionId, arrangement: tuple[HostedPane, ...]
    ) -> str | None:
        # Before anything is measured. A console left a pane short by a stop that
        # destroyed what it was displaying has the *sessions* pane in position 0, and
        # every question below is asked of position -- so measuring first and moving
        # after would answer them about the wrong pane. Reclaiming here is also what
        # makes the click work rather than merely be refused: the owner pressed enter
        # on a row, and the console repairing itself on the way is the answer they
        # wanted.
        rehome = _rehome_plan(arrangement)
        if rehome is not None:
            await self._rehome(rehome)
            arrangement = await self._console.pane_arrangement()
        reclaim = _reclaim_plan(arrangement)
        if reclaim is not None:
            await self._reclaim(reclaim)
            _LOG.info("console: %s", reclaim.note)
            arrangement = await self._console.pane_arrangement()
        slot = _left_slot(arrangement)
        agent = _pane_of(arrangement, session_id)
        if slot is None:
            _LOG.debug("no console slot to show %s in", session_id)
            return "The console has no pane to show this in. Restart it."
        if agent is None:
            # Said rather than only logged, because the owner clicked a row: usually the
            # session ended between the listing and the click, and the row goes with it.
            _LOG.debug("nothing to show for %s; the console is left as it is", session_id)
            return (
                "This session has no pane the console can show. If it is still listed in a "
                "moment, stop it and resume it."
            )
        if slot.pane_id == agent.pane_id:
            return None
        if slot.session_id is None and slot.console_slot not in (
            None,
            ConsolePaneSlot.PROJECTS.value,
        ):
            # **The slot is one of the console's own panes, and not the one that is
            # meant to step aside.** Swapping here exiles the sessions list or the
            # feed into the agent's window, and the console comes back one pane
            # shorter every time the owner clicks a row -- which is how a console that
            # had already lost its surface went on to lose its sessions pane, observed
            # 2026-08-21. The exchange below is only ever safe against the projects
            # surface or against an agent that can be sent home first.
            #
            # An **unmarked** slot is deliberately still allowed: a console predating
            # the slot marks has an unmarked surface, and refusing that would take the
            # feature away from it to prevent damage it cannot suffer.
            _LOG.warning(
                "the console's left slot is its %s pane, not the projects surface; "
                "showing %s there would exile it",
                slot.console_slot,
                session_id,
            )
            return (
                "The console is a pane short, so showing this would cost it another "
                "one. Restart the console and try again."
            )
        if slot.session_id is not None:
            if not await self._send_home(arrangement, slot):
                return "The session already on screen could not be put back."
            arrangement = await self._console.pane_arrangement()
            slot = _left_slot(arrangement)
            agent = _pane_of(arrangement, session_id)
            if slot is None or agent is None or slot.session_id is not None:
                _LOG.warning("the left slot did not free up; %s is not shown", session_id)
                return "The left pane did not free up. Try again."
        await self._console.swap_panes(agent.pane_id, slot.pane_id)
        return None

    async def cycle_session(self, records: tuple[SessionRecord, ...], step: int) -> str | None:
        """Choose and exchange under the same cross-process arrangement lock."""
        if step not in (-1, 1):
            raise ValueError("session step must be -1 or 1")
        try:
            async with self._links:
                arrangement = await self._console.pane_arrangement(live_only=True)
                slot = _left_slot(arrangement)
                current = slot.session_id if slot else None
                candidates = [
                    r.session_id
                    for r in records
                    if r.state in _DISPLAYABLE and _pane_of(arrangement, r.session_id)
                ]
                if not candidates:
                    return "No sessions to switch to."
                if candidates == [current]:
                    return "Only one session."
                index = (
                    candidates.index(current) if current in candidates else (-1 if step == 1 else 0)
                )
                for distance in range(1, len(candidates) + 1):
                    target = candidates[(index + step * distance) % len(candidates)]
                    if target == current:
                        break
                    arrangement = await self._console.pane_arrangement(live_only=True)
                    if _pane_of(arrangement, target) is None:
                        continue
                    refused = await self._show_locked(target, arrangement)
                    if refused:
                        return refused
                    shown = _left_slot(await self._console.pane_arrangement())
                    if shown is None or shown.session_id != target:
                        return "Could not verify the displayed session."
                    await self._console.focus_pane(shown.pane_id)
                    return None
                return "No other sessions to switch to."
        except ConsoleBusy:
            return "The console is busy. Try again."
        finally:
            await self._reassert_panes()

    async def focus_session(self, session_id: SessionId) -> bool:
        async with self._links:
            slot = _left_slot(await self._console.pane_arrangement())
            if slot is None or slot.session_id != session_id:
                return False
            await self._console.focus_pane(slot.pane_id)
            return True

    async def displayed_session(self) -> SessionId | None:
        """The agent currently displayed in the left slot, independent of the list cursor."""
        slot = _left_slot(await self._console.pane_arrangement())
        return slot.session_id if slot is not None else None

    async def present_overlay(self, pane_id: str) -> SessionId | None:
        """Show the Projects surface, remembering the agent displaced by this overlay."""
        try:
            async with self._links:
                arrangement = await self._console.pane_arrangement()
                surface = _surface(arrangement)
                if surface is None or surface.pane_id != pane_id:
                    return None
                slot = _left_slot(arrangement)
                if slot is None:
                    raise ValueError("The console has no left pane.")
                previous = slot.session_id
                if previous and not await self._send_home(arrangement, slot):
                    raise ValueError("Could not show the console surface.")
                await self._console.focus_pane(pane_id)
                return previous
        finally:
            await self._reassert_panes()

    async def show_projects(self) -> None:
        """Bring the projects surface back to the left slot, wherever the exchange left it.

        The surface is not tracked; it is *found* — the pane parked in the shown agent's own
        window, which is where the exchange that displaced it put it. An already-resting
        console exchanges nothing, so this is safe to call on any path that wants the surface
        in front, including one that does not know whether an agent is shown.
        """
        try:
            async with self._links:
                arrangement = await self._console.pane_arrangement()
                slot = _left_slot(arrangement)
                if slot is None or slot.session_id is None:
                    return
                await self._send_home(arrangement, slot)
        except Exception:
            _LOG.exception(
                "returning the projects surface failed; the console still shows an agent"
            )
        finally:
            # `finally`, for the reason `show` states: an exchange that raised part-way has
            # already unzoomed the window, and a tail call would be skipped exactly then.
            await self._reassert_panes()

    async def show_settings(self) -> None:
        """Open Settings in the projects pane, bringing that pane home first if it is away.

        What a right-hand pane's own Settings key does (`,`, or the palette), so Settings opens
        on the left from every route, not only from F2. The key is handed to the projects
        surface rather than its screen pushed from here: the surface is a different process.
        Degrades to a log line like every other arrangement here.
        """
        await self.show_projects()
        try:
            arrangement = await self._console.pane_arrangement()
            projects = [
                pane
                for pane in arrangement
                if pane.on_console and pane.console_slot == ConsolePaneSlot.PROJECTS.value
            ]
            settings = next(
                (
                    binding.key
                    for binding in self._bindings
                    if binding.action is ConsoleBindingAction.SHOW_SETTINGS
                ),
                None,
            )
            if len(projects) != 1 or settings is None:
                return
            await self._console.press_in_console_pane(projects[0].pane_id, settings)
        except Exception:
            _LOG.exception("Settings could not be opened in the projects pane")

    async def close(self) -> CloseReport:
        """Tear the console down: send any displayed agent home, verify, then kill (DEC-096).

        **The three steps stay in this order, and the order is the safety property.** Since
        DEC-040 the console shows an agent by exchanging its left pane, so the agent's pane
        lives in the console's own window and dies with the session. Killing first would end
        an agent with a keypress; that is the hazard this whole method exists against.

        **Step 2 is here because step 1 cannot be trusted.** `show_projects()` catches every
        failure into a log line, which is right for a key — a console that will not rearrange
        must not cost the owner their session — and wrong for a teardown, because the caller
        cannot tell a console it emptied from one it did not. So the arrangement is **read
        again** and any pane in the console's own window still carrying a `session_id` refuses
        the kill. Identity is read off the pane (DEC-038), never off a pane id remembered from
        the first reading.

        **Refusal is the safe direction.** F10 then appears to do nothing, and the reason is
        handed back for the caller to flash; the console stays up and the agent stays in it.

        **What holds the lock, and what cannot.** `show_projects()` takes `self._links`
        itself, and that lock is not reentrant, so step 1 runs outside it. Steps 2 and 3 run
        **under** it as one unit, which is the protection that matters: no `show` can exchange
        an agent in between a verify that found none and the kill that follows it.

        **The two silent outcomes are not distinguished under a race, on purpose.**
        `console_exists()` is a fast path read before the lock, so a console that vanishes
        between it and step 2 — a second `close()`, or an `tmux kill-session` by hand — lands
        on `closed` rather than `nothing to close`: the arrangement comes back empty, nothing
        lingers, and the kill no-ops on an absent target. Harmless, and the reason is
        that nothing downstream can tell them apart — the CLI verb exits zero on both and
        flashes on neither. Paying a second round-trip under the lock to sharpen a
        label no caller reads would be spending the owner's latency on tidiness. Raised by
        Task 1.3's Tier-1 review; pinned by
        `test_close_survives_a_console_that_vanishes_before_the_verify`.

        Writes no record of any kind — the composer holds no store, and closing the console
        may not end, stop or rewrite a session (DEC-036). Every managed session outlives it.
        """
        try:
            if not await self._console.console_exists():
                return CloseReport(CloseOutcome.NOTHING_TO_CLOSE)
            await self.show_projects()
            async with self._links:
                arrangement = await self._console.pane_arrangement()
                lingering = _displayed_agents(arrangement)
                if lingering:
                    listed = ", ".join(str(session_id) for session_id in lingering)
                    return CloseReport(
                        CloseOutcome.REFUSED,
                        f"the console still shows {listed}; it was not closed",
                    )
                await self._console.kill_console()
        except ConsoleBusy:
            # The one refusal that is not about an agent: another process is arranging these
            # panes, so this reading is about to be wrong and a kill decided from it would be
            # decided from a console that no longer looks like this. Pressing again is the
            # whole remedy, exactly as `show` says.
            _LOG.info("the console was busy; it was not closed")
            return CloseReport(
                CloseOutcome.REFUSED, "The console is busy rearranging itself. Try that again."
            )
        except Exception as error:
            # Unlike every other method here, a failure is **reported** rather than degraded
            # to nothing: the caller's whole job is to say whether the console went away, and
            # a swallowed error is a console reported closed while it is still standing.
            _LOG.exception("closing the console failed; it may still be standing")
            return CloseReport(CloseOutcome.REFUSED, f"the console could not be closed: {error}")
        return CloseReport(CloseOutcome.CLOSED)

    #: How many resizes one fold is made of. Eight, because the motion has to read as a
    #: motion rather than a jump and tmux has no animation of its own: the pane edge is moved
    #: in whole columns, so "smooth" here is a number of steps and an interval between them.
    #: Measured on this host at 183 columns: eight steps of ~9 columns at 30 ms is 240 ms end
    #: to end, which reads as a slide; three steps reads as stuttering and twenty is a wait.
    _SLIDE_STEPS = 8

    #: The pause between steps. Deliberately short: this is the whole cost of the motion, and
    #: it is paid while the arrangement lock is held, so a long slide is a long time in which
    #: no other console operation can run.
    _SLIDE_STEP_SECONDS = 0.03

    async def _slide(self, pane_id: str, from_width: int, to_width: int) -> None:
        """Move one pane's edge from where it is to where it is going, in whole columns.

        Every step is a width rather than a delta, so a step that fails leaves the pane at the
        last width that worked instead of somewhere derived from a move that never happened.
        The endpoint is always issued exactly: integer division would otherwise land a column
        or two short and leave the divider visible after a fold that claimed to finish.
        """
        if from_width == to_width:
            return
        span = to_width - from_width
        for step in range(1, self._SLIDE_STEPS + 1):
            width = from_width + round(span * step / self._SLIDE_STEPS)
            await self._console.resize_console_pane(pane_id, width)
            if step < self._SLIDE_STEPS:
                await asyncio.sleep(self._SLIDE_STEP_SECONDS)

    def _left_pane_and_window(
        self, geometry: tuple[tuple[str, int], ...], arrangement: tuple[HostedPane, ...]
    ) -> tuple[str, int, int] | None:
        """The left slot's pane id, its width now, and the window's — or None to do nothing.

        Read together from one geometry call, because a slide computed from two reads taken a
        moment apart is a slide computed from a layout that no longer exists.
        """
        left = _left_slot(arrangement)
        if left is None:
            return None
        widths = {pane_id: width for pane_id, width in geometry if pane_id}
        window = next((width for pane_id, width in geometry if not pane_id), 0)
        if left.pane_id not in widths or window < 2:
            return None
        return left.pane_id, widths[left.pane_id], window

    async def _reassert_panes(self) -> None:
        """Put the fold back if the option says it should be there, without a slide.

        Called at the end of every path that rearranges panes, because the two verbs those
        paths use -- `swap-pane -d` and `split-window` -- both leave `window_zoomed_flag` at 0
        without saying so (measured, tmux 3.4). Without this the column reappears exactly when
        the owner displays an agent, which is the moment they asked for the whole window: the
        feature would fail on its own use case.

        **A zoom, never a slide.** The column did not come back on screen -- tmux merely
        stopped hiding it while the panes were swapped -- so animating a fold here would draw
        a motion the owner never saw the other half of.

        Silent when the option is clear, which is the ordinary console: a reassert that zoomed
        unconditionally would fold the column for an owner who never asked, on every agent
        they displayed. Failure is a log line and nothing else (DEC-036): the arrangement the
        caller made is worth more than the fold.
        """
        try:
            if await self._console.read_console_option(PANES_HIDDEN_OPTION) != "1":
                return
            arrangement = await self._console.pane_arrangement()
            slot = _left_slot(arrangement)
            if slot is None:
                return
            await self._console.zoom_console_pane(slot.pane_id, wanted=True)
        except Exception:
            _LOG.exception("the console could not re-apply its folded panes")

    async def hide_panes(self) -> None:
        """Fold the right column off the edge and give the left pane the whole window.

        Two motions, in this order and not the other: the slide, then the zoom. Zooming first
        would make the slide invisible -- the column is already gone -- so the owner would see
        a jump where they asked for a fold.

        **The option is written only after the slide it describes has been made** -- and
        *before* the zoom, which is the one asymmetry here and is deliberate. A zoom that
        raises leaves the record saying folded over a window that is merely narrow, and the
        next exchange's `_reassert_panes` zooms it: the record is ahead of the window by one
        exchange, in the direction that heals. Writing it after the zoom instead would leave a
        failed zoom recorded as *showing* over a window slid to its last two columns, which is
        the state nothing corrects, because a reassert only ever zooms. Every later reassert
        believes it (DEC-040's exchanges silently unzoom, so the composer
        re-applies the fold from this option), and an option written ahead of a slide that
        then failed would fold a console the owner is looking at, on the next exchange, with
        no key pressed. DEC-036 is the other half: a failure ends in a log line and the record
        still matches the window.
        """
        if _PaneSlide.busy:
            _LOG.debug("a pane slide is already running; this toggle is dropped (DEC-008)")
            return
        _PaneSlide.busy = True
        try:
            async with self._links:
                # **The record is re-read here, inside the lock, and that is what makes the
                # repeat a repeat.** `_PaneSlide.busy` is process state, and in production every
                # press is a *fresh process* -- the key runs `remote-agents console panes` --
                # so that flag is always clear and never sees the press it is written for. What
                # the two presses really share is this file lock, which serialises rather than
                # drops: the second waits, and would then re-run a fold the first has just
                # finished, unzooming on its first resize and re-zooming at the end. A visible
                # flicker for nothing. Asked again under the lock, the second press finds the
                # column already where it was going and does nothing, which is DEC-008's word
                # rather than an approximation of it.
                if await self._console.read_console_option(PANES_HIDDEN_OPTION) == "1":
                    _LOG.debug("the column is already folded; this press is dropped (DEC-008)")
                    return
                geometry = await self._console.console_pane_geometry()
                arrangement = await self._console.pane_arrangement()
                measured = self._left_pane_and_window(geometry, arrangement)
                if measured is None:
                    _LOG.warning(
                        "the console's left slot could not be measured; its panes stay as "
                        "they are and nothing is recorded"
                    )
                    return
                pane_id, width, window = measured
                await self._slide(pane_id, width, _folded_width(window))
                await self._console.write_console_option(PANES_HIDDEN_OPTION, "1")
                await self._console.zoom_console_pane(pane_id, wanted=True)
        except ConsoleBusy:
            _LOG.debug("another writer holds the console; this fold is dropped")
        except Exception:
            _LOG.exception("the console could not fold its panes away; the layout stands")
        finally:
            _PaneSlide.busy = False

    async def show_panes(self) -> None:
        """Bring the right column back, unzooming first so the slide is visible.

        The option is cleared *before* the motion for the reason `hide_panes` writes it after:
        both orders keep the record from claiming a layout the window is not in. Here the
        window stops being folded the moment the unzoom lands, so a failure part-way leaves a
        console that is merely mid-slide rather than one recorded as hidden while showing.
        """
        if _PaneSlide.busy:
            _LOG.debug("a pane slide is already running; this toggle is dropped (DEC-008)")
            return
        _PaneSlide.busy = True
        try:
            async with self._links:
                # The mirror of `hide_panes`' re-read, and it exists for the same press: a
                # second unfold that queued behind the first would unzoom an already-unzoomed
                # window and slide a split that is already home.
                if await self._console.read_console_option(PANES_HIDDEN_OPTION) != "1":
                    _LOG.debug("the column is already showing; this press is dropped (DEC-008)")
                    return
                geometry = await self._console.console_pane_geometry()
                arrangement = await self._console.pane_arrangement()
                measured = self._left_pane_and_window(geometry, arrangement)
                if measured is None:
                    _LOG.warning(
                        "the console's left slot could not be measured; its panes stay as "
                        "they are and the record is left describing them"
                    )
                    return
                pane_id, width, window = measured
                # **The width a zoomed pane reports is the whole window, not the width it will
                # have when the zoom comes off.** tmux answers `list-panes` for a zoomed pane
                # with the window's own width (measured: 183 on a folded 183-column console
                # whose real split is at 181), so sliding from that reading makes the first
                # step a 7-column move where every other step is 9. Clamped to where the fold
                # actually left the split; the endpoint was always exact.
                width = min(width, _folded_width(window))
                # The unzoom first, then the record, then the motion. An earlier version
                # cleared the option at the top, which was the mirror of `hide_panes` in shape
                # and not in effect: a geometry read that raised, an arrangement read that
                # raised, an unzoom that raised, or an unmeasurable slot all left the record
                # saying "showing" over a window that was still folded -- the inverse of the
                # lie `hide_panes` orders itself to avoid, and one nothing corrects, because
                # `_reassert_panes` only ever zooms.
                await self._console.zoom_console_pane(pane_id, wanted=False)
                await self._console.write_console_option(PANES_HIDDEN_OPTION, "")
                await self._slide(pane_id, width, _projects_width(window))
                # The column's rows, as a resize hook would have set them: the hooks skip a
                # folded console, so a terminal resized meanwhile left the rows as tmux rescaled
                # them (BL-148). The limits pane re-fits its own height on the resize this makes.
                # As the hooks do on every resize, rows the owner dragged by hand go back too.
                await self._normalize()
        except ConsoleBusy:
            _LOG.debug("another writer holds the console; this unfold is dropped")
        except Exception:
            _LOG.exception("the console could not bring its panes back; the layout stands")
        finally:
            _PaneSlide.busy = False

    async def toggle_panes(self) -> None:
        """Whichever of the two the console is not already in.

        Reads the option rather than the zoom flag, for the reason the option exists: an
        exchange leaves the window unzoomed while the owner still means it to be folded, and
        a toggle keyed off the flag would then *fold* on a press that meant unfold.
        """
        try:
            hidden = await self._console.read_console_option(PANES_HIDDEN_OPTION) == "1"
        except Exception:
            _LOG.exception("the console could not be asked whether its panes are folded")
            return
        await (self.show_panes() if hidden else self.hide_panes())

    async def hide(self, session_id: SessionId) -> None:
        """Return the surface to the slot, but only if *this* session is the one shown.

        `show_projects` narrowed to one session, and the narrowing is the whole point: a stop
        must not rearrange the console when it is showing somebody else. Asking for the
        surface unconditionally would yank whatever the owner is looking at back to the
        projects list because an unrelated session happened to end.

        Called before a stop destroys a pane, so the console is never asked to lose a pane
        sitting in its own window. Degrades like everything else here — a console that cannot
        be moved costs the owner the arrangement, never the stop (DEC-006).
        """
        try:
            async with self._links:
                arrangement = await self._console.pane_arrangement()
                slot = _left_slot(arrangement)
                if slot is None or slot.session_id != session_id:
                    return
                await self._send_home(arrangement, slot)
        except Exception:
            _LOG.exception("the console could not be returned to the projects surface")
        finally:
            await self._reassert_panes()

    async def _send_home(self, arrangement: tuple[HostedPane, ...], slot: HostedPane) -> bool:
        """Exchange the slot's agent with the console's own surface — only where that is safe.

        "Wherever it is parked" was the first version and it was wrong in exactly the way
        `_slot_unwind` refuses to be: with the surface parked in a *third* session's window,
        the exchange puts the displayed agent's live pane into that third session. `show`,
        `show_projects` and `hide` all route through here, and `hide` is wired into every stop
        path, so the refusal belongs in the shared method rather than in the one caller that
        already knew about it.

        Safe on exactly the two shapes `_slot_unwind` names: the surface parked in the slot
        agent's own window (each pane goes where it belongs), or the surface still inside the
        console's own window (reordering exiles nothing).
        """
        parked = _surface(arrangement)
        if (
            parked is not None
            and slot.session_id is not None
            and parked.on_console
            and parked.window_index == slot.window_index
        ):
            # The surface is in the console's own column, not in the agent's window. Trading
            # the two would put the agent in the column -- what the owner saw on 2026-12-21,
            # after oomd killed the surface parked in the agent's window and took that window
            # with it, and a rebuild put a fresh surface in the column. With the home gone the
            # agent is moved into a recreated one instead. With the home still there something
            # else is parked in it, and choosing what to trade is a guess, so it is refused.
            if _has_home(arrangement, slot.session_id):
                _LOG.warning(
                    "the projects surface is in the console's column while %s's own window "
                    "holds another pane; nothing was moved",
                    slot.session_id,
                )
                return False
            await self._rehome(
                _Rehome(
                    slot.pane_id,
                    slot.session_id,
                    f"session {slot.session_id} had lost its own window and was moved into "
                    "a recreated one",
                )
            )
            return True
        if parked is not None and parked.host != slot.session_id:
            _LOG.warning(
                "the projects surface is parked in session %s's window, not %s's; exchanging "
                "them would put the shown agent in a third session's window",
                parked.host,
                slot.session_id,
            )
            return False
        if parked is None:
            _LOG.warning(
                "the pane displaced by %s is not identifiable; leaving the console as it is",
                slot.session_id,
            )
            return False
        await self._console.swap_panes(parked.pane_id, slot.pane_id)
        return True

    async def _reclaim(self, plan: _Reclaim) -> None:
        """Move a stranded console pane home and put the window back in its proportions.

        Two calls, and the second is not optional. A rejoined pane lands in the right order
        and the wrong shape, because the layout tree changed while it was away -- measured on
        tmux 3.4, the reclaimed console came back 108x29/71x29/180x14, with the feed running
        the full width under both. That is the same defect a *rebuilt* pane has and it has the
        same answer, `normalize_console_layout`, which is why this reuses it rather than
        nudging sizes: after it the same console measured 107x44/72x29/72x14, which is a fresh
        build to the column.

        Called with `self._links` already held, like every other method here that moves a
        pane: the pane ids in `plan` are only true for as long as nothing else is exchanging.
        """
        await self._console.rejoin_console_pane(
            plan.pane_id,
            plan.beside,
            vertical=plan.vertical,
            percent=plan.percent,
            before=plan.before,
        )
        await self._normalize()
        # Reached from `show`'s early returns as well as from `sync`, and those return before
        # the caller's own reassert. A rejoin is a `split-window`, which unzooms.
        await self._reassert_panes()

    async def _rehome(self, plan: _Rehome) -> None:
        """Move an agent home, then put the surface in the slot if it is in the column.

        Called with `self._links` held. The second half is only the reorder `_slot_unwind`
        already counts as safe -- surface and slot both in the console's window, the slot
        holding no agent -- and nothing more, because `sync` calls this while the owner may
        be reading a live agent in the slot, which must stay where it is.
        """
        await self._console.rehome_agent_pane(plan.session_id, plan.pane_id)
        _LOG.info("console: %s", plan.note)
        arrangement = await self._console.pane_arrangement()
        slot = _left_slot(arrangement)
        surface = _surface(arrangement)
        if (
            slot is not None
            and surface is not None
            and slot.session_id is None
            and surface.on_console
            and surface.window_index == slot.window_index
            and surface.pane_id != slot.pane_id
        ):
            await self._console.swap_panes(surface.pane_id, slot.pane_id)
        await self._normalize()
        await self._reassert_panes()

    async def _normalize(self) -> None:
        """Put the console window back in the proportions `CONSOLE_LAYOUT` declares.

        Reads the arrangement again rather than being handed one: the move above renumbered
        the panes, and the column's pane ids are what the resizes need. A console with none of
        `CONSOLE_COLUMN`'s panes on it is left alone -- the layout call would have nothing to
        point at, and a console that short has a larger problem `recover` reports.
        """
        arrangement = await self._console.pane_arrangement()
        column = _column_resizes(arrangement)
        if not column:
            return
        await self._relayout(
            next(spec.percent for spec in CONSOLE_LAYOUT if spec.slot is ConsolePaneSlot.PROJECTS),
            column,
        )

    async def _relayout(self, main_percent: int, column: tuple[tuple[str, int], ...]) -> None:
        """Normalize the window, then re-issue the layout hooks with the ids it has now.

        The hooks name the sessions pane by id, so every path that can renumber it -- a
        rebuild, a reclaim -- re-issues them, or each later resize would aim its `resize-pane`
        at a pane that is gone (found by the Stage 2 gate's review). A hook tmux refuses is
        logged, as in `ensure`.
        """
        await self._console.normalize_console_layout(main_percent, column)
        try:
            await self._console.install_layout_hooks(main_percent, column)
        except Exception:
            _LOG.exception("the console layout hooks could not be re-issued; resize by hand")

    async def _adopt_surface(self) -> tuple[str, ...]:
        """Mark the left slot as the console's surface, once, for a console that lacks one.

        One mechanism serving two cases, which is why it lives here rather than in
        `create_console`: a console this composer has just created reaches it with one
        unmarked pane and is marked immediately, and a console already running when the mark
        was introduced gets the same repair on its next start. Narrow, because the wrong guess
        is expensive:

        - **No mark that still belongs to a living console** is the precondition. A surface
          parked in an agent's window by an exchange is still a marked surface, so a console
          merely *showing* an agent is left alone. Looking only at the console would find an
          apparently unmarked slot and mark the displaced agent as the surface — after which
          recovery would swap the agent out as though it were the console's own pane.
        - **An orphaned mark is disowned rather than deferred to.** The mark outlives the
          console that made it: kill a console while an agent is displayed and the old surface
          pane stays in that agent's window — indeed it is what keeps that defunct session
          alive. A fresh console that treated it as "something is already marked" would never
          mark its own slot, and `show_projects` would later swap that stranger's pane in
          while exiling a live agent into the defunct session. Told apart by what the host
          window holds: a surface parked during a live display sits in a window that still has
          its agent, while an orphan's host has no managed pane at all.
        - **The slot must hold no identity.** The same protection, checked rather than
          inferred from the first, because the two stop coinciding the moment anything else
          marks a surface.

        A console holding an agent with no marked surface anywhere therefore gets no repair.
        That state is legacy-only, and `recover` reports it rather than guessing at it.
        """
        arrangement = await self._console.pane_arrangement()
        marked = [pane for pane in arrangement if pane.surface]
        if any(pane.on_console for pane in marked):
            return ()
        if any(not _is_orphaned_surface(arrangement, pane) for pane in marked):
            return ()
        slot = _left_slot(arrangement)
        if slot is None or slot.session_id is not None:
            return ()
        await self._console.mark_console_slot(slot.pane_id, ConsolePaneSlot.PROJECTS)
        # Disowning is not cleaning up. The stranded pane is still running the old console's
        # dashboard, and it is the only thing keeping its host session alive — so a session
        # with no agent in it, and a process nobody is looking at, outlive this repair. That is
        # the owner's to clear, which means the owner has to be told: reported once here rather
        # than left as the log line it was, where the previous start's honest "the console is a
        # pane short" was followed by silence.
        return tuple(
            f"a projects surface from a console that no longer exists is still running in "
            f"session ra-{pane.host}, which has no agent; kill that session to clear it"
            for pane in marked
        )

    async def recover(self) -> RecoveryReport:
        """Return the console to its resting arrangement, and say what happened.

        The resting arrangement is the surface in the left slot and every agent in its own
        window. **At console start that is the only correct one** — nothing has been shown
        yet — so anything else is a leftover from a process that died mid-exchange, or from
        tmux used by hand, and neither leaves a record to consult. The arrangement is the
        record. That precondition is the caller's to honour, and nothing in the types enforces
        it: run from a periodic pass instead, this would evict an agent the owner is
        deliberately looking at.

        One exchange per pass, re-reading between them, for the reason `show` re-reads: every
        exchange invalidates the positions the next would be computed from, so a batch decided
        from a single read is right about its first move and guessing about the rest.

        **A problem that cannot be exchanged away never blocks one that can.** A crossed pane
        whose own window does not hold exactly one occupant cannot be unwound — there is
        nothing single to exchange it with — and an earlier version returned that as the
        pass's answer and stopped, leaving a trivially fixable agent in the slot untouched for
        the whole call. It is recorded now, and the pass carries on to what it can fix.

        **The bound is verified, not assumed.** Exhausting the passes is not the same as
        failing: a permutation needing exactly `_RECOVERY_PASSES` exchanges settles on the
        last one, and a loop that only noticed rest at the *top* of the next iteration
        reported that success as a failure. So the bound is followed by one read whose only
        job is to ask whether it settled.

        Presentation throughout (DEC-006, DEC-036): the report is a return value, no record is
        written, and every failure degrades to an empty report.
        """
        moved: list[str] = []
        blocked: tuple[str, ...] = ()
        settled = False
        try:
            async with self._links:
                for _ in range(_RECOVERY_PASSES):
                    arrangement = await self._console.pane_arrangement()
                    # At start nothing is legitimately displayed, so an agent in the slot whose
                    # window is gone goes home too.
                    rehome = _rehome_plan(arrangement, include_slot=True)
                    if rehome is not None:
                        await self._rehome(rehome)
                        moved.append(rehome.note)
                        continue
                    # Tried first, because a console short of a pane cannot be returned to
                    # rest around the gap: the slot every unwind is computed from is whichever
                    # pane tmux shifted into position 0.
                    reclaim = _reclaim_plan(arrangement)
                    if reclaim is not None:
                        await self._reclaim(reclaim)
                        moved.append(reclaim.note)
                        continue
                    step, blocked = _unwind_plan(arrangement)
                    if step is None:
                        settled = not blocked
                        break
                    await self._console.swap_panes(step.source, step.target)
                    moved.append(step.note)
                else:
                    step, blocked = _unwind_plan(await self._console.pane_arrangement())
                    settled = step is None and not blocked
                    if not settled:
                        _LOG.warning(
                            "the console did not settle within %d passes", _RECOVERY_PASSES
                        )
                        blocked = (
                            *blocked,
                            f"the console did not settle within {_RECOVERY_PASSES} exchanges; "
                            "some panes are still not where they belong",
                        )
        except Exception:
            _LOG.exception("console recovery failed part-way; what it had moved is kept")
            # `moved` is kept deliberately. A pass that made three exchanges and then lost the
            # server has moved three panes, and reporting nothing would be the same error this
            # type exists to prevent, pointing the other way.
            await self._reassert_panes()
            return RecoveryReport(tuple(moved), blocked, settled=False)
        for note in blocked:
            _LOG.warning("console recovery could not act: %s", note)
        # Recovery is a run of exchanges, so it unzooms the window as surely as one does.
        await self._reassert_panes()
        return RecoveryReport(tuple(moved), blocked, settled=settled)

    async def flash(self, text: str) -> None:
        """One status-bar line for news, suppressed while the feed that carries it is visible.

        The rule is the same one it always was — do not say one thing twice on one screen —
        but its premise changed with the tabs. It used to ask whether the console's current
        window was 0, meaning the client rested on the dashboard tab; the console has exactly
        one window now, so that question answers itself and the flash could never fire again.

        Under three panes the feed is on screen beside whatever else the owner is doing, so
        news is already visible. The one arrangement where it is not is a **zoomed** pane —
        tmux still draws the status bar there, which is precisely when a one-line nudge earns
        its place. Failure degrades to silence: the feed row is the durable record.
        """
        try:
            zoomed = await self._console.console_zoomed_pane()
            if zoomed is None:
                return
            feed = next(
                (
                    pane
                    for pane in await self._console.pane_arrangement()
                    if pane.console_slot == ConsolePaneSlot.FEED.value
                ),
                None,
            )
            if feed is not None and feed.pane_id == zoomed:
                return
            await self._console.display_message(text)
        except Exception:
            _LOG.exception("the console status flash failed")


class _PaneSlide:
    """Whether a fold is in flight, as process state rather than composer state.

    Module-level because the console is arranged by more than one process (the bot steps it
    aside before a stop; the key runs `console panes` in a process of its own), and the guard
    that matters *within* a process is this one. Across processes the arrangement lock is what
    serialises, and it is held for the whole slide.

    DEC-008: a repeat is **dropped**, never a cancel of the one in flight. A cancel here is
    worse than elsewhere -- the motion is a sequence of resizes, so interrupting it leaves the
    split at whatever width the last step reached and the option describing a state the window
    is not in.
    """

    busy = False


def _folded_width(window_width: int) -> int:
    """How wide the left pane is when the column is folded away, in columns.

    **Window minus two, not minus one**, and the difference is a real one tmux hides. The
    right column keeps a floor of one column and the divider between them takes another, so a
    183-column window folds to 181. Asking for 182 is not an error -- tmux clamps it -- but the
    slide would then record a width it never reached, and the last step of the motion would be
    a no-op that makes the fold look like it stops one column early.

    Measured on a real four-pane console at 183x44 (`tests/e2e/test_console_panes.py`), which
    is where the first version of this was caught asking for 182 and getting 181.
    """
    return max(1, window_width - 2)


def _projects_width(window_width: int) -> int:
    """What the left pane is worth when the column is showing, in columns.

    Derived from `CONSOLE_LAYOUT`'s declared percent rather than from a remembered width, so
    the fold comes back to the layout the console is *declared* to have rather than to
    whatever it happened to be when somebody last dragged a divider.
    """
    projects = next(
        (pane.percent for pane in CONSOLE_LAYOUT if pane.slot is ConsolePaneSlot.PROJECTS), 60
    )
    # **The percent is of the window minus its divider, and floored.** This has to agree with
    # tmux rather than with arithmetic, and the first version of it agreed with tmux at exactly
    # one width -- 183, the owner's -- where `w * 60 // 100` and `(w - 1) * 60 // 100` are both
    # 109 and the difference is invisible. Measured on tmux 3.4 at seven widths, with the same
    # `main-pane-width 60%` + `select-layout main-vertical` the console itself sends: 180 -> 107,
    # 183 -> 109, 185 -> 110, 100 -> 59. Every one is `(w - 1) * 60 // 100`; the divider column
    # is not the main pane's to spend. Without the `- 1` the fold comes back one column wider
    # than the console it left at every width except the one this was calibrated on.
    return max(1, (window_width - 1) * projects // 100)


def _displayed_agents(arrangement: tuple[HostedPane, ...]) -> tuple[SessionId, ...]:
    """Every agent still sitting in the console's own window, by its own identity.

    The console window is found the way `_left_slot` finds it — the lowest window index the
    console has, never a hardcoded 0, because the dedicated server reads the owner's
    `~/.tmux.conf` and `base-index 1` is common.

    **Every pane of that window, not just the left slot.** The slot is where an exchange puts
    an agent, but it is not the only place a pane can be: an operator can split by hand and a
    crashed exchange can leave one anywhere. The question this answers is not "is an agent
    displayed" but "would the kill take a session with it", and that is a question about the
    window.

    `session_id` is the pane's identity **in its own right** (DEC-038); an inherited mark is
    reported as `host` and is deliberately not consulted, because a console pane parked in an
    agent's window carries one and is not an agent.
    """
    console_panes = [pane for pane in arrangement if pane.on_console]
    if not console_panes:
        return ()
    window = min(pane.window_index for pane in console_panes)
    return tuple(
        pane.session_id
        for pane in console_panes
        if pane.window_index == window and pane.session_id is not None
    )


def _left_slot(arrangement: tuple[HostedPane, ...]) -> HostedPane | None:
    """The console's left slot: lowest pane index in its own window 0, or None.

    Read as a position on every call rather than remembered, because that is the one thing
    an exchange changes about it. The console's own window is found by being the lowest it
    has rather than by being number zero — under the tab model the console also hosts linked
    windows, and those are appended above it whatever the server's `base-index` is.
    """
    console_panes = [pane for pane in arrangement if pane.on_console]
    if not console_panes:
        return None
    # The console's **first** window, not window 0. The dedicated server is started without
    # `-f`, so it reads the owner's `~/.tmux.conf` — and under the common `set -g base-index 1`
    # the console's own window is index 1. Hardcoded to 0, this found no panes at all, which
    # every caller then read as "at rest": the surface was never marked, `show` silently did
    # nothing, and `recover` answered `settled` unconditionally, including over a console
    # somebody had displaced by hand. Taking the lowest index the console actually has is
    # right under either setting. Nothing can undercut it: the console has exactly one window
    # since the tab mechanism retired, and even before that a linked window was appended.
    return min(console_panes, key=lambda pane: (pane.window_index, pane.pane_index))


def _pane_of(arrangement: tuple[HostedPane, ...], session_id: SessionId) -> HostedPane | None:
    """The pane carrying one identity in its own right, or None if nothing does."""
    matches = {pane.pane_id: pane for pane in arrangement if pane.session_id == session_id}
    return next(iter(matches.values())) if len(matches) == 1 else None


def _surface(arrangement: tuple[HostedPane, ...]) -> HostedPane | None:
    """The console's own projects surface, by its own mark, wherever an exchange left it.

    This replaced "the one unidentified pane in the displaced agent's window", which was an
    inference rather than an answer: an operator's hand-split pane makes two candidates, and
    the composer then refused every exchange forever — the console stuck showing an agent with
    no route back. Marked, the surface is exactly one pane however many sit beside it, and it
    is found even when the agent that displaced it has since ended.

    Still `None` for a console that predates the mark and is caught displaced. Nothing safe
    can be inferred there, and `recover` reports that rather than guessing.

    **Two genuinely different marked panes is also `None`**, on the same principle its sibling
    `_crossed_unwind` applies: with more than one candidate, `next(...)` would be choosing by
    listing order, which DEC-038 names as the wrong basis and which a draft of destruction once
    used to kill an operator's pane.

    Two *rows* for one pane is a different thing and is not ambiguity — a linked window is
    listed under both its sessions — and it is resolved before this function sees it, by
    `pane_arrangement` keeping the listing under the pane's own session. It has to be resolved
    there rather than here: a console-side duplicate reports no host, and this function
    preferring it made recovery believe a pane at home was being shown by the console.
    """
    marked = [pane for pane in arrangement if pane.surface]
    on_console = [pane for pane in marked if pane.on_console]
    if len(on_console) == 1:
        # A mark the console is actually holding beats one stranded elsewhere, which is how a
        # console that has re-marked its own slot stops deferring to a dead console's orphan.
        return on_console[0]
    candidates = on_console or marked
    if len(candidates) != 1:
        if candidates:
            _LOG.warning(
                "%d panes claim to be the console surface; refusing to choose", len(candidates)
            )
        return None
    return candidates[0]


def _is_orphaned_surface(arrangement: tuple[HostedPane, ...], surface: HostedPane) -> bool:
    """Whether a surface mark belongs to a console that no longer exists.

    A mark is pane-scoped, so it survives the console that set it. The one thing that tells a
    stranded mark from a surface legitimately parked by an exchange is the window it sits in:
    a live display leaves the surface in the window of a session that **still has its agent**,
    while a destroyed console leaves it in a window holding nothing managed at all.
    """
    if surface.on_console:
        return False
    if surface.host is None:
        return True
    return not any(pane.session_id == surface.host for pane in arrangement)


def _crossed_panes(arrangement: tuple[HostedPane, ...]) -> tuple[HostedPane, ...]:
    """Every agent's pane sitting somewhere it does not belong, other than the console's slot.

    Two shapes, and the second was missed for the same reason it is easy to miss: a
    console-hosted row carries **no host at all**, because the console is not a managed
    session, so a filter written about `host` cannot see it.

    - Hosted by a *managed* session that is not its own — two sessions answering for each
      other's pane.
    - Hosted by the console, but **not in the left slot**. The slot is where a displayed agent
      belongs and `_slot_unwind` deals with that; anywhere else in the console window is an
      agent parked in the feed's position, with one of the console's own panes exiled into
      that agent's window in exchange. Answered as rest until the close-out evaluator swapped
      one there by hand and watched `settled=True` come back.

    Neither is reachable from the composer, which always has the slot on one end of every
    exchange. Both are reachable with `swap-pane` by hand, which is the argument that put the
    first shape here in the first place.
    """
    slot = _left_slot(arrangement)
    return tuple(
        pane
        for pane in arrangement
        if pane.session_id is not None
        and (
            (pane.host is not None and pane.host != pane.session_id)
            or (pane.on_console and slot is not None and pane.pane_id != slot.pane_id)
        )
    )


def _crossed_unwind(arrangement: tuple[HostedPane, ...]) -> tuple[_Unwind | None, tuple[str, ...]]:
    """The first crossed pane that can be sent home, and every one that cannot.

    A crossed pane goes home by exchanging with whatever occupies its own window. That needs
    the window to hold **exactly one** pane: none means its session is gone, several means
    choosing by listing order, which is the wrong basis Sub-plan 1 removed from destruction.
    Either way there is nothing single to exchange with, so it is reported and the caller
    moves on to what it can fix.
    """
    blocked: list[str] = []
    for pane in _crossed_panes(arrangement):
        occupying = [other for other in arrangement if other.host == pane.session_id]
        if len(occupying) == 1:
            return (
                _Unwind(
                    pane.pane_id,
                    occupying[0].pane_id,
                    f"session {pane.session_id} was hosted by another session's window and "
                    "was returned to its own",
                ),
                tuple(blocked),
            )
        blocked.append(
            f"session {pane.session_id} has a pane in another session's window, and its own "
            f"window holds {len(occupying)} panes rather than one, so it was left where it is"
        )
    return None, tuple(blocked)


def _slot_unwind(arrangement: tuple[HostedPane, ...]) -> tuple[_Unwind | None, tuple[str, ...]]:
    """Put the projects surface back in the left slot, or say why it cannot be.

    **Rest is "the surface is in the slot", never "no agent is in the slot".** The two agree
    right up to the case that matters: when the displayed agent's pane is *destroyed* rather
    than moved — the other writer's force stop — tmux shifts one of the console's own panes
    into position 0. A rule written about the slot's occupant then sees nothing wrong while
    the surface sits in a defunct session's window, and answers `settled`. That is worse than
    silence, because `settled` is the one field a caller trusts.

    Which leaves three shapes, and only two of them can be exchanged away:

    - **The slot holds an agent and the surface is parked in that agent's own window.** The
      ordinary crash state. Each pane goes exactly where it belongs, so this is always safe.
    - **The slot and the surface are both in the console's own window**, merely out of order.
      Reordering inside one window exiles nothing. Compared against the slot's *own* window
      index rather than against zero: the server reads the owner's `~/.tmux.conf`, and under
      `set -g base-index 1` a literal `== 0` sent this trivially fixable console down the
      report-and-restart path instead — telling the operator a pane had been destroyed when
      none had. The same assumption `_left_slot` had already been repaired for, surviving one
      branch further down.
    - **Anything else** is reported, not exchanged. `swap-pane` cannot move a pane home on its
      own; it trades. So exchanging when the slot holds a console pane sends *that* pane out
      into a window it does not belong in — the console ends one pane shorter, the defunct
      session is kept alive holding it, and repeating the sequence shaves the console again.
      Exchanging when the surface is parked in some *third* session's window would push the
      slot's agent into a stranger's window: a crossing, created by the very thing meant to
      remove crossings.
    """
    slot = _left_slot(arrangement)
    if slot is None:
        return None, ()
    surface = _surface(arrangement)
    if surface is None:
        if slot.session_id is None:
            return None, ()
        return None, (
            f"the console is showing session {slot.session_id} and no pane carries the surface "
            "mark, so the projects surface could not be brought back",
        )
    if surface.pane_id == slot.pane_id:
        return None, ()
    if slot.session_id is not None and surface.host == slot.session_id:
        return (
            _Unwind(
                surface.pane_id,
                slot.pane_id,
                f"session {slot.session_id} was left in the console and was sent home; the "
                "projects surface is back in the left slot",
            ),
            (),
        )
    if slot.session_id is None and surface.on_console and surface.window_index == slot.window_index:
        return (
            _Unwind(
                surface.pane_id,
                slot.pane_id,
                "the projects surface was out of position inside the console and was moved "
                "back to the left slot",
            ),
            (),
        )
    if slot.session_id is not None:
        return None, (
            f"the console is showing session {slot.session_id} while the projects surface is "
            f"parked in session {surface.host}'s window; exchanging them would put the shown "
            "agent in a third session's window, so nothing was moved",
        )
    return None, (
        f"the console's projects surface is parked in session {surface.host}'s window and the "
        "console's left slot holds a pane of its own, so trading the surface back would exile "
        "that pane; nothing was moved. If the displayed agent was stopped by the other "
        "surface, the console is a pane short and needs restarting",
    )


def _column_resizes(arrangement: Iterable[HostedPane]) -> tuple[tuple[str, int], ...]:
    """`CONSOLE_COLUMN`'s shares against the pane ids actually holding those slots, in order.

    Order is the whole point and is `CONSOLE_COLUMN`'s, not the arrangement's: each resize
    takes its rows from the panes *below* it, so a column resized bottom-up undoes itself.

    A slot with no pane on the console is skipped rather than guessed at -- normalizing what is
    there is right for the console that is one pane short, and the caller decides whether an
    empty answer is worth a layout call at all.
    """
    by_slot = {pane.console_slot: pane.pane_id for pane in arrangement if pane.on_console}
    return tuple(
        (by_slot[slot.value], percent) for slot, percent in CONSOLE_COLUMN if slot.value in by_slot
    )


def _has_home(arrangement: tuple[HostedPane, ...], session_id: SessionId) -> bool:
    """Whether the agent's own session still has a window: any pane is hosted by it."""
    return any(pane.host == session_id for pane in arrangement)


def _rehome_plan(
    arrangement: tuple[HostedPane, ...], *, include_slot: bool = False
) -> _Rehome | None:
    """An agent in the console window whose own window is gone, or None.

    The left slot is skipped unless `include_slot`: an agent there may be the one the owner
    is reading, and `_send_home` deals with it when it has to leave. Anywhere else in the
    console window an agent is never meant to be.

    The console window must keep at least one other pane, so the move empties nothing and
    destroys no session -- the rule `test_the_session_destroying_verbs_stay_out` guards.
    """
    console = [pane for pane in arrangement if pane.on_console]
    if not console:
        return None
    window = min(pane.window_index for pane in console)
    in_window = [pane for pane in console if pane.window_index == window]
    if len(in_window) < 2:
        return None
    slot = _left_slot(arrangement)
    for pane in in_window:
        if pane.session_id is None or _has_home(arrangement, pane.session_id):
            continue
        if not include_slot and slot is not None and pane.pane_id == slot.pane_id:
            continue
        return _Rehome(
            pane.pane_id,
            pane.session_id,
            f"session {pane.session_id} was in the console with no window of its own and "
            "was moved into a recreated one",
        )
    return None


def _reclaim_plan(arrangement: tuple[HostedPane, ...]) -> _Reclaim | None:
    """The console pane that is stranded with nothing to trade back, or None.

    **The state this answers is the one `_slot_unwind` ends by telling the owner to restart
    for**, and it is reached by an ordinary action rather than by a crash. The console shows an
    agent, which means the agent's pane is in the console and one of the console's own panes is
    parked in the agent's window. Stop that session from the phone -- or clean it up from
    anywhere -- and the pane in the console is *destroyed*. tmux closes the gap, the console is
    down to two panes, and the console's own pane is sitting in a window with no agent left in
    it. Nothing can be exchanged for it: a swap trades, so trading there would send a second
    console pane out to replace the first, which is the shrinking `_slot_unwind` refuses to do.

    A **move** has no such cost, so the three conditions below are exactly the ones that make
    one unambiguously right:

    - **The console is short this slot.** Read from the console's own panes only. A slot whose
      mark is on a pane parked elsewhere is missing *from the console*, which is the question.
    - **Exactly one pane elsewhere carries that slot's mark.** More than one is the ambiguity
      `_surface` refuses to resolve by listing order, and it is refused here for its reason.
    - **The window holding it has no pane of its own left.** This is what separates a console
      pane stranded by a destroyed agent from one parked by a *live* display: while the agent
      is alive its pane is in the arrangement carrying the host's identity, and the exchange
      that put it there is the thing that must undo it. Without this condition the reclaim
      would fire on every ordinary display and pull the surface back under the owner's nose.

    It answers one move at a time, like `_unwind_plan` and for the same reason -- a move
    renumbers the positions the next would be computed from.

    `beside` comes from the layout rather than from whatever is handy, so the reclaimed pane
    lands in its declared position: the projects surface rejoins *before* the sessions pane,
    which is where a rebuild would have split it. When that neighbour is not in the console
    either, there is no placement this can be sure of, and it declines rather than guessing --
    a console that far apart is the one `_slot_unwind` reports.
    """
    console = [pane for pane in arrangement if pane.on_console]
    if not console:
        return None
    held = {pane.console_slot for pane in console if pane.console_slot}
    for spec in CONSOLE_LAYOUT:
        if spec.slot.value in held:
            continue
        stranded = [
            pane
            for pane in arrangement
            if pane.console_slot == spec.slot.value and not pane.on_console
        ]
        if len(stranded) != 1:
            continue
        pane = stranded[0]
        if pane.host is None or any(other.session_id == pane.host for other in arrangement):
            continue
        beside = next(
            (other for other in console if other.console_slot == spec.splits_from.value), None
        )
        if beside is None:
            continue
        return _Reclaim(
            pane.pane_id,
            beside.pane_id,
            spec.vertical,
            spec.percent,
            spec.before,
            f"the console's {spec.slot.value} pane was left in session {pane.host}'s window "
            "by a session that has since been stopped, and was moved back into the console",
        )
    return None


def _unwind_plan(arrangement: tuple[HostedPane, ...]) -> tuple[_Unwind | None, tuple[str, ...]]:
    """The single next exchange to make, plus every problem no exchange can fix.

    One at a time, deliberately: every exchange invalidates the positions the next would be
    computed from. Crossed panes are tried first because they are the pathological state and
    the one a second crash would leave hardest to reason about — but a crossed pane that
    *cannot* be unwound is recorded rather than returned as the answer, so it never blocks a
    slot displacement that is one exchange from fixed.
    """
    step, blocked = _crossed_unwind(arrangement)
    if step is not None:
        return step, blocked
    slot_step, slot_blocked = _slot_unwind(arrangement)
    return slot_step, (*blocked, *slot_blocked)
