"""What one provider declares it can do — capabilities as fields, absence as None.

A descriptor is the provider-side counterpart of `application.backend.Backend`: the sealed
record of what one curated agent's integration wired, read by callers as declared fields
rather than discovered by probing. Every capability field is `<something> | None`, and the
`None` is a statement, not a gap (DEC-061): the providers genuinely disagree about what they
publish — Codex has no limits switch, OpenCode keeps no Remote Control default — so a host that
wired nothing for a capability says so in a way a frontend can read with `is None` and
render honestly, never invent.

The capability fields are loosely typed for the reason `Backend`'s are: naming the concrete
reader and installer types here would pull adapter modules into the ports layer, which
`tests/architecture/check_imports.py` forbids — ports may import only domain and ports. What
actually rides in them today: `sessions` a factory taking the live project-path mapping and
returning the provider's conversation catalogue, `usage` a reader shaped like
`adapters.agents.<provider>.usage`'s (a `read(UsageQuery)` / `limits()` object), `hooks`
the provider name the hook-install surface in `adapters.agents.registry` accepts (each
vertical's `hooks.py` holds the configuration value), `activity` the `HookLicence` the
same `hooks.py` declares — what its hook may record, which turn it marks, how it is observed
and which kinds it reports, wired by every vertical since BL-050 — and `remote_control` the
host-level Remote Control's spec, wired by each vertical whose toggle has the machine as its
subject rather than a pane: Codex and Antigravity.

Identity and capabilities are not the whole record: `reserved_keys` is a third kind of field,
a declared set whose *empty* value is an answer rather than an absence. Its own docstring and
`tests/architecture/test_descriptor_fields_are_pinned.py` carry the argument.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import MISSING, dataclass, field, fields
from datetime import datetime
from enum import Enum
from pathlib import Path
from re import Pattern
from types import MappingProxyType
from typing import Literal

from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import LaunchPermissions, ModelDefaults, PermissionPreset
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource, BackgroundWork
from remote_agents.ports.agent_control import AgentControl
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.agent_usage import ContextWindow
from remote_agents.ports.ask_answer import AskAnswerContext, AskAnswers
from remote_agents.ports.ask_notes import AskCard
from remote_agents.ports.current_step import CurrentSteps
from remote_agents.ports.host_pairing import HostPairing
from remote_agents.ports.host_remote_control import HostRemoteControlSpec
from remote_agents.ports.last_answer import LastAnswerReader
from remote_agents.ports.limit_account import KeySource, RowLayout
from remote_agents.ports.limit_screen import LimitScreen
from remote_agents.ports.live_permissions import LivePermissionsFactory
from remote_agents.ports.loaded_threads import LoadedThreads
from remote_agents.ports.message_route import MessageRoute, MessageRouteContext
from remote_agents.ports.remote_control_default import RemoteControlDefaultPort
from remote_agents.ports.screen_check import ScreenCheck
from remote_agents.ports.server_permissions import ServerPermissions
from remote_agents.ports.session_compact import SessionCompact
from remote_agents.ports.session_telemetry import TelemetryLaunchFactory
from remote_agents.ports.thread_permissions import ThreadPermissions
from remote_agents.ports.thread_watch import ThreadWatch, ThreadWatchContext
from remote_agents.ports.turn_interrupt import InterruptKey, PresentConversation, TurnInterrupt


@dataclass(frozen=True, slots=True)
class TrustDialog:
    """How one agent draws the folder-trust question, so this project can read and answer it.

    Values only — the arithmetic that turns them into keypresses is
    `adapters/tmux/trust.py`'s, and the sentence around the answer is the bot's (DEC-043).
    Every field here was read off a real pane and is recorded in
    `docs/acceptance-2026-09-09-trust-dialogs.md`; a field carried from an older version says
    so there rather than pretending to be a measurement.

    **`identifies_by` exists because the question does not identify the agent.** Two agents can
    ask the same question **verbatim**: the older Cursor program and `codex` 0.153.4-0.155.1 did.
    It is one of three markers the classifier needs together, never a trigger on its own: an agent
    that merely writes it is not stopped on it (BL-052). Answering one agent's dialog with
    another's row arithmetic is not a near miss: codex rests its cursor on the affirmative and
    claude on the negative, so the confirming keypress lands on exactly the wrong option and the
    owner who pressed *Trust* watches the agent quit. So a dialog is recognised by a string only
    its own agent draws, cross-checked in `tests/provider_contract` against every other agent's
    real capture rather than against its siblings' declarations.

    Short strings, deliberately. An agent breaks a long row at the pane's width. The classifier
    puts a phrase broken at a word on one row again, but not one broken inside a word or by the
    border of a box.
    """

    question: str
    """The sentence the dialog asks. Not an identifier — two agents share one word for word."""

    affirmative: str
    """The row that answers *yes*, matched as a substring: the numbering some versions carry
    (`1. Yes, continue`) and others do not is not part of the contract."""

    negative: str
    """The row that answers *no*, matched the same way."""

    cursor: str
    """The one character this agent draws on the row its selection rests on.

    One character, and not anchored to the start of a line: an agent may draw its dialog
    inside a box, where the glyph sits behind a border and spaces. A parser that looked for a
    row *starting* with the glyph would find nothing there.
    """

    identifies_by: str
    """The substring only this agent draws, which is what says whose dialog is on screen."""
    answer_keys: tuple[str, str] | None = None
    """The key that answers *yes* and the key that answers *no*, for a dialog with no row to
    move to. Grok Build 2.0.13 draws its two options with nothing marking either and moves
    nothing on an arrow; `y` trusts and `n` quits (measured 2026-12-07). Such a dialog leaves
    `cursor` empty. With `whole_rows` it does not: the *yes* key is sent only where `cursor`
    marks `affirmative`. None for every dialog answered by moving its cursor and
    pressing `Enter`."""
    whole_rows: bool = False
    """`affirmative` and `negative` are each all the words of their row, its mark aside. Pi draws
    five answers and `Trust` is in every one, so only the whole row tells them apart. Such a
    dialog is answered by its `answer_keys`, and no mark is moved: its rows are not adjacent."""
    last_row: str | None = None
    """A pattern the end of the screen has to match, from the start of a row, for an agent that
    asks before it draws anything else. A conversation or a card that shows the dialog has the
    agent's own rows under it."""


@dataclass(frozen=True, slots=True)
class HookReviewDialog:
    menu: Callable[[str], tuple[int, int] | None]
    decline_row: int
    current_set: Callable[[Path, int], Awaitable[str | None]]
    highlighted: Callable[[str, int], bool]
    trust_row: int
    title: str
    """The question's own first line, for telling the owner what to look for."""
    waiting: Callable[[Path], Awaitable[int | None]]
    """How many hooks a session in this folder would ask the owner about; None when unknown."""


@dataclass(frozen=True, slots=True)
class OwnerDialog:
    """A dialog only the owner may answer, and what the surfaces call it (BL-146).

    Values only, declared in the agent's own vertical (DEC-070), so no shared module spells an
    agent's dialog. `marker` is a pattern (multiline) read on the screen like `dialogs`;
    `names` is the noun phrase the surfaces put in `waits on <names> - answer it in its pane`.
    """

    marker: str
    names: str


HORIZONTAL_RULE = r"^ ?[─━═]{3,}$"
"""A line that is nothing but a horizontal rule, at most one column in (Codex 0.174 draws one
from column 0 above and below its composer). Matched on the normalised line, whose
trailing spaces are gone.

**Anchored to the margin on purpose.** A draft's later lines are indented (two columns in
Codex), so a line the owner typed that is nothing but rule characters is never
taken for decoration: removed, it would read a held draft as empty, and a message holding such
a line could never read back as pasted."""


@dataclass(frozen=True, slots=True)
class ExitTasks:
    """The agent's question at its exit when background work is still running, and the keys that
    answer it by ending that work with the agent (R9).

    Only a workflow rollover's stop of an accepted predecessor answers it: that work was left
    running past `ready` and is a leftover. A note rollover's stop, an owner's Stop and Fresh
    leave the question to the owner, whose work it may be.
    `dialog` (multiline) must match the whole question with the cursor resting on the answer
    `keys` confirm, so a moved cursor or any other dialog is never answered. It is matched on
    the unstyled screen with each row's trailing spaces removed."""

    dialog: str
    keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DraftPaging:
    """How a draft taller than its box is read row by row, for an agent where that is measured.

    `to_start`, `to_end` and `down` are keys by tmux's names: the draft's first and last row, and
    one row down. The view moves only as far as the cursor needs, and none of the keys may choose
    anything on a dialog that opened meanwhile. `below` matches the row the agent draws under a view
    with more to come, without its indent; its group `rows` is how many. The composer's `scrolled`
    has the same group, for the rows above."""

    to_start: str
    to_end: str
    down: str
    below: str


@dataclass(frozen=True, slots=True)
class ComposerScreen:
    """How one agent draws its composer, busy state and dialogs, so a capture can be classified.

    Values only, like `TrustDialog`: the reading is `adapters/tmux/composer.py`'s. Every pattern
    was taken from a real pane and is backed by a capture under `tests/fixtures/panes/<agent>/`,
    recorded in `docs/acceptance-2026-09-22-composer-states.md` (DEC-099).

    **Patterns, not strings, because the composer is a place on the screen.** Every idle marker
    also appears in this project's own fixtures, so an agent that prints one puts it in its
    transcript. `composer` therefore matches the composer *region at the bottom of the screen*
    by its structure, anchored to the end of the capture, never a phrase anywhere on it.
    """

    composer: str
    """A regular expression (multiline) that must match at the very end of the capture, with a
    named group `draft` holding what the composer contains. No match means the screen is not
    this agent's composer, which is UNKNOWN -- never idle."""
    placeholders: tuple[str, ...] = ()
    """Patterns a whole draft may fully match that mean the composer is empty (Codex's
    `Ask Codex to do anything`)."""
    suggestion: Literal["dim", "italic"] = "dim"
    """The style the agent draws a suggested next message in, inside its empty composer. A draft
    that is wholly in it is the agent's own words, never typed ones."""
    busy: tuple[str, ...] = ()
    """Patterns (multiline) any of which, found on the screen, means a turn is running."""
    busy_title: tuple[str, ...] = ()
    """Patterns any of which, matching the pane's title, means a turn is running -- for an agent
    that draws no busy line on screen for part of its turn but marks the whole turn in its title
    (Codex 0.155.1 streams its answer with no busy line, and spins a braille glyph at the head of
    its title throughout). The title is only matched, never kept.

    Read once, with the capture the paste is judged by, under the same key-lock hold. The checks
    after the paste do not read it: a composer showing the draft just pasted is one no turn has
    taken yet. The title and the capture are two tmux calls, so one may be a frame newer than the
    other; that can only add a BUSY, never an IDLE."""
    running_turn: tuple[str, ...] = ()
    """Patterns (multiline) for the line the agent draws only while a turn runs -- never while
    it boots, and never in its transcript -- for an agent whose turn can outlive its pane (Codex's
    app-server daemon). A busy pane that shows one refuses with `PromptReason.BUSY_ON_SCREEN`,
    which the restart nudge reads as a turn that survived (DEC-142). Empty for an agent whose turn
    dies with its pane: its busy is always plain `BUSY`."""
    dialogs: tuple[str, ...] = ()
    """Patterns (multiline) any of which means a dialog is up. Checked before anything else: a
    dialog can be drawn over a composer that is still on screen."""
    owner_dialogs: tuple[OwnerDialog, ...] = ()
    """The dialogs only the owner may answer, each also one of `dialogs` (BL-146).

    The service names one on both surfaces and presses no key on it: no trust answer, no
    decline, no typed message. Codex's "Hooks need review" is one, because trusting hooks lets
    them run outside the sandbox. Empty for an agent where none has been measured."""
    hook_review: HookReviewDialog | None = None
    folded: tuple[str, ...] = ()
    """Patterns for the placeholder a long paste is folded into (Claude: `[Pasted text #1]`),
    which stands for the pasted draft when the relay checks what it pasted."""
    scrolled: str | None = None
    """A pattern for the scroll bar at the end of a draft row, with the row's own right border,
    for an agent whose composer scrolls a draft taller than its box. Under one the rows drawn are
    the draft's end, and that much is checked against the pasted text. None when the agent draws
    no bar: a draft that shows only its end is then refused."""
    draft_paging: DraftPaging | None = None
    """How the whole of a scrolled draft is read before `Enter`. Words the owner typed just before
    the paste are out of sight, and the end says nothing of them. None accepts the draft by its end
    alone."""
    side_panel: str | None = None
    """A pattern matching one row of a panel the agent draws down the left of its screen, from
    the row's start up to the `│` that closes it. The panel is cut off before anything above is
    matched (`composer.main_area`), and only when every row has that edge. None for an agent
    that draws none."""
    command_menu: str | None = None
    """A pattern (multiline) whose group `first` is the entry a command menu will run on
    `Enter`, found directly above the composer. None when the menu cannot be read -- then a
    message beginning with `/` is refused before anything is pasted, because `Enter` could run a
    different command than the one typed (OpenCode's menu is fuzzy), and a stranded draft would
    refuse every later message."""
    menu_absent: str | None = None
    """A pattern (multiline, read on the unstyled capture with its blank rows kept) that matches
    only when **no menu row** is drawn directly above the composer (other rows, such as a band
    or a hint, may sit there) -- the positive sign no command menu is open. Some agents hide
    the menu once arguments follow a `/` command (Claude, measured 2026-10-05); `Enter` then
    submits the draft as typed. A `/` command with arguments is submitted when no
    `command_menu` matches and this does; None keeps every `/` command behind a readable
    menu."""
    pasted_command_opens_no_menu: bool = False
    """A pasted `/` command, bare or with arguments, opens no menu and `Enter` runs exactly it
    (Pi). It is submitted only where `menu_absent` matches, which such an agent has to declare:
    a menu that is there after all counts as one that disagrees. `command_menu` is not read."""
    space_closes_file_list: bool = False
    """An `@name` at the end of a draft opens a list whose first file `Enter` writes into the draft,
    sending nothing, and a space after the name closes it (Antigravity). The relay types that
    space."""
    busy_outside_a_turn: bool = False
    """The agent also reads busy, or shows a dialog, over work that ends in no "finished" event: a
    shell command of the owner's, a compaction (Pi, Codex). A message is then queued only while a
    turn is on record, since nothing else would send it."""
    draft_line: str = r"^\s*"
    """What is stripped from each draft line before the lines are compared: its margin
    (OpenCode draws its composer inside a `┃` box), and any hint the agent draws on the composer
    line itself."""
    decorations: tuple[str, ...] = ()
    """Patterns (one line each) for lines the agent draws only to decorate its layout -- a
    full-width rule, a block band -- removed from the screen before every pattern above is
    matched except `menu_absent`, which reads the unstyled capture with its blank rows and these
    lines in place. Codex 0.174 added a rule above and below its
    composer and no pane of it was read until each pattern learned it (v0.76.3); a declared
    decoration is one the next update may add, move or drop without changing a reading. Only
    for an agent none of whose patterns name such a line: Claude's composer is found by the
    rules framing it, so it declares none."""
    shell: str | None = None
    """A pattern (multiline) that matches, at the very end of the capture, the composer in shell
    mode (`!`), where whatever is submitted runs as a shell command. None when the agent has no
    such mode or it has not been measured."""
    turn_ended: tuple[str, ...] = ()
    """Patterns any of which, matching the **last line above the input box**, means the turn a
    hook marked as started is over (BL-108, DEC-104): Claude's `✻ … for 4s · done` footer, and
    its `⎿  Interrupted` line, which an Esc leaves without firing any hook.

    Only the last line counts, because the previous turn's footer stays on screen above the next
    prompt while that turn streams (`turn_states/claude/streaming_below_old_footer.txt`). Blank
    lines, and right-aligned hints (Claude's tmux and `/effort` tips), are not lines of the
    transcript and are skipped. Empty means the agent draws no end line, and its turn has ended
    when nothing on screen or in its title says busy -- Codex, whose title spinner runs for the
    whole turn."""
    status_bands: tuple[str, ...] = ()
    """Patterns for lines the agent's terminal draws above the input box that are **not**
    transcript, skipped like the right-aligned hints when `turn_ended` looks for the last line.

    Claude Code draws a plugin's status band there -- the planning plugin's plan-progress bar,
    `⚙ <plan> ▐███░░░▌ 6/11 …` -- under the turn's `✻ … · done` footer. Read as the last line it
    hid the footer, so a marked idle pane was never seen ended, and a rollover against it failed
    `predecessor-not-idle` (2026-10-08). Each pattern names a band's shape, not just a glyph,
    so a transcript line that merely mentions one is still read."""
    status_panels: tuple[str, ...] = ()
    """Patterns for a whole box of lines the agent's terminal draws above the input box that is
    **not** transcript, matched across lines and removed before `turn_ended` looks for the last
    line.

    Claude Code draws a plugin's band inside a rounded border once it has several rows: the
    planning plugin's plan panel, `╭─…✕─╮` over `│ ⚙ <plan> ▐██░▌ … │` and its sub-plan rows,
    closed by `╰──╯` (`idle_named_session.txt`). Its border then read as the last line, so a
    marked predecessor whose turn had ended was never seen ended (R8: the one shape of the seven
    `predecessor-not-idle` rollovers this project kept a screen of; the 2026-12-13 one). A
    pattern names the box by a band row inside it, so a box with no such row -- an answer's
    table, a dialog -- is still read."""
    interrupt: tuple[str, ...] = ()
    """Keys that end a running turn, sent before a stop's own keys when the pane reads BUSY, for
    an agent whose exit leaves its turn running. Codex 0.158.0 runs turns in a shared app server,
    so `/exit` mid-turn only disconnects the pane and the server finishes the turn; its `Esc`
    aborts it. Empty for an agent whose exit takes the turn with it."""
    exit_confirm: str | None = None
    """A pattern (multiline) the agent draws after the first key of its exit, asking for the
    next. When set, the exit goes only onto a verified idle composer, or a running turn where
    `exit_ends_turn` says so, and each later key only onto a screen showing this. Grok Build's
    `Ctrl+D` twice: the first draws `Ctrl+d:press again to quit` for under a second (measured
    2026-12-07). None for an agent whose exit is a command it submits."""
    exit_ends_turn: bool = False
    """The `exit_confirm` keys were measured ending a running turn along with the agent, so an
    owner's stop may send them into one. False until measured: a turn that outlived its pane
    would go on unseen. Read only beside `exit_confirm`."""
    exit_tasks: ExitTasks | None = None
    """The question its exit asks while background work runs, and its answer (`ExitTasks`).
    None for an agent not measured asking one."""


@dataclass(frozen=True, slots=True)
class EventLicence:
    """What one admitted hook event means, and what it may contribute to the spooled record.

    **What it means** (BL-131) is declared here, in the provider's vertical, so shared code holds
    no provider's event names: `kind` for an event that always means one thing, `kinds_by_reason`
    for one whose meaning turns on its `reason`, `turn` for one that starts or ends the session's
    turn marker. The hook writes the meaning into the record as a neutral token and the drain
    reads only that token. An event with none of the three, and declared neither `notes_ask` nor
    `means_nothing`, is a licence that forgot to say -- `tests/provider_contract` refuses it.

    Each tuple below is a group of payload fields read in order, the first one present winning,
    and every name in it is a field a measurement licensed (DEC-013, DEC-037). An empty tuple is
    the declared answer "nothing from this event", not a gap.
    """

    kind: ActivityKind | None = None
    """What the event always means, or None when its meaning turns on its reason, or on nothing."""

    kinds_by_reason: Mapping[str, ActivityKind] = field(default_factory=lambda: _NO_REASONS)
    """What the event means for each `reason` that means something; any other reason, or none,
    means nothing and writes no record. Claude's `StopFailure` and `Notification`."""

    turn: TurnEdge | None = None
    """Whether the event starts or ends the session's turn marker (DEC-104), or neither."""

    detail_lead_by_reason: Mapping[str, str] = field(default_factory=lambda: _NO_LEADS)
    """Words put in front of the detail for one reason: where that notice came from, when the
    session it is filed under is not the one asking. Claude's `agent_needs_input`, which the
    `claude agents` view raises for a background session it lists (DEC-037, DEC-098 as amended
    2026-11-18). At the front, because a surface cuts a detail at its own width."""

    ends_pause: bool = False
    """Whether the event is the end of work that a paused turn left running, and no turn's end.
    Told as a finish while the session is paused, and as nothing at any other time."""

    kind_when_paused: ActivityKind | None = None
    """What the event means for a session that is paused, where it means nothing by itself or for
    its reason. A turn that failed: the agent woke, nothing else would say that the pause is over,
    and it is no finish. Dropped, as `ends_pause` is, when the session is not paused."""

    means_nothing: bool = False
    """The declared answer "this installed event means nothing", which no event declares today.
    Kept so a licence can say it rather than leave the meaning out."""

    notes_ask: bool = False
    """Whether the event is a tool call the agent *may* ask about, which this event cannot tell.

    Antigravity's `PreToolUse` alone. It records no activity. Its detail and ask are kept among
    the session's last calls (`ports/ask_notes`), for the title watch to use when the agent's own
    screen shows that the ask is about them (`HookLicence.ask_card`)."""

    forgets_asks: bool = False
    """Whether the conversation asks its model anew, so that every call it made before is over.

    Antigravity's `PreInvocation`, each of them. What is noted of the conversation's own calls is
    then of one step, and a card is held against no older one."""

    within_turn: Callable[[Mapping[str, object]], bool] | None = None
    """Whether an event with a `turn` edge comes inside a turn that runs, and so marks no edge; None
    when each one does. Antigravity's `PreInvocation` comes before every model call of a turn."""

    discriminating_fields: tuple[str, ...] = ()
    """Where the event's `reason` comes from, read as a plain token."""

    detail_fields: tuple[str, ...] = ()
    """Where its one bounded line of the agent's own words comes from."""

    ask_fields: tuple[str, ...] = ()
    """Where the class of thing the agent waits on comes from, read as a plain token."""

    detail_from_tool_input: bool = False
    """Whether the detail is instead composed from the ask's nested `tool_input` (DEC-098).

    A flag rather than a field name, because that reader descends one level and composes a
    reason and a command into one line; the spool owns it, shared by every provider that asks
    this way, and a licence only says that this event is read by it.
    """


class TurnEdge(Enum):
    """Which edge of the session's turn an event marks (DEC-104)."""

    STARTS = "starts"
    ENDS = "ends"


_NO_REASONS: Mapping[str, ActivityKind] = MappingProxyType({})
_NO_LEADS: Mapping[str, str] = MappingProxyType({})


class HookIdentity(Enum):
    """Where a provider's hook learns which managed session an event belongs to (DEC-126).

    `ENVIRONMENT`: the session variable the managed pane was launched with. Right for a hook the
    agent spawns itself, as a descendant of the pane.

    `PAYLOAD_THREAD`: the payload's own thread id and folder, resolved against the roster the
    service writes (`adapters/agents/hook_identity`). Right for a hook spawned by a daemon the
    pane is only a client of, which carries the environment of whichever pane started it.

    `PAYLOAD_CONVERSATION`: the payload's own conversation root, resolved against the roster;
    for a provider whose shared server owns the conversation and whose tool shells expose no
    measured per-thread variable, so the roster's conversation id is the exact handle.
    """

    ENVIRONMENT = "environment"
    PAYLOAD_THREAD = "payload-thread"
    PAYLOAD_CONVERSATION = "payload-conversation"


@dataclass(frozen=True, slots=True, eq=False)
class LimitEvidence:
    """How an agent whose usage limit nobody has measured leaves a record of one, already redacted
    by its vertical. For a developer to declare the limit from (BL-112): it raises no activity."""

    payload: Callable[[Mapping[str, object]], Mapping[str, object] | None]
    """What to keep of a payload that names a limit, or None for any other payload."""

    screen: Callable[[str], str]
    """The agent's screen, unstyled and without its side panel, with the owner's words gone."""


@dataclass(frozen=True, slots=True, eq=False)
class HookLicence:
    """What one provider's activity hook may admit and keep, declared by its vertical (BL-050).

    The spool reads this and names no provider: an event outside `events`, or one whose licence
    gives it no meaning, writes nothing, and a provider with no licence at all writes nothing
    (master call 10, BL-131). Compared by identity (`eq=False`): it carries mappings and
    a predicate, and each vertical holds exactly one.
    """

    events: Mapping[str, EventLicence]
    """Each event the hook is installed for, what it means and what it may keep (BL-131).

    Every installed event but `started_event` is listed, the turn-start one included: its
    licence's `turn` is what starts the marker, and having no `kind` it writes no record.
    """

    source: ActivitySource
    """How this provider's activity is observed: by its hook alone, or by its hook plus a pane
    title watch for asks its hook can miss or cannot tell (`ActivitySource.HYBRID`: an older
    Codex, DEC-063, and Antigravity)."""

    reports: frozenset[ActivityKind]
    """The activity kinds this hook reports without inference.

    A capability boundary, not a parse: it says nothing about which fields the spool reads.
    Kept apart from `events` so a provider does not inherit another's claim merely because both
    hooks share the spool -- Codex fires nothing on a failed turn, so it claims no limit kind,
    and a limit stop is read off its pane instead (`application.limit_stops`).
    """

    conversation_events: tuple[str, ...] = ()
    """The admitted events whose payload `session_id` is the agent's own conversation id.

    Empty for every provider but OpenCode (BL-134) and Grok (`SessionStart`). The spool writes
    the conversation mark from one, under `safe_session_id`, and keeps it out of the record.

    **A tuple since 2026-12-14**, because OpenCode names the same fact on two events: v1's
    `session.idle` and v2's `session.execution.succeeded`. One field could only have admitted
    one of them, and the other generation would have lost its restart handle silently.
    """

    started_event: str | None = None
    """The event that means this provider's agent came up, or None for none (DEC-135).

    Claude's alone. The spool answers it with the session's started mark and records nothing.
    """

    fresh_conversation: Callable[[Mapping[str, object]], bool] | None = None
    """The event predicated here starts a new conversation on the pane even while an earlier
    turn's marker still stands (Claude's `SessionStart` with `source: clear`). The stale marker
    ends and the new conversation is recorded; a nested `claude -p` has `source: startup`.
    None for every provider without such an event.
    """

    paused: Callable[[Mapping[str, object]], BackgroundWork | None] | None = None
    """What of the agent's own work still runs at an admitted event that ends a turn, or None for
    an event that is an end. None as the field: the hook does not say, and every end it reports is
    one, unless the agent's server tells what runs (`ProviderDescriptor.thread_watch`).

    Declared by each agent that was measured to end a turn with its work running and to say so
    (`docs/acceptance-paused-turns-*.md`), and by no other. Such a turn has paused: its record says
    `paused` with the three counts, and the owner is told "finished" by a later end, or by the end
    of the work (`EventLicence.ends_pause`).
    """

    admits: Callable[[Mapping[str, object]], bool] | None = None
    """A predicate over the whole payload, checked after the event is admitted; None admits
    every listed event. Codex's reviewer rule (DEC-112) and Grok's finished turn."""

    tells_answered_asks: bool = False
    """Whether the hook also reports asks that the agent answered itself, with nothing in the event
    to tell them by. The service then drops one whose pane shows no question (DEC-213). Grok's
    alone; Codex's are told apart in the hook, by `admits` (DEC-112)."""

    wakes_unseen: bool = False
    """Whether the turn that the agent's own ended work wakes starts without any hook. After an end
    the service then looks whether the pane is busy before it says that the session finished
    (DEC-230). Grok's alone."""

    limit_evidence: LimitEvidence | None = None
    """What to keep when the hook hears of a limit this agent's vertical cannot read yet. Grok's
    alone."""

    in_standard_names: Callable[[Mapping[str, object]], Mapping[str, object]] | None = None
    """The payload under the names the spool reads (`hook_event_name`, `session_id`, `reason`), or
    None for a provider that writes them itself. Everything after it, the predicates here included,
    sees only what this returns, so a field left out of it can be kept nowhere. Antigravity's.
    """

    foreign: Callable[[Mapping[str, object]], bool] | None = None
    """A predicate naming a payload another agent sent through this provider's hook format, or
    None for none. Such a payload starts, ends and records nothing: it is dropped before the
    turn marker is touched. Claude's and Codex's: Grok Build runs both formats' hooks too.
    """

    once_per_turn_field: str | None = None
    """The payload field naming a turn, when an ending event may complete each turn only once.

    Grok's alone (`promptId`). Its `Stop` carries no field that tells a parent turn from a
    nested `grok` a tool started in the same pane, which inherits the pane's variable. So an
    end records only when its `session_id` is the session's conversation, and the first time
    this field's value ends a turn (remembered for a week). A child's end and a duplicate
    record nothing. The conversation comes from `conversation_events`, recorded while no turn
    holds the session, so a turn marker the screen read ended early costs no completion.
    """

    watched_turn_field: str | None = None
    """The payload field naming a turn, for an agent whose server tells of its turns too
    (`ProviderDescriptor.thread_watch`). Codex's alone (`turn_id`, the server's own turn id).

    An end takes its turn in the same store the watch does. The record is not written when the
    watch told of that turn first. A turn that ends twice is still told twice, and so is an end
    that names no turn. The id reaches no record.
    """

    once_per_event_field: str | None = None
    """The payload field naming an event, when the provider may deliver one event several times.

    OpenCode 2's alone (`event_id`). It applies to an event of `identity_events` whose payload
    names its conversation. The first delivery takes the id, before any marker moves; the others
    do nothing, and so does an event without a usable id, which could not be counted once.
    """

    longest_payload: int = 0
    """How long a payload is still read whole, for a provider that puts the owner's message in every
    event and names after it how a turn ended (Antigravity's), or that names what still runs after
    the answer (Grok's). 0 for the bound all others share."""

    oversized: Callable[[Mapping[str, object]], Mapping[str, object] | None] | None = None
    """How to read a payload past the bound from its prefix, or None to record nothing for one.

    Given the top-level fields `_MARKER_FIELDS` and `prefix_fields` name, as far as the cut
    allows, it returns the document this licence judges, in the standard names, or None.
    With `in_standard_names`, it returns the provider's own names instead, and those are put into
    the standard ones next (Antigravity's). Grok's gives the standard ones itself: its answer comes
    before `hook_event_name` and `session_id`, and its own `hookEventName`, `sessionId`, `promptId`
    and `reason` come before the answer.
    """

    ask_card: Callable[[str], AskCard | None] | None = None
    """The question on the agent's screen, read off a styled capture, for the title watch to hold
    the noted call against; None for a provider whose events note none (`EventLicence.notes_ask`).
    A turn that ends with nothing running forgets its note."""

    noted_aside: Callable[[Mapping[str, object], str | None], bool] | None = None
    """A predicate naming a noted call that the session's own conversation did not make
    (`AskNote.aside`), given the agent whose turn runs; None when every call is its own."""

    tells_step: (
        Callable[[CurrentSteps, str, Mapping[str, object], str | None, datetime], None] | None
    ) = None
    """Puts or clears what the session does now, as this event says it, or None for a hook that
    says nothing of it. Given where a step sits, the session, the payload, the agent whose turn
    runs and the time. What it puts is in no record. Antigravity's; Claude's hook for its tools
    is a command of its own."""

    keeps_its_terminal: bool = False
    """Whether every conversation of the agent on a pane runs its hooks in the terminal session of
    that agent, and an agent that one of its commands starts has another. Then a new conversation is
    told from a nested agent though nothing told that the turn before it ended."""

    prefix_fields: tuple[str, ...] = ()
    """The fields `oversized` needs from the prefix, beyond the marker's own."""

    awaits_answer: (
        Callable[[Path, str, Mapping[str, object]], Callable[[], str | None] | None] | None
    ) = None
    """How this provider's hook waits for the owner's answer to an ask, or None for never.

    Claude's alone. Given the activity directory, the session and the payload (only the ids of
    one past the bound), it returns the wait, or None for an event that has none. The wait is run
    once the event is recorded, so the owner has been told of what it waits on. What it returns
    is printed for the agent; None prints nothing, which leaves the question in the pane.
    """

    identity: HookIdentity = HookIdentity.ENVIRONMENT
    """Where the hook learns its session: the pane's environment, or its payload (DEC-126).

    Read by the service, which writes a roster only for payload-named providers. The hook
    never reads this field -- the licence loads only past its gate -- and asks instead whether a
    roster for its own hook name exists.
    """

    thread_variable: str | None = None
    """The variable this provider sets, per thread, in the tool shells it spawns; None for none.

    Read by `remote-agents session-id` for a `PAYLOAD_THREAD` provider: its tool shells are
    spawned by the same daemon as its hooks and inherit the same wrong environment (DEC-128), so
    the shell names its session by this thread id and the roster, as a hook names it by its
    payload's.
    """

    conversation_variable: str | None = None
    """The variable this provider sets, per conversation, in its tool shells; None for none.

    Read by `remote-agents session-id` for a `PAYLOAD_CONVERSATION` provider: its tool shells
    inherit the server's environment across adoption, so the shell names its session by this
    exact conversation id against the roster/current owner rather than the inherited pane id.
    This project sets it at launch, so it is still inherited: `shell_variable` outranks it.
    """

    shell_variable: str | None = None
    """The variable the provider itself sets in each tool shell, naming that shell's conversation.

    Where it is set it is the only evidence: a shell whose conversation is no managed session's
    belongs to nobody, whatever it inherited. OpenCode 2's alone (measured 2026-12-17).
    """

    on_shared_server: Callable[[Path, str], bool] | None = None
    """Whether this session, under this activity directory, runs on a server it shares.

    Such a server may carry the identity of whichever pane started it, so an inherited variable
    names none of its sessions (DEC-128). None for a provider that has no shared server.
    """

    conversation_root: Callable[[str], str] | None = None
    """The conversation a fresh session launches with, derived from its managed id, or None.

    Read by the roster publisher: a provider whose fresh conversation id is deterministic can
    put it on the roster so its hook names the newest live owner of that engine across adoption.
    """

    identity_events: tuple[str, ...] = ()
    """Events whose payload names the session through the roster; empty means every event.

    OpenCode keeps v1's `session.idle` on its inherited environment while v2 turn events name
    the conversation root; a named tuple keeps that split explicit rather than widening v1.
    """

    pane_events: tuple[str, ...] = ()
    """Legacy events identified by the live pane's environment even when a roster exists.

    Used by a payload-conversation provider for its v1 events: the event has no conversation
    root of its own, so it is admitted only when the environment's managed session is on the
    live roster. An empty tuple means the provider has no legacy pane events.
    """

    @property
    def starts_turn_marker(self) -> bool:
        """Whether an event of this provider starts the session's turn marker (DEC-104)."""
        return any(event.turn is TurnEdge.STARTS for event in self.events.values())


@dataclass(frozen=True, slots=True)
class AgentDaemon:
    """A provider process outside the pane that runs the agent's turns (BL-147, DEC-140).

    Such a process starts its own session from a pane, keeps the pane's AppArmor label, and
    outlives the tmux server -- so when it is confined, restarting the server does not free the
    agent's sandbox. `doctor` reads its label and, when it confines, prints `stop_hint`.
    """

    pid: Callable[[], int | None]
    """The running daemon's pid, or None when none runs or no record names a live process."""

    stop_hint: str
    """What the owner does to replace a confined daemon, worded as an instruction."""

    takes_messages: Callable[[], Awaitable[bool | None]] | None = None
    """Whether the running daemon still takes a message by the agent's `message_route`, or None
    when it does not say. Starts nothing. Asked by `doctor`, which runs apart from the service."""

    tells_a_listener: Callable[[], Awaitable[bool | None]] | None = None
    """Whether the running daemon tells a second client of a session, for the agent's
    `thread_watch`, or None when it does not say. As `takes_messages`: it starts nothing."""


@dataclass(frozen=True, slots=True)
class RuntimeContext:
    """What a provider's runtime factory is told, once, when composition resolves it."""

    executable: Path
    state_directory: Path
    home: Path
    environment: Mapping[str, str]
    version: str | None
    """The probed CLI version, or None when nothing could be probed.

    A generation decides what it has: OpenCode 2 owns a server, answers asks through it and
    pairs this host; OpenCode 1 does none of the three, and a version nobody has measured
    answers the same way rather than guessing at the newer behaviour.
    """
    activity_directory: Path | None = None
    """Where the provider's conversation marks are written, when the host keeps them.

    A control that addresses a conversation reads the mark the agent's own plugin left, so it
    asks the same question of the same record the launch did.
    """


@dataclass(frozen=True, slots=True)
class ProviderRuntime:
    """The parts of a provider that live outside its pane, declared by its own vertical.

    This is one capability rather than three because the trio is one shape: a server, the asks
    answered over it, and the machine-wide pairing that reaches every session it serves. A
    provider that offers none of them says so with `runtime=None`; one that offers some returns
    None from the factory it does not have, for the generation in hand.
    """

    servers: Callable[[RuntimeContext], AgentServers | None] | None = None
    """Gives each session the server its turns run on, or None when it needs none."""
    control: Callable[[AgentServers, RuntimeContext], AgentControl] | None = None
    """Reads and answers this provider's asks over that server, or None.

    It takes the context as well as the server because a resumed session's conversation is not
    derived from its managed id: the context says where the launch's own record lives.
    """
    host_pairing: Callable[[RuntimeContext], HostPairing | None] | None = None
    """This host's pairing for the provider, or None when it has none."""


@dataclass(frozen=True, slots=True)
class LimitsSourceSpec:
    """A provider's limits switch, as its vertical declares it: the Settings row both
    surfaces draw from it, and where its value lives (ARCH-10).

    The words are the vertical's (DEC-122): the provider that reads an account is the one that
    knows what turning the read on costs. Each surface still lays the row out its own way
    (DEC-043). The value lives in the operator's `config.toml` under `[limits]`, at
    `config_key` (DEC-088), and the composition root wires the port that reads and writes it.

    `cycle` is the order one press walks, its first value the one a press lands on from an
    unknown value; `labels` names every value in it and no other. One press moves the switch
    and asks nothing (DEC-169), so a value that reads a login or calls out says both in its
    label: the label is the only place the owner learns it before the press.

    `row` and `short` are the same row where it has one line: a title of at most 30 cells and,
    for each value, a word of at most 24. A click acts at once, so where more than one source
    can be chosen the short word names the source and is never a bare "on".

    `report` is the sentence `doctor` gives for each value, under `config_key` (BL-164): a
    value that reads a login or calls out names the file and the host, so the cost of the
    setting is legible from the report that shows it. A value it does not name is reported
    as itself.
    """

    title: str
    row: str
    labels: Mapping[str, str]
    short: Mapping[str, str]
    cycle: tuple[str, ...]
    config_key: str
    default: str
    report: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RemoteControlDefaultSpec:
    """A provider's stored Remote Control default, as its vertical declares it (ARCH-10).

    Whether its next session starts with Remote Control on (DEC-085). A provider with a setting of
    its own for it names `port`, which builds the port over that file; the file's path is the
    registry's to resolve (`default_settings_path`), since a vertical asking the registry for its
    own path would be an import cycle.

    A provider with no such setting names `config_key` instead: the key of `[remote_control]` in
    the operator's `config.toml` that keeps the choice (DEC-088). `states` is what the row walks,
    in its order; without a setting of the provider's there is nothing to leave to it.

    `cautions` says what each state a press can write opens or ends, drawn before the press
    (DEC-169), and `holds_for` which sessions it holds for, told with the result. `summary` is a
    sentence for the bot's page. An agent that declares none of them has its row alone.
    The words a row shows for each state stay in `application/remote_control_default.py`
    (DEC-091); the title is the vertical's, and so is `row`, the title of at most 30 cells for a
    list whose heading already says Remote Control.
    """

    title: str
    row: str
    port: Callable[[Path], RemoteControlDefaultPort] | None = None
    config_key: str | None = None
    states: tuple[RemoteControlDefault, ...] = (
        RemoteControlDefault.ON,
        RemoteControlDefault.OFF,
        RemoteControlDefault.PROVIDER_DEFAULT,
    )
    cautions: Mapping[RemoteControlDefault, str] = MappingProxyType({})
    holds_for: str = ""
    summary: str = ""

    def __post_init__(self) -> None:
        if (self.port is None) == (self.config_key is None):
            raise ValueError("a stored default lives in the provider's file or in config.toml")
        if self.config_key is not None and RemoteControlDefault.PROVIDER_DEFAULT in self.states:
            raise ValueError("config.toml holds on or off: there is no setting to leave it to")
        if self.cautions and set(self.cautions) != set(self.states):
            raise ValueError("a press is explained for each state it can write, or for none")


@dataclass(frozen=True, slots=True)
class VerifiedProgram:
    """The program a profile's pane must be verified to run before it gets any key (DEC-177).

    Declared by a vertical whose alias the vendor may repoint under a live pane. `name` is the
    reading stored for a verified pane, and what the surfaces show in place of the profile id.
    `label` is the program's full name, for the screen check's notice and `doctor`.
    `version_line` is a pattern the first line of its `--version` matches, so the screen check
    can tell that the alias still runs it. `environment` is what every launch of the profile
    adds, never read from anywhere.
    """

    name: str
    label: str
    version_line: str
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """One provider's declared capability set, keyed by its profile.

    `profile_id`, `glyph` and `name` are the three required fields — the identity half of the
    record.
    A descriptor with no identity attaches its capabilities to nothing, and one with no mark
    attaches them to a provider the surfaces cannot tell apart. Each *capability* defaults to
    `None` so a composition that wires only what a provider publishes constructs the honest
    record without ceremony; that default is also what separates the two halves, since an
    identity field has no honest absence to declare.
    """

    profile_id: ProfileId
    """The curated-agent profile this descriptor speaks for."""

    glyph: str
    """This provider's mark, for a surface with room for one character and not a name.

    Required, with no default, because DEC-009's "no third answer" argument applies: a
    provider that declared none would be one the owner cannot distinguish from another in the
    same project, which is the defect the field exists to remove — and a default would let a
    fifth vertical acquire that defect silently. It is the *token* only; the sentence around
    it belongs to whichever surface renders it (DEC-043), and no two providers may declare
    the same one.

    Not a capability, though it sits in the same record: there is no honest `None` here to
    read. That distinction is load-bearing for the contract kit, which drives capabilities
    from a requirements table and identity unconditionally.
    """

    name: str
    """What a surface with room for a word calls this provider, such as a launch button.

    Required for the reason `glyph` is (DEC-070): the vertical declares who it is, and no
    surface keeps a table of its own. It was a literal dict inside the Telegram adapter until
    BL-101, which left every other surface to reach into that module or spell its own.
    """

    permission_presets: tuple[PermissionPreset, ...] | None = None
    """The closed launch policies this provider supports; None means unavailable."""

    launch_permissions: LaunchPermissions | None = None
    """How this agent takes a preset as a launch argument, or None when it takes none that way.

    A provider that declares presets declares exactly one of this, `server_permissions` and
    `thread_permissions`. The first two are said once, before the agent starts; the last can be
    changed on a running session."""

    server_permissions: ServerPermissions | None = None
    """How a session's preset is set on its server before its pane opens, or None."""

    sessions: object | None = None
    """A factory over the live project-path mapping, and optionally each project's live
    worktree folders (`ProjectWorktreeFolders`, BL-116), returning the provider's
    conversation catalogue, or None when it exposes none."""

    usage: object | None = None
    """The provider's usage reader — read off its own files, per DEC-061 — or None when
    the provider publishes no usage at all. Absence is rendered, never estimated."""

    hooks: object | None = None
    """The provider name the hook-install surface accepts for this provider's hooks — the
    configuration value lives in the vertical's `hooks.py` — or None for a provider that
    takes no hooks."""

    activity: HookLicence | None = None
    """What this provider's activity hook may record (`HookLicence`), or None when it reports no
    activity events.

    The same value the vertical's `hooks.py` holds as `HOOK_LICENCE`, which is how the hook
    reaches it without constructing a descriptor. Typed, like `trust_dialog`, because it carries
    only strings and one predicate.
    """

    trust_dialog: TrustDialog | None = None
    """How this agent asks about folder trust, or None when it never asks.

    A capability with a real absence, and the `None` is what makes the surfaces honest in the
    one direction that costs something: `opencode` raises no such dialog on any host measured,
    so a Trust button on an `opencode` session would send arrow keys and an Enter into a live
    prompt with no question on it. DEC-009 — the absence is declared by the vertical, never
    inferred from a missing entry somewhere else.

    Typed, unlike its neighbours, because it carries no adapter: a `TrustDialog` is only
    strings, so naming it here pulls nothing into the ports layer that was not already here.
    """

    composer: ComposerScreen | None = None
    """How this agent draws its composer, or None when it declares none.

    What the prompt relay reads before it may type into a pane (DEC-099): a provider with no
    declaration is never typed into, because nothing can tell its idle composer from a running
    turn or a dialog. Typed, like `trust_dialog`, because it carries only strings.
    """

    confirm_resume: Callable[[str, Path], bool] | None = None
    """Whether this agent still holds conversation `id` for `folder`, asked before a restart
    resume launches it; None when the agent needs no such check (Task 4.2). Synchronous and
    may read files or run the agent's `--version`, so callers run it off the event loop."""

    limit_screen: LimitScreen | None = None
    """How this agent says a usage limit stopped it, or None when nothing was measured.

    Read twice (`ports.limit_screen`): its hint names the window a limit stop's own sentence
    names, and its markers are what the limit-screen watch looks for on the pane of an agent
    that publishes no limit event. A real `None` again: an agent with no declaration is never
    watched for a limit, and its stops -- if it reports any -- stay window-blind. Typed, like
    `composer`, because it carries strings and one pure function of a string.
    """

    context_screen: Callable[[str], ContextWindow | None] | None = None
    """Reads a session's context off one capture of its pane, or None for an agent whose `usage`
    reader finds the figures in its own files. That reader is asked first, and the pane only when
    it has none: an agent may report its figures now and then. The function answers None for a
    screen that does not draw them. A verified pane only (DEC-177); the reading is inferred
    (DEC-107)."""

    runtime: ProviderRuntime | None = None
    """The server, ask control and host pairing this provider declares, or None for none."""
    adopt_template: str | None = None
    """What a rollover types into this provider's successor, with `{handoff_id}` its only
    field, or None when its sessions do not roll over (DEC-115, DEC-122).

    The planning plugin's plan executor is reached by a different spelling in each agent --
    Claude Code's `/` command, Codex's `$` skill mention -- and a `/` typed into an agent
    declaring no command menu is refused by the guarded send. So the template is the
    vertical's fact. The rollable set is keyed by profile (`controls_key`). A `None` here, or
    a pane not verified to run the profile's `program`, keeps a session out of every rollover.
    Typed, like `trust_dialog`, because it is one string.
    """

    remote_control: HostRemoteControlSpec | None = None
    """The provider's host-level Remote Control with the words both surfaces draw it in, or None
    when the provider has no host-level toggle.

    The sixth field, added deliberately (DEC-070) rather than grown into: its subject is
    *this machine*. Claude's toggle is a pane
    action and lives on the terminal port instead, so claude declares None here and is not
    thereby less capable — the two are different subjects, not two depths of one
    capability."""

    turn_interrupt: InterruptKey | Callable[[Path, PresentConversation], TurnInterrupt] | None = (
        None
    )
    """How a running turn is ended without closing its session: the one key measured to do it, or
    a factory over the service's activity directory and the conversation the pane runs now, for
    an agent told over its own server. None
    for an agent whose `runtime` control interrupts, and for one with no safe way."""

    ask_answers: Callable[[AskAnswerContext], AskAnswers] | None = None
    """Reads and answers this agent's permission asks from outside its pane, or None for an agent
    whose `runtime` control does and for one that declares no way."""

    thread_watch: Callable[[ThreadWatchContext], ThreadWatch] | None = None
    """Hears from the agent's shared server when a session's turns start and end and when it waits,
    or None for an agent whose server does not tell a second client. It answers nothing."""

    standing_card: Callable[[str], str | None] | None = None
    """What tells the question on a styled capture from the next one, as a digest, for an agent
    that reports other asks while one question waits. None, as an answer, where a later report can
    only be a new question or the card cannot be told from another. None, as the field, for an agent
    whose every wordless report is a new question (DEC-190)."""

    thread_permissions: ThreadPermissions | None = None
    """Applies a permission preset to a running thread on the provider's shared server, or None
    when the provider takes no preset after launch.

    Codex's alone (2026-11-12, v0.70.0). A preset passed as a launch flag runs Codex's TUI off
    its shared daemon and so without Remote Control, so its presets are applied here instead, once
    the service knows the session's thread. Typed, because the port is a ports-layer protocol."""

    loaded_threads: LoadedThreads | None = None
    """The threads the provider's shared server has loaded, or None when it has no such server.

    Read as a sign that a pane opened another conversation, never as whose it is."""

    live_permissions: LivePermissionsFactory | None = None
    """The choices this provider offers on a running session and how one is applied by session,
    or None when the provider offers none.

    A real `None`: a provider whose presets are chosen only at launch, or a provider with no
    permission modes at all, declares that absence here and both surfaces offer no Permissions
    action on its running sessions (DEC-061, DEC-070). A provider with live choices builds the
    applier from the composition's context, since it may need the pane or the session's server."""

    daemon: AgentDaemon | None = None
    """The provider's turn-running process outside the pane, or None when its turns run in it.

    Codex's alone (2026-11-18): its shared app-server daemon runs every turn (v0.158 onwards)
    and is the process whose label decides whether Codex can start its sandbox."""

    action_required_title: Pattern[str] | None = None
    """The pane title the agent draws while an approval waits, or None for one that draws none.

    Antigravity's is the only sign of its asks: its hook tells of calls, not of questions.
    Codex's is a second one (BL-034, DEC-063): before codex-cli 0.154 its hook missed some
    approvals, so the title watcher infers the ask from this title; a hook's own report outranks
    it. Matched from the start of the title. Terminal metadata, not an upstream contract: a later
    release that drops it yields no inferred activity (BL-131)."""

    screen_check: ScreenCheck | None = None
    """How to start the agent with no login so a new version's screens can be checked, or None
    when it cannot reach its composer without one.

    Every agent reaches it: Codex, Claude and OpenCode with a dummy key or none (measured
    2026-12-06), Grok Build signed out (2026-12-20), Pi with no login (2026-12-23)."""

    limits_source: LimitsSourceSpec | None = None
    """The switch that decides whether, or from where, this provider's account limits are
    read, or None for a provider that has none (Codex's are always read, from its app server or
    its rollouts)."""

    key_store: KeySource | None = None
    """This agent's own login store, where it keeps a provider account's key, or None for an agent
    whose store holds no such key. The composition hands it to the accounts it lists (DEC-200)."""

    remote_control_default: RemoteControlDefaultSpec | None = None
    """The stored Remote Control default of this provider's next sessions, in its own settings file
    or in `config.toml`, or None for a provider with none (Claude and Antigravity have one)."""

    program: VerifiedProgram | None = None
    """The program this profile's panes must be verified to run, or None for a profile whose
    panes are read by its id alone.

    `cursor-agent` declares Grok Build, since the vendor has repointed that alias before. Shared
    code reads the declaration only through the registry's `program_table`, never by profile
    name.
    """

    model_defaults: ModelDefaults | None = None
    """How this agent takes a default model and effort, and the levels it accepts, or None when
    its record says `not offered` (`docs/acceptance-model-defaults.md`).

    The declaration is the vertical's fact (DEC-070): a launch agent carries curated launch
    words from `domain.profiles`, and an after-launch agent says so here for its own settings
    pass. A provider that offers none declares None, never an empty default.
    """

    message_route: Callable[[MessageRouteContext], MessageRoute] | None = None
    """Builds this agent's own way in for a message, or None for an agent whose messages are typed
    into its pane. Asked by the one chooser, `application.message_delivery`, and by no sender."""

    compact: Callable[[MessageRouteContext], SessionCompact] | None = None
    """Builds what asks this agent to compact a session's conversation from outside its pane, or
    None for one that is compacted only by its own `/compact`. Both surfaces offer the action by
    this."""

    last_answer: Callable[[MessageRouteContext], LastAnswerReader] | None = None
    """Builds what reads a session's last finished answer from this agent's server, or None for an
    agent that cannot be asked for it: the bot then shows its pane's screen instead."""

    telemetry_launch: TelemetryLaunchFactory | None = None
    """What a launch gains so that this agent exports its own events to the service
    (`ports.session_telemetry`), or None for an agent that exports none."""

    reserved_keys: frozenset[str] = frozenset()
    """The tmux key names this provider's own agent binds, which a console must pass through.

    The F-key console binds function keys as tmux **root** bindings on its socket, and a root
    binding takes that key from every pane on that server — including a pane whose agent had
    already bound it. OpenCode (`model_cycle_recent`) and Grok Build bind `F2`, so each reserves
    that one key: plain `F2` opens Settings, and the prefix followed by `F2` reaches their panes
    (DEC-178). The others bind no function key and declare the empty set. The console learns
    this here and nowhere else (DEC-070): the provider that took the key is the one that knows
    it took it.

    **tmux's spelling, not Textual's.** `F1`…`F12`, capital `F`, because these values are
    handed to `tmux bind-key` and `send-keys`. The TUI writes the same keys `f1`…`f12`, and the
    two spellings live in one codebase; tmux does not resolve the lowercase form, and the
    failure it produces is silent — a binding that matches nothing, on a key the pane was
    supposed to receive.

    Neither identity nor a capability, and the default is where the difference shows. An empty
    reservation is a **declared answer** — this provider binds nothing the console would take —
    not the absence DEC-061 describes, where a host wired nothing and says so with a `None` a
    frontend reads with `is None`. Admitting `None` here would make `frozenset()` and `None`
    two spellings of one answer; the argument is written out in full, with what it costs, in
    `tests/architecture/test_descriptor_fields_are_pinned.py`.

    A `frozenset[str]` pulls nothing into the ports layer, exactly as `TrustDialog`'s
    strings do, so it is typed rather than loose like its capability neighbours.
    """

    note_rollover: bool = False
    """Whether this provider's sessions may roll over with a note: the agent is asked to write a
    handoff note and a fresh session is asked to read it (BL-119, DEC-122).

    A flag, not a capability: `False` is the declared answer, never DEC-061's absence, so it
    admits no `None`, as `reserved_keys` admits none. All declare `True` but Antigravity: a
    provider whose agent was never measured carrying on from a note declares `False` (Pi has
    been measured since 0.100.0; Antigravity has not), and neither surface offers the action
    on its sessions.
    """

    marks_unreported: bool = False
    """Whether a running session's row says `activity not reported` while none of this project's
    hooks are in the agent's settings. A flag like `note_rollover`: `False` is an answer."""

    limits_layout: RowLayout | None = RowLayout.WINDOWS
    """How the row of this agent's own plan is laid out, or None for an agent that publishes no
    account limits (Pi): it is no account and has no row."""

    message_inbox: str = ""
    """The folder under the activity directory with this agent's inboxes, one per session
    (`ports.message_inbox`). A launch and a resume make the session's own and name it to the pane.
    Empty for an agent that takes no message from a file. How its messages travel is
    `message_route`'s to say, so this is no capability of its own."""

    step_source: str = ""
    """What names a step of this agent's as it works, in words ("its daemon"), and so whether its
    session's page can say what it is doing now (`ports.current_step`). Empty for an agent that
    tells no step: its file is never read. How a step is heard is the vertical's own."""

    @property
    def interrupts(self) -> bool:
        """Whether a running turn can be ended with its session kept, either way."""
        controlled = self.runtime is not None and self.runtime.control is not None
        return controlled or self.turn_interrupt is not None


def capability_fields() -> tuple[str, ...]:
    """Which of this record's fields are capabilities, as opposed to identity.

    The predicate is structural rather than a list of names to keep updated: a capability
    is a field whose default is `None`, because DEC-061 is what makes it one — absence is a
    *declared* answer a frontend reads with `is None`, so a field with no such absence to
    declare is identity (`profile_id`, `glyph`, `name`), required and always present.

    It lives here, beside the dataclass, because it is a statement about this record and not
    about any one caller's use of it. Two test modules gate the provider-contract kit on
    exactly this set — every capability of every provider must carry a requirements
    declaration — and they held one copy of the predicate each. The copies agreed on the day
    they were written; nothing made them keep agreeing, and each called itself "the"
    capability set.
    """
    return tuple(
        field.name
        for field in fields(ProviderDescriptor)
        if field.default is None and field.default_factory is MISSING
    )
