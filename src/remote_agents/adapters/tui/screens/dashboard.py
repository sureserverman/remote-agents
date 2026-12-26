"""The resting position: projects on the left, sessions and notifications on the right.

Two screens live here. `ProjectsPaneScreen` is the projects position whose rows open a
project's sessions — the console's **left pane** in its entirety, and the base the dashboard
builds on. `DashboardScreen` is that plus the two right-hand regions, which is what
a bare terminal running `remote-agents tui` still shows.

`DashboardScreen` subclasses the projects picker rather than replacing it, so the filter,
its debounce, the catalogue refresh, and the never-empty stack guarantee are inherited —
what this module adds is the shape: a right-hand column showing the running sessions
(reloaded on reveal and on the same 10-second cadence the sessions list uses, which is also
where the console notices what the other writer did, since `load_sessions` is the sync choke
point) and the notifications feed pane, which reads the durable activity table.

The two lists share the base class's one row-selection handler; session rows carry a
namespaced key (`session:<id>`) so `choose` can route without a second dispatch chain.

DEC-009 note: the sessions pane's and feed pane's empty states are declared and tested
here, in this module's own tests — not by `test_empty_states.py`'s exhaustiveness sweep,
which walks `ChoiceScreen.empty_state` across the registry and therefore covers only the
dashboard's *projects* list. The sweep is exhaustive over positions, not over this
screen's auxiliary panes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine, Iterable, Mapping
from datetime import datetime
from functools import cached_property, partial

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.notifications import SeverityLevel
from textual.timer import Timer
from textual.widgets import Footer, Header, Input, OptionList, Static, TextArea
from textual.widgets.option_list import Option, OptionDoesNotExist

from remote_agents.adapters.tui.rows import (
    layout_height,
    limit_rows_lines,
    openable,
    session_contents,
    session_counts_content,
)
from remote_agents.adapters.tui.screens.base import (
    AGE_TICK_SECONDS,
    ChoiceScreen,
    held_option_id,
    restore_highlight_by_id,
    row_width,
    status_classes,
)
from remote_agents.adapters.tui.screens.feed import FeedRegion
from remote_agents.adapters.tui.screens.launch import ProjectsScreen
from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen
from remote_agents.adapters.tui.screens.sessions import session_ages, sessions_title
from remote_agents.adapters.tui.theme import status_bar_palette
from remote_agents.application.host_remote_control import (
    HostRemoteControlService,
    first_profile,
    host_remote_control_explanation,
    pair_available,
    pairing_profile,
)

# The same word this pane's reading has always used, kept under its old private name so the
# rest of this module reads unchanged. It is defined in `application/` because the settings
# screen's Claude row says it too, and both driver adapters draw that row -- two literals
# would make the two rows agree on the word instead of sharing it.
from remote_agents.application.remote_control_default import (
    UNAVAILABLE as _HOST_UNAVAILABLE,
)
from remote_agents.application.remote_control_default import (
    remote_control_default_word,
)
from remote_agents.application.session_views import LimitRow, limit_rows
from remote_agents.domain.models import ProfileId, SessionRecord
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
)
from remote_agents.ports.agent_usage import AgentLimits, LimitsAbsence
from remote_agents.ports.console import RemoteControlMark, RemoteControlTone, StatusBarPalette
from remote_agents.ports.host_remote_control import HostRemoteControlSpec
from remote_agents.ports.state_events import StoreChanged, Unsubscribe

_LOG = logging.getLogger(__name__)

_SESSION_KEY_PREFIX = "session:"
_SESSIONS_AUTO_REFRESH = 60.0

#: The sessions pane's one line when nothing runs — DEC-009's answer for this pane.
_NO_SESSIONS = "No sessions are running."

NO_LIMITS = "No agent limits reported."
"""DEC-009's answer for the limits pane, reached by one situation rather than three.

**It used to be reached three ways** -- a host that wired no reader, a read that raised, and
every installed agent publishing nothing -- on the argument that the three were one sentence
to the owner. They are not: two of them are ordinary and self-resolving and the third is a
fault, and collapsing them cost the owner the entire grid every time Claude's borrowed cache
aged past its thirty-minute fence. Those three now keep the grid and name the silence in the
row it belongs to (`LimitsAbsence`, DEC-061).

What is left is the one state with genuinely nothing to lay out: a host that offers no agents
at all. Still declared rather than blank, because a pane with no runtime-variable empty state
is what DEC-009 forbids -- but now a statement about this host, which is checkable, rather
than about every provider, which was not.
"""

_EMPTY_LIMITS_ROW = "limits:none"
"""A stable id for the empty row, so a redraw can tell it from an agent's row."""

_LIMITS_ROW_PREFIX = "limits:"
"""A line of the pane that opens nothing: the header, a continuation, a summary. Disabled."""

_LIMITS_OPEN_PREFIX = "limits:row:"
"""An agent's first line when it has a reading or an inventory: Enter opens it (R12)."""

_LIMITS_BLOCK_PREFIX = "limits:block:"
"""A line of the open row's block: reachable, so a long inventory can be scrolled to in a pane
tmux cannot grow, and Enter on it closes the row -- an answer, not silence."""

LIMITS_TITLE = "Limits"

HOST_REMOTE_CONTROL_KEY = "h"


def host_settings_row(profile_id: ProfileId) -> str:
    """The Settings row of one agent's switch for this computer, the row that draws what each
    direction costs and acts on its press.

    Defined here, beside the key that opens the first of them, because the Settings screen
    imports from this module and not the reverse.
    """
    return f"settings:{profile_id}-remote-control"


#: Pairing, on the same screen as the reading it depends on. `P` rather than `p` because
#: the sessions pane advertises `p` for Projects, and a key the frame names for one subject
#: must not quietly mean another -- the same rule that kept the toggle off `m`.
HOST_PAIR_KEY = "P"
"""`h` for *host*, which is the one thing that distinguishes this toggle from `m`.

`m` on a session row toggles Remote Control for that pane; this toggles it for the machine.
Sharing a letter across the two subjects is precisely the confusion `HostRemoteControlSpec.title`
names the provider to avoid, so they are deliberately different keys.

Free on both screens that carry the line, which is not the same as being free everywhere:
`DashboardScreen` binds `d` and inherits `slash`, `o` and `ctrl+t` from the projects picker;
`LimitsPaneScreen` binds nothing of its own. The Sessions pane has its own row bindings.
Its `m` opens Remote Control for the selected session.

This is a screen binding inside this process. It consumes no tmux root key (DEC-093).
"""

#: The Settings position, opened from the resting position because both of its rows are facts
#: about this machine rather than about anything the dashboard has highlighted.
#:
#: **Spelled `comma` rather than `","`, and that is Textual rather than a style choice.**
#: `Binding.make_bindings` splits a binding's key on `,` to unroll a list of keys, so a literal
#: comma raises `InvalidBinding("Can not bind empty string")` at import --
#: `textual/binding.py:148` on the pinned 8.2.8. `comma` is the name `_character_to_key` gives
#: the same key, and it is what `Pilot.press` takes too.
#:
#: **A punctuation key on purpose.** Every free letter on this chain is one the frame advertises
#: for something else: `a i r s f c m` are the sessions pane's row keys, named on its action
#: line; `d`, `h` and `P` are this screen's; `o`, `p` and `slash` belong to the projects list.
#: The rule those comments state is that a key the frame names for one subject must not quietly
#: mean another, and the honest way to keep it with the letters spent is to stop spending
#: letters. `,` is also what an owner expects from every other tool that has a settings screen.
#:
#: **Not a root binding, so `CONSOLE_BINDINGS` is untouched**, exactly as `h` and `p` record:
#: this is a screen binding inside our own process, and the root-key budget -- keys every agent
#: on this tmux server can never receive -- is unaffected by it (DEC-093).
#: `tests/architecture/test_the_console_key_budget_is_one_place.py` asserts that distinction for
#: this key rather than leaving it to this comment.
SETTINGS_KEY = "comma"

#: How each reading of the daemon is put into words, and the whole of why this table exists.
#:
#: `ERRORED` and `UNREACHABLE` derive the same `RemoteControlState` (UNKNOWN) and open the same
#: two directions, so a surface rendering the *state* would spell them identically -- and one
#: did. They are different facts: ERRORED is the daemon answering that its own connection is
#: broken, UNREACHABLE is this project never having had the conversation, which on a host with
#: no `codex` installed is every path at once. An owner told "errored" for the second one can
#: press the toggle forever and never learn the binary is missing. So this keys off the
#: connection, in the surface's own words.
#:
#: `DAEMON_ABSENT` is deliberately not "off" either, for the reason its own docstring gives:
#: the enrollment preference outlives the process that serves it, and "off" is the direction of
#: wrongness an owner acts on by not acting.
#:
#: The direction *labels* are not spelled here -- they are `HOST_REMOTE_CONTROL_LABELS`, and
#: this table is about readings rather than about actions.
#:
#: **They are short because the pane truncates, and truncation is not a cosmetic failure
#: here.** `#limits-pane` is `text-wrap: nowrap; text-overflow: ellipsis`, and its content is
#: 28 columns at an 80-column terminal -- 23 of them spent before the reading begins. The
#: first version of this table read "on, but its connection is broken" for ERRORED and "on,
#: still connecting" for CONNECTING; both painted as `Codex Remote Control · on, …`, so the
#: two were indistinguishable *and* the broken one read as "on". Measured at 80x24, not
#: reasoned about. Every word here is now distinct within its first four characters, and none
#: of them truncates into a different state's word. The nuance those long phrases carried
#: moved to `_HOST_CONNECTION_EXPLANATIONS`, which is rendered where the owner acts rather
#: than in a row that cannot hold it.
_HOST_CONNECTION_WORDS: dict[HostConnection, str] = {
    HostConnection.CONNECTED: "on",
    HostConnection.DISABLED: "off",
    HostConnection.CONNECTING: "connecting",
    HostConnection.DAEMON_ABSENT: "no daemon",
    HostConnection.ERRORED: "link broken",
    HostConnection.UNREACHABLE: "unreachable",
}

#: What to say when the policy opens *both* directions, keyed by the reading that opened them.
#:
#: Both readings mean "we do not know", and they mean it for opposite reasons -- so the remedy
#: is the sentence that actually differs, and it is the half an owner can act on. Consulted
#: with `.get`, because a connection added later that opens two directions must still be
#: refused with the reading rather than with a `KeyError` out of a message handler.
_HOST_AMBIGUOUS_REMEDY: dict[HostConnection, str] = {
    HostConnection.ERRORED: (
        "The daemon is enrolled but says its own connection is broken. Restart it where "
        "codex runs, then press again."
    ),
    HostConnection.UNREACHABLE: (
        "This project could not talk to codex at all — check that it is installed and on "
        "PATH, then press again."
    ),
}

#: The sentence behind each reading, for the screens that have room for one.
#:
#: The pane row cannot hold this and must not try; the bot has carried an equivalent table
#: since Task 3.2 and the terminal had nothing, which left a truncated row as the whole of
#: what a terminal owner could learn. Rendered by the direction chooser, which is the screen
#: an owner reaches precisely when the reading is one they cannot act on confidently.
_HOST_CONNECTION_EXPLANATIONS: dict[HostConnection, str] = {
    HostConnection.CONNECTED: (
        "This machine is enrolled and a codex daemon is running to serve it. Whether the "
        "link to OpenAI is healthy right now is not something this can see."
    ),
    HostConnection.CONNECTING: (
        "The setting has taken and the link to the relay is still settling."
    ),
    HostConnection.DISABLED: ("This machine is not enrolled, so no phone can reach it."),
    HostConnection.DAEMON_ABSENT: (
        "The setting is on, but no codex daemon is running to serve it, so no phone can "
        "reach this machine right now. Start a codex session, or press on again, and it "
        "becomes reachable -- which is why this is not shown as off."
    ),
    HostConnection.ERRORED: (
        "The daemon answered and reported that this machine is enrolled but its link to the "
        "relay is broken."
    ),
    HostConnection.UNREACHABLE: (
        "Nothing could be read, so nothing is known -- deliberately not reported as off. "
        "Either codex did not answer (it may not be installed, and only OpenAI's standalone "
        "build can *start* a daemon), or the file codex keeps its setting in could not be "
        "read. Sessions launched by any build can still attach to a daemon once one is "
        "running."
    ),
}


def host_remote_control_line(status: HostRemoteControlStatus | None, title: str) -> str:
    """The one line about this machine's host Remote Control, where there is room for it.

    Module-level and named so the render can be asserted across all six connections without
    driving a Textual app to reach each one -- the same reason `remote_control_entries` is a
    function beside the screen that calls it rather than a method on it.
    """
    word = _HOST_UNAVAILABLE if status is None else _host_word(status)
    return f"{title} · {word}"


#: How long a pane waits for a switch's reading before it is drawn without it.
HOST_READ_PATIENCE = 0.5


class HostReads:
    """The readings of this computer's switches in flight, one an agent.

    Each runs its agent's own program, which can be slow. A pane is not painted before its first
    load ends, so waiting for one would leave the whole console blank. `landed` is called for each
    that ends after the wait did."""

    def __init__(self, landed: Callable[[], None]) -> None:
        self._landed = landed
        self._running: dict[ProfileId, asyncio.Task[None]] = {}

    async def run(
        self,
        reads: Mapping[ProfileId, Callable[[], Coroutine[object, object, None]]],
        patience: float | None,
    ) -> None:
        """Start each read, unless its last one still runs, and wait `patience` for these, None for
        as long as they take."""
        for profile_id, read in reads.items():
            if profile_id not in self._running:
                task = asyncio.create_task(read())
                self._running[profile_id] = task
                task.add_done_callback(partial(self._ended, profile_id))
        asked = {self._running[profile_id] for profile_id in reads}
        if asked:
            _, late = await asyncio.wait(asked, timeout=patience)
            for task in late:
                task.add_done_callback(lambda _task: self._landed())

    def _ended(self, profile_id: ProfileId, _task: asyncio.Task[None]) -> None:
        del self._running[profile_id]


def _host_word(status: HostRemoteControlStatus) -> str:
    """The word for a reading. One with a reason of its own is *unknown*: "unreachable" there would
    be read as a computer that nobody can reach."""
    if status.reason:
        return "unknown"
    return _HOST_CONNECTION_WORDS[status.connection]


def host_explanation(status: HostRemoteControlStatus, spec: HostRemoteControlSpec) -> str:
    """What a reading means, for the screens that have room for it."""
    return host_remote_control_explanation(status, spec, _HOST_CONNECTION_EXPLANATIONS)


#: How the console bar marks each host reading (R6). Only a live link is `on` and only an
#: unenrolled host is `off`; a link the daemon reports broken is its own mark, and every
#: reading that means "not known" -- connecting, no daemon, unreachable -- is `?`, for the
#: reason `DAEMON_ABSENT` is not worded "off" above.
_HOST_CONNECTION_TONES: dict[HostConnection, RemoteControlTone] = {
    HostConnection.CONNECTED: RemoteControlTone.ON,
    HostConnection.DISABLED: RemoteControlTone.OFF,
    HostConnection.ERRORED: RemoteControlTone.BROKEN,
}

#: How the console bar marks a stored default. `Claude's default` is not `off`
#: (`REMOTE_CONTROL_DEFAULT_LABELS` says why), so it is `?`.
_STORED_DEFAULT_TONES: dict[RemoteControlDefault, RemoteControlTone] = {
    RemoteControlDefault.ON: RemoteControlTone.ON,
    RemoteControlDefault.OFF: RemoteControlTone.OFF,
}


def _host_mark(profile_id: ProfileId, host: HostRemoteControlStatus | None) -> RemoteControlMark:
    if host is None:
        return RemoteControlMark(str(profile_id), _HOST_UNAVAILABLE, RemoteControlTone.UNKNOWN)
    return RemoteControlMark(
        str(profile_id),
        _host_word(host),
        _HOST_CONNECTION_TONES.get(host.connection, RemoteControlTone.UNKNOWN),
    )


def _default_mark(profile_id: ProfileId, stored: RemoteControlDefault | None) -> RemoteControlMark:
    tone = RemoteControlTone.UNKNOWN
    if stored is not None:
        tone = _STORED_DEFAULT_TONES.get(stored, tone)
    return RemoteControlMark(str(profile_id), remote_control_default_word(stored), tone)


def remote_control_marks(
    hosts: Mapping[ProfileId, HostRemoteControlStatus | None],
    defaults: Mapping[ProfileId, RemoteControlDefault | None],
) -> tuple[RemoteControlMark, ...]:
    """The declared Remote Control readings as the console bar draws them: `claude … · codex …`.

    One mark for each agent, the stored defaults first and then the switches of this computer. An
    agent that declares both is marked by its switch, unless its default is on: sessions that
    start connected can be reached with the switch off, so "off" would be false. The words are
    the ones the pane's own lines end in -- `remote_control_default_word` and
    `_HOST_CONNECTION_WORDS` -- so the bar and the pane cannot disagree (DEC-084/DEC-085).
    """
    return (
        *(_default_mark(agent, value) for agent, value in defaults.items() if agent not in hosts),
        *(
            _default_mark(agent, RemoteControlDefault.ON)
            if defaults.get(agent) is RemoteControlDefault.ON
            else _host_mark(agent, status)
            for agent, status in hosts.items()
        ),
    )


class HostPairAction(Message):
    """Posted by the pairing key so the code is minted on this screen's own pump.

    Same reason as `HostRemoteControlAction`: the modal this leads to suspends its caller,
    and a binding body runs on the App's pump (DEC-068).
    """


class HostRemoteControlAction(Message):
    """The `h` key, handed to the screen's own pump before anything can suspend on it.

    Posted rather than performed for the reason `RowStopAction` records in full: Textual
    dispatches a screen's non-priority binding from `App._on_key` -> `_check_bindings` ->
    `run_action`, so the action body runs on the **App's** message-pump task. `ask_to_confirm`
    suspends its caller until the modal answers, and suspending there stops the app draining
    messages at all -- observed on the owner's real workstation as a modal that drew correctly
    and then answered no key, including quit.

    DEC-068 is the decision that put a screen binding on DEC-025's list of forbidden callers,
    and this is its required shape: the handler `on_host_remote_control_action` runs on the
    screen's own pump, which is where every confirmation in this tree is raised from.
    """


def _read_clock() -> str:
    """The local time of a successful limits read, as the border says it (`read 22:36`).

    A function of its own so a test can freeze it: nothing else about the pane depends on the
    clock.
    """
    return datetime.now().astimezone().strftime("%H:%M")


DASHBOARD_HINT = "enter open · d detail · / filter · o order"
"""The dashboard's muted hint row: the keys that mean something on its resting position."""


class _RightColumn(Vertical):
    """The dashboard's right column, which redraws the limits region when its own size changes.

    The region picks its layout from this column's height (R14, `_limits_room`), and
    the column can change height with no terminal resize: after one, the status line above it
    still holds the text it was padded to for the old width, wraps to two rows for a layout
    pass, and only then settles back to one. Deciding once, on the terminal's resize, kept the
    answer from that pass, so one size drew two layouts depending on the size before it
    (Stage 3 demo, m3). The redraw changes the panes inside the column, never the column, so
    it cannot feed back into another resize.
    """

    def on_resize(self, event: events.Resize) -> None:
        screen = self.screen
        if isinstance(screen, DashboardScreen) and screen.showing:
            screen._draw_limits()


class LimitsRegion:
    """The account-wide limits render, shared by the dashboard and the console's own pane.

    A mixin rather than a base class, and for the reason `FeedRegion` next door gives: its two
    users differ in what else they are — the dashboard is the projects position with regions
    bolted on, and the limits pane is nothing else at all. What is shared is the *render*; what
    each surface keeps is placement and chrome.

    Written when the console gained a limits pane of its own. Before that the render lived as a
    private method on `DashboardScreen`, which is exactly why the console had none: the pane is
    composed by a screen only `remote-agents tui` mounts, and the console's panes are
    three separate processes that never mount it. Copying the method into a fourth would have
    been the second renderer DEC-043 exists to prevent.
    """

    #: Whether this position gives the console's status bar its Remote Control words
    #: (DEC-105). The console's limits pane alone: the dashboard is bare `tui`'s, which has no
    #: bar and draws its own rows -- the same screen-type gate `_publish_selection` uses.
    publishes_remote_control = False

    #: What the bar was last given, as `(marks, palette)`, or `None` before anything was.
    _remote_control_written: tuple[tuple[RemoteControlMark, ...], StatusBarPalette] | None = None
    _remote_control_wanted: tuple[tuple[RemoteControlMark, ...], StatusBarPalette] | None = None
    _remote_control_pending = False
    _remote_control_lock: asyncio.Lock | None = None
    #: The readings the rows were last built from, so their ages can be re-rendered without a
    #: read (`_tick_limit_ages`); `None` until a read succeeds.
    _limit_entries: tuple[AgentLimits, ...] | None = None

    @cached_property
    def _host_statuses(self) -> dict[ProfileId, HostRemoteControlStatus | None]:
        """The last reading of each switch of this computer. One with none reads *unavailable*:
        before the first read there is nothing this surface can honestly claim about it."""
        return {}

    @cached_property
    def _stored_defaults(self) -> dict[ProfileId, RemoteControlDefault | None]:
        """The last reading of each stored default, on the same terms."""
        return {}

    def _publish_remote_control(self) -> None:
        """Give the bar the readings this pane draws, in the active theme's colours.

        Scheduled, and coalesced through a lock and a latest-value slot for the reason
        `SessionsPaneScreen._publish_selection` gives in full: independent tmux writes finish
        in any order, and the last one written is what the bar says until the next.
        """
        if not self.publishes_remote_control:
            return
        if self.services.console_publish_remote_control is None:
            return
        marks = self._remote_control_marks()
        wanted = (marks, status_bar_palette(self.app.current_theme))
        if wanted == self._remote_control_wanted:
            return
        self._remote_control_wanted = wanted
        self._remote_control_pending = True
        self.run_worker(
            self._write_remote_control(), name="publish-remote-control", exit_on_error=False
        )

    async def _write_remote_control(self) -> None:
        publish = self.services.console_publish_remote_control
        if publish is None:
            return
        if self._remote_control_lock is None:
            self._remote_control_lock = asyncio.Lock()
        async with self._remote_control_lock:
            while self._remote_control_pending:
                self._remote_control_pending = False
                wanted = self._remote_control_wanted
                if wanted == self._remote_control_written:
                    continue
                # Unset or not, one call: `wanted` carries the marks, or `None` for the unset.
                marks, palette = wanted or (None, status_bar_palette(self.app.current_theme))
                try:
                    await publish(marks, palette)
                except Exception:
                    _LOG.debug(
                        "the console's Remote Control words were not published", exc_info=True
                    )
                else:
                    self._remote_control_written = wanted

    async def _unpublish_remote_control(self) -> None:
        """Unset the bar's words, awaited: a limits pane that is gone makes no claim."""
        if self._remote_control_written is None:
            return
        await self._settle_remote_control(None)

    async def _settle_remote_control(
        self, wanted: tuple[tuple[RemoteControlMark, ...], StatusBarPalette] | None
    ) -> None:
        """Write *wanted* now, behind any write in flight; `None` unsets the bar's words."""
        self._remote_control_wanted = wanted
        self._remote_control_pending = True
        await self._write_remote_control()

    async def _reload_limits(self) -> None:
        """Redraw the account-wide limits, or leave whatever is drawn exactly as it is.

        Failure leaves the pane alone, which is the same contract `_reload_sessions_pane` and
        `_reload_feed` state: the rows already drawn are stale, not wrong, and a background read
        having a bad moment must never blank a pane the owner is reading.

        The rows come from `limit_rows`, so this pane and the bot's block are one decision
        rendered twice rather than two renderers that agree today (DEC-043). What stays here is
        placement, colour and the disabled-row rule -- the surface's half.

        **Three reads, and neither of the last two is conditional on the others.** The limits
        reader, the host toggle and Claude's stored default are separate capabilities: a host
        that wired one and not the others is an ordinary composition, so an early return on an
        absent `limits` would have taken both lines off a pane that could still draw them. The
        redraw happens once, after all three, so a pane never flickers between one fact and
        three.
        """
        await self._reload_host_remote_controls()
        await self._reload_remote_control_defaults()
        reader = self.services.backend.limits
        if reader is not None:
            try:
                entries = await reader()
            except Exception:
                _LOG.exception("the agent limits pane could not be reloaded")
                if not self._limit_rows:
                    # **A fault before the first success reads as a fault, not as pending.**
                    # The rule above -- a failed read leaves the drawn rows alone, because they
                    # are stale rather than wrong -- needs something drawn to be about. With
                    # nothing drawn, leaving the pane alone left the seed's *no reading yet*
                    # standing, so a host whose reader raises on every attempt presented as one
                    # merely waiting for its first answer. Those are the two absences DEC-061
                    # is most concerned to keep apart: one resolves itself and one needs a
                    # person. Narrow on purpose -- the moment any real figure has been drawn,
                    # the stale-not-wrong contract takes over again and this branch is dead.
                    self._limit_rows = limit_rows(
                        tuple(
                            AgentLimits(profile, absence=LimitsAbsence.UNREADABLE)
                            for profile in self._agent_profiles()
                        ),
                        self._agent_profiles(),
                        self.services.names,
                    )
            else:
                self._limit_entries = tuple(entries)
                self._limit_rows = self._rows_of(self._limit_entries)
                # Only a read that succeeded dates the figures (R5): a reload that raises
                # leaves the drawn figures and, with them, the time they were read.
                self._limits_read_at = _read_clock()
        self._draw_limits()

    def _seed_options(self) -> tuple[Option, ...]:
        """What the pane holds before its first read.

        **The sentence, and no longer a grid of phrases.** For one day this seeded a row per
        curated profile reading *no reading yet*, which was true and useful while the grid
        carried every agent. Since the 2026-09-09 narrowing it cannot: which agents belong on
        the grid is "those that publish limits at all", and that is an answer only a reading
        produces. Seeding a guess would put rows on screen that the first read then removes.

        The window this covers is one reload -- `_reload_limits` runs on mount -- and on a host
        that wired no limits reader at all it is the permanent and correct state, because with
        no reader nothing can report. DEC-009 is satisfied the way it was before: a declared
        empty state rather than a blank box.
        """
        return (Option(NO_LIMITS, id=_EMPTY_LIMITS_ROW, disabled=True),)

    def _agent_profiles(self) -> tuple[ProfileId, ...]:
        """Every agent this host offers, which is what the grid's rows are.

        Read off the surface's own profile narrowing rather than from the readings, so the
        table's shape is a property of the host and not of what the providers happened to
        publish this minute. An agent that answered nothing keeps its row and says which
        silence it is (DEC-061); the pane loses its grid only on a host offering no agents at
        all, which is the empty state DEC-009 requires it to declare.
        """
        return tuple(ProfileId(profile.profile_id) for profile in self.services.profiles)

    async def _reload_host_remote_controls(self) -> None:
        """Re-read each switch of this computer, or leave its last reading drawn.

        `HostRemoteControlService.status()` answers a reading rather than raising -- a boundary
        that would not answer *is* UNREACHABLE -- so the `except` here is for the shapes it
        cannot promise about (a composition wiring something else, a cancelled read), and it
        follows the pane's contract rather than inventing one: what is drawn is stale, not
        wrong, and a background read having a bad moment must never blank a line the owner is
        reading.
        """
        switches = self.services.backend.host_remote_controls
        await self._read_host_remote_controls(switches, HOST_READ_PATIENCE)

    async def _read_host_remote_controls(
        self, switches: Mapping[ProfileId, HostRemoteControlService], patience: float | None
    ) -> None:
        reads = {
            profile_id: partial(self._read_host_remote_control, profile_id, switch)
            for profile_id, switch in switches.items()
        }
        await self._host_reads.run(reads, patience)

    async def _read_host_remote_control(
        self, profile_id: ProfileId, switch: HostRemoteControlService
    ) -> None:
        try:
            self._host_statuses[profile_id] = await switch.status()
        except Exception:
            _LOG.exception("%s could not be read", switch.spec.title)

    @cached_property
    def _host_reads(self) -> HostReads:
        return HostReads(self._draw_late_reading)

    def _draw_late_reading(self) -> None:
        if self.is_attached and self.showing:
            self._draw_limits()

    def show_host_remote_control(
        self, profile_id: ProfileId, status: HostRemoteControlStatus | None
    ) -> None:
        """Draw a reading this region did not read itself.

        The one caller is `RemoteAgentsTui.set_host_remote_control`, which has just been
        handed the daemon's own reading of the change it made. Named rather than reaching
        into `_host_statuses` from the app, so the pane's one write path is a method the pane
        declares instead of an attribute a caller happens to know about.
        """
        self._host_statuses[profile_id] = status
        self._draw_limits()

    async def _reload_remote_control_defaults(self) -> None:
        """Re-read each stored Remote Control default, or leave its last reading drawn.

        The third read, and the one whose subject is an *intention* rather than an observation:
        a host line says what the machine's daemon is doing now, this one says what the agent's
        next pane will come up as. Neither can answer for the other, which is why both are read.

        The port promises never to raise for a read, so the `except` here is for the shapes it
        cannot promise about (a composition wiring something else, a cancelled read), and it
        keeps the pane's contract rather than inventing one: what is drawn is stale, not wrong.
        """
        for profile_id, setting in self.services.backend.remote_control_defaults.items():
            try:
                self._stored_defaults[profile_id] = await setting.port.read()
            except Exception:
                _LOG.exception("%s's stored default could not be read", setting.title)

    def _remote_control_marks(self) -> tuple[RemoteControlMark, ...]:
        """The bar's marks: one for each declared switch and default, read or not yet."""
        backend = self.services.backend
        return remote_control_marks(
            {agent: self._host_statuses.get(agent) for agent in backend.host_remote_controls},
            {agent: self._stored_defaults.get(agent) for agent in backend.remote_control_defaults},
        )

    def show_remote_control_default(
        self, profile_id: ProfileId, value: RemoteControlDefault | None
    ) -> None:
        """Draw a stored default this region did not read itself.

        Shaped after `show_host_remote_control` above, and **it has no production caller today**
        -- said plainly here because the first version of this docstring claimed the parity
        without it, and a method asserting a symmetry it does not have is worse than a method
        with no docstring. Found by the Stage 2 gate's Tier-2 review.

        The host method has a caller because the host toggle is *issued by the app*:
        `RemoteAgentsTui.set_host_remote_control` performs the write and then hands the
        daemon's own reading back to whichever screen asked, so pushing it in beats a second
        round trip that could only disagree. Claude's stored default has no such path --
        `SettingsScreen.advance_remote_control_default` reads, writes and re-reads
        entirely on its own screen, which is the shape DEC-025 wants for a row that needs no
        confirmation, and it never reaches into this region.

        **Nothing is stale as a result**, which is why this is a loose end rather than a
        defect. Settings is *pushed* over the dashboard rather than switched to, so the only
        way back is an escape that fires `on_reveal`, and that calls `_reload_limits` -- a real
        re-read. The window in which this region holds an old value is exactly the window in
        which it is covered by the screen doing the writing.

        Kept rather than deleted because the sub-plan's Task 2.1 names it, and because the one
        arrangement that would need it is coming: if a later surface ever writes this default
        from a position that does not pass through `on_reveal`, this is the seam it pushes
        through. If sub-plan 03's console leaves no such position, the honest change is to
        delete this and its test rather than to keep explaining it.
        """
        self._stored_defaults[profile_id] = value
        self._draw_limits()

    #: The last successful read, so a resize can re-measure without a provider sweep.
    _limit_rows: tuple[LimitRow, ...] = ()

    #: When the figures drawn were last read successfully, as `HH:MM` in local time. `None`
    #: until a read has succeeded, which is also what a host with no limits reader stays at.
    _limits_read_at: str | None = None

    #: The profile whose row is open (R12), or `None`. One row at a time, held here so a redraw
    #: -- the sixty-second reload, a resize -- keeps it open.
    _expanded: str | None = None

    #: A row to put the cursor on at the next draw, when the one it was on has gone (a closed
    #: block's line). Consumed by that draw.
    _limits_cursor: str | None = None
    #: Whether the region is too short for the stacked rows (R14), as the last draw decided.
    _compact: bool = False
    #: Whether a draw for a pane with no width yet has asked for its one draw more.
    _asked_again: bool = False

    def _rows_of(self, entries: tuple[AgentLimits, ...]) -> tuple[LimitRow, ...]:
        return limit_rows(
            entries,
            self._agent_profiles(),
            self.services.names,
            switches=self.services.backend.limit_accounts,
        )

    def _tick_limit_ages(self) -> None:
        """Rebuild the rows from the readings last read, and redraw them if their words changed.

        An opened row says how long ago it was read (`read 8s ago`), and that age is decided in
        `limit_rows`: built only at the read, once a minute, it stood still while the reading
        aged. Nothing is read here, so a reading whose source has since failed keeps ageing on
        screen, which is what it is doing.
        """
        if self._limit_entries is None:
            return
        rows = self._rows_of(self._limit_entries)
        if rows != self._limit_rows:
            self._limit_rows = rows
            self._draw_limits()

    def _draw_limits(self) -> None:
        """Draw the rows last read, as the layouts `rows.limit_rows_lines` lays out.

        **Remote Control has no lines here any more** (R15). Both facts -- this machine's host
        toggle and Claude's stored default -- are host facts. Under console hosting the bar
        carries them from the words `_publish_remote_control` hands it, which is why that publish
        runs first and runs regardless; on bare `remote-agents tui` the dashboard's header
        carries them beside the running count (`_redraw_header`). Settings keeps the full wording.

        The border's bottom-right says when the figures were read, and which key closes the row
        that is open (R5). The tick-and-arrow legend that used to sit there is F1's.
        """
        self._publish_remote_control()
        found = self.query("#limits-pane")
        if not found:
            return
        pane = found.first(OptionList)
        held_id, self._limits_cursor = self._limits_cursor or held_option_id(pane), None
        # As if no scroll bar were there. Whether one comes is worked out below from the rows the
        # region can have, never read off the pane: a draw that follows the bar it caused itself
        # can go on for ever.
        width = row_width(pane) + pane.scrollbar_size_vertical
        pane.clear_options()
        self._redraw_header()
        rows = self._limit_rows
        self.set_pane_subtitle(pane, "")
        if not rows:
            # Reached only by a host that offers no agents at all -- the one state in which
            # there is genuinely nothing to lay out. It is still a *declared* empty state
            # (DEC-009), and it is no longer reached by "nothing answered this minute": that
            # was never a property of the pane's contents, and treating it as one is what cost
            # the owner the whole grid every time Claude's borrowed cache went stale behind
            # its thirty-minute fence.
            #
            # A *successful* read that found nothing is still not the same event as a read
            # that raised. The raising read leaves the last figures drawn, up in
            # `_reload_limits`; this branch is the other one.
            pane.add_option(Option(NO_LIMITS, id=_EMPTY_LIMITS_ROW, disabled=True))
            _fit_to_content(pane, (Content(NO_LIMITS),), on_measured=self._fit_own_pane)
            return
        if width <= 0:
            # Drawn inside `populate`, before the pane has been laid out: the lines are built
            # for an unknown width now and rebuilt for the real one after the first refresh --
            # the same deferral `_fit_to_content` makes for its measurement. Once: a pane that
            # still has no width is drawn when it is resized, not at every refresh until then.
            if not self._asked_again:
                self._asked_again = True
                pane.call_after_refresh(self._draw_limits)
        else:
            self._asked_again = False
        if self._expanded not in {row.profile for row in rows if openable(row)}:
            self._expanded = None
        room = self._limits_room(pane) if width > 0 else None
        if room is not None:
            self._compact = room < layout_height(rows, width)
        lay = partial(limit_rows_lines, rows, expanded=self._expanded, compact=self._compact)
        lines = lay(width or None)
        if room is not None and room < len(lines):  # a scroll bar will cover the last cells
            lines = lay(max(width - pane.styles.scrollbar_size_vertical, 1))
        for index, line in enumerate(lines):
            if line.profile is not None:
                # An agent's first line, when it has a reading or an inventory: Enter opens it.
                option = Option(line.content, id=f"{_LIMITS_OPEN_PREFIX}{line.profile}")
            elif line.block is not None:
                option = Option(line.content, id=f"{_LIMITS_BLOCK_PREFIX}{line.block}:{index}")
            else:
                option = Option(line.content, id=f"{_LIMITS_ROW_PREFIX}{index}", disabled=True)
            pane.add_option(option)
        if held_id is not None:
            try:
                held = pane.get_option_index(held_id)
            except OptionDoesNotExist:
                held = None
            if held is not None:
                pane.highlighted = held
        read = f"read {self._limits_read_at}" if self._limits_read_at else ""
        if self._expanded is not None:
            read = f"enter collapse · {read}" if read else "enter collapse"
        self.set_pane_subtitle(pane, read)
        _fit_to_content(pane, [line.content for line in lines], on_measured=self._fit_own_pane)

    def _limits_room(self, pane: OptionList) -> int | None:
        """The most lines this region can show without scrolling. `None`: not known.

        Never what the pane is drawn at, which `_fit_to_content` sets from the very lines this
        decides, so that no answer can flip between draws.
        """
        return None

    def _redraw_header(self) -> None:
        """Nothing: only bare `tui`'s dashboard has a header to put the Remote Control words in."""

    async def open_limits_row(self, key: str) -> None:
        """Enter on an agent's line opens its row, or closes it if it is the one open (R12).

        Opening mutates nothing -- it only draws what the row already holds -- so it needs no
        confirmation, busy interlock or policy, which is the reason `LimitsPaneScreen` can still
        say it takes no mutating key. One row is open at a time. The redraw refits the pane's
        height (`_fit_to_content`), and `_fit_own_pane` asks tmux for the rows when the console
        hosts it.
        """
        if key.startswith(_LIMITS_BLOCK_PREFIX):
            # Enter on a line of the open block closes its row, and the cursor goes back to it.
            profile = key.removeprefix(_LIMITS_BLOCK_PREFIX).rsplit(":", 1)[0]
            self._expanded = None
            self._limits_cursor = f"{_LIMITS_OPEN_PREFIX}{profile}"
        else:
            profile = key.removeprefix(_LIMITS_OPEN_PREFIX)
            self._expanded = None if self._expanded == profile else profile
        self._draw_limits()

    def _fit_own_pane(self, height: int) -> None:
        """What the limits list measured, for a surface that sizes its own tmux pane.

        Nothing here: the dashboard's region lives inside a Textual layout. The console's
        limits pane overrides it.
        """


class ProjectsPaneScreen(ProjectsScreen):
    """The projects position that opens a project on its sessions — the console's left pane.

    `ProjectsScreen` draws the list and leaves what choosing one does to its subclass. This
    screen opens the project's sessions (master OD-36), and it exists as its own class
    because two surfaces need exactly that behavior: the console's **left pane**, which is its
    whole content, and the combined dashboard, which adds the two right-hand regions on top.

    `DashboardScreen` therefore subclasses *this* rather than `ProjectsScreen`. The alternative
    — each surface routing a chosen project itself — is one behavior written twice, and the two
    copies would only have to disagree once.
    """

    #: The design's line under the list (the console facelift): the pane's keys, then what
    #: happens to this slot when a session opens. `$text-dim`, one row, never wrapped.
    FOOTER_LINE = (
        "enter choose · / filter · o order · F7 add · "
        "a session opens in this slot, F12 brings Projects back"
    )
    #: Whether this position draws that line and the flat filter row. The dashboard, which
    #: subclasses this pane, keeps its own arrangement.
    draws_pane_footer = True
    frames_body_on_console = True

    DEFAULT_CSS = """
    ProjectsPaneScreen #projects-footer {
        height: 1; padding: 0 1; color: $text-dim; text-wrap: nowrap; text-overflow: ellipsis;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        #: What the console's start-only repair could not put right, held so it can be
        #: restated after every redraw — see `_restate_blocked`.
        self._blocked: tuple[str, ...] = ()

    async def populate(self) -> None:
        if self.draws_pane_footer and not self.query("#projects-footer"):
            self.add_class("-projects-pane")
            await self.query_one("#body").mount(
                Static(self.FOOTER_LINE, id="projects-footer", markup=False),
                after=self.query_one("#choices"),
            )
        await super().populate()
        self._report_console_recovery()

    def render_projects(self, query: str = "", *, keep_focus: bool = False) -> None:
        super().render_projects(query, keep_focus=keep_focus)
        self._restate_blocked()

    def _report_console_recovery(self) -> None:
        """Tell the owner what the console's start-time repair did, and what it could not.

        The two halves get different destinations because they are different facts, and this
        surface already has a rule for each. `moved` is something that already happened and is
        finished — a confirmation, which `announce` puts in a toast. `blocked` is what needs a
        *person*; anything the owner must keep belongs in the status line, which is the rule
        the attach command is already handled by.

        Before this, neither reached them at all: `moved` was logged at INFO by a process that
        configures no logging, and `blocked` was printed to stderr in the instant before
        Textual took the alternate screen. (The *service* has configured logging since 0.44.2;
        this surface has not, and an INFO line here would still reach nobody.)
        """
        report = self.services.console_recovery
        if report is None:
            return
        for note in report.moved:
            self.tui.announce(f"The console was restored: {note}", severity="information")
        self._blocked = tuple(report.blocked)
        self._restate_blocked()

    def _restate_blocked(self) -> None:
        """Put the blocked notes back after a redraw, because the condition still holds.

        `render_projects` writes the ordinary status on every fill, so a note set once would
        be gone by the first refresh — and unlike a failed read, this is not a stale fact that
        a redraw supersedes. Nothing in this process is going to fix it.
        """
        if not self._blocked:
            return
        # An f-string rather than a concatenation, and the difference is not style: the
        # status-region sweep reads this call's first argument out of the AST to check that a
        # severity-coloured status carries words of its own, and a `BinOp` is a shape it
        # cannot read — so it reports it as colour with no words, correctly.
        notes = " · ".join(self._blocked)
        self.set_status(
            f"The console could not be fully restored: {notes}",
            severity="warning",
        )

    #: This pane is its own process's resting position, so escape here is inert and there is
    #: no other position in the process to return to.
    read_failure_route = "Ctrl+R re-reads this screen."

    async def choose(self, key: str) -> None:
        """A project row opens the project's sessions.

        The selection is deliberately not touched here: only New session commits to a fresh one,
        so backing out of that screen must leave nothing behind. Opening is not a stop, so the
        resting-cursor discipline (DEC-007) is untouched — no row here mutates anything.
        """
        project = next((item for item in self.tui.catalogue if item.opaque_id == key), None)
        if project is None:
            self.announce(
                "That project is no longer available. Refresh and try again.", severity="warning"
            )
            return
        await self.advance_to(ProjectSessionsScreen(project))


class LimitsPaneScreen(LimitsRegion, ChoiceScreen):
    """The console's right-middle pane: the account's rate-limit windows and nothing else.

    **This is the surface the owner's second ask actually named.** "Put them in the TUI too, on
    the right, between the sessions and notifications panes, in their own pane" describes the
    console — whose right column *is* sessions over limits over notifications — and it is
    what `remote-agents` runs with no arguments. The pane was first built on `DashboardScreen`,
    which only `remote-agents tui` mounts, so the one arrangement the words map onto was the one
    arrangement without it.

    A `ChoiceScreen` for the reason `FeedScreen` is one: that is what carries this surface's
    chrome — the status region, the never-empty stack guarantee, `check_action`, the breadcrumb
    — and its choice list is composed and hidden, because `ChoiceScreen`'s machinery queries
    `#filter`, `#choices` and `#output` by id and must find what it expects.

    It offers no flow and takes no mutating key of its own. Every limit here is a *read*:
    nothing on this pane mutates anything, which is why it is the one console pane that needs
    no confirmation, no busy interlock and no policy. Enter opens an agent's row to show what
    it holds (R12), which draws and changes nothing, so that holds too.

    **That still holds now the pane carries the host toggle's line, and it is why the key is
    not here.** The line is a reading like every other row, drawn by the shared region; the
    key that changes it is bound on `DashboardScreen` alone. Binding it here would give this
    pane its first mutating action and with it the confirmation, the busy interlock and the
    policy the paragraph above says it does not have — and the confirmation could not be
    shared with the dashboard's in any case, because the architecture sweep behind DEC-025
    requires the method that asks it to be defined on a screen rather than on this region's
    mixin. Under console hosting the toggle is therefore the phone's or the dashboard's, and
    an owner reading the console's pane learns the state without being offered the change.
    """

    #: This pane can be empty and says so in its own words (DEC-009) — a host whose providers
    #: publish nothing, or a Claude cache past its staleness fence, is the routine state rather
    #: than an exotic one.
    empty_state = NO_LIMITS

    position = "LIMITS_PANE"
    publishes_remote_control = True
    can_refresh = True
    crumb = "Agent limits"
    status = "What each agent has spent against its plan, for the whole account."
    read_failure_route = "Ctrl+R re-reads this screen."

    #: The dashboard refreshes limits on a sixty-second timer; this pane keeps the same cadence
    #: rather than a livelier one. The windows move on the hour, and every reader is a file the
    #: provider was going to write anyway (DEC-061) — a faster tick would buy nothing and cost a
    #: directory sweep per interval in a process that exists to be glanced at.
    _LIMITS_AUTO_REFRESH = 60.0

    frames_body_on_console = True
    framed_list = "#limits-pane"

    DEFAULT_CSS = """
    LimitsPaneScreen #filter { display: none; }
    LimitsPaneScreen #choices { display: none; }
    /* This pane's status never changes and is never written to: `_reload_limits` reports a
       failed read to the log, and the empty read to the list itself, so nothing here has ever
       put a word in it. Hidden outright rather than left to collapse when empty, which
       `ChoiceScreen #status` now also does. */
    LimitsPaneScreen #status { display: none; }
    /* A round `$secondary` border with `Limits` on it, like the other three
       panes (the console facelift). It was dropped once because a title cost two rows on a pane
       with no header either; with the Textual chrome gone from console panes (R9), the pane can
       afford its border back, and the README's cell budget counts it.

       `height: 1fr` is only what the pane shows before its first measurement: `_fit_to_content`
       overwrites it with the rows the content actually wraps to, plus the widget's own gutter,
       which is where the border's two rows are counted. */
    LimitsPaneScreen #limits-pane {
        height: 1fr; max-height: 100%; border: round $secondary;
        border-subtitle-color: $text-muted;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    /* And no hint row, which is also why this pane does not advertise the session-key layer even
       though it offers it. Task 3.3 named all three read-only panes; this one hides `#status`
       and its border already, on the argument that two rows to restate a heading is too much on
       a pane whose content is two lines -- and a third row for a keymap is the same argument
       again. The layer still works here; the feed pane next door names it, and Task 4.3's docs
       carry it. Stated rather than left as a `set_hint` call whose output nothing draws. */
    LimitsPaneScreen #hint { display: none; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._timer = None
        #: The most rows tmux can give this pane, as its last fit answered. `None`: not known.
        self._most_rows: int | None = None

    def _limits_room(self, pane: OptionList) -> int | None:
        """What tmux can give this pane, less its border and the rows beside the list.

        On an 80 by 24 console the stacked rows of four agents already took all but one row of
        the feed, and five did not fit even so. One line per agent leaves the feed the rest.
        """
        if self._most_rows is None:
            return None
        return self._most_rows - pane.gutter.height - self._rows_beside()

    def _rows_beside(self) -> int:
        """The rows of this pane beside its list: normally none, or the border of the body."""
        body = self.query_one("#body")
        others = sum(
            child.outer_size.height
            for child in body.children
            if child.display and child.id != "limits-pane"
        )
        # Plus the frame's own border when the body carries it (`framed`).
        return others + body.gutter.height

    async def _fit(self, wanted: int) -> None:
        fit = self.services.console_fit_pane
        assert fit is not None
        most = await fit(wanted)
        if most is not None and most != self._most_rows:
            self._most_rows = most
            self._draw_limits()

    def _fit_own_pane(self, height: int) -> None:
        """Ask tmux for exactly the rows this pane draws (the console facelift's cell budget).

        The list's measured height, plus any other row the body shows (normally none: the
        status, hint and filter are hidden here). Asked only when it differs from the pane's
        height now, so the resize this causes, which redraws and re-measures, asks nothing
        the second time round. A compact pane asks at every draw: a taller window may have given
        its rows to the panes beside this one, and only tmux knows.
        """
        if self.services.console_fit_pane is None or not self.showing:
            return
        wanted = height + self._rows_beside()
        if wanted != self.app.size.height or self._compact:
            # Not exclusive (DEC-008 forbids a worker cancelling one in flight): a repeated fit
            # asks for the same rows, and tmux answers it the same way.
            self.run_worker(self._fit(wanted), group="fit-pane", exit_on_error=False)

    def compose(self) -> ComposeResult:
        """The base body with the limits list in place of the list; same ids, no app chrome.

        **No `Header` and no `Footer`, which every other position composes.** Both are
        `ChoiceScreen`'s, inherited with the machinery this screen subclasses it for, and on a
        pane that never navigates they draw two fixed lines: the header renders `crumb`, a
        class constant here, over a title the pane beside it also shows -- and the list's own
        border already says "Agent limits". The footer advertised `ctrl+q` and `ctrl+r`; both still
        work, because they are the app's bindings and nothing here unbinds them, and the one
        that matters is the one the status line already names when a read fails.

        Two rows of a pane that holds four short lines, which is what they cost.
        """
        with Vertical(id="body"):
            yield Static(
                self.status, id="status", classes=status_classes(self.status), markup=False
            )
            yield Static("", id="hint", classes="-empty", markup=False)
            yield Input(placeholder="", id="filter")
            yield OptionList(id="choices", markup=False)
            # Seeded with its empty state at compose time for the reason `FeedScreen` gives:
            # `_reload_limits` returns early when the capability is absent or the read raises,
            # so an unseeded list would answer both with an empty box instead of the sentence
            # DEC-009 requires this pane to declare.
            pane = OptionList(
                *self._seed_options(),
                id="limits-pane",
                markup=False,
            )
            pane.border_title = LIMITS_TITLE
            yield pane
            with VerticalScroll(id="output-pane"):
                yield TextArea(
                    "", id="output", read_only=True, soft_wrap=True, highlight_cursor_line=False
                )

    def on_resize(self, event: events.Resize) -> None:
        self._draw_limits()

    async def choose(self, key: str) -> None:
        if key.startswith((_LIMITS_OPEN_PREFIX, _LIMITS_BLOCK_PREFIX)):
            await self.open_limits_row(key)
            return
        await super().choose(key)

    async def populate(self) -> None:
        self.hide_entry()
        if self._timer is None:
            # Once, beside the timer: the bar's words carry the theme's colours, so a theme
            # switch owes the bar a rewrite (DEC-105).
            self.app.theme_changed_signal.subscribe(
                self, lambda _theme: self._publish_remote_control()
            )
        await self._reload_limits()
        # The same one-liner `FeedScreen.populate` carries, and the second instance of the
        # defect its comment describes: `hide_entry` hides `#filter` and `#choices` -- composed
        # only because `ChoiceScreen`'s machinery queries them by id -- but **hiding a widget
        # does not move the focus off it**, so the keyboard sat on a `display: none` Input and
        # every printable key was typed into an invisible box.
        #
        # Invisible until sub-plan 02 moved the Settings key to the app, at which point three
        # of the four console panes opened Settings on `,` and this one silently ate it --
        # measured, which is how it was found. The feed pane's copy of this line was added for
        # the same reason wearing different clothes (Down did nothing until Tab was pressed),
        # and no property forbade the shape, so the second instance simply waited. One does
        # now: `test_no_screen_rests_the_keyboard_on_a_hidden_widget` sweeps `ALL_SCREENS`.
        self.query_one("#limits-pane", OptionList).focus()
        if self._timer is None:
            self._timer = self.set_interval(self._LIMITS_AUTO_REFRESH, self._auto_reload)
            self.set_interval(AGE_TICK_SECONDS, self._tick_ages)

    async def on_reveal(self) -> None:
        await self._reload_limits()

    async def refresh_contents(self) -> None:
        """Ctrl+R re-reads the providers' files, which is the whole of what this pane shows."""
        await self._reload_limits()

    def _tick_ages(self) -> None:
        if self.showing:
            self._tick_limit_ages()

    async def _auto_reload(self) -> None:
        """The interval's own call, guarded on still being the screen the owner is looking at.

        `_reload_limits` is guarded against a failed read; this is guarded against a *pointless*
        one. Without it a suspended pane keeps sweeping the providers' directories every minute
        in a process nobody is looking at — the cost DEC-065 records paying by hand once the
        timer moved off the screen that owned it.
        """
        if not self.showing:
            return
        await self._reload_limits()

    def on_screen_suspend(self) -> None:
        if self._timer is not None:
            self._timer.pause()

    def on_screen_resume(self) -> None:
        if self._timer is not None:
            self._timer.resume()

    async def on_unmount(self) -> None:
        await self._unpublish_remote_control()


class DashboardScreen(LimitsRegion, FeedRegion, ProjectsPaneScreen):
    """Three panes, one resting position; everything the projects picker was, plus sight."""

    draws_session_rows = True
    """This screen renders session rows, so the app's gauge cache is worth refreshing while it
    is the one showing. Read by `RemoteAgentsTui._refresh_context_windows_tick`; screens without
    it cost no provider read at all."""

    position = "DASHBOARD"
    draws_pane_footer = False
    frames_body_on_console = False

    BINDINGS = [
        # Hidden from the footer: the bar is shared with every inherited binding and the
        # key only means something while the sessions pane holds a highlighted row — the
        # sessions pane's border title advertises it instead, where it is true.
        Binding("d", "session_detail", "Session detail", show=False),
        # The way to the switches of this computer: it opens Settings on the first of their rows,
        # which says what each direction costs and acts on its press. Hidden for the reason `d`
        # is, and it names no agent, since which ones have a switch is theirs to declare.
        Binding(HOST_REMOTE_CONTROL_KEY, "host_remote_control", "Remote Control", show=False),
        # Pairing, hidden for the same reason and offered only where the policy says a code
        # could pair anything -- the key exists on the screen, the availability is checked
        # when it is pressed.
        Binding(HOST_PAIR_KEY, "host_pair", "Remote Control pairing", show=False),
        # Settings, reached from the resting position because its two rows are facts about this
        # machine rather than about a highlighted row. Hidden for the reason the three above
        # are: the footer is shared with every inherited binding, and six more entries would
        # clip bindings the owner did not add (`InspectScreen`'s own comment records causing
        # exactly that once).
    ]

    #: The dashboard is the projects position, so its crumb is that position's, and the
    #: redesign's header names the surface after it: `Projects › dashboard`.
    crumb = "Projects › dashboard"

    # Proportions 3fr / 2fr, and the right column's 2fr / 58% / 1fr. The limits cap was 40%
    # until 0.46.0 (DEC-100): every agent now draws every column, and at 80x24 a note takes a
    # line of its own, so the worst case for the two reporting agents is eight lines. Anything
    # past the cap sits under a scrollbar no key can reach, and the owner chose (2026-09-22) to
    # give the pane the room -- 58% is the least that fits -- at the feed's expense. The pane
    # is still fitted to its content, so the room is only taken when the lines need it. What the
    # redesign changed: all four panes framed alike, the projects list included (it used to be
    # the one unframed list), and an even one-cell gutter between them -- `margin: 0 1` on the
    # left column, `margin-top: 1` between the right-hand panes.
    DEFAULT_CSS = """
    DashboardScreen #dashboard-panes { height: 1fr; }
    DashboardScreen #dashboard-left { width: 3fr; margin: 0 1; }
    DashboardScreen #dashboard-right { width: 2fr; }
    DashboardScreen #choices {
        border: round $secondary; text-wrap: nowrap; text-overflow: ellipsis;
    }
    DashboardScreen #sessions-pane {
        height: 2fr; border: round $secondary; text-wrap: nowrap; text-overflow: ellipsis;
    }
    DashboardScreen #limits-pane {
        max-height: 58%; border: round $secondary; margin-top: 1;
        border-subtitle-color: $text-muted;
        text-wrap: nowrap; text-overflow: ellipsis;
    }
    DashboardScreen #feed-pane {
        height: 1fr; border: round $secondary; margin-top: 1;
        text-wrap: nowrap; text-overflow: ellipsis; scrollbar-gutter: stable;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self._sessions_timer: Timer | None = None
        #: The detach for this pane's store-change subscription, or None while it is not
        #: listening. Held because `Unsubscribe` is the only handle the port returns.
        self._store_watch: Unsubscribe | None = None
        self._reloading_sessions = False
        self._resumed_before = False
        #: The rows last drawn, so a resize re-measures the columns without a store read.
        self._session_records: tuple[SessionRecord, ...] = ()
        self._session_ages: tuple[str, ...] = ()

    def _describe_projects(self, count: int) -> None:
        """Nothing: the dashboard's status is the sessions' counts (`_draw_session_rows`), and
        its hint names every pane's keys at once. The project count and order moved to the
        projects pane's own title, where `render_projects` writes them for every position."""

    #: What the header's count half last said, so a redraw of the Remote Control half does not
    #: have to re-read the sessions. `None` before the first draw.
    _header_counts: Content | str | None = None

    #: The header exactly as this screen last drew it, and whether the status line still shows
    #: it. Remembered rather than read back from the line: at a narrow width the counts are cut
    #: with an ellipsis, so the drawn line never starts with the uncut counts (BL-149).
    _drawn_header: str | None = None
    _status_is_header: bool = False

    def set_status(
        self,
        text: str | Content,
        *,
        severity: SeverityLevel = "information",
        hint: str | None = None,
    ) -> None:
        """Every write to the line, and whether it left the header there.

        Any other sentence -- a refusal, a failure's next step -- takes the line from the
        header. `awaiting` puts back what was there by its text, so a line that reads exactly
        as the header was drawn is still the header.
        """
        plain = text if isinstance(text, str) else text.plain
        self._status_is_header = self._drawn_header is not None and plain == self._drawn_header
        super().set_status(text, severity=severity, hint=hint)

    def _show_header(self, counts: Content | str, *, hint: str | None = None) -> None:
        """Draw the counts and the Remote Control words, and remember that the line holds them."""
        self._header_counts = counts
        header = self._header_content(counts)
        self._drawn_header = header.plain
        self.set_status(header, hint=hint)

    def _limits_room(self, pane: OptionList) -> int | None:
        """R14: what the region's own CSS caps the pane at (`max-height`, a share of the right
        column), less the pane's border. Unknown before the first layout."""
        cap = pane.styles.max_height
        right = self.query("#dashboard-right")
        if cap is None or not right:
            return None
        room = right.first().content_size
        if room.height <= 0:
            return None
        return int(cap.resolve(room, room)) - pane.gutter.height

    def _header_content(self, counts: Content | str) -> Content:
        """R15: the running count, with this machine's Remote Control words beside it.

        The words are the ones the console bar hears (`remote_control_marks`), so the two cannot
        disagree (DEC-084/DEC-085): `Remote Control  claude on · codex off`, right-aligned in
        the status line. Where the counts and the whole phrase do not fit one line, the phrase
        loses its title; where they still do not, the counts are cut and the words are not.
        Under console hosting the header is the counts alone: the bar has the words.
        """
        base = Content(counts) if isinstance(counts, str) else counts
        if self.services.console_hosted:
            return base
        marks = self._remote_control_marks()
        if not marks:
            return base
        tones = {
            RemoteControlTone.ON: "$success",
            RemoteControlTone.BROKEN: "$error",
            RemoteControlTone.UNKNOWN: "$warning",
        }
        words = Content("")
        for index, mark in enumerate(marks):
            if index:
                words = words + Content(" · ")
            words = words + Content.assemble(
                (f"{mark.provider} ", "$text-muted"), (mark.word, tones.get(mark.tone))
            )
        found = self.query("#status")
        width = found.first().scrollable_content_region.width if found else 0
        gap = 2
        title = Content.assemble(("Remote Control  ", "$text-muted"))
        for tail in (title + words, words):
            if width <= 0:
                return base + Content(" " * gap) + tail
            if base.cell_length + gap + tail.cell_length <= width:
                pad = width - base.cell_length - tail.cell_length
                return base + Content(" " * pad) + tail
        room = max(width - words.cell_length - gap, 0)
        return base.truncate(room, ellipsis=True, pad=True) + Content(" " * gap) + words

    def _redraw_header(self) -> None:
        """Put the Remote Control words back beside the count, as read now.

        Only while the status line still shows the header this screen drew (`_status_is_header`):
        any other sentence on it -- a refusal, a failure's next step -- is not this method's to
        overwrite. Not decided by comparing the line with the counts: a cut header never starts
        with them.
        """
        if self._header_counts is None or not self._status_is_header:
            return
        if self.query("#status"):
            self._show_header(self._header_counts)

    def on_resize(self, event: events.Resize) -> None:
        """Every pane lays its columns out to a measured width; re-measure all four."""
        super().on_resize(event)
        if not self.showing:
            return
        self._draw_session_rows(self._session_records)
        self._draw_limits()  # and the header with it
        self.redraw_feed()

    def compose(self) -> ComposeResult:
        """The base body, re-arranged: same ids, so every inherited method still lands.

        `#status`, `#filter`, `#choices`, and `#output` keep their names and their bases'
        widget classes — the machinery in `ChoiceScreen` queries them by id and must find
        exactly what it expects. Only their arrangement is new.
        """
        if self.draws_textual_chrome:
            yield Header()
        with Vertical(id="body"):
            yield Static(
                self.status, id="status", classes=status_classes(self.status), markup=False
            )
            yield Static("", id="hint", classes="-empty", markup=False)
            with Horizontal(id="dashboard-panes"):
                with Vertical(id="dashboard-left"):
                    yield Input(placeholder=self.filter_placeholder or "", id="filter")
                    yield OptionList(id="choices", markup=False)
                with _RightColumn(id="dashboard-right"):
                    sessions = OptionList(id="sessions-pane", markup=False)
                    # The count and the counts sentence are written in by every draw.
                    sessions.border_title = sessions_title(())
                    yield sessions
                    # Between the sessions and the notifications, which is where the owner
                    # asked for it on 2026-08-29. Seeded with its empty state at compose time
                    # for the reason `#feed-pane` below is: `_reload_limits` returns early on
                    # an absent capability and on a raising read, so an unseeded pane would
                    # answer both with an empty box instead of the sentence DEC-009 requires.
                    #
                    # An agent's first line is an enabled row once it has a reading or an
                    # inventory: Enter opens it (R12), so a cursor resting here has an answer.
                    # Every other line stays disabled, and the seed's one row with them.
                    limits = OptionList(
                        *self._seed_options(),
                        id="limits-pane",
                        markup=False,
                    )
                    limits.border_title = LIMITS_TITLE
                    yield limits
                    # Seeded with its empty state at compose time, not left blank. `_reload_feed`
                    # returns early when the capability is absent or the read raises, and a
                    # `Static` used to carry this sentence as its initial content -- so an
                    # unseeded list would answer both of those with an empty box instead of the
                    # sentence DEC-009 requires this pane to declare.
                    yield self.feed_list()
            with VerticalScroll(id="output-pane"):
                yield TextArea(
                    "", id="output", read_only=True, soft_wrap=True, highlight_cursor_line=False
                )
        if self.draws_textual_chrome:
            yield Footer()

    async def choose(self, key: str) -> None:
        """A session row opens the session itself; anything else is a project row.

        A session row routes through the app's one open seam, so hosting decides what
        opening means — an exchange, or the exec handoff — and this screen never has to
        know. The project half is `ProjectsPaneScreen.choose`, unchanged and shared with the
        console's left pane rather than copied into it.
        """
        if key.startswith(_SESSION_KEY_PREFIX):
            await self.tui.open_session(key.removeprefix(_SESSION_KEY_PREFIX))
            return
        if key.startswith((_LIMITS_OPEN_PREFIX, _LIMITS_BLOCK_PREFIX)):
            await self.open_limits_row(key)
            return
        await super().choose(key)

    #: This position draws a sessions list of its own, in its top-right pane, so its cursor is
    #: the answer to "which session" for the one key that reads it: `d`, opening the detail.
    #:
    #: **It is emphatically not what makes the session-key layer legal here — that is
    #: `carries_row_keys`, and this screen does not set it.** The two flags are separate on
    #: purpose and must not be collapsed: gating the layer on *this* one handed F8 and F9 to
    #: this pane, two stops DEC-018 forbids confirming, on a cursor that is not the focused
    #: widget and at a position DEC-062's stated scope does not reach. That was a Critical at
    #: review. The argument in full is at the top of this module, beside
    #: the key-collision note; it is restated here because this is the line a maintainer edits.
    owns_session_cursor = True

    def highlighted_session(self) -> str | None:
        """The session under the sessions pane's cursor, or `None`.

        Extracted from `action_session_detail` so this position answers the question exactly
        once. `d` asks it for the detail, and `selected_session` asks it for any other resolver
        that reaches this screen; two readers of the same pane would be two chances to disagree
        about which row a key lands on.

        **No session key reaches it.** `_offers_session_key` refuses this screen before
        resolution — see
        `owns_session_cursor` above — so nothing that could stop a session is answered from
        here.

        Guarded rather than raising, for the reason `SessionsScreen`'s copy gives: this runs
        from `check_action`, which the footer calls for every binding in the chain, and an
        exception out of a footer redraw takes the app down. The prefix check is what keeps the
        disabled "No sessions running" placeholder from ever being answered as a session.
        """
        found = self.query("#sessions-pane")
        pane = found.first(OptionList) if found else None
        if pane is None:
            return None
        index = pane.highlighted
        if index is None or pane.option_count <= index:
            return None
        key = pane.get_option_at_index(index).id
        if key is None or not key.startswith(_SESSION_KEY_PREFIX):
            return None
        return key.removeprefix(_SESSION_KEY_PREFIX)

    async def action_session_detail(self) -> None:
        """`d` on the highlighted session row opens today's detail screen unchanged.

        Every stop, inspect, rename, and Remote Control affordance lives there, so the
        dashboard narrows nothing DEC-007's full control plane promised — opening is the
        fast path, the detail is one key away.
        """
        session_value = self.highlighted_session()
        if session_value is None:
            return
        await self.tui.show_detail(session_value)

    def action_host_remote_control(self) -> None:
        """Hand the key to this screen's own pump and return immediately.

        **Nothing is awaited here, and that is the whole of DEC-068.** A screen's binding is
        dispatched from `App._on_key`, so this body runs on the *App's* message-pump task. The
        key now only opens Settings, but it is still handed on rather than awaited here: a
        binding body that awaits screen work is the caller DEC-068 forbids, whatever that work
        is today. `on_host_remote_control_action` is where the work happens, on this screen's
        own pump.
        """
        self.post_message(HostRemoteControlAction())

    async def on_host_remote_control_action(self, message: HostRemoteControlAction) -> None:
        """The screen handler `HostRemoteControlAction` is delivered to."""
        del message
        await self.open_host_remote_control()

    def action_host_pair(self) -> None:
        """Hand the pairing key to this screen's own pump, for DEC-068's reason exactly."""
        self.post_message(HostPairAction())

    async def on_host_pair_action(self, message: HostPairAction) -> None:
        """The screen handler `HostPairAction` is delivered to."""
        del message
        await self.confirm_host_pair()

    async def confirm_host_pair(self) -> None:
        """Mint one pairing code and show it once.

        **No confirmation stands in front of this**, and that is a decision rather than an
        omission. A confirmation exists to stop an owner changing something by accident;
        minting a code changes nothing about the machine -- it is a read that happens to
        produce a secret. What the owner needs is not to be asked twice but to be *told*,
        which the modal does: what it is, when it dies, and that anyone holding it can drive
        this machine.

        **Availability is re-read, not taken from the drawn line.** The line is up to one
        reload old, and `pair_available` is false wherever there is no live relay link -- a
        code minted then would expire unused and read to an owner as a broken feature rather
        than as an action that was never offered.

        The code is never returned from here, never announced, and never stored. It exists on
        the modal for as long as the modal is on screen and nowhere else (DEC-013).
        """
        switches = self.services.backend.host_remote_controls
        profile_id = pairing_profile(switches)
        if self.tui.busy or profile_id is None:
            return
        async with self.holding_the_guard():
            # Its own reading, and to its end: a code is not minted on what was drawn before.
            await self._read_host_remote_controls({profile_id: switches[profile_id]}, None)
            if not self.showing:
                return
            self._draw_limits()
            status = self._host_statuses.get(profile_id)
            if not self.host_pair_offered(status):
                self.announce(
                    f"{host_remote_control_line(status, switches[profile_id].spec.title)}. "
                    "Pairing needs a live connection to pair to.",
                    severity="warning",
                )
                return
        await self.tui.pair_host_remote_control(profile_id, self)

    def host_pair_offered(self, status: HostRemoteControlStatus | None) -> bool:
        """Whether this screen will mint a code for `status`. Same reason as above."""
        switches = self.services.backend.host_remote_controls
        profile_id = pairing_profile(switches)
        return profile_id is not None and pair_available(status, switches[profile_id].spec)

    async def open_host_remote_control(self) -> None:
        """Open Settings with the cursor on the first switch of this computer; the press that acts
        is made there.

        **The key used to act from here, and it cannot any more** (DEC-169). The toggle
        restarts the Codex daemon, so running Codex sessions lose the conversation they are in,
        and DEC-169 puts that warning on the screen that offers the press, before it. This
        screen has no room for it -- R15 took Remote Control's lines off it, and its bar draws
        a mark, not words -- so a key acting here would act with nothing on screen saying what
        it costs. The Settings row draws each direction's caution under it and acts on one
        press (`SettingsScreen.press_host_remote_control`), so the key takes the owner there.

        A host with no toggle wired keeps a dead key rather than a door onto a row that could
        do nothing, and a busy surface opens nothing, as before.
        """
        first = first_profile(self.services.backend.host_remote_controls)
        if self.tui.busy or first is None:
            return
        await self.tui.show_settings(at_row=host_settings_row(first))

    async def populate(self) -> None:
        await super().populate()
        if self.services.open_in_console is not None:
            # The one root key that is an exchange rather than a delivery, documented where
            # the owner rests. It said "F12
            # returns to this dashboard", which was true of the tab model and is not true
            # now: F12 brings the console's **projects pane** back to the left slot, and
            # this combined dashboard is a different surface that a console never runs.
            # Under console hosting it is still worth naming, because the key is bound on
            # this server and will act whatever surface is looking at it.
            self.sub_title = "F12 shows the console's projects pane"
        records = await self._reload_sessions_pane()
        # The interval is installed *before* the gauge read, not after. Awaiting a provider read
        # first meant a stalled filesystem -- an NFS dev root, a sleeping disk -- left this line
        # unreached, so the ten-second repaint never started at all and the pane sat frozen at
        # its first snapshot for the life of the process, with no error anywhere.
        self._sessions_timer = self.set_interval(_SESSIONS_AUTO_REFRESH, self._auto_reload_sessions)
        # The ages the three regions draw keep time between those reads (AGE_TICK_SECONDS).
        self.set_interval(AGE_TICK_SECONDS, self._tick_ages)
        # And follow the store, which is what the interval above is now a fallback *to*. The
        # dashboard's pane has the same problem the dedicated list had and the same fix: a row
        # another process wrote was invisible until the next tick.
        self._watch_the_store()
        # The gauges land on the screen the owner opens on rather than a minute later -- from
        # the records that draw already read, not from a second read of the store.
        if records:
            await self.tui.refresh_context_windows(records)
            self._draw_session_rows(records)

    async def on_reveal(self) -> None:
        await super().on_reveal()
        await self._reload_sessions_pane()

    def on_screen_suspend(self) -> None:
        if self._sessions_timer is not None:
            self._sessions_timer.pause()
        # And stop listening, which is the other half of pausing rather than an extra step:
        # `SessionsScreen` detaches here for the reason its own comment gives, and a pane that
        # kept its subscription would keep scheduling reloads under every pushed screen. Inert
        # while `_auto_reload_sessions` is guarded by `showing` -- and being one guard away
        # from the bug the sibling avoids explicitly is not a place to leave it.
        self._stop_watching_the_store()

    def on_screen_resume(self) -> None:
        if self._sessions_timer is not None:
            self._sessions_timer.resume()
        self._watch_the_store()
        # The first resume is the screen's own activation at mount, where populate() has
        # just made (or is about to make) the first fill; scheduling another read there
        # doubled every startup — measured by the flaky-store test's read budget.
        if not self._resumed_before:
            self._resumed_before = True
            return
        # Resuming is also the moment the pane is most likely stale: the flow that just
        # popped may have launched or stopped a session, and the return path lands here
        # without passing the reveal hook. Waiting out the timer left the owner reading
        # "No sessions are running." for up to ten seconds beside a session that
        # already existed — measured live by the Stage 4 gate evaluator.
        self.call_later(self._reload_sessions_pane)

    def _watch_the_store(self) -> None:
        """Subscribe to store changes, if this host wired a watcher. Idempotent.

        The same shape as `SessionsScreen._watch_the_store`, and deliberately written here
        rather than shared: the two screens hold different reload methods and different
        guards, and a base-class hook would have to take the reload as a parameter, which is
        the whole of what it would be abstracting.

        The listener schedules and returns -- `StateEvents.subscribe` is synchronous by
        contract and the watcher calls its listeners on its own polling task, so awaiting here
        would stall that loop for a store read plus a readiness pass.
        """
        if self._store_watch is not None:
            return
        events = self.tui.services.backend.state_events
        if events is None:
            return
        self._store_watch = events.subscribe(self._on_store_changed)

    def _on_store_changed(self, change: StoreChanged) -> None:
        """Hand the reload to this screen's own pump and return immediately.

        Named and typed rather than a lambda so the parameter says what arrives: the port kept
        its `StateChange` vocabulary open until a consumer chose one, and a listener that took
        an anonymous argument would leave that choice invisible at exactly the place it is
        consumed. `change` is unread on purpose -- `StoreChanged` carries only a time, because
        the watcher reads file metadata and cannot say *what* moved, so every consumer re-reads.
        """
        del change
        self.app.call_next(self._auto_reload_sessions)

    def _stop_watching_the_store(self) -> None:
        if self._store_watch is None:
            return
        self._store_watch()
        self._store_watch = None

    def on_unmount(self) -> None:
        self._stop_watching_the_store()

    async def _auto_reload_sessions(self) -> None:
        if not self.showing or self.tui.busy or self._reloading_sessions:
            return
        await self._reload_sessions_pane()

    async def _reload_sessions_pane(self) -> tuple[SessionRecord, ...] | None:
        """Redraw the sessions pane from a fresh read, keeping the cursor on its row.

        Failure leaves the pane as it was: the rows already drawn are stale, not wrong, and
        the resting position must never break because a background read had a bad moment.

        Answers the records it drew, so a caller that needs them does not read the store a
        second time. `populate` does exactly that for the context gauges: reading twice at
        mount was both wasteful and visible -- it consumed one call of the flaky-store
        double's budget and moved a failure the suite pins onto a different read.
        """
        if self._reloading_sessions:
            return None
        self._reloading_sessions = True
        try:
            records = await self.tui.load_sessions()
        except Exception:
            _LOG.exception("the dashboard sessions pane could not be reloaded")
            # The right column is refreshed anyway. This early return used to skip
            # `_reload_limits`, which is the dashboard's only refresh path for the host
            # Remote Control reading -- so while the session store was failing, the host line
            # froze at its last value with nothing on screen saying so, and a toggle made
            # from the phone could leave the terminal reading "on" indefinitely. The two
            # reads answer different questions of different sources; one failing is not a
            # reason to stop asking the other.
            await self._reload_limits()
            return None
        finally:
            self._reloading_sessions = False
        # The feed and the limits pane ride the same cadence: one schedule, three panes, so
        # the right column cannot drift out of step with itself.
        await self._reload_limits()
        # The feed rides the same cadence: one schedule, two panes. Its failure mode is
        # the placeholder, never a broken resting position. Known blind spot, inherited
        # from the pane's own suspend behavior: while a flow screen is pushed above the
        # dashboard the timer is paused, so no flash fires until the flow pops — the same
        # trade the sessions pane's staleness note records.
        await self._reload_feed()
        self._draw_session_rows(records)
        # The status is the counts and the hint is the keymap, both written here because the
        # sessions are what the counts describe and this is the one place they are read.
        self._show_header(
            session_counts_content(records) if records else _NO_SESSIONS, hint=DASHBOARD_HINT
        )
        return records

    async def refresh_contents(self) -> None:
        """F5 re-reads every region this screen shows: the catalogue, then the sessions, which
        carry the limits and the feed along on their one cadence (`_reload_sessions_pane`).

        Inherited from the projects list until the Stage 3 demo, so a key the README says
        "re-reads whatever the screen shows" re-read one region of four, and a new limits
        reading waited for the next minute.
        """
        await super().refresh_contents()
        await self._reload_sessions_pane()

    def _tick_ages(self) -> None:
        """Re-render each region's ages from what it last read; each redraws only on a change."""
        if not self.showing:
            return
        if session_ages(self._session_records) != self._session_ages:
            self._draw_session_rows(self._session_records)
        self._tick_limit_ages()
        self.redraw_feed()

    def _draw_session_rows(self, records: tuple[SessionRecord, ...]) -> None:
        """Draw the rows alone, without re-reading the other two panes.

        Split out so the context-gauge refresh can put new figures on screen without dragging
        the limits and notifications reads along with it. Folding them together doubled both on
        every gauge tick, and doubled them at mount -- caught by the limits pane's own
        one-read-at-mount check.

        The status line is not drawn here: the ages redraw these rows every second, and a
        sentence on that line -- "Stopping…", a refusal -- is not theirs to replace.
        """
        self._session_records = records
        self._session_ages = session_ages(records)
        pane = self.query_one("#sessions-pane", OptionList)
        held_id = held_option_id(pane)
        # Measured before the clear, and it is the difference between "the row the owner was
        # on has gone" and "this pane has not drawn yet" -- `held_id` is `None` for both.
        #
        # **Enabled rows only, and the placeholder is why.** An empty listing draws a disabled
        # "No sessions running" row, so `option_count > 0` called an empty pane populated: the
        # owner's *first* session then arrived with no cursor, because no key of the old fill
        # was in the new one. That is a row nobody ever chose leaving, which is not what this
        # flag is asking about. Caught in review; the first version of this line shipped the
        # regression and a test pinning it as though it were intended.
        was_populated = any(not option.disabled for option in pane.options)
        pane.clear_options()
        pane.border_title = sessions_title(records)
        if not records:
            pane.add_option(Option(_NO_SESSIONS, id="empty", disabled=True))
            return
        parts = [self.tui.row_parts(record) for record in records]
        contents = session_contents(parts, row_width(pane) or None)
        for record, content in zip(records, contents, strict=True):
            pane.add_option(
                Option(
                    # The gauge rides inside `session_row_parts`, drawn only for a running
                    # session; the id stays the record's, so DEC-007's
                    # cursor restoration is unaffected by what the row now says.
                    content,
                    id=f"{_SESSION_KEY_PREFIX}{record.session_id}",
                )
            )
        # On the row it held if that row survived the rebuild, and on **nothing** if it did
        # not. Row 0 of a list that just lost a row is a different session, silently, on a
        # timer nobody pressed — DEC-052's central hazard, closed for `SessionsScreen` by
        # DEC-062 and extended here.
        #
        # **Extended, not covered — and an earlier version of this comment got that wrong.** It
        # cited DEC-062's rejected alternative 3 as "both positions, never one". That
        # alternative is about `SessionsScreen` and `SessionsPaneScreen`, which it justifies
        # with "both carry the same keys from the same list": scoping the mitigation to one
        # would leave the other holding live stop keys. This pane is a *third* position and it
        # binds neither `s` nor `c`, so that argument does not reach it and cannot be quoted as
        # though it did.
        #
        # The reason that does reach it is its own: the selection every console pane acts on is
        # published from one code path, and a position that quietly answers "row 0" would
        # publish a session the owner is not looking at. Extending DEC-062's property to a
        # position it did not name is a new decision, recorded rather than assumed.
        #
        # An earlier version of this comment said "the cursor always rests somewhere (DEC-007's
        # discipline)". DEC-007's rule is that a *resting* cursor is never on something that
        # mutates, which no cursor at all satisfies strictly — every row key returns early on a
        # `None` highlight, and one arrow press brings it back.
        restore_highlight_by_id(
            pane,
            held_id,
            [f"{_SESSION_KEY_PREFIX}{record.session_id}" for record in records],
            when_gone="none",
            was_populated=was_populated,
        )


def _fit_to_content(
    pane: OptionList,
    lines: Iterable[Content],
    *,
    on_measured: Callable[[int], None] | None = None,
) -> None:
    """Give the pane exactly the rows its wrapped text needs, and no more.

    `height: auto` does not track an `OptionList`'s content here -- measured at several sizes,
    the pane held the same height with nothing drawn and with eight rows, so `max-height` alone
    decided it and the box sat mostly blank while taking rows from the two panes either side.
    Four readers is the production ceiling, so the blank-heavy render was the normal case, not
    an edge.

    Counting **wrapped** rows rather than lines is the part that has to be right. Sizing to
    `len(lines)` looked correct on a wide terminal and cut the continuation of every wrapped
    line on a narrow one -- which took the borrowed-cache stamp off the screen at 70 columns,
    the one thing DEC-061 requires presentation to say out loud. The width is read off the pane
    the way `_continuation_rows` reads the feed's, and is 0 until the first layout, where
    leaving the height alone lets `max-height` cover a frame nobody has seen yet.
    """
    rows = tuple(lines)

    def measure() -> None:
        width = row_width(pane)
        if width <= 0:
            return
        # A lost row here would be unreachable rather than untidy: the lines under an open row
        # are disabled, so no key scrolls to them -- which is why the rows are broken to the
        # width *before* they are counted, and never wrapped by the widget.
        # One row per line: `limit_rows_lines` has already cut and wrapped every line to the
        # pane, and the pane draws them `nowrap`, so what it returns *is* the rows.
        rows_high = len(rows)
        # The widget's own gutter, not a literal 2. It *was* a literal, and it meant "the
        # border this list draws" -- true of both panes sharing this render until the console's
        # dropped its border, where a hardcoded 2 would have left two blank rows inside a pane
        # sized to have none. `gutter` is padding plus border plus scrollbars, which is exactly
        # the height the wrapped rows do not get to use, asked of the widget that knows.
        pane.styles.height = rows_high + pane.gutter.height
        if on_measured is not None:
            on_measured(rows_high + pane.gutter.height)

    # Deferred, because the first draw happens inside `populate()` -- before the pane has been
    # laid out, so its width is still 0 and a measurement taken there silently does nothing.
    # That is not a rare frame: it is the view the owner opens on, and it left the pane at its
    # `max-height` until the ten-second tick came round and re-measured it.
    pane.call_after_refresh(measure)
