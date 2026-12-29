"""Claude's mode reader and guarded Shift+Tab stepper, measured on 2.1.358.

The live measurement is `docs/acceptance-claude-mode-steps.md` with screens in
`tests/fixtures/claude_modes/`. These tests drive the reader over those screens and the
stepper over a fake pane that changes its screen only when a key is pressed, so a blind burst
of keys fails as it would against a real pane.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from held_modes import HeldModes

from remote_agents.adapters.agents.claude.mode_steps import (
    ClaudeLivePermissions,
    ClaudeMode,
    read_mode,
    step_to_mode,
)
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.mode_changes import ModeChange

_TESTS = Path(__file__).resolve().parents[4]
_MODES = _TESTS / "fixtures" / "claude_modes"
_PANES = _TESTS / "fixtures" / "panes" / "claude"
SESSION = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e01"))
ASK, APPROVE, FULL, DEFAULT = (
    PermissionPreset.ASK,
    PermissionPreset.APPROVE_FOR_ME,
    PermissionPreset.FULL_ACCESS,
    PermissionPreset.PROVIDER_DEFAULT,
)


def _mode(name: str) -> str:
    return (_MODES / f"{name}.txt").read_text(encoding="utf-8")


def _screen(name: str) -> str:
    return (_PANES / f"{name}.txt").read_text(encoding="utf-8")


def _unknown_mode_screen() -> str:
    text = _mode("manual_mode")
    lines = text.splitlines()
    lines[-1] = "  ⏵⏵ turbo mode on (shift+tab to cycle) · ← for agents"
    return "\n".join(lines) + "\n"


def _with_draft(screen: str) -> str:
    lines = screen.splitlines()
    for at, line in enumerate(lines):
        if "❯" in line:
            lines[at] = "\x1b[38;2;136;136;136m❯ keep this draft\x1b[39m"
            return "\n".join(lines) + "\n"
    raise AssertionError("no composer")


def _with_busy(screen: str) -> str:
    lines = screen.splitlines()
    rules = [at for at, line in enumerate(lines) if line.strip().startswith("─")]
    lines.insert(rules[-2], "✻ Puttering… (2s)")
    return "\n".join(lines) + "\n"


class FakePane:
    """One fake pane: screens advance only when `press_when` accepts and presses one key."""

    def __init__(
        self,
        screens: list[str | None],
        *,
        dialog: bool = False,
        idle: bool = True,
        press_refused: bool = False,
    ) -> None:
        self.screens = list(screens)
        self.dialog = dialog
        self.idle = idle
        self.press_refused = press_refused
        self.presses: list[tuple[str, str]] = []
        self.reads: list[str | None] = []

    async def shows_dialog(self, _session_id: SessionId) -> bool:
        return self.dialog

    async def screen(self, _session_id: SessionId) -> str | None:
        self.reads.append(self.screens[0])
        return self.screens[0]

    async def pane_idle(self, _session_id: SessionId) -> bool:
        return self.idle

    async def press_when(self, _session_id: SessionId, key: str, allowed) -> bool:
        current = self.screens[0]
        if self.press_refused or not allowed(current):
            return False
        label, _line = _raw_label(current)
        self.presses.append((key, label or ""))
        if len(self.screens) > 1:
            self.screens.pop(0)
        return True


def _raw_label(screen: str) -> tuple[str | None, str]:
    from remote_agents.adapters.agents.claude.mode_steps import _mode_line

    return _mode_line(screen)


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("manual_mode", ClaudeMode.MANUAL),
        ("accept_edits", ClaudeMode.ACCEPT_EDITS),
        ("plan_mode", ClaudeMode.PLAN),
        ("auto_mode", ClaudeMode.AUTO),
        ("bypass_permissions", ClaudeMode.BYPASS),
    ],
)
def test_reader_names_every_measured_mode(fixture: str, expected: ClaudeMode) -> None:
    assert read_mode(_mode(fixture)) is expected


def test_reader_names_a_screen_without_a_mode_line_as_nothing() -> None:
    assert read_mode("") is None
    assert read_mode("some transcript mentioning auto mode on\n") is None
    assert read_mode(_screen("dialog_ask_bash_100")) is None


def test_reader_reads_an_older_idle_screen_with_a_status_line() -> None:
    assert read_mode(_screen("idle")) is ClaudeMode.AUTO


async def test_stepper_presses_one_key_reads_and_stops_on_the_target() -> None:
    pane = FakePane(
        [
            _mode("manual_mode"),
            _mode("accept_edits"),
            _mode("plan_mode"),
            _mode("auto_mode"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert outcome.changed and outcome.reason is None
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]
    assert [label for _, label in pane.presses] == [
        "manual mode on",
        "accept edits on",
        "plan mode on",
    ]
    assert len(pane.reads) >= 4, "the screen is read before every press and after each"
    assert read_mode(pane.screens[0]) is ClaudeMode.AUTO


async def test_stepper_stops_as_soon_as_the_screen_already_reached_the_target() -> None:
    pane = FakePane([_mode("manual_mode"), _mode("auto_mode")])
    outcome = await _step(pane, APPROVE)
    assert outcome.changed
    assert [key for key, _ in pane.presses] == ["BTab"], "not the full three-step count blind"


async def test_stepper_passes_bypass_permissions_and_never_ends_on_it() -> None:
    pane = FakePane(
        [
            _mode("manual_mode"),
            _mode("accept_edits"),
            _mode("plan_mode"),
            _mode("bypass_permissions"),
            _mode("auto_mode"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert outcome.changed
    assert [label for _, label in pane.presses] == [
        "manual mode on",
        "accept edits on",
        "plan mode on",
        "bypass permissions on",
    ]
    assert read_mode(pane.screens[0]) is ClaudeMode.AUTO


async def test_stepper_moves_a_full_access_session_to_ask() -> None:
    pane = FakePane([_mode("bypass_permissions"), _mode("auto_mode"), _mode("manual_mode")])
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [label for _, label in pane.presses] == ["bypass permissions on", "auto mode on"]
    assert read_mode(pane.screens[0]) is ClaudeMode.MANUAL


@pytest.mark.parametrize("preset", [FULL, DEFAULT])
async def test_stepper_never_targets_full_access_or_the_providers_default(preset) -> None:
    pane = FakePane([_mode("manual_mode")])
    outcome = await _step(pane, preset)
    assert not outcome.changed and not outcome.retryable
    assert "not a live Claude choice" in outcome.reason
    assert pane.presses == []


@pytest.mark.parametrize(
    ("pane_kwargs", "screen", "reason_part"),
    [
        ({"dialog": True}, _mode("manual_mode"), "dialog"),
        ({"idle": False}, _screen("busy"), "turn"),
        ({"idle": False}, _screen("composed"), "draft"),
    ],
)
async def test_stepper_presses_nothing_on_a_dialog_a_busy_pane_or_a_draft(
    pane_kwargs, screen, reason_part
) -> None:
    pane = FakePane([screen], **pane_kwargs)
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert reason_part in (outcome.reason or "")
    assert pane.presses == []


async def test_stepper_steps_back_to_the_start_mode_on_an_unknown_label() -> None:
    pane = FakePane([_mode("manual_mode"), _unknown_mode_screen(), _mode("manual_mode")])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode on" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab"]
    assert read_mode(pane.screens[0]) is ClaudeMode.MANUAL


async def test_stepper_returns_to_the_start_when_the_cycle_misses_the_target() -> None:
    pane = FakePane(
        [
            _mode("manual_mode"),
            _mode("accept_edits"),
            _mode("plan_mode"),
            _mode("manual_mode"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "did not reach" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]
    assert read_mode(pane.screens[0]) is ClaudeMode.MANUAL


async def test_stepper_stops_when_the_key_is_refused_under_the_lock() -> None:
    pane = FakePane([_mode("manual_mode")], press_refused=True)
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert "changed" in (outcome.reason or "")
    assert pane.presses == []


async def test_stepper_refuses_a_key_when_a_draft_busy_turn_or_dialog_appeared() -> None:
    class GuardedPane(FakePane):
        async def press_when(self, _session_id, key, allowed) -> bool:
            for candidate in (
                _with_draft(_mode("manual_mode")),
                _with_busy(_mode("manual_mode")),
                _screen("dialog_ask_bash_100"),
            ):
                if allowed(candidate):
                    self.presses.append((key, "accepted"))
            return False

    pane = GuardedPane([_mode("manual_mode")])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert pane.presses == []


async def test_a_hold_after_the_first_press_names_accept_edits_and_is_retryable() -> None:
    class BusyAfterFirstPress(FakePane):
        async def pane_idle(self, _session_id) -> bool:
            return not self.presses

    pane = BusyAfterFirstPress([_mode("manual_mode"), _mode("accept_edits")])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    reason = outcome.reason or ""
    assert "accept-edits" in reason and "without asking" in reason
    assert [key for key, _ in pane.presses] == ["BTab"]
    assert read_mode(pane.screens[0]) is ClaudeMode.ACCEPT_EDITS


async def test_stepper_stops_when_the_screen_already_reached_the_target_before_pressing() -> None:
    class ShiftingPane(FakePane):
        async def screen(self, _session_id):
            value = self.screens[0]
            self.reads.append(value)
            if value == _mode("manual_mode") and len(self.screens) > 1:
                self.screens.pop(0)
            return value

    pane = ShiftingPane([_mode("manual_mode"), _mode("auto_mode")])
    outcome = await _step(pane, APPROVE)
    assert outcome.changed
    assert pane.presses == []


async def test_stepper_refuses_an_unknown_starting_label_without_pressing() -> None:
    pane = FakePane([_unknown_mode_screen()])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode on" in (outcome.reason or "")
    assert pane.presses == []


async def test_stepper_accepts_an_idle_pane_with_a_dim_suggestion() -> None:
    pane = FakePane([_screen("idle_suggestion"), _mode("manual_mode")])
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [key for key, _ in pane.presses] == ["BTab"]


async def test_stepper_accepts_a_truecolor_idle_pane_with_a_dim_suggestion() -> None:
    pane = FakePane([_screen("idle_under_plan_band"), _mode("manual_mode")])
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [key for key, _ in pane.presses] == ["BTab"]


async def test_under_lock_guard_refuses_a_truecolor_draft() -> None:
    class GuardedPane(FakePane):
        async def press_when(self, _session_id, key, allowed) -> bool:
            if allowed(_with_draft(_screen("idle_under_plan_band"))):
                self.presses.append((key, "accepted"))
            return False

    pane = GuardedPane([_screen("idle_under_plan_band")])
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    assert pane.presses == []


async def test_stepper_does_not_press_again_when_a_stale_capture_shows_the_mode_pressed_from() -> (
    None
):
    pane = FakePane(
        [
            _mode("manual_mode"),
            _mode("accept_edits"),
            _mode("accept_edits"),
            _mode("plan_mode"),
            _mode("auto_mode"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert "did not change" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab"]


def test_claude_declares_only_ask_and_approve_for_me_live() -> None:
    pane = FakePane(
        [
            _mode("manual_mode"),
            _mode("accept_edits"),
            _mode("plan_mode"),
            _mode("auto_mode"),
        ]
    )
    context = SimpleNamespace(pane=pane, mode_changes=HeldModes())
    live = ClaudeLivePermissions(context, sleep=_no_sleep)
    assert tuple(live.choices) == (ASK, APPROVE)

    outcome = asyncio.run(live.apply(SESSION, APPROVE))
    assert outcome.changed
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]


async def test_claude_live_applier_refuses_full_access_without_pressing() -> None:
    pane = FakePane([_mode("manual_mode")])
    live = ClaudeLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert "not bypass permissions" in outcome.reason
    assert "manual mode on" in outcome.reason
    assert pane.presses == []


@pytest.mark.parametrize(
    "screen",
    [
        None,
        "  WARNING: Claude Code running in Bypass Permissions mode\n"
        "  ❯ No, exit\n    Yes, I accept\n",
    ],
    ids=["pane-gone", "startup-warning"],
)
async def test_full_access_confirmation_is_retryable_until_the_mode_line_is_drawn(screen) -> None:
    pane = FakePane([screen])
    live = ClaudeLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and outcome.retryable
    assert pane.presses == []

    pane.screens = [_mode("bypass_permissions")]
    outcome = await live.apply(SESSION, FULL)
    assert outcome.changed and outcome.reason is None
    assert pane.presses == []


async def test_claude_live_applier_confirms_a_session_launched_on_full_access() -> None:
    pane = FakePane([_mode("bypass_permissions")])
    live = ClaudeLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert outcome.changed and outcome.reason is None
    assert pane.presses == []


async def test_full_access_confirmation_refuses_an_unknown_mode_without_retrying() -> None:
    pane = FakePane([_unknown_mode_screen()])
    live = ClaudeLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode on" in (outcome.reason or "")
    assert pane.presses == []


async def _no_sleep(_seconds: float) -> None:
    return None


async def _step(pane, preset):
    return await step_to_mode(pane, SESSION, preset, changes=HeldModes(), sleep=_no_sleep)


async def test_a_held_change_found_in_an_unknown_mode_is_stepped_on_from() -> None:
    """After a restart nothing but the hold says how the pane came to be there."""
    changes = HeldModes()
    changes.begin(SESSION, ModeChange(ASK, APPROVE))
    pane = FakePane([_unknown_mode_screen(), _mode("auto_mode"), _mode("manual_mode")])
    outcome = await step_to_mode(pane, SESSION, ASK, changes=changes, sleep=_no_sleep)
    assert outcome.changed and read_mode(pane.screens[0]) is ClaudeMode.MANUAL
    assert changes.held(SESSION), "whoever records the mode lets it go"


@pytest.mark.parametrize(
    ("mode", "preset", "shown"),
    [
        ("manual_mode", ASK, True),
        ("auto_mode", ASK, False),
        ("accept_edits", ASK, False),
        ("bypass_permissions", FULL, True),
    ],
)
async def test_shows_reads_the_pane_and_presses_nothing(mode, preset, shown) -> None:
    pane = FakePane([_mode(mode)])
    live = ClaudeLivePermissions(SimpleNamespace(pane=pane, mode_changes=HeldModes()))
    assert await live.shows(SESSION, preset) is shown
    assert pane.presses == []


async def test_shows_says_nothing_of_a_screen_it_cannot_read() -> None:
    live = ClaudeLivePermissions(
        SimpleNamespace(pane=FakePane([_unknown_mode_screen()]), mode_changes=HeldModes())
    )
    assert await live.shows(SESSION, ASK) is None
