"""Claude's permission modes read from the pane and changed by guarded Shift+Tab steps.

Measured on Claude Code 2.1.358 (`docs/acceptance-claude-mode-steps.md`, screens in
`tests/fixtures/claude_modes/`):

- Ask (`--permission-mode default`) draws `manual mode on`; Approve for me
  (`--permission-mode auto`) draws `auto mode on`; Full access
  (`--permission-mode bypassPermissions`) draws `bypass permissions on`, after its startup
  warning dialog.
- Shift+Tab cycles manual -> accept edits -> plan -> auto -> manual. Bypass permissions is in
  the cycle only on a session started with Full access, between plan and auto; it is not in an
  Ask or Approve for me session's cycle. The live choices are Ask and Approve for me (OD-2);
  Full access stays launch-only.
- Shift+Tab changes the mode over a running turn and over a draft, and does nothing over a
  permission dialog (which draws no mode line).

The stepper reads the mode before the first press and after each press, presses one key through
`AskPane.press_when` only on an idle pane whose mode line it just read, passes modes that edit
without asking, and never ends on one. An unknown mode label is stepped on from,
to the stricter of the two modes of the change, and reported as a failure.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionOutcome, LivePermissionsContext
from remote_agents.ports.mode_changes import ModeChange, ModeChanges

LIVE_CHOICES = (PermissionPreset.ASK, PermissionPreset.APPROVE_FOR_ME)
#: How long to let the mode line redraw after one Shift+Tab before reading it again.
STEP_SETTLE_SECONDS = 0.4
#: One full cycle is at most five modes; one more press detects a cycle that does not hold.
MAX_PRESSES = 6
#: Bound on stepping back after an unknown label.
MAX_RESTORE_PRESSES = 6


class ClaudeMode(StrEnum):
    """Every mode line Claude 2.1.358 was measured to draw."""

    MANUAL = "manual mode on"
    ACCEPT_EDITS = "accept edits on"
    PLAN = "plan mode on"
    AUTO = "auto mode on"
    BYPASS = "bypass permissions on"


_MODE_BY_LABEL = {mode.value: mode for mode in ClaudeMode}
_TARGET = {
    PermissionPreset.ASK: ClaudeMode.MANUAL,
    PermissionPreset.APPROVE_FOR_ME: ClaudeMode.AUTO,
}
_PRESET = {
    ClaudeMode.MANUAL: PermissionPreset.ASK,
    ClaudeMode.AUTO: PermissionPreset.APPROVE_FOR_ME,
    ClaudeMode.BYPASS: PermissionPreset.FULL_ACCESS,
}
"""The choice each mode is; the other modes are no choice of this service."""

_ESCAPE = re.compile(r"\x1b(?:\[[0-9;:?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
#: The mode line is the last drawn line: `⏸ manual mode on · ...` or
#: `⏵⏵ accept edits on (shift+tab to cycle) · ...`. The label of an unknown mode still has this
#: shape, so it can be told from a screen with no mode line at all.
_MODE_LINE = re.compile(r"^\s*(?:⏸|⏵⏵)\s+(?P<label>[A-Za-z][A-Za-z ]*? on)(?:\s|$)")
_RULE = re.compile(r"^\s*─{10,}")
_BUSY = re.compile(r"^[✻✽✶✳✢·*] \S.*…")


class ModePane(Protocol):
    """What the stepper needs of a session's pane."""

    async def shows_dialog(self, session_id: SessionId) -> bool | None: ...

    async def screen(self, session_id: SessionId) -> str | None: ...

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool: ...


def _plain(screen: str) -> str:
    return _ESCAPE.sub("", screen)


_SGR = re.compile(r"\x1b\[([0-9;:]*)m")


def _dim_free(screen: str) -> str:
    """The screen without its dim-styled text: Claude's suggested next message is dim."""
    kept: list[str] = []
    dim = False
    at = 0

    def piece(text: str) -> str:
        plain = _ESCAPE.sub("", text)
        return "\n" * plain.count("\n") if dim else plain

    for found in _SGR.finditer(screen):
        kept.append(piece(screen[at : found.start()]))
        values = found.group(1).replace(":", ";").split(";") if found.group(1) else ["0"]
        index = 0
        while index < len(values):
            value = values[index]
            if value in ("", "0", "22"):
                dim = False
            elif value == "2":
                dim = True
            elif value in ("38", "48", "58") and index + 1 < len(values):
                # An extended colour's parameters are not styles (`38;2;r;g;b`, `38;5;n`).
                index += 5 if values[index + 1] == "2" else 3
                continue
            index += 1
        at = found.end()
    kept.append(piece(screen[at:]))
    return "".join(kept)


def _mode_line(screen: str) -> tuple[str | None, str]:
    """The label of the last drawn mode line and that line, or `(None, last line)`."""
    lines = [line.rstrip() for line in _plain(screen).splitlines() if line.strip()]
    if not lines:
        return None, ""
    last = lines[-1]
    found = _MODE_LINE.match(last)
    return (found["label"], last) if found is not None else (None, last)


def read_mode(screen: str) -> ClaudeMode | None:
    """The mode this screen's bottom mode line names, or None when it has none we know."""
    label, _ = _mode_line(screen)
    return None if label is None else _MODE_BY_LABEL.get(label)


def _screen_refusal(screen: str) -> str | None:
    """Why this screen may not take a mode-step key, or None for an idle empty composer."""
    label, mode_line = _mode_line(screen)
    if label is None:
        return "its mode line could not be read"
    if "esc to interrupt" in mode_line:
        return "a turn is running"
    lines = [line.rstrip() for line in _dim_free(screen).splitlines()]
    rules = [at for at, line in enumerate(lines) if _RULE.match(line)]
    if len(rules) < 2:
        return "the pane is not on Claude's composer"
    top, bottom = rules[-2], rules[-1]
    for line in lines[max(0, top - 8) : top]:
        if _BUSY.match(line):
            return "a turn is running"
    between = [line for line in lines[top + 1 : bottom] if line.strip()]
    if not between:
        return "the pane is not on Claude's composer"
    composer = between[0].strip()
    if not composer.startswith("❯"):
        return (
            "the composer holds a draft"
            if composer.startswith("!")
            else "the pane is not on Claude's composer"
        )
    draft = composer[1:].strip()
    rest = "\n".join(line.strip() for line in between[1:] if line.strip()).strip()
    if draft or rest:
        return "the composer holds a draft"
    return None


async def _pane_idle(pane: ModePane, session_id: SessionId) -> bool | None:
    """The runtime's own idle judgement when the pane offers one, else None for the screen parse."""
    reading = getattr(pane, "pane_idle", None)
    if not callable(reading):
        return None
    try:
        return bool(await reading(session_id))
    except Exception:
        return False


async def _read_idle(
    pane: ModePane, session_id: SessionId
) -> tuple[ClaudeMode | None, str | None, bool]:
    """The idle mode, or why not and whether a later pass can clear the refusal.

    A known mode is returned beside a refusal too, so a hold can say which mode the pane
    stayed in."""
    if await pane.shows_dialog(session_id) is True:
        return None, "a dialog is showing", True
    screen = await pane.screen(session_id)
    if screen is None:
        return None, "its pane could not be read", True
    label, _line = _mode_line(screen)
    if label is None:
        return None, "its mode line could not be read", True
    mode = _MODE_BY_LABEL.get(label)
    if mode is None:
        return None, f"the mode line showed a mode this service does not know: {label}", False
    idle = await _pane_idle(pane, session_id)
    if idle is False:
        return mode, _screen_refusal(screen) or "the pane is not idle", True
    if idle is None:
        refusal = _screen_refusal(screen)
        if refusal is not None:
            return mode, refusal, True
    return mode, None, True


def _allowed(expected: str) -> Callable[[str], bool]:
    """One key may land only on the same idle screen with an empty composer."""

    def accepted(capture: str) -> bool:
        label, _line = _mode_line(capture)
        return label == expected and _screen_refusal(capture) is None

    return accepted


async def _restore(
    pane: ModePane,
    session_id: SessionId,
    back: ClaudeMode,
    sleep: Callable[[float], Awaitable[None]],
) -> bool | None:
    """Step Shift+Tab until the mode line of `back` is drawn. False when the pane stopped it, and
    None when the keys went round without it."""
    for _ in range(MAX_RESTORE_PRESSES):
        screen = await pane.screen(session_id)
        if screen is None:
            return False
        label, _line = _mode_line(screen)
        if label is None:
            return False
        if _MODE_BY_LABEL.get(label) is back:
            return True
        expected = label
        if not await pane.press_when(session_id, "BTab", _allowed(expected)):
            return False
        await sleep(STEP_SETTLE_SECONDS)
        screen = await pane.screen(session_id)
        if screen is None:
            return False
        label, _line = _mode_line(screen)
        if label is None:
            return False
        if _MODE_BY_LABEL.get(label) is back:
            return True
    return None


async def step_to_mode(
    pane: ModePane,
    session_id: SessionId,
    preset: PermissionPreset,
    *,
    changes: ModeChanges,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> LivePermissionOutcome:
    """Change `session_id`'s Claude mode to `preset` by guarded Shift+Tab steps.

    The session is held in `changes` from before the first key, and whoever records the final
    mode lets it go. Only a change that pressed nothing lets go of its own hold here."""
    held_before = changes.held(session_id)
    preset = PermissionPreset(preset)
    target = _TARGET.get(preset)
    if target is None:
        return LivePermissionOutcome.refused(
            "that choice is not a live Claude choice", retryable=False
        )
    if held_before:
        # The last key of the change that stopped may not be drawn yet.
        await sleep(STEP_SETTLE_SECONDS)
    mode, problem, retryable = await _read_idle(pane, session_id)
    last_known: ClaudeMode | None = mode

    def refused(
        reason: str,
        here: ClaudeMode | None = None,
        *,
        retryable_flag: bool = True,
        spent: bool = False,
    ) -> LivePermissionOutcome:
        """`spent` is a cycle that went round without the mode: more keys change nothing."""
        state = here if here is not None else last_known
        shown = "the pane is in" if here is not None else "the pane was last in"
        if state is ClaudeMode.ACCEPT_EDITS:
            return LivePermissionOutcome.refused(
                f"{reason}; {shown} accept-edits, which auto-approves file edits without asking",
                retryable=not spent,
            )
        if state is not None and changes.held(session_id):
            reason = f"{reason}; {shown} {state.value.removesuffix(' on')}"
        return LivePermissionOutcome.refused(reason, retryable=retryable_flag and not spent)

    if problem is not None:
        if held_before and not retryable and await _restore(pane, session_id, target, sleep):
            # An unknown mode is where the change stopped: it is stepped on from, as below.
            return LivePermissionOutcome.done()
        return refused(problem, mode, retryable_flag=retryable)
    assert mode is not None
    if mode is target:
        return LivePermissionOutcome.done()
    start = mode
    pressed = 0
    last_from: ClaudeMode | None = None
    while True:
        screen = await pane.screen(session_id)
        if screen is None:
            return refused("its pane could not be read")
        label, line = _mode_line(screen)
        if label is None:
            return refused("its mode line could not be read")
        here = _MODE_BY_LABEL.get(label)
        if here is not None:
            last_known = here
        if "esc to interrupt" in line:
            return refused("a turn is running", here)
        idle = await _pane_idle(pane, session_id)
        if idle is False:
            return refused(_screen_refusal(screen) or "the pane is not idle", here)
        if idle is None:
            refusal = _screen_refusal(screen)
            if refusal is not None:
                return refused(refusal, here)
        if here is None:
            if pressed:
                standing = changes.read(session_id) or ModeChange(None, preset)
                back = _TARGET[standing.back]
                restored = await _restore(pane, session_id, back, sleep)
                if restored and back is target:
                    return LivePermissionOutcome.done()
                reason = f"the mode line showed a mode this service does not know: {label}"
                if not restored:
                    reason += "; it could not be stepped back"
                return refused(
                    reason,
                    back if restored else None,
                    retryable_flag=False,
                    spent=restored is None,
                )
            return refused(
                f"the mode line showed a mode this service does not know: {label}",
                None,
                retryable_flag=False,
            )
        if here is target:
            return LivePermissionOutcome.done()
        if pressed and here is last_from:
            return refused("the mode did not change after Shift+Tab", here)
        if here is start and pressed:
            return refused(f"the mode did not reach {target.value}", here, spent=True)
        if pressed >= MAX_PRESSES:
            return refused("the mode did not settle", here, spent=True)
        if not pressed and not changes.begin(session_id, ModeChange(_PRESET.get(here), preset)):
            return refused("the change could not be recorded, so no key was pressed", here)
        if not await pane.press_when(session_id, "BTab", _allowed(label)):
            if not pressed and not held_before:
                changes.end(session_id)
            return refused("the pane changed before the key could be sent", here)
        last_from = here
        pressed += 1
        await sleep(STEP_SETTLE_SECONDS)


class ClaudeLivePermissions:
    """Claude's live choices and their guarded Shift+Tab applier."""

    choices = LIVE_CHOICES
    note = None

    def __init__(
        self,
        context: LivePermissionsContext,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._context = context
        self._sleep = sleep

    async def shows(self, session_id: SessionId, preset: PermissionPreset) -> bool | None:
        pane = self._context.pane
        screen = None if pane is None else await pane.screen(session_id)
        mode = None if screen is None else read_mode(screen)
        return None if mode is None else _PRESET.get(mode) is preset

    async def apply(self, session_id: SessionId, preset: PermissionPreset) -> LivePermissionOutcome:
        preset = PermissionPreset(preset)
        pane = self._context.pane
        if pane is None:
            return LivePermissionOutcome.refused("its pane is not available", retryable=False)
        if preset is PermissionPreset.FULL_ACCESS:
            # Launch-only (OD-2): the pass confirms a session launched on Full access is already
            # in bypass permissions; it never steps any session into it. Before the warning
            # dialog is accepted there is no mode line yet, so the confirmation is retried.
            mode, problem, retryable = await _read_idle(pane, session_id)
            if problem is not None:
                return LivePermissionOutcome.refused(problem, retryable=retryable)
            if mode is ClaudeMode.BYPASS:
                return LivePermissionOutcome.done()
            return LivePermissionOutcome.refused(
                f"launched with Full access but the pane shows {mode.value}, "
                "not bypass permissions",
                retryable=False,
            )
        if preset not in self.choices:
            return LivePermissionOutcome.refused(
                "that choice is not a live Claude choice", retryable=False
            )
        return await step_to_mode(
            pane,
            session_id,
            preset,
            changes=self._context.mode_changes,
            sleep=self._sleep,
        )
