"""Settings: what this machine does, and what this terminal remembers.

Five sections of rows, listed by `settings_rows`. The first four have the **machine** as their
subject -- whether each provider's next session starts remote-controlled, where Claude's
account limits are read from, whether Cursor's are read at all, whether a limit-stopped
session is resumed, whether an early limits reset is told and for how long, and whether an
interrupted one is resumed after a restart -- and the last
has this **terminal** as its own: its theme and
the order it lists projects in. Nothing here is about a session or a launch, which is what
makes it a screen and not a line on one of the panes.

The sections, their order and what is in each are `application/settings_sections.py`'s, which the
bot draws as buttons (ARCH-07). Here each is a heading, a disabled option that the cursor steps
over. Under it every row is one line, a short title and a short value, because one agent has a
row in up to four sections and rows of three and four lines hid the next one. What the value
reads and calls, and what a press costs, are in the strip under the list, for the row the cursor
is on: a press acts at once, so that is on the screen before it (DEC-169). The row of an account
that takes a key opens a step instead (`screens/account_key.py`), which has more to set.

**Why this is a screen of its own rather than a line on an existing pane.** The first facts it
carries have the *machine* as their subject, not a session and not a launch. Claude resolves
`remoteControlAtStartup` from its own settings file at every start, so the value governs every
`claude` session on this host, including ones the owner opens by hand; Codex's enrollment is a
persisted daemon preference that governs every `codex` one. Neither can be hung off a session
row without claiming to be about that session, and the limits pane -- the one region that does
describe the host -- already carries the Codex *reading* and has no room to carry an action per
provider (its rows truncate at 28 columns on an 80-column terminal, measured). So the two sit
here as two rows of one kind, which is the shape the premise check established they are
(`docs/acceptance-2026-09-11-surface-refresh.md` section 8, plan Stage 3).

**The exception this row used to carry is gone as of 0.41.0.** While the `claude-remote` profile
existed it was `claude --remote-control {managed_name}`, and that flag forces Remote Control on
*over* a settings file saying `false` -- measured, section 8 arm G -- so a launch on that profile
came up connected whatever this row said. That is the one direction of wrongness that matters: the
row reads *off* while the pane is on. Stage 4 closed it from both ends. The profile is retired
(Task 4.4), and a `claude` launch now reads this row and carries the flag only on an explicit *on*
(Task 4.2), so no launch this project makes can contradict it. The row's claim is every `claude`
session on the host, including one started by hand at the keyboard, because the value it shows is
the one Claude itself resolves at startup. The narrower claim was found by the Stage 3 gate's
evaluator, which was right about the code as it stood then.

**No word on any row is this screen's own.** A provider's declared rows take their words
from its vertical's spec (ARCH-10): the short title and values of the row, and the full ones of
the strip. `REMOTE_CONTROL_DEFAULT_LABELS` live in `application/remote_control_default.py`, not
here, because the bot's `/settings` screen draws the same words and
`tests/architecture/check_imports.py` confines each driver adapter to its own subtree. The two
terminal rows are this terminal's alone.
That is DEC-007's point rather than a tidiness preference:
two surfaces that *agreed* about a wording would be free to stop agreeing, and this row's
vocabulary is the one place in the project where a wrong word is acted on by not acting --
`PROVIDER_DEFAULT` worded as any form of "off" would tell the owner their panes come up
disconnected when the measured behaviour is that they come up connected.

**The rows are deliberately not symmetrical in what a press costs, and each argues its own
case where it is declared.** A stored default's row writes
a key into a file that the agent's next start goes by: as many presses as it has states lead back
to where it began. No row asks a yes-or-no question (DEC-169). The Codex row changes a daemon this
machine is enrolled with, and asks only which direction, where the reading leaves more than
one -- and that chooser is raised from `choose`, a screen handler on this screen's
own message pump, never from a binding body (DEC-025 as DEC-068 extends it). An `await` on a
modal from the App's pump stops the surface answering anything at all, quit included, with the
modal drawn correctly because the modal is the last thing it manages to draw. The limits-source
row is the one that most looks like it should confirm and deliberately does not -- turning it to
the API makes this service read the owner's Claude credential and call Anthropic -- because that
consequence needs to be *visible before the press*, not confirmed after it, so it is spelled
into the value's own label, which the strip shows before the press. The Grok limits row does the
same:
on reads a login this project does not own, so it is off until the owner turns it on
(limit-lifecycle sub-plan 3). The two preference rows ask nothing and cost nothing outside this
process, and they alone report a failure as "changed, but not remembered": for them the change
is immediate and only the memory of it can fail.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from functools import partial

from rich.cells import cell_len, set_cell_size
from textual import events
from textual.content import Content
from textual.widgets import OptionList, Static

from remote_agents.adapters.tui.preferences import (
    PROJECT_ORDER_LABELS,
    PROJECT_ORDER_TITLE,
    THEME_LABELS,
    THEME_TITLE,
    next_project_order,
    next_theme,
    read_project_order,
    read_theme,
)
from remote_agents.adapters.tui.screens.base import HEADING, NEVER_EMPTY, ChoiceScreen

# From the dashboard rather than re-spelled here, and the direction of the import is what keeps
# it honest: the dashboard draws the Codex *reading* on its limits pane, so that module owns the
# six words, the remedy sentences and the longer explanations. A second copy in this file would
# be the second renderer DEC-043 exists to prevent, and the one that would drift is this one --
# it is the screen an owner reaches exactly when the reading is one they cannot act on
# confidently. The word both rows use for a capability nobody wired is not among them: it is
# `UNAVAILABLE` in `application/`, which the dashboard imports too, so the two rows still say it
# by identity rather than by agreement.
from remote_agents.adapters.tui.screens.dashboard import (
    _HOST_AMBIGUOUS_REMEDY,
    _HOST_CONNECTION_WORDS,
    HOST_READ_PATIENCE,
    HostReads,
    _host_word,
    host_explanation,
    host_remote_control_line,
    host_settings_row,
)
from remote_agents.application.backend import Backend
from remote_agents.application.early_reset_setting import (
    EARLY_RESET_LABELS,
    EARLY_RESET_ROW,
    EARLY_RESET_TITLE,
    next_early_reset_notice,
)
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
    OPENCODE_PAIRING_ROW,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_STATE_NOTES,
    OPENCODE_PAIRING_TITLE,
    PHONES_COMPARE,
    PairingAction,
    PairingFailure,
    host_remote_control_directions,
    host_remote_control_timed_word,
    opencode_pairing_line,
    opencode_pairing_refusal_text,
    opencode_pairing_result_text,
    opencode_pairing_state_key,
    opencode_pairing_word,
)
from remote_agents.application.limit_accounts import (
    OPENS_ACCOUNT,
    AccountState,
    LimitAccountSetting,
    account_state,
    is_on,
    key_in_use,
    state_word,
    switched_accounts,
)
from remote_agents.application.model_defaults import ModelDefaultSettings, stored_choice
from remote_agents.application.permission_presets import PERMISSION_EFFECT, PermissionSettings
from remote_agents.application.provider_settings import (
    RemoteControlDefaultSetting,
    next_choice,
    press_label,
)
from remote_agents.application.remote_control_default import (
    UNAVAILABLE,
    next_remote_control_default,
    remote_control_default_by_hand,
    remote_control_default_word,
)
from remote_agents.application.restart_resume_setting import (
    RESTART_RESUME_LABELS,
    RESTART_RESUME_ROW,
    RESTART_RESUME_TITLE,
)
from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_ROW, RESUME_TITLE
from remote_agents.application.rollover_setting import (
    ROLLOVER_LABELS,
    ROLLOVER_ROW,
    ROLLOVER_TITLE,
)
from remote_agents.application.settings_sections import SettingKind, settings_sections
from remote_agents.domain.model_defaults import OWN_DEFAULT
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
    RemoteControlState,
)
from remote_agents.ports.host_pairing import PairingLink, PairingReading
from remote_agents.ports.host_remote_control import HostRemoteControlSpec
from remote_agents.ports.limit_account import AccountId

_LOG = logging.getLogger(__name__)

#: How long a switch's result stands before its row takes another press. A second quick Enter waits
#: behind the change and lands on the new row, which offers the way back. A press that is dropped
#: starts the time again, so that a key held down acts once. So does a row that is drawn anew with
#: another press on it, by a late reading or a refresh: a key may still be meant for the old row.
#: The rows that are walked with quick presses are held only after they turned over.
HOST_SETTLE_SECONDS = 2.0
_ONLY_JUST_NOW = "changed or was pressed only just now. Read the row and press again."
_NOT_WHAT_IT_SHOWED = (
    "was read again, and is not what this row showed. "
    "Nothing was changed. Read the row and press again."
)

#: Stable ids for the rows, so `choose` routes on what the row *is* rather than on the
#: position it happened to be drawn at. A row found by index is a row that acts on the wrong
#: provider the day a third one is added.
_OPENCODE_ROW = "settings:opencode-remote-control"
_RESUME_ROW = "settings:resume-after-limit"
_EARLY_RESET_ROW = "settings:early-reset-notice"
_ROLLOVER_ROW = "settings:auto-rollover"
_RESTART_RESUME_ROW = "settings:resume-interrupted"
_THEME_ROW = "settings:theme"
_ORDER_ROW = "settings:project-order"


def remote_default_row(setting: RemoteControlDefaultSetting) -> str:
    """A stored Remote Control default's row id: `settings:<profile id>-remote-control-default`,
    which is the id Claude's row had before the rows were declared (ARCH-10)."""
    return f"settings:{setting.profile_id}-remote-control-default"


def limits_row(setting: LimitAccountSetting) -> str:
    """A limits switch's row id: `settings:` and its config key, dashed -- the ids the three
    switches had before the rows were declared (`settings:cursor-limits-source`), and unique
    because the `[limits]` table keys are."""
    return "settings:" + setting.spec.config_key.replace("_", "-")


def permissions_row(profile_id: ProfileId) -> str:
    """The row id of one agent's launch permissions: `settings:<profile id>-permissions`."""
    return f"settings:{profile_id}-permissions"


def model_row(profile_id: ProfileId) -> str:
    """The row id of one agent's default model: `settings:<profile id>-model`."""
    return f"settings:{profile_id}-model"


def phones_row(profile_id: ProfileId) -> str:
    """The row id that looks for phones asking one agent to pair: `settings:<profile id>-phones`."""
    return f"settings:{profile_id}-phones"


def effort_row(profile_id: ProfileId) -> str:
    """The row id of one agent's default effort: `settings:<profile id>-effort`."""
    return f"settings:{profile_id}-effort"


#: The rows that do not come from a vertical's declaration, one for each kind.
_SINGLE_ROWS = {
    SettingKind.HOST_PAIRING: _OPENCODE_ROW,
    SettingKind.EARLY_RESET: _EARLY_RESET_ROW,
    SettingKind.RESUME_AFTER_LIMIT: _RESUME_ROW,
    SettingKind.RESUME_INTERRUPTED: _RESTART_RESUME_ROW,
    SettingKind.ROLLOVER: _ROLLOVER_ROW,
    SettingKind.THEME: _THEME_ROW,
    SettingKind.PROJECT_ORDER: _ORDER_ROW,
}


def _rows_of(kind: SettingKind, backend: Backend) -> tuple[str, ...]:
    """The rows of one kind: one for each agent that declares it, or the only one."""
    if kind is SettingKind.SESSION_DEFAULT:
        return tuple(map(remote_default_row, backend.remote_control_defaults.values()))
    if kind is SettingKind.HOST_SWITCH:
        return tuple(
            row
            for agent, switch in backend.host_remote_controls.items()
            for row in (
                host_settings_row(agent),
                *((phones_row(agent),) if switch.spec.requests is not None else ()),
            )
        )
    if kind is SettingKind.LAUNCH_PERMISSIONS:
        presets = backend.permission_presets
        agents = (*presets.profiles, *presets.unoffered) if presets is not None else ()
        return tuple(map(permissions_row, agents))
    if kind is SettingKind.MODEL:
        models = backend.model_defaults
        if models is None:
            return ()
        return tuple(map(model_row, (*models.profiles, *models.unoffered)))
    if kind is SettingKind.EFFORT:
        models = backend.model_defaults
        return () if models is None else tuple(map(effort_row, models.profiles))
    if kind is SettingKind.LIMITS_SOURCE:
        return tuple(map(limits_row, switched_accounts(backend.limit_accounts)))
    return (_SINGLE_ROWS[kind],)


def settings_rows(backend: Backend) -> tuple[str, ...]:
    """The rows this screen draws for `backend`, in the order it draws them: section by section
    (`settings_sections`), and the declared rows of one kind in registry order (ARCH-10).

    A function rather than a counted tuple, for the reason `ALL_SCREENS` gives next door -- a
    numeral written once is a numeral the list grows past in silence -- and because the
    declared rows are the backend's to say. The tests sweep this instead of counting a render.
    """
    return tuple(
        row
        for section in settings_sections(backend)
        for kind in section.rows
        for row in _rows_of(kind, backend)
    )


@dataclass(frozen=True, slots=True)
class _Said:
    """What one value reads as: a short word on its row, and the rest in the strip.

    `label` is the value in full. `then` is what Enter does and costs, and after it what the
    value means: a strip that is too small loses its end, and the cost is not to be lost first.
    """

    word: str
    label: str
    then: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Row:
    """One row as it is drawn: its line in the list, and what the strip says of it."""

    title: str
    word: str
    said: tuple[str, ...]


def _enter_sets(label: str, cost: str = "") -> str:
    return f"Enter sets: {label}. {cost}" if cost else f"Enter sets: {label}"


_OPENS_A_LIST = "Enter opens a list to pick from."
_LOOKS_FOR_PHONES = "Enter reads the agent's own panel and lists each phone that asks."


def _limits_said(setting: LimitAccountSetting) -> Callable[[str], _Said]:
    """A limits switch, in its vertical's words. What a value reads and calls is in its label, so
    the label of the next value is what tells the owner before the press (`press_label`)."""
    spec = setting.spec

    def said(value: str) -> _Said:
        return _Said(
            spec.short.get(value, value),
            spec.labels.get(value, value),
            (_enter_sets(press_label(spec, value)),),
        )

    return said


def _account_said(setting: LimitAccountSetting) -> Callable[[AccountState], _Said]:
    """An account that takes a key: its row opens a step (`screens/account_key.py`).

    While it is off, its value says nothing of what turning it on reads and calls, so the step's
    own words for that press are said here too."""
    spec = setting.spec

    def said(state: AccountState) -> _Said:
        turn_on = () if is_on(setting, state) else (f"Turn {press_label(spec, state.value)}",)
        return _Said(
            state_word(setting, state),
            spec.labels.get(state.value, state.value),
            (OPENS_ACCOUNT, *turn_on, key_in_use(state.held)),
        )

    return said


def _remote_default_said(
    setting: RemoteControlDefaultSetting,
) -> Callable[[RemoteControlDefault], _Said]:
    spec = setting.spec

    def said(value: RemoteControlDefault) -> _Said:
        word = remote_control_default_word(value)
        target = next_remote_control_default(value, spec.states)
        cost = spec.cautions.get(target, "")
        return _Said(word, word, (_enter_sets(remote_control_default_word(target), cost),))

    return said


def _host_press(
    spec: HostRemoteControlSpec, directions: tuple[RemoteControlState, ...]
) -> tuple[str, ...]:
    """What Enter does on a switch of this computer, and what it costs (DEC-169).

    Two directions are a question, so Enter sets neither and both are said."""
    if len(directions) == 1:
        (only,) = directions
        lands = (
            HostConnection.CONNECTED
            if only is RemoteControlState.ACTIVE
            else HostConnection.DISABLED
        )
        return (_enter_sets(_HOST_CONNECTION_WORDS[lands], spec.cautions[only]),)
    return tuple(
        f"{HOST_REMOTE_CONTROL_LABELS[direction]}: {spec.cautions[direction]}"
        for direction in directions
    )


def _host_said(spec: HostRemoteControlSpec) -> Callable[[HostRemoteControlStatus], _Said]:
    """One switch of this computer: its reading, what the press it offers costs, and, for a
    switch that declares it, what the reading means, with the name the computer has there."""

    def said(status: HostRemoteControlStatus) -> _Said:
        meaning = []
        if spec.explanations:
            meaning.append(host_explanation(status, spec))
            if status.server_name:
                meaning.append(f"This computer's name there: {status.server_name}")
        word = host_remote_control_timed_word(_host_word(status), status)
        label = f"{word}. {status.note}" if status.note else word
        press = _host_press(spec, host_remote_control_directions(status))
        return _Said(word, label, (*press, *meaning))

    return said


def _pairing_said(reading: PairingReading) -> _Said:
    return _Said(
        opencode_pairing_word(reading),
        opencode_pairing_line(reading).removeprefix(f"{OPENCODE_PAIRING_TITLE} · "),
        (_OPENS_A_LIST, OPENCODE_PAIRING_STATE_NOTES[reading.state], OPENCODE_PAIRING_SCOPE),
    )


def _permissions_said(
    settings: PermissionSettings, profile_id: ProfileId
) -> Callable[[PermissionPreset], _Said]:
    def said(value: PermissionPreset) -> _Said:
        return _Said(
            settings.word(profile_id, value),
            settings.value_label(profile_id, value),
            (_OPENS_A_LIST, PERMISSION_EFFECT),
        )

    return said


def _model_said(
    settings: ModelDefaultSettings, profile_id: ProfileId
) -> Callable[[str | None], _Said]:
    def said(value: str | None) -> _Said:
        word = settings.model_word(value)
        return _Said(word, word, ("Enter opens a model name to type.",))

    return said


def _effort_said(
    settings: ModelDefaultSettings, profile_id: ProfileId
) -> Callable[[str | None], _Said]:
    def said(value: str | None) -> _Said:
        word = settings.effort_word(value)
        declaration = settings.profiles.get(profile_id)
        hint = (
            "Enter steps through the effort levels."
            if declaration is not None and declaration.effort_levels
            else "This agent declares no effort levels to choose here."
        )
        return _Said(word, word, (hint,))

    return said


def _switch_said(labels: Mapping[bool, str]) -> Callable[[bool], _Said]:
    """A switch with an on and an off and nothing more to say of either."""

    def said(value: bool) -> _Said:
        return _Said(labels[value], labels[value], (_enter_sets(labels[not value]),))

    return said


def _early_reset_said(value: str) -> _Said:
    word = EARLY_RESET_LABELS.get(value, value)
    target = next_early_reset_notice(value)
    return _Said(word, word, (_enter_sets(EARLY_RESET_LABELS.get(target, target)),))


@dataclass
class _Reading[T]:
    """A backend row keeps the most recent successful observation across read failures."""

    title: str
    row: str
    say: Callable[[T], _Said]
    #: What a press may cost while nothing was read yet.
    unread: tuple[str, ...] = ()
    value: T | None = None
    stale: bool = False
    #: What the row last showed, for a press that steps on from it.
    drawn: T | None = None
    #: When the value was last found to be another than the row showed, by `time.monotonic`.
    turned_over: float | None = None

    async def read(self, reader: Callable[[], Awaitable[T]]) -> T:
        try:
            value = await reader()
        except Exception:
            self.stale = True
            raise
        self.value = value
        self.stale = False
        return value

    async def refresh(self, reader: Callable[[], Awaitable[T]] | None) -> None:
        if reader is None:
            self.value = None
            self.stale = False
            return
        try:
            await self.read(reader)
        except Exception:
            _LOG.exception("Could not refresh %s", self.line())
        if self.drawn is not None and self.value != self.drawn:
            self.turned_over = time.monotonic()

    def draw(self) -> _Row:
        """The row, remembered as what the owner sees.

        A capability nobody wired is *unavailable* and one that could not be read says that, never
        a value's word: a row must not claim a state that nothing measured."""
        self.drawn = self.value
        if self.value is None:
            if self.stale:
                return _Row(self.row, _UNREAD, (f"{self.title} could not be read.", *self.unread))
            return _Row(self.row, UNAVAILABLE, (f"{self.title}: {UNAVAILABLE}", *self.unread))
        said = self.say(self.value)
        known = _LAST_KNOWN if self.stale else ""
        return _Row(
            self.row, f"{known}{said.word}", (f"{self.title}: {known}{said.label}", *said.then)
        )

    def line(self) -> str:
        """The reading in one line, for the status and the log."""
        if self.value is None:
            return f"{self.title} · {_UNREAD if self.stale else UNAVAILABLE}"
        known = _LAST_KNOWN if self.stale else ""
        return f"{self.title} · {known}{self.say(self.value).label}"


_UNREAD = "Could not read"
_LAST_KNOWN = "Last known: "

#: The cells before a row's title, which set the rows in under their heading.
_INDENT = 2
#: The cells between the titles and the values.
_GUTTER = 2
#: The cells of the list's own border, padding and scroll bar.
_LIST_FRAME = 6
#: How far a title is cut to keep the values on a narrow terminal.
_LEAST_TITLE = 12
#: The lines of the strip, which only a row with more to say makes taller: what a press costs is
#: read whole (DEC-169), up to half of the terminal.
_STRIP_LINES = 4
#: The footer's own line, under the strip.
_FOOTER_LINES = 1


def _cell(text: str, width: int) -> str:
    """`text` in exactly `width` cells, cut with an ellipsis."""
    return set_cell_size(text, width) if cell_len(text) <= width else _cut(text, width)


def _cut(text: str, width: int) -> str:
    return set_cell_size(text, max(width - 1, 0)).rstrip() + "…"


def _strip_lines(said: tuple[str, ...], width: int, most: int) -> list[str]:
    """The strip's text in at most `most` lines, cut with an ellipsis where it is longer."""
    lines = [line.plain.rstrip() for text in said for line in Content(text).wrap(width)]
    if len(lines) <= most:
        return lines
    last = lines[most - 1]
    return [*lines[: most - 1], f"{last}…" if cell_len(last) < width else _cut(last, width)]


class SettingsList(OptionList):
    """The rows, where a press acts only on the row the strip is about (DEC-169)."""

    async def _on_click(self, event: events.Click) -> None:
        """A click on another row brings the cursor there, and so does the double click that began
        on one: what the press costs is read first, and the next click is the press."""
        clicked = event.style.meta.get("option")
        if clicked is None or (clicked == self.highlighted and event.chain == 1):
            return
        event.prevent_default()
        if not self.get_option_at_index(clicked).disabled:
            self.highlighted = clicked

    def action_page_up(self) -> None:
        super().action_page_up()
        if self.highlighted is None:
            # A page up that ends on the first heading finds no row above it.
            self.action_first()


SETTINGS_INSTRUCTION = "Press enter on a row to change it."
"""What this position is for, in the one line the status region holds.

Not "choose a setting": the rows are the settings, and what the owner needs to know is that
Enter *acts* here rather than opening something -- this is the only position in the surface
where a row changes a fact about the machine without navigating anywhere.
"""


class SettingsScreen(ChoiceScreen):
    """Every setting this machine has, one line each, under the five shared section headings.

    The strip under the list says the rest about the row the cursor is on (the module docstring).
    """

    #: Never empty: the machine, recovery and terminal rows are drawn whatever their
    #: capabilities answer; only a provider's declared rows come and go with its declaration
    #: (ARCH-10). So there is no emptiness for an empty state to describe (DEC-009's
    #: `NEVER_EMPTY` case).
    empty_state = NEVER_EMPTY

    choices_list = SettingsList

    position = "SETTINGS"
    crumb = "Settings"

    #: Every row is a reading of something outside this process -- a provider's settings file,
    #: a daemon, or this surface's own preference file -- so `ctrl+r` means something here: a
    #: file the owner edited with `/config`, or a daemon that came up since the screen was
    #: opened, is exactly what a re-read is for. Declared beside `refresh_contents` because the
    #: footer takes this flag's word for it (`check_action`).
    can_refresh = True

    def __init__(self, at_row: str | None = None) -> None:
        super().__init__()
        #: The row the cursor rests on at the first draw that has it, then forgotten
        #: (`DashboardScreen.open_host_remote_control` opens this screen at the first of
        #: this computer's switches).
        self._at_row = at_row
        #: One reading per declared setting, by profile id, made when the backend is first
        #: read (the screen is built before it is mounted on a backend).
        self._remote_defaults: dict[ProfileId, _Reading[RemoteControlDefault]] = {}
        self._limits: dict[AccountId, _Reading[str]] = {}
        #: The same for the accounts that take a key, whose rows open a step.
        self._accounts: dict[AccountId, _Reading[AccountState]] = {}
        self._host_statuses: dict[ProfileId, _Reading[HostRemoteControlStatus]] = {}
        #: The value each stored default's row was last drawn with. A refresh reads them first and
        #: draws last, so the reading itself can be newer than the row.
        self._default_drawn: dict[ProfileId, RemoteControlDefault | None] = {}
        #: The directions each host row had its cautions drawn for.
        self._host_drawn: dict[ProfileId, tuple[RemoteControlState, ...]] = {}
        self._host_reads = HostReads(self._draw_settings_rows)
        self._host_settled: dict[ProfileId, float] = {}
        #: The same for a stored default whose agent says what a press opens. The others are walked
        #: with quick presses.
        self._default_settled: dict[ProfileId, float] = {}
        #: The rows as last drawn, by id, for the strip and for a new width.
        self._rows: dict[str, _Row] = {}
        self._opencode_pairing = _Reading[PairingReading](
            OPENCODE_PAIRING_TITLE, OPENCODE_PAIRING_ROW, _pairing_said
        )
        self._permissions: dict[ProfileId, _Reading[PermissionPreset]] = {}
        self._models: dict[ProfileId, _Reading[str | None]] = {}
        self._efforts: dict[ProfileId, _Reading[str | None]] = {}
        self._resume = _Reading[bool](RESUME_TITLE, RESUME_ROW, _switch_said(RESUME_LABELS))
        self._early_reset = _Reading[str](EARLY_RESET_TITLE, EARLY_RESET_ROW, _early_reset_said)
        self._rollover = _Reading[bool](ROLLOVER_TITLE, ROLLOVER_ROW, _switch_said(ROLLOVER_LABELS))
        self._restart_resume = _Reading[bool](
            RESTART_RESUME_TITLE, RESTART_RESUME_ROW, _switch_said(RESTART_RESUME_LABELS)
        )
        #: The two terminal preferences, as last read. Plain strings rather than `None`-able
        #: readings: `read_theme` and `read_project_order` are total and always answer one of
        #: the values this surface knows, so there is no absence for these two rows to render.
        self._theme = ""
        self._project_order = ""

    async def populate(self) -> None:
        self.hide_entry()
        self.set_status(SETTINGS_INSTRUCTION)
        if not self.query("#strip"):
            # Mounted, for the reason `SessionsScreen._mount_action_line` gives.
            strip = Static("", id="strip", markup=False)
            await self.query_one("#body").mount(strip, after=self.query_one("#choices"))
        await self._read_every_row()
        self._draw_settings_rows()

    async def refresh_contents(self) -> None:
        """`ctrl+r`: re-read every row and redraw, leaving the cursor where it is."""
        if not self.tui.busy:
            self._drop_the_last_answer()
        await self._read_every_row()
        self._draw_settings_rows()

    def _drop_the_last_answer(self) -> None:
        """What an earlier press did is not to stand over rows that may say otherwise by now."""
        if self.showing:
            self.set_status(SETTINGS_INSTRUCTION)

    @contextlib.asynccontextmanager
    async def holding_the_guard(self) -> AsyncIterator[None]:
        """Every press that does something comes through here. One that was refused is told in a
        toast, which passes, and the answer to the press before it would be left standing."""
        self._drop_the_last_answer()
        async with super().holding_the_guard():
            yield

    async def on_reveal(self) -> None:
        await self.refresh_contents()

    def _read_preferences(self) -> None:
        """Re-read the two rows this surface owns: what is in force, and what was remembered.

        **The theme row reads the theme in force, not the stored one**, and that is the whole
        difference between these two rows and the provider rows above them. For Claude and
        Codex the file *is* the fact -- the provider reads it at its next start, so a write
        that did not land means nothing changed. Here the change is immediate and local: the
        palette can put the app on a theme this file will not store, and after a refused write
        the app is visibly in the new theme. A row drawing the stored value would then say
        *night* on a screen painted in day, which is the one reading that is certainly wrong.

        Synchronous because the file is small and `RemoteAgentsTui.__init__` already reads it
        this way on the event loop; both reads are total and neither can raise.
        """
        theme = str(self.tui.theme)
        self._theme = theme if theme in THEME_LABELS else read_theme(self.services.preferences_path)
        self._project_order = read_project_order(self.services.preferences_path)

    async def _read_every_row(self, patience: float | None = HOST_READ_PATIENCE) -> None:
        """Refresh each backend independently so that one failed read only marks its row.

        A switch of this computer is asked through its agent's own program. One that is slower
        than `patience` is drawn as it was, and again when it lands; None waits for each."""
        backend = self.services.backend
        for setting in backend.remote_control_defaults.values():
            reading = self._remote_defaults.setdefault(
                setting.profile_id,
                _Reading(setting.title, setting.spec.row, _remote_default_said(setting)),
            )
            await reading.refresh(setting.port.read)
        reads: dict[ProfileId, Callable[[], Coroutine[object, object, None]]] = {}
        for profile_id, switch in backend.host_remote_controls.items():
            spec = switch.spec
            status = self._host_statuses.setdefault(
                profile_id,
                # With no reading yet both directions are said, and a press then reads and draws
                # the row again without acting: nothing had been claimed, so it cannot have meant
                # what was read after it.
                _Reading(
                    spec.title,
                    spec.row,
                    _host_said(spec),
                    unread=_host_press(spec, tuple(spec.cautions)),
                ),
            )
            reads[profile_id] = partial(status.refresh, switch.status)
        await self._host_reads.run(reads, patience)
        pairing = backend.host_pairing
        await self._opencode_pairing.refresh(pairing.reading if pairing is not None else None)
        permissions = backend.permission_presets
        for profile_id in permissions.profiles if permissions is not None else ():
            preset = self._permissions.setdefault(
                profile_id,
                _Reading(
                    permissions.title(profile_id),
                    permissions.row(profile_id),
                    _permissions_said(permissions, profile_id),
                ),
            )
            await preset.refresh(partial(permissions.read, profile_id))
        models = backend.model_defaults
        for profile_id in models.profiles if models is not None else ():
            model_reading = self._models.setdefault(
                profile_id,
                _Reading(
                    models.model_row(profile_id),
                    models.model_row(profile_id),
                    _model_said(models, profile_id),
                ),
            )
            await model_reading.refresh(partial(self._read_model_value, models, profile_id))
            effort_reading = self._efforts.setdefault(
                profile_id,
                _Reading(
                    models.effort_row(profile_id),
                    models.effort_row(profile_id),
                    _effort_said(models, profile_id),
                ),
            )
            await effort_reading.refresh(partial(self._read_effort_value, models, profile_id))
        for setting in switched_accounts(backend.limit_accounts):
            if setting.keys is not None:
                account = self._accounts.setdefault(
                    setting.account,
                    _Reading(setting.spec.title, setting.spec.row, _account_said(setting)),
                )
                await account.refresh(partial(account_state, setting))
                continue
            limits = self._limits.setdefault(
                setting.account,
                _Reading(setting.spec.title, setting.spec.row, _limits_said(setting)),
            )
            await limits.refresh(setting.port.read)
        resume = backend.resume_after_limit
        await self._resume.refresh(resume.read if resume is not None else None)
        early_reset = backend.early_reset_notice
        await self._early_reset.refresh(early_reset.read if early_reset is not None else None)
        rollover = backend.auto_rollover
        await self._rollover.refresh(rollover.read if rollover is not None else None)
        restart_resume = backend.resume_interrupted
        await self._restart_resume.refresh(
            restart_resume.read if restart_resume is not None else None
        )
        self._read_preferences()

    def _draw_settings_rows(self) -> None:
        """Draw every row in `settings_rows` order, under its section's heading.

        The tests sweep `settings_rows`, so a row drawn here and not there fails rather than
        silently renumbering what every cursor-walking test thinks it is pressing.

        Enabled rows, unlike the limits pane's: here the row *is* the control, so a cursor
        resting on one and answering Enter with silence would be the broken key that pane's own
        disabled-row comment is about.
        """
        if not self.showing:
            return
        backend = self.services.backend
        presets = backend.permission_presets
        models = backend.model_defaults
        for agent, row in self._remote_defaults.items():
            warned = bool(backend.remote_control_defaults[agent].spec.cautions)
            if warned and self._default_drawn.get(agent, row.value) is not row.value:
                self._default_settled[agent] = time.monotonic()
            self._default_drawn[agent] = row.value
        for agent in self._host_statuses:
            self._note_drawn_directions(agent)
        self._rows = {
            **{
                remote_default_row(backend.remote_control_defaults[agent]): reading.draw()
                for agent, reading in self._remote_defaults.items()
            },
            **{host_settings_row(a): reading.draw() for a, reading in self._host_statuses.items()},
            **{
                phones_row(agent): _Row(
                    switch.spec.requests_row,
                    "look",
                    (switch.spec.requests_title, _LOOKS_FOR_PHONES, PHONES_COMPARE),
                )
                for agent, switch in backend.host_remote_controls.items()
                if switch.spec.requests is not None
            },
            _OPENCODE_ROW: self._opencode_pairing.draw(),
            **{permissions_row(a): reading.draw() for a, reading in self._permissions.items()},
            **{
                permissions_row(agent): _Row(
                    presets.row(agent),
                    presets.word(agent, None),
                    (f"{presets.title(agent)}: {presets.word(agent, None)}", said),
                )
                for agent, said in (presets.unoffered if presets is not None else {}).items()
            },
            **{
                model_row(profile_id): reading.draw()
                for profile_id, reading in self._models.items()
            },
            **{
                effort_row(profile_id): reading.draw()
                for profile_id, reading in self._efforts.items()
            },
            **{
                model_row(agent): _Row(
                    models.title(agent),
                    "none",
                    (f"{models.title(agent)}: none", said),
                )
                for agent, said in (models.unoffered if models is not None else {}).items()
            },
            **{
                limits_row(backend.limit_accounts[account]): reading.draw()
                for account, reading in (*self._limits.items(), *self._accounts.items())
            },
            _RESUME_ROW: self._resume.draw(),
            _EARLY_RESET_ROW: self._early_reset.draw(),
            _ROLLOVER_ROW: self._rollover.draw(),
            _RESTART_RESUME_ROW: self._restart_resume.draw(),
            _THEME_ROW: self._preference_row(
                THEME_TITLE, THEME_LABELS, self._theme, next_theme(self._theme)
            ),
            _ORDER_ROW: self._preference_row(
                PROJECT_ORDER_TITLE,
                PROJECT_ORDER_LABELS,
                self._project_order,
                next_project_order(self._project_order),
            ),
        }
        self._lay_rows()

    @staticmethod
    def _preference_row(title: str, labels: Mapping[str, str], held: str, then: str) -> _Row:
        word = labels.get(held, held)
        return _Row(title, word, (f"{title}: {word}", _enter_sets(labels.get(then, then))))

    def _lay_rows(self) -> None:
        """Set the rows as last drawn into two columns of this terminal's width."""
        width = max(self.size.width - _LIST_FRAME, 0)
        value = max(cell_len(row.word) for row in self._rows.values())
        title = max(cell_len(row.title) for row in self._rows.values())
        title = min(title, max(width - _INDENT - _GUTTER - value, _LEAST_TITLE))

        def line(name: str, word: str) -> str:
            return f"{name}{' ' * _GUTTER}{word}"

        entries: list[tuple[str, str]] = []
        for section in settings_sections(self.services.backend):
            keys = [
                key
                for kind in section.rows
                for key in _rows_of(kind, self.services.backend)
                if key in self._rows
            ]
            heading = section.title.upper()
            if not keys and not section.wired:
                heading = line(_cell(heading, _INDENT + title), UNAVAILABLE)
            entries.append((f"{HEADING}{section.key}", heading))
            entries += [
                (key, " " * _INDENT + line(_cell(row.title, title), row.word))
                for key, row in ((key, self._rows[key]) for key in keys)
            ]
        self.show_choices(tuple(entries), highlight=self._highlighted_row(entries))
        self._draw_strip()

    def _draw_strip(self) -> None:
        """Say the rest about the row the cursor is on."""
        found = self.query("#strip")
        if not found or not self._rows:
            return
        choices = self.query_one("#choices", OptionList)
        at = choices.highlighted
        row = None if at is None else self._rows.get(choices.get_option_at_index(at).id or "")
        most = max(_STRIP_LINES, self.size.height // 2)
        lines = _strip_lines(row.said, max(self.size.width - 2, 1), most) if row else []
        strip = found.first(Static)
        strip.styles.height = 1 + max(_STRIP_LINES, len(lines))
        strip.update("\n".join(lines))
        # A notice stands over the list, never over the strip: what a press costs is read there.
        for rack in self.query("ToastRack"):
            rack.styles.margin = (0, 0, _FOOTER_LINES + int(strip.styles.height.value), 0)
        # A taller strip leaves the list fewer lines, and the cursor may be on one of those.
        self.call_after_refresh(choices.scroll_to_highlight)

    def on_option_list_option_highlighted(self, _event: OptionList.OptionHighlighted) -> None:
        self._draw_strip()
        choices = self.query_one("#choices", OptionList)
        if choices.highlighted == 1:
            # The cursor cannot rest on the first heading, so nothing else scrolls back to it.
            choices.scroll_home(animate=False)

    def on_resize(self, _event: events.Resize) -> None:
        if self.showing and self._rows:
            self._lay_rows()

    def _highlighted_row(self, entries: list[tuple[str, str]]) -> int:
        """Keep the cursor on the row the owner is acting on across a redraw.

        A press redraws every row, and `show_choices` rests on row 0 by default -- so pressing
        Enter on the Codex row once would move the cursor to the Claude row, and pressing Enter
        again would change a different provider's setting than the one the owner just changed.
        That is the cursor-moved-under-the-press hazard DEC-052 and DEC-062 are about, and it
        got worse rather than better as the screen grew: this is the one position where *every*
        row mutates something, so there is no harmless row for a sprung cursor to land on.
        """
        keys = [key for key, _ in entries]
        if self._at_row in keys:
            at, self._at_row = keys.index(self._at_row), None
            return at
        choices = self.query_one("#choices", OptionList)
        highlighted = choices.highlighted
        if highlighted is not None:
            held = choices.get_option_at_index(highlighted).id
            if held in keys:
                return keys.index(held)
        return next(at for at, key in enumerate(keys) if not key.startswith(HEADING))

    async def choose(self, key: str) -> None:
        """Act on the row the owner pressed.

        **This is the screen handler every chooser a row opens is raised from**, reached from
        `on_option_list_option_selected` on this screen's own message pump -- which is what
        makes the suspension inside `ask_for_host_direction` and its siblings safe (DEC-025).
        No row asks a yes-or-no question any more (DEC-169). A row that posted to a binding
        instead would be the caller DEC-068 forbids.
        """
        backend = self.services.backend
        for remote_default in backend.remote_control_defaults.values():
            if key == remote_default_row(remote_default):
                await self.advance_remote_control_default(remote_default.profile_id)
                return
        presets = backend.permission_presets
        for profile_id in presets.profiles if presets is not None else ():
            if key == permissions_row(profile_id):
                await self.choose_permissions(profile_id)
                return
        for profile_id, said in presets.unoffered.items() if presets is not None else ():
            if key == permissions_row(profile_id):
                self.announce(said)
                return
        models = backend.model_defaults
        for profile_id in models.profiles if models is not None else ():
            if key == model_row(profile_id):
                await self.open_model_name(profile_id)
                return
            if key == effort_row(profile_id):
                await self.advance_effort(profile_id)
                return
        for profile_id, said in models.unoffered.items() if models is not None else ():
            if key == model_row(profile_id):
                self.announce(said)
                return
        for setting in switched_accounts(backend.limit_accounts):
            if key == limits_row(setting):
                if setting.keys is not None:
                    await self.open_account(setting.account)
                else:
                    await self.advance_declared_limits(setting.account)
                return
        for profile_id in backend.host_remote_controls:
            if key == host_settings_row(profile_id):
                await self.press_host_remote_control(profile_id)
                return
            if key == phones_row(profile_id):
                await self.press_host_phones(profile_id)
                return
        if key == _OPENCODE_ROW:
            await self.confirm_opencode_pairing()
            return
        if key == _RESUME_ROW:
            await self.flip_resume()
            return
        if key == _EARLY_RESET_ROW:
            await self.advance_early_reset()
            return
        if key == _ROLLOVER_ROW:
            await self.flip_rollover()
            return
        if key == _RESTART_RESUME_ROW:
            await self.flip_restart_resume()
            return
        if key == _THEME_ROW:
            await self.advance_theme()
            return
        if key == _ORDER_ROW:
            await self.advance_project_order()

    async def _read_model_value(self, settings: ModelDefaultSettings, profile_id: ProfileId) -> str:
        model = (await settings.read(profile_id)).model
        return OWN_DEFAULT if model is None else model

    async def _read_effort_value(
        self, settings: ModelDefaultSettings, profile_id: ProfileId
    ) -> str:
        effort = (await settings.read(profile_id)).effort
        return OWN_DEFAULT if effort is None else effort

    async def open_model_name(self, profile_id: ProfileId) -> None:
        from remote_agents.adapters.tui.screens.model_name import ModelNameScreen

        settings = self.services.backend.model_defaults
        reading = self._models.get(profile_id)
        if settings is None or reading is None or self.tui.busy:
            return
        title = settings.model_row(profile_id)
        try:
            current = await reading.read(partial(self._read_model_value, settings, profile_id))
        except Exception as error:
            self._draw_settings_rows()
            self.announce(f"{title} could not be read: {error}")
            return
        if self._out_of_date(reading, title):
            return
        await self.advance_to(ModelNameScreen(profile_id, current))

    async def advance_effort(self, profile_id: ProfileId) -> None:
        settings = self.services.backend.model_defaults
        reading = self._efforts.get(profile_id)
        if settings is None or reading is None or self.tui.busy:
            return
        title = settings.effort_row(profile_id)
        if not settings.profiles[profile_id].effort_levels:
            self.announce(f"{title}: {settings.row(profile_id)} declares no effort levels.")
            return
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {title}…"):
                    held = await reading.read(
                        partial(self._read_effort_value, settings, profile_id)
                    )
                    if self._out_of_date(reading, title):
                        return
                    intended = settings.next_effort(profile_id, held)
                    await settings.set_effort(profile_id, intended, shown=held)
                    landed = await reading.read(
                        partial(self._read_effort_value, settings, profile_id)
                    )
            except Exception as error:
                reading.stale = True
                self._draw_settings_rows()
                _LOG.exception("%s could not be changed", title)
                self.announce(
                    f"{title} could not be confirmed: {error} Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = settings.effort_word(landed)
            if stored_choice(landed) == stored_choice(intended):
                self.set_status(f"{title} is now {word}.")
            else:
                self.announce(f"{title} could not be changed; it is still {word}.")

    async def choose_permissions(self, profile_id: ProfileId) -> None:
        from remote_agents.adapters.tui.screens.permissions import PermissionsScreen

        settings = self.services.backend.permission_presets
        if settings is None or self.tui.busy:
            return
        try:
            current = await self._permissions[profile_id].read(partial(settings.read, profile_id))
        except Exception as error:
            self._draw_settings_rows()
            self.announce(f"Launch permissions could not be read: {error}")
            return

        async def save(value: PermissionPreset | None) -> None:
            if value is None:
                raise ValueError("choose a permission preset")
            await settings.set(profile_id, value)

        await self.advance_to(
            PermissionsScreen(
                current,
                save,
                choices=settings.choices(profile_id),
                title=settings.title(profile_id),
                lacks=settings.lacks(profile_id),
            )
        )

    async def open_account(self, account: AccountId) -> None:
        """The step of an account that takes a key, raised on this screen's own pump (DEC-025)."""
        from remote_agents.adapters.tui.screens.account_key import AccountKeyScreen

        if not self.tui.busy:
            await self.advance_to(AccountKeyScreen(account))

    def _out_of_date[T](self, reading: _Reading[T], title: str) -> bool:
        """Whether a press was made on a row that showed another value than is stored.

        The bot writes the same settings, and this page is not a live view. A press steps on from
        what is stored, so on such a row it would do another thing than the owner meant: "on"
        would turn off what the bot had just turned on. The row is drawn again and the press is
        the owner's to repeat, after `HOST_SETTLE_SECONDS`, so that a quick second one is not
        taken for that. Presses on a row that nobody else changed are not held.
        """
        now, turned_over = time.monotonic(), reading.turned_over
        moved = reading.value != reading.drawn
        if not moved and (turned_over is None or now - turned_over >= HOST_SETTLE_SECONDS):
            return False
        reading.turned_over = now
        self._draw_settings_rows()
        if moved:
            self.announce(f"{title} {_NOT_WHAT_IT_SHOWED}", severity="warning")
        else:
            self.announce(f"{title} {_ONLY_JUST_NOW}")
        return True

    async def advance_declared_limits(self, account: AccountId) -> None:
        """One press on a limits row: read, write the next value, read back, say what it now
        is. One handler for every switch a vertical declares (ARCH-10).

        **No switch asks first** (DEC-169): the read, write and read-back all sit under one
        "Changing" status. A value that reads a login or calls out says so in its label, and the
        row draws the label of the value its press writes, which is where the owner learns it
        before the press; it is one press back.

        **A refused write is reported as a refusal, detected by the read-back.** `write` cannot
        raise to say it declined -- and `write_limits_key` declines more shapes than any other
        writer here, every one of them something an owner can produce by hand-editing their own
        `config.toml` -- so the only signal on this side is that the re-read is not what was
        asked for.
        """
        setting = self.services.backend.limit_accounts.get(account)
        reading = self._limits.get(account)
        if setting is None or reading is None or self.tui.busy:
            return
        spec, port = setting.spec, setting.port
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {spec.title}…"):
                    held = await reading.read(port.read)
                    if self._out_of_date(reading, spec.title):
                        return
                    intended = next_choice(spec.cycle, held)
                    await port.write(intended)
                    verified = await reading.read(port.read)
            except Exception as error:
                reading.stale = True
                self._draw_settings_rows()
                _LOG.exception("%s could not be changed", spec.title)
                # Not "was not changed": the write may have landed and only the read-back
                # failed, which would make that sentence the false half of a true-sounding pair.
                self.announce(
                    f"{spec.title} could not be confirmed: {error} "
                    "Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = spec.labels.get(verified, verified)
            if verified == intended:
                self.set_status(f"{spec.title} is now {word}.")
            else:
                self.announce(f"{spec.title} could not be changed; it is still {word}.")

    async def flip_resume(self) -> None:
        """One press: read, flip, write, read back, say what it now is.

        `advance_declared_limits`'s shape for a switch that asks nothing: a press on a row that is
        out of date changes nothing (`_out_of_date`; the bot writes the same file), and a refused
        write is detected by the read-back, because the port cannot raise to say it declined.
        """
        port = self.services.backend.resume_after_limit
        if port is None or self.tui.busy:
            return
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {RESUME_TITLE}…"):
                    held = await self._resume.read(port.read)
                    if self._out_of_date(self._resume, RESUME_TITLE):
                        return
                    intended = not held
                    await port.write(intended)
                    verified = await self._resume.read(port.read)
            except Exception as error:
                self._resume.stale = True
                self._draw_settings_rows()
                _LOG.exception("the resume switch could not be changed")
                self.announce(
                    f"{RESUME_TITLE} could not be confirmed: {error} "
                    "Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = RESUME_LABELS[verified]
            if verified == intended:
                self.set_status(f"{RESUME_TITLE} is now {word}.")
            else:
                self.announce(f"{RESUME_TITLE} could not be changed; it is still {word}.")

    async def flip_rollover(self) -> None:
        """One press: read, flip, write, read back, say what it now is -- `flip_resume`'s shape."""
        port = self.services.backend.auto_rollover
        if port is None or self.tui.busy:
            return
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {ROLLOVER_TITLE}…"):
                    held = await self._rollover.read(port.read)
                    if self._out_of_date(self._rollover, ROLLOVER_TITLE):
                        return
                    intended = not held
                    await port.write(intended)
                    verified = await self._rollover.read(port.read)
            except Exception as error:
                self._rollover.stale = True
                self._draw_settings_rows()
                _LOG.exception("the rollover switch could not be changed")
                self.announce(
                    f"{ROLLOVER_TITLE} could not be confirmed: {error} "
                    "Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = ROLLOVER_LABELS[verified]
            if verified == intended:
                self.set_status(f"{ROLLOVER_TITLE} is now {word}.")
            else:
                self.announce(f"{ROLLOVER_TITLE} could not be changed; it is still {word}.")

    async def advance_early_reset(self) -> None:
        """One press: read, advance by one, write, read back: `advance_declared_limits`'s shape."""
        port = self.services.backend.early_reset_notice
        if port is None or self.tui.busy:
            return
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {EARLY_RESET_TITLE}…"):
                    held = await self._early_reset.read(port.read)
                    if self._out_of_date(self._early_reset, EARLY_RESET_TITLE):
                        return
                    intended = next_early_reset_notice(held)
                    await port.write(intended)
                    verified = await self._early_reset.read(port.read)
            except Exception as error:
                self._early_reset.stale = True
                self._draw_settings_rows()
                _LOG.exception("the early-reset notice choice could not be changed")
                self.announce(
                    f"{EARLY_RESET_TITLE} could not be confirmed: {error} "
                    "Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = EARLY_RESET_LABELS.get(verified, verified)
            if verified == intended:
                self.set_status(f"{EARLY_RESET_TITLE} is now {word}.")
            else:
                self.announce(f"{EARLY_RESET_TITLE} could not be changed; it is still {word}.")

    async def flip_restart_resume(self) -> None:
        """One press: read, flip, write, read back, say what it now is -- `flip_resume`'s shape."""
        port = self.services.backend.resume_interrupted
        if port is None or self.tui.busy:
            return
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {RESTART_RESUME_TITLE}…"):
                    held = await self._restart_resume.read(port.read)
                    if self._out_of_date(self._restart_resume, RESTART_RESUME_TITLE):
                        return
                    intended = not held
                    await port.write(intended)
                    verified = await self._restart_resume.read(port.read)
            except Exception as error:
                self._restart_resume.stale = True
                self._draw_settings_rows()
                _LOG.exception("the restart-resume switch could not be changed")
                self.announce(
                    f"{RESTART_RESUME_TITLE} could not be confirmed: {error} "
                    "Reopen Settings to see what it says."
                )
                return
            if not self.showing:
                return
            self._draw_settings_rows()
            word = RESTART_RESUME_LABELS[verified]
            if verified == intended:
                self.set_status(f"{RESTART_RESUME_TITLE} is now {word}.")
            else:
                self.announce(f"{RESTART_RESUME_TITLE} could not be changed; it is still {word}.")

    async def advance_theme(self) -> None:
        """One press: move to the other relay theme, and say whether it will be remembered.

        **No `awaiting` cover and no port.** The two rows above ask something outside this
        process and can be kept waiting; this one assigns a reactive and writes a small file
        on the way out of the signal, so a spinner would be drawn and removed inside one
        frame. The guard is still held, because a press that redraws the row must not be able
        to interleave with the Codex row's modal.

        **The change is never in doubt; only the memory of it is.** `write_theme` is total and
        a host that wired no preferences path stores nothing at all -- so the sentence on a
        failure is *"is now day, but it could not be remembered"* and not the Claude row's
        *"could not be changed; it is still off"*. Saying the latter here would be false twice
        over: the theme did change, and the owner can see that it did.
        """
        if self.tui.busy:
            return
        async with self.holding_the_guard():
            intended = next_theme(self._theme)
            # The assignment is the switch, and `RemoteAgentsTui.watch_theme` writes inside it,
            # so the read-back on the next line sees this press. This row deliberately does not
            # call `write_theme` itself, or the palette and the row would be two writers of one
            # preference.
            self.tui.theme = intended
            stored = read_theme(self.services.preferences_path)
            self._read_preferences()
            if not self.showing:
                return
            self._draw_settings_rows()
            word = THEME_LABELS.get(intended, intended)
            if stored == intended:
                self.set_status(f"{THEME_TITLE} is now {word}.")
            else:
                self.announce(
                    f"{THEME_TITLE} is now {word}, but it could not be remembered "
                    "and this surface will open in the other one.",
                    severity="warning",
                )

    async def advance_project_order(self) -> None:
        """One press: re-sort the catalogue the other way, and say whether it will be kept.

        The ordering itself belongs to the app -- `switch_project_order` holds both the chosen
        order and the snapshot it applies to, and the projects position re-draws from that on
        its next reveal -- so this row is a second caller of the key `o` already has, not a
        second implementation of it. The refusal wording is `advance_theme`'s, for the same
        reason: the list *is* re-ordered, whatever the file managed to record.
        """
        if self.tui.busy:
            return
        async with self.holding_the_guard():
            chosen = await self.tui.switch_project_order()
            stored = read_project_order(self.services.preferences_path)
            self._read_preferences()
            if not self.showing:
                return
            self._draw_settings_rows()
            word = PROJECT_ORDER_LABELS.get(chosen, chosen)
            if stored == chosen:
                self.set_status(f"{PROJECT_ORDER_TITLE} is now {word}.")
            else:
                self.announce(
                    f"{PROJECT_ORDER_TITLE} is now {word}, but it could not be remembered "
                    "and this surface will open in the other one.",
                    severity="warning",
                )

    async def advance_remote_control_default(self, profile_id: ProfileId) -> None:
        """One press: read, advance by one, write, read back, say what it now is.

        **No confirmation**, and that is a decision rather than an omission. A confirmation
        exists to stop an owner changing something they cannot put back; this writes one key
        into a file, takes effect at the agent's next start, and as many presses as it has states
        return it to where it began. What a press opens is drawn under the row instead
        (DEC-169). Asking here would be the confirmation fatigue DEC-018 declined to buy.

        **The row is redrawn from a fresh read rather than from the value written.** Writing
        `PROVIDER_DEFAULT` *removes* the key instead of storing a third value, and a failed
        write is one log line rather than an exception -- so what the file now says is the only
        honest thing to draw, and it is the one thing a surface drawing its own intention would
        get wrong exactly when it mattered.

        **A refused write is reported as a refusal, and it is detected by comparing what the file
        now says against what the press intended.** An earlier version of this docstring claimed
        the status line solved that on its own -- *"a row that changed and a row that refused look
        identical to someone who has just pressed a key"* -- and it did not: the line named
        whatever the file held, so a refused advance to `on` produced *"is now on"*, which is
        character-for-character what a successful advance to `on` produces. The port raises only
        where the re-read would tell it wrong; any other refusal is one log line (a
        `HookInstallError` from an unreproducible settings file), so the signal here is that the
        re-read is not the value asked for. Found by the Stage 3 gate's adversarial review.

        **A press acts only on the value its row showed.** The other surface may have written since,
        and the step from there is another one: a press meant as "off" could open every session to
        come. The row is drawn again and the press is the owner's to repeat.
        """
        setting = self.services.backend.remote_control_defaults.get(profile_id)
        reading = self._remote_defaults.get(profile_id)
        if setting is None or reading is None or self.tui.busy:
            return
        port, title, spec = setting.port, setting.title, setting.spec
        settled = self._default_settled.get(profile_id)
        if settled is not None and time.monotonic() - settled < HOST_SETTLE_SECONDS:
            self._default_settled[profile_id] = time.monotonic()
            self.announce(f"{title} {_ONLY_JUST_NOW}")
            return
        drawn = self._default_drawn.get(profile_id)
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {title}…"):
                    held = await reading.read(port.read)
                    if held is not drawn:
                        self._draw_settings_rows()
                        self.announce(
                            f"{title} {_NOT_WHAT_IT_SHOWED}",
                            severity="warning",
                        )
                        return
                    intended = next_remote_control_default(held, spec.states)
                    await port.write(intended)
                    # Read back rather than drawing `intended`. The write may have been refused,
                    # and `PROVIDER_DEFAULT` is stored as the key's *absence*, so the file is the
                    # only thing that knows.
                    verified = await reading.read(port.read)
            except Exception as error:
                reading.stale = True
                self._draw_settings_rows()
                _LOG.exception("%s's stored default could not be changed", title)
                # Not "was not changed": the write may have landed and only the read-back failed,
                # in which case that sentence would be the false half of a true-sounding pair.
                self.announce(
                    f"{title} could not be confirmed: {error} Reopen Settings to see what it says."
                )
                return
            finally:
                if spec.cautions:
                    self._default_settled[profile_id] = time.monotonic()
            if not self.showing:
                return
            self._draw_settings_rows()
            word = remote_control_default_word(verified)
            if verified is intended:
                self.set_status(f"{title} is now {word}. {spec.holds_for}".rstrip())
            else:
                by_hand = remote_control_default_by_hand(spec)
                self.announce(
                    f"{title} could not be changed; it is still {word}. {by_hand}".rstrip()
                )

    def _note_drawn_directions(self, profile_id: ProfileId) -> None:
        """The directions a switch's row is about to be drawn with, which a press is held to.

        With no reading yet it is both; `_read_every_row` says why."""
        reading = self._host_statuses[profile_id].value
        cautions = self.services.backend.host_remote_controls[profile_id].spec.cautions
        directions = (
            host_remote_control_directions(reading) if reading is not None else tuple(cautions)
        )
        if self._host_drawn.get(profile_id, directions) != directions:
            self._host_settled[profile_id] = time.monotonic()
        self._host_drawn[profile_id] = directions

    async def press_host_remote_control(self, profile_id: ProfileId) -> None:
        """Re-read the daemon and act in the direction its reading opens, on the press.

        One press acts (DEC-169, OD-19): the strip says what each direction costs while the
        cursor is on the row (`HostRemoteControlSpec.cautions`), so nothing is asked after the
        press.
        The one press that sets this machine's host toggle in the terminal: the dashboard's `h`
        key opens this row rather than acting (`DashboardScreen.open_host_remote_control`),
        because this row is where what each direction costs is drawn before the press.

        The guard is held across the re-read and any direction chooser, so an escape landing
        mid-read cannot pop this screen out from under it, and it is released before the call
        that takes the guard itself.

        **The direction comes from the fresh read, not from the drawn row**, which may be as
        old as the last time this screen was opened. One that the row had not drawn is not acted
        on: a press meant as "off" would open this computer, unwarned, where the other surface
        had turned it off since. The row is drawn again and the press is the owner's to repeat.
        Where the policy opens *two* directions --
        ERRORED and UNREACHABLE, the two readings that mean "we do not know" -- this asks which
        rather than guessing, and announces the reading and its remedy first, because an owner
        pressing a button that cannot explain itself is the failure this whole line exists to
        end.
        """
        control = self.services.backend.host_remote_controls.get(profile_id)
        if control is None or self.tui.busy:
            return
        spec = control.spec
        settled = self._host_settled.get(profile_id)
        if settled is not None and time.monotonic() - settled < HOST_SETTLE_SECONDS:
            self._host_settled[profile_id] = time.monotonic()
            self.announce(f"{spec.title} {_ONLY_JUST_NOW}")
            return
        drawn = self._host_drawn.get(profile_id, ())
        async with self.holding_the_guard():
            await self._read_every_row(patience=None)
            if not self.showing:
                return
            self._draw_settings_rows()
            if self._host_statuses[profile_id].stale:
                self.announce(f"{spec.title} could not be read. Try refreshing Settings.")
                return
            status = self._host_statuses[profile_id].value
            directions = host_remote_control_directions(status)
            if not directions:
                return
            if directions != drawn:
                self._host_settled[profile_id] = time.monotonic()
                self.announce(
                    f"{spec.title} was read again, and is not what this row showed. "
                    "Nothing was done. Read the row and press again.",
                    severity="warning",
                )
                return
            chosen = directions[0]
            if len(directions) > 1:
                # The remedy is for an agent that does not say itself what its readings mean.
                own_words = status is None or status.reason or spec.explanations
                remedy = "" if own_words else _HOST_AMBIGUOUS_REMEDY.get(status.connection, "")
                if remedy:
                    self.announce(
                        f"{host_remote_control_line(status, spec.title)}. {remedy}".strip(),
                        severity="warning",
                    )
                explanation = host_explanation(status, spec) if status else ""
                picked = await self.tui.ask_for_host_direction(spec, directions, explanation)
                if picked is None:
                    # A key held down opens the list and cancels it. It is not to open it again.
                    self._host_settled[profile_id] = time.monotonic()
                    return
                chosen = picked
        try:
            await self.tui.set_host_remote_control(profile_id, chosen, self)
        finally:
            self._host_settled[profile_id] = time.monotonic()

    async def press_host_phones(self, profile_id: ProfileId) -> None:
        """Look for phones that ask this agent to pair, and offer both answers to each.

        A key held down would open the agent's panel again and again, so a press right after one
        that ended is refused, as on the switch's own row."""
        control = self.services.backend.host_remote_controls.get(profile_id)
        if control is None or self.tui.busy:
            return
        settled = self._host_settled.get(profile_id)
        if settled is not None and time.monotonic() - settled < HOST_SETTLE_SECONDS:
            self._host_settled[profile_id] = time.monotonic()
            self.announce(f"{control.spec.title} {_ONLY_JUST_NOW}")
            return
        self._drop_the_last_answer()
        try:
            await self.tui.answer_host_phones(profile_id, self)
        finally:
            self._host_settled[profile_id] = time.monotonic()
        # The look read the switch too, in the same panel.
        await self._read_every_row()
        self._draw_settings_rows()

    async def confirm_opencode_pairing(self) -> None:
        """Choose one OpenCode host-pairing transition and act on it, from this screen handler.

        The choice is the press (DEC-169, superseding DEC-163 and DEC-164): the chooser lists
        what each action does before it is chosen. The action is then proposed afresh and held
        against the state key of the proposal the chooser drew; a service or a set of sessions
        that changed since is refused `STALE_STATE`, and nothing runs.
        """
        pairing = self.services.backend.host_pairing
        if pairing is None or self.tui.busy:
            return
        link_to_show: tuple[PairingLink, bool] | None = None
        async with self.holding_the_guard():
            await self._read_every_row()
            if not self.showing:
                return
            self._draw_settings_rows()
            if self._opencode_pairing.stale or self._opencode_pairing.value is None:
                self.announce(
                    f"{OPENCODE_PAIRING_TITLE} could not be read. Try refreshing Settings."
                )
                return
            reading, proposals = await pairing.offered()
            if not proposals:
                self.announce(
                    f"{opencode_pairing_line(reading)}. "
                    f"{OPENCODE_PAIRING_STATE_NOTES[reading.state]} "
                    f"{OPENCODE_PAIRING_SCOPE}"
                )
                return
            drawn = {p.action: opencode_pairing_state_key(p) for p in proposals}
            action = await self.tui.ask_for_opencode_pairing_action(reading, proposals)
            if action is None:
                return
            proposal = await pairing.propose(action)
            if opencode_pairing_state_key(proposal) != drawn.get(action):
                self._opencode_pairing.value = proposal.reading
                self._opencode_pairing.stale = False
                self._draw_settings_rows()
                self.announce(opencode_pairing_refusal_text(PairingFailure.STALE_STATE))
                return
            if not proposal.allowed:
                self._opencode_pairing.value = proposal.reading
                self._opencode_pairing.stale = False
                self._draw_settings_rows()
                self.announce(opencode_pairing_result_text(proposal))
                return
            try:
                async with self.awaiting(f"Updating {OPENCODE_PAIRING_TITLE}…"):
                    outcome = await pairing.confirm(
                        proposal,
                        idempotency_key=_pairing_idempotency_key(),
                        confirmed=True,
                    )
            except Exception as error:
                _LOG.error(
                    "the OpenCode pairing action could not be confirmed: %s",
                    type(error).__name__,
                )
                self.announce(
                    f"{OPENCODE_PAIRING_TITLE} could not be confirmed: "
                    "The shared service did not confirm the change."
                )
                return
            self._opencode_pairing.value = outcome.reading
            self._opencode_pairing.stale = False
            self._draw_settings_rows()
            if not outcome.succeeded:
                self.announce(opencode_pairing_result_text(outcome))
                return
            if outcome.link is not None:
                link_to_show = (outcome.link, action is PairingAction.PAIR_REMOTE)
            elif outcome.not_back:
                self.announce(opencode_pairing_result_text(outcome))
            else:
                self.set_status(f"{opencode_pairing_line(outcome.reading)}.")
        if link_to_show is not None:
            link, remote = link_to_show
            await self.tui.show_opencode_pairing_link(link, remote=remote)

    def mark_host_remote_control_unconfirmed(self, profile_id: ProfileId) -> None:
        self._host_statuses[profile_id].stale = True
        self._draw_settings_rows()

    def show_host_remote_control(
        self, profile_id: ProfileId, status: HostRemoteControlStatus | None
    ) -> None:
        """Draw a reading this screen did not read itself, and name it in words.

        The one caller is `RemoteAgentsTui.set_host_remote_control`, which has just been handed
        the daemon's own reading of the change it made -- so asking again would be a second
        round trip that could only disagree with the one just made. Named the same as
        `LimitsRegion`'s method of the same job, because the app drives both positions through
        it and a second name would be a second thing for that one caller to know about.
        """
        reading = self._host_statuses[profile_id]
        reading.value = status
        reading.stale = False
        self._draw_settings_rows()
        self.set_status(f"{reading.line()}.")


def _pairing_idempotency_key() -> str:
    from uuid import uuid4

    return f"tui-{uuid4()}"
