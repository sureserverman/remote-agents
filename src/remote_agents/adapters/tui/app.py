"""Local terminal surface mirroring the bot wizard, then attaching to what it started."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import enum
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from time import monotonic
from typing import Literal, TypeVar

from textual import events, work
from textual.app import App, ScreenStackError
from textual.binding import Binding
from textual.content import Content
from textual.css.query import NoMatches
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.widgets import HelpPanel, Input, Static
from textual.worker import WorkerCancelled, WorkerFailed

from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.keys import (
    CONSOLE_FOOTER_LABELS,
    SESSION_STOP_ACTIONS,
    function_key_bindings,
    name_refresh_key,
)
from remote_agents.adapters.tui.model import (
    _BACK,
    AttachRequest,
    LaunchFailure,
    LaunchSelection,
    label_or_error,
    selectable_area,
    session_row,
)
from remote_agents.adapters.tui.preferences import (
    ALPHABETICAL,
    RECENCY,
    read_project_order,
    read_theme,
    write_project_order,
    write_theme,
)
from remote_agents.adapters.tui.rows import LIMITS_LEGEND
from remote_agents.adapters.tui.screens import (
    ALL_SCREENS,
    AreasScreen,
    DashboardScreen,
    OpeningAction,
    SessionDetailScreen,
    SessionsScreen,
)
from remote_agents.adapters.tui.screens.base import ChoiceScreen
from remote_agents.adapters.tui.screens.confirm import (
    ConfirmScreen,
    HostPairingCodeModal,
    HostPhonesModal,
    HostRemoteControlDirectionModal,
    OpenCodePairingActionModal,
    OpenCodePairingLinkModal,
)
from remote_agents.adapters.tui.screens.dashboard import SETTINGS_KEY
from remote_agents.adapters.tui.screens.launch import ProjectsScreen
from remote_agents.adapters.tui.screens.palette import NavigationCommands, NavigationPalette
from remote_agents.adapters.tui.screens.sessions import SessionListingScreen, perform_row_action
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.adapters.tui.theme import (
    RELAY_THEMES,
    THEMES,
    VARIABLE_DEFAULTS,
    status_bar_palette,
)
from remote_agents.application.backend import CLOSE_TIMEOUT_SECONDS
from remote_agents.application.commands import (
    LaunchCommand,
    RemoteControlCommand,
    ResumeCommand,
)
from remote_agents.application.host_remote_control import (
    HostRemoteControlCommand,
    PairCommand,
    PairingAction,
    PairingProposal,
    PhoneAnswerCommand,
    no_phones,
    phone_answer_word,
)
from remote_agents.application.permission_apply import permissions_notice
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import (
    CatalogProject,
    last_used_by_project,
    order_alphabetically,
    rank_by_recent_use,
    registry_problem,
)
from remote_agents.application.resume_flow import RESUME_PANE_UNAVAILABLE_MESSAGE
from remote_agents.application.services import FreshCleanupRequired
from remote_agents.application.session_actions import (
    ACTION_LABELS as _ACTION_LABELS,
)
from remote_agents.application.session_actions import (
    FORCE,
    explain_state,
    remote_control_available,
    remote_control_refusal,
    remote_control_result,
)
from remote_agents.application.session_folders import (
    FOLDER_UNAVAILABLE_SENTENCE,
    SERVER_HOLD_SENTENCES,
    WORKTREE_REMOVED_SENTENCE,
)
from remote_agents.application.session_views import (
    CATALOGUE_GAP_RETRY_SECONDS,
    RolloverMark,
    SessionGit,
    SessionRowParts,
    agent_said,
    listed_sessions,
    only_listed,
    paused_lines,
    project_name,
    rollover_marks,
    session_row_parts,
    unnamed_projects,
    waiting_sessions,
    with_project_names,
)
from remote_agents.application.stops import ROLLOVER_CANCELLED, dispatch_stop, resolve_stop
from remote_agents.application.thread_binding import unbound_notice
from remote_agents.domain.conversations import ResolvedConversation
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.ports.agent_usage import ContextWindow
from remote_agents.ports.console import StatusBarPalette
from remote_agents.ports.host_pairing import PairingLink, PairingReading
from remote_agents.ports.host_remote_control import CodexRemoteControlBusy, HostRemoteControlSpec
from remote_agents.ports.session_store import FreshOrigin
from remote_agents.ports.state_events import StoreChanged, Unsubscribe
from remote_agents.ports.terminal import RemoteControlRefused

_LOG = logging.getLogger(__name__)

#: How often the console asks whether a session gave up its thread binding.
_UNBOUND_WATCH_SECONDS = 10.0

CONTEXT_AUTO_REFRESH = 60.0
"""How often the per-row context gauges are re-read from the providers, in seconds.

Six times slower than the sessions repaint, and the gap is the whole performance argument: a
session's *state* can change at any moment and the rows show it, while its *context* moves only
when the agent takes a turn. The read is also far more expensive -- a directory sweep and a tail
read per session -- so collapsing the two would put a filesystem walk per row behind the 10s
timer.

**On the app, not on a screen.** It lived on `DashboardScreen` for one commit, which meant the
cache was filled only in a process that mounts that screen -- and `remote-agents pane sessions`
mounts `SessionsPaneScreen` in a process of its own, where the gauge therefore never appeared at
all. A cache filled by one screen is a cache empty everywhere that screen is not.
"""
_T = TypeVar("_T")

# Re-exported so importers that predate the `model` split keep working, and because these
# are part of this module's published surface: tests and the composition root both take
# `AttachRequest` from here.
__all__ = [
    "ALL_SCREENS",
    "AttachRequest",
    "LaunchFailure",
    "LaunchSelection",
    "ProfileAvailability",
    "RemoteAgentsTui",
    "TuiContext",
    "label_or_error",
    "run_local_terminal",
    "selectable_area",
    "session_row",
]


#: How long a failure toast stays up, against Textual's `NOTIFICATION_TIMEOUT` of 5. Long
#: enough to read the remedy at an unhurried pace rather than a skim, which is what the
#: default gave it — a gate evaluator measured the message at 55 words.
_FAILURE_TIMEOUT = 20.0

#: What a session key says when the console has nothing selected — one string, because the
#: sessions cursor resting on nothing is one condition however the position reached it
#: (DEC-052, DEC-062: a vanished row rests on nothing rather than falling back to row 0).
_NOTHING_SELECTED = "No session is selected."
#: A row of a session with nothing to hand the terminal to. Its detail offers what is left.
NO_PANE_TO_OPEN = "This session has no pane on this host, so there is nothing to open."


#: Every key that means quit. The warning `action_quit` arms is disarmed by *any other* key,
#: so this set is what keeps a second F10 or `q` from disarming the warning it is answering;
#: it was `ctrl+q` alone when that was the only quit key, and F10 then disarmed itself.
QUIT_KEYS = frozenset({"ctrl+q", "f10", "q"})

#: The bare printable keys the app binds beside the F-keys. Each is a character wherever an
#: `Input` holds the keyboard, which `check_action` answers in one place for all of them.
_BARE_KEY_ACTIONS = frozenset({"bare_help", "back_or_quit", "bare_palette"})


class PositionKind(enum.Enum):
    """Which session a position's session-shaped F-key acts on, decided once for both resolvers.

    `_offers_session_key` and `_resolve_session` used to read the three position flags
    themselves, in different orders. They now branch on this. The order here is not free:
    `SessionsScreen` and `SessionsPaneScreen` set both `carries_row_keys` and
    `owns_session_cursor`, so the row keys are tested first or the sessions pane would be
    refused its F-keys. That pair is the only overlap any screen may declare
    (`test_no_screen_declares_two_of_the_three_position_flags`), so any order that keeps
    `ROWS` ahead of `CURSOR` gives the same answers.
    """

    #: Carries the bare row keys, so it owns a cursor for them (`SessionsScreen`): offered, and
    #: resolved from the highlighted row.
    ROWS = "rows"
    #: Owns a sessions cursor but carries no row keys (`DashboardScreen`): refused, because the
    #: F-key must not make a stop the bare letter cannot make there; resolved from its cursor.
    CURSOR = "cursor"
    #: About one session (a detail): offered when it can name that session, resolved to it.
    SUBJECT = "subject"
    #: None of the three: offered under console hosting, resolved from the published selection.
    PUBLISHED = "published"


def _position_kind(screen: object) -> PositionKind:
    """Classify a position by its flags, reading each of the three at most once.

    `getattr` on every flag, because not every screen is a `ChoiceScreen` (the modals in
    `confirm.py` are `ModalScreen`s outside that hierarchy). A screen without the flags is
    `PUBLISHED`, never an `AttributeError` out of a key handler, which this file records as the
    class that has already killed the app once. Takes a class as readily as an instance: the
    flags are class attributes, which is how the architecture test drives it over every screen.
    """
    if getattr(screen, "carries_row_keys", False):
        return PositionKind.ROWS
    if getattr(screen, "owns_session_cursor", False):
        return PositionKind.CURSOR
    if getattr(screen, "about_one_session", False):
        return PositionKind.SUBJECT
    return PositionKind.PUBLISHED


class RemoteAgentsTui(App[AttachRequest | None]):
    """Choose a project and an agent, launch it, and hand back an attach command.

    **This app declares priority bindings, and DEC-025's correction asked to be told when it
    first did.** That correction records that the decision's position "holds today only
    because this app declares no priority bindings of its own" — priority bindings are checked
    from the App down before the focused widget (`App._check_bindings`), so an app-level
    binding that *awaited* something would suspend the App's own message pump with nothing
    beneath it to hold the events back.

    The F-key row (see `BINDINGS`) is that set. It does not disturb the position, because
    **no F-key awaits a modal on this pump**: `action_session_key` resolves a session and hands
    the work to `perform_row_action`, whose stop branch *posts* `RowStopAction` to the screen
    the owner is looking at and returns. The question is then asked by
    `ChoiceScreen.on_row_stop_action`, on that screen's own pump, which is exactly the shape
    DEC-025 requires and DEC-068 restates. `action_session_key` does await two tmux reads — the
    read-side gate and the selection — and neither can push a screen or open a dialog.

    **The correction's hazard is two-sided, and so is the answer.** The other side is a
    priority binding firing *while a modal is open* and popping it out from under the suspended
    handler that asked — the same protection, read in the other direction. That is closed by
    `_offers_session_key`, which refuses the whole layer behind any `ModalScreen`, and it is why
    that refusal is a rule about the modal rather than about which session the screen underneath
    knows.

    Pinned rather than asserted, on both sides: `tests/architecture/
    test_confirmations_are_asked_from_screen_handlers.py` fails if any function on the layer's
    synchronous path ever reaches `ask_to_confirm`, and
    `test_no_session_key_fires_behind_a_modal` drives a real keypress at an open confirmation.
    """

    # Scoped to `ChoiceScreen`, not to every `OptionList` in the app. A bare type selector
    # here also reached the confirmation modal's list, and app CSS outranks a screen's own
    # `DEFAULT_CSS` whatever the selector's specificity — so `1fr` won over the modal's
    # `height: auto` and stretched a two-row dialog down the whole terminal. The rule was
    # always about the body every position renders; this says so.
    CSS = """
    Screen { layout: vertical; background: $background; }
    #body { height: 1fr; }
    ChoiceScreen #status {
        height: auto; max-height: 2; padding: 0 1; text-overflow: ellipsis; color: $foreground;
    }
    /* Read whole before a press: what an agent's choices do, what Reconnect loses, and an
       agent's own question. Each takes more rows than the two above. A share of the screen, so
       the rows to press always keep theirs. */
    PermissionsScreen #status, SessionDetailScreen #status, AccountKeyScreen #status {
        max-height: 50%;
    }
    SessionFormScreen #status { max-height: 25%; }
    /* An empty status takes no rows (the console facelift): the region gives its rows back to
       the list rather than drawing a blank band. `set_status` and every compose site keep the
       class true. */
    ChoiceScreen #status.-empty { display: none; }
    /* The hint row under the status: what the keys do here, muted, and absent when a screen
       has nothing to hint. Facts on the line above, hints on this one -- the redesign's split
       of the region that used to carry both in one voice. Its own widget rather than a second
       line of `#status`, because that region's one-line contract (see `set_status`) is what
       keeps the rows beneath it still, and the attach command it sometimes has to hold wraps
       across both of its rows at 80 columns. */
    ChoiceScreen #hint { height: 1; padding: 0 1; color: $text-muted; text-overflow: ellipsis; }
    ChoiceScreen #hint.-empty { display: none; }
    /* Severity from the design system, so it resolves per theme rather than assuming a dark
       one — and always as the *second* signal: every caller that sets a severity has already
       said what went wrong in words, because a reader under NO_COLOR gets the words only. */
    ChoiceScreen #status.-error { color: $error; }
    ChoiceScreen #status.-warning { color: $warning; }
    ChoiceScreen OptionList { height: 1fr; }
    /* The empty-state row reads as an absence rather than as a choice. `$text-muted` from
       the design system, not a grey literal — and it is the *second* signal here too: the
       row is a disabled `Option`, so it is unselectable whatever the palette does. */
    ChoiceScreen OptionList > .option-list--option-disabled { color: $text-muted; }
    /* A disabled row of Settings is a section's heading, which is to be read. Its rows are one
       line each; what a line has no room for is in the strip under the list. */
    SettingsScreen #choices { text-wrap: nowrap; text-overflow: ellipsis; }
    SettingsScreen #choices > .option-list--option-disabled {
        color: $foreground; text-style: bold;
    }
    SettingsScreen #strip { border-top: solid $secondary; padding: 0 1; }
    /* The highlighted row sits on `$selection`, a variable this surface's two themes define
       and `get_theme_variable_defaults` backstops for every other theme. The cursor is the
       band; the row's own colours stay, which is what lets a preserved row read muted under
       the cursor too. */
    ChoiceScreen OptionList > .option-list--option-highlighted { background: $selection; }
    SessionsPaneScreen #choices > .option-list--option-highlighted,
    SessionsPaneScreen #choices:focus > .option-list--option-highlighted {
        text-style: none; background: $selection;
    }
    /* The limits list too (redesign R12): an opened row is its own colours on `$selection`,
       not the cursor's bold and contrast text. */
    ChoiceScreen #limits-pane > .option-list--option-highlighted,
    ChoiceScreen #limits-pane:focus > .option-list--option-highlighted {
        text-style: none; color: $foreground; background: $selection;
    }
    /* The filter as a flat bar: no box, a rule beneath, the surface's own ground. Two rows
       high because the rule is the second of them. */
    ChoiceScreen #filter {
        height: 2; padding: 0 1; background: $surface;
        border: none; border-bottom: solid $secondary;
    }
    ChoiceScreen #filter:focus { border-bottom: solid $primary; }
    /* The console's projects pane draws its filter as the design's first row: one line, no
       rule (the facelift). Here rather than on the screen, because app CSS outranks a
       screen's DEFAULT_CSS whatever the selector. */
    /* A console pane's frame is its whole body (the facelift): one round border with the
       title, and nothing inside draws a second box. */
    ChoiceScreen.-framed #body {
        border: round $secondary; border-title-color: $text; border-title-style: none;
        border-subtitle-color: $text-muted;
    }
    ChoiceScreen.-framed #choices, ChoiceScreen.-framed #limits-pane,
    ChoiceScreen.-framed #feed-pane { border: none; }
    /* One pane background inside the frame, `$surface`, as the mock draws it: the rows are
       otherwise transparent over the window's `$background`, and a focused list is tinted. */
    /* By widget type, never `*`: a universal selector also matches Textual's component-class
       nodes, and with `#body` in it outranks `.option-list--option-highlighted` -- it drew
       the cursor row flat (found by the follow-up's highlight test). */
    ChoiceScreen.-framed #body, ChoiceScreen.-framed #body Static,
    ChoiceScreen.-framed #body Input, ChoiceScreen.-framed #body OptionList,
    ChoiceScreen.-framed #body Horizontal, ChoiceScreen.-framed #body VerticalScroll,
    ChoiceScreen.-framed #body TextArea { background: $surface; }
    ChoiceScreen.-framed #body OptionList, ChoiceScreen.-framed #body OptionList:focus {
        background-tint: $foreground 0%;
        padding: 0;
    }
    /* The list's padding moves onto each option, so the cursor row's highlight spans the pane
       with its text one cell in (the handoff's `margin 0 -1`); rows are laid out to
       `row_width`, which subtracts it. */
    ChoiceScreen.-framed #body OptionList > .option-list--option { padding: 0 1; }
    ChoiceScreen.-projects-pane #filter, ChoiceScreen.-projects-pane #filter:focus {
        height: 1; border: none;
    }
    /* Pane borders and their titles: every list this surface frames is framed the same way,
       the title in `$text`, plain, and what follows it muted (markup in the title itself). The
       console facelift's rule; the titles were `$primary` bold before it. */
    ChoiceScreen OptionList { border-title-color: $text; border-title-style: none; }

    /* Which of the two bodies a screen shows is a *state*, declared once here, rather than
       four imperative `display =` assignments spread across `on_mount`, `show_output` and
       `hide_output`. Every screen starts on the list; a screen that has output adds the
       class and the pair swaps. */
    ChoiceScreen #output-pane { display: none; background: $surface; }
    ChoiceScreen.-showing-output #output-pane { display: block; }
    ChoiceScreen.-showing-output #choices { display: none; }
    ChoiceScreen #output { height: 1fr; padding: 0 1; border: none; background: $surface; }
    """
    # `border: none` on `#output` because it is a `TextArea` now, and `TextArea.DEFAULT_CSS`
    # draws `border: tall $border-blurred` — a box the `Static` it replaced never drew, which
    # would eat a row top and bottom of the pane and redraw itself on focus. `height: 1fr`
    # keeps it filling `#output-pane` exactly, so the container never scrolls on top of the
    # `TextArea`'s own scrolling.
    # `#status` is **at most two rows high and wraps**; since the console facelift it is as tall
    # as its text and hidden when empty, where it used to be two rows fixed so the rows beneath
    # never moved. The cap is what the paragraph below argues for, and it still holds.
    #
    # The difference between two rows and one is
    # a defect a gate evaluator caught by driving the real thing at 80 columns. The contract is
    # unchanged — one *logical* line, enforced by `__init_subclass__`, the AST sweep over the
    # call sites, and `set_status`'s own runtime guard — and `height` is still fixed, so the
    # rows beneath it never move, which is the whole point of the region split. What one row
    # additionally imposed was a **display** limit nobody measured against the longest thing
    # this region carries: `Attach with: tmux -L remote-agents attach-session -t ra-<uuid>:` is
    # 93 characters, so at 80 columns it was ellipsised mid-UUID. That string is the one payload
    # here the owner has to *copy*, and a terminal can only copy what is drawn — so a cut one is
    # not a shortened command, it is no command, on the path where a session did not come up and
    # it is the only handle left on a pane that may still be live. Two rows hold it at 60.
    #
    # **It is no longer the longest, and the margin is narrower than the paragraph above
    # implies.** The longest was the old conversation list's, at 109 characters, measured.
    # Two rows hold 116 at 60 columns, so it still fits
    # with about seven characters of slack and clips at roughly 50. The design point stands; what
    # changed is that the worked example is no longer the worst case, and a future line longer
    # than this one has less room than the 93-character figure suggests.
    #: Shown in the header, with each screen's breadcrumb as the sub-title beside it. Set
    #: rather than left to default: `App.title` falls back to the class name, so the header
    #: read "RemoteAgentsTui" — the one string on screen that named an implementation detail.
    #: Lower-case and hyphenated since the redesign: it is the command's own name.
    TITLE = "remote-agents"
    #: The system commands stay — Textual's own (theme, quit, keys, maximize, screenshot) and
    #: none of them touches a session. `NavigationCommands` adds this app's three flow jumps
    #: and nothing else; DEC-007 is why, and `screens/palette.py` carries the argument.
    COMMANDS = App.COMMANDS | {NavigationCommands}
    # Every one of these is answered per screen by `ChoiceScreen.check_action`, which hides
    # the ones that would do nothing here. The tooltips say what the key does *to the thing
    # the owner is looking at*, because the labels alone were ambiguous in the one way that
    # mattered: "Refresh" gave no hint that it used to abandon the position it was pressed on.
    # Lower-case descriptions: the footer reads `esc back · ^r refresh …` as one quiet line.
    BINDINGS = [
        Binding("alt+left", "cycle_session(-1)", "previous session", show=False, priority=True),
        Binding("alt+right", "cycle_session(1)", "next session", show=False, priority=True),
        Binding("escape", "back", "back", tooltip="Return to the position you came from"),
        # `show=False` on both, and it is the F-key row that made them redundant rather than
        # wrong: F5 and F10 name the same two acts, the footer is one clipping line, and an
        # act drawn twice there costs a whole entry. Both keys still work, and F1's help panel
        # lists them -- it renders `active_bindings` without filtering on `show`.
        Binding(
            "ctrl+r",
            "refresh",
            "refresh",
            show=False,
            tooltip="Re-read what this screen shows, without leaving it",
        ),
        Binding("ctrl+q", "quit", "quit", show=False, tooltip="Leave the terminal surface"),
        # **`ctrl+n`, `ctrl+s` and `ctrl+o` are gone**, and only one of the three is replaced by
        # a key. Add project is F7. Sessions and Resume have no F-key at all: the owner's key
        # map spends the row on what acts on a *session*. Both are command palette entries (`:`
        # or `ctrl+p`), where every navigation entry already lives. `ctrl+r`, `ctrl+q` and
        # `ctrl+p` stay -- each is the key its act is called by everywhere else, and none of
        # them was a flow jump.
        # Declared here rather than on `DashboardScreen`, which is where it lived until this
        # sub-plan. On a console the dashboard is one pane of four, so binding it there gave
        # three of the four panes no route to this screen at all (BL-057). An app binding is
        # asked of every position, and `check_action` is what decides where it applies.
        #
        # **A bare printable key, and deliberately not `priority=True`.** The F-key row below
        # takes priority precisely so a key can act from inside the projects filter; this key
        # wants the opposite and gets it by default, since Textual gives a focused `Input`
        # every printable key before a non-priority binding sees it. So `,` opens Settings on
        # the rows and types a comma in the filter, which is the rule `o` on this position
        # already lives by.
        Binding(
            SETTINGS_KEY, "settings", "settings", show=False, tooltip="This machine's settings"
        ),
        # The F-key row: one table in `keys.py`, bound here so every position is asked about
        # it and `check_action` decides where each key applies. Priority for the reason the
        # retired Alt layer was -- the key has to act from inside an `Input` -- and shown where
        # the table says. The stop keys route
        # through `action_session_key`, which awaits no modal on this pump: its stops post to
        # the screen rather than awaiting one here (DEC-025, DEC-068).
        *function_key_bindings(),
        # `?` beside F1, as htop and less have it. **Not `priority=True`**, for the reason `,`
        # is not: it is printable, so a focused `Input` must take it as text -- and Textual
        # hands a focused `Input` every printable key before a non-priority binding sees it.
        # Its own action rather than `help`'s, because `check_action` cannot tell which key
        # asked for an action, and F1 must stay offered inside the filter while `?` is refused
        # there. Hidden: the footer draws F1 for the same act.
        Binding("question_mark", "bare_help", "help", show=False),
        # `q` and `:`, the two universal bare keys: `q` is Back on a pushed screen and quit at
        # the resting position (less, man, htop), `:` is the palette (vim, k9s). Both printable,
        # so neither is priority -- an `Input` takes them as text -- and `check_action` refuses
        # both wherever one holds the keyboard, so the footer and the palette agree with the
        # key. Hidden: the footer draws F10 and the palette has ctrl+p. Under console hosting
        # F10 is still the drawn one, reading `close console` rather than `quit` (see
        # `_relabel_console_footer_entries`), so this argument holds in both hostings -- which
        # it did not while that entry was kept out of the console footer entirely.
        Binding("q", "back_or_quit", "back", show=False),
        Binding("colon", "bare_palette", "palette", show=False),
    ]

    #: Which app-level flows this surface offers, by action name.
    #:
    #: The combined dashboard offers all three, and did so when it was the only surface.
    #: A console *pane* is a process of its own that inherits these bindings, so without this
    #: the feed pane advertised and honoured "Add project" — pushing the project wizard into
    #: the notifications pane, where escape returns to a feed. Carried from the Stage 1 gate
    #: to the key budget task and answered here: a pane offers the flows it owns.
    #:
    #: Read by `offers`, which both `check_action` and each action consult — one predicate,
    #: because `ChoiceScreen.check_action`'s own rule is that a footer entry may only be
    #: hidden where the action it names already declines to run.
    flows: frozenset[str] = frozenset({"add_project", "resume", "sessions"})

    def offers(self, action: str) -> bool:
        """Whether this surface offers one of the app-level flows."""
        return action in self.flows

    def _relabel_console_footer_entries(self) -> None:
        """Say, on this instance only, what a console pane's host-dependent entries really do.

        **The act is a relabel, not a removal and no longer a hiding** (BL-097, DEC-093,
        DEC-095, DEC-096). `F10` is `quit`. Off a console that ends the app and hands the
        terminal back, which is what htop and mc mean by it. In a console surface pane it
        closes the **whole console** — one press, four panes — and the word for that is not
        `quit`, so the entry reads `close console` there.

        This method used to hide those entries instead, and the reason was that the key ended
        the pane the owner was reading: the panes carry no `remain-on-exit`, so the process
        ending closed the pane and the layout reflowed over the gap. The key now does the thing
        the owner meant, so it may be advertised again — what it may not do is carry the bare
        terminal's word for a press that costs four times as much.

        **Nothing about the key changes but the words.** It stays bound, it still runs `quit`,
        and F1's panel lists it in both hostings — `BindingsTable` renders `active_bindings`
        without filtering, which is what the key was borrowed from htop for.

        **Why here and not in the table.** `BINDINGS` is a class attribute, built from
        `function_key_bindings()` at import time, and hosting is not knowable then: the
        composition root classifies it from `$TMUX` by socket name, per process. So the
        instance is told (`TuiContext.console_hosted`, DEC-046) and adjusts the bindings map
        Textual already gave it a private copy of.

        **A new list, never an in-place edit.** `DOMNode.__init__` sets `self._bindings` to
        `cls._merged_bindings.copy()`, and `BindingsMap.copy` copies the *dict* while sharing
        the lists inside it with the class-level map. Editing a list here would therefore
        relabel the entry for every surface in the process -- including a bare
        `remote-agents tui` running beside a console -- so each key's entry is rebound to a
        freshly built list and the shared one is left alone.
        """
        for key, label in CONSOLE_FOOTER_LABELS.items():
            bound = self._bindings.key_to_bindings.get(key)
            if bound is None:
                # Not an error: the table decides which keys exist and this mapping is derived
                # from it, so the only way here is a key the app genuinely does not bind --
                # in which case there is nothing being advertised to relabel.
                continue
            self._bindings.key_to_bindings[key] = [
                dataclasses.replace(binding, description=label) for binding in bound
            ]

    def __init__(self, context: TuiContext) -> None:
        super().__init__()
        self._services = context
        if context.console_hosted:
            # After `super().__init__()`, which is what builds `self._bindings`, and before
            # anything mounts: the footer composes from `active_bindings` on first paint.
            self._relabel_console_footer_entries()
        # The two relay themes, registered before the theme is chosen so the choice can name
        # one. Read from the preference file with the same total read the project order gets:
        # an unknown or unreadable value is the default, never an `InvalidThemeError` here.
        for theme in THEMES:
            self.register_theme(theme)
        #: The theme the preference file last said, which is what a later change is compared
        #: with -- not `self.theme`, which a palette built-in may hold without the file knowing.
        self._stored_theme = read_theme(context.preferences_path)
        self.theme = self._stored_theme
        self._preference_watch: Unsubscribe | None = None
        self._following = False
        #: When each project was last launched, by opaque id, from the same usage read that
        #: ranks the catalogue. Read for the projects pane's age column and for nothing else.
        self._project_last_used: dict[str, datetime] = {}
        #: The catalogue exactly as it was read, before either order is applied. Held apart
        #: from `_catalogue` so a switch re-orders the *snapshot* rather than the list it is
        #: looking at: `rank_by_recent_use` is a stable sort, so ranking an already
        #: alphabetical list would silently take alphabetical as the tie-break and lose
        #: DEC-012's registered-first-then-alphabetical fallback after one round trip.
        self._raw_catalogue = context.backend.catalogue
        self._context_timer: Timer | None = None
        # The typing flag the console bar reads, coalesced like the selection: one lock, and
        # a slot a waiter reads rather than a value it captured, so the last write is the
        # newest thing asked for. `_typing_written` is what the bar was last told, or `None`
        # before anything was -- which is what `on_unmount` reads to decide it owes a clear.
        self._typing_lock = asyncio.Lock()
        self._typing_wanted: bool | None = None
        self._typing_pending = False
        self._typing_written: bool | None = None
        self._context_windows: dict[str, ContextWindow] = {}
        """The last context reading per session, keyed by session id as a string.

        A cache, and having one is the whole of this feature's cost control. The sessions pane
        repaints every ten seconds; a provider read per row on that tick would put a directory
        sweep and a tail read *per session* behind a timer nobody asked to start. So the rows
        render from whatever is here and the reads happen on their own slower schedule --
        `refresh_context_windows`, which no repaint calls.

        Held on the app rather than on a screen because two screens draw these rows (the
        dashboard's pane and the sessions list), and a cache per screen would read the same
        files twice and let the two disagree about one session.
        """
        #: Each listed session's git summary, read on the context cache's schedule and never on
        #: a repaint, for the same reason (BL-117): a git read per row per tick would be a
        #: `git status` per session behind a timer.
        self._git_reads: dict[str, SessionGit] = {}
        #: Each listed session's rollover mark, re-read with every list read
        #: (`refresh_rollover_marks`) and drawn by every screen that draws session rows, so the
        #: rows themselves stay pure functions of what they are handed (DEC-091).
        self._rollover_marks: dict[str, RolloverMark] = {}
        #: The listed sessions whose pane asks the owner something, as the last read saw them.
        self._waiting: dict[str, str] = {}
        #: Each listed session's `agent said:` line, re-read with the rollover marks -- one
        #: feed read per listing (BL-122) -- and drawn where a row has room for a second line.
        self._agent_said: dict[str, str] = {}
        #: The `paused_line` of each listed session that is paused, re-read with every list read.
        self._paused: dict[str, str] = {}
        self._catalogue = context.backend.catalogue
        #: Which of the two orders the projects list is in. Read once, from the file the
        #: composition root pointed at, and total in every failure -- an unreadable
        #: preference is a forgotten choice, never a surface that will not start.
        self._project_order = read_project_order(context.preferences_path)
        #: Whether `_catalogue` has had that order applied. The snapshot arrives from
        #: `Backend.catalogue` in whatever order `build_catalogue` produced, and ordering it
        #: needs the store, which cannot be read from a synchronous constructor.
        self._catalogue_ordered = False
        #: When this pane last re-read the catalogue because a session named a project the
        #: snapshot did not have -- monotonic, and `None` until it happens. See
        #: `_close_catalogue_gap`, which is the only thing that reads or writes it.
        self._catalogue_gap_read_at: float | None = None
        self.selection = LaunchSelection()
        self._refresh_error: str | None = None
        self._force_origin: SessionId | None = None
        self._fresh_origin: SessionId | None = None
        self._help_origin: SessionId | None = None
        self._busy = False
        # Set once, never cleared: see `_leave`. Separate from `_busy` because the two answer
        # different questions and only one of them is temporary.
        self._leaving = False
        #: The (position, work) the quit warning was last given for — see `action_quit`. Keyed
        #: to the work so that typing more re-arms it rather than leaving on a stale yes.
        self._quit_armed: tuple[str, str] | None = None

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """Backstop the two variables this surface's CSS names and Textual's themes do not.

        `$selection` and `$text-dim` are the relay themes' own. A built-in theme picked from the
        palette -- or the one the snapshot suite pins -- would otherwise fail to resolve every
        rule that names them, at stylesheet parse time, which takes the app down. Neutral greys
        rather than a relay value, so a foreign theme is not quietly given one palette's accent.
        """
        return {**super().get_theme_variable_defaults(), **VARIABLE_DEFAULTS}

    def format_title(self, title: str, sub_title: str) -> Content:
        """The header: the app's name in `$primary` bold, the breadcrumb beside it muted.

        Textual's own version dims the sub-title and leaves the title in the header's colour.
        The breadcrumb is the owner's position and the name is a constant, so the weights are
        the redesign's: the name reads as a mark, the trail as a hint. Both pieces are literal
        `Content` -- the breadcrumb carries a session's owner-typed label, which must never be
        parsed as markup (`test_row_markup.py` drives exactly that string through here).
        """
        name = Content.assemble((title, "$primary bold"))
        if not sub_title:
            return name
        return Content.assemble(name, ("  ", None), (sub_title, "$text-muted"))

    def watch_theme(self, theme_name: str) -> None:
        """Write the chosen theme beside the project order, or forget it (`write_theme`).

        A public watcher rather than a `theme_changed_signal` subscriber, because Textual calls
        it inside the assignment while it publishes the signal through `call_next`. The
        Settings row reads the file back on the line after its assignment to choose between
        "is now day" and "could not be remembered", and a writer one turn late made it say the
        second on every press (2026-10-07). The palette's theme command lands here too, so this
        stays the one writer of the preference.

        Not before the app runs: the constructor's own assignment is a reading of the file, not
        a choice, and writing it would create a preference file on a host that never chose.
        Nor while following: a follower that wrote back could put the theme it read a moment
        ago over one another pane has just chosen. Only the pane the owner chose in writes.
        """
        if not self.is_running or self._following:
            return
        write_theme(self._services.preferences_path, theme_name)
        # What this process chose, not a re-read: another pane's write landing between the two
        # would be taken for this one's, and the follower would then never apply it.
        if theme_name in RELAY_THEMES:
            self._stored_theme = theme_name

    def _on_preferences_changed(self, change: StoreChanged) -> None:
        """Hand the re-read to the app's own pump; the watcher calls this on its polling task."""
        del change
        self.call_next(self._follow_stored_theme)

    def _follow_stored_theme(self) -> None:
        """Take up a theme another surface process stored (2026-10-07).

        The console's panes are four processes, and each read the theme once at start, so a
        switch in Settings repainted only the pane it was pressed in. Any change to the file
        lands here; only a change to its *theme* is acted on, so an order written elsewhere
        does not drag a pane off a palette built-in it is showing. Applying it sets `_following`,
        so `watch_theme` writes nothing: a follower never writes (DEC-116).
        """
        stored = read_theme(self._services.preferences_path)
        if stored == self._stored_theme:
            return
        self._stored_theme = stored
        if self.theme != stored:
            self._following = True
            try:
                self.theme = stored
            finally:
                self._following = False

    def _restyle_console_bar(self, theme: Theme) -> None:
        """Recolour the console's status bar in the theme just chosen (DEC-105).

        tmux cannot read a Textual variable, so the bar is re-issued with the new theme's
        values. Scheduled, because the theme signal is not a place to wait on tmux.
        """
        if self._services.console_status_bar is None:
            return
        self.run_worker(
            self._issue_console_bar(status_bar_palette(theme)),
            name="restyle-console-bar",
            exit_on_error=False,
        )

    async def _issue_console_bar(self, palette: StatusBarPalette) -> None:
        """Issue the bar from a console pane only, and log a tmux that will not take it.

        Gated on `console_holds_slot` for the reason `SessionsScreen._publish_selection`
        records: hosting is decided by the socket name, so a stray `remote-agents tui` on the
        console's server is classified CONSOLE too, and its theme is not the console's.
        """
        restyle = self._services.console_status_bar
        holds_slot = self._services.console_holds_slot
        if restyle is None or holds_slot is None:
            return
        try:
            if await holds_slot():
                await restyle(palette)
        except Exception:
            _LOG.exception("the console status bar could not be restyled")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Ask the position on screen whether one of *these* bindings applies to it.

        **This delegation is required, and the reason is a framework detail worth stating.**
        `Screen.active_bindings` — what `Footer` renders from — resolves each binding through
        `App._check_action_state(binding.action, namespace)`, and the namespace is where the
        binding was *declared*. These six are declared on the app, so Textual asks the **app**
        about them and never the screen. A `check_action` written only on `ChoiceScreen` is
        therefore consulted for screen-declared bindings and silently ignored for every one of
        these, which is the whole set the footer was over-advertising.

        The per-screen answer is still where the knowledge lives — `ChoiceScreen.check_action`
        mirrors each action's own early return, and `ConfirmScreen` hides the lot — so this is
        a router, not a second rule set. Screens that answer for themselves are asked; anything
        else gets the permissive default, which is the honest answer for a screen this app did
        not write.
        """
        # The surface's own answer comes first: a flow this pane does not offer is hidden
        # wherever it is, and the action that names it declines to run for the same reason.
        if action in {"add_project", "resume", "sessions"} and not self.offers(action):
            return False
        try:
            screen = self.screen
        except ScreenStackError:
            # `App.screen` raises on an empty stack. Nothing here can empty it — `go_back` and
            # `return_to_projects` both stop at depth 1, and `switch_flow` pops to 1 before it
            # pushes — but this runs from a footer redraw, and an exception out of that path is
            # the class that already killed this app once. Textual's own `App.refresh` guards
            # the identical dereference; the first version of this guard checked two conditions
            # that could never be false and left this one open.
            return True
        if action == "command_palette" and any(
            binding.action != action
            for binding in screen._bindings.key_to_bindings.get(self.COMMAND_PALETTE_BINDING, ())
        ):
            # A dialog that shows a secret takes this key for itself, since the palette can save
            # a picture of the screen. Textual asks the app's priority bindings before a
            # screen's, so the dialog gets the key only if the app declines it here.
            return False
        if action == "back" and screen.query(HelpPanel):
            return True
        if action == "refresh" and self.services.console_agent_focused is not None:
            return not self.busy and not isinstance(screen, ModalScreen)
        if action == "cycle_session":
            return self.services.console_cycle_session is not None
        if action == "toggle_panes":
            return self.services.console_toggle_panes is not None
        if action in {"waiting_sessions", "fresh_session"}:
            available = (
                self.services.backend.waiting_reason is not None
                if action == "waiting_sessions"
                else self.services.pane_idle is not None
            )
            return (
                available
                and not self.busy
                and not isinstance(screen, ModalScreen)
                and not (getattr(screen, "entry_is_a_commitment", False))
            )
        if action == "session_key":
            return bool(parameters) and self._offers_session_key(screen, str(parameters[0]))
        if action in _BARE_KEY_ACTIONS and isinstance(self.focused, Input):
            # A bare printable key is a character wherever an `Input` holds the keyboard --
            # the filter, the rename box, the project name -- and the key everywhere else.
            # Asked here rather than left to the `Input`, so the footer and the palette agree
            # with the key: what the `Input` would eat is not offered where it would be eaten.
            return False
        if action == "bare_help":
            # `?` is F1's act under a bare key, and the position is asked F1's question.
            action = "help"
        if action == "projects_home" and getattr(screen, "work_in_flight", False):
            # `return_to_projects` unwinds the stack the way the three flow jumps do, so it
            # discards the same typed work; greyed rather than hidden, for the reason
            # `ChoiceScreen.check_action` gives for those.
            return None
        return screen.check_action(action, parameters)

    def _offers_session_key(self, screen: Screen[object], key: str) -> bool:
        """Whether a session-shaped F-key applies to the position on screen — the synchronous half.

        The console target can differ from the highlighted row. Eligibility depends on
        the stop action, the focused position and whether the user is editing a draft.
        """
        if key not in SESSION_STOP_ACTIONS:
            return False
        if getattr(screen, "entry_is_a_commitment", False):
            # **A screen whose typed text is a commitment does not carry the keys that end a
            # session.** `entry_is_a_commitment` already means "typed work a global key would
            # discard silently", and these bindings are `priority=True`, so the `Input` never
            # sees the keystroke: on the rename box, a mis-aimed F8 is an unconfirmed,
            # irreversible stop (DEC-018) of the very session being renamed, and on the
            # project-name step a stop of whatever another pane highlights.
            #
            # **Refused rather than greyed.** The flow-jump protection returns `None` for a key
            # the footer draws, so the owner sees it dimmed. These are drawn too, since the
            # F-keys are shown -- but `None` would leave a greyed F8 on the one screen where
            # the hazard is a stop nobody asked for, and an absent key says more there than a
            # dim one. The cost is that the footer's F8 entry disappears while a name is being
            # typed and returns when it is committed, which is the honest reading of a key that
            # genuinely is not available at that moment.
            #
            # The coarser of two in-repo predicates, deliberately: `work_in_flight` would refuse
            # only once the box actually holds text, and a key that works until you type a
            # character is worse to learn than one that is never there. Accepted cost, stated
            # because it is real: on an empty rename box F8 was the best-targeted stop in the
            # app — its subject is on screen and named — and it is refused too.
            #
            # The navigating keys stay: they push a screen and Escape comes back to the typed
            # text intact, which is the excursion path. The projects *filter* is deliberately
            # not a commitment (leaving that position is the ordinary thing to do there), so
            # bare letters still type there while the F-keys act.
            return False
        if isinstance(screen, ModalScreen) or not isinstance(screen, ChoiceScreen):
            # `perform_row_action` reaches `screen.tui`, `screen.announce` and `screen.showing`,
            # all of which are `ChoiceScreen`'s. Every screen this app pushes is one today, so the
            # second half refuses nothing — it is here so that a future plain `Screen` is an
            # absent key rather than an `AttributeError` out of a key handler, which this file
            # records elsewhere as the class that has already killed the app once.
            return False
        if self.services.console_visible_selection is not None:
            return True
        kind = _position_kind(screen)
        if kind is PositionKind.ROWS:
            return True
        if kind is PositionKind.CURSOR:
            return False
        if kind is PositionKind.SUBJECT:
            return getattr(screen, "subject_session", lambda: None)() is not None
        return self.services.console_holds_slot is not None

    def publish_typing(self, typing: bool) -> None:
        """Tell the console bar whether a text entry holds the keyboard (DEC-105).

        Called by a commitment screen as it comes to the front and as it leaves it. Scheduled,
        because neither hook may wait on tmux; ordered by `_write_typing`.
        """
        if self.services.console_publish_typing is None:
            return
        self._typing_wanted = typing
        self._typing_pending = True
        self.run_worker(self._write_typing(), name="publish-typing", exit_on_error=False)

    async def _settle_typing(self, typing: bool | None) -> None:
        """Write *typing* now, behind any write in flight, and return once it is written."""
        self._typing_wanted = typing
        self._typing_pending = True
        await self._write_typing()

    async def _write_typing(self) -> None:
        """Write the newest typing value, from a console pane only, one write at a time.

        Gated on `console_holds_slot` for the reason `SessionsScreen._publish_selection`
        records: a stray `tui` on the console's server is classified CONSOLE too, and its
        rename box is not the console's. A failure is logged and leaves the last value; the
        next change corrects it.
        """
        publish = self.services.console_publish_typing
        holds_slot = self.services.console_holds_slot
        if publish is None or holds_slot is None:
            return
        async with self._typing_lock:
            while self._typing_pending:
                self._typing_pending = False
                wanted = self._typing_wanted
                if wanted == self._typing_written:
                    continue
                try:
                    if not await holds_slot():
                        continue
                    await publish(wanted)
                except Exception:
                    _LOG.debug("the console typing flag could not be published", exc_info=True)
                else:
                    self._typing_written = wanted

    async def on_unmount(self) -> None:
        """Reclaim what the backend's usage readers hold open, as this process leaves.

        The terminal has no `finally` of its own -- Textual owns the loop, and the child a
        limits read spawned belongs to that loop -- so the app's unmount is the one place the
        close can run on the loop that started it. Bounded like the service's, for the same
        reason: a close that hangs must not keep the pane from exiting.
        """
        # First, so the watcher's polling task stops even if a step below raises.
        if self._preference_watch is not None:
            self._preference_watch()
            self._preference_watch = None
        # And unset the typing flag this process published, awaited because nothing runs after
        # this: a pane that exits mid-rename must not leave the bar saying `esc cancels`.
        if self._typing_written is not None:
            await self._settle_typing(None)
        close = self.services.backend.close_usage_readers
        if close is None:
            return
        try:
            await asyncio.wait_for(close(), timeout=CLOSE_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 -- leaving anyway; the exit that follows reclaims it
            pass

    async def on_mount(self) -> None:
        """Start the gauge cache's own schedule, once per process.

        Here rather than on a screen: whichever screen this process mounts -- the dashboard, the
        dedicated sessions list, or the console's sessions pane, each of which is its own OS
        process -- reads rows out of one cache, and only a refresh that does not belong to a
        screen reaches all three.
        """
        self._context_timer = self.set_interval(
            CONTEXT_AUTO_REFRESH, self._refresh_context_windows_tick
        )
        if self._services.backend.unbound_watch is not None:
            self.set_interval(_UNBOUND_WATCH_SECONDS, self._tell_unbound)
        if self._services.backend.permission_failures is not None:
            self.set_interval(_UNBOUND_WATCH_SECONDS, self._tell_permission_failures)
        # The theme is remembered by `watch_theme`, not here: the signal is published through
        # `call_next`, a turn after the switch, and the Settings row reads the file back at once.
        self.theme_changed_signal.subscribe(self, self._restyle_console_bar)
        events = self._services.preference_events
        if events is not None:
            self._preference_watch = events.subscribe(self._on_preferences_changed)
            # The watcher's first poll is its baseline, so a theme another pane stored between
            # the constructor's read and that poll would never be seen as a change.
            self._follow_stored_theme()

    def get_default_screen(self) -> Screen[None]:
        """The project list, installed as the bottom of the stack rather than pushed.

        `pop_screen` raises `ScreenStackError` on the last screen, so making the resting
        position the *default* screen is what turns "a back path must never empty the stack"
        from a rule every screen has to observe into something the stack cannot do.

        The dashboard subclasses the projects picker, so `return_to_projects`'s isinstance
        check and every flow that unwinds to "the projects position" land here unchanged.
        """
        return DashboardScreen()

    # Shared state screens read ---------------------------------------------------

    @property
    def services(self) -> TuiContext:
        return self._services

    @property
    def catalogue(self) -> tuple[CatalogProject, ...]:
        return self._catalogue

    @property
    def registry_problem(self) -> str | None:
        """Why the project registry could not be read at its last read, in words, or None."""
        read = self._services.backend.registry_error
        return registry_problem(read() if read is not None else None)

    @property
    def project_order(self) -> str:
        """Which order the projects list is drawn in — one of `preferences.PROJECT_ORDERS`."""
        return self._project_order

    @property
    def project_last_used(self) -> dict[str, datetime]:
        """When each project was last launched, by opaque id, from the last ordering read."""
        return self._project_last_used

    async def ensure_catalogue_ordered(self) -> None:
        """Apply the chosen order to the snapshot this process started with, exactly once.

        **Why this is not done in `__init__`, and not in the app's `on_mount` either.**
        Ranking by recent use has to read the store, which is async, so a synchronous
        constructor cannot do it. `on_mount` can, but the app's Mount is dispatched at the
        same moment the default screen's own pump is started (`App._process_messages`), so
        the first `await` here would hand control to a screen that then draws the *unordered*
        snapshot — the first draw and every later draw disagreeing, which is exactly the
        defect this task exists to close. Awaited from `ProjectsScreen.populate` instead,
        which `ChoiceScreen.on_mount` awaits *before* anything is rendered.

        Idempotent, because it is reached from every screen that rests on the projects
        position and a re-order per mount would be a re-order per render in disguise
        (DEC-012: once per catalogue refresh).
        """
        if self._catalogue_ordered:
            return
        # Set **before** the await, deliberately, and unlike `switch_project_order` and
        # `reload_catalogue`, which set it after. Those two are recording a fact; this one is
        # a re-entrancy guard, and a guard raised after the suspension point does not guard --
        # two screens mounting while the store read is in flight would both pass the check and
        # both rank. The cost is a window where the flag reads True over an unordered
        # catalogue -- nothing in this app's screen-stack model can observe it today, because
        # no path mounts two `ProjectsScreen`-family screens concurrently, but that is a fact
        # about the current navigation model rather than something this guard enforces. A pane
        # type or a background screen that did populate concurrently would have to re-derive
        # this trade rather than inherit it.
        self._catalogue_ordered = True
        self._catalogue = await self._ordered(self._raw_catalogue)

    async def switch_project_order(self) -> str:
        """Move to the other order, record the choice, and answer which one is now in force.

        On the app because the catalogue and the chosen order are both app state, while the
        caller is a screen -- the same split `reload_catalogue` is on, and for the same
        reason: the sentence that reports it is the screen's.

        The write is total (`adapters/tui/preferences.py`) and the path may be absent, so a
        host that wired no preferences file switches exactly like one that did and forgets
        between runs. Re-orders the *unordered* snapshot, never the drawn list.
        """
        self._project_order = RECENCY if self._project_order == ALPHABETICAL else ALPHABETICAL
        write_project_order(self._services.preferences_path, self._project_order)
        self._catalogue = await self._ordered(self._raw_catalogue)
        self._catalogue_ordered = True
        return self._project_order

    async def _ordered(self, catalogue: tuple[CatalogProject, ...]) -> tuple[CatalogProject, ...]:
        """The one place either order is applied, so the two draw paths cannot disagree.

        `now` is read here, at the one caller with a reason to know the time, and both
        orderings behind it stay pure (`application/project_catalog.py`). A read that fails
        leaves the catalogue in the order it came: the list is then unranked rather than
        absent, which is the same answer a host with no launch history gets.
        """
        try:
            # One usage read serves both the ranking and the pane's last-launch column, so the
            # two cannot describe different reads. A host with no session use case reports no
            # usage: the unranked catalogue and an empty column are the honest answers, which
            # is the same rule `rank_if_usage_is_reported` states for the bot.
            sessions = self._services.backend.sessions
            usage = () if sessions is None else tuple(await sessions.project_usage())
            self._project_last_used = last_used_by_project(usage)
            if self._project_order == ALPHABETICAL:
                return order_alphabetically(catalogue)
            return rank_by_recent_use(catalogue, usage, datetime.now(UTC))
        except Exception:
            _LOG.exception("ordering the project catalogue failed")
            return catalogue

    @property
    def busy(self) -> bool:
        """Whether an action is mid-flight and no other may start.

        **Two reasons, not one, and the second was found by testing a queued keypress.** A
        command in flight is the temporary reason. A surface that has decided to leave is the
        permanent one: `exit()` does not tear the app down synchronously, so between the
        decision and the teardown the position is still mounted, still focused, and still has
        whatever the owner queued sitting in the pump behind the handler that just ran.

        Asked here rather than at each guard so the two cannot drift. Folding the second
        reason in here covers the handler guard (`ChoiceScreen.on_option_list_option_selected`),
        the auto-reload guard (`SessionsScreen._auto_reload`) and the five app-level actions at
        once, rather than in three places that would then each need their own version of it.

        **`action_quit` is the exception and reads `_leaving` directly**, which is worth
        stating because an earlier version of this paragraph claimed every consumer routes
        through here and a stage review caught that it did not. Quit is deliberately exempt
        from `check_action`'s rules — an app that cannot be closed is worse than one that
        loses work — so it cannot take the broad `busy` answer without reintroducing exactly
        that complaint. It refuses only in the narrower leaving window, and its own docstring
        carries the reason.
        """
        return self._busy or self._leaving

    def set_busy(self, busy: bool) -> None:
        self._busy = busy

    def _leave(self, request: AttachRequest) -> None:
        """Exit the surface, and refuse everything from this moment on.

        **The flag is why this is not a one-liner in each of the two flows.**
        Both `launch` and `issue_resume` clear `_busy` in a `finally` and *then* exit, without
        leaving the position — so the second of two enters queued in one terminal read found
        the same screen, the same row and an open guard, and issued a second real command.
        Two managed sessions where one was asked for.

        Clearing the guard there is right: it is scoped to the awaited call, and the failure
        paths below it return to a screen that must be usable again. What was missing is that
        success does not return to anything, and until the app is actually gone the surface
        must stop answering. `_leaving` is therefore set and never cleared — there is no state
        after this one.

        DEC-008 is honoured rather than worked around: `exclusive` is still not passed
        anywhere, and nothing in flight is cancelled. The repeat is *dropped*, which is what
        that decision asks for; this only extends the window in which dropping happens to
        cover the gap between deciding to leave and being gone.
        """
        self._leaving = True
        self.exit(request)

    async def open_session(self, session_id: str) -> None:
        """Open the session behind a row the owner chose, or say it has no pane and stay.

        A row can be of a session with no pane: a launch refused before one existed is listed
        as failed. The console refuses that itself. A bare terminal hands itself over, which
        cannot be taken back, so the pane is asked for first, by the rule the detail's Attach
        asks (`copy_attach`, DEC-021).
        """
        if self._services.open_in_console is None:
            self._busy = True
            try:
                command = await self._services.backend.sessions.copy_attach(
                    SessionId.parse(session_id)
                )
            except Exception as error:
                _LOG.exception("a session's pane could not be read before opening it")
                self.announce(f"That session could not be opened: {error}")
                return
            finally:
                self._busy = False
            if command is None:
                self.announce(NO_PANE_TO_OPEN, severity="warning")
                return
        await self._open_or_leave(session_id)

    async def _open_or_leave(self, session_id: str) -> None:
        """Open one ready session by the route the composition wired, in one place.

        `launch` and `issue_resume` both end here so they cannot each invent their own
        answer to "does opening a session end the surface". Without the console capability
        this is exactly the old contract: exit with an `AttachRequest` and let `attach_to`
        exec. With it, the client is switched to the session and the surface stays alive —
        returned to its resting screen, so the jump-home key finds it at rest rather than
        mid-flow.
        """
        opener = self._services.open_in_console
        if opener is None:
            self._leave(AttachRequest(session_id, self._services.attach_argv(session_id)))
            return
        # Re-arm the guard for the switch's own await. Both callers clear `_busy` in their
        # `finally` just before calling here, and on the exec route `_leave`'s permanent
        # latch covers the gap — but this route succeeds *without* leaving, so without this
        # the queued second Enter `_leave`'s docstring describes (DEC-008's defect) would
        # find an open guard mid-switch and issue a second real launch. There is no yield
        # between the caller's clear and this set, so the window never opens.
        self._busy = True
        try:
            refused = await opener(session_id)
        except Exception as error:
            _LOG.exception("switching the client to the session failed")
            self.announce(f"The session is running but could not be opened: {error}")
            return
        finally:
            self._busy = False
        if refused is not None:
            # The console declined, and said why. It degrades to a log line by contract and
            # nothing configures logging, so without this the owner presses enter on a row
            # and watches nothing happen — which is exactly what shipped.
            self.announce(refused, severity="warning")
            return
        # "the projects position" is this *app's* resting position, whatever that is: the
        # method unwinds to stack depth 1 and only re-renders when what it finds is a
        # projects screen. On the console's sessions and feed panes the resting position is
        # the pane itself, so this unwinds any pushed flow and leaves the pane in front —
        # which is what "the pane the owner opened from stays visible" means there.
        self.return_to_projects()

    async def _tell_unbound(self) -> None:
        """Say once that a session could not bind. Never raises: a notice lost costs a notice."""
        try:
            given_up = await self._services.backend.unbound_watch.newly_given_up()
            for record in given_up:
                name = project_name(str(record.project_id), self._catalogue)
                self.announce(unbound_notice(record, name), severity="warning")
        except Exception:
            _LOG.exception("could not read which sessions gave up their binding")

    async def _tell_permission_failures(self) -> None:
        """Say once that a session's permissions were not applied. Never raises."""
        try:
            failed = await self._services.backend.permission_failures.newly_failed()
            settings = self._services.backend.permission_presets
            for record, reason in failed:
                name = project_name(str(record.project_id), self._catalogue)
                held = settings is not None and not settings.restores_on_failure(record.profile_id)
                self.announce(
                    permissions_notice(record, name, reason, held=held), severity="warning"
                )
        except Exception:
            _LOG.exception("could not read which sessions' permissions were not applied")

    def announce(self, message: str, *, severity: SeverityLevel = "error") -> None:
        """Announce something that did not happen, without taking the position off screen.

        The one place `notify` is called from in this surface, so `markup=False` is decided
        once rather than at each site. Every message routed here interpolates a string this
        app did not author — an exception's text, a provider's reason, the owner's own label —
        and `Toast` renders console markup by default, where an unbalanced `[` raises
        `MarkupError`. That is not a hypothetical for this codebase: it is the same defect
        `markup=False` on `#status` and `#choices` was added for, found there in three
        separate sources because each call site was escaping for itself.

        `severity` is the honest one of Textual's three rather than always `error`. A stop the
        policy now refuses and a stop that raised are both "it did not happen", but only one
        of them is a fault — and an owner who sees the same red for both learns to read
        neither.

        **A failure is given longer than Textual's five-second default**, because of what it
        carries. The stop-failure remedy is 55 words; five seconds is around 650 words a
        minute, so the half that says what to *do* was expiring before it could be read, and
        what it left behind was a status line naming the fault with no next step. An
        `information` toast is a confirmation of something that already happened and keeps the
        default. The window is still a window — anything the owner must keep belongs in the
        status line, which is the rule the attach command is already handled by.
        """
        timeout = _FAILURE_TIMEOUT if severity != "information" else None
        self.notify(name_refresh_key(message), severity=severity, markup=False, timeout=timeout)

    @property
    def body(self) -> ChoiceScreen | None:
        """The active screen when it is one that renders the shared body, otherwise `None`.

        This was an unchecked `cast` to `ChoiceScreen` — the last vestige of the single
        repainted-body model, and an unchecked one. BL-021 recorded it at the Stage 2 gate as
        safe *for now* and reachable as soon as this stage landed a `ModalScreen`, which is
        exactly what happened: a confirmation is not a `ChoiceScreen`, it has no
        `show_choices`, and the cast would have handed one to `report_store_failure` to call
        it on.

        Answering `None` rather than raising, because every caller here is already on a
        failure path — reporting a catalogue read that failed, or a store read that failed —
        and the one thing those must not do is raise again. A message that cannot be rendered
        because the owner is looking at a modal is a message that will be re-rendered by the
        re-read on the way back; losing the app instead is what this surface exists not to do.
        """
        screen = self.screen
        return screen if isinstance(screen, ChoiceScreen) else None

    def return_to_projects(self) -> None:
        """Unwind to the resting position, whatever the owner had pushed on top of it."""
        while len(self.screen_stack) > 1:
            self.pop_screen()
        screen = self.screen
        if isinstance(screen, ProjectsScreen):
            screen.render_projects()

    async def go_back(self) -> None:
        """Pop one position, and let the screen it reveals re-read what it shows.

        The single pop in the surface. Routing every back path through it is what lets the
        refresh be *awaited*: a screen that becomes visible again gets its `on_reveal` before
        this returns, so a caller holding the busy guard still holds it while the revealed
        rows are redrawn. Textual's own `ScreenResume` would run after the pop returned,
        which is outside that guard.

        A pop is refused rather than raising when the resting position is all that is left:
        `pop_screen` raises `ScreenStackError` on the last screen, and escape at rest is
        meant to be inert.
        """
        if len(self.screen_stack) <= 1:
            return
        self.pop_screen()
        revealed = self.screen
        if isinstance(revealed, ChoiceScreen):
            await revealed.on_reveal()

    async def switch_flow(self, screen: Screen[None]) -> None:
        """Leave whatever flow is open and start another one from the resting position.

        The three global bindings — sessions, add project, resume — are jumps between flows
        rather than steps within one, and the chain this replaces implemented them by
        *replacing* the position outright. Unwinding first is the faithful translation:
        entering the sessions view from three levels into the launch wizard has always
        returned the owner to the project list on escape, and stacking instead would make the
        depth depend on where they happened to be.
        """
        while len(self.screen_stack) > 1:
            self.pop_screen()
        await self.push_screen(screen)

    async def in_thread(self, work: Callable[[], _T], *, group: str) -> _T:
        """Run one blocking call on a worker thread and return what it returned.

        The worker is owned by this app, so it is cancelled when the app goes away rather
        than being left to write into a torn-down screen. The `group` is a **label only**:
        `run_worker`'s `exclusive` defaults to `False` and is deliberately not passed here
        (DEC-008), so nothing supersedes anything — it exists to make a flow identifiable in
        worker introspection. The cancellation is of the *worker*, not of the OS thread: a
        blocking call already in progress runs to completion and only its result is dropped.

        `exit_on_error=False` because these calls read a development root and a registry on
        a host that may be misconfigured — that is an error each caller already reports and
        recovers from, not a reason to take the app down. `WorkerFailed` is unwrapped for
        the same reason: callers put the failure on screen, and "Worker raised exception:
        OSError(...)" is not what the owner needs to read.

        `WorkerCancelled` becomes `CancelledError` instead of being unwrapped. It means the
        app is shutting down, not that the read failed, and the callers' `except Exception`
        would otherwise catch it and try to render an error into a screen being torn down.
        `CancelledError` is a `BaseException`, so it passes through those handlers untouched
        — which is what the plain `await` these calls replaced already did.
        """
        worker = self.run_worker(work, thread=True, group=group, exit_on_error=False)
        try:
            return await worker.wait()
        except WorkerFailed as failure:
            raise failure.error from None
        except WorkerCancelled as cancelled:
            raise asyncio.CancelledError(str(cancelled)) from None

    @work(exit_on_error=False)
    async def _ask(self, screen: Screen[_T]) -> _T:
        """Push a screen and wait for the answer it is dismissed with.

        This exists to be a **worker context**, which is the one thing the surface did not
        have. `push_screen_wait` calls `get_current_worker()` and raises `NoActiveWorker`
        unless it is already running in a worker (`textual/app.py:2958-2964`), and every
        handler here runs on the message pump, which is not one. `in_thread` does not help:
        its worker runs the blocking call, while its *caller* still awaits from the pump.

        `exclusive` is not passed, and must not be (DEC-008): a confirmation that cancelled
        the one in flight would dismiss an unanswered modal and start a second, which is the
        cancel-on-re-entry the master gate sweeps for.

        `exit_on_error=False` for the same reason `in_thread` passes it, and it was missing
        here until an evaluator built a modal that raises and watched the app die: the
        decorator's default is to take the app down on an unhandled exception, so the
        `except Exception` its callers wrap this in — written precisely because an escaping
        exception exits the app — could never have run. A confirmation that cannot be drawn
        must leave the owner on the detail with an explanation, not with nothing.

        Callers take the result with `await self._ask(screen).wait()` — the decorator returns
        a `Worker`, and it is the body that runs inside the context, so awaiting it from a
        handler is correct. Confirmations go through `ask_to_confirm` rather than calling this
        directly, so there is one place that decides what a cancelled worker means.
        """
        return await self.push_screen_wait(screen)

    async def ask_to_confirm(self, modal: ConfirmScreen) -> bool:
        """Put one modal question in front of the owner and answer what they said.

        The single entry point for every destructive confirmation, which is what makes
        "a destructive call is reachable only after a modal returned `True`" a property one
        can look for rather than a convention spread across the screens that issue commands.

        A cancelled worker is `False`, never an answer. `_ask`'s worker is owned by the app,
        so it is cancelled when the app is shutting down — and the one reading of "the app
        went away mid-question" that must never be reachable is consent. `WorkerFailed` is
        unwrapped for the same reason `in_thread` unwraps it: the caller reports the failure,
        and "Worker raised exception: …" is not what the owner needs to read.
        """
        previous = self._typing_wanted
        if self.services.console_publish_typing:
            await self._settle_typing(True)
        try:
            return bool(await self._ask(modal).wait())
        except WorkerCancelled:
            return False
        except WorkerFailed as failure:
            raise failure.error from None
        finally:
            if self.services.console_publish_typing:
                await self._settle_typing(previous)

    # Actions -------------------------------------------------------------------

    async def action_back(self) -> None:
        """Leave the current position for the one it was reached from.

        The stack is the whole answer now — pop, and the screen beneath is by construction
        where the owner came from. There are no exceptions left: the last two, the destructive
        confirmations, are screens of their own as of this task.
        """
        if self.busy:
            return
        if self.screen.query(HelpPanel):
            await self.action_help()
            return
        if isinstance(self.screen, SessionsScreen) and self.screen.waiting:
            previous = self.screen.return_session
            await self.go_back()
            await self._restore_overlay_session(previous)
            return
        await self.go_back()

    async def action_refresh(self) -> None:
        """Re-run the active screen's own load, and leave the owner where they are.

        This used to re-read the catalogue and then `return_to_projects()` unconditionally,
        which made Refresh a *navigation*: pressed on the sessions list — the one position
        whose answer goes stale on its own, because a second process writes the same store —
        it abandoned that list and dropped the owner on the project picker. What each
        position has to re-read is the position's own question, so it is asked here and
        answered by `ChoiceScreen.refresh_contents`, whose default is to do nothing.

        The stack is deliberately untouched. Nothing about "re-read what I am looking at"
        implies moving, and the catalogue re-read the projects list still wants is now its
        own `refresh_contents` rather than something every other screen inherits.
        """
        if self.busy:
            return
        screen = self.body
        if screen is None:
            return
        flash = self.services.console_flash
        self._refresh_error = None
        try:
            agent_focused = self.services.console_agent_focused
            if (
                agent_focused is not None
                and await agent_focused()
                and not isinstance(screen, SessionListingScreen)
            ):
                await self.load_sessions()
                message = "Refreshed the console session list."
            elif screen.can_refresh:
                said = await screen.refresh_contents()
                message = self._refresh_error or said or "Refresh finished."
            else:
                message = "This screen has no data to refresh."
        except Exception as error:
            message = f"Refresh failed: {error}"
        if flash is not None:
            await flash(message)

    async def reload_catalogue(self) -> bool:
        """Re-read the project catalogue into app state, and say whether that took.

        On the app because the catalogue is app state — `self._catalogue` is what every
        screen reads through `catalogue` — while the two callers are screens: the project
        list refreshing itself, and the add-project review pulling in the project it just
        created before unwinding to that list.

        Reporting is the caller's, which is why this answers a bool rather than rendering.
        The two failures want different words in different places: one is "the list you are
        looking at is stale", the other is "the project was created but the list may not show
        it yet", and only the screen that asked knows which of those it is about to say.
        """
        try:
            read = await self.in_thread(self._services.backend.refresh_catalogue, group="catalogue")
        except Exception:
            _LOG.exception("catalogue refresh failed")
            return False
        # A refresh is exactly where a new order is expected, and it is one of the three
        # places an order is computed at all -- the other two being the first draw and the
        # owner pressing the key (DEC-012: never per render). Marked ordered so a screen
        # mounting afterwards does not rank the same snapshot a second time.
        self._raw_catalogue = read
        self._catalogue = await self._ordered(read)
        self._catalogue_ordered = True
        return True

    async def on_event(self, event: events.Event) -> None:
        """Disarm the quit warning on any key that is not another `ctrl+q`.

        **Without this the warning re-opens the defect it closes, and a Tier-1 review
        reproduced it.** `_quit_armed` was compared by value alone — position plus the text at
        risk — and nothing ever cleared it. So: type `orbit-relay`, press ctrl+q and be warned,
        decline, backspace the entry clean, retype the same name, press ctrl+q once — and the
        app left immediately, because the freshly computed signature happened to equal a
        signature armed against work that no longer existed. Correcting a typo back to its
        original value is an ordinary thing to do, and it silently discarded the work again.

        Keying the arm to the *work* was the right instinct and the wrong mechanism: a value
        cannot express "this same continuous stretch of typing". What actually needs to hold
        is that the owner has not changed the work since being warned, and that is a statement
        about *input*, not about text.

        **`Paste` as well as `Key`, and the first version of this missed it — a second
        Critical from the same review.** `events.Paste` is not an `events.Key`; it is not even
        an `events.InputEvent`, and `App.on_event` routes it down a separate branch. So
        `Input._on_paste` can replace a mouse-made selection with identical clipboard text
        while emitting no key at all, leaving the arm standing over work that was destroyed
        and rebuilt — the same defect as the retype case, through a path the key check could
        not see. Re-pasting a name to confirm it is an ordinary thing to do.

        **`MouseEvent` is deliberately excluded**, which is why this names two classes instead
        of taking `events.InputEvent`. That base is `Key` and `MouseEvent` only — `Paste` is
        not under it, so it would not have helped — and it would disarm on every mouse *move*.
        A terminal reporting motion would then re-warn on every second press, which is a
        refusal wearing a warning's clothes: the one outcome worse than the bug being fixed.
        A click can move a cursor; it cannot change what is at risk, and a change by any other
        route still moves the signature.

        One override rather than a disarm in each of the five actions, which is the
        arrangement `action_quit`'s own docstring argues against for the same reason: five
        sites is five chances to forget, and the sixth action added later would forget.
        """
        if isinstance(event, events.Paste) or (
            isinstance(event, events.Key) and event.key not in QUIT_KEYS
        ):
            self._quit_armed = None
        await super().on_event(event)

    async def action_quit(self) -> None:
        """Leave — but say what is about to be lost first, and only ask once.

        `ctrl+q` used to discard typed work silently, and it was reproduced on the launch
        wizard's label entry, since removed: type a name, press it, the app is gone and the
        name with it. The project-name entry reproduces it the same way today.
        `screens/base.py` deliberately
        left quit out of the set of keys greyed while `work_in_flight`, and that reasoning
        stands — a jump means "go elsewhere in this app" and losing the work is a side effect
        nobody asked for, while quit means "leave". **The fix is a warning, never a refusal.**
        An app that will not close until an entry is cleared is a worse answer than the silent
        discard it replaces, so the second press always leaves.

        **Not a modal, and DEC-025 is why.** The obvious implementation is `ask_to_confirm`,
        as the force-stop and Remote Control confirmations do it. That decision forbids
        exactly this caller: a confirmation may only be asked from a screen's own handler,
        and it names "a global binding" among the callers it exists to warn off. The
        protection those confirmations rely on is that a screen handler holds the pump while
        it waits, so nothing can pop the modal out from under the await. A global binding
        holds no such thing, and an unanswered `push_screen_wait` neither returns nor raises.
        So the question is asked on the key itself: nothing suspends, and nothing can hang.

        **Armed against the work, not against a clock or a bare flag.** What is remembered is
        the position and the text that was at risk when the warning was given. Keep typing and
        that signature moves, so the next press warns again about the *new* work rather than
        leaving on a yes that answered a smaller question. A bare flag would have had to be
        cleared by every other action to get the same property — five call sites today and a
        sixth one forgotten later.

        Owner text reaches the toast through `announce`, which is the one place `markup=False`
        is decided (DEC-014); a label containing an unbalanced bracket is a rendering fault
        this surface has already paid for once.
        """
        if self._leaving:
            # **The one rule quit does obey, and it is not `busy`.** `check_action` exempts
            # quit from every other rule on the argument that an app which cannot be closed is
            # worse than one that loses work — and that argument is right, but it predates
            # `_leaving` and does not reach this case. Here the surface has *already* decided
            # to leave and is carrying the attach request the launch or resume just produced;
            # `App.exit()` overwrites `_return_value` unconditionally and `App.action_quit`
            # calls it with no argument, so answering this key would replace that request with
            # `None`. The session would keep running with nothing attaching to it.
            #
            # Not `self.busy`: that would also refuse quit while an ordinary command is in
            # flight, which is exactly the "cannot be closed" complaint. `_leaving` is the
            # narrower claim — the app is already going, so the key has nothing left to do.
            #
            # Found by the Stage 2 gate's Tier-2 pass, the first review to see this task and
            # `_leave` together.
            return
        screen = self.screen if self.screen_stack else None
        if isinstance(screen, ChoiceScreen) and screen.work_in_flight:
            at_risk = screen.work_at_risk
            signature = (screen.position, at_risk)
            if self._quit_armed != signature:
                self._quit_armed = signature
                screen.announce(
                    (
                        f"Quitting now discards {at_risk!r}, which has not been saved. "
                        "Press the quit key again to leave anyway."
                    )
                    if at_risk
                    else (
                        "Quitting now discards what you have built on this screen. "
                        "Press the quit key again to leave anyway."
                    ),
                    severity="warning",
                )
                return
        if self._services.console_close is not None:
            # **Under console hosting `quit` means leave remote-agents, not leave this
            # process** (DEC-096). The console is four panes and this is one of them; ending
            # here would close that pane and reflow the layout over the gap, which is BL-097
            # itself. So the teardown is *started* and this surface stays up: the pane goes
            # away when tmux removes the session out from under it, which is the closer's job.
            #
            # **Not awaited to completion, and never run in-process.** Whatever the
            # composition root wired here returns once the closer is launched. A teardown
            # running inside the session it removes could die between sending the displayed
            # agent home and killing the console, finishing neither and reporting neither --
            # which is the hazard the whole three-step teardown exists against.
            #
            # After the warning check, deliberately: the console makes this press cost *more*
            # than it does off a console, so the one question DEC-027 allows is asked first
            # and a closer is never started behind a warning the owner is still reading.
            #
            # **Guarded, and the `return` below the guard is the load-bearing half.** A wired
            # capability may not take the surface down — the rule `_console_notes` states in
            # the composition and the rule `console_read_selection` and `console_holds_slot`
            # already follow at their own call sites here. A spawn can fail for reasons that
            # arrive exactly when an owner reaches for quit: `EMFILE`, `ENOMEM`, an executable
            # that moved. Unguarded, that exception leaves this action and reaches the app's
            # crash path, which ends this process — and ending this process in a console pane
            # is BL-097 itself, arriving through a new door and worse than the original, since
            # the old defect was a key doing the wrong thing rather than a surface dying.
            #
            # So the failure is contained and the key does nothing: the console stays standing,
            # nothing is destroyed, and the owner is told. Falling through to
            # `super().action_quit()` is the one thing that must not happen here.
            try:
                await self._services.console_close()
            except Exception:
                _LOG.exception("the console teardown could not be started")
                self.announce(
                    "The console could not be closed. It is still here — try again.",
                    severity="error",
                )
            return
        await super().action_quit()

    async def action_settings(self) -> None:
        """Open the Settings position, from wherever the owner is.

        **Moved here from `DashboardScreen` by sub-plan 02**, and the move is the whole of
        BL-057's terminal half: the key was declared on one screen, and on a console that
        screen is one pane of four. `show_settings` was already on the app -- only the binding
        and the action were in the wrong place.

        **Awaited rather than posted, which is the opposite of what the Codex row needs, and
        DEC-068 is why the two differ.** A binding body runs on the App's message-pump task, so
        suspending here would stop the app delivering keys at all. This one only pushes a
        screen: `push_screen` returns once the screen is mounted and waits on nobody. The
        questions on the Settings screen are raised from that screen's own handler, which is
        where DEC-025 requires them -- so nothing this action does can await a modal.

        The busy guard mirrors every other navigation on this surface: a command in flight owns
        the position. The refusal on a commitment screen is not here but in
        `ChoiceScreen.check_action`, because `run_action` consults it before dispatching and a
        rule written in both places is two rules free to disagree.
        """
        if self.busy:
            return
        await self.show_settings()

    async def action_add_project(self) -> None:
        if self.offers("add_project") and not self.busy:
            await self.show_areas()

    async def show_areas(self) -> None:
        await self.switch_flow(AreasScreen())

    async def action_sessions(self) -> None:
        """Show every managed session, including ones this process never launched."""
        if self.busy or not self.offers("sessions"):
            return
        await self.show_sessions()

    async def selected_session(self) -> str | None:
        """Which session a key pressed *now*, on *this* screen, should act on.

        **Three answers, and which applies is a question about the position rather than about
        the process.** A screen that is about one session answers from that session, or refuses;
        a position that draws its own sessions list answers from its cursor; every other
        position answers from the console's published selection, because it has no cursor of its
        own and the owner's choice was made in a different pane.

        **The argument for each, and both gates, live in `_resolve_session`.** This is a thin
        reader over it that drops the refusal wording — read that method rather than this one.

        `action_session_key` reaches `_resolve_session` directly, because it needs the refusal
        wording too. This reader's timer-driven caller, the panes' F-key hint row, went with
        that row in the console facelift (DEC-105): the tmux bar dims the session keys itself.

        Each flag is read with `getattr(..., False)` because not every screen is a
        `ChoiceScreen` — the modals in `confirm.py` are `ModalScreen`s outside that hierarchy —
        so the attribute genuinely may be absent, and the default is the safe answer for a
        screen with no sessions list. An earlier version of this paragraph called that "a
        declared flag rather than a type check", which is the shape it disclaims: a probe with a
        silent default. It is a probe. What makes it safe is not the read but the paired
        architecture checks — `test_sessions_redraws_keep_the_cursor.py` for the cursor flag and
        `test_the_function_keys_are_one_table.py` for the other two — which fail when a screen
        grows the behaviour and forgets the declaration. That is the Stage 1 gate's lesson: a
        predicate recognising today's positions is silent about tomorrow's.

        **Never cached.** Two tmux reads per press — the gate, then the selection — are the
        price of never acting on a stale one, both `show-options`/`list-panes` against a local
        socket. (The read-side gate is what makes it two rather than one, and the hint row's
        poll pays the same pair per pane per tick.) A cache would be correct
        for exactly as long as nobody moved the cursor in the other pane, which is the whole
        thing this has to survive.

        **What DEC-007 does and does not cover, stated precisely because two docstrings in this
        stage overstated it.** The acting surface re-reads the record and re-checks
        `available_actions` at issue time, so an id naming a session whose state now forbids the
        action is refused. That is a question about *legality*, not about *chosenness*: any
        well-formed id naming a session the policy still permits passes end to end. So DEC-007
        contains a stale-and-now-invalid selection completely, and a stale-but-still-valid one
        not at all. What has to prevent the second is the publication being right, which is why
        the write side is a single serialized slot derived from the drawn cursor rather than
        three hand-placed calls.

        **The two resolvers that shell out to tmux are both guarded** — the selection read and,
        since the read-side gate landed, `_holds_console_slot` as well. Their in-process
        siblings — `highlighted_session` on both positions, `subject_session`, `_live_entry` —
        do not catch; they *guard*, querying instead of asserting, because the only thing that
        could go wrong for them is a widget not being there yet. The two that shell out can fail
        outright: a server that has gone away exits non-zero, which `AsyncTmuxRunner` raises.
        The shared reason is the one each of them records: this runs from a keypress, and an
        exception out of one exits the app. Nothing selected, and no permission to read, are the
        right answers to a console that cannot be asked.
        """
        session_value, _refusal = await self._resolve_session()
        return session_value

    async def _resolve_session(self) -> tuple[str | None, str]:
        """`selected_session`, plus the words for why there is nothing — one pass, one gate read.

        Two callers want different halves of the same work. `selected_session` wants the value.
        `action_session_key` wants the value *and*, when there is none, which of three different
        nothings it is — because "no session is selected" sent to a process that is not one of
        the console's panes would send the owner to move a cursor that was never the problem.
        Resolving twice would take the gate's tmux read twice and could answer differently
        across the two, which is the kind of disagreement this returns a pair to avoid.

        The refusal is only meaningful where the value is `None`; callers that want the value
        ignore it.

        **The read-side gate lives here**, in the third branch. `hosting_mode` classifies by
        tmux socket name, so two processes that are not console panes reach it: a plain
        `remote-agents tui` started from any shell on the console's server, and the projects
        pane after a DEC-040 exchange parks it in an agent's own window. Both would otherwise
        answer from the *real* console's selection — the exact hazard
        `SessionsScreen._publish_selection` is written to prevent on the write side — and two of
        the keys resolving through here end a session with no confirmation (DEC-018). So the
        guard on who may read the note is doing the job the confirmation prompt is not.

        The gate is asked **before** the selection, so a refused process makes no claim on the
        console at all.
        """
        screen = self.screen
        kind = _position_kind(screen)
        if kind is PositionKind.SUBJECT:
            # A screen that is about one session acts on that one, and a screen that is about
            # one it cannot name acts on nothing. Never a fall-through to the published
            # selection: F9 on session A's detail acting on session B is the same defect
            # the gate below exists for, arriving from inside the console rather than outside.
            # `getattr` on the method too, for the reason `_position_kind` reads the flags
            # that way: a screen that sets the flag without the method would otherwise raise
            # `AttributeError` straight out of a key handler.
            subject = getattr(screen, "subject_session", lambda: None)()
            return subject, "This screen names no session."
        if kind in (PositionKind.ROWS, PositionKind.CURSOR):
            # A screen carrying the row keys owns a cursor for them to act on
            # (`test_no_screen_declares_two_of_the_three_position_flags` pins that), so both
            # kinds answer from the row the cursor rests on.
            return screen.highlighted_session(), _NOTHING_SELECTED
        if not await self._holds_console_slot():
            return None, "Session keys act on the console's own panes."
        read = self.services.console_read_selection
        if read is None:
            return None, _NOTHING_SELECTED
        try:
            selected = await read()
        except Exception:
            _LOG.debug("the console selection could not be read", exc_info=True)
            return None, _NOTHING_SELECTED
        return (None if selected is None else str(selected)), _NOTHING_SELECTED

    async def _holds_console_slot(self) -> bool:
        """Whether this process is one of the console's own panes, asked now rather than once.

        `$TMUX_PANE` is fixed for the life of a pane, but *where* that pane is shown is not: an
        exchange moves it into an agent's window while this process keeps running, so an answer
        taken at start-up is wrong for exactly the case the gate exists to refuse.

        Guarded for the reason `_resolve_session`'s read is: this shells out to tmux from a
        keypress, and an exception out of a key handler exits the app. Refused is the right
        answer for a console that cannot be asked — the safe side of a question whose wrong
        answer is a stop against a session in somebody else's console.
        """
        gate = self.services.console_holds_slot
        if gate is None:
            return False
        try:
            return await gate()
        except Exception:
            _LOG.debug("the console arrangement could not be read", exc_info=True)
            return False

    async def action_cycle_session(self, step: int) -> None:
        cycle = self.services.console_cycle_session
        if cycle is None or not await self._holds_console_slot():
            return
        try:
            message = await cycle(await self.load_sessions(panes=False), step)
        except Exception as error:
            message = f"Could not switch session: {error}"
        if message:
            self.announce(message)
            if self.services.console_flash is not None:
                await self.services.console_flash(message)

    async def action_toggle_panes(self) -> None:
        toggle = self.services.console_toggle_panes
        if toggle is not None and await self._holds_console_slot():
            await toggle()

    async def action_waiting_sessions(self) -> None:
        if isinstance(self.screen, SessionsScreen) and self.screen.waiting:
            if self.services.console_present_overlay:
                previous = await self.services.console_present_overlay()
                if previous is not None:
                    self.screen.return_session = previous
            await self.screen.refresh_contents()
        else:
            self.screen.mark_excursion()
            picker = SessionsScreen(waiting=True)
            if self.services.console_present_overlay is not None:
                picker.return_session = await self.services.console_present_overlay()
            await self.push_screen(picker)

    async def action_fresh_session(self) -> None:
        screen = self.screen
        try:
            displayed = self.services.console_displayed_session
            present = self.services.console_present_overlay
            if present is not None:
                self._fresh_origin = source = await present()
            elif displayed is not None and await self._holds_console_slot():
                source = await displayed()
            else:
                source = None
            target = str(source) if source is not None else None
            if self.screen is not screen or self.busy:
                return
            if target is None:
                self.announce("Display the session you want to replace first.", severity="warning")
                return
            screen.mark_excursion()
            await self.show_detail(target, opening_action="fresh")
        except Exception as error:
            self.announce(f"Could not open Fresh session: {error}")

    async def dismiss_fresh_overlay(self) -> None:
        previous, self._fresh_origin = self._fresh_origin, None
        if previous is not None:
            await self.go_back()
            await self._restore_overlay_session(previous)

    async def replace_with_fresh(self, source: SessionRecord, confirmed: FreshOrigin) -> None:
        """Start and verify the replacement before stopping the confirmed source."""
        folder = confirmed.folder
        idle = self.services.pane_idle
        displayed = self.services.console_displayed_session
        opener = self.services.open_in_console
        focus = self.services.console_focus_session
        if idle is None or displayed is None or opener is None or focus is None:
            self.announce("Open this session in the console first.")
            return
        sessions = self.services.backend.sessions
        successor = None
        try:
            if await displayed() != source.session_id or not await idle(source.session_id):
                raise ValueError("Display the original session and finish its turn or draft first.")
            successor = await sessions.fresh_successor(
                source.session_id, folder, confirmed=confirmed
            )
            if successor.state not in (SessionState.RUNNING, SessionState.UNTRUSTED):
                raise ValueError("Replacement has not started.")
            if await sessions.fresh_folder(successor) != folder:
                raise ValueError("Replacement working folder differs.")
            refused = await opener(str(successor.session_id))
            if refused:
                raise ValueError(refused)
            if not await focus(successor.session_id):
                raise ValueError("Could not focus the replacement.")
            deadline = monotonic() + 60
            while not await idle(successor.session_id):
                if monotonic() >= deadline:
                    raise ValueError("Could not verify an empty replacement prompt.")
                await asyncio.sleep(0.25)
            if await displayed() != successor.session_id:
                raise ValueError("The displayed session changed.")
            await sessions.close_fresh_predecessor(source, successor, folder)
            self.return_to_projects()
        except Exception as error:
            pair = await self._with_names(tuple(r for r in (source, successor) if r is not None))
            message = f"Fresh session: {error} Original: {pair[0].display.rendered}."
            if successor is not None:
                message += f" Replacement: {pair[1].display.rendered}."
                if not isinstance(error, FreshCleanupRequired):
                    message += " Reopen the original and press F6 to retry."
            self.announce(message)
            if self.services.console_flash is not None:
                await self.services.console_flash(message)

    async def action_session_key(self, name: str) -> None:
        """One session-shaped F-key: what its row letter does on a row, to the selected session.

        The keys that navigate mark the position they leave, so the return is drawn as a
        return; the two stops mark nothing, because they go nowhere.

        **Posts rather than performs, and never awaits a modal here.** `perform_row_action`
        hands both stops to the receiving screen's own handler (DEC-025, DEC-068), so F9's
        question is asked on that screen's pump and F8 issues with no question at all
        (DEC-018). DEC-027: with nothing to act on the key warns on itself and goes nowhere.
        """
        if name not in SESSION_STOP_ACTIONS or self.busy:
            # An unknown name is unreachable through the derived bindings, and returns rather
            # than raises because `session_key` is a public action name: `run_action` reaches
            # here from the command palette or a test, and a `KeyError` out of an action exits
            # the app. `busy` is the row keys' own refusal, one step earlier.
            return
        screen = self.screen
        displayed = self.services.console_displayed_session
        selection = self.services.console_visible_selection
        present = self.services.console_present_overlay
        previous = None
        if name == "force" and present is not None:
            previous = await present()
            self._force_origin = previous
        hosted = displayed is not None and await self._holds_console_slot()
        if selection is not None and not hosted:
            self.announce("Use a visible console pane to stop a session.", severity="warning")
            return
        source = previous or (await displayed() if hosted else None)
        if source is not None:
            session_value, refusal = str(source), ""
        elif selection is not None:
            selected = await selection()
            session_value = str(selected) if selected else None
            refusal = "Select a visible Sessions row or display the session first."
        else:
            session_value, refusal = await self._resolve_session()
        if session_value is None:
            self.announce(refusal, severity="warning")
            if self.services.console_flash:
                await self.services.console_flash(refusal)
            return
        if self.busy or self.screen is not screen:
            # Both facts can change across the gate's tmux read -- up to two subprocess round
            # trips. The screen matters because `perform_row_action` posts to `screen`, and a
            # stale one would deliver a stop to a screen the owner has left. `busy` matters
            # because the row keys check it with *no* await between the check and the use, so
            # without re-checking here this would be the one path that can navigate while a
            # command is in flight.
            return
        await perform_row_action(name, session_value, screen=screen)

    async def dismiss_force_overlay(self) -> None:
        previous, self._force_origin = self._force_origin, None
        if previous and await self.current_record(str(previous)):
            await self._restore_overlay_session(previous)

    async def action_help(self) -> None:
        """Show Textual's keys panel, or take it down again -- F1, and `?` off an `Input`.

        A toggle rather than Textual's show-only action, because the panel takes a third of
        the width and every other key that could close it is spoken for: escape is Back, and
        at the resting position Back is inert by construction. What it lists is
        `screen.active_bindings`, which is what the footer draws from, so the F-key labels the
        table declares are the words this panel shows (DEC-007: one wording, both places).
        """
        try:
            self.screen.query_one(HelpPanel)
        except NoMatches:
            if self.services.console_present_overlay is not None:
                self._help_origin = await self.services.console_present_overlay()
            panel = HelpPanel()
            await self.screen.mount(panel)
            legend = f"Limits: {LIMITS_LEGEND}"
            if self.services.console_prefix is None:
                await panel.mount(Static(legend, markup=False), before=0)
            else:
                prefix = await self.services.console_prefix()
                await panel.mount(
                    Static(
                        f"Alt+Left  Previous session   Alt+Right  Next session\n"
                        f"{prefix}, then F2  Native provider F2\n"
                        "Sessions: i  Inspect   d  Details   r  Rename\n"
                        "F8 / F9 stop the displayed session, or the selected row on Projects.\n"
                        "Detail actions apply to the session named in the detail.\n"
                        f"{legend}",
                        markup=False,
                    ),
                    before=0,
                )
            return
        if self.services.console_present_overlay and self.services.console_displayed_session:
            if await self.services.console_displayed_session() is not None:
                self._help_origin = await self.services.console_present_overlay()
                return
        self.action_hide_help_panel()
        previous, self._help_origin = self._help_origin, None
        await self._restore_overlay_session(previous)

    async def _restore_overlay_session(self, previous: SessionId | None) -> None:
        opener = self.services.open_in_console
        displayed = self.services.console_displayed_session
        focus = self.services.console_focus_session
        if previous and opener and displayed and focus and await displayed() is None:
            refused = await opener(str(previous))
            if refused:
                self.announce(refused)
            else:
                await focus(previous)

    async def action_back_or_quit(self) -> None:
        """`q`: Back where there is somewhere to go back to, quit at the resting position.

        Two acts under one key because that is how every pager and htop read it -- `q` leaves
        the thing you are looking at, and at the root the thing you are looking at is the app.
        Quit is F10's own `action_quit`, warning and arming included, so `q` at the root with
        work at risk would warn first; in practice work at risk means an `Input` holds the
        keyboard, and there `q` is text (`check_action` above).
        """
        if len(self.screen_stack) > 1:
            await self.action_back()
            return
        await self.action_quit()

    def action_command_palette(self) -> None:
        """Open the shared palette with protection against queued dismissal."""
        if self.use_command_palette and not NavigationPalette.is_open(self):
            self.push_screen(NavigationPalette(id="--command-palette"))

    def action_bare_palette(self) -> None:
        """`:`: Textual's palette under a bare key, refused inside an `Input` like `?` and `q`.

        Its own action rather than `command_palette`'s, for the reason `bare_help` is not
        `help`: `ctrl+p` shares that action and must keep working from inside the filter,
        and `check_action` is asked about an action, never about the key that named it.
        """
        self.action_command_palette()

    async def action_bare_help(self) -> None:
        """`?`: the help key where no `Input` is focused; `check_action` refuses it elsewhere."""
        await self.action_help()

    def action_projects_home(self) -> None:
        """Unwind to the resting position from wherever the owner is -- F12.

        The busy guard is `action_back`'s: a command in flight owns the position. The refusal
        while typed work is at risk lives in `check_action`, where the flow jumps keep theirs.
        """
        if self.busy:
            return
        self.return_to_projects()

    async def show_sessions(self) -> None:
        screen = self.screen
        if isinstance(screen, SessionListingScreen):
            # `keep_cursor=True`: pressed here, `ctrl+s` means "re-read this list", not
            # "navigate to it" — the screen is already the one it names. Re-reading and
            # re-choosing are different acts, and this list's row is the handle on two
            # unconfirmed stops (DEC-052, DEC-062), so a reload that rests the cursor on row 0
            # turns `ctrl+s` then `s` into a stop against a session the owner never selected.
            #
            # This is the **sixth** redraw exit of the class `on_reveal` enumerates, and it was
            # missed by the fifth's sweep: that sweep grepped `self.reload(` across two screen
            # modules, and this call is `screen.reload()` in a third file. The class was named
            # right and enumerated too narrowly, which is precisely what a sweep exists to
            # prevent — so `test_sessions_redraws_keep_the_cursor.py` now parses every module
            # under `adapters/tui` rather than the two that happened to be in scope.
            await screen.reload(keep_cursor=True)
            return
        await self.switch_flow(SessionsScreen())

    async def show_settings(self, *, at_row: str | None = None) -> None:
        """Open -- or leave alone -- the Settings position.

        **Pushed rather than switched**, unlike the three flow jumps `switch_flow` serves: those
        are jumps *between* flows and unwind the stack so that entering the sessions view from
        three levels into the launch wizard returns where it always did. Settings is a detour
        from wherever the owner was, and the thing they want from escape is the position they
        pressed the key on -- which is what a push gives and an unwind takes away.

        Re-entering while it is already showing is a no-op rather than a second push, for the
        reason `show_detail` redraws instead of pushing: a key pressed twice would otherwise
        grow the stack by one screen every time, and the owner would need two escapes to leave
        a position they visited once. Nothing is re-read here -- `ctrl+r` is the key that means
        that, and this screen declares `can_refresh`.

        `at_row` is the row the cursor first rests on, for a key that leads to one row.
        """
        if isinstance(self.screen, SettingsScreen):
            return
        await self.push_screen(SettingsScreen(at_row=at_row))

    async def show_detail(self, session_value: str, opening_action: str | None = None) -> None:
        """Open — or redraw — the detail for one session, optionally performing one action.

        Redrawing rather than pushing when the same detail is already on screen is what keeps
        a stop, a confirmation abort, or a remote-control change from growing the stack by one
        screen every time the owner uses it.

        `opening_action` is what the sessions pane's per-action keys carry — the keys that
        **open** something (`a`, `i`, `r`) and the Remote Control direction. The three that end
        a session stopped passing through here when they moved onto the list; the field is
        narrower than it was rather than unused, and `test_no_stop_key_opens_a_detail` is what
        keeps it so. On the redraw path
        it is dispatched explicitly, because that path does not re-mount the screen and so
        never reaches `populate` — a key pressed on a detail already showing must still do
        what it says. It is passed through `choose` there for the same reason `populate` does:
        one chain, with all of its guards.
        """
        screen = self.screen
        if isinstance(screen, SessionDetailScreen) and screen.session_value == session_value:
            await screen.render_detail()
            if opening_action is not None:
                # Posted, not awaited, so this path is byte-for-byte the mount path's:
                # both reach `dispatch_opening` from `on_opening_action`, a screen handler on
                # the screen's own pump -- which is where a pressed row reaches `choose` from
                # too, and is what DEC-025 requires. Awaiting it here instead ran the
                # confirmation from whatever coroutine happened to call `show_detail`, which
                # is a second way to raise a modal and hung outright when that caller was not
                # the pump.
                screen.post_message(OpeningAction(opening_action))
            return
        await self.push_screen(SessionDetailScreen(session_value, opening_action))

    # Resume ---------------------------------------------------------------------

    async def action_resume(self) -> None:
        """Back to the projects, if this host wired a conversation service at all: an earlier
        session is resumed from its project's own screen."""
        if self.busy or not self.offers("resume") or self._services.backend.conversations is None:
            return
        self.return_to_projects()
        # Said because on the projects themselves nothing else would change.
        self.announce("Choose a project to see its earlier sessions.", severity="information")

    async def issue_resume(
        self,
        screen: ChoiceScreen,
        project: CatalogProject,
        profile: str,
        resolved: ResolvedConversation,
    ) -> None:
        """Start the resumed session, and hand back the attach command if it is ready.

        On the app rather than on the confirm screen for the same reason `launch` is: it ends
        in `self.exit(...)`, which is the app's to do. What stays with the screen is where a
        failure leaves the cursor, so the message is rendered onto `screen`.
        """
        self._busy = True
        try:
            async with screen.awaiting("Resuming the conversation…"):
                outcome = await self._services.backend.sessions.resume(
                    ResumeCommand(
                        ProjectId(project.opaque_id),
                        ProfileId(profile),
                        resolved,
                        _idempotency_key(),
                    )
                )
            # `outcome.created` says whether this call started anything, which the record
            # cannot: an already-bound RUNNING session and a fresh resume are the same state.
            # This surface does not branch on it, and that is deliberate rather than an
            # oversight — it *attaches*, and attaching to the session a conversation is
            # already bound to is the right destination either way. The bot needs the bit
            # because it prints a sentence, and printing "Session resumed" over a session it
            # had not touched was the defect. Recorded here so the asymmetry reads as a
            # decision the next person can check rather than as one surface being behind.
            record = outcome.record
            if outcome.pane_unavailable:
                await screen.redraw_after_failure()
                screen.set_status(RESUME_PANE_UNAVAILABLE_MESSAGE, severity="warning")
                screen.announce(RESUME_PANE_UNAVAILABLE_MESSAGE, severity="warning")
                return
            folder_unavailable = outcome.created and outcome.folder_unavailable
            worktree_removed = outcome.created and outcome.worktree_removed
            server_hold = outcome.server_hold if outcome.created else None
        except CodexRemoteControlBusy:
            # Refused before anything was recorded (BL-037); the conversation is untouched.
            await screen.redraw_after_failure()
            screen.set_status("Nothing was started. Resume again in a moment.")
            screen.announce("Codex Remote Control is changing on this machine.")
            return
        except Exception as error:
            _LOG.exception("resume failed")
            await screen.redraw_after_failure()
            screen.set_status("Nothing was started.")
            screen.announce(f"The conversation was not resumed: {error}")
            return
        else:
            if record.state is SessionState.FAILED and folder_unavailable:
                await screen.redraw_after_failure()
                screen.set_status("Nothing was started.")
                screen.announce(FOLDER_UNAVAILABLE_SENTENCE)
                return
            if record.state is SessionState.FAILED and worktree_removed:
                # Refused before any pane existed: no attach command, nothing to reach (BL-116).
                await screen.redraw_after_failure()
                screen.set_status("Nothing was started.")
                screen.announce(WORKTREE_REMOVED_SENTENCE)
                return
            if record.state is SessionState.FAILED and server_hold is not None:
                await screen.redraw_after_failure()
                screen.set_status("Nothing was started.")
                screen.announce(SERVER_HOLD_SENTENCES[server_hold])
                return
            if record.state is SessionState.FAILED:
                # The command stays in the status line and the explanation goes to the toast,
                # which is the split this whole task turns on applied to its hardest case: the
                # owner has to be able to *copy* the attach command, and a toast expires. What
                # they need to keep is the artifact; what they need to be told once is why they
                # are being handed it.
                #
                # **Inside the guard, and it was not until `redraw_after_failure` became a
                # hook.** This branch used to sit after the `finally`, which was harmless while
                # the redraw was a synchronous `show_choices` call — there was no yield point
                # for anything to interleave at, whatever `_busy` said. The hook can now do
                # real work: `SessionsScreen`'s override re-reads the store. No caller passes a
                # listing screen here today, so nothing was broken — but "nothing can
                # interleave" would have been true by an accident of which screen types reach
                # this method rather than by anything the code enforces, and `stop` guards its
                # own equivalent branch for exactly this reason and says so. Found by the Stage
                # 2 Tier-1 re-review.
                await screen.redraw_after_failure()
                screen.set_status(
                    f"Attach with: {' '.join(self._services.attach_argv(str(record.session_id)))}"
                )
                screen.announce(
                    "The resumed session did not become ready, but its pane may still exist. "
                    "The command below reaches it."
                )
                return
        finally:
            self._busy = False
        # Outside the guard, unchanged: this exits the app, and `_leave` sets `_leaving`
        # which `busy` reads for the rest of the process's life.
        await self._open_or_leave(str(record.session_id))

    # The mutating path ------------------------------------------------------------
    #
    # The two confirmations are modals in `screens/confirm.py`, answered through
    # `ask_to_confirm` before either of these is called at all. What is left here is the part
    # that talks to the service: re-read, re-check, issue once, and refresh whatever screen
    # asked. The re-read is *not* redundant with the modal — it is DEC-007's fourth
    # mitigation, and the window it covers is precisely the one the modal opens, since the
    # owner may deliberate for as long as they like while the other writer moves the session
    # on underneath them.
    #
    # **Every branch where that re-read disagrees with the rows redraws before returning**, and
    # all eight of them go through `ChoiceScreen.refuse` rather than saying so individually. A
    # re-read that finds the session gone, or in a state the policy no longer offers this action
    # for, has established that the rows in front of the owner are wrong — they were built from
    # the earlier read. Reporting and returning left them there, still offering a stop for a
    # session that had ended. Found as a class after a Tier-1 review named two of the branches,
    # and extracted after the stage's Tier-2 review found the repair written out by hand at
    # every one of them.

    async def set_remote_control(
        self,
        session_value: str,
        desired: RemoteControlState,
        screen: ChoiceScreen,
        found: tuple[RemoteControlState, RemoteControlState | None] | None = None,
    ) -> None:
        """Change one session's control mode, after re-reading and re-checking the policy.

        `found` is what the press went on -- the live reading and the saved state -- so the
        result can say it (`remote_control_result`); the press asks nothing first (DEC-169).

        This *used* to open without `if self.busy: return`, and the docstring here explained
        why: what refused a
        second concurrent change was `ChoiceScreen.on_option_list_option_selected`, which drops
        a row selection while the surface is busy, so the refusal happened before this was
        ever called. It then said, of the single caller that arrangement depended on, that "a
        second caller reaching this directly would not be refused here, which is the thing to
        check before adding one."

        Stage 4 added exactly that second caller. `SessionDetailScreen.dispatch_opening`
        repeats the busy check, which closes it — but a rule that every *entry* must remember
        is a rule a third entry can forget, and the note above was already the record of
        someone foreseeing that and it happening anyway. So the guard moved to where the
        command is issued, which is the one place no caller can route around, and this is now
        symmetric with `stop`.

        Safe to add precisely because `confirm_remote_control` calls this *outside* its own
        `holding_the_guard()` block — the same shape `confirm_force` uses for `stop`, and the
        reason `stop` could always afford this guard.
        """
        if self.busy:
            return
        self._busy = True
        try:
            record = await self.current_record(session_value)
            if record is None:
                await screen.refuse()
                return
            if not remote_control_available(record):
                await screen.refuse("Remote Control is no longer available for this session.")
                return
            async with screen.awaiting(f"Setting Remote Control to {desired.value}…"):
                state = await self._services.backend.sessions.set_remote_control(
                    RemoteControlCommand(record.session_id, desired, _idempotency_key())
                )
        except RemoteControlRefused as refused:
            # Not a failure: the pane was left as it was and says why (BL-109). Re-read first,
            # as on success, so the line is not overwritten by the detail's own status.
            await screen.after_command()
            screen.set_status(remote_control_refusal(refused))
            return
        except Exception as error:
            _LOG.exception("remote control failed")
            # Same reason as the failed stop: do not leave the cursor resting on the
            # button that just failed, or a second enter re-issues it as a blind retry. The
            # hook writes the status too, so this no longer states it — a second `set_status`
            # here would overwrite whatever the screen decided was true of its own position.
            await screen.redraw_after_failure()
            screen.announce(f"Remote Control was not changed: {error}")
            return
        else:
            # Inside the guard on purpose, as in `stop`: nothing else may run until the
            # result is on screen, and this awaits a re-read.
            await screen.after_command()
            # Reported onto `screen`, which is the session detail — the confirmation was a
            # modal and was dismissed by the answer, so there is no dialog left on the stack
            # for this to land on by mistake. This line used to read `self.body` with a
            # comment explaining that `screen` was the popped confirmation and `self.body`
            # the detail beneath it. That distinction was real when the confirmation was a
            # pushed screen and is gone now: both expressions resolve to the same detail, and
            # naming it once is what stops the next reader from looking for the dialog.
            #
            # The order matters and survives the change: `after_command` re-reads the detail,
            # which rewrites the status from the store, so this has to come after it or the
            # new control mode would be painted and then immediately overwritten.
            #
            # The session's own name is dropped from this line because the header carries it
            # now — that is what the breadcrumb is for, and repeating it here is what made
            # this a two-line message in a one-line region.
            screen.set_status(
                f"Remote Control: {state.value}"
                if found is None
                else remote_control_result(*found, state)
            )
        finally:
            self._busy = False

    async def ask_for_host_direction(
        self,
        spec: HostRemoteControlSpec,
        directions: tuple[RemoteControlState, ...],
        explanation: str = "",
    ) -> RemoteControlState | None:
        """Ask which direction, where the policy offered more than one.

        Beside `ask_to_confirm` and awaited the same way, because it has the same hazard:
        the caller is a screen handler on its own pump (DEC-068), never a binding body.

        **Through `_ask`, as its OpenCode sibling is.** A bare `push_screen_wait` here drew
        the chooser and then raised `NoActiveWorker` (a handler is not a worker), so the row
        the owner chose acted on nothing. A cancelled worker is no choice.
        """
        try:
            return await self._ask(
                HostRemoteControlDirectionModal(spec, directions, explanation)
            ).wait()
        except WorkerCancelled:
            return None
        except WorkerFailed as failure:
            raise failure.error from None

    async def ask_for_opencode_pairing_action(
        self, reading: PairingReading, proposals: tuple[PairingProposal, ...]
    ) -> PairingAction | None:
        """Ask which OpenCode pairing action; the chosen one acts with no question (DEC-169)."""
        try:
            return await self._ask(OpenCodePairingActionModal(reading, proposals)).wait()
        except WorkerCancelled:
            return None
        except WorkerFailed as failure:
            raise failure.error from None

    async def show_opencode_pairing_link(self, link: PairingLink, *, remote: bool) -> None:
        """Show one OpenCode pairing link in an ephemeral modal and forget it on dismissal."""
        try:
            await self._ask(OpenCodePairingLinkModal(link, remote=remote)).wait()
        except WorkerCancelled:
            return
        except WorkerFailed as failure:
            raise failure.error from None

    async def pair_host_remote_control(
        self, profile_id: ProfileId, screen: DashboardScreen
    ) -> None:
        """Mint one pairing code for one owner press and put it on screen once.

        **The code never leaves this method except onto the modal.** It is not announced (an
        announcement lands in a feedback log the surface keeps), not logged, not returned,
        and not held anywhere after the modal is dismissed -- which is what DEC-013 asks for
        and what `PairingCode`'s own refusal to print itself backs up from underneath.

        A fresh idempotency key per press, minted here for the same reason the toggle's is:
        a failed mint burns its key, and two presses sharing one would have the second
        refused as "already handled" for a code that was never produced.

        This one **raises rather than answering with a reading**, unlike `set_state`: there is
        no honest empty `PairingCode`, so a failure has to be told rather than rendered. The
        message deliberately does not carry the provider's text -- a mint that failed after
        the relay produced a code would otherwise put it in a feedback line.
        """
        control = self._services.backend.host_remote_controls.get(profile_id)
        if control is None or self.busy:
            return
        title = control.spec.title
        self.set_busy(True)
        try:
            async with screen.awaiting(f"Minting a {title} pairing code…"):
                code = await control.pair(PairCommand(_idempotency_key()))
        except Exception as error:
            # The TYPE, never the exception. `_LOG.exception` attaches `exc_info`, and a
            # formatted record appends the traceback -- which ends in `str(exception)`.
            # Verified rather than assumed: logging `RuntimeError("... ZZZZ-9999")` this way
            # puts the code in the handler's output while `record.getMessage()` stays clean,
            # which is exactly the shape a test asserting on the message alone would miss.
            # A mint can fail *after* the relay produced a live code, so this is the one log
            # site in the surface where a provider exception could carry a working secret.
            _LOG.error("a pairing code could not be minted: %s", type(error).__name__)
            # Not "nothing changed": `pair` can fail *after* the relay has already produced a
            # live code, which this process then never rendered and cannot revoke. Telling
            # the owner nothing happened would be the one sentence they could act wrongly on.
            screen.announce(
                f"No {title} pairing code reached you. If one was minted "
                "before the failure it expires on its own; the machine's setting is unchanged."
            )
            return
        finally:
            self.set_busy(False)
        # Through `_ask`, for the reason `ask_for_host_direction` gives: a bare
        # `push_screen_wait` drew the code and then raised out of the handler.
        try:
            await self._ask(HostPairingCodeModal(code, title)).wait()
        except WorkerCancelled:
            return
        except WorkerFailed as failure:
            raise failure.error from None

    async def answer_host_phones(self, profile_id: ProfileId, screen: SettingsScreen) -> None:
        """Show the phones that ask to pair, and answer the one the owner picks.

        A code goes onto the dialog only, never into an announcement or a log. The busy guard is
        held throughout, as for a switch: the look and the answer both use the agent's panel."""
        control = self._services.backend.host_remote_controls.get(profile_id)
        if control is None or self.busy:
            return
        self.set_busy(True)
        try:
            async with screen.awaiting(f"{control.spec.title}: looking for phones…"):
                look = await control.waiting_phones()
            if not look.requests:
                screen.announce(look.problem or no_phones(control.spec))
                return
            try:
                picked = await self._ask(HostPhonesModal(look, control.spec.requests_title)).wait()
            except WorkerCancelled:
                return
            if picked is None:
                return
            request, approve = picked
            async with screen.awaiting(f"{control.spec.title}: answering the phone…"):
                answer = await control.answer_phone(
                    PhoneAnswerCommand(request, approve, _idempotency_key())
                )
            said = f"{phone_answer_word(approve, answer)}: {answer.device}. {answer.why or ''}"
            screen.announce(said.strip(), severity="information" if answer.done else "warning")
        except Exception as error:
            # The type only, as in `pair_host_remote_control`: the code may be in the message.
            _LOG.error("a phone could not be answered: %s", type(error).__name__)
            screen.announce("The phone could not be answered. Check the agent's own panel.")
        finally:
            self.set_busy(False)

    async def set_host_remote_control(
        self,
        profile_id: ProfileId,
        desired: RemoteControlState,
        screen: DashboardScreen | SettingsScreen,
    ) -> None:
        """Flip one agent's switch of **this machine** once, for one owner press.

        **Two positions are named and one reaches this**, and neither owns the command: the
        Settings screen's row for that agent presses it, and the dashboard's `h` key opens that row
        rather than acting, since the row is where what each direction costs is drawn before
        the press (DEC-169). The annotation keeps naming both rather than being loosened to
        `ChoiceScreen`: what they have in common is not "being a screen" but declaring
        `show_host_remote_control` -- the one write path for a reading neither read itself.

        The sibling above re-reads a record and re-checks a policy against it. There is no
        record here — the subject is the host — so what stands in for that mitigation is the
        re-read `press_host_remote_control` makes immediately before acting, and the
        service's own fail-closed contract underneath: a boundary that will not answer comes
        back as a *reading* rather than as a traceback, so a failed toggle still leaves the
        line saying something true.

        **A fresh idempotency key per press, minted here rather than carried in.** A press
        that ends in an UNREACHABLE reading has still burned its key — `set_state`'s docstring
        says so — and a key reused across two presses would have the second refused as
        "already handled" for something that demonstrably did not happen. Reachable once per
        press (DEC-169: no question stands before it), and the busy guard below is what makes
        "one command per deliberate press" a property rather than a hope.

        The busy guard is taken here rather than at the caller, for the reason
        `set_remote_control`'s docstring records paying for twice: a rule every *entry* has to
        remember is a rule a later entry forgets, so it lives at the one place the command is
        issued.
        """
        control = self._services.backend.host_remote_controls.get(profile_id)
        if control is None or self.busy:
            return
        title = control.spec.title
        self.set_busy(True)
        try:
            async with screen.awaiting(f"Setting {title} to {desired.value}…"):
                status = await control.set_state(
                    HostRemoteControlCommand(desired, _idempotency_key())
                )
        except CodexRemoteControlBusy:
            # A Codex session was still starting for the whole wait (BL-037). Nothing was run.
            screen.announce(
                f"{title} was not changed: a Codex session is still "
                "starting. Try again in a moment."
            )
            return
        except Exception as error:
            _LOG.exception("this host's Remote Control could not be changed")
            if isinstance(screen, SettingsScreen):
                screen.mark_host_remote_control_unconfirmed(profile_id)
            screen.announce(f"{title} could not be confirmed: {error}")
            return
        else:
            # Redrawn from the answer rather than from a re-read: `set_state` returns the
            # reading the daemon reports *after* the change, so asking again would be a second
            # round trip that could only disagree with the one just made.
            screen.show_host_remote_control(profile_id, status)
        finally:
            self.set_busy(False)

    async def stop(self, action: str, session_value: str, screen: ChoiceScreen) -> None:
        """Issue one stop, after re-reading the record and re-checking the policy.

        The policy is consulted again here rather than trusted from the rendered entry: the
        session may have moved on since the list was drawn, and an action that was legal
        then can be illegal now. The service would refuse it anyway — this keeps the owner
        from seeing an exception instead of an explanation. This re-read-and-recheck is
        DEC-007's fourth mitigation and it is why a stale row cannot issue a stale command.

        `screen` is whichever position asked. Since the confirmation became a modal dismissed by
        the answer, no confirmation screen is ever still on the stack by the time this runs.

        **There are three kinds of caller now, and the third is why nothing below writes to the
        screen directly.** `s`, `c` and `f` are issued from the session detail, from the
        sessions *list* (ask 6), and — since the Alt layer — from **any console pane**, whose
        rows have nothing to do with the session being stopped. So "a failure reports where the
        owner is looking" is no longer unconditional: re-reading the projects pane is not a
        refresh but destruction, because its `on_reveal` clears the filter the owner typed.

        Every call this method makes on `screen` therefore goes through the seam rather than
        acting: `refuse_stop`, `after_stop`, `redraw_after_stop_failure` and
        `report_stop_result` each act only where `shows_the_acted_session` is true, and
        `announce` is left alone because a toast belongs to the surface rather than to the
        position. **`redraw_after_failure` is deliberately not among them** — it is the base
        redraw that collapses a listing to a lone `Back`, right for a screen describing one
        record and destructive on a catalogue, and `redraw_after_stop_failure` is the routed
        wrapper that decides whether it is reached at all.
        """
        if self.busy:
            return
        self._busy = True
        try:
            try:
                expected = SessionId.parse(session_value)
            except ValueError:
                # `current_record` used to answer this case by simply matching nothing, and
                # the refusal below is the same one it produced. Kept explicit because the
                # shared use case takes a parsed id, so an unparseable value would otherwise
                # raise into the handler underneath and report "did not complete" over a
                # session that was never identified — a different sentence for the same
                # nothing-happened.
                await screen.refuse_stop()
                return
            # Two calls rather than one, because the spinner belongs around the dispatch and
            # not around the re-read: `awaiting` covers the rows and rewrites the status line,
            # and its own docstring scopes it to "the part where something outside this
            # process has been asked and has not replied". `execute_stop` is exactly these
            # two, and the bot uses it because it has nothing to do in between.
            resolution = await resolve_stop(
                action, expected, read_record=lambda: self.current_record(session_value)
            )
            record = resolution.record
            if record is None:
                await screen.refuse_stop()
                return
            if resolution.refusal is not None:
                # Every refusal that reaches here with a record is a policy refusal, and this
                # sentence is written for that one. `IDENTITY` would be the wrong sentence —
                # the action did not become unavailable, a different record came back than
                # the one asked about — and it is unreachable rather than handled: this
                # surface passes no `profile_id`, and `current_record` only ever returns a
                # record whose id already equals `session_value`, which `expected` parsed
                # from. **Loosening `current_record`'s matching, or passing a `profile_id`
                # here, makes it reachable and this line wrong**, which is the whole reason
                # the assumption is written down rather than left implicit across two files.
                await screen.refuse_stop(
                    f"{_ACTION_LABELS[action]} is no longer available for this session. "
                    f"{explain_state(record.state, record.orphan_provenance)}"
                )
                return
            if self.services.console_flash:
                await self.services.console_flash(
                    f"{_ACTION_LABELS[action]}: {record.display.rendered}"
                )
            async with screen.awaiting(f"{_ACTION_LABELS[action]}…"):
                outcome = await dispatch_stop(
                    resolution,
                    sessions=self._services.backend.sessions,
                    rollovers=self._services.backend.rollovers,
                )
            failure = outcome.failure
            # Said beside the result, whatever the stop did (R10, `ROLLOVER_CANCELLED`).
            also = f" {ROLLOVER_CANCELLED}" if outcome.rollover_cancelled else ""
        except Exception as error:
            _LOG.exception("stop failed")
            # Move the cursor off the confirm button before reporting. A failed force
            # leaves the owner resting on "Yes, force stop it", so without this a second
            # enter re-issues the kill as a retry nobody deliberately chose.
            # The redraw *and* the sentence are the screen's, because the right one differs by
            # position — see `ChoiceScreen.redraw_after_failure`. The toast is not: what failed
            # and what to do about it is the same on every screen.
            await screen.redraw_after_stop_failure()
            screen.announce(
                f"{_ACTION_LABELS[action]} did not complete: {error} "
                "The session was left as it is; retry if you still want to."
            )
            return
        else:
            # Inside the guard on purpose. `_busy` means "no other action may run until this
            # one's result is on screen", and both branches await a re-read, so releasing
            # first would leave a window where the command has landed but the rows still
            # describe the session as it was.
            await screen.after_stop()
            if failure is None:
                # Said at all, because the bot has always said it and this surface never did.
                # A graceful stop that works ends the session. On the detail the redraw then
                # says "That session is no longer available." — true, and identical to what the
                # owner would see if the stop had never been issued. On the list the row simply
                # leaves and the cursor rests on nothing, which is why this sentence is said at
                # all rather than left to the redraw to imply. Telegram sends
                # "Stopped <session>"; DEC-007 wants the two to agree about what a stop did,
                # and agreeing about the failures while disagreeing about the successes is
                # half of a shared vocabulary. Found by the Stage 2 gate evaluator.
                screen.announce(
                    f"{_ACTION_LABELS[action]}: the session has ended.{also}",
                    severity="information",
                )
            if failure is not None:
                # After the re-read, not before it, for the reason `set_remote_control` gives:
                # `after_command` rewrites the status from the store, so a result painted
                # first is immediately overwritten by it.
                #
                # And the re-read is what makes this necessary rather than merely useful. A
                # graceful stop that did not take effect leaves the session RUNNING, so the
                # refreshed detail says "State: running. The agent is running." — true, and
                # indistinguishable from the same screen before the stop was ever asked for.
                # That sentence *is* BL-008: the surface had no way to say that something was
                # attempted and did not happen.
                #
                # **Force gets a different opening, because "did not take effect" would be
                # false for it (DEC-017).** A force that found no pane still ends the
                # session and still clears the row — that is the decision, taken because a row
                # the owner cannot clear is worse than an over-confident message. So the stop
                # very much took effect on the record; what it did not do is the kill it used
                # to claim. Reporting it as a failed stop would trade one wrong claim for
                # another, and would tell the owner to retry something that already happened.
                opening = (
                    f"{_ACTION_LABELS[action]}: the session has ended."
                    if action == FORCE or failure.ended
                    else f"{_ACTION_LABELS[action]} did not take effect."
                )
                screen.report_stop_result(f"{opening} {failure.summary}{also}")
                # The summary opens the notification too, rather than the remedy alone. A
                # toast is read on its own and gone a few seconds later, so one that starts
                # mid-explanation asks the owner to have been looking at the status line at
                # the right moment. The overlap between the two is the point, not an oversight.
                screen.announce(f"{failure.summary} {failure.remedy}")
        finally:
            self._busy = False

    # Store reads screens share ---------------------------------------------------

    def report_store_failure(self, error: Exception, screen: ChoiceScreen | None = None) -> None:
        """Report a failed store or terminal read onto the screen that asked, or nowhere.

        Every read this surface makes can fail: the store has a second writer, and a
        recovery surface is used precisely when things are already broken. Losing the app
        to an exception is the one outcome that leaves the owner with nothing.

        `screen` is the position whose read failed, and it is reported onto **only if it is
        still the one showing**. Without that check this rendered onto whatever was on top:
        a read that failed after the asking screen had been left replaced the *project
        list's* rows with a lone "Back" and told the owner to "press escape to return to the
        project list" — at the project list, where escape is inert. Every screen in this
        package already guards its own renders with `showing` for exactly this reason; this
        was the one render path that reached around it, and it is the path that runs when
        things are already going wrong.

        Reporting nowhere is the right outcome when the asker has been left: the message
        describes a read the owner is no longer waiting on, the log line above is the durable
        record, and the position they *are* looking at re-reads on its own terms.

        **There are two gates, not one.** The second is `shows_the_acted_session`: every word
        below is about the *sessions* store, so a position that shows no sessions — the
        projects, limits and feed panes, which the layer's own re-read reaches (DEC-007) — gets
        the toast and keeps its rows and its status line. The failure is never silent; what it
        is not allowed to do is rewrite a listing it is not about.
        """
        self._refresh_error = f"Refresh failed: {error}"
        _LOG.exception("session read failed", exc_info=error)
        target = screen if screen is not None else self.body
        if target is None or not target.showing:
            return
        # The Back row is offered only where backing out is a thing that happens. On a screen
        # that is its own process's resting position — every console pane — `go_back` refuses
        # to pop, so the row is a key that does nothing, drawn at the moment the owner most
        # needs the screen to be honest.
        # Through the position's own hook, never `show_choices` from here. An earlier version
        # of this call did fill the screen directly and argued it was "safe by accident,
        # because both rows are `\x00`-prefixed and `highlighted_session()` filters them" —
        # which is true of the screen's own keys and **false** of the console selection this
        # stage publishes. A fill from a third module bypasses every rule the position enforces
        # about its own fills, and on the sessions positions the rule is that a fill publishes
        # the cursor it produced. This was the fifth cursor-changing path found outside the
        # funnel; the hook is what stops there being a sixth.
        # **On the seam too, and for the same reason as the rest of the stop callbacks.** Every
        # word below is about the *sessions* store, so on a position that shows no sessions --
        # the projects, limits and feed panes, reached here by the layer's re-read (DEC-007) --
        # replacing the rows with a lone `Back` and writing "The managed sessions could not be
        # read" describes something that position does not show and destroys what it does. The
        # toast still fires, so the failure is never silent; what it is not allowed to do is
        # rewrite a listing it is not about.
        if not target.shows_the_acted_session:
            target.announce(f"The managed sessions could not be read: {error}")
            return
        target.draw_failure_rows(((_BACK, "Back"),) if len(self.screen_stack) > 1 else ())
        # **The status states the failure, it does not merely point at the exit.** It read
        # "Press escape to return to the project list." — a sentence that reports nothing —
        # while the *why* went to a toast that expires after 20 seconds. A gate evaluator
        # drove this and found that once the toast had gone, an unreadable store was
        # distinguishable from an ordinary empty list only by the *absence* of the empty-state
        # row. The two better-behaved paths in this surface already do it this way: a launch
        # that produced nothing leaves "Nothing was started." on screen.
        #
        # The severity is honest here for the same reason it is refused on a bare navigation
        # instruction: these words name the condition, so an owner under NO_COLOR reads it
        # from the sentence and the colour only makes it quicker to find.
        route = target.read_failure_route
        target.set_status(
            f"The managed sessions could not be read. {route}",
            severity="error",
        )
        target.announce(f"The managed sessions could not be read: {error}")

    async def remote_control_state(self, session_id) -> RemoteControlState:
        """What this session's pane says about Remote Control, read now and typing nothing.

        Beside `current_record` because it is the other thing a confirmation needs and the
        store cannot answer it: the record carries the last *observed* state, which is as old
        as the last toggle, while this asks the pane. A confirmation built from the record
        would name a direction for a pane the owner may have changed from inside Claude.

        No refresh and no readiness pass, for `current_record`'s reason: this is one capture
        of one pane, taken between a keypress and a question.
        """
        return await self._services.backend.sessions.remote_control_state(session_id)

    async def current_record(self, session_value: str) -> SessionRecord | None:
        """Re-read one session from the store, without refreshing readiness.

        The re-read is what detects a session stopped by the other writer while this list
        was on screen. The *refresh* is deliberately not repeated: it rescans every record
        and runs a tmux capture per FAILED or UNTRUSTED session, so repeating it on each navigation
        would make opening a detail and copying its attach command cost three full passes.
        The bot refreshes once per list open for the same reason.
        """
        for record in await self.read_sessions():
            if str(record.session_id) == session_value:
                return record
        return None

    async def _with_names(self, records: tuple[SessionRecord, ...]) -> tuple[SessionRecord, ...]:
        """Join this surface's catalogue onto the records, by the shared rule.

        **Here rather than in the three renders that show a row, and that is the whole of
        this task's deviation from the plan's `Scope:` line.** The plan named
        `SessionsScreen._draw_listing`, `DashboardScreen._reload_sessions_pane` and
        `SessionDetailScreen.render_detail` -- three sites, and it noted that the first of
        them has two branches which "must name identically". They do not have to, because
        they no longer decide: both reads this surface performs pass through here, so a
        render cannot draw an unnamed record without first getting one from somewhere that
        does not exist. Three call sites that must agree, replaced by one they all read from,
        is the same argument Task 1.1 made one layer up -- applying it here and not there
        would have been holding the argument and declining to use it.

        The rule itself is `application/session_views.with_project_names`; what is this
        surface's own is which catalogue, and that is `self._catalogue` -- the local
        catalogue, refreshed by `reload_catalogue`.

        **Async, because a snapshot that cannot name a project is a fact this method is the
        first to know.** It is the funnel every named read passes through, so it is the one
        place that sees an id the catalogue has no entry for -- and making the two callers
        check for themselves would be the pair of must-agree call sites the paragraph above
        exists to celebrate having removed. `_close_catalogue_gap` carries the account of
        what it does about it.
        """
        await self._close_catalogue_gap(records)
        return with_project_names(records, self._catalogue)

    async def _close_catalogue_gap(self, records: tuple[SessionRecord, ...]) -> None:
        """Re-read the catalogue when a session names a project this snapshot never had.

        **The defect this closes is a pane that can never recover.** `self._catalogue` is a
        snapshot taken when the process started, and the console is four processes: the
        projects pane refreshes it on every launch, resume and add-project flow, while the
        sessions, limits and feed panes offer no flow at all and so held a catalogue frozen
        for the life of the process. Register a project, launch into it, and its sessions
        render as the raw 24-character opaque id for days -- which is what the owner saw, and
        which no key on that pane could fix, because nothing on it called `reload_catalogue`.

        **Driven by the gap rather than by a timer**, and the distinction is the cost
        argument. Refreshing on a schedule would walk the development root and re-read the
        registry on every pane forever to catch something that happens when a project is
        added. Refreshing when a record names an id the catalogue lacks does the read exactly
        when a read could help -- and the ordinary case, where every project is known, pays a
        set difference over a listing already in hand.

        **The retry bound is for the case that never resolves.** A session outlives the
        deregistration or deletion of its project (`_with_project_name` documents that as one
        of its three declines), so a gap can be permanent and re-reading would then be per
        repaint. Marking such ids unresolvable instead would be the wrong trade in the other
        direction: registering the missing project is a thing the owner may do next, and a
        permanent mark would hide it until the next restart -- the defect again, wearing the
        fix's clothes. A time bound keeps both bounded and neither hidden.

        The gap test and the bound are both `application/session_views`', shared with the bot,
        which has the same stale-snapshot hole on its own sessions list. What stays this
        surface's is the re-read -- `reload_catalogue` applies the owner's chosen order --
        which is the DEC-043 split the shared rule was extracted along.

        Failure is silent by design: `reload_catalogue` already logs and reports a bool, and
        the caller of a *name* has nothing useful to say about a registry read. The rows draw
        under the opaque id, which is unreadable and correct, exactly as they did before.
        """
        if not unnamed_projects(records, self._catalogue):
            # Cleared rather than left standing, so a project that has just become known does
            # not spend the rest of the interval it happened to land in unable to try again.
            self._catalogue_gap_read_at = None
            return
        now = monotonic()
        if (
            self._catalogue_gap_read_at is not None
            and now - self._catalogue_gap_read_at < CATALOGUE_GAP_RETRY_SECONDS
        ):
            return
        # Stamped before the await rather than after, for the reason `ensure_catalogue_ordered`
        # spells out about its own guard: a bound raised after the suspension point does not
        # bind, and the repaint timers on these panes are quite capable of arriving twice
        # while a registry read and a usage read are in flight.
        self._catalogue_gap_read_at = now
        await self.reload_catalogue()

    async def _refresh_context_windows_tick(self) -> None:
        """Keep the cache warm for whichever screen this process mounts.

        Draws nothing. Every screen that shows rows already repaints on its own cadence and
        reads the gauge out of this cache when it does, so a refresh here reaches the dashboard
        pane, the dedicated sessions list and the console's sessions pane without any of them
        knowing about the others -- and without a provider read on any repaint path.
        """
        backend = self._services.backend
        if self.busy or (backend.usage is None and backend.git_summary is None):
            return
        screen = self.screen if self.is_screen_installed_check() else None
        if not getattr(screen, "draws_session_rows", False):
            # Nothing on screen renders a gauge, so nothing here is worth reading. Two of the
            # three pane processes never draw one at all, and a flow or detail screen pushed
            # above a list hides the rows while it is up. This is the rule `SessionsScreen`
            # already states for its own interval: an unpaused one "would keep a background
            # conversation with the runtime going underneath every detail, confirmation and
            # inspect screen pushed on top of this one". The screen-local timer this replaced
            # was paused by `on_screen_suspend`; an app-level timer has no such hook, so the
            # check is made here instead.
            return
        try:
            # `read_sessions`, not `load_sessions`: the latter refreshes readiness -- a tmux
            # capture per FAILED or UNTRUSTED session -- and runs the console sync, which is
            # the list-open pass and has no business on a cache refresh. The gauge needs
            # the records' ids and nothing else.
            records = await self.read_sessions()
        except Exception:
            _LOG.debug("the session context gauges could not be refreshed", exc_info=True)
            return
        await self.refresh_context_windows(records)

    def is_screen_installed_check(self) -> bool:
        """Whether a screen is mounted yet — the tick can fire before one is."""
        try:
            return self.screen is not None
        except ScreenStackError:
            return False

    def context_window_for(self, session_id: object) -> ContextWindow | None:
        """The last context reading for one row, or nothing at all when there is none.

        Nothing, deliberately: an absent reading is not a zero one, and a row is not the place
        to explain the difference -- the session detail already words both absences. The row
        renderer (`session_views.session_row_parts`) draws its dash for `None`, and for a
        running session a bar where its ceiling is known and its count where it is not.
        """
        return self._context_windows.get(str(session_id))

    def row_parts(self, record: SessionRecord) -> SessionRowParts:
        """One listed row as every screen here draws it: the shared renderer, handed this
        surface's cached context reading and rollover mark (DEC-091). One place, so a screen
        cannot draw the row with one of them and another screen without it."""
        read = self._git_reads.get(str(record.session_id))
        unreported = self._services.backend.activity_unreported
        return session_row_parts(
            record,
            self.context_window_for(record.session_id),
            self._rollover_marks.get(str(record.session_id)),
            None if read is None else read.summary,
            mark_at=self._services.backend.mark_at.get(str(record.profile_id)),
            waiting=str(record.session_id) in self._waiting,
            unreported=unreported is not None and unreported(record.profile_id),
            paused=self._paused.get(str(record.session_id)),
        )

    def agent_said_for(self, session_id: object) -> str | None:
        """The session's `agent said:` line, as the last listing read it, or None."""
        return self._agent_said.get(str(session_id))

    async def refresh_waiting(self, records: Iterable[SessionRecord]) -> None:
        """Read again what each running session's pane asks. A list's own read and no other: it
        captures the panes, so the context tick's `read_sessions` leaves it alone."""
        self._waiting = await waiting_sessions(self._services.backend.waiting_reason, records)

    def waiting_reason_for(self, session_id: object) -> str | None:
        """What a running session's pane asked at the last list read, or None."""
        return self._waiting.get(str(session_id))

    async def refresh_rollover_marks(self, records: Iterable[SessionRecord]) -> None:
        """Re-read the listed sessions' rollovers through `Backend.rollovers` (DEC-046).

        Total like the context read: a rollover read that fails costs the notes, never the
        list. Rebuilt rather than updated, so a rollover that ended stops being drawn. The
        agents' last words and the paused sessions are re-read here too, in one read each for the
        same records, so every list read refreshes them and nothing else has to remember to.
        """
        backend = self._services.backend
        records = tuple(records)
        self._paused = await paused_lines(
            backend.paused_turns, [str(record.session_id) for record in records]
        )
        try:
            self._agent_said = await agent_said(
                backend.last_words, [str(record.session_id) for record in records]
            )
        except Exception:
            _LOG.debug("the agents' last words could not be read", exc_info=True)
            self._agent_said = {}
        try:
            self._rollover_marks = await rollover_marks(
                backend.rollovers, records, sessions=backend.sessions, catalogue=self._catalogue
            )
        except Exception:
            _LOG.debug("the session rollover marks could not be read", exc_info=True)
            self._rollover_marks = {}

    async def refresh_context_windows(self, records: Iterable[SessionRecord]) -> None:
        """Re-read every listed session's context, off the repaint path.

        Called on its own slower schedule, never from a draw: see `_context_windows`. Total by
        construction like every other read into this surface -- a provider that changed its
        file format under an upgrade costs the gauges and never the list.

        Rebuilt rather than updated, so a session that has ended stops carrying a reading and a
        read that failed shows no gauge rather than the previous one. A context window is not a
        rate-limit percentage -- it belongs to a conversation that is still there or is not --
        but the same rule applies for the same reason: what is drawn should be something that
        was read, not something that was read once. A figure read off an agent's screen is the
        exception, made behind `Backend.usage`: it stands while its conversation does, and the
        detail says how old it is.
        """
        records = tuple(records)
        # Side by side: a slow git read must not hold the gauges back, nor the reverse.
        await asyncio.gather(self._refresh_git_reads(records), self._refresh_usage(records))

    async def _refresh_usage(self, records: tuple[SessionRecord, ...]) -> None:
        reader = self._services.backend.usage
        if reader is None:
            return
        fresh: dict[str, ContextWindow] = {}
        for record in records:
            try:
                usage = await reader(record.session_id)
            except Exception:
                _LOG.debug("a session usage read failed", exc_info=True)
                continue
            if usage is not None and usage.context is not None:
                fresh[str(record.session_id)] = usage.context
        self._context_windows = fresh

    async def _refresh_git_reads(self, records: tuple[SessionRecord, ...]) -> None:
        """Re-read every listed session's git summary, side by side, off the repaint path.

        Rides the context refresh's schedule rather than adding a third timer. Total: a read
        that fails, or a host with no git reader, costs the row tokens and never the list.
        Rebuilt rather than updated, so a token is something that was read this time."""
        reader = self._services.backend.git_summary
        if reader is None:
            self._git_reads = {}
            return

        # Side by side: the reader bounds the git work itself (a few folders at once, one
        # measurement per folder), so a listing of thirty never starts thirty measurements.
        async def one(record: SessionRecord) -> SessionGit | None:
            try:
                return await reader(record.session_id)
            except Exception:
                _LOG.debug("a session git read failed", exc_info=True)
                return None

        reads = await asyncio.gather(*(one(record) for record in records))
        self._git_reads = {
            str(record.session_id): read
            for record, read in zip(records, reads, strict=True)
            if read is not None
        }

    async def load_sessions(self, *, panes: bool = True) -> tuple[SessionRecord, ...]:
        """Refresh readiness, then return the sessions worth showing.

        `panes` reads what each running session's pane asks, for the rows. A key that draws no
        list leaves it out, so no slow pane holds it up.

        Order is whatever the store returns; nothing here sorts, and the row's age column
        is what tells the owner how old a session is.

        Console-hosted, this is also where the console catches up with the *other* writer.
        The bot now steps the console aside itself before a stop destroys a pane — it builds
        a composer for that one operation (DEC-005, and `bootstrap._private_boundary`) — so
        this is no longer the only thing standing between a remote stop and a console short
        a pane. What still arrives here is what neither writer's `hide` covered: a hide that
        hit its 2s cap, a console too degraded to arrange, or a session that ended without
        either surface asking. Those go unnoticed until something reads the list — this
        method's reveal, Ctrl+R, or the 10s auto-refresh — and then the projects surface is
        put back. That is a stated latency, not an accident: this is deliberately the only
        sync schedule there is. A stop issued from *this* surface does not wait for it; the
        stop paths step the console aside before destroying a pane. The sync degrades to
        nothing on failure by its own contract; a broken console never costs this list.

        It used to reconcile a tab per live session, which is what "sync" named. That
        mechanism retired with Sub-plan 3's Task 2.4.
        """
        records = await listed_sessions(self._services.backend.sessions)
        if self._services.console_sync is not None:
            await self._services.console_sync(records)
        # Named *after* the sync, deliberately. The sync matches records against tmux panes,
        # and while naming touches only `display.project_slug` and no id, handing it the
        # exact tuple it saw before this task removes the question entirely.
        await self.refresh_rollover_marks(records)
        if panes:
            await self.refresh_waiting(records)
        return await self._with_names(records)

    async def raw_sessions(self) -> tuple[SessionRecord, ...]:
        """Every session the store holds, named, and filtered by nothing.

        The feed needs this and the lists must not have it. A notification outlives its
        session by design, so naming a feed row routinely needs a record `only_listed` has
        correctly removed (DEC-017's "exactly ENDED") -- while a *list* showing that same
        record would be offering the owner a session with nothing left to reach.

        Here rather than in `screens/feed.py`, which had built its own `list_sessions()` plus
        `with_project_names(records, catalogue)` -- a second copy of the join `_with_names`
        already is, in the stage whose whole subject was that the join has one home.
        """
        return await self._with_names(await self._services.backend.sessions.list_sessions())

    async def read_sessions(self) -> tuple[SessionRecord, ...]:
        """List the store's sessions, filtering what no surface can act on."""
        # The comment this replaces claimed the filter matched the bot's "exactly", which was
        # true and checked by nothing — the two were separate generator expressions over the
        # same enum. `only_listed` is now the one of them, and DEC-017's "exactly ENDED" is
        # asserted over the whole `SessionState` set rather than over the states a reader
        # thought to name.
        records = only_listed(await self.raw_sessions())
        await self.refresh_rollover_marks(records)
        return records

    async def launch(
        self, mode: Literal["regular", "worktree"] = "regular"
    ) -> LaunchFailure | None:
        """Issue the gathered launch in `mode`, and return what to say if it did not take.

        Returning the message rather than rendering it keeps the screen that issued the launch
        in charge of its own rows: a failure has to leave the cursor somewhere deliberate, and
        only that screen knows where that is. It was the launch review; it is the agent list
        now, and this method did not have to change for the act to move.

        A `LaunchFailure` rather than a string since the status split: the two failures below
        both have something the owner keeps and something they read once, and only the issuing
        screen can put the first of those anywhere.
        """
        project, profile = self.selection.project, self.selection.profile
        if project is None or profile is None:
            self.return_to_projects()
            return None
        self._busy = True
        # `body.set_status("Launching…")` used to stand here on its own, and it was the only
        # sign any of the five awaited flows gave that it was working — a static string in a
        # region the owner has no reason to be watching, while the rows under the cursor stayed
        # live and stale. It is now what `awaiting` puts there for the duration and takes back
        # afterwards, which is the same message with the two things it was missing: the rows are
        # covered while it shows, and the other four flows say their own version of it.
        body = self.body
        try:
            # `nullcontext` when there is no body to cover. **Not reachable today**, and worth
            # saying so rather than inventing a scenario: the only caller is
            # `ProfilesScreen.choose`, reached from a row selection on that very screen, and
            # `self.body` is read synchronously before any await. Kept because `self.body`
            # answers `None` for reasons that have nothing to do with this call site — it is the
            # unchecked `cast` BL-021 recorded — so a second caller would get the honest answer
            # rather than an `AttributeError`.
            covered = body.awaiting("Launching…") if body is not None else contextlib.nullcontext()
            async with covered:
                presets = self._services.backend.permission_presets
                agent = ProfileId(profile.profile_id)
                outcome = await self._services.backend.sessions.launch(
                    LaunchCommand(
                        ProjectId(project.opaque_id),
                        agent,
                        _idempotency_key(),
                        # No label at launch, which is now what both surfaces do. Naming a
                        # session happens on the session, from the detail's Rename row, at the
                        # moment the owner can see what they are naming.
                        None,
                        mode=mode,
                        # The default as it is now: the agent list names none (DEC-212).
                        permissions=(
                            await presets.read(agent)
                            if presets is not None and agent in presets.profiles
                            else None
                        ),
                    )
                )
        except CodexRemoteControlBusy:
            # Refused before anything was recorded (BL-037): pressing again is a real attempt.
            return LaunchFailure(
                status="Nothing was started. Launch again in a moment.",
                explanation="Codex Remote Control is changing on this machine.",
            )
        except Exception as error:
            _LOG.exception("launch failed")
            return LaunchFailure(
                status="Nothing was started. Launch again, or go back to change the selection.",
                explanation=f"The session was not started: {error}",
            )
        finally:
            self._busy = False
        record = outcome.record
        if record.state is SessionState.FAILED and outcome.worktree_failed is not None:
            # Refused before any pane existed, as below; git's own reason says why.
            return LaunchFailure(
                status="Nothing was started. Launch again, or go back to change the selection.",
                explanation=f"Its worktree could not be made: {outcome.worktree_failed}",
            )
        if record.state is SessionState.FAILED and outcome.folder_unavailable:
            return LaunchFailure(
                status="Nothing was started. Launch again, or go back to change the selection.",
                explanation=FOLDER_UNAVAILABLE_SENTENCE,
            )
        if record.state is SessionState.FAILED and outcome.worktree_removed:
            # Refused before any pane existed, so there is no attach command to hand over and
            # no pane that "may still exist" (BL-116).
            return LaunchFailure(
                status="Nothing was started. Launch again, or go back to change the selection.",
                explanation=WORKTREE_REMOVED_SENTENCE,
            )
        if record.state is SessionState.FAILED and outcome.server_hold is not None:
            return LaunchFailure(
                status="Nothing was started. Launch again, or go back to change the selection.",
                explanation=SERVER_HOLD_SENTENCES[outcome.server_hold],
            )
        if record.state is SessionState.FAILED:
            return LaunchFailure(
                status=(
                    f"Attach with: {' '.join(self._services.attach_argv(str(record.session_id)))}"
                ),
                explanation=(
                    "The session did not become ready, but its pane may still exist. The "
                    "command below reaches it. Check this host before retrying, or a second "
                    "session will run alongside it."
                ),
            )
        if outcome.remote_control:
            # Said before the console takes the screen, because that is the last moment the
            # owner is looking at this surface -- `_open_or_leave` switches the client to the
            # session's own pane. It is the local half of the bot's launch reply: one sentence
            # naming the flag the launch carried, and nothing when it carried none.
            self.announce("Started with Remote Control.")
        await self._open_or_leave(str(record.session_id))
        return None


def _idempotency_key() -> str:
    from uuid import uuid4

    return f"tui-{uuid4()}"


def run_local_terminal(
    context: TuiContext,
    *,
    runner: Callable[[TuiContext], AttachRequest | None] | None = None,
) -> AttachRequest | None:
    """Run the terminal surface and return what the caller must attach to, if anything."""
    return runner(context) if runner is not None else RemoteAgentsTui(context).run()
