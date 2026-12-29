"""Grok's mode reader and guarded Shift+Tab stepper, measured on 2.0.25.

The live measurement is `docs/acceptance-grok-mode-steps.md` with screens in
`tests/fixtures/grok_migration/modes/`. These tests drive the reader over those screens and the
stepper over a fake pane that changes its screen only when a key is pressed, so a blind burst
of keys fails as it would against a real pane.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from held_modes import HeldModes

from remote_agents.adapters.agents.cursor.mode_steps import (
    GrokLivePermissions,
    GrokMode,
    _mode_line,
    read_mode,
    step_to_mode,
)
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.mode_changes import ModeChange

_TESTS = Path(__file__).resolve().parents[4]
_MODES = _TESTS / "fixtures" / "grok_migration" / "modes"
_GROK_FIXTURES = _TESTS / "fixtures" / "grok_migration"
SESSION = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e01"))
ASK, APPROVE, FULL, DEFAULT = (
    PermissionPreset.ASK,
    PermissionPreset.APPROVE_FOR_ME,
    PermissionPreset.FULL_ACCESS,
    PermissionPreset.PROVIDER_DEFAULT,
)


def _mode(name: str) -> str:
    return (_MODES / f"{name}.txt").read_text(encoding="utf-8")


def _capture(name: str) -> str:
    return (_GROK_FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def _unknown_mode_screen() -> str:
    return _mode("auto_review").replace("Stand-in · auto-review ─╯", "Stand-in · turbo mode ─╯")


def _with_draft(screen: str) -> str:
    lines = screen.splitlines()
    for at, line in enumerate(lines):
        if "│ ❯" in line:
            lines[at] = "  │ ❯ keep this draft  │"
            return "\n".join(lines) + "\n"
    raise AssertionError("no composer")


def _with_busy(screen: str) -> str:
    lines = screen.splitlines()
    for at, line in enumerate(lines):
        if "Shift+Tab:mode" in line:
            lines[at] = "  Shift+Tab:mode  │  Ctrl+c:cancel"
            return "\n".join(lines) + "\n"
    raise AssertionError("no hint row")


class FakePane:
    """One fake pane: screens advance only when `press_when` accepts and presses one key."""

    def __init__(
        self,
        screens: list[str | None],
        *,
        dialog: bool = False,
        idle: bool | None = True,
        press_refused: bool = False,
    ) -> None:
        self.screens = list(screens)
        self.dialog = dialog
        self.idle = idle
        if idle is None:
            self.pane_idle = None  # type: ignore[method-assign]
        self.press_refused = press_refused
        self.presses: list[tuple[str, str]] = []
        self.reads: list[str | None] = []

    async def shows_dialog(self, _session_id: SessionId) -> bool:
        return self.dialog

    async def screen(self, _session_id: SessionId) -> str | None:
        self.reads.append(self.screens[0])
        return self.screens[0]

    async def pane_idle(self, _session_id: SessionId) -> bool | None:
        return self.idle

    async def press_when(self, _session_id: SessionId, key: str, allowed) -> bool:
        current = self.screens[0]
        if current is None or self.press_refused or not allowed(current):
            return False
        label, _line = _mode_line(current)
        self.presses.append((key, label or ""))
        if len(self.screens) > 1:
            self.screens.pop(0)
        return True


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("agent", GrokMode.AGENT),
        ("plan", GrokMode.PLAN),
        ("ask", GrokMode.ASK),
        ("auto_review", GrokMode.AUTO_REVIEW),
        ("always_approve", GrokMode.ALWAYS_APPROVE),
    ],
)
def test_reader_names_every_measured_mode(fixture: str, expected: GrokMode) -> None:
    assert read_mode(_mode(fixture)) is expected


@pytest.mark.parametrize(
    ("capture", "expected"),
    [
        ("signed_in_idle_100", GrokMode.AUTO_REVIEW),
        ("signed_in_plan_approval_100", GrokMode.PLAN),
        ("adopt_line_sent_160", GrokMode.ALWAYS_APPROVE),
    ],
)
def test_reader_names_the_older_measured_mode_borders_too(capture: str, expected: GrokMode) -> None:
    assert read_mode(_capture(capture)) is expected


def test_reader_names_a_screen_without_a_mode_border_as_nothing() -> None:
    assert read_mode("") is None
    assert read_mode("some transcript mentioning auto-review\n") is None
    assert read_mode(_capture("trust_100")) is None


async def test_stepper_presses_one_key_reads_and_stops_on_the_target() -> None:
    pane = FakePane(
        [
            _mode("agent"),
            _mode("plan"),
            _mode("ask"),
            _mode("auto_review"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert outcome.changed and outcome.reason is None
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]
    assert [label for _, label in pane.presses] == ["", "plan", "ask"]
    assert len(pane.reads) >= 4, "the screen is read before every press and after each"
    assert read_mode(pane.screens[0]) is GrokMode.AUTO_REVIEW


async def test_stepper_stops_as_soon_as_the_screen_already_reached_the_target() -> None:
    pane = FakePane([_mode("agent"), _mode("auto_review")])
    outcome = await _step(pane, APPROVE)
    assert outcome.changed
    assert [key for key, _ in pane.presses] == ["BTab"], "not the full three-step count blind"


async def test_stepper_passes_always_approve_and_never_ends_on_it() -> None:
    pane = FakePane(
        [
            _mode("auto_review"),
            _mode("always_approve"),
            _mode("agent"),
        ]
    )
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [label for _, label in pane.presses] == ["auto-review", "always-approve"]
    assert read_mode(pane.screens[0]) is GrokMode.AGENT


async def test_stepper_moves_a_full_access_session_to_ask() -> None:
    pane = FakePane([_mode("always_approve"), _mode("agent")])
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [label for _, label in pane.presses] == ["always-approve"]
    assert read_mode(pane.screens[0]) is GrokMode.AGENT


@pytest.mark.parametrize("preset", [FULL, DEFAULT])
async def test_stepper_never_targets_full_access_or_the_providers_default(preset) -> None:
    pane = FakePane([_mode("agent")])
    outcome = await _step(pane, preset)
    assert not outcome.changed and not outcome.retryable
    assert "not a live Grok choice" in outcome.reason
    assert pane.presses == []


@pytest.mark.parametrize(
    ("pane_kwargs", "screen", "reason_part"),
    [
        ({"dialog": True}, _mode("agent"), "dialog"),
        ({"idle": False}, _with_busy(_mode("auto_review")), "turn"),
        ({"idle": False}, _with_draft(_mode("auto_review")), "draft"),
        ({"idle": None}, _with_draft(_mode("auto_review")), "draft"),
        ({"idle": None}, _capture("signed_in_permission_100"), "dialog"),
    ],
)
async def test_stepper_presses_nothing_on_a_dialog_a_busy_pane_or_a_draft(
    pane_kwargs, screen, reason_part
) -> None:
    pane = FakePane([screen], **pane_kwargs)
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    assert reason_part in (outcome.reason or "")
    assert pane.presses == []


async def test_stepper_steps_back_to_the_start_mode_on_an_unknown_label() -> None:
    pane = FakePane([_mode("agent"), _unknown_mode_screen(), _mode("agent")])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab"]
    assert read_mode(pane.screens[0]) is GrokMode.AGENT


async def test_stepper_returns_to_the_start_when_the_cycle_misses_the_target() -> None:
    pane = FakePane(
        [
            _mode("agent"),
            _mode("plan"),
            _mode("ask"),
            _mode("agent"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "did not reach" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]
    assert read_mode(pane.screens[0]) is GrokMode.AGENT


async def test_stepper_stops_when_the_key_is_refused_under_the_lock() -> None:
    pane = FakePane([_mode("agent")], press_refused=True)
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert "changed" in (outcome.reason or "")
    assert pane.presses == []


async def test_stepper_refuses_a_key_when_a_draft_busy_turn_or_dialog_appeared() -> None:
    class GuardedPane(FakePane):
        async def press_when(self, _session_id, key, allowed) -> bool:
            for candidate in (
                _with_draft(_mode("agent")),
                _with_busy(_mode("agent")),
                _capture("signed_in_permission_100"),
            ):
                if allowed(candidate):
                    self.presses.append((key, "accepted"))
            return False

    pane = GuardedPane([_mode("agent")])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert pane.presses == []


async def test_stepper_accepts_an_idle_screen_with_an_italic_suggestion() -> None:
    lines = _mode("auto_review").splitlines()
    for at, line in enumerate(lines):
        if "│ ❯" in line:
            lines[at] = "  │ ❯ \x1b[3msuggested next message\x1b[23m  │"
            break
    suggestion = "\n".join(lines) + "\n"
    pane = FakePane([suggestion, _mode("always_approve"), _mode("agent")], idle=None)
    outcome = await _step(pane, ASK)
    assert outcome.changed
    assert [label for _, label in pane.presses] == ["auto-review", "always-approve"]


async def test_stepper_refuses_a_stale_capture_that_shows_the_mode_pressed_from() -> None:
    pane = FakePane(
        [
            _mode("agent"),
            _mode("plan"),
            _mode("plan"),
            _mode("ask"),
            _mode("auto_review"),
        ]
    )
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and outcome.retryable
    assert "did not change" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab"]


async def test_a_stale_capture_after_auto_review_names_the_saved_always_approve() -> None:
    pane = FakePane([_mode("auto_review"), _mode("auto_review")])
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    reason = outcome.reason or ""
    assert "did not change" in reason and "always-approve" in reason and "saved" in reason
    assert [key for key, _ in pane.presses] == ["BTab"]


async def test_a_hold_in_always_approve_is_retryable_and_names_the_saved_default() -> None:
    class BusyAfterFirstPress(FakePane):
        async def pane_idle(self, _session_id):
            return not self.presses

    pane = BusyAfterFirstPress([_mode("auto_review"), _mode("always_approve")])
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    assert "always-approve" in (outcome.reason or "")
    assert "saved" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab"]
    assert read_mode(pane.screens[0]) is GrokMode.ALWAYS_APPROVE


async def test_a_refused_second_press_in_always_approve_is_retryable_and_names_it() -> None:
    class RefusesSecondPress(FakePane):
        async def press_when(self, _session_id, key, allowed) -> bool:
            if self.presses:
                return False
            return await super().press_when(_session_id, key, allowed)

    pane = RefusesSecondPress([_mode("auto_review"), _mode("always_approve")])
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    assert "always-approve" in (outcome.reason or "")
    assert "saved" in (outcome.reason or "")
    assert len(pane.presses) == 1
    assert read_mode(pane.screens[0]) is GrokMode.ALWAYS_APPROVE


async def test_unknown_label_after_always_approve_with_failed_restore_is_retryable() -> None:
    class FailsRestore(FakePane):
        async def press_when(self, _session_id, key, allowed) -> bool:
            if " turbo " in (self.screens[0] or ""):
                return False
            return await super().press_when(_session_id, key, allowed)

    pane = FailsRestore([_mode("auto_review"), _mode("always_approve"), _unknown_mode_screen()])
    outcome = await _step(pane, ASK)
    assert not outcome.changed and outcome.retryable
    assert "always-approve" in (outcome.reason or "")
    assert "saved" in (outcome.reason or "")
    assert [key for key, _ in pane.presses] == ["BTab", "BTab"]


async def test_an_unknown_label_on_the_way_to_the_stricter_mode_is_stepped_past() -> None:
    """Never back to the looser start: the stricter mode is where a stopped change ends."""
    pane = FakePane(
        [_mode("auto_review"), _unknown_mode_screen(), _mode("always_approve"), _mode("agent")]
    )
    outcome = await _step(pane, ASK)
    assert outcome.changed and outcome.reason is None
    assert [key for key, _ in pane.presses] == ["BTab", "BTab", "BTab"]
    assert read_mode(pane.screens[0]) is GrokMode.AGENT


async def test_stepper_refuses_an_unknown_starting_label_without_pressing() -> None:
    pane = FakePane([_unknown_mode_screen()])
    outcome = await _step(pane, APPROVE)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode" in (outcome.reason or "")
    assert pane.presses == []


def test_grok_declares_only_ask_and_approve_for_me_with_its_note() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.ports.live_permissions import LivePermissionsContext

    (descriptor,) = [
        item for item in provider_descriptors() if str(item.profile_id) == "cursor-agent"
    ]
    live = descriptor.live_permissions(
        LivePermissionsContext(
            activity_directory=Path("/nonexistent/grok-live-permissions-activity"),
            pane=None,
            present_conversation=None,
            mode_changes=HeldModes(),
            servers={},
        )
    )
    assert tuple(live.choices) == (ASK, APPROVE)
    assert live.note == "Grok keeps this as its default"

    settings = PermissionSettings(
        object(),
        profiles={descriptor.profile_id: descriptor.permission_presets},
        live_permissions={descriptor.profile_id: live},
    )
    choices = settings.live_choices(descriptor.profile_id)
    assert [choice.value for choice in choices] == [APPROVE, ASK]
    assert all(choice.note == "Grok keeps this as its default" for choice in choices)


async def test_grok_live_applier_steps_and_refuses_full_access_without_pressing() -> None:
    pane = FakePane([_mode("agent"), _mode("plan"), _mode("ask"), _mode("auto_review")])
    live = GrokLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, APPROVE)
    assert outcome.changed and outcome.reason is None
    assert [label for _, label in pane.presses] == ["", "plan", "ask"]

    pane = FakePane([_mode("agent")])
    live = GrokLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert "not always-approve" in outcome.reason
    assert "agent" in outcome.reason
    assert pane.presses == []


async def test_grok_live_applier_confirms_a_full_access_launch_and_refuses_default() -> None:
    pane = FakePane([_mode("always_approve")])
    live = GrokLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert outcome.changed and outcome.reason is None
    assert pane.presses == []

    outcome = await live.apply(SESSION, DEFAULT)
    assert not outcome.changed and not outcome.retryable
    assert "not a live Grok choice" in outcome.reason
    assert pane.presses == []


@pytest.mark.parametrize(
    "screen",
    [None, "\n  /fixture/project\n"],
    ids=["pane-gone", "mode-line-not-drawn"],
)
async def test_full_access_confirmation_is_retryable_until_the_mode_line_is_drawn(screen) -> None:
    pane = FakePane([screen])
    live = GrokLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and outcome.retryable
    assert pane.presses == []

    pane.screens = [_mode("always_approve")]
    outcome = await live.apply(SESSION, FULL)
    assert outcome.changed and outcome.reason is None
    assert pane.presses == []


async def test_full_access_confirmation_refuses_an_unknown_mode_without_retrying() -> None:
    pane = FakePane([_unknown_mode_screen()])
    live = GrokLivePermissions(
        SimpleNamespace(pane=pane, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, FULL)
    assert not outcome.changed and not outcome.retryable
    assert "turbo mode" in (outcome.reason or "")
    assert pane.presses == []


async def test_grok_live_applier_refuses_when_pane_is_not_available() -> None:
    live = GrokLivePermissions(
        SimpleNamespace(pane=None, mode_changes=HeldModes()), sleep=_no_sleep
    )
    outcome = await live.apply(SESSION, ASK)
    assert not outcome.changed and not outcome.retryable
    assert "pane is not available" in outcome.reason
    assert ProfileId("cursor-agent")


async def _no_sleep(_seconds: float) -> None:
    return None


async def _step(pane, preset):
    return await step_to_mode(pane, SESSION, preset, changes=HeldModes(), sleep=_no_sleep)


def test_read_mode_of_a_fixture_without_a_border_is_none() -> None:
    assert read_mode(_capture("trust_100")) is None
    assert _mode_line(_mode("agent"))[0] == ""


async def test_a_held_change_found_in_an_unknown_mode_is_stepped_on_from() -> None:
    """After a restart nothing but the hold says how the pane came to be there."""
    changes = HeldModes()
    changes.begin(SESSION, ModeChange(ASK, APPROVE))
    pane = FakePane([_unknown_mode_screen(), _mode("always_approve"), _mode("agent")])
    outcome = await step_to_mode(pane, SESSION, ASK, changes=changes, sleep=_no_sleep)
    assert outcome.changed and read_mode(pane.screens[0]) is GrokMode.AGENT
    assert changes.held(SESSION), "whoever records the mode lets it go"


@pytest.mark.parametrize(
    ("mode", "preset", "shown"),
    [
        ("agent", ASK, True),
        ("auto_review", ASK, False),
        ("plan", ASK, False),
        ("always_approve", FULL, True),
    ],
)
async def test_shows_reads_the_pane_and_presses_nothing(mode, preset, shown) -> None:
    pane = FakePane([_mode(mode)])
    live = GrokLivePermissions(SimpleNamespace(pane=pane, mode_changes=HeldModes()))
    assert await live.shows(SESSION, preset) is shown
    assert pane.presses == []


async def test_shows_says_nothing_of_a_screen_it_cannot_read() -> None:
    live = GrokLivePermissions(
        SimpleNamespace(pane=FakePane([_unknown_mode_screen()]), mode_changes=HeldModes())
    )
    assert await live.shows(SESSION, ASK) is None
