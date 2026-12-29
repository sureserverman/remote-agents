"""Grok's permission modes read from the pane and changed by guarded Shift+Tab steps.

Measured on Grok Build 2.0.25 (`docs/acceptance-grok-mode-steps.md`, screens in
`tests/fixtures/grok_migration/modes/`):

- Ask (`--permission-mode default`) starts in Agent (no border suffix); Approve for me
  (`--permission-mode auto`) starts in auto-review; Full access
  (`--permission-mode bypassPermissions`) starts in always-approve.
- Shift+Tab cycles Agent -> plan -> ask -> auto-review -> always-approve -> Agent. The border
  suffix is `· plan`, `· ask`, `· auto-review`, `· always-approve`, or nothing for Agent.
- Shift+Tab changes the mode over a running turn and over a draft, and writes the new mode to
  `$GROK_HOME/config.toml` for the persisted modes. Full access stays launch-only (DEC-133);
  the live choices are Ask and Approve for me.

The stepper reads the mode before the first press and after each press, presses one key through
`AskPane.press_when` only on an idle pane whose mode line it just read, passes modes that edit
without asking (always-approve and Full access) and never ends on one. An unknown mode label is
stepped on from, to the stricter of the two modes of the change, and reported as a failure.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Protocol

from remote_agents.adapters.agents.cursor.grok_screens import GROK_COMPOSER
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.live_permissions import LivePermissionOutcome, LivePermissionsContext
from remote_agents.ports.mode_changes import ModeChange, ModeChanges

LIVE_CHOICES = (PermissionPreset.ASK, PermissionPreset.APPROVE_FOR_ME)
#: What both surfaces show beside each live choice: Grok's mode survives the session.
NOTE = "Grok keeps this as its default"
#: How long to let the mode line redraw after one Shift+Tab before reading it again.
STEP_SETTLE_SECONDS = 0.4
#: One full cycle is five states; one more press detects a cycle that does not hold.
MAX_PRESSES = 6
#: Bound on stepping back after an unknown label.
MAX_RESTORE_PRESSES = 6


class GrokMode(StrEnum):
    """Every mode border Grok Build 2.0.25 was measured to draw."""

    AGENT = "agent"
    PLAN = "plan"
    ASK = "ask"
    AUTO_REVIEW = "auto-review"
    ALWAYS_APPROVE = "always-approve"


_MODE_BY_LABEL = {
    "plan": GrokMode.PLAN,
    # The 2.0.13 fixture recorded `· plan approval` on the plan card's border.
    "plan approval": GrokMode.PLAN,
    "ask": GrokMode.ASK,
    "auto-review": GrokMode.AUTO_REVIEW,
    "always-approve": GrokMode.ALWAYS_APPROVE,
}
_TARGET = {
    PermissionPreset.ASK: GrokMode.AGENT,
    PermissionPreset.APPROVE_FOR_ME: GrokMode.AUTO_REVIEW,
}
_PRESET = {
    GrokMode.AGENT: PermissionPreset.ASK,
    GrokMode.AUTO_REVIEW: PermissionPreset.APPROVE_FOR_ME,
    GrokMode.ALWAYS_APPROVE: PermissionPreset.FULL_ACCESS,
}
"""The choice each mode is; the other modes are no choice of this service."""
_CYCLE_NEXT = {
    GrokMode.AGENT: GrokMode.PLAN,
    GrokMode.PLAN: GrokMode.ASK,
    GrokMode.ASK: GrokMode.AUTO_REVIEW,
    GrokMode.AUTO_REVIEW: GrokMode.ALWAYS_APPROVE,
    GrokMode.ALWAYS_APPROVE: GrokMode.AGENT,
}

_ESCAPE = re.compile(r"\x1b(?:\[[0-9;:?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_SGR = re.compile(r"\x1b\[([0-9;:]*)m")
_BORDER = re.compile(r"^\s*╰─+ (?P<content>.+?) ─+╯\s*$")


class ModePane(Protocol):
    """What the stepper needs of a session's pane."""

    async def shows_dialog(self, session_id: SessionId) -> bool | None: ...

    async def screen(self, session_id: SessionId) -> str | None: ...

    async def press_when(
        self, session_id: SessionId, key: str, allowed: Callable[[str], bool]
    ) -> bool: ...


def _plain(screen: str) -> str:
    return _ESCAPE.sub("", screen)


def _normalised(screen: str) -> str:
    return "\n".join(line.rstrip() for line in _plain(screen).splitlines() if line.strip())


def _style_free(screen: str, *, on: str, off: str) -> str:
    """The screen without text drawn in one SGR style (Grok's suggested message is italic)."""
    kept: list[str] = []
    styled = False
    at = 0

    def piece(text: str) -> str:
        plain = _ESCAPE.sub("", text)
        return "\n" * plain.count("\n") if styled else plain

    for found in _SGR.finditer(screen):
        kept.append(piece(screen[at : found.start()]))
        values = found.group(1).replace(":", ";").split(";") if found.group(1) else ["0"]
        index = 0
        while index < len(values):
            value = values[index]
            if value in ("", "0", off):
                styled = False
            elif value == on:
                styled = True
            elif value in ("38", "48", "58") and index + 1 < len(values):
                # An extended colour's parameters are not styles (`38;2;r;g;b`, `38;5;n`).
                index += 5 if values[index + 1] == "2" else 3
                continue
            index += 1
        at = found.end()
    kept.append(piece(screen[at:]))
    return "".join(kept)


def _mode_line(screen: str) -> tuple[str | None, str]:
    """The raw label of the last composer border (`""` for Agent), or `(None, last line)`."""
    lines = [line.rstrip() for line in _plain(screen).splitlines() if line.strip()]
    for line in reversed(lines):
        found = _BORDER.match(line)
        if found is None:
            continue
        content = found["content"].strip()
        if " · " in content:
            return content.rsplit(" · ", 1)[1].strip(), line
        return "", line
    return None, (lines[-1] if lines else "")


def _mode_from_label(label: str | None) -> GrokMode | None:
    if label is None:
        return None
    if label == "":
        return GrokMode.AGENT
    return _MODE_BY_LABEL.get(label)


def read_mode(screen: str) -> GrokMode | None:
    """The mode this screen's composer border names, or None when it has none we know."""
    label, _line = _mode_line(screen)
    return _mode_from_label(label)


def _found(patterns: tuple[str, ...], text: str) -> bool:
    return any(re.search(pattern, text, re.MULTILINE) for pattern in patterns)


def _draft(screen_text: str) -> str | None:
    """What Grok's composer holds, or None when the screen is not on its composer."""
    found = re.search(GROK_COMPOSER.composer, screen_text, re.MULTILINE)
    if found is None:
        return None
    rows = []
    for row in found["draft"].splitlines():
        cleaned = re.sub(GROK_COMPOSER.draft_line, "", row).strip()
        if cleaned:
            rows.append(cleaned)
    return "\n".join(rows)


def _screen_refusal(screen: str) -> str | None:
    """Why this screen may not take a mode-step key, or None for an idle empty composer."""
    plain = _normalised(screen)
    if not plain:
        return "the pane is not on Grok's composer"
    if _found(GROK_COMPOSER.dialogs, plain):
        return "a dialog is showing"
    if _found(GROK_COMPOSER.busy, plain):
        return "a turn is running"
    draft = _draft(plain)
    if draft is None:
        return "the pane is not on Grok's composer"
    if draft:
        # Grok's suggested next message is drawn italic; it is the agent's, not a draft.
        without_italic = _style_free(screen, on="3", off="23")
        if _draft(_normalised(without_italic)) == "":
            draft = ""
    if draft:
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
) -> tuple[GrokMode | None, str | None, bool]:
    """The idle mode, or why not and whether a later pass can clear the refusal.

    A known mode is returned beside a refusal too, so a hold can say which mode the pane
    stayed in."""
    if await pane.shows_dialog(session_id) is True:
        return None, "a dialog is showing", True
    screen = await pane.screen(session_id)
    if screen is None:
        return None, "its pane could not be read", True
    refusal = _screen_refusal(screen)
    if refusal == "a dialog is showing":
        return None, refusal, True
    label, _line = _mode_line(screen)
    if label is None:
        return None, "its mode line could not be read", True
    mode = _mode_from_label(label)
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
    """One key may land only on the same idle mode screen with an empty composer."""

    def accepted(capture: str) -> bool:
        label, _line = _mode_line(capture)
        return label == expected and _screen_refusal(capture) is None

    return accepted


async def _restore(
    pane: ModePane,
    session_id: SessionId,
    back: GrokMode,
    sleep: Callable[[float], Awaitable[None]],
) -> bool | None:
    """Step Shift+Tab until the mode border of `back` is drawn. False when the pane stopped it, and
    None when the keys went round without it."""
    for _ in range(MAX_RESTORE_PRESSES):
        screen = await pane.screen(session_id)
        if screen is None:
            return False
        label, _line = _mode_line(screen)
        if label is None:
            return False
        if _mode_from_label(label) is back:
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
        if _mode_from_label(label) is back:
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
    """Change `session_id`'s Grok mode to `preset` by guarded Shift+Tab steps.

    The session is held in `changes` from before the first key, and whoever records the final
    mode lets it go. Only a change that pressed nothing lets go of its own hold here."""
    held_before = changes.held(session_id)
    preset = PermissionPreset(preset)
    target = _TARGET.get(preset)
    if target is None:
        return LivePermissionOutcome.refused(
            "that choice is not a live Grok choice", retryable=False
        )
    if held_before:
        # The last key of the change that stopped may not be drawn yet.
        await sleep(STEP_SETTLE_SECONDS)
    mode, problem, retryable = await _read_idle(pane, session_id)
    last_known: GrokMode | None = mode
    # Grok writes the mode it lands on to `$GROK_HOME/config.toml`. Agent and auto-review
    # overwrite the saved value; plan and ask do not. A refusal must never stand as a
    # non-retryable failure while always-approve (Full access, launch-only) may be what the
    # config now holds.
    saved_always_approve = mode is GrokMode.ALWAYS_APPROVE

    def refused(
        reason: str,
        here: GrokMode | None,
        *,
        retryable_flag: bool = True,
        spent: bool = False,
    ) -> LivePermissionOutcome:
        """`spent` is a cycle that went round without the mode: more keys change nothing."""
        if here is GrokMode.ALWAYS_APPROVE:
            return LivePermissionOutcome.refused(
                f"{reason}; the pane is in always-approve and Grok saved always-approve as "
                "its default",
                retryable=not spent,
            )
        if changes.held(session_id):
            if here is not None:
                reason = f"{reason}; the pane is in {here.value}"
            elif last_known is not None:
                reason = f"{reason}; the pane was last in {last_known.value}"
        if saved_always_approve:
            return LivePermissionOutcome.refused(
                f"{reason}; always-approve may be saved as Grok's default until the next "
                "landing mode overwrites it",
                retryable=not spent,
            )
        return LivePermissionOutcome.refused(reason, retryable=retryable_flag and not spent)

    if problem is not None:
        if held_before and not retryable and await _restore(pane, session_id, target, sleep):
            # An unknown mode is where the change stopped: it is stepped on from, as below.
            return LivePermissionOutcome.done()
        if not held_before:
            return LivePermissionOutcome.refused(problem, retryable=retryable)
        return refused(problem, mode, retryable_flag=retryable)
    assert mode is not None
    if mode is target:
        return LivePermissionOutcome.done()
    start = mode
    pressed = 0
    last_from: GrokMode | None = None

    while True:
        screen = await pane.screen(session_id)
        if screen is None:
            return refused("its pane could not be read", None)
        label, _line = _mode_line(screen)
        if label is None:
            return refused("its mode line could not be read", None)
        here = _mode_from_label(label)
        if here is not None:
            last_known = here
        if here is GrokMode.ALWAYS_APPROVE:
            saved_always_approve = True
        elif here in (GrokMode.AGENT, GrokMode.AUTO_REVIEW) and not (pressed and here is last_from):
            saved_always_approve = False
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
                if restored:
                    saved_always_approve = False
                else:
                    reason += "; it could not be stepped back"
                    saved_always_approve = True
                return refused(
                    reason,
                    back if restored else None,
                    retryable_flag=False,
                    spent=restored is None,
                )
            return LivePermissionOutcome.refused(
                f"the mode line showed a mode this service does not know: {label}",
                retryable=False,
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
        if here is GrokMode.AUTO_REVIEW:
            saved_always_approve = True
        last_from = here
        pressed += 1
        await sleep(STEP_SETTLE_SECONDS)


class GrokLivePermissions:
    """Grok's live choices and their guarded Shift+Tab applier."""

    choices = LIVE_CHOICES
    note = NOTE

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
            # Launch-only (DEC-133): the pass confirms a session launched on Full access is already
            # in always-approve; it never steps any session into it.
            mode, problem, retryable = await _read_idle(pane, session_id)
            if problem is not None:
                return LivePermissionOutcome.refused(problem, retryable=retryable)
            if mode is GrokMode.ALWAYS_APPROVE:
                return LivePermissionOutcome.done()
            return LivePermissionOutcome.refused(
                f"launched with Full access but the pane shows {mode.value}, not always-approve",
                retryable=False,
            )
        if preset not in self.choices:
            return LivePermissionOutcome.refused(
                "that choice is not a live Grok choice", retryable=False
            )
        return await step_to_mode(
            pane,
            session_id,
            preset,
            changes=self._context.mode_changes,
            sleep=self._sleep,
        )
