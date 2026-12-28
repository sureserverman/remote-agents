"""The terminal's Settings position: two groups of rows, swept from `SETTINGS_ROWS`.

The screen exists because the premise check moved the subject. `remoteControlAtStartup` governs
every Claude session on this machine and Codex's enrollment governs every Codex one, so neither
belongs on a session detail and neither is a property of a launch -- they are two facts about
the host, which makes them siblings and makes one screen holding both the right home rather
than a convenient one (plan Stage 3, `docs/acceptance-2026-09-11-surface-refresh.md` section 8).

What this file pins, in the order the owner meets it:

* **One key opens it from every position**, and that key is `SETTINGS_KEY` rather than a
  literal here: a test spelling the key itself would keep passing after the binding moved --
  which it since has, from `DashboardScreen` to the app (BL-057), and this file needed no edit
  for it.
* **Every row reads its current value on mount**, and a capability nobody wired reads
  *unavailable* rather than vanishing (DEC-009/DEC-061). A missing row is indistinguishable
  from a surface that forgot to draw one.
* **Every word on either row comes from `application/`** -- `REMOTE_CONTROL_DEFAULT_LABELS`,
  `REMOTE_CONTROL_DEFAULT_TITLE`, `HostRemoteControlSpec.title` -- asserted against those tables
  rather than against string literals, so a surface that re-spelled one fails here instead of
  drifting away from the bot's screen, which renders the first three of these rows from the
  same tables (DEC-007).
* **Enter on the Claude row advances exactly one state and writes exactly once**, and the
  status line then names the new value in words (DEC-062). `PROVIDER_DEFAULT` is worded as
  *Claude's default* and never as any form of off, because an unset key resolves to an
  account-level default measured to be **on** -- a row saying "off" there would state the
  opposite of what the pane does.
* **The limits-source row is the third host row and the only one whose press changes what
  *this service* does** -- it decides whether Claude's plan limits are read from the hop or
  from the usage API, and so whether the owner's credential is read at all. It asks no
  confirmation, because that consequence is spelled into the row's own label where the owner
  reads it before pressing.
* **The last two rows are this terminal's alone** -- its theme and its project order -- and
  they report a failed write differently from the three above them: *"is now day, but it could
  not be remembered"*, because for them the change is immediate and only the memory of it can
  fail. The theme row therefore draws the theme **in force**, not the stored one; the palette
  can leave the app on a built-in this surface will not store.
* **Enter on the Codex row asks its confirmation from the screen handler** (DEC-025 as DEC-068
  extends it), which is asserted behaviourally: the question is raised by a real keypress and
  the app must still answer the next one. A caller that awaited the modal from the App's pump
  draws the modal correctly and then answers nothing at all, quit included -- so "the surface
  is still alive" is the assertion that tells the two apart, exactly as
  `test_tui_host_remote_control.py` records.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import settings_page
from backends import (
    CODEX_HOST,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
    declared_remote_defaults,
    with_declared_limits,
)
from textual.widgets import OptionList
from tui_feedback import announcements, status

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import settings as settings_screen
from remote_agents.adapters.tui.screens.confirm import (
    ConfirmScreen,
)
from remote_agents.adapters.tui.screens.dashboard import (
    SETTINGS_KEY,
    DashboardScreen,
)
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.remote_control_default import (
    REMOTE_CONTROL_DEFAULT_LABELS,
    REMOTE_CONTROL_DEFAULT_TITLE,
    remote_control_default_line,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlDefault,
)

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")


class _Launcher(SessionUseCaseDouble):
    def __init__(self, records: tuple[SessionRecord, ...] = ()) -> None:
        self.records = records

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self) -> tuple[SessionRecord, ...]:
        return self.records


def _record() -> SessionRecord:
    return SessionRecord(
        _SESSION,
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        SessionDisplayIdentity("existing", "claude", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


class _ModelDefaultsPort:
    async def read(self, profile_id):
        return None, None

    async def write_model(self, profile_id, value):
        pass

    async def write_effort(self, profile_id, value):
        pass


class FakeRemoteControlDefault:
    """A scripted `ports.remote_control_default.RemoteControlDefaultPort`.

    Local to this file rather than in `tests/support/backends.py`, which the bot's own test file
    also does -- two copies of one fake, recorded as a residual of this stage rather than defended.
    It was written this way to avoid two concurrent tasks editing the support module, and the cost
    showed up immediately: the bot's copy records ordered calls and a test asserts them, while this
    copy had only a `reads` counter that nothing read, which is why the read-back below went
    unasserted until the gate's adversarial review mutated it and nothing failed.

    It keeps the one contract a surface can observe: a write lands and the next read returns
    it. `writes` is a list rather than a count because "exactly one write per press" is the
    property, and a count cannot say which value a second write carried.
    """

    def __init__(
        self,
        value: RemoteControlDefault = RemoteControlDefault.PROVIDER_DEFAULT,
        *,
        refuse: bool = False,
    ) -> None:
        self.value = value
        self.writes: list[RemoteControlDefault] = []
        self.reads = 0
        #: Ordered, like the bot's own fake. A count cannot say whether the screen read *after*
        #: writing, and that read-back is the property this row's docstring calls load-bearing --
        #: the gate's adversarial review replaced it with "draw the intention" and all fifteen
        #: tests here stayed green, because nothing asserted the order.
        self.calls: list[str] = []
        #: A port that accepts a write and does not store it -- which is exactly what the real one
        #: does when `_detected_style` refuses a settings file it cannot reproduce byte-for-byte.
        #: Its contract forbids raising, so a refusal is indistinguishable from success except by
        #: reading back.
        self.refuse = refuse

    async def read(self) -> RemoteControlDefault:
        self.reads += 1
        self.calls.append("read")
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        self.writes.append(value)
        self.calls.append(f"write:{value.value}")
        if self.refuse:
            return
        self.value = value


def _context(
    *,
    host_remote_control: object | None = None,
    claude_default: object | None = None,
    preferences_path: Path | None = None,
) -> TuiContext:
    """A surface wired with whichever of the settings capabilities a test is about.

    `replace` rather than a `backend_for` parameter: the helper had no parameter for this field
    when the file was written, and editing shared support belonged to another task. It has one
    since 2026-09-15 -- the snapshot suite could not wire the capability at all, which left six
    committed baselines photographing a row that read *unavailable* -- so the helper now mirrors
    every field and new call sites should use the parameter. This one is left as it is because
    a field set on the frozen dataclass afterwards is the same composition either way.
    """
    backend = backend_for(
        sessions=_Launcher((_record(),)),  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        refresh_catalogue=lambda: (_PROJECT,),
        catalogue=(_PROJECT,),
        host_remote_controls=codex_host(host_remote_control),
    )
    return TuiContext(
        backend=replace(
            backend, remote_control_defaults=declared_remote_defaults(claude=claude_default)
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        preferences_path=preferences_path,
    )


def _row(app: RemoteAgentsTui, title: str) -> str:
    """What the one row about `title` says: `<full title> · <the row's short value>`."""
    return settings_page.reading(app, title)


async def _until(condition, *, timeout: float = 5.0, why: str = "") -> None:
    """Wait for a condition without waiting on a pump that is suspended by design.

    The same helper `test_tui_host_remote_control.py` carries, and for the same reason: a
    confirmation raised from a screen handler suspends that screen's queue until it is
    answered, and `Pilot.press` finishes by waiting for exactly that queue to drain. A test
    that pressed and then awaited the press would be waiting for the thing under test to stop
    being true.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() > deadline:
            raise AssertionError(f"timed out after {timeout}s waiting for {why}")
        await asyncio.sleep(0.01)


async def _release_any_question(app: RemoteAgentsTui) -> None:
    """Answer whatever confirmation is still open, so teardown can finish.

    Answered rather than popped: `ask_to_confirm` is suspended on `push_screen_wait`, which
    resolves on the modal's *result*, so popping the modal leaves that caller waiting for ever
    -- on a pump `run_test`'s teardown waits for. The file would then stop rather than fail,
    which reports nothing at all.
    """
    while len(app.screen_stack) > 1 and isinstance(app.screen, ConfirmScreen):
        app.screen._answer(False)
        await asyncio.sleep(0)


async def _open_settings(app: RemoteAgentsTui, pilot) -> None:
    """Reach the screen the way the owner does -- the dashboard's one key."""
    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen), f"the key left us on {type(app.screen).__name__}"


# --- The render -----------------------------------------------------------------------


def test_the_claude_row_names_the_fact_and_the_state_from_the_application_s_tables() -> None:
    """Module-level, so all four readings are checked without driving a Textual app."""
    for value, label in REMOTE_CONTROL_DEFAULT_LABELS.items():
        assert remote_control_default_line(value) == f"{REMOTE_CONTROL_DEFAULT_TITLE} · {label}"


def test_an_unwired_claude_default_renders_unavailable_rather_than_nothing() -> None:
    """DEC-009/DEC-061: a declared absence is a reading, and the row states it."""
    assert remote_control_default_line(None) == f"{REMOTE_CONTROL_DEFAULT_TITLE} · unavailable"


def test_the_provider_default_is_never_worded_as_an_off() -> None:
    """The measured constraint, asserted on the row rather than trusted to the table.

    An unset `remoteControlAtStartup` resolves to an account-level default which on this
    owner's account is **on** (acceptance section 8), so a row reading "off" for that state
    would state the opposite of what a launched pane does -- the direction of wrongness an
    owner acts on by not acting.
    """
    line = remote_control_default_line(RemoteControlDefault.PROVIDER_DEFAULT)
    assert "off" not in line.casefold()
    assert line != remote_control_default_line(RemoteControlDefault.OFF)


async def test_the_screen_mounts_showing_both_current_values() -> None:
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    port = FakeRemoteControlDefault(RemoteControlDefault.ON)
    app = RemoteAgentsTui(_context(host_remote_control=control, claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert _row(app, REMOTE_CONTROL_DEFAULT_TITLE) == remote_control_default_line(
            RemoteControlDefault.ON
        )
        assert _row(app, CODEX_HOST.title) == f"{CODEX_HOST.title} · off"


async def test_a_host_that_declares_neither_draws_no_row_for_either() -> None:
    """Both are declared settings (ARCH-10): composition wires every declaration, so a host with
    none has no provider that keeps one, and the screen draws no row for it."""
    app = RemoteAgentsTui(_context())
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert not settings_page.is_drawn(app, REMOTE_CONTROL_DEFAULT_TITLE)
        assert not settings_page.is_drawn(app, CODEX_HOST.title)


# --- The Claude row -------------------------------------------------------------------


async def test_enter_on_the_claude_row_advances_exactly_one_state_and_writes_once() -> None:
    """One press, one advance, one write -- and the row reads the new value back.

    The read-back matters as much as the write: the press writes through a port whose
    `PROVIDER_DEFAULT` is a key *removal*, so a surface that drew what it intended rather than
    what the file now says would be the one thing this row must never do.
    """
    port = FakeRemoteControlDefault(RemoteControlDefault.PROVIDER_DEFAULT)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        assert port.writes == [RemoteControlDefault.ON], "one press must be one write"
        assert _row(app, REMOTE_CONTROL_DEFAULT_TITLE) == remote_control_default_line(
            RemoteControlDefault.ON
        )


async def test_the_press_names_the_new_value_in_words() -> None:
    """DEC-062's half of this task: the owner is told the outcome, not left to infer it."""
    port = FakeRemoteControlDefault(RemoteControlDefault.ON)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        said = status(app)
        assert REMOTE_CONTROL_DEFAULT_LABELS[RemoteControlDefault.OFF] in said, said
        assert REMOTE_CONTROL_DEFAULT_TITLE in said, said


async def test_three_presses_return_the_claude_row_to_where_it_started() -> None:
    """What makes one row able to reach all three states, driven rather than reasoned."""
    port = FakeRemoteControlDefault(RemoteControlDefault.ON)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        for _ in range(3):
            await pilot.press("enter")
            await pilot.pause()
        assert port.writes == [
            RemoteControlDefault.OFF,
            RemoteControlDefault.PROVIDER_DEFAULT,
            RemoteControlDefault.ON,
        ]
        assert _row(app, REMOTE_CONTROL_DEFAULT_TITLE) == remote_control_default_line(
            RemoteControlDefault.ON
        )


async def test_no_claude_row_is_drawn_where_no_stored_default_is_declared() -> None:
    """No row rather than a dead-end one: nothing to press, no false report (ARCH-10)."""
    app = RemoteAgentsTui(_context(host_remote_control=FakeHostRemoteControl()))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert isinstance(app.screen, SettingsScreen)
        assert not settings_page.is_drawn(app, REMOTE_CONTROL_DEFAULT_TITLE)
        assert not announcements(app)


# --- The Codex row --------------------------------------------------------------------


async def test_enter_on_the_codex_row_acts_from_the_screen_handler_and_leaves_us_answering() -> (
    None
):
    """DEC-025/DEC-068's property, proven by the app answering the *next* key.

    Enter on the row reaches `choose` on this screen's own pump, never a binding body that
    would suspend the App's. The row acts on that one press (DEC-169, OD-19), and the proof
    the surface is still alive is that escape still lands afterwards.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(
        _context(host_remote_control=control, claude_default=FakeRemoteControlDefault())
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("down")
        pressing = asyncio.create_task(pilot.press("enter"))
        answering: asyncio.Task[None] | None = None
        try:
            await _until(
                lambda: any(call.startswith("set_state") for call in control.calls),
                why="the row to act",
            )
            answering = asyncio.create_task(pilot.press("escape"))
            await _until(
                lambda: not isinstance(app.screen, SettingsScreen),
                why="the app to answer a key after the press",
            )
            await asyncio.wait_for(asyncio.gather(pressing, answering), timeout=10)
            assert [c for c in control.calls if c.startswith("set_state")] == ["set_state:active"]
        finally:
            for task in (pressing, answering):
                if task is not None and not task.done():
                    task.cancel()
            await _release_any_question(app)


async def test_one_press_on_the_codex_row_issues_one_command_and_redraws_it() -> None:
    """The round trip: one press, one command, no question in front of it (DEC-169)."""
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(host_remote_control=control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        screen = app.screen
        assert isinstance(screen, SettingsScreen)
        await asyncio.wait_for(screen.press_host_remote_control(ProfileId("codex")), timeout=5)
        await pilot.pause()
        assert [c for c in control.calls if c.startswith("set_state")] == ["set_state:active"]
        assert isinstance(app.screen, SettingsScreen), "nothing was asked"
        assert _row(app, CODEX_HOST.title) == f"{CODEX_HOST.title} · on"
        assert CODEX_HOST.title in status(app), "the outcome is named in words here too (DEC-062)"


async def test_no_codex_row_is_drawn_where_no_switch_is_declared() -> None:
    app = RemoteAgentsTui(_context(claude_default=FakeRemoteControlDefault()))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert isinstance(app.screen, SettingsScreen)
        assert not settings_page.is_drawn(app, CODEX_HOST.title)


# --- Getting in and out ----------------------------------------------------------------


async def test_the_dashboard_key_opens_the_settings_screen() -> None:
    """One key, registered in the console's key-budget declaration (DEC-052/DEC-062)."""
    app = RemoteAgentsTui(_context(claude_default=FakeRemoteControlDefault()))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        await _open_settings(app, pilot)


async def test_escape_returns_to_the_dashboard() -> None:
    """Pushed rather than switched, so the way out is the position it was opened from."""
    app = RemoteAgentsTui(_context(claude_default=FakeRemoteControlDefault()))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)


# --- The three properties the gate's adversarial review found unasserted ---------------------


async def test_the_press_reads_the_file_back_after_writing_it() -> None:
    """The read-back, asserted as an *order* rather than inferred from the row's value.

    **This is the test whose absence the gate found.** The row's value alone cannot tell a
    read-back from a surface drawing its own intention: the fake stores what it is given, so both
    implementations render the same string. Replacing the read-back with "compute the intended
    value and draw that" left all fifteen checks in this file green.

    Why it is load-bearing rather than stylistic: `write` cannot raise by contract, so a settings
    file whose formatting cannot be reproduced is refused with nothing but a log line. A surface
    drawing its intention would then report the value it asked for over a file that still says the
    old one -- wrong exactly when it matters, which is the shape of defect this whole vertical is
    careful about.
    """
    port = FakeRemoteControlDefault(RemoteControlDefault.PROVIDER_DEFAULT)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        port.calls.clear()
        await pilot.press("enter")
        await pilot.pause()

    assert port.calls == ["read", "write:on", "read"], (
        "the press must read to learn where it is, write the advance, then read back what the "
        f"file now says; it did {port.calls}"
    )


async def test_a_refused_write_is_reported_as_a_refusal_not_as_a_change() -> None:
    """A port that accepts a write and stores nothing -- the real one's refusal, exactly.

    `_detected_style` refuses any `~/.claude/settings.json` it cannot reproduce byte-for-byte, and
    that refusal reaches this surface as a `logging.warning` in the service journal and nothing
    else. Before this test the status line said *"is now Claude's default"* either way, because it
    named whatever the file held: a refused advance and a successful one were
    character-for-character identical to the owner.
    """
    port = FakeRemoteControlDefault(RemoteControlDefault.OFF, refuse=True)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        said = [*announcements(app), status(app)]
        drawn = _row(app, REMOTE_CONTROL_DEFAULT_TITLE)

    assert port.writes == [RemoteControlDefault.PROVIDER_DEFAULT], "the write was attempted"
    assert any("could not be changed" in line for line in said), said
    assert not any("is now" in line for line in said), (
        f"a refusal must not read as a change: {said}"
    )
    assert drawn == remote_control_default_line(RemoteControlDefault.OFF), (
        "the row keeps showing what the file actually says"
    )


async def test_the_cursor_stays_on_the_row_that_was_just_pressed() -> None:
    """Press Codex, and the next Enter must still be Codex's -- not Claude's.

    **Unasserted until the gate found it**: replacing `_highlighted_row`'s whole body with
    `return 0` left all fifteen checks green. The hazard is not theoretical. `show_choices` rests
    on row 0 by default, `choose` routes on the row id under the cursor, and the Codex row's
    confirmed press redraws both rows -- so a cursor that snapped back to row 0 would mean an
    owner who pressed Enter twice on Codex changed **Claude's** setting with the second press.
    That is the cursor-moved-under-the-press hazard DEC-052 and DEC-062 exist for, in the one
    position where both rows mutate something.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    port = FakeRemoteControlDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(host_remote_control=control, claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("down")
        await pilot.pause()
        codex = settings_page.row_id(app, CODEX_HOST.title)
        assert settings_page.highlighted(app) == codex, "the cursor is on the Codex row"

        await pilot.press("enter")
        await pilot.pause()
        if isinstance(app.screen, ConfirmScreen):
            await pilot.press("enter")
            await pilot.pause()
        await asyncio.sleep(0)
        await pilot.pause()

        assert settings_page.highlighted(app) == codex, (
            "the cursor left the row the owner acted on, so the next Enter would change the "
            "other provider's setting"
        )
    assert port.writes == [], "acting on Codex must never write Claude's setting"


class RaisingRemoteControlDefault:
    """A port that breaks its own never-raises contract, on whichever method a test names.

    Every `except Exception` in the Settings screen exists for this: a composition wiring
    something that is not the real adapter, or a read cancelled under it. The real port cannot
    reach these branches, which is exactly why they were the only untested lines in the file --
    reported as one branch by the gate's Tier-2 review, and found to be four by a
    `git diff | grep '^+.*except '` sweep of the stage's own diff.
    """

    def __init__(self, *, on_read: bool = False, on_write: bool = False) -> None:
        self.on_read = on_read
        self.on_write = on_write
        self.value = RemoteControlDefault.OFF

    async def read(self) -> RemoteControlDefault:
        if self.on_read:
            raise RuntimeError("this port does not work")
        return self.value

    async def write(self, value: RemoteControlDefault) -> None:
        if self.on_write:
            raise RuntimeError("this port does not work")
        self.value = value


@pytest.mark.parametrize(
    ("port_name", "method", "first", "second"),
    [
        (
            "claude_remote_control_default",
            "read",
            RemoteControlDefault.OFF,
            RemoteControlDefault.ON,
        ),
        (
            "host_remote_control",
            "status",
            HostRemoteControlStatus.observed(HostConnection.DISABLED, server_name=None),
            HostRemoteControlStatus.observed(HostConnection.CONNECTED, server_name=None),
        ),
        ("permission_presets", "read", PermissionPreset.ASK, PermissionPreset.FULL_ACCESS),
        ("claude_limits_source", "read", "status-line", "usage-api"),
        ("cursor_limits_source", "read", "off", "usage-api"),
        ("opencode_limits_source", "read", "off", "usage-api"),
        ("agy_limits_source", "read", "off", "usage-command"),
        ("resume_after_limit", "read", False, True),
        ("early_reset_notice", "read", "off", "1h"),
        ("auto_rollover", "read", False, True),
        ("resume_interrupted", "read", False, True),
    ],
)
async def test_read_failures_and_recovery_are_visible_per_setting(port_name, method, first, second):
    context = _context(
        claude_default=FakeRemoteControlDefault(), host_remote_control=FakeHostRemoteControl()
    )
    port = AsyncMock()
    reader = getattr(port, method)
    reader.side_effect = RuntimeError("offline")
    app = RemoteAgentsTui(replace(context, backend=_wire(context.backend, port_name, port)))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        failed = [row.id for row in settings_page.rows(app) if row.word == "Could not read"]
        assert len(failed) == 1
        title = settings_page.full_title(app, failed[0])
        neighbor = (
            CODEX_HOST.title
            if title == REMOTE_CONTROL_DEFAULT_TITLE
            else REMOTE_CONTROL_DEFAULT_TITLE
        )
        healthy = _row(app, neighbor)
        reader.side_effect = None
        reader.return_value = first
        await app.screen.refresh_contents()
        current = _row(app, title)
        word = current.removeprefix(f"{title} · ")
        assert word and word not in ("Could not read", "unavailable")
        for recovered in (first, second):
            reader.side_effect = RuntimeError("offline")
            await app.screen.refresh_contents()
            assert _row(app, title) == f"{title} · Last known: {word}"
            assert _row(app, neighbor) == healthy
            reader.side_effect = None
            reader.return_value = recovered
            await app.screen.refresh_contents()
            restored = _row(app, title)
            assert "Last known" not in restored and "Could not read" not in restored
            assert (restored == current) == (recovered == first)


async def test_failed_reads_around_a_change_keep_the_last_verified_value():
    port = FakeRemoteControlDefault(RemoteControlDefault.OFF)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        port.read = AsyncMock(side_effect=RuntimeError("offline"))
        await pilot.press("enter")
        assert port.writes == []
        assert _row(app, REMOTE_CONTROL_DEFAULT_TITLE).endswith("Last known: off")

        port.read.side_effect = [RemoteControlDefault.OFF, RuntimeError("lost after write")]
        await pilot.press("enter")
        assert len(port.writes) == 1
        assert _row(app, REMOTE_CONTROL_DEFAULT_TITLE).endswith("Last known: off")
        assert any("could not be confirmed" in msg for msg in announcements(app))
        assert "is now" not in status(app)


@pytest.mark.parametrize(
    ("port_name", "title", "value"),
    [
        ("claude_limits_source", "Claude limits source", "status-line"),
        ("cursor_limits_source", "Grok limits", "usage-api"),
        ("opencode_limits_source", "OpenCode limits", "usage-api"),
        ("agy_limits_source", "Antigravity limits", "usage-command"),
        ("resume_after_limit", "Resume after a limit lifts", True),
        ("early_reset_notice", "Early limits reset notice", "1h"),
        ("auto_rollover", "Roll over to a fresh session on handoff", True),
        ("resume_interrupted", "Resume after restart", True),
    ],
)
async def test_setting_change_requires_verified_prerequisite_and_readback(port_name, title, value):
    port = AsyncMock()
    port.read.return_value = value
    context = _context()
    app = RemoteAgentsTui(replace(context, backend=_wire(context.backend, port_name, port)))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        word = _row(app, title).split(" · ", 1)[1]
        port.read.side_effect = RuntimeError("cannot read")
        await _press_row(app, pilot, title)
        port.write.assert_not_awaited()
        assert _row(app, title).endswith(f"Last known: {word}")

        port.read.side_effect = [value, RuntimeError("lost after write")]
        await pilot.press("enter")
        port.write.assert_awaited_once()
        assert _row(app, title).endswith(f"Last known: {word}")
        assert any("could not be confirmed" in msg for msg in announcements(app))
        assert "is now" not in status(app)


async def test_permissions_picker_handles_failed_prerequisite_and_unverified_save():
    title = "Codex launch permissions"
    port = AsyncMock()
    port.read.return_value = PermissionPreset.ASK
    context = _context()
    backend = replace(context.backend, permission_presets=_presets(port))
    app = RemoteAgentsTui(replace(context, backend=backend))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        word = _row(app, title).split(" · ", 1)[1]
        port.read.side_effect = RuntimeError("offline")
        await _press_row(app, pilot, title)
        port.write.assert_not_awaited()
        assert _row(app, title).endswith(f"Last known: {word}")

        port.read.side_effect = [PermissionPreset.ASK, RuntimeError("lost after write")]
        await pilot.press("enter", "down", "enter")
        port.write.assert_awaited_once()
        assert any("Could not save launch permissions" in msg for msg in announcements(app))
        port.read.side_effect = RuntimeError("still offline")
        await pilot.press("escape")
        assert _row(app, title).endswith(f"Last known: {word}")


async def test_codex_read_failure_cannot_offer_a_direction_from_its_cached_status():
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(host_remote_control=control))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        control.status = AsyncMock(side_effect=RuntimeError("offline"))
        app.ask_to_confirm = AsyncMock(return_value=False)
        await _press_row(app, pilot, CODEX_HOST.title)
        app.ask_to_confirm.assert_not_awaited()
        assert "Last known:" in _row(app, CODEX_HOST.title)
        assert not any(call.startswith("set_state:") for call in control.calls)


async def test_unconfirmed_codex_command_marks_the_last_host_reading():
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(host_remote_control=control))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        word = _row(app, CODEX_HOST.title).split(" · ", 1)[1]
        control.set_state = AsyncMock(side_effect=RuntimeError("could not verify daemon"))
        app.ask_to_confirm = AsyncMock(return_value=True)
        await _press_row(app, pilot, CODEX_HOST.title)
        control.set_state.assert_awaited_once()
        assert _row(app, CODEX_HOST.title).endswith(f"Last known: {word}")
        assert any("could not be confirmed" in msg for msg in announcements(app))


async def test_a_write_that_raises_tells_the_owner_and_keeps_the_surface() -> None:
    """The press branch, and the message is deliberately not "was not changed".

    The write may have landed and only the read-back failed, in which case that sentence would be
    the false half of a true-sounding pair -- so the owner is told the outcome could not be
    *confirmed*, and where to look.
    """
    port = RaisingRemoteControlDefault(on_write=True)
    app = RemoteAgentsTui(_context(claude_default=port))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await pilot.press("enter")
        await pilot.pause()
        said = [*announcements(app), status(app)]
        alive = isinstance(app.screen, SettingsScreen)

    assert alive, "a port that raised took the screen down"
    assert any("could not be confirmed" in line for line in said), said
    assert not any("was not changed" in line for line in said), (
        f"the write may have landed; only the read-back is known to have failed: {said}"
    )


# --- The two preference rows ----------------------------------------------------------------
#
# Found by title and reached by walking the cursor, never by index. A later task inserts the
# Claude limits-source row *between* the provider rows and these two, and a test that pressed
# "down down enter" would then act on a different row while staying green.


class _Stored:
    """A switch both surfaces write: `now` is what the file holds."""

    def __init__(self, now: object) -> None:
        self.now = now
        self.writes: list[object] = []

    async def read(self) -> object:
        return self.now

    async def write(self, value: object) -> None:
        self.writes.append(value)
        self.now = value


#: Each switch of the page that steps on from what is stored, with two of its values.
_STEPPED = pytest.mark.parametrize(
    ("port_name", "title", "shown", "since"),
    [
        ("claude_limits_source", "Claude limits source", "status-line", "usage-api"),
        ("cursor_limits_source", "Grok limits", "off", "usage-api"),
        ("opencode_limits_source", "OpenCode limits", "off", "usage-api"),
        ("agy_limits_source", "Antigravity limits", "off", "usage-command"),
        ("resume_after_limit", "Resume after a limit lifts", False, True),
        ("early_reset_notice", "Early limits reset notice", "off", "1h"),
        ("auto_rollover", "Roll over to a fresh session on handoff", False, True),
        ("resume_interrupted", "Resume after restart", False, True),
    ],
)


@_STEPPED
async def test_a_press_on_a_row_that_is_out_of_date_changes_nothing(
    port_name, title, shown, since, monkeypatch
) -> None:
    """The bot turned it on and the console still says "off": a press meant as "on" would turn it
    off again. It draws the row anew instead, and a quick second press is not taken either."""
    port = _Stored(shown)
    context = _context()
    app = RemoteAgentsTui(replace(context, backend=_wire(context.backend, port_name, port)))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        before = _row(app, title)
        port.now = since
        await _press_row(app, pilot, title)
        assert port.writes == []
        drawn = _row(app, title)
        assert drawn != before
        assert any("Nothing was changed" in said for said in announcements(app))

        await pilot.press("enter")
        await pilot.pause()
        assert port.writes == []

        monkeypatch.setattr(settings_screen, "HOST_SETTLE_SECONDS", 0.0)
        await pilot.press("enter")
        await pilot.pause()
        assert len(port.writes) == 1 and port.writes != [since]
        assert _row(app, title) != drawn


@_STEPPED
async def test_a_press_as_a_refresh_turns_a_row_over_changes_nothing(
    port_name, title, shown, since
) -> None:
    port = _Stored(shown)
    context = _context()
    app = RemoteAgentsTui(replace(context, backend=_wire(context.backend, port_name, port)))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        port.now = since
        await app.screen.refresh_contents()
        await _press_row(app, pilot, title)
        assert port.writes == []


@_STEPPED
async def test_presses_that_follow_each_other_are_all_taken(port_name, title, shown, since) -> None:
    """The hold is for a row that changed under the owner, not for one they are walking."""
    port = _Stored(shown)
    context = _context()
    app = RemoteAgentsTui(replace(context, backend=_wire(context.backend, port_name, port)))
    async with app.run_test() as pilot:
        await _open_settings(app, pilot)
        await app.screen.refresh_contents()
        await _press_row(app, pilot, title)
        await _press_row(app, pilot, title)
        assert len(port.writes) == 2


async def _press_row(app: RemoteAgentsTui, pilot, title: str) -> None:
    """Move the cursor onto the row about `title` and press it."""
    await settings_page.press(app, pilot, title)


async def test_the_theme_row_flips_the_app_theme_and_remembers_it(tmp_path: Path) -> None:
    """The row is the switch; the signal the app already subscribes to is what stores it."""
    from remote_agents.adapters.tui.preferences import THEME_LABELS, THEME_TITLE, read_theme

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert THEME_LABELS["relay-night"] in _row(app, THEME_TITLE)

        await _press_row(app, pilot, THEME_TITLE)

        assert app.theme == "relay-day"
        assert read_theme(path) == "relay-day"
        assert THEME_LABELS["relay-day"] in _row(app, THEME_TITLE)


async def test_a_stored_theme_switch_says_it_was_remembered(tmp_path: Path) -> None:
    """The owner's report of 2026-10-07: every press said the theme "could not be remembered".

    The file did hold the new theme -- the write hung off Textual's theme signal, which
    `App._watch_theme` publishes through `call_next`, so it landed *after* the row read the file
    back. The row's sentence is the claim here, and it must match the file it reads.
    """
    from remote_agents.adapters.tui.preferences import THEME_TITLE, read_theme

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await _press_row(app, pilot, THEME_TITLE)

        assert read_theme(path) == "relay-day"
        assert status(app) == f"{THEME_TITLE} is now day."
        said = " ".join(announcements(app))
        assert "remember" not in said.lower(), said


async def test_a_theme_is_in_the_file_before_the_assignment_returns(tmp_path: Path) -> None:
    """The palette's path and the row's path share one writer, and it is synchronous: nothing
    may run between the switch and the file holding it."""
    from remote_agents.adapters.tui.preferences import read_theme

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.theme = "relay-day"
        assert read_theme(path) == "relay-day"


async def test_starting_the_surface_writes_no_theme(tmp_path: Path) -> None:
    """The constructor's assignment is a reading of the file, not a choice: a fresh host keeps
    no preference file until the owner picks something."""
    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert not path.exists()


async def test_a_second_press_returns_the_theme_row_to_where_it_started(tmp_path: Path) -> None:
    from remote_agents.adapters.tui.preferences import THEME_TITLE, read_theme

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await _press_row(app, pilot, THEME_TITLE)
        await _press_row(app, pilot, THEME_TITLE)

        assert app.theme == "relay-night"
        assert read_theme(path) == "relay-night"


async def test_every_surface_process_follows_a_theme_another_one_stored(tmp_path: Path) -> None:
    """The owner's report of 2026-10-07: the console's right panes stayed dark.

    Each console pane is its own process and read the theme once, at start. Two apps on one
    preference file stand in for two panes: a press in one reaches the other through the file,
    and the follower writes nothing back, so the file is untouched and nothing echoes.
    """
    from remote_agents.adapters.tui.preferences import THEME_TITLE
    from remote_agents.application.store_watch import StoreWatch

    path = tmp_path / "preferences.json"
    left = RemoteAgentsTui(
        replace(
            _context(preferences_path=path), preference_events=StoreWatch((path,), interval=0.05)
        )
    )
    right = RemoteAgentsTui(
        replace(
            _context(preferences_path=path), preference_events=StoreWatch((path,), interval=0.05)
        )
    )
    async with right.run_test() as right_pilot, left.run_test() as pilot:
        await pilot.pause()
        await right_pilot.pause()
        await _open_settings(left, pilot)
        await _press_row(left, pilot, THEME_TITLE)
        written = path.stat().st_mtime_ns

        await _until(lambda: right.theme == "relay-day", why="the right pane to follow day")
        await asyncio.sleep(0.2)
        assert path.stat().st_mtime_ns == written


async def test_a_palette_theme_is_not_taken_back_by_an_unrelated_preference_write(
    tmp_path: Path,
) -> None:
    """A built-in picked from one pane's palette is that process's alone and is never stored;
    an order change elsewhere moves the file, and must not drag this pane back to a relay theme."""
    from remote_agents.adapters.tui.preferences import ALPHABETICAL, write_project_order
    from remote_agents.application.store_watch import StoreWatch

    path = tmp_path / "preferences.json"
    watch = StoreWatch((path,), interval=0.05)
    app = RemoteAgentsTui(replace(_context(preferences_path=path), preference_events=watch))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _until(lambda: watch._seen is not None, why="the watcher's baseline")
        app.theme = "textual-dark"
        await pilot.pause()
        seen = watch._seen
        write_project_order(path, ALPHABETICAL)
        # The order write must have been seen, or this passes without testing anything.
        await _until(lambda: watch._seen != seen, why="the order write to be polled")

        await asyncio.sleep(0.3)
        assert app.theme == "textual-dark"


async def test_a_theme_stored_while_the_surface_starts_is_followed(tmp_path: Path) -> None:
    """The watcher's first poll is its baseline, so a write between the constructor's read and
    that poll -- four console panes starting together -- would otherwise never be seen."""
    from remote_agents.adapters.tui.preferences import write_theme
    from remote_agents.application.store_watch import StoreWatch

    path = tmp_path / "preferences.json"
    watch = StoreWatch((path,), interval=0.05)
    app = RemoteAgentsTui(replace(_context(preferences_path=path), preference_events=watch))
    write_theme(path, "relay-day")
    async with app.run_test() as pilot:
        await pilot.pause()
        await _until(lambda: app.theme == "relay-day", why="the theme stored during start-up")


async def test_a_following_surface_never_writes_the_theme(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A follower that wrote back could put a theme it read a moment ago over one another pane
    has just chosen: only the pane the owner chose in writes."""
    import remote_agents.adapters.tui.app as app_module
    from remote_agents.adapters.tui.preferences import write_theme
    from remote_agents.application.store_watch import StoreWatch

    path = tmp_path / "preferences.json"
    writes: list[str] = []
    real_write = app_module.write_theme
    monkeypatch.setattr(
        app_module,
        "write_theme",
        lambda where, name: (writes.append(name), real_write(where, name)),
    )
    watch = StoreWatch((path,), interval=0.05)
    app = RemoteAgentsTui(replace(_context(preferences_path=path), preference_events=watch))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _until(lambda: watch._seen is not None, why="the watcher's baseline")
        write_theme(path, "relay-day")
        await _until(lambda: app.theme == "relay-day", why="the follower to take up day")
        assert writes == []


async def test_a_choice_overtaken_by_another_panes_write_converges_on_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two presses in two panes at once: this pane writes day and another's night lands right
    after. The file says night, so this pane must end on night rather than stay on day."""
    import remote_agents.adapters.tui.app as app_module
    from remote_agents.adapters.tui.preferences import write_theme
    from remote_agents.application.store_watch import StoreWatch

    path = tmp_path / "preferences.json"
    real_write = app_module.write_theme

    def overtaken(where, name):
        real_write(where, name)
        write_theme(path, "relay-night" if name == "relay-day" else "relay-day")

    watch = StoreWatch((path,), interval=0.05)
    app = RemoteAgentsTui(replace(_context(preferences_path=path), preference_events=watch))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _until(lambda: watch._seen is not None, why="the watcher's baseline")
        monkeypatch.setattr(app_module, "write_theme", overtaken)
        app.theme = "relay-day"
        monkeypatch.setattr(app_module, "write_theme", real_write)
        await _until(lambda: app.theme == "relay-night", why="the pane to follow the later write")


async def test_the_project_order_row_flips_the_file_and_the_launch_picker(tmp_path: Path) -> None:
    """The order is app state and the list re-sorts on the next draw, so this asserts both:
    what the file now says, and what the projects position draws when it is returned to."""
    from remote_agents.adapters.tui.preferences import (
        ALPHABETICAL,
        PROJECT_ORDER_LABELS,
        PROJECT_ORDER_TITLE,
        read_project_order,
    )

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, PROJECT_ORDER_TITLE)

        assert read_project_order(path) == ALPHABETICAL
        assert PROJECT_ORDER_LABELS[ALPHABETICAL] in _row(app, PROJECT_ORDER_TITLE)
        # The picker's own title is drawn from the same table, so backing out of Settings shows
        # the order the row just chose rather than the one the app started in.
        await pilot.press("escape")
        await pilot.pause()
        assert app._project_order == ALPHABETICAL


async def test_a_preference_row_press_leaves_the_cursor_on_the_order_row_it_pressed(
    tmp_path: Path,
) -> None:
    """DEC-052/DEC-062's hazard, on the two rows that redraw the whole list: a cursor that
    sprang back to row 0 would mean a second Enter changed a different setting."""
    from remote_agents.adapters.tui.preferences import PROJECT_ORDER_TITLE

    path = tmp_path / "preferences.json"
    app = RemoteAgentsTui(_context(preferences_path=path))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await _press_row(app, pilot, PROJECT_ORDER_TITLE)

        choices = app.screen.query_one("#choices", OptionList)
        resting = str(choices.get_option_at_index(choices.highlighted or 0).prompt)
        assert PROJECT_ORDER_TITLE in resting, resting


async def test_a_theme_the_file_refuses_to_remember_says_so_rather_than_claiming_it_stored(
    tmp_path: Path,
) -> None:
    """A host with no preferences path switches exactly like one that has it and forgets
    between runs -- so the *change* is real and only the memory of it failed, which is a
    different sentence from the Claude row's "it is still off"."""
    from remote_agents.adapters.tui.preferences import THEME_LABELS, THEME_TITLE

    app = RemoteAgentsTui(_context(preferences_path=None))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await _press_row(app, pilot, THEME_TITLE)

        assert app.theme == "relay-day"
        said = " ".join(announcements(app))
        assert THEME_LABELS["relay-day"] in said, said
        assert "remember" in said.lower(), said


# --- The Claude limits-source row -------------------------------------------------------------


class FakeLimitsSource:
    """A scripted `ports.limits_source.LimitsSourcePort`.

    `refuse` is the shape that matters: `write_limits_key` declines several files an owner can
    produce by hand, and its contract forbids raising to say so -- so a refusal is
    indistinguishable from success except by reading back, which is the one property this row
    has to get right.
    """

    def __init__(self, value: str = "status-line", *, refuse: bool = False) -> None:
        self.value = value
        self.writes: list[str] = []
        self.refuse = refuse

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        if not self.refuse:
            self.value = value


def _spec(profile: str):
    """The limits switch a vertical declares, by profile id."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    return next(d.limits_source for d in provider_descriptors() if str(d.profile_id) == profile)


#: The capabilities a vertical declares, by the name these tests give them, and the keyword
#: `with_declared_limits` takes for each.
_DECLARED_LIMITS = {
    "claude_limits_source": "claude",
    "cursor_limits_source": "cursor_agent",
    "opencode_limits_source": "opencode",
    "agy_limits_source": "agy",
}


def _wire(backend, name: str, port: object):
    """`backend` with this capability wired: a declared setting into its mapping (ARCH-10),
    anything else as the field of that name."""
    if name in _DECLARED_LIMITS:
        return with_declared_limits(backend, **{_DECLARED_LIMITS[name]: port})
    if name == "claude_remote_control_default":
        return replace(backend, remote_control_defaults=declared_remote_defaults(claude=port))
    if name == "host_remote_control":
        port.spec = CODEX_HOST
        return replace(backend, host_remote_controls=codex_host(port))
    if name == "permission_presets":
        port = _presets(port)
    return replace(backend, **{name: port})


def _presets(port: object) -> PermissionSettings:
    return PermissionSettings(
        port,
        profiles={ProfileId("codex"): tuple(PermissionPreset)},
        names={ProfileId("codex"): "Codex"},
    )


def _with_limits_source(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=with_declared_limits(context.backend, claude=port))


async def test_the_screen_draws_its_rows_in_the_declared_order(tmp_path: Path) -> None:
    """The rows swept from `settings_rows`, so the count is the declaration and not a numeral
    in a docstring that the list grows past. With every declared setting wired, as production
    wires them, the screen holds thirteen rows: the stored default first, the declared limits
    switches after launch permissions in registry order (ARCH-10). None may go missing when a row
    changes its place."""
    from remote_agents.adapters.tui.screens import settings as module

    context = _context(
        preferences_path=tmp_path / "preferences.json",
        claude_default=FakeRemoteControlDefault(),
        host_remote_control=FakeHostRemoteControl(),
    )
    backend = with_declared_limits(
        context.backend,
        claude=FakeLimitsSource(),
        cursor_agent=FakeCursorLimitsSource(),
        opencode=FakeCursorLimitsSource(),
    )
    presets = AsyncMock()
    presets.read.return_value = PermissionPreset.ASK
    backend = replace(backend, permission_presets=_presets(presets))
    app = RemoteAgentsTui(replace(context, backend=backend))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        drawn = [row.id for row in settings_page.rows(app)]

        assert drawn == list(module.settings_rows(backend))
        assert len(drawn) == len(set(drawn)) == 13, "every row needs a stable id of its own"
        assert drawn[0] == "settings:claude-remote-control-default"
        assert drawn[4:7] == [
            "settings:claude-limits-source",
            "settings:opencode-limits-source",
            "settings:cursor-limits-source",
        ]


async def test_the_limits_source_row_reads_the_hop_on_a_default_config(tmp_path: Path) -> None:
    from limits_words import LIMITS_SOURCE_SHORT, LIMITS_SOURCE_TITLE

    context = _with_limits_source(
        _context(preferences_path=tmp_path / "preferences.json"), FakeLimitsSource()
    )
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert _row(app, LIMITS_SOURCE_TITLE) == (
            f"{LIMITS_SOURCE_TITLE} · {LIMITS_SOURCE_SHORT['status-line']}"
        )


async def test_one_press_on_the_limits_source_row_writes_the_api_and_a_second_returns(
    tmp_path: Path,
) -> None:
    from limits_words import LIMITS_SOURCE_SHORT, LIMITS_SOURCE_TITLE

    port = FakeLimitsSource()
    context = _with_limits_source(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, LIMITS_SOURCE_TITLE)
        assert port.writes == ["usage-api"]
        assert LIMITS_SOURCE_SHORT["usage-api"] in _row(app, LIMITS_SOURCE_TITLE)

        await _press_row(app, pilot, LIMITS_SOURCE_TITLE)
        assert port.writes == ["usage-api", "status-line"]
        assert _row(app, LIMITS_SOURCE_TITLE).endswith(LIMITS_SOURCE_SHORT["status-line"])


async def test_a_refused_limits_source_write_reads_as_a_refusal(tmp_path: Path) -> None:
    """The port cannot raise to say it declined, so the row compares the read-back against
    what the press intended -- the same detection the Claude row makes, for the same reason."""
    from limits_words import LIMITS_SOURCE_SHORT, LIMITS_SOURCE_TITLE

    port = FakeLimitsSource(refuse=True)
    context = _with_limits_source(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, LIMITS_SOURCE_TITLE)

        assert port.writes == ["usage-api"]
        assert LIMITS_SOURCE_SHORT["status-line"] in _row(app, LIMITS_SOURCE_TITLE)
        said = " ".join(announcements(app))
        assert LIMITS_SOURCE_TITLE in said, said
        assert "still" in said.lower(), said


async def test_one_handler_serves_every_limits_row_and_each_press_writes_its_own_switch(
    tmp_path: Path,
) -> None:
    """Each declared row, pressed, writes its own switch and no other, through the one
    handler the screen has for them (ARCH-10). Cursor and OpenCode start on, so turning them
    off asks nothing."""
    from remote_agents.adapters.tui.screens.settings import SettingsScreen as Screen

    ports = {
        "claude": FakeLimitsSource(),
        "cursor_agent": FakeCursorLimitsSource("usage-api"),
        "opencode": FakeCursorLimitsSource("usage-api"),
    }
    context = _context(preferences_path=tmp_path / "preferences.json")
    app = RemoteAgentsTui(replace(context, backend=with_declared_limits(context.backend, **ports)))
    handlers = [name for name in vars(Screen) if "limits" in name and name.startswith("advance")]
    assert handlers == ["advance_declared_limits"], handlers
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        for name, title in (
            ("claude", "Claude limits source"),
            ("opencode", "OpenCode limits"),
            ("cursor_agent", "Grok limits"),
        ):
            before = {key: list(port.writes) for key, port in ports.items()}
            await _press_row(app, pilot, title)
            changed = [key for key, port in ports.items() if port.writes != before[key]]
            assert changed == [name], (title, changed)


async def test_a_host_with_no_claude_switch_draws_no_row_for_it(tmp_path: Path) -> None:
    """ARCH-10: the rows are the declared switches composition wired, and it wires every
    declaration -- so an empty mapping is a host with no such switch, which gets no row rather
    than a dead-end one (as Codex has never had a limits row)."""
    from limits_words import LIMITS_SOURCE_TITLE

    context = _with_limits_source(_context(preferences_path=tmp_path / "preferences.json"), None)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert not settings_page.is_drawn(app, LIMITS_SOURCE_TITLE)


def test_the_limits_switches_are_read_as_a_declared_backend_field_not_probed() -> None:
    """Rule 2, asserted on the field rather than left to the architecture sweep: the switches
    are one declared mapping (ARCH-10), and a host that wired none holds an empty one rather
    than an object that never had a `write`."""
    from dataclasses import fields

    from remote_agents.application.backend import Backend

    declared = {field.name for field in fields(Backend)}
    assert "limit_accounts" in declared
    assert not ({"claude_limits_source", "cursor_limits_source"} & declared)
    assert Backend(sessions=object(), projects=object()).limit_accounts == {}


# --- The resume-after-limit row ---------------------------------------------------------------


class FakeResumeSetting:
    """A scripted `ports.resume_setting.ResumeSettingPort`; `refuse` drops the write silently."""

    def __init__(self, value: bool = True, *, refuse: bool = False) -> None:
        self.value = value
        self.writes: list[bool] = []
        self.refuse = refuse

    async def read(self) -> bool:
        return self.value

    async def write(self, value: bool) -> None:
        self.writes.append(value)
        if not self.refuse:
            self.value = value


def _with_resume(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=replace(context.backend, resume_after_limit=port))


async def test_the_resume_row_reads_on_by_default_and_a_press_flips_and_returns(
    tmp_path: Path,
) -> None:
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE

    port = FakeResumeSetting()
    context = _with_resume(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert _row(app, RESUME_TITLE) == f"{RESUME_TITLE} · {RESUME_LABELS[True]}"

        await _press_row(app, pilot, RESUME_TITLE)
        assert port.writes == [False]
        assert _row(app, RESUME_TITLE) == f"{RESUME_TITLE} · {RESUME_LABELS[False]}"

        await _press_row(app, pilot, RESUME_TITLE)
        assert port.writes == [False, True]
        assert _row(app, RESUME_TITLE).endswith(RESUME_LABELS[True])


async def test_a_refused_resume_write_reads_as_a_refusal(tmp_path: Path) -> None:
    from remote_agents.application.resume_setting import RESUME_LABELS, RESUME_TITLE

    port = FakeResumeSetting(refuse=True)
    context = _with_resume(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, RESUME_TITLE)

        assert port.writes == [False]
        assert _row(app, RESUME_TITLE).endswith(RESUME_LABELS[True])
        said = " ".join(announcements(app))
        assert RESUME_TITLE in said and "still" in said.lower(), said


async def test_an_unwired_resume_row_says_unavailable_and_its_press_does_nothing(
    tmp_path: Path,
) -> None:
    from remote_agents.application.remote_control_default import UNAVAILABLE
    from remote_agents.application.resume_setting import RESUME_TITLE

    context = _with_resume(_context(preferences_path=tmp_path / "preferences.json"), None)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert _row(app, RESUME_TITLE).endswith(UNAVAILABLE)
        await _press_row(app, pilot, RESUME_TITLE)
        assert _row(app, RESUME_TITLE).endswith(UNAVAILABLE)


def test_the_resume_switch_is_a_declared_backend_field() -> None:
    from dataclasses import fields

    from remote_agents.application.backend import Backend

    assert "resume_after_limit" in {field.name for field in fields(Backend)}
    assert Backend(sessions=object(), projects=object()).resume_after_limit is None


# --- The Grok limits row ----------------------------------------------------------------------


class FakeCursorLimitsSource:
    """A scripted `ports.limits_source.LimitsSourcePort` for Cursor's switch."""

    def __init__(self, value: str = "off", *, refuse: bool = False) -> None:
        self.value = value
        self.writes: list[str] = []
        self.refuse = refuse

    async def read(self) -> str:
        return self.value

    async def write(self, value: str) -> None:
        self.writes.append(value)
        if not self.refuse:
            self.value = value


def _with_cursor_limits(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=with_declared_limits(context.backend, cursor_agent=port))


def _cursor_app(tmp_path: Path, port: object | None) -> RemoteAgentsTui:
    context = _context(preferences_path=tmp_path / "preferences.json")
    return RemoteAgentsTui(_with_cursor_limits(context, port))


async def test_the_cursor_limits_row_reads_off_on_a_default_config(tmp_path: Path) -> None:
    from limits_words import CURSOR_LIMITS_SOURCE_SHORT, CURSOR_LIMITS_SOURCE_TITLE

    app = _cursor_app(tmp_path, FakeCursorLimitsSource())
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert _row(app, CURSOR_LIMITS_SOURCE_TITLE) == (
            f"{CURSOR_LIMITS_SOURCE_TITLE} · {CURSOR_LIMITS_SOURCE_SHORT['off']}"
        )


async def test_turning_cursor_limits_on_is_one_press_that_writes_usage_api_once(
    tmp_path: Path,
) -> None:
    """Enter on the row, as the owner presses it: no question comes up (DEC-169), the value
    is written once, and the redrawn row carries the label that names the read and the call."""
    from limits_words import CURSOR_LIMITS_SOURCE_SHORT, CURSOR_LIMITS_SOURCE_TITLE

    port = FakeCursorLimitsSource()
    app = _cursor_app(tmp_path, port)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, CURSOR_LIMITS_SOURCE_TITLE)

        assert isinstance(app.screen, SettingsScreen), "on is one press, with no question"
        assert port.writes == ["usage-api"]
        assert _row(app, CURSOR_LIMITS_SOURCE_TITLE) == (
            f"{CURSOR_LIMITS_SOURCE_TITLE} · {CURSOR_LIMITS_SOURCE_SHORT['usage-api']}"
        )
        assert CURSOR_LIMITS_SOURCE_TITLE in status(app)


async def test_turning_cursor_limits_off_asks_nothing(tmp_path: Path) -> None:
    from limits_words import CURSOR_LIMITS_SOURCE_SHORT, CURSOR_LIMITS_SOURCE_TITLE

    port = FakeCursorLimitsSource("usage-api")
    app = _cursor_app(tmp_path, port)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, CURSOR_LIMITS_SOURCE_TITLE)

        assert isinstance(app.screen, SettingsScreen), "off is one press, with no question"
        assert port.writes == ["off"]
        assert _row(app, CURSOR_LIMITS_SOURCE_TITLE).endswith(CURSOR_LIMITS_SOURCE_SHORT["off"])


async def test_a_refused_cursor_limits_write_reads_as_a_refusal(tmp_path: Path) -> None:
    from limits_words import CURSOR_LIMITS_SOURCE_SHORT, CURSOR_LIMITS_SOURCE_TITLE

    port = FakeCursorLimitsSource("usage-api", refuse=True)
    app = _cursor_app(tmp_path, port)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, CURSOR_LIMITS_SOURCE_TITLE)

        assert port.writes == ["off"]
        assert CURSOR_LIMITS_SOURCE_SHORT["usage-api"] in _row(app, CURSOR_LIMITS_SOURCE_TITLE)
        said = " ".join(announcements(app))
        assert CURSOR_LIMITS_SOURCE_TITLE in said and "still" in said.lower(), said


async def test_a_host_with_no_cursor_switch_draws_no_row_for_it(tmp_path: Path) -> None:
    from limits_words import CURSOR_LIMITS_SOURCE_TITLE

    app = _cursor_app(tmp_path, None)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert not settings_page.is_drawn(app, CURSOR_LIMITS_SOURCE_TITLE)


def test_the_cursor_limits_words_cover_exactly_the_config_s_closed_set() -> None:
    from limits_words import CURSOR_LIMITS_SOURCE_LABELS, next_cursor_limits_source

    from remote_agents.config import CURSOR_LIMITS_SOURCES, DEFAULT_CURSOR_LIMITS_SOURCE

    assert set(CURSOR_LIMITS_SOURCE_LABELS) == set(CURSOR_LIMITS_SOURCES)
    assert next_cursor_limits_source("off") == "usage-api"
    assert next_cursor_limits_source("usage-api") == "off"
    assert next_cursor_limits_source("carrier-pigeon") == DEFAULT_CURSOR_LIMITS_SOURCE
    on = CURSOR_LIMITS_SOURCE_LABELS["usage-api"]
    assert "login" in on and "calls Cursor" in on, "the on label says what on costs"


# --- The OpenCode limits row ------------------------------------------------------------------


def _with_opencode_limits(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=with_declared_limits(context.backend, opencode=port))


def _opencode_app(tmp_path: Path, port: object | None) -> RemoteAgentsTui:
    context = _context(preferences_path=tmp_path / "preferences.json")
    return RemoteAgentsTui(_with_opencode_limits(context, port))


async def test_turning_opencode_limits_on_is_one_press_that_writes_usage_api_once(
    tmp_path: Path,
) -> None:
    from limits_words import OPENCODE_LIMITS_SOURCE_SHORT, OPENCODE_LIMITS_SOURCE_TITLE

    port = FakeCursorLimitsSource()
    app = _opencode_app(tmp_path, port)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert _row(app, OPENCODE_LIMITS_SOURCE_TITLE).endswith(OPENCODE_LIMITS_SOURCE_SHORT["off"])

        await _press_row(app, pilot, OPENCODE_LIMITS_SOURCE_TITLE)

        assert isinstance(app.screen, SettingsScreen), "on is one press, with no question"
        assert port.writes == ["usage-api"]
        assert _row(app, OPENCODE_LIMITS_SOURCE_TITLE).endswith(
            OPENCODE_LIMITS_SOURCE_SHORT["usage-api"]
        )


async def test_turning_opencode_limits_off_asks_nothing(tmp_path: Path) -> None:
    from limits_words import OPENCODE_LIMITS_SOURCE_SHORT, OPENCODE_LIMITS_SOURCE_TITLE

    port = FakeCursorLimitsSource("usage-api")
    app = _opencode_app(tmp_path, port)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        await _press_row(app, pilot, OPENCODE_LIMITS_SOURCE_TITLE)
        assert isinstance(app.screen, SettingsScreen)
        assert port.writes == ["off"]
        assert _row(app, OPENCODE_LIMITS_SOURCE_TITLE).endswith(OPENCODE_LIMITS_SOURCE_SHORT["off"])


def test_the_opencode_limits_words_cover_the_closed_set() -> None:
    from limits_words import OPENCODE_LIMITS_SOURCE_LABELS, next_opencode_limits_source

    from remote_agents.config import DEFAULT_OPENCODE_LIMITS_SOURCE, OPENCODE_LIMITS_SOURCES

    assert set(OPENCODE_LIMITS_SOURCE_LABELS) == set(OPENCODE_LIMITS_SOURCES)
    assert next_opencode_limits_source("off") == "usage-api"
    assert next_opencode_limits_source("usage-api") == "off"
    assert next_opencode_limits_source("carrier-pigeon") == DEFAULT_OPENCODE_LIMITS_SOURCE


# --- The auto-rollover row --------------------------------------------------------------------


def _with_rollover(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=replace(context.backend, auto_rollover=port))


async def test_the_rollover_row_reads_off_by_default_and_a_press_flips_and_returns(
    tmp_path: Path,
) -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE

    port = FakeResumeSetting(False)
    context = _with_rollover(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert _row(app, ROLLOVER_TITLE) == f"{ROLLOVER_TITLE} · {ROLLOVER_LABELS[False]}"

        await _press_row(app, pilot, ROLLOVER_TITLE)
        assert port.writes == [True]
        assert _row(app, ROLLOVER_TITLE) == f"{ROLLOVER_TITLE} · {ROLLOVER_LABELS[True]}"

        await _press_row(app, pilot, ROLLOVER_TITLE)
        assert port.writes == [True, False]
        assert _row(app, ROLLOVER_TITLE).endswith(ROLLOVER_LABELS[False])


async def test_the_rollover_row_flips_the_stored_value_in_the_config_file(tmp_path: Path) -> None:
    """Through the real writer: the press lands in `config.toml`, not only in a fake."""
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE
    from remote_agents.composition.limits_source import ConfigRolloverSetting
    from remote_agents.config import read_auto_rollover

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    context = _with_rollover(
        _context(preferences_path=tmp_path / "preferences.json"), ConfigRolloverSetting(config)
    )
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, ROLLOVER_TITLE)
        assert read_auto_rollover(config) is True
        assert _row(app, ROLLOVER_TITLE).endswith(ROLLOVER_LABELS[True])

        await _press_row(app, pilot, ROLLOVER_TITLE)
        assert read_auto_rollover(config) is False


async def test_a_refused_rollover_write_reads_as_a_refusal(tmp_path: Path) -> None:
    from remote_agents.application.rollover_setting import ROLLOVER_LABELS, ROLLOVER_TITLE

    port = FakeResumeSetting(False, refuse=True)
    context = _with_rollover(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, ROLLOVER_TITLE)

        assert port.writes == [True]
        assert _row(app, ROLLOVER_TITLE).endswith(ROLLOVER_LABELS[False])
        said = " ".join(announcements(app))
        assert ROLLOVER_TITLE in said and "still" in said.lower(), said


async def test_an_unwired_rollover_row_says_unavailable_and_its_press_does_nothing(
    tmp_path: Path,
) -> None:
    from remote_agents.application.remote_control_default import UNAVAILABLE
    from remote_agents.application.rollover_setting import ROLLOVER_TITLE

    context = _with_rollover(_context(preferences_path=tmp_path / "preferences.json"), None)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert _row(app, ROLLOVER_TITLE).endswith(UNAVAILABLE)
        await _press_row(app, pilot, ROLLOVER_TITLE)
        assert _row(app, ROLLOVER_TITLE).endswith(UNAVAILABLE)


def test_the_rollover_switch_is_a_declared_backend_field() -> None:
    from dataclasses import fields

    from remote_agents.application.backend import Backend

    assert "auto_rollover" in {field.name for field in fields(Backend)}
    assert Backend(sessions=object(), projects=object()).auto_rollover is None


# --- The restart-resume row --------------------------------------------------------------------


def _with_restart_resume(context: TuiContext, port: object | None) -> TuiContext:
    return replace(context, backend=replace(context.backend, resume_interrupted=port))


async def test_the_restart_resume_row_reads_on_by_default_and_a_press_flips_and_returns(
    tmp_path: Path,
) -> None:
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )

    port = FakeResumeSetting(True)
    context = _with_restart_resume(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        title = RESTART_RESUME_TITLE
        assert _row(app, title) == f"{title} · {RESTART_RESUME_LABELS[True]}"

        await _press_row(app, pilot, title)
        assert port.writes == [False]
        assert _row(app, title) == f"{title} · {RESTART_RESUME_LABELS[False]}"

        await _press_row(app, pilot, title)
        assert port.writes == [False, True]
        assert _row(app, title).endswith(RESTART_RESUME_LABELS[True])


async def test_the_restart_resume_row_writes_resume_interrupted_to_the_config_file(
    tmp_path: Path,
) -> None:
    """Through the real writer: a fresh config draws on, and one press stores `false`."""
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )
    from remote_agents.composition.limits_source import ConfigRestartResumeSetting
    from remote_agents.config import read_resume_interrupted

    config = tmp_path / "config.toml"
    config.write_text('[paths]\ndev_root = "/tmp"\n\n[limits]\nmax_label_length = 40\n')
    context = _with_restart_resume(
        _context(preferences_path=tmp_path / "preferences.json"),
        ConfigRestartResumeSetting(config),
    )
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert _row(app, RESTART_RESUME_TITLE).endswith(RESTART_RESUME_LABELS[True])

        await _press_row(app, pilot, RESTART_RESUME_TITLE)
        assert read_resume_interrupted(config) is False
        assert "resume_interrupted = false" in config.read_text(encoding="utf-8")
        assert _row(app, RESTART_RESUME_TITLE).endswith(RESTART_RESUME_LABELS[False])

        await _press_row(app, pilot, RESTART_RESUME_TITLE)
        assert read_resume_interrupted(config) is True


async def test_a_refused_restart_resume_write_reads_as_a_refusal(tmp_path: Path) -> None:
    from remote_agents.application.restart_resume_setting import (
        RESTART_RESUME_LABELS,
        RESTART_RESUME_TITLE,
    )

    port = FakeResumeSetting(True, refuse=True)
    context = _with_restart_resume(_context(preferences_path=tmp_path / "preferences.json"), port)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        await _press_row(app, pilot, RESTART_RESUME_TITLE)

        assert port.writes == [False]
        assert _row(app, RESTART_RESUME_TITLE).endswith(RESTART_RESUME_LABELS[True])
        said = " ".join(announcements(app))
        assert RESTART_RESUME_TITLE in said and "still" in said.lower(), said


async def test_an_unwired_restart_resume_row_says_unavailable_and_its_press_does_nothing(
    tmp_path: Path,
) -> None:
    from remote_agents.application.remote_control_default import UNAVAILABLE
    from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE

    context = _with_restart_resume(_context(preferences_path=tmp_path / "preferences.json"), None)
    app = RemoteAgentsTui(context)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)

        assert _row(app, RESTART_RESUME_TITLE).endswith(UNAVAILABLE)
        await _press_row(app, pilot, RESTART_RESUME_TITLE)
        assert _row(app, RESTART_RESUME_TITLE).endswith(UNAVAILABLE)


def test_the_restart_resume_switch_is_a_declared_backend_field() -> None:
    from dataclasses import fields

    from remote_agents.application.backend import Backend

    assert "resume_interrupted" in {field.name for field in fields(Backend)}
    assert Backend(sessions=object(), projects=object()).resume_interrupted is None


# --- Five sections, one line for each row ------------------------------------------------


_HEADINGS = [
    "REMOTE CONTROL",
    "LAUNCH PERMISSIONS",
    "MODEL AND EFFORT",
    "USAGE LIMITS",
    "RECOVERY",
    "THIS TERMINAL",
]


def _full_app(tmp_path: Path) -> RemoteAgentsTui:
    """A host with a row of every kind."""
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.model_defaults import ModelDefaultSettings

    context = _context(
        preferences_path=tmp_path / "preferences.json",
        claude_default=FakeRemoteControlDefault(RemoteControlDefault.ON),
        host_remote_control=FakeHostRemoteControl(HostConnection.DISABLED),
    )
    backend = with_declared_limits(
        context.backend,
        claude=FakeLimitsSource(),
        cursor_agent=FakeCursorLimitsSource(),
        opencode=FakeCursorLimitsSource(),
    )
    presets = AsyncMock()
    presets.read.return_value = PermissionPreset.ASK
    models = ModelDefaultSettings(
        _ModelDefaultsPort(),
        declarations={
            d.profile_id: d.model_defaults
            for d in provider_descriptors()
            if d.model_defaults is not None
        },
        names={d.profile_id: d.name for d in provider_descriptors()},
    )
    return RemoteAgentsTui(
        replace(
            context,
            backend=replace(backend, permission_presets=_presets(presets), model_defaults=models),
        )
    )


async def test_every_row_is_one_line_under_its_heading(tmp_path: Path) -> None:
    app = _full_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        drawn = settings_page.sections(app)

        assert [heading for heading, _rows in drawn] == _HEADINGS
        assert [[row.title for row in rows] for _heading, rows in drawn] == [
            ["Claude · new sessions", "Codex · this computer", "OpenCode · this computer"],
            ["Codex"],
            [
                "Claude model",
                "Codex model",
                "OpenCode model",
                "Grok model",
                "Pi model",
                "Antigravity model",
                "Claude effort",
                "Codex effort",
                "OpenCode effort",
                "Grok effort",
                "Pi effort",
                "Antigravity effort",
            ],
            ["Claude", "OpenCode", "Grok", "Early reset notice"],
            ["Resume after a limit lifts", "Resume after restart", "Roll over on handoff"],
            ["Theme", "Project order"],
        ]
        for _heading, rows in drawn:
            for row in rows:
                assert "\n" not in row.text, "what a press costs is the strip's, not the row's"
                assert "Enter sets" not in row.text and "A press sets" not in row.text
        starts = {
            row.text.index(row.word, len(row.title)) for _heading, rows in drawn for row in rows
        }
        assert len(starts) == 1, "the values are not in one column"


async def test_the_cursor_steps_over_every_heading_both_ways(tmp_path: Path) -> None:
    app = _full_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        order = [row.id for row in settings_page.rows(app)]
        assert settings_page.highlighted(app) == order[0], "the cursor opens on the first row"
        for key, wanted in (("down", order[1:]), ("up", order[-2::-1])):
            for row in wanted:
                await pilot.press(key)
                assert settings_page.highlighted(app) == row
        await pilot.press("end")
        assert settings_page.highlighted(app) == order[-1]
        await pilot.press("home")
        assert settings_page.highlighted(app) == order[0]
        assert app.screen.query_one("#choices", OptionList).scroll_offset.y == 0, (
            "the first heading is off the screen while its first row is under the cursor"
        )


async def test_a_heading_answers_neither_a_click_nor_enter(tmp_path: Path) -> None:
    app = _full_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        before = settings_page.drawn(app)
        app.screen.choose = AsyncMock()
        choices = app.screen.query_one("#choices", OptionList)
        lines = [choices.render_line(y).text for y in range(choices.size.height)]
        for heading in _HEADINGS[:2]:
            at = next(y for y, line in enumerate(lines) if heading in line)
            await pilot.click("#choices", offset=(5, at + choices.gutter.top))
            await pilot.pause()
        app.screen.choose.assert_not_awaited()
        assert settings_page.highlighted(app) == settings_page.rows(app)[0].id
        assert settings_page.drawn(app) == before


async def test_a_heading_is_as_readable_as_a_row(tmp_path: Path) -> None:
    """A disabled option is muted by default, which is how this surface says "nothing here"."""
    app = _full_app(tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        colours = {
            segment.text.strip(): segment.style.color
            for y in range(choices.size.height)
            for segment in choices.render_line(y)
            if segment.text.strip()
        }
        row = next(colours[text] for text in colours if text.startswith("Codex · this"))
        for heading in _HEADINGS[:2]:
            assert colours[heading] == row


async def test_a_section_with_nothing_wired_says_so(tmp_path: Path) -> None:
    app = RemoteAgentsTui(_context(preferences_path=tmp_path / "preferences.json"))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        headings = {row.title: row.word for row in settings_page.drawn(app) if not row.enabled}
        assert headings["LAUNCH PERMISSIONS"] == "unavailable"
        assert headings["USAGE LIMITS"] == "USAGE LIMITS", "its rows say what they hold"


async def test_a_narrow_pane_shortens_the_title_and_keeps_the_value(tmp_path: Path) -> None:
    app = _full_app(tmp_path)
    async with app.run_test(size=(36, 40)) as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        lines = [choices.render_line(y).text for y in range(choices.size.height)]
        assert any("Ask me" in line for line in lines)
        assert any("Codex · th" in line and "…  off" in line for line in lines), lines
        await pilot.resize_terminal(100, 40)
        await pilot.pause()
        assert settings_page.row(app, CODEX_HOST.title).title == "Codex · this computer"
