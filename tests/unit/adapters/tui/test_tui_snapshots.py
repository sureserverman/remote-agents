"""A committed visual baseline for every position the local surface can be in.

The rest of this directory asserts *behaviour* — that a key issues a command, that a
rendered row decodes to an action. None of it asserts what the owner actually sees, so a
refactor that drops a state explanation from a detail screen, reorders a confirm's rows so
the destructive one rests under the cursor, or renders an error into a pane nobody displays
passes every one of those tests. This file is the net for that class, and it exists before
the structural refactor that would otherwise spring it silently.

`pytest-textual-snapshot` is deliberately not used: 1.1.0 hard-pins `syrupy==4.8.0`, whose
metadata caps `pytest<9.0.0`, and this project pins `pytest==9.1.1`. Textual's own
`App.export_screenshot()` returns the same SVG the plugin would capture, and it is
deterministic by construction — Rich derives the document's `unique_id` from a `zlib.adler32`
hash of the rendered segments and the title rather than from a random value
(`rich/console.py:2475`), so identical content at an identical size yields a byte-identical
file.

Five things must be pinned for that determinism to hold, and all five are done below.
Three are *environment* dependencies and two are *wall-clock* ones; the distinction matters
because only the latter two flake on a machine that is merely busy, while the former three
flake on a machine that is merely configured differently:

1. **Terminal size** (`_SIZE`), because the SVG encodes pixel geometry — an environment
   dependency, not a clock one: unpinned, every baseline would encode whoever last ran it.
2. **The theme** (`_THEME`). `TEXTUAL_THEME` is read into `constants.DEFAULT_THEME` at import
   time, so a developer who exports it renders every colour differently. Unpinned,
   `TEXTUAL_THEME=textual-light` fails all 30 at once — and the documented remedy for a mass
   failure is to regenerate, which would silently replace the whole net with one person's
   theme.
3. **Colour output.** Rich honours `NO_COLOR` when `export_screenshot` builds its console, so
   that variable alone also fails all 30.
4. **The age column.** `application.relative_time.age()` renders `datetime.now(UTC) -
   created_at`, so every fixture record is stamped five minutes ahead (`_stamped`) and the
   clamp renders a stable `0s ago` (it read `0m ago` until BL-149 put sub-minute ages in
   seconds). Records were stamped at the time of the run before then, which is why the
   sub-plan-4 humanization — minutes, then hours, then days — moved **no baseline at all**,
   despite the plan naming it as this decomposition's one deliberate re-baseline: a record
   stamped now was under a minute old under either rendering, so the pinning that made these
   files deterministic also made them blind to the change. A change to how a *young* age
   renders moves all of them at once, as BL-149's seconds did.

**One hole in this net remains, disclosed because a green suite here reads as "the surface is
unchanged" and for that hole it means nothing of the kind.** Part of sub-plan 4's colour-token
work still moves no baseline: `$foreground` on `#status` is already the default, `$surface` on
the output pane equals the screen's own background, and `$text-muted` reaches only a disabled
empty-state row. `test_status_region.py` carries the assertion instead — it resolves the
rendered colour under two themes that genuinely differ and requires them to differ, which a
hex literal cannot satisfy.

The two gaps that stood beside it are what the state axis below closed, and they are the
reason BL-010 was worth paying for. **Severity is captured:** `AREAS_UNREADABLE`,
`SESSIONS_STORE_FAILURE` and `PROJECT_SESSIONS_GONE` render an error status, so deleting the
`-error` rule moves them. `$warning` still reaches no status row in any capture, because the
only warning-severity feedback on these paths is a toast and `run_test` leaves notifications
disabled. **And the empty renders are covered:** `SESSIONS_EMPTY` baselines the empty-state row
that `test_empty_states.py` used to assert alone.
5. **The input cursor.** A focused `Input` runs a 0.5s wall-clock blink timer
   (`textual/widgets/_input.py:723`), so a capture taken more than half a second after
   focus renders the cursor in the opposite state. `_assert_snapshot` sets `cursor_blink =
   False` on every input first, which pauses that timer and forces the cursor visible
   (`_input.py:527`). Three baselines depend on this — `PROJECTS`, `NAME` and `RENAME` — and
   without it they would pass locally and flake on a loaded machine, which is precisely the
   failure this file exists to prevent rather than reproduce.

Regenerate with `REMOTE_AGENTS_SNAPSHOT_UPDATE=1`, then **read the diff** — an unreviewed
re-baseline turns this file from a net into a rubber stamp.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from difflib import unified_diff
from pathlib import Path

import pytest
from backends import (
    FakeHostPairingService,
    SessionUseCaseDouble,
    accounts_of,
    backend_for,
    codex_host,
    declared_limits,
    declared_remote_defaults,
)
from keyed_accounts import FakeKeys, FakeSwitch, KeyedAccount
from textual.widgets import Input
from tui_positions import position

from remote_agents.adapters.accounts.registry import account_descriptors
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import ALL_SCREENS
from remote_agents.application.limit_accounts import LimitAccountSetting
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.session_queue import QueueEntry
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProfileResumeCapability,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
    RemoteControlState,
)
from remote_agents.ports.agent_activity import (
    ActivityConfidence,
    ActivityKind,
    AgentActivity,
)
from remote_agents.ports.agent_control import FormField, FormOption, PendingForm
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    ContextWindow,
    LimitsAbsence,
    LimitsNote,
    ResetGrant,
    ResetInventory,
    UsagePart,
    UsageWindow,
)
from remote_agents.ports.limit_account import AccountId, AccountLimits, Count, Money, RowLayout

_SNAPSHOTS = Path(__file__).parent / "snapshots"


def _as_drawn(sentence: str) -> str:
    """One line of pane text as a baseline actually stores it.

    An exported SVG holds one `<text>` element per run and joins the cells with `&#160;`, so
    a plain `grep 'No agent limits reported'` over these files cannot match however wrong the
    baseline is. The plan's own gate check for this task was that grep, and it passed before
    any work was done -- a guard that reads nothing. This is the same claim written so that it
    can fail.
    """
    return sentence.replace(" ", "&#160;")


_UPDATE = os.environ.get("REMOTE_AGENTS_SNAPSHOT_UPDATE") == "1"
# Pinned because the SVG encodes pixel geometry: a different terminal size is a different
# file, so an unpinned size would make every baseline depend on whoever last ran it.
_SIZE = (100, 30)
# Pinned for the same reason as the size, and found the same way: `TEXTUAL_THEME` or
# `NO_COLOR` in the environment re-renders every colour in the document, failing all 30
# baselines at once and inviting a regeneration that would bake one person's terminal
# configuration into the net. The surface's own default theme since the 2026-09-02 redesign;
# the light theme is baselined too, below, on the dashboard at two sizes.
_THEME = "relay-night"

# The redesign's two themes at the two sizes its handoff names, on the one position that shows
# every pane at once. `(theme, width, height)`, each committed as `DASHBOARD_<theme>_<w>x<h>`.
_THEMED_DASHBOARDS = (
    ("relay-night", 80, 24),
    ("relay-night", 100, 30),
    ("relay-night", 120, 40),
    ("relay-night", 200, 50),
    ("relay-day", 80, 24),
    ("relay-day", 100, 30),
    ("relay-day", 120, 40),
    ("relay-day", 200, 50),
)


def _themed_name(theme: str, width: int, height: int) -> str:
    return f"DASHBOARD_{theme}_{width}x{height}"


# The fifteen positions, by the name each screen declares and each baseline is committed
# under. A literal tuple rather than a derived one on purpose: deriving it from `ALL_SCREENS`
# would make the suite agree with the code by construction, so a position that lost its
# baseline would stop being compared instead of failing. `test_every_position_has_a_baseline`
# below is what ties this list back to the registry.
_POSITIONS = (
    "DASHBOARD",
    # The console's three pane positions, each with a baseline of its own. `SESSIONS_PANE`
    # subclasses the sessions screen and composes the same body, but its status says
    # something different because Enter means something different there — so one shared
    # baseline would have covered one of the two renders while appearing to cover both.
    "PROJECTS",
    "SESSIONS_PANE",
    "LIMITS_PANE",
    "FEED",
    # The one position reached from every other by a single key rather than from a parent.
    # Its capture is wired to all three of its capabilities on purpose -- see
    # `_settings_context`, which is also where the reason it needs a host of its own is -- so
    # the baseline is a picture of the screen rather than of five rows saying "unavailable".
    "SETTINGS",
    # An account's step in Settings, with a key half typed: the picture is of its mask.
    "ACCOUNT_KEY_STEP",
    "MODEL_NAME",
    "PERMISSIONS",
    "PROJECT_SESSIONS",
    "PROFILES",
    # Between the agent and its launch, only on contention (BL-116).
    "MODE",
    # A project's schedules and the making of one (DEC-114), both reached from its sessions.
    "SCHEDULE",
    "SCHEDULES",
    "AREAS",
    "NAME",
    "PROJECT_REVIEW",
    "SESSIONS",
    "SESSION_DETAIL",
    # The console's answer to a pending form: one field per screen, then a review.
    "SESSION_FORM",
    # The typed step that stands in for one queued message.
    "QUEUE_REPLACE",
    "RENAME",
    "FORCE_MODAL",
    "INSPECT",
)

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_OTHER = CatalogProject("opaque-other", "other-thing", "dev-area", "Unregistered")
# Fixed rather than minted per run, which `SessionId.new()` did until the state axis below
# needed it. Fifteen position baselines never rendered the raw id — `SessionDetailScreen`
# overwrites the breadcrumb with the record's display identity as soon as it reads one — but
# the SESSION_DETAIL_MISSING state has no record to read, so the bare id stays in the header
# and a freshly minted UUID would write a different SVG on every run.
_SESSION_ID = SessionId.parse("00000000-0000-0000-0000-000000000001")


async def settle(app, pilot, *, tries: int = 20) -> None:
    """Pump until the cursor has been drawn on a row, then let the caller capture.

    `show_choices` schedules a second cursor pass via `call_after_refresh`, so the screen is not
    final the instant the driving coroutine returns. On most screens one `pause()` covers it.
    On AREAS and PROJECT_REVIEW it did not reliably: those two are the only screens whose
    entry path crosses a worker thread (`available_areas`, `creator.create`), and that extra
    hop changes how much work a single pause drains — which showed up as roughly 1 failure in
    6 full-directory runs, on those two screens and no others.

    Waiting on the condition rather than adding another `pause()` or a sleep: the thing being
    waited for is "the highlight has been applied", so that is what this asks about. With
    `OptionList` that is a single reactive on the widget rather than a flag on a mounted row
    per option — `show_choices` sets it synchronously now, so this usually returns on the first
    pause, but it still waits on the real condition and nothing here is wall-clock dependent.

    The early return is the screen that legitimately never highlights: a list with no rows.
    (PROJECTS used to be a second one, its keyboard resting in the filter; since the redesign
    it rests on the rows with the cursor drawn, like every other list.)

    **Then the picture has to stand still.** The key bar is drawn after the rows, and one `pause()`
    does not promise it: it ends when the process used no CPU for a moment, which is also how a
    process looks that was given none. Cutting that wait short gives the failure CI had at 0.96.0.
    """
    from textual.widgets import OptionList

    for _ in range(tries):
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        if not choices.options or choices.highlighted is not None or not choices.has_focus:
            break
    last, unchanged = app.export_screenshot(), 0
    for _ in range(tries):
        await pilot.pause()
        now = app.export_screenshot()
        unchanged = unchanged + 1 if now == last else 0
        if unchanged == 2:
            return
        last = now


def _stamped() -> datetime:
    """A fixture's moment: five minutes ahead, so `age()` clamps it to `0s ago` on every run.

    Ages under a minute read in seconds (BL-149), so a record stamped exactly now would read
    `1s ago` on a render that lands a second late; a moment ahead of the clock reads as new
    (the clamp in `relative_time`) for as long as a capture can take.
    """
    return datetime.now(UTC) + timedelta(minutes=5)


def _record(
    state: SessionState = SessionState.RUNNING,
    orphan_provenance: OrphanProvenance | None = None,
) -> SessionRecord:
    """A session stamped by `_stamped()`, so `age()` renders a stable `0s ago` in the baseline.

    **The slug is the project's `opaque_id`, because that is what the store actually holds.**
    It read `"existing"` -- the catalogue's *name* -- until Stage 1, which made the naming
    join a no-op here and left all 34 baselines blind to the one change that stage makes.
    They passed unmoved, which is the most expensive way for a net to be wrong: it reports
    the render it never drew. A fixture that disagrees with production is not a simpler
    fixture, it is a different subject.
    """
    return SessionRecord(
        _SESSION_ID,
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-existing", "claude", "regular", 1),
        state,
        _stamped(),
        orphan_provenance=orphan_provenance,
    )


# The one reference `_Conversations.catalogue` renders and `resolve_for_resume` resolves.
# Shared so the two fakes cannot drift apart, and so driving the resume flow does not have to
# build a throwaway summary just to read a constant off it.
_REFERENCE = ConversationReference("c-" + "0" * 14 + "01")


def _summary() -> ConversationSummary:
    return ConversationSummary(
        _REFERENCE,
        ProfileId("claude"),
        ProjectId("opaque-existing"),
        ConversationState.RESUMABLE,
        _stamped(),
        description="a saved conversation",
    )


@dataclass(slots=True)
class _Launcher(SessionUseCaseDouble):
    record: SessionRecord = field(default_factory=_record)
    # Three knobs the state axis needs, each defaulting to the happy path so the fifteen
    # position baselines are still driven by the launcher they have always been driven by.
    # `records=()` empties the list; `list_error` makes the store read raise, which is the
    # one and only trigger for `report_store_failure`.
    records: tuple[SessionRecord, ...] | None = None
    list_error: Exception | None = None
    #: What `copy_attach` hands back. The default is the writable form a live pane earns; the
    #: PRESERVED attach case swaps in the read-only one, because DEC-021 makes the *command*
    #: the difference between the two states rather than the presence of the row.
    attach: str = "tmux -L remote-agents attach-session -t =ra-session:"

    def _listing(self) -> tuple[SessionRecord, ...]:
        return (self.record,) if self.records is None else self.records

    async def refresh_readiness(self):
        return self._listing()

    async def list_sessions(self):
        if self.list_error is not None:
            raise self.list_error
        return self._listing()

    async def copy_attach(self, _session_id):
        return self.attach

    async def remote_control_state(self, _session_id) -> RemoteControlState:
        """The confirmation's reading. UNKNOWN, which DEC-003 sends to ACTIVE."""
        return RemoteControlState.UNKNOWN

    async def set_remote_control(self, _command):
        return RemoteControlState.ACTIVE


@dataclass(slots=True)
class _QueueLauncher(_Launcher):
    """`_Launcher` with one prompt in the agent's own queue, so QUEUE_REPLACE has a row."""

    async def queued(self, _session_id):
        return (QueueEntry(item_id="in_snapshot", delivery="queue", text="a message to replace"),)


@dataclass(slots=True)
class _FormLauncher(_Launcher):
    """`_Launcher` with one form pending, so SESSION_FORM has a question to draw.

    Only the SESSION_FORM position uses this, through `_POSITION_CONTEXTS`: a form left pending
    on the shared launcher would put an Answer question row on the SESSION_DETAIL baseline and
    on every modal captured over it, which would be a picture of the fixture rather than of the
    renderer each of those baselines exists to pin.
    """

    async def pending_form(self, _session_id):
        return PendingForm(
            form_id="frm_snapshot",
            title="Questions",
            fields=(
                FormField(
                    key="q0",
                    type="string",
                    title="Target",
                    description="Which target should the drill use?",
                    options=(
                        FormOption("local", "Local machine", "this host only"),
                        FormOption("remote", "Remote host"),
                    ),
                    custom=True,
                ),
                FormField(
                    key="q1",
                    type="string",
                    title="Mode",
                    options=(FormOption("fast", "Fast"), FormOption("safe", "Safe")),
                ),
            ),
        )


@dataclass(slots=True)
class _Creator:
    #: Raised out of `available_areas` for the AREAS_UNREADABLE state. The screen reads the
    #: development root on a worker thread, so this is what an unreadable root looks like
    #: from the surface's side of that hop.
    error: Exception | None = None

    def available_areas(self):
        if self.error is not None:
            raise self.error
        return ("dev-area", "infra")


@dataclass(slots=True)
class _Conversations:
    async def catalogue(self, query):
        return ConversationCataloguePage((_summary(),), query.page, 1)

    async def resolve_for_resume(self, reference):
        return ResolvedConversation(_summary(), ProviderConversationId("abc123"))

    async def capabilities(self):
        return (
            ProfileResumeCapability(
                ProfileId("claude"),
                catalogue_available=True,
                selected_resume_available=True,
            ),
        )


#: What the feed panes draw. Stamped by `_stamped()` for the same reason `_record` is: `age()`
#: renders "0s ago" and the SVG stays byte-stable across runs.
#:
#: Wired at all because it was not, and that made the FEED and DASHBOARD baselines blind to
#: the whole of the feed's render -- they could only ever capture the empty state, so a row
#: format, an identity and an elision were all outside the net that exists to catch them. The
#: same defect Task 1.5 found in this file's session fixture, in a second place.
#:
#: The long detail is deliberate: it is what proves the row is *cut* rather than wrapped, and
#: a wrapped row is the defect the live capture at Preflight showed.
#: What the limits pane draws. Wired for the reason `_activities` above is, and against the
#: same defect: without it the DASHBOARD baseline could only ever capture the pane's *empty*
#: sentence, so the row format, the borrowed-cache stamp and the pane's fitted height were all
#: outside the net that exists to catch them. The new pane reintroduced exactly the blindness
#: the comment above records having fixed for the feed.
#:
#: Claude's line is the long one on purpose: it carries both windows and the `via` stamp, so a
#: baseline taken at the captured width is what pins whether that stamp survives the render at
#: all -- which it did not, until the pane stopped clipping.
#: What the session rows' context gauges draw. Wired for the reason `_limits` and `_activities`
#: are, and against the same defect a third time: without it the DASHBOARD baseline captured
#: session rows with no gauge at all -- the whole of Stage 3's deliverable outside the net that
#: exists to catch a render. It matters here in particular because at this file's 100x30 the
#: sessions pane is 36 columns and the row wraps, so the gauge lands as the tail of a second
#: line with nothing to spare.
def _session_usage():
    async def read(session_id):
        return AgentUsage(context=ContextWindow(560_000, 1_000_000, limit_declared=True))

    return read


def _limits() -> tuple[AgentLimits, ...]:
    return (
        AgentLimits(
            ProfileId("claude"),
            (UsageWindow("5h", 4.0), UsageWindow("week", 49.0)),
            stale_source="status-line cache",
        ),
        AgentLimits(ProfileId("codex"), (UsageWindow("week", 61.0),)),
    )


def _limits_reader():
    async def read() -> tuple[AgentLimits, ...]:
        return _limits()

    return read


#: What the limits pane's host line draws. Wired for the reason `_limits` and `_activities`
#: are, and against the same defect a fourth time: unwired, the field is `None` and the DASHBOARD
#: and LIMITS_PANE baselines could only ever capture the line's *absent-capability* sentence --
#: so its placement under the plan rows, and the pane's height with one more line in it, would
#: both be outside the net that exists to catch a render.
#:
#: CONNECTED rather than a failure reading, because that is the state a working host rests in;
#: the six readings' wording is asserted string-by-string in
#: `tests/unit/adapters/tui/test_tui_host_remote_control.py`, which is where an axis of six
#: belongs rather than as six more SVGs.
class _HostRemoteControl:
    async def status(self) -> HostRemoteControlStatus:
        return HostRemoteControlStatus.observed(
            HostConnection.CONNECTED, server_name="Paisleys-Blender"
        )


#: What the Settings screen's Claude Remote Control row reads. `PROVIDER_DEFAULT` rather than
#: `ON` or `OFF`, for the reason `_Launcher.remote_control_state` answers UNKNOWN: it is the
#: state a host nobody has touched rests in, so it is the render an owner is most likely to
#: meet. It is also the reading whose *wording* the row's own module argues hardest about --
#: "Claude's default", never any form of off, because an unset key resolves to an account
#: default measured to be on -- and a baseline is the one artefact that can photograph a word.
class _ClaudeRemoteControlDefault:
    async def read(self) -> RemoteControlDefault:
        return RemoteControlDefault.PROVIDER_DEFAULT


#: What the Settings screen's limits-source row reads. `usage-api` rather than the default hop,
#: and the choice is the same one `_limits` makes for Claude's line: this is the long label --
#: it names the credential read and the outbound call, because neither is visible after the
#: press -- so a capture at this file's hundred columns is what settles whether that warning
#: survives the render at all. The short `status-line` label could not fail to fit.
class _ClaudeLimitsSource:
    async def read(self) -> str:
        return "usage-api"


class _CursorLimitsSource:
    async def read(self) -> str:
        return "off"


class _OpenCodeLimitsSource:
    async def read(self) -> str:
        return "off"


class _EarlyResetNotice:
    async def read(self) -> str:
        return "1h"


class _Switch:
    """A stored on/off Settings switch, answering the default production reads on a fresh
    config: `resume_after_limit` and `resume_interrupted` on, `auto_rollover` off."""

    def __init__(self, value: bool) -> None:
        self._value = value

    async def read(self) -> bool:
        return self._value


def _activities() -> tuple[AgentActivity, ...]:
    return (
        AgentActivity(
            str(_SESSION_ID),
            ActivityKind.NEEDS_ANSWER,
            "May I push the branch and open a pull request against main?",
            _stamped(),
            ActivityConfidence.REPORTED,
        ),
        AgentActivity(
            str(_SESSION_ID),
            ActivityKind.COMPLETED,
            "Baseline landed and the plan is amended with the real number. " * 6,
            _stamped(),
            ActivityConfidence.REPORTED,
        ),
        AgentActivity(
            "deadbeef-0000-0000-0000-000000000000",
            ActivityKind.NEEDS_ANSWER,
            None,
            _stamped(),
            ActivityConfidence.INFERRED,
        ),
    )


def _activity_reader() -> Callable[[], Awaitable[tuple[AgentActivity, ...]]]:
    """A reader that returns the *same* observations every time it is called.

    `_activities()` stamps `datetime.now(UTC)`, and a row's id is composed of its session,
    kind and `observed_at` -- so a reader that rebuilt them would mint a new id on every
    repaint. Nothing depended on that until the feed gained an *open* row, which is matched
    by id: the expansion was set on one key and redrawn against another, so FEED_EXPANDED
    captured a pane with nothing expanded in it. Third occurrence of this fixture shape in
    this stage; production is unaffected, because `observed_at` comes from the store.
    """
    observations = _activities()

    async def reader() -> tuple[AgentActivity, ...]:
        return observations

    return reader


def _context(
    *,
    state: SessionState = SessionState.RUNNING,
    launcher: object | None = None,
    creator: object | None = None,
    conversations: object | None = None,
    capture=None,
    activity_feed=None,
    limits=None,
    usage=None,
    accounts: tuple[str, ...] = ("claude", "codex"),
) -> TuiContext:
    """The collaborators every capture is driven against.

    The four overrides exist for the state axis, and each one defaults to the collaborator
    the position axis has always used — so a state case says exactly which collaborator it
    bends and nothing else, and the fifteen position baselines cannot move because a state
    case needed a different fake.
    """
    launcher = _Launcher(record=_record(state)) if launcher is None else launcher
    return TuiContext(
        backend=backend_for(
            sessions=launcher,  # type: ignore[arg-type]
            projects=_Creator() if creator is None else creator,  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT, _OTHER),
            catalogue=(_PROJECT, _OTHER),
            capture=(lambda _session_id: _captured()) if capture is None else capture,
            conversations=_Conversations() if conversations is None else conversations,  # type: ignore[arg-type]
            activity_feed=_activity_reader() if activity_feed is None else activity_feed,
            limits=_limits_reader() if limits is None else limits,
            limit_accounts=accounts_of(*accounts),
            host_remote_controls=codex_host(_HostRemoteControl()),
            # Wired here, not only in `_settings_context`, because the limits pane draws
            # `remote_control_default_line` directly above its host line -- so leaving it out
            # made DASHBOARD, LIMITS_PANE and the four themed dashboards photograph a row
            # reading `unavailable`, which is a picture of the fixture rather than of the
            # product. That is the defect this file's comments on `_limits`, `_activities` and
            # `_session_usage` each record fixing before; this is its fourth instance and it
            # arrived with the row itself (sub-plan 02, Stage 2).
            #
            # `PROVIDER_DEFAULT` rather than a decided state, for two reasons. It is what an
            # untouched host rests in, so it is the reading most owners' dashboards actually
            # show. And it is the *long* label, so the 80x24 captures record the truncation
            # this row really has at that width (`· Claude's default` is 40 cells against a
            # 28-cell pane) rather than hiding it behind a state that happens to fit.
            remote_control_defaults=declared_remote_defaults(claude=_ClaudeRemoteControlDefault()),
            usage=_session_usage() if usage is None else usage,
        ),
        profiles=(
            ProfileAvailability("claude", True),
            ProfileAvailability("codex", False, "not installed on this host"),
        ),
        attach_argv=lambda session_id: (
            "tmux",
            "-L",
            "remote-agents",
            "attach-session",
            "-t",
            f"={session_id}",
        ),
    )


#: An account that takes a key, with one in Pi's store and one of the owner's own.
_OLLAMA = KeyedAccount(
    switch=FakeSwitch("on"), agents=("Pi's key",), keys=FakeKeys({"ollama-cloud": "-"})
)


class _ModelDefaultsPort:
    async def read(self, profile_id):
        return None, None

    async def write_model(self, profile_id, value):
        pass

    async def write_effort(self, profile_id, value):
        pass


def _settings_context() -> TuiContext:
    """The host the SETTINGS capture is driven against: every host row wired.

    **Why this position gets a context of its own, when every other one shares `_context`.**
    One reason only, and it is narrower than the first version of this docstring claimed:
    The limits switches are read by the Settings screen and by nothing else that is
    baselined, so wiring it into the shared host would be arranging a capability no other
    capture renders.

    **The other row is not like that, and the difference cost six baselines.**
    Claude's stored Remote Control default is drawn by the limits pane too, directly above its host
    line -- so wiring it *only* here left DASHBOARD, LIMITS_PANE and all four themed
    dashboards photographing a row that read `unavailable` on a host where production always
    wires it: a picture of the fixture rather than of the product, and the same defect the
    comments on `_limits` and `_activities` describe having fixed twice before. It is wired in
    `_context` above now and those six were re-captured, so this function no longer carries it
    for the capture's sake; it stays named here only because this context is built by
    `replace` over one that already supplies it.

    The rule the episode leaves behind: a capability wired for one position is a capability
    every other baseline is asserting the *absence* of. Wire it where the screens that render
    it can see it, or a green suite means only that the fixture has not changed.

    `replace` rather than the `backend_for` parameters, which do now exist -- the missing ones
    were added on 2026-09-15, in the same change, precisely because this file could not reach
    them. Left as it is because a field set on the frozen dataclass afterwards is the same
    composition either way; new call sites should prefer the parameters.
    """
    context = _context()
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.model_defaults import ModelDefaultSettings
    from remote_agents.application.permission_presets import PermissionSettings
    from remote_agents.domain.profiles import PermissionPreset

    class PermissionSetting:
        async def read(self, profile_id):
            return PermissionPreset.APPROVE_FOR_ME

        async def write(self, profile_id, value):
            pass

    return replace(
        context,
        backend=replace(
            context.backend,
            remote_control_defaults=declared_remote_defaults(claude=_ClaudeRemoteControlDefault()),
            host_pairing=FakeHostPairingService(),
            # Every declared switch, for the rule above: production wires each one, so a
            # baseline missing one would photograph a screen no host shows.
            limit_accounts={
                **declared_limits(
                    claude=_ClaudeLimitsSource(),
                    cursor_agent=_CursorLimitsSource(),
                    opencode=_OpenCodeLimitsSource(),
                ),
                _OLLAMA.account: _OLLAMA.setting,
            },
            # The three stored switches, for the same rule: production wires each one
            # unconditionally (`composition/backend.py`), so `unavailable` is never its row.
            resume_after_limit=_Switch(True),
            early_reset_notice=_EarlyResetNotice(),
            auto_rollover=_Switch(False),
            resume_interrupted=_Switch(True),
            permission_presets=PermissionSettings(
                PermissionSetting(),
                profiles={
                    ProfileId(name): tuple(PermissionPreset)
                    for name in ("claude", "codex", "cursor-agent")
                },
                names={
                    ProfileId("claude"): "Claude",
                    ProfileId("codex"): "Codex",
                    ProfileId("cursor-agent"): "Grok",
                },
            ),
            model_defaults=ModelDefaultSettings(
                _ModelDefaultsPort(),
                declarations={
                    d.profile_id: d.model_defaults
                    for d in provider_descriptors()
                    if d.model_defaults is not None
                },
                names={d.profile_id: d.name for d in provider_descriptors()},
            ),
        ),
    )


def _sessions_pane_context() -> TuiContext:
    cursor = _record()
    shown = replace(
        cursor,
        session_id=SessionId.parse("00000000-0000-0000-0000-000000000002"),
        display=replace(cursor.display, sequence=2, custom_label="release"),
    )

    async def displayed() -> SessionId:
        return shown.session_id

    return replace(
        _context(launcher=_Launcher(records=(cursor, shown))), console_displayed_session=displayed
    )


def _queue_context() -> TuiContext:
    """The QUEUE_REPLACE position's host: the shared context with one prompt queued."""
    return _context(launcher=_QueueLauncher())


def _form_context() -> TuiContext:
    """The SESSION_FORM position's host: the shared context with a form pending.

    Nothing else in that context changes, so the capture is the form screen drawn by the same
    launcher the detail positions use.
    """
    return _context(launcher=_FormLauncher())


#: The positions whose capture needs a host `_context` does not build, by name.
#:
#: A mapping rather than a branch in the test so that the exception is declared beside the
#: reason for it instead of hidden in the driver.
_POSITION_CONTEXTS: dict[str, Callable[[], TuiContext]] = {
    "SESSIONS_PANE": _sessions_pane_context,
    "SETTINGS": _settings_context,
    "PERMISSIONS": _settings_context,
    "ACCOUNT_KEY_STEP": _settings_context,
    "MODEL_NAME": _settings_context,
    "SESSION_FORM": _form_context,
    "QUEUE_REPLACE": _queue_context,
}


async def _captured() -> str:
    return "the agent said something\nand then something else\n"


def _assert_snapshot(app: RemoteAgentsTui, name: str) -> None:
    """Compare this screen against its committed baseline.

    A missing baseline is a **failure** outside update mode, never a silent write. Writing
    one on demand would make the first run of any new case pass against a file it had just
    produced, which is the one way a snapshot suite can be green and prove nothing.
    """
    # Pin the cursor before capturing. Setting this reactive pauses the blink timer and
    # forces the cursor visible, so a screen with a focused input renders identically
    # whether the capture lands 10ms or 10s after focus.
    for entry in app.screen.query(Input):
        entry.cursor_blink = False

    # A fixed title rather than the app's own: the title is hashed into the SVG's element
    # ids and rendered into its header, so deriving it from app state would couple every
    # baseline to the header's contents.
    # Rich emits an indentation-only line between these two SVG groups.
    # Ignore that separator on capture and on older baselines, never inside text.
    def normalize(svg: str) -> str:
        return svg.replace("</g>\n        \n    <g transform=", "</g>\n\n    <g transform=")

    svg = normalize(app.export_screenshot(title=name))
    path = _SNAPSHOTS / f"{name}.svg"
    if _UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(svg, encoding="utf-8")
        return
    if not path.exists():
        raise AssertionError(
            f"no baseline for {name!r}. Generate it with "
            f"REMOTE_AGENTS_SNAPSHOT_UPDATE=1 and review the SVG before committing."
        )
    baseline = normalize(path.read_text(encoding="utf-8"))
    if baseline != svg:
        # Without the generated ids, which are another number for any change at all.
        was, now = (
            re.sub(r"terminal-\d+", "terminal", text).splitlines() for text in (baseline, svg)
        )
        changed = list(unified_diff(was, now, "baseline", "now", lineterm="", n=0))
        raise AssertionError(
            f"{name} no longer renders as its baseline. If the change is intended, "
            f"regenerate with REMOTE_AGENTS_SNAPSHOT_UPDATE=1 and review the diff.\n"
            + "\n".join(line[:300] for line in changed[:20])
        )


async def _drive(app: RemoteAgentsTui, pilot, step: str) -> asyncio.Task[None] | None:
    """Put the app in `step`, using the same private entry points the sibling tests use.

    Answers with the suspended caller when the position is a modal, and with `None`
    otherwise — a modal is not a position the driver can simply arrive at and leave.
    """
    if step == "DASHBOARD":
        return None
    if step in {"PROJECTS", "SESSIONS_PANE", "LIMITS_PANE", "FEED"}:
        # The console's pane positions, pushed. In production each is the *resting* screen of
        # its own pane process, which this app is not — what the baseline is for is the render,
        # and the render is a property of the screen.
        from remote_agents.adapters.tui.screens import (
            FeedScreen,
            LimitsPaneScreen,
            ProjectsPaneScreen,
            SessionsPaneScreen,
        )

        panes = {
            "PROJECTS": ProjectsPaneScreen,
            "SESSIONS_PANE": SessionsPaneScreen,
            "LIMITS_PANE": LimitsPaneScreen,
            "FEED": FeedScreen,
        }
        await app.push_screen(panes[step]())
        await pilot.pause()
        return None
    if step in {"SETTINGS", "PERMISSIONS", "ACCOUNT_KEY_STEP", "MODEL_NAME"}:
        # Through the app's own entry point rather than by pushing the class, because that is
        # what the one key on every position calls -- and `show_settings` refuses to stack a
        # second copy, so a driver that pushed would be capturing a screen the surface itself
        # cannot arrive at twice.
        await app.show_settings()
        await pilot.pause()
        if step == "PERMISSIONS":
            await app.screen.choose("settings:codex-permissions")
            await pilot.pause()
        if step == "ACCOUNT_KEY_STEP":
            await _to_account(app, pilot)
            await app.screen.choose("enter")
            await pilot.press(*"key-not-real")
        if step == "MODEL_NAME":
            await app.screen.choose("settings:claude-model")
            await pilot.pause()
        return None
    if step in {"SCHEDULE", "SCHEDULES"}:
        # Through the project screen's own rows, as the launch flow is reached above.
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        if step == "SCHEDULE":
            await app.screen.choose("launch")
            await pilot.pause()
        await app.screen.choose("schedule" if step == "SCHEDULE" else "schedules")
        await pilot.pause()
        return None
    if step in {"PROJECT_SESSIONS", "PROFILES", "MODE"}:
        # Through the screens' own handlers, so the baseline captures what the navigation
        # actually builds rather than a screen assembled directly by the test.
        await app.screen.choose("opaque-existing")
        await pilot.pause()
        if step == "PROJECT_SESSIONS":
            return None
        await app.screen.choose("launch")
        await pilot.pause()
        if step == "MODE":
            # Pushed as `ProfilesScreen.choose` pushes it on contention; this context's
            # launcher reports none, so the press itself would launch instead.
            from remote_agents.adapters.tui.screens import LaunchModeScreen

            await app.push_screen(LaunchModeScreen())
            await pilot.pause()
        return None
    if step in {"AREAS", "NAME", "PROJECT_REVIEW"}:
        await app.show_areas()
        if step == "AREAS":
            return None
        await app.screen.choose("infra")
        if step == "NAME":
            return None
        app.screen.submit("new-project")
        return None
    if step == "SESSIONS":
        await app.show_sessions()
        return None
    if step in {
        "SESSION_DETAIL",
        "SESSION_FORM",
        "QUEUE_REPLACE",
        "FORCE_MODAL",
        "INSPECT",
        "RENAME",
    }:
        await app.show_sessions()
        await app.show_detail(str(_SESSION_ID))
        if step == "SESSION_FORM":
            # Through the detail's own row, so the baseline captures the screen the surface
            # actually builds from the pending form rather than one assembled by the test.
            await app.screen.choose("form")
            return None
        if step == "QUEUE_REPLACE":
            # Through the detail's own Replace row, for the same reason.
            await app.screen.choose("queue-replace")
            return None
        if step == "RENAME":
            # Through the detail's own handler, so the baseline captures the entry the Rename
            # row actually opens rather than a screen the test pushed itself.
            await app.screen.show_rename()
            return None
        if step == "FORCE_MODAL":
            # Handed back rather than awaited: a modal suspends the caller that asked until
            # it is answered, and answering it is exactly what would take the screen being
            # captured off screen. The test joins it after the capture.
            return asyncio.create_task(app.screen.confirm_force())
        if step == "INSPECT":
            await app.screen.show_inspect()
        return None
    raise AssertionError(f"nothing drives to {step}")


# --------------------------------------------------------------------------------------
# The second axis: the states a screen enters, rather than the screens themselves.
#
# `_POSITIONS` above is an axis of *screens*, tied to the registry by an equality that
# `test_every_position_has_a_baseline` calls deliberate — a name outliving its screen has to
# fail. The renders below are not screens: the empty list, the unreadable store, the refused
# capture, a detail rendered for a state whose action rows differ. Every one of them shares a
# position with a baseline already committed under that name, across the positions
# SESSIONS, SESSION_DETAIL, INSPECT, AREAS and PROJECT_SESSIONS — so adding them to
# `_POSITIONS` would break that equality instead of closing a gap. Hence a second axis, with
# `test_every_state_names_a_live_position` as its own tie back to the registry.
#
# What these cannot show, stated because a green run here otherwise reads as more than
# it is: `run_test` leaves notifications disabled, so no toast reaches `export_screenshot`.
# Three of them put their explanation partly in a toast (the store failure, the
# unreadable root, the attach hand-off), and what is baselined is the part the owner sees on
# the screen itself — the status line, its severity, and the rows that survive. The toast
# text is asserted by `announcements()` in the sibling behaviour tests, and that division is
# why widening this net does not retire those.
# --------------------------------------------------------------------------------------


def _capturing(text: str):
    """A capture port that answers with exactly `text`, however unlikely."""

    async def capture(_session_id) -> str:
        return text

    return capture


class _SilentAgent(_Conversations):
    """One agent answers and another does not."""

    async def catalogue(self, query):
        return replace(await super().catalogue(query), unanswered=(ProfileId("cursor-agent"),))


@dataclass(frozen=True, slots=True)
class _State:
    """One render, the name its baseline is committed under, and how to arrive at it.

    `position` is not decoration: it is asserted at capture time, so a state that stops
    being reachable fails where it is named rather than quietly baselining whatever screen
    the drive happened to land on.
    """

    name: str
    position: str
    context: Callable[[], TuiContext]
    drive: Callable[[RemoteAgentsTui, object], Awaitable[None]]
    size: tuple[int, int] = _SIZE


async def _to_expanded_feed(app: RemoteAgentsTui, pilot) -> None:
    """The feed pane with its first notification opened.

    Driven through `choose` with the row's own id, not by pressing Enter on a highlighted
    row: the id is what `ChoiceScreen.on_option_list_option_selected` hands to `choose`, so
    this is the same call the keypress makes, without depending on where the cursor happens
    to rest at capture time.
    """
    from textual.widgets import OptionList

    from remote_agents.adapters.tui.screens import FeedScreen

    await app.push_screen(FeedScreen())
    await pilot.pause()
    pane = app.screen.query_one("#feed-pane", OptionList)
    await app.screen.choose(pane.get_option_at_index(0).id)
    await pilot.pause()


def _claude_week_only_reader():
    """Claude's five-hour window lapsed beside a Codex publishing both: the owner's swap.

    Until 0.46.0 this drew Codex week-first, because the columns were collected first-seen and
    Claude's row is read first. Photographed so the fixed order is in the visual net too.
    """

    async def read() -> tuple[AgentLimits, ...]:
        return (
            AgentLimits(ProfileId("claude"), (UsageWindow("week", 49.0),)),
            AgentLimits(ProfileId("codex"), (UsageWindow("5h", 12.0), UsageWindow("week", 61.0))),
        )

    return read


async def _to_limits_pane(app: RemoteAgentsTui, pilot) -> None:
    from remote_agents.adapters.tui.screens import LimitsPaneScreen

    await app.push_screen(LimitsPaneScreen())
    await pilot.pause()


async def _to_sessions(app: RemoteAgentsTui, _pilot) -> None:
    await app.show_sessions()


async def _to_detail(app: RemoteAgentsTui, _pilot) -> None:
    await app.show_sessions()
    await app.show_detail(str(_SESSION_ID))


async def _to_inspect(app: RemoteAgentsTui, pilot) -> None:
    await _to_detail(app, pilot)
    await app.screen.show_inspect()


async def _to_attach(app: RemoteAgentsTui, pilot) -> None:
    await _to_detail(app, pilot)
    await app.screen.show_attach()


async def _to_areas(app: RemoteAgentsTui, _pilot) -> None:
    await app.show_areas()


def _without_projects(context: TuiContext) -> TuiContext:
    return replace(context, backend=replace(context.backend, refresh_catalogue=lambda: ()))


async def _to_the_project(app: RemoteAgentsTui, _pilot) -> None:
    await app.screen.choose("opaque-existing")
    await app.workers.wait_for_complete()


def _stale_claude_paced_codex_reader():
    """Claude's borrowed reading gone stale beside a live Codex with week pace (DEC-106, R3).

    The stale row has no pace and no countdown, and its date is on the source stamp; the live
    row has its tick, `expected` and `vs pace`. The reset is an hour past three days so the
    captured `↻ 3d` and `57%` hold for the minutes a run takes.
    """

    async def read() -> tuple[AgentLimits, ...]:
        later = datetime.now(UTC) + timedelta(days=3, hours=1)
        return (
            AgentLimits(
                ProfileId("claude"),
                (
                    UsageWindow("5h", 4.0, resets_at=later),
                    UsageWindow("week", 49.0, resets_at=later),
                ),
                observed_at=datetime.now(UTC) - timedelta(hours=3),
                stale_source="status line",
            ),
            AgentLimits(
                ProfileId("codex"),
                (UsageWindow("5h", 12.0), UsageWindow("week", 71.0, resets_at=later)),
            ),
        )

    return read


def _opened_row_reader():
    """The stale-Claude, paced-Codex pair, Codex with banked resets of every shape (R12).

    Expiries are the two undated shapes (`no expiry`, `unknown`) so the captured block does not
    change with the day it is run.
    """

    async def read() -> tuple[AgentLimits, ...]:
        claude, codex = await _stale_claude_paced_codex_reader()()
        grants = (
            ResetGrant("Full reset (Weekly + 5 hr)", 2, None, True),
            ResetGrant("Full reset (Weekly + 5 hr)", 1, None, False, False),
        )
        inventory = ResetInventory(datetime.now(UTC), "account API", 3, grants, True)
        return (claude, replace(codex, inventory=inventory))

    return read


def _exceptions_reader():
    """The exceptions mockup: a stale row, a full window, a switched-off agent, a lone week."""

    async def read() -> tuple[AgentLimits, ...]:
        later = datetime.now(UTC) + timedelta(days=3, hours=1)
        return (
            AgentLimits(
                ProfileId("claude"),
                (UsageWindow("5h", 4.0), UsageWindow("week", 49.0)),
                observed_at=datetime.now(UTC) - timedelta(hours=3),
                stale_source="status line",
            ),
            AgentLimits(
                ProfileId("codex"),
                (
                    UsageWindow("5h", 100.0, resets_at=datetime.now(UTC) + timedelta(minutes=41)),
                    UsageWindow("week", 71.0, resets_at=later),
                ),
            ),
            AgentLimits(
                ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
            ),
            AgentLimits(
                ProfileId("opencode"),
                (
                    UsageWindow(
                        "week", 22.0, resets_at=datetime.now(UTC) + timedelta(days=5, hours=1)
                    ),
                ),
            ),
        )

    return read


async def _to_opened_row(app: RemoteAgentsTui, pilot) -> None:
    """Open Codex's row the way the owner does: down onto it, Enter (R12)."""
    from textual.widgets import OptionList

    from remote_agents.adapters.tui.screens import LimitsPaneScreen

    await app.push_screen(LimitsPaneScreen())
    await pilot.pause()
    pane = app.screen.query_one("#limits-pane", OptionList)
    pane.focus()
    pane.highlighted = pane.get_option_index("limits:row:codex")
    await pilot.press("enter")
    await pilot.pause()


def _cursor_reader(cursor: AgentLimits):
    """The stale-Claude, paced-Codex pair with Cursor's answer under them."""

    async def read() -> tuple[AgentLimits, ...]:
        return (*await _stale_claude_paced_codex_reader()(), cursor)

    return read


def _cursor_pools_reader():
    """Cursor's month with the switch on: two pools, one full, and a cycle's two ends.

    The reset is an hour past four days for the reason the Codex one above is past three. The
    start is stated, as Cursor states it: with none, the pace is over the calendar month
    (DEC-210), and the picture would change with that month's length.
    """
    resets = _in_days(4)
    return _cursor_reader(
        AgentLimits(
            ProfileId("cursor-agent"),
            (
                UsageWindow(
                    "month",
                    100.0,
                    resets_at=resets,
                    parts=(UsagePart("cursor", 100.0, "Cursor"), UsagePart("other", 50.0)),
                    starts_at=resets - timedelta(days=30),
                ),
            ),
            stale_source="Cursor API",
        )
    )


def _cursor_off_reader():
    """Cursor's answer with its switch off, which draws no row at all (DEC-200)."""
    return _cursor_reader(
        AgentLimits(
            ProfileId("cursor-agent"), absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
        )
    )


def _accounts_context() -> TuiContext:
    """Five accounts on the fixed grid and two whose cells are named: the mixed table."""
    soon, later = datetime.now(UTC) + timedelta(hours=2, minutes=1), _in_days(3)

    def reading(account: str, five_hour: float | None, week: float, *more: UsageWindow):
        first = () if five_hour is None else (UsageWindow("5h", five_hour, resets_at=soon),)
        return AccountLimits(
            AccountId(account), (*first, UsageWindow("week", week, resets_at=later), *more)
        )

    readings = (
        reading("claude", 16.0, 25.0),
        reading("codex", 0.0, 57.0),
        AccountLimits(
            AccountId("cursor-agent"),
            (
                UsageWindow(
                    "month",
                    76.0,
                    resets_at=_in_days(6),
                    parts=(UsagePart("cursor", 76.0, "Cursor"), UsagePart("other", 0.0)),
                    starts_at=_in_days(-24),
                ),
            ),
        ),
        reading("agy", None, 28.0),
        reading("ollama-cloud", 0.0, 68.0),
        reading("opencode-go", 34.0, 48.0, UsageWindow("month", 71.0, resets_at=_in_days(12))),
        AccountLimits(
            AccountId("openrouter"),
            figures=(
                Count("free today", 312, 1000, soon + timedelta(hours=2)),
                Money("credit", 2.4, 10.0),
            ),
        ),
    )

    async def read() -> tuple[AccountLimits, ...]:
        return readings

    provided = {account.id: account for account in account_descriptors()}
    names = {"cursor-agent": "Grok", "agy": "Antigravity"}
    names |= {str(account): declared.name for account, declared in provided.items()}
    named = {"cursor-agent"}
    named |= {str(a) for a, declared in provided.items() if declared.layout is RowLayout.CELLS}
    accounts = {
        entry.account: LimitAccountSetting(
            entry.account,
            names.get(str(entry.account), str(entry.account).replace("-", " ")),
            RowLayout.CELLS if str(entry.account) in named else RowLayout.WINDOWS,
        )
        for entry in readings
    }
    context = _context()
    return replace(
        context,
        backend=replace(context.backend, account_limits=read, limit_accounts=accounts),
    )


def _in_days(days: int) -> datetime:
    """An hour past, so the countdown reads whole days however long the capture takes."""
    return datetime.now(UTC) + timedelta(days=days, hours=1)


async def _to_settings(app: RemoteAgentsTui, _pilot) -> None:
    await app.show_settings()


async def _to_account(app: RemoteAgentsTui, pilot) -> None:
    await app.show_settings()
    await pilot.pause()
    await app.screen.choose("settings:ollama-cloud")
    await pilot.pause()


#: Only the states that photograph Grok's limits row have its account: every other baseline is of
#: a host with two, and a third would move all of them.
_WITH_GROK = ("claude", "codex", "cursor-agent")


_STATES = (
    # The smallest terminal: the list scrolls, and the strip under it still says what Enter does.
    _State("SETTINGS_80x24", "SETTINGS", _settings_context, _to_settings, (80, 24)),
    # What an account's row opens on: the places its key is looked for, and what can be done.
    _State("ACCOUNT_KEY_PLACES", "ACCOUNT_KEY_STEP", _settings_context, _to_account),
    _State(
        "LIMITS_PANE_CURSOR_POOLS",
        "LIMITS_PANE",
        lambda: _context(limits=_cursor_pools_reader(), accounts=_WITH_GROK),
        _to_limits_pane,
    ),
    _State(
        "LIMITS_PANE_CURSOR_OFF",
        "LIMITS_PANE",
        lambda: _context(limits=_cursor_off_reader(), accounts=_WITH_GROK),
        _to_limits_pane,
    ),
    _State(
        "LIMITS_PANE_STALE_CLAUDE",
        "LIMITS_PANE",
        lambda: _context(limits=_stale_claude_paced_codex_reader()),
        _to_limits_pane,
    ),
    _State(
        "LIMITS_PANE_EXPANDED",
        "LIMITS_PANE",
        lambda: _context(limits=_opened_row_reader()),
        _to_opened_row,
    ),
    _State(
        "LIMITS_PANE_STATES",
        "LIMITS_PANE",
        lambda: _context(
            limits=_exceptions_reader(), accounts=("claude", "codex", "opencode", "cursor-agent")
        ),
        _to_limits_pane,
    ),
    # Two cells for the border and two of padding: the table itself has 73.
    _State("LIMITS_PANE_ACCOUNTS", "LIMITS_PANE", _accounts_context, _to_limits_pane, (77, 30)),
    _State(
        "LIMITS_PANE_CLAUDE_WEEK_ONLY",
        "LIMITS_PANE",
        lambda: _context(limits=_claude_week_only_reader()),
        _to_limits_pane,
    ),
    _State(
        "FEED_EXPANDED",
        "FEED",
        _context,
        _to_expanded_feed,
    ),
    _State(
        "SESSIONS_EMPTY",
        "SESSIONS",
        lambda: _context(launcher=_Launcher(records=())),
        _to_sessions,
    ),
    _State(
        "SESSIONS_STORE_FAILURE",
        "SESSIONS",
        lambda: _context(launcher=_Launcher(list_error=RuntimeError("database is locked"))),
        _to_sessions,
    ),
    _State(
        "SESSION_DETAIL_MISSING",
        "SESSION_DETAIL",
        lambda: _context(launcher=_Launcher(records=())),
        _to_detail,
    ),
    _State(
        "SESSION_DETAIL_PRESERVED",
        "SESSION_DETAIL",
        lambda: _context(state=SessionState.PRESERVED),
        _to_detail,
    ),
    _State(
        "SESSION_DETAIL_STARTING",
        "SESSION_DETAIL",
        lambda: _context(state=SessionState.STARTING),
        _to_detail,
    ),
    _State("SESSION_DETAIL_ATTACH", "SESSION_DETAIL", _context, _to_attach),
    # DEC-021's whole visible result: the same position, the same row, one flag different in
    # what it hands over. Baselined separately from the live attach because "read-only" is a
    # claim the owner reads off this screen and nowhere else — the record still says PRESERVED
    # either way, so a regression that dropped `-r` would leave every other assertion green.
    _State(
        "SESSION_DETAIL_ATTACH_PRESERVED",
        "SESSION_DETAIL",
        lambda: _context(
            state=SessionState.PRESERVED,
            launcher=_Launcher(
                record=_record(SessionState.PRESERVED),
                attach="tmux -L remote-agents attach-session -r -t =ra-session:",
            ),
        ),
        _to_attach,
    ),
    # DEC-020's whole visible result, and the reason it needs two baselines rather than one:
    # the record reads ORPHANED in both, so every assertion that keys on state holds either
    # way. What differs is the sentence the owner reads and whether a Force stop row is on
    # the screen at all -- and if those two captures ever come back identical, the decision
    # was implemented in the code and not in the product.
    _State(
        "SESSION_DETAIL_ORPHANED_ADOPTED",
        "SESSION_DETAIL",
        lambda: _context(
            state=SessionState.ORPHANED,
            launcher=_Launcher(record=_record(SessionState.ORPHANED, OrphanProvenance.ADOPTED)),
        ),
        _to_detail,
    ),
    _State(
        "SESSION_DETAIL_ORPHANED_AMBIGUOUS",
        "SESSION_DETAIL",
        lambda: _context(
            state=SessionState.ORPHANED,
            launcher=_Launcher(record=_record(SessionState.ORPHANED, OrphanProvenance.AMBIGUOUS)),
        ),
        _to_detail,
    ),
    _State(
        "INSPECT_BINARY",
        "INSPECT",
        lambda: _context(capture=_capturing("before\x00after")),
        _to_inspect,
    ),
    _State("INSPECT_EMPTY", "INSPECT", lambda: _context(capture=_capturing("")), _to_inspect),
    _State(
        "AREAS_UNREADABLE",
        "AREAS",
        lambda: _context(creator=_Creator(error=OSError("no such development root"))),
        _to_areas,
    ),
    _State(
        "PROJECT_SESSIONS_UNANSWERED",
        "PROJECT_SESSIONS",
        lambda: _context(conversations=_SilentAgent()),
        _to_the_project,
    ),
    # The project left the registry between the list and the press. An error status, so its
    # severity is in the net.
    _State(
        "PROJECT_SESSIONS_GONE",
        "PROJECT_SESSIONS",
        lambda: _without_projects(_context()),
        _to_the_project,
    ),
)


@pytest.fixture(autouse=True)
def _neutral_colour_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Render as if no colour-forcing variable were set, whatever the developer exports."""
    for name in ("NO_COLOR", "FORCE_COLOR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _frozen_limits_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limits border says `read HH:MM` (R5): the one time-of-day the baselines carry."""
    from remote_agents.adapters.tui.screens import dashboard

    monkeypatch.setattr(dashboard, "_read_clock", lambda: "22:36")


@pytest.mark.parametrize("step", _POSITIONS)
async def test_every_wizard_position_matches_its_baseline(step: str) -> None:
    """Every position in `_POSITIONS` renders exactly what its committed baseline shows.

    The count is deliberately not written out here. It said "the 16 positions" while
    `_POSITIONS` held 19, having gone stale three entries ago with nothing to notice --
    a prose count beside the tuple it describes is a claim no test can check, and this file
    is the one place in the suite where an unchecked claim is most expensive. The
    parametrization is the authority; a reader who wants the number counts the tuple.
    """
    app = RemoteAgentsTui(_POSITION_CONTEXTS.get(step, _context)())
    async with app.run_test(size=_SIZE) as pilot:
        # Before driving, not at capture time: the theme drives a style recompute, so it has
        # to be set early enough for the pump to have applied it by the time we export.
        app.theme = _THEME
        await pilot.pause()
        asking = await _drive(app, pilot, step)
        await settle(app, pilot)
        assert position(app) == step, f"drove to {position(app)}, expected {step}"
        _assert_snapshot(app, step)
        if asking is not None:
            await pilot.press("escape")
            await asyncio.wait_for(asking, timeout=5)


@pytest.mark.parametrize(
    ("theme", "width", "height"),
    _THEMED_DASHBOARDS,
    ids=[_themed_name(*case) for case in _THEMED_DASHBOARDS],
)
async def test_the_dashboard_matches_its_baseline_in_both_themes(
    theme: str, width: int, height: int
) -> None:
    """The redesign's palettes, rendered: `relay-night` and `relay-day` at 80×24 and 120×40.

    Two themes because the handoff ships two and every colour on the surface is a theme
    variable -- a hex literal in a widget would render identically under both, which is the one
    defect the light baseline can see and the dark one cannot. Two sizes because the rows lay
    their columns out to the pane's measured width, so a narrow and a wide capture exercise the
    ellipsis and the padding respectively.
    """
    app = RemoteAgentsTui(_context())
    async with app.run_test(size=(width, height)) as pilot:
        app.theme = theme
        await pilot.pause()
        await settle(app, pilot)
        assert position(app) == "DASHBOARD"
        _assert_snapshot(app, _themed_name(theme, width, height))


def test_every_position_has_a_baseline() -> None:
    """The list above covers the registry, so a new position cannot go unwatched.

    This is the tie the parametrization lost when it stopped being derived from an enum.
    A screen added to `ALL_SCREENS` is caught by the back-path suite's own exhaustiveness
    check, but without this it would be silently absent from the *visual* net — which is the
    one defect class this file was bought for, so a hole here is worse than a hole elsewhere.

    Deliberately an equality, not a subset: a name left in `_POSITIONS` after its screen was
    deleted would otherwise sit there pointing at a baseline nothing renders.
    """
    assert set(_POSITIONS) == {screen.position for screen in ALL_SCREENS}


@pytest.mark.parametrize("case", _STATES, ids=lambda case: case.name)
async def test_every_named_state_matches_its_baseline(case: _State) -> None:
    """Each error, empty and alternate-state render matches its committed baseline."""
    app = RemoteAgentsTui(case.context())
    async with app.run_test(size=case.size) as pilot:
        app.theme = _THEME
        await pilot.pause()
        await case.drive(app, pilot)
        await settle(app, pilot)
        assert position(app) == case.position, (
            f"{case.name} drove to {position(app)}, expected {case.position}"
        )
        _assert_snapshot(app, case.name)


def test_every_state_names_a_live_position() -> None:
    """This axis's tie back to the registry, and the reason it is a subset not an equality.

    `_POSITIONS` must equal the registry because a screen with no baseline is the hole that
    net exists to close. States are different: nobody claims every screen has an interesting
    second state, so requiring one per screen would invent nine empty cases to satisfy an
    equality. What must hold is the other direction — a state pointing at a position no
    screen declares is a case driving nothing, and it would sit here passing against a
    baseline captured before the screen was deleted.

    The name checks are the same defect one level down: two states sharing a name, or a
    state named for a position, would have the second capture silently overwrite the first
    baseline under `REMOTE_AGENTS_SNAPSHOT_UPDATE=1` and then compare against it forever.
    """
    registry = {screen.position for screen in ALL_SCREENS}
    named = {case.position for case in _STATES}
    assert named <= registry, f"states name positions no screen declares: {named - registry}"

    names = [case.name for case in _STATES]
    assert len(set(names)) == len(names), f"two states share a baseline name: {names}"
    assert not set(names) & set(_POSITIONS), (
        f"a state is named for a position, and would overwrite its baseline: "
        f"{set(names) & set(_POSITIONS)}"
    )


def test_no_baseline_is_orphaned_and_none_is_missing() -> None:
    """Every committed `.svg` is one this suite still compares, and every case has its file.

    **The one hole the two exhaustiveness checks above leave.** They tie `_POSITIONS` to the
    registry and `_STATES` to the registry, so a *case* pointing at nothing fails — but neither
    looks at the directory. A baseline left on disk after its position or state was deleted
    simply stops being compared: nothing reads it, nothing fails, and it sits there looking like
    coverage. That is not hypothetical; this plan deleted two of them — the launch wizard's
    label entry and the resume confirmation — and without this check the first would have been
    noticed only by someone running `ls`.

    Asserted in both directions from one listing, because the two failures read very differently
    and a reader of the failure needs to know which they have: an extra file is dead weight, a
    missing one is a case that cannot pass at all.
    """
    committed = {path.stem for path in _SNAPSHOTS.glob("*.svg")}
    expected = (
        set(_POSITIONS)
        | {case.name for case in _STATES}
        | {_themed_name(*case) for case in _THEMED_DASHBOARDS}
    )

    assert committed - expected == set(), (
        f"these baselines are committed but nothing compares them any more: "
        f"{sorted(committed - expected)}. Delete them, or restore the case that read them."
    )
    assert expected - committed == set(), (
        f"these cases name a baseline that is not committed: {sorted(expected - committed)}"
    )


async def test_a_missing_baseline_fails_rather_than_being_written() -> None:
    """The suite cannot go green by generating the file it is about to compare against.

    Without this, adding a case and running it once produces a passing test whose baseline
    nobody ever looked at — a net with a hole exactly where the newest work lands.
    """
    app = RemoteAgentsTui(_context())
    async with app.run_test(size=_SIZE) as pilot:
        app.theme = _THEME
        await pilot.pause()
        if _UPDATE:
            pytest.skip("update mode writes baselines by design")
        with pytest.raises(AssertionError, match="no baseline"):
            _assert_snapshot(app, "a-position-that-does-not-exist")


def test_no_committed_baseline_shows_the_empty_sentence_instead_of_the_grid() -> None:
    """The limits pane is a fixture: no photograph of it may show the collapse it replaced.

    A baseline is the one artefact that can silently keep the old behaviour alive -- it is
    regenerated by a developer and reviewed by eye, and an unreviewed regeneration is exactly
    how a screen goes back to something nobody chose.
    """
    from remote_agents.adapters.tui.screens.dashboard import NO_LIMITS

    needle = _as_drawn(NO_LIMITS)
    assert needle != NO_LIMITS, "the sentence has no spaces; this guard would read the wrong form"
    # The guard is not vacuous: it finds the sentence when the sentence is there.
    assert needle in f"<text>{needle}</text>"

    offenders = [
        path.name
        for path in sorted(_SNAPSHOTS.glob("*.svg"))
        if needle in path.read_text(encoding="utf-8") or NO_LIMITS in path.read_text("utf-8")
    ]
    assert offenders == [], (
        f"{offenders} still photograph the limits pane collapsed to a sentence. Every agent "
        "the host offers keeps a row; the sentence is reached only by a host offering none."
    )


async def test_a_pause_that_ends_too_early_does_not_change_the_picture(monkeypatch) -> None:
    """To Textual a process that is given no CPU looks idle, and `pause()` ends at once."""

    async def at_once(*_args, **_options) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr("textual.pilot.wait_for_idle", at_once)
    (case,) = [state for state in _STATES if state.name == "SESSION_DETAIL_MISSING"]
    await test_every_named_state_matches_its_baseline(case)
