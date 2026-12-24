"""Classify a pane capture as an idle composer, a running turn, a dialog, or none of those.

The prompt relay (DEC-099) types into a pane only when this answers IDLE, so the classifier is
built to fail towards *not* idle: a screen it cannot place is UNKNOWN, a dialog anywhere on the
screen wins over everything, and the composer is found by its structure at the bottom of the
capture rather than by a phrase that an agent's own output could also contain. The patterns are
the verticals' (`ProviderDescriptor.composer`); nothing here names a provider.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from enum import Enum
from typing import Literal, NamedTuple

from remote_agents.adapters.tmux.trust import classify_trust_capture
from remote_agents.domain.trust import TrustState
from remote_agents.ports.prompt_rules import takes_commands
from remote_agents.ports.provider_descriptor import (
    ComposerScreen,
    HookIdentity,
    OwnerDialog,
    ProviderDescriptor,
)
from remote_agents.ports.terminal import PromptReason


class PaneState(Enum):
    """What a capture shows, as far as typing a prompt into it is concerned."""

    IDLE = "idle"
    """The agent's composer is on screen and empty, with no turn running and no dialog up."""
    BUSY = "busy"
    """A turn is running."""
    COMPOSING = "composing"
    """The composer already holds text; a paste would be joined to it."""
    DIALOG = "dialog"
    """A dialog is up. Nothing is ever typed into one."""
    UNKNOWN = "unknown"
    """The screen is not recognisably this agent's composer. Never treated as idle."""


_ESCAPE = re.compile(r"\x1b\[[0-9;:?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
"""What `capture-pane -e` keeps: CSI sequences (colour, dim) and OSC ones (Claude's hyperlinks).

OSC too, because Claude draws OSC 8 links into its screens, and one at the head of a dialog's
line would hide the anchored dialog pattern -- reading a dialog as a screen nothing recognises,
which a stop is allowed onto. An OSC left unterminated survives, and anything behind it on its
line reads as absent."""


def unstyled(capture: str) -> str:
    """A styled capture with its escape sequences removed and every row kept."""
    return _ESCAPE.sub("", capture)


_EDGE = "│"
_EDGE_SLACK = 4
"""How many columns a row's panel edge may be from the declared one: a title's emoji may be
drawn wider or narrower than its Unicode width says."""


def _columns(text: str) -> int:
    """How many terminal columns `text` takes."""
    return sum(
        0
        if unicodedata.combining(char) or unicodedata.category(char) in ("Cf", "Mn")
        else 2
        if unicodedata.east_asian_width(char) in ("W", "F")
        else 1
        for char in text
    )


def main_area(capture: str, descriptor: ProviderDescriptor) -> str:
    """The capture, styled or not, without the panel the agent draws down its left side."""
    declared = descriptor.composer
    return capture if declared is None else _beside_panel(capture, declared)


def _beside_panel(capture: str, declared: ComposerScreen) -> str:
    """`main_area`. The panel lists the owner's other sessions, so its words are never this
    session's screen. Cut only when every written row has the edge: a row without one means
    something else is drawn there, and the screen is left whole to read as unrecognised."""
    if declared.side_panel is None:
        return capture
    rows = capture.split("\n")
    shown = [unstyled(row) for row in rows]
    panel = next((found for row in shown if (found := re.match(declared.side_panel, row))), None)
    if panel is None:
        return capture
    edge = _columns(panel.group(0))
    kept: list[str] = []
    for row, text in zip(rows, shown, strict=True):
        if not text.strip():
            kept.append(row)
            continue
        distances = [
            abs(_columns(text[: found.start()]) - edge) for found in re.finditer(_EDGE, text)
        ]
        if not distances or min(distances) > _EDGE_SLACK:
            return capture
        nearest = distances.index(min(distances)) + 1
        # The same `│` in the styled row; the panel's escapes stay, since a style may run on.
        cut = [found.end() for found in re.finditer(_EDGE, row)][nearest - 1]
        kept.append("".join(_ESCAPE.findall(row[:cut])) + row[cut:])
    return "\n".join(kept)


def _normalised(capture: str) -> str:
    """The capture without styling, trailing spaces or blank lines, so `\\Z` is the last drawn row.

    Blank rows carry no meaning to any of the patterns -- agents space their layout differently
    at different sizes (Codex draws one between its composer and model line) -- and a draft is
    compared without its blank lines anyway. A styled capture (`capture-pane -e`) reads the same
    as a plain one here; only `_without_ghost` looks at the styling.
    """
    plain = _ESCAPE.sub("", capture)
    return "\n".join(line.rstrip() for line in plain.splitlines() if line.strip())


def _screen(capture: str, declared: ComposerScreen) -> str:
    """`_normalised`, less the lines the agent declares as decoration -- what every one of its
    patterns is matched against, so none can see a rule the agent may add, move or drop."""
    screen = _normalised(_beside_panel(capture, declared))
    if not declared.decorations:
        return screen
    return "\n".join(
        line
        for line in screen.splitlines()
        if not any(re.search(pattern, line) for pattern in declared.decorations)
    )


def _without_ghost(capture: str, style: Literal["dim", "italic"]) -> str:
    """A styled capture with every run in `style` removed, then its styling.

    Claude 2.1.280 fills its empty composer with a suggested next message, drawn dim, after a
    turn ends (`idle_suggestion.txt`). As plain text it is indistinguishable from a typed draft,
    so every idle pane with a suggestion read COMPOSING and every relayed message was refused;
    a typed or pasted draft is never dim. Grok's is italic, and did the same. Only the draft is
    read from this: such text elsewhere (the status line's separators) changes nothing a pattern
    here needs.
    """
    kept: list[str] = []
    ghost = False
    position = 0
    for escape in _ESCAPE.finditer(capture):
        if not ghost:
            kept.append(capture[position : escape.start()])
        else:
            kept.append("".join(c for c in capture[position : escape.start()] if c == "\n"))
        position = escape.end()
        sequence = escape.group()
        if sequence.endswith("m"):
            ghost = _styled_after(sequence[2:-1], ghost, _SGR[style])
    kept.append(capture[position:] if not ghost else "")
    return "".join(kept)


_SGR = {"dim": ("2", "22"), "italic": ("3", "23")}
"""The SGR value that starts each style and the one that ends it."""


def _styled_after(parameters: str, styled: bool, style: tuple[str, str]) -> bool:
    """Whether text after an SGR sequence with these `parameters` is in the style."""
    starts, ends = style
    values = re.split(r"[;:]", parameters) if parameters else ["0"]
    index = 0
    while index < len(values):
        value = values[index]
        if value in ("", "0", ends):
            styled = False
        elif value == starts:
            styled = True
        elif value in ("38", "48", "58") and index + 1 < len(values):
            # An extended colour: its `2;r;g;b` or `5;n` are colour values, not a style.
            # `38;2;r;g;b` is five values and `38;5;n` three.
            index += 5 if values[index + 1] == "2" else 3
            continue
        index += 1
    return styled


def _found(patterns: tuple[str, ...], screen: str) -> bool:
    return any(re.search(pattern, screen, re.MULTILINE) for pattern in patterns)


def _draft_rows(screen: str, declared: ComposerScreen) -> list[str] | None:
    match = re.search(declared.composer, screen, re.MULTILINE)
    return None if match is None else match.group("draft").splitlines()


def _draft(screen: str, declared: ComposerScreen) -> str | None:
    rows = _draft_rows(screen, declared)
    if rows is None:
        return None
    if declared.scrolled is not None:
        rows = [re.sub(declared.scrolled, "", row) for row in rows]
    lines = [re.sub(declared.draft_line, "", row).strip() for row in rows]
    draft = "\n".join(line for line in lines if line)
    if not draft and _scrolls(screen, declared):
        return _OUT_OF_SIGHT
    if any(re.fullmatch(pattern, draft) for pattern in declared.placeholders):
        return ""
    return draft


_OUT_OF_SIGHT = "\N{HORIZONTAL ELLIPSIS}"
"""What a draft reads as when every row of it that is drawn is blank and the rest is scrolled
away: text is held, and it is not the empty box a message may be pasted into."""


def _scrolls(screen: str, declared: ComposerScreen) -> bool:
    pattern = declared.scrolled
    return pattern is not None and any(
        re.search(pattern, row) for row in _draft_rows(screen, declared) or []
    )


def _held(capture: str, declared: ComposerScreen) -> str | None:
    """The composer's draft, with a suggestion read as the empty composer it sits in."""
    # Before the suggestion goes: the panel's own is what its edge is counted across.
    capture = _beside_panel(capture, declared)
    draft = _draft(_screen(capture, declared), declared)
    if draft and "\x1b[" in capture:
        unghosted = _draft(
            _screen(_without_ghost(capture, declared.suggestion), declared), declared
        )
        if unghosted == "":
            return ""
    return draft


def composer_draft(capture: str, descriptor: ProviderDescriptor) -> str | None:
    """What the composer holds, line for line -- `""` when empty -- or None when none is found.

    Lines are compared stripped and without blank lines, which is how both sides of a
    comparison (the text pasted and the text read back) are normalised by the caller.
    """
    declared = descriptor.composer
    if declared is None:
        return None
    return _held(capture, declared)


def dialog_on_screen(capture: str, descriptor: ProviderDescriptor) -> bool:
    """Whether one of the agent's dialog patterns is on the screen -- the check between the keys
    of a sequence, where `classify` is the wrong question.

    Partway through `/quit Enter Enter` the agent's own command menu can hide the composer, and
    then `classify` falls back to the folder-trust reading, which a trust box answered at launch
    and still drawn above satisfies (cursor-agent 2026.09.18/.23). What that fallback adds is only
    the stale box: a *live* trust dialog matches each agent's own declared dialog patterns too,
    as every `dialog_trust.txt` capture does (test_every_live_trust_dialog_is_a_declared_dialog).
    Whether an agent can raise one mid-session has not been measured; if it did, this catches it.
    """
    declared = descriptor.composer
    return declared is not None and _found(declared.dialogs, _screen(capture, declared))


def owner_dialog(capture: str, descriptor: ProviderDescriptor) -> OwnerDialog | None:
    """The dialog only the owner may answer that is on the screen, if the agent declares one.

    Read like `dialog_on_screen`, on the capture less its decorations, and only with this
    agent's own declarations: another agent's screen is never read with these patterns (BL-146).
    A look, never an act -- nothing is pressed on what this finds.
    """
    declared = descriptor.composer
    if declared is None or not declared.owner_dialogs:
        return None
    screen = _screen(capture, declared)
    return next(
        (
            dialog
            for dialog in declared.owner_dialogs
            if re.search(dialog.marker, screen, re.MULTILINE)
        ),
        None,
    )


def in_shell_mode(capture: str, descriptor: ProviderDescriptor) -> bool:
    """Whether the agent's composer is in shell mode (`!`), empty or not.

    Anything submitted there runs as a shell command, outside the agent's approvals, so a fixed
    sequence ending in `Enter` -- a stop's `/exit` -- must not be typed into it.
    """
    declared = descriptor.composer
    if declared is None or declared.shell is None:
        return False
    return re.search(declared.shell, _screen(capture, declared), re.MULTILINE) is not None


def shell_line_refusal(
    capture: str, descriptor: ProviderDescriptor, line: str
) -> PromptReason | None:
    """Why `Enter` may not be pressed on a pasted shell `line`, or None if it may.

    Shell mode, and the whole line, or it does not run as a shell command: a line that lost its
    start would reach the agent as a prompt, and a dialog would take the `Enter` as its answer.
    Spaces are dropped to compare, because the agent wraps a long line wherever it likes.
    """
    if dialog_on_screen(capture, descriptor):
        return PromptReason.DIALOG
    if not in_shell_mode(capture, descriptor):
        return PromptReason.DRAFT_NOT_SEEN
    # A loose containment over the whole screen, decorations kept: a shell line that is itself
    # rule-like must still be found.
    if "".join(line.split()) not in "".join(_normalised(main_area(capture, descriptor)).split()):
        return PromptReason.DRAFT_NOT_SEEN
    return None


def stale_shell_line(capture: str, descriptor: ProviderDescriptor, start: str) -> bool:
    """Whether the composer is in shell mode holding a line that begins `start`.

    Asked of the composer's own region, never the screen: a line that ran stays in the transcript.
    """
    declared = descriptor.composer
    if declared is None or declared.shell is None or dialog_on_screen(capture, descriptor):
        return False
    found = re.search(declared.shell, _screen(capture, declared), re.MULTILINE)
    return found is not None and "".join(start.split()) in "".join(found.group(0).split())


TURN_GRACE_SECONDS = 2.0
"""How long a freshly started turn marker reads busy whatever the screen shows (BL-108).

Right after a submit the hook has fired but the agent has not yet drawn the new prompt, so the
*previous* turn's footer is still the last line above the input box and the screen alone would
say "ended". Measured 2026-09-24 on Claude 2.1.282 (four turns, sampled every 20 ms): the screen
stopped reading "ended" 10-22 ms after `UserPromptSubmit` fired. Two seconds is far beyond that on
a loaded host, and erring long is safe: a young marker can only make the relay wait. Applied to
Codex too, where the gap to its title spinner was not measured separately; there it covers the
submit before the spinner starts, and a longer gap would only mean a turn read busy late."""


def classify(
    capture: str,
    descriptor: ProviderDescriptor,
    title: str = "",
    *,
    turn_started_at: datetime | None = None,
    now: datetime | None = None,
) -> PaneState:
    """IDLE only for an empty composer with no dialog and no running turn; see `PaneState`.

    `title` is the pane's title, for an agent that marks a running turn there
    (`ComposerScreen.busy_title`); a caller that has not read it passes nothing.

    `turn_started_at` is when the session's hook last marked a turn started, if its marker is
    there (DEC-104). A marked turn is BUSY while the marker is younger than `TURN_GRACE_SECONDS`,
    and after that until the screen shows the turn ended (`turn_ended`). It can only add a BUSY:
    it is consulted after the dialog and composer checks, and never makes a screen IDLE.
    """
    declared = descriptor.composer
    screen = _normalised(capture) if declared is None else _screen(capture, declared)
    if declared is None or not screen.strip():
        return PaneState.UNKNOWN
    if _found(declared.dialogs, screen):
        return PaneState.DIALOG
    draft = _held(capture, declared)
    if draft is None:
        # A live trust dialog replaces the composer; a leftover one (cursor-agent keeps the box
        # drawn above its composer after it is answered) sits over a composer that is found.
        trust = descriptor.trust_dialog
        if trust is not None and classify_trust_capture(screen, trust) is TrustState.AWAITING:
            return PaneState.DIALOG
        return PaneState.UNKNOWN
    if (
        _found(declared.busy, screen)
        or any(re.search(pattern, title) for pattern in declared.busy_title)
        or turn_running(capture, descriptor, title, turn_started_at, now)
    ):
        return PaneState.BUSY
    return PaneState.COMPOSING if draft else PaneState.IDLE


def idle_by_agent_word(
    capture: str,
    descriptor: ProviderDescriptor,
    state: PaneState,
    turn_ended_at: datetime | None,
    turn_started_at: datetime | None,
) -> bool:
    """Whether a pane is idle for the rollover's look and stop, once the agent's own Stop hook
    said its turn ended at `turn_ended_at`, after `ready` (R8). IDLE stays IDLE.

    The hook decides over a screen that reads BUSY: a busy reading is patterns over a screen
    that keeps changing, and the one predecessor-not-idle screen this project captured read
    busy that way (the boxed plan panel; the other six left no screen). It never decides over
    what keys must never go into: a dialog (DEC-099), a screen nothing recognises, or a typed
    draft -- looked for in the composer itself, since `classify` reads BUSY before it looks at
    a draft. A turn marker started after the hook's end is a newer prompt, whose turn is
    running. And only a hook that names its session exactly counts: one filed by folder and
    time (`HookIdentity.PAYLOAD_THREAD`, Codex) files a subagent's or a hand-started agent's
    `completed` under the session too (DEC-126).
    """
    if state is PaneState.IDLE:
        return True
    if turn_ended_at is None or state is not PaneState.BUSY:
        return False
    licence = descriptor.activity
    if licence is None or licence.identity is HookIdentity.PAYLOAD_THREAD:
        return False
    if composer_draft(capture, descriptor):
        return False
    return turn_started_at is None or turn_started_at <= turn_ended_at


def marker_is_young(turn_started_at: datetime, now: datetime | None = None) -> bool:
    """Whether a turn marker is still inside `TURN_GRACE_SECONDS`, when the hook outranks the
    screen.

    Bounded on both sides: a marker time further in the future than the grace (the clock stepped
    back after it was written) is not young, so the screen decides. Trusting the sign would hold
    the session busy for as long as the step, whatever the screen showed.
    """
    moment = datetime.now(UTC) if now is None else now
    age = (moment - turn_started_at).total_seconds()
    return -TURN_GRACE_SECONDS < age < TURN_GRACE_SECONDS


def turn_running(
    capture: str,
    descriptor: ProviderDescriptor,
    title: str,
    turn_started_at: datetime | None,
    now: datetime | None = None,
) -> bool:
    """A marked turn still running: its marker is young, or the screen does not show it ended."""
    if turn_started_at is None:
        return False
    return marker_is_young(turn_started_at, now) or not turn_ended(capture, descriptor, title)


_RIGHT_ALIGNED = 20
"""A line indented this far is a right-aligned hint the agent draws beside its layout (Claude's
`● high · /effort`, its tmux scrolling tip), not a line of the transcript."""


def transcript_above_box(capture: str, descriptor: ProviderDescriptor) -> str | None:
    """The screen above the agent's input box, unstyled -- the part a running turn draws into --
    or None when no box is found. The status lines below the box are left out: a clock there
    moves without any turn running."""
    declared = descriptor.composer
    if declared is None:
        return None
    screen = _screen(capture, declared)
    box = None
    for box in re.finditer(declared.composer, screen, re.MULTILINE):
        pass
    return None if box is None else screen[: box.start()]


def turn_ended(capture: str, descriptor: ProviderDescriptor, title: str = "") -> bool:
    """Whether the screen shows the running turn over, for a session whose hook marked it started.

    With declared `turn_ended` patterns, the last transcript line above the input box must match
    one; otherwise the turn has ended when the composer is found and nothing says busy -- neither
    a busy line on screen nor the agent's title. A screen with no composer has not ended.
    """
    declared = descriptor.composer
    if declared is None:
        return False
    screen = _screen(capture, declared)
    box = None
    for box in re.finditer(declared.composer, screen, re.MULTILINE):
        pass
    if box is None:
        return False
    if not declared.turn_ended:
        return not (
            _found(declared.busy, screen)
            or any(re.search(pattern, title) for pattern in declared.busy_title)
        )
    transcript = screen[: box.start()]
    for panel in declared.status_panels:
        transcript = re.sub(panel, "", transcript, flags=re.MULTILINE)
    above = [
        line
        for line in transcript.splitlines()
        if line.strip()
        and len(line) - len(line.lstrip()) < _RIGHT_ALIGNED
        and not any(re.search(band, line) for band in declared.status_bands)
    ]
    return bool(above) and any(re.search(pattern, above[-1]) for pattern in declared.turn_ended)


REFUSAL_FOR: dict[PaneState, PromptReason] = {
    PaneState.BUSY: PromptReason.BUSY,
    PaneState.COMPOSING: PromptReason.COMPOSING,
    PaneState.DIALOG: PromptReason.DIALOG,
    PaneState.UNKNOWN: PromptReason.UNRECOGNISED,
}
"""The reason a pane that is not IDLE gives for refusing a message."""


def shows(patterns: tuple[str, ...], capture: str, descriptor: ProviderDescriptor) -> bool:
    """Whether any of an agent's own screen patterns is on the capture, read as `classify` does."""
    declared = descriptor.composer
    return declared is not None and _found(patterns, _screen(capture, declared))


def busy_on_screen(capture: str, descriptor: ProviderDescriptor) -> bool:
    """Whether the capture shows the line the agent draws only while a turn runs
    (`ComposerScreen.running_turn`)."""
    declared = descriptor.composer
    return declared is not None and _found(declared.running_turn, _screen(capture, declared))


def prompt_refusal(state: PaneState, capture: str, descriptor: ProviderDescriptor) -> PromptReason:
    """Why a pane judged `state` on `capture` refuses a message. A BUSY whose screen shows the
    agent's running-turn line is `BUSY_ON_SCREEN`; any other BUSY -- the title, a turn marker,
    a boot's status, a transcript line, or an agent that declares no such line -- stays `BUSY`,
    because a booting Codex spins its title and draws its MCP start too (BL-137)."""
    if state is PaneState.BUSY and busy_on_screen(capture, descriptor):
        return PromptReason.BUSY_ON_SCREEN
    return REFUSAL_FOR[state]


def _same_text(draft: str, text: str) -> bool:
    """Whether a composer's draft is the pasted text, allowing for how the pane wrapped it."""
    return _letters(draft) == _letters(text)


def _letters(text: str) -> str:
    """The text as a pane and a message are compared.

    All whitespace removed, not collapsed: a long token (a URL, a path) wraps in the pane with no
    space at the break, and a collapsed comparison would never match it. The marks that only join
    or style the sign before them go too: tmux gives an emoji back without them.
    """
    return "".join(
        char
        for char in text
        if not char.isspace()
        and unicodedata.category(char) != "Cf"
        and not "\N{VARIATION SELECTOR-1}" <= char <= "\N{VARIATION SELECTOR-16}"
    )


def _ends_under_a_scroll_bar(screen: str, declared: ComposerScreen, draft: str, text: str) -> bool:
    """Whether the composer has scrolled and what it shows is the end of the pasted text.

    The start is out of sight. `DraftReader` reads it where the agent declares how
    (`draft_paging`). Elsewhere what vouches for it is what does behind a folded paste's
    placeholder: the text was pasted whole onto a composer just seen empty."""
    if declared.scrolled is None or not draft:
        return False
    return _scrolls(screen, declared) and _letters(text).endswith(_letters(draft))


class _View(NamedTuple):
    """The rows of a draft that are drawn, and how many are out of sight on either side."""

    above: int
    rows: list[str]
    below: int


def _view(
    capture: str, descriptor: ProviderDescriptor, *, at_start: bool = False, at_end: bool = False
) -> _View | None:
    """What the box shows, or None where no draft is drawn.

    `at_start` and `at_end` say that nothing is out of sight on that side, so that a row there
    which reads like the pane's mark is a row of the text."""
    declared = descriptor.composer
    if declared is None or declared.draft_paging is None or declared.scrolled is None:
        return None
    if classify(capture, descriptor) is not PaneState.COMPOSING:
        return None
    rows = _rows_as_drawn(capture, declared) or [""]
    first = None if at_start else re.search(declared.scrolled, rows[0])
    last = None if at_end else re.fullmatch(declared.draft_paging.below, rows[-1].strip())
    return _View(
        int(first["rows"]) if first else 0,
        rows[1 if first else 0 : -1 if last else None],
        int(last["rows"]) if last else 0,
    )


class NextKeys(NamedTuple):
    """What to press now, and whether to look at the pane again after it."""

    keys: tuple[str, ...]
    look: bool = False


class DraftReader:
    """Reads the whole of a pasted draft before `Enter`, view by view where its box is too small.

    Asked with each capture in turn, the first one that `enter_refusal` accepted. It reads every row
    from the first to the last, by the counts the pane draws of those out of sight, and gives
    `Enter` only when together they are `text`.

    The owner may type meanwhile, and that lands where the cursor stands. So the row the cursor
    stands on is always read once more after the cursor has left it. Two things go unseen: what is
    typed between the last look and `Enter`, as for every agent, and what is typed on a page
    already read by an owner who moves there and back before the next look. A look that finds
    another page than the one asked for, or the one before it still drawn, ends the reading.
    """

    _LOOKS = 3
    """How often one view is waited for: until it is drawn, the one before it still stands."""

    def __init__(self, descriptor: ProviderDescriptor, text: str) -> None:
        self._descriptor = descriptor
        self._text = _letters(text)
        self._rows: dict[int, str] = {}
        self._drawn = ""
        self._total = 0
        self._wanted: int | None = None
        self._cursor = 0
        self._at_end = False
        self._looks = 0

    def next(self, capture: str) -> NextKeys:
        paging = self._descriptor.composer and self._descriptor.composer.draft_paging
        if self._wanted is None:
            # The cursor is at the end after a paste.
            view = _view(capture, self._descriptor, at_end=True)
            if not paging or view is None or not view.above:
                return NextKeys(("Enter",))
            self._total = view.above + len(view.rows)
            self._drawn = _drawn_rows(capture, self._descriptor)
            self._wanted = 0
            return NextKeys((paging.to_start,), look=True)
        view = _view(capture, self._descriptor, at_end=self._at_end)
        stop, enter = NextKeys((paging.to_end,)), NextKeys((paging.to_end, "Enter"))
        if view is None:
            return stop
        self._looks += 1
        drawn = _drawn_rows(capture, self._descriptor)
        if view.above != self._wanted:
            if drawn == self._drawn and self._looks < self._LOOKS:
                return NextKeys((), look=True)
            if self._wanted:
                return stop
            # The first row of the text reads like the mark, or nothing is out of sight at all.
            if _letters(drawn) == self._text:
                return enter
            view = _view(capture, self._descriptor, at_start=True, at_end=self._at_end)
        if view is None or view.above + len(view.rows) + view.below != self._total:
            return stop
        for number, row in enumerate(view.rows, view.above):
            if self._rows.setdefault(number, row) != row:
                return stop
        self._drawn, self._looks = drawn, 0
        bottom = view.above + len(view.rows) - 1
        if self._cursor == bottom == self._total - 1:
            read = _letters("".join(self._rows[row] for row in range(self._total)))
            return enter if read == self._text else stop
        # The view moves only when the cursor leaves it. After Ctrl+Home the cursor stands on the
        # first row, and from then on it stands on the last one drawn, which the next view repeats.
        if self._cursor == bottom:
            bottom = min(bottom + max(len(view.rows) - 1, 1), self._total - 1)
        down, self._cursor = bottom - self._cursor, bottom
        self._wanted = bottom - len(view.rows) + 1
        self._at_end = bottom == self._total - 1
        return NextKeys((paging.down,) * down, look=True)


def _drawn_rows(capture: str, descriptor: ProviderDescriptor) -> str:
    """Every row of the composer as it is drawn, any mark of rows out of sight with them."""
    declared = descriptor.composer
    return "" if declared is None else "\n".join(_rows_as_drawn(capture, declared))


def _rows_as_drawn(capture: str, declared: ComposerScreen) -> list[str]:
    """The composer's rows with its blank ones, which `_screen` leaves out.

    The patterns are matched against `_screen`, so each of its lines is found again in the capture:
    the composer goes from the line its match starts on to the one before the next line kept."""
    match = re.search(declared.composer, screen := _screen(capture, declared), re.MULTILINE)
    if match is None:
        return []
    shown = [unstyled(row).rstrip() for row in _beside_panel(capture, declared).splitlines()]
    kept = [
        number
        for number, row in enumerate(shown)
        if row and not any(re.search(pattern, row) for pattern in declared.decorations)
    ]
    first = screen.count("\n", 0, match.start("draft"))
    after = screen.count("\n", 0, match.end("draft")) + 1
    end = kept[after] if after < len(kept) else kept[after - 1] + 1
    rows = [
        shown[number] for number in range(kept[first], end) if number in kept or not shown[number]
    ]
    return [match.group("draft").splitlines()[0] if match.group("draft") else "", *rows[1:]]


def enter_refusal(capture: str, descriptor: ProviderDescriptor, text: str) -> PromptReason | None:
    """Why `Enter` may not be pressed on this capture of a pasted `text`, or None if it may.

    Pressed only when the composer shows exactly the draft (or the placeholder a long paste
    folds into, or the draft's end under a scroll bar) and no dialog: every measured approval
    dialog opens on its yes option, so an `Enter` on a dialog that arrived after the idle check
    would approve it (DEC-099). A message beginning with `/` needs one thing more -- a command
    menu whose first entry is the command typed, because `Enter` runs the menu's
    entry rather than the text -- or no menu at all, for an agent whose pasted command opens none.
    """
    declared = descriptor.composer
    if declared is None:
        return PromptReason.NO_COMPOSER
    state = classify(capture, descriptor)
    if state is PaneState.DIALOG:
        return PromptReason.DIALOG
    if state is not PaneState.COMPOSING:
        return PromptReason.DRAFT_NOT_SEEN
    screen = _screen(capture, declared)
    draft = _held(capture, declared) or ""
    folded = any(re.fullmatch(pattern, draft) for pattern in declared.folded)
    if not (
        folded or _same_text(draft, text) or _ends_under_a_scroll_bar(screen, declared, draft, text)
    ):
        return PromptReason.DRAFT_NOT_SEEN
    if text.startswith("/"):
        if not takes_commands(declared):
            return PromptReason.MENU
        if declared.pasted_command_opens_no_menu:
            return None if _no_menu(capture, declared) else PromptReason.MENU
        # Fails closed: a menu the pattern cannot read is not a menu that agreed with the text.
        menu = re.search(declared.command_menu, screen, re.MULTILINE)
        if menu is not None:
            if menu.group("first") != text.split()[0]:
                return PromptReason.MENU
        elif not _no_menu_for_arguments(capture, declared, text):
            return PromptReason.MENU
    return None


def _no_menu_for_arguments(capture: str, declared: ComposerScreen, text: str) -> bool:
    """Whether `Enter` may submit a `/` command no menu was read for: only one with arguments,
    and only onto a screen the agent's `menu_absent` pattern positively shows menu-free.

    An agent that hides its menu once arguments follow the command (Claude) submits the draft
    as typed then, which is what the menu rule protects. A bare command is not covered -- its
    menu is drawn, so one not read did not agree -- and neither is a screen with a menu-like row
    (`  /`) directly above the composer, which may be a menu this cannot read."""
    return len(text.split()) >= 2 and _no_menu(capture, declared)


def _no_menu(capture: str, declared: ComposerScreen) -> bool:
    """Whether the agent's `menu_absent` pattern shows the screen menu-free."""
    if declared.menu_absent is None:
        return False
    return re.search(declared.menu_absent, unstyled(_beside_panel(capture, declared))) is not None
