"""The host-level Codex Remote Control, as the terminal surface renders and drives it.

Its subject is the **machine**, not a session, which is the whole reason it lives on the
limits pane rather than on a session detail: the limits pane is the one region in this
surface that already describes the host rather than a row. Everything a session's Remote
Control needed — a record, a policy read against that record, a cursor resting on the right
row — is absent here by construction, and DEC-052 is satisfied for the same reason: there is
no row this key acts on, so there is no row it can act on by mistake.

What this file pins, in the order the owner meets it:

* **The line says which of six readings this host is in, and says the two failures
  differently.** `ERRORED` and `UNREACHABLE` are different facts — the daemon answered and
  reported its own connection broken, versus this project never having reached `codex` at
  all — and a render that spelled them alike left an owner pressing a button that could
  never explain itself. That is asserted as a *distinctness* property across all six rather
  than as six string equalities, so collapsing any pair fails here rather than in a review.
* **`None` renders "unavailable"** (DEC-009/DEC-061): a host that wired no host toggle has
  declared an absence, and the pane says so rather than hiding the line or crashing.
* **The key raises the confirmation from a posted screen message** (DEC-025 as DEC-068
  extends it). The proof is behavioural rather than structural: a binding that awaited the
  modal inline would suspend the App's pump, and the assertions below drive the real
  surface through the modal and out the other side, which is exactly what a deadlocked app
  cannot do.
* **Confirming issues one command with a fresh idempotency key, under the busy guard, and
  the answer redraws the line.** The fresh key is asserted by toggling twice against a fake
  that refuses a repeat: a reused key would make the second press unretryable, which is the
  cost `HostRemoteControlService.set_state` documents burning on a failed attempt.
* **Every direction word on screen comes from `application/`.** Asserted against
  `HOST_REMOTE_CONTROL_LABELS` and `HostRemoteControlSpec.title` rather than against string
  literals, so a surface that re-spelled either would fail here rather than drift quietly
  (DEC-007's reason for the shared table).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime

import pytest
import segno
from backends import (
    CODEX_HOST,
    FakeHostPairingService,
    FakeHostRemoteControl,
    SessionUseCaseDouble,
    backend_for,
    codex_host,
    declared_remote_defaults,
    fake_pairing_reading,
)
from rich.style import Style
from rich.text import Text
from textual.app import App
from textual.widgets import OptionList, Static
from tui_feedback import announcements
from tui_feedback import status as _status

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens import settings as settings_screen
from remote_agents.adapters.tui.screens.confirm import (
    ALL_CONFIRMS,
    ConfirmScreen,
    HostPairingCodeModal,
    HostRemoteControlDirectionModal,
    OpenCodePairingActionModal,
    OpenCodePairingLinkModal,
)
from remote_agents.adapters.tui.screens.dashboard import (
    HOST_REMOTE_CONTROL_KEY,
    SETTINGS_KEY,
    DashboardScreen,
    LimitsPaneScreen,
    host_remote_control_line,
)
from remote_agents.application import host_remote_control as host_remote_control_module
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS,
    OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE,
    OPENCODE_PAIRING_GRANT_NOTE,
    OPENCODE_PAIRING_LOCAL_ONLY_NOTE,
    OPENCODE_PAIRING_SCAN_NOTE,
    OPENCODE_PAIRING_SCOPE,
    OPENCODE_PAIRING_START_CONSEQUENCE,
    OPENCODE_PAIRING_STATE_NOTES,
    OPENCODE_PAIRING_TITLE,
    PairingAction,
    PairingImpact,
    opencode_pairing_action_label,
    opencode_pairing_actions,
    opencode_pairing_line,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.domain.models import (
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
    RemoteControlState,
)
from remote_agents.ports.host_pairing import (
    PairingLink,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
)

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")


@pytest.fixture
def remote_qualified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_remote_control_module, "REMOTE_EXPOSURE_QUALIFIED", True)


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


def _context(host_remote_control: object | None = None) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher((_record(),)),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            host_remote_controls=codex_host(host_remote_control),
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


def _header_words(app: RemoteAgentsTui) -> dict[str, str]:
    """The Remote Control words the dashboard's header drew (R15), by provider.

    The header reads `<counts>   Remote Control  claude <word> · codex <word>`; the title goes
    first where the line is too narrow for it, so it is found by the providers, not the title.
    """
    text = _status(app)
    match = re.search(r"(?:Remote Control\s+)?(?:claude (.+?) · )?codex (.+?)\s*$", text)
    assert match, f"no Remote Control words in the header: {text!r}"
    return {"claude": match.group(1), "codex": match.group(2)}


def _host_row(app: RemoteAgentsTui) -> str:
    """The host reading as the dashboard header drew it, in the line's own wording."""
    return f"{CODEX_HOST.title} · {_header_words(app)['codex']}"


def _limit_pane_lines(app: RemoteAgentsTui) -> list[str]:
    pane = app.screen.query_one("#limits-pane", OptionList)
    return [str(pane.get_option_at_index(index).prompt) for index in range(pane.option_count)]


# --- The render -----------------------------------------------------------------------


def test_the_line_names_the_fact_from_the_application_s_own_title() -> None:
    line = host_remote_control_line(
        HostRemoteControlStatus.observed(HostConnection.DISABLED, server_name=None),
        CODEX_HOST.title,
    )
    assert line.startswith(CODEX_HOST.title)
    assert line == f"{CODEX_HOST.title} · off"


def test_an_absent_capability_renders_unavailable_rather_than_nothing() -> None:
    """DEC-009/DEC-061: a declared absence is a reading, and the pane states it."""
    assert host_remote_control_line(None, CODEX_HOST.title) == f"{CODEX_HOST.title} · unavailable"


@pytest.mark.parametrize("connection", list(HostConnection), ids=lambda c: c.value)
def test_every_connection_renders_a_line_that_says_something(connection: HostConnection) -> None:
    status = HostRemoteControlStatus.observed(connection, server_name=None)
    line = host_remote_control_line(status, CODEX_HOST.title)
    assert line.startswith(f"{CODEX_HOST.title} · ")
    assert line.removeprefix(f"{CODEX_HOST.title} · ").strip()


def test_no_two_connections_render_alike() -> None:
    """Six facts, six renders — asserted as distinctness rather than as six literals.

    A per-value equality test passes for a table where two entries were made identical on
    purpose; this fails. `ERRORED` and `UNREACHABLE` are the pair that has actually been
    conflated in this project, and the assertion below names them so a failure says which
    distinction was lost rather than only that one was.
    """
    rendered = {
        connection: host_remote_control_line(
            HostRemoteControlStatus.observed(connection, server_name=None), CODEX_HOST.title
        )
        for connection in HostConnection
    }
    assert len(set(rendered.values())) == len(HostConnection), (
        f"two connections render the same line: {rendered}"
    )
    assert rendered[HostConnection.ERRORED] != rendered[HostConnection.UNREACHABLE]


def test_a_stopped_daemon_is_not_reported_as_off() -> None:
    """`DAEMON_ABSENT`'s own docstring: "off" is the direction of wrongness that matters.

    The persisted enrollment outlives the process that serves it, so a host whose daemon is
    merely down is one start away from being reachable — and "off" is the word an owner acts
    on by not acting.
    """
    absent = host_remote_control_line(
        HostRemoteControlStatus.observed(HostConnection.DAEMON_ABSENT, server_name=None),
        CODEX_HOST.title,
    )
    off = host_remote_control_line(
        HostRemoteControlStatus.observed(HostConnection.DISABLED, server_name=None),
        CODEX_HOST.title,
    )
    assert absent != off
    assert not absent.endswith("· off")


async def test_the_dashboard_header_draws_the_line() -> None:
    app = RemoteAgentsTui(_context(FakeHostRemoteControl(HostConnection.DISABLED)))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert isinstance(app.screen, DashboardScreen)
        assert _host_row(app) == f"{CODEX_HOST.title} · off"


async def test_the_console_limits_pane_no_longer_draws_the_line() -> None:
    """R15: the words live in the header and the console bar, not in the limits pane."""
    app = RemoteAgentsTui(_context(FakeHostRemoteControl(HostConnection.CONNECTED)))
    async with app.run_test() as pilot:
        await app.push_screen(LimitsPaneScreen())
        await pilot.pause()
        assert not any("Remote Control" in line for line in _limit_pane_lines(app))


async def test_a_host_that_declares_no_switch_draws_no_word_for_one() -> None:
    app = RemoteAgentsTui(_context(None))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _status(app).strip() == "● 1 running"


async def test_the_header_is_redrawn_by_the_reload_the_timer_drives() -> None:
    """The pane's own reload re-reads the host, so the words ride the existing cadence.

    Asserted against `_reload_limits` rather than by waiting out the interval: Textual's
    pilot has no clock to advance. What is worth pinning is that the method the timer calls
    re-reads the host and redraws the header -- and that the interval is the sixty-second one.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        assert _host_row(app).endswith("· off")
        control.connection = HostConnection.CONNECTED
        await app.screen._reload_limits()
        await pilot.pause()
        assert _host_row(app).endswith("· on")
    assert LimitsPaneScreen._LIMITS_AUTO_REFRESH == 60.0


# --- The key and the confirmation -----------------------------------------------------
#
# **Two shapes here, and the split is deliberate.** A confirmation raised from a screen
# handler suspends that screen's pump until it is answered -- that is the property DEC-025
# rests on, not a defect -- and `Pilot.press` finishes by waiting for the screen it
# snapshotted to drain its queue. So a test that presses the key and then waits on the
# suspended screen is waiting for the thing under test to stop being true.
#
# The behavioural cases therefore drive the Settings Codex row's press,
# `press_host_remote_control`, as a task of the test's own, exactly as
# `test_tui_force_stop.py`'s `_open_the_confirm` does, and answer any chooser with keys. The
# dashboard's `h` key no longer acts (DEC-169): it opens Settings on that row, which says what
# each direction costs before the press. A task of the test's own runs on the test's task, so
# it cannot observe which pump a real keypress arrives on, which is precisely the seam DEC-068
# was written about. `test_the_real_key_leaves_the_surface_answering` is what covers that, by
# pressing the real key and requiring the app to still answer.


def _shown(app: RemoteAgentsTui, kind: type) -> bool:
    """Whether a `kind` is on top and drawn. A screen is on the stack before its widgets exist."""
    return isinstance(app.screen, kind) and app.screen.is_mounted


async def _until(condition, *, timeout: float = 5.0, why: str = "") -> None:
    """Wait for a condition without waiting on a message pump that is suspended by design."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() > deadline:
            raise AssertionError(f"timed out after {timeout}s waiting for {why}")
        await asyncio.sleep(0.01)


async def _asking(app: RemoteAgentsTui, pilot) -> asyncio.Task[None]:
    """Open Settings if it is not open, start the Codex row's press and hand back its task,
    as Enter on the row would."""
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    if not isinstance(app.screen, SettingsScreen):
        await app.show_settings()
        await _settle(app, pilot)
    screen = app.screen
    assert isinstance(screen, SettingsScreen)
    task = asyncio.create_task(screen.press_host_remote_control(ProfileId("codex")))
    await pilot.pause()
    return task


async def _answered(task: asyncio.Task[None]) -> None:
    """Join the suspended caller, bounded so a question that never resolves fails."""
    await asyncio.wait_for(task, timeout=5)


async def _release_any_question(app: RemoteAgentsTui) -> None:
    """Answer whatever confirmation is still open, so teardown can finish.

    Only ever reached where a test has already decided no question should have been asked.
    **Answered rather than popped**: `ask_to_confirm` is suspended on `push_screen_wait`,
    which resolves on the modal's result, so popping it leaves that caller waiting forever --
    and the caller is on a message pump `run_test`'s teardown waits for. The file would then
    stop rather than fail, which is a worse outcome than the defect it was trying to report.
    """
    while len(app.screen_stack) > 1 and isinstance(app.screen, ConfirmScreen):
        app.screen._answer(False)
        await asyncio.sleep(0)


async def _press_expecting_no_question(app: RemoteAgentsTui, pilot) -> None:
    """Press the key where nothing should be asked, bounded either way.

    `Pilot.press` ends by waiting for the screen it snapshotted to drain its queue, and a
    screen that has (wrongly) raised a confirmation is suspended inside that queue -- so the
    press would sit there for Textual's own thirty-second timeout and the teardown would then
    hang on the unanswered question. Bounded here, and released in the `finally`, so "a
    question was asked when none should have been" fails in seconds.
    """
    press = asyncio.create_task(pilot.press(HOST_REMOTE_CONTROL_KEY))
    try:
        await asyncio.wait_for(asyncio.shield(press), timeout=5)
    except TimeoutError:
        pass
    finally:
        if not press.done():
            press.cancel()
        await _release_any_question(app)


async def _act(app: RemoteAgentsTui, pilot) -> None:
    """One whole press of the Codex row: it acts in the one open direction (DEC-169, OD-19)."""
    await _answered(await _asking(app, pilot))
    await pilot.pause()


def _is_settings(app: RemoteAgentsTui) -> bool:
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    return isinstance(app.screen, SettingsScreen)


def _set_calls(control: FakeHostRemoteControl) -> list[str]:
    return [call for call in control.calls if call.startswith("set_state")]


async def test_one_press_acts_in_the_one_open_direction() -> None:
    """DISABLED opens exactly one direction, and one press asserts it: nothing is asked."""
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _act(app, pilot)
        assert _set_calls(control) == ["set_state:active"], control.calls
        assert _is_settings(app), "no question was put in front of it"
        firsts = [row.splitlines()[0] for row in _settings_rows(app)]
        assert f"{CODEX_HOST.title} · on" in firsts, firsts


async def test_the_real_key_leaves_the_surface_answering() -> None:
    """DEC-068's own property: the key does its work **and leaves the app alive**.

    Every other case in this file drives the row's press as a task, which runs on the test's
    task and therefore cannot see which pump the real key arrives on. Textual dispatches a
    screen's binding from `App._on_key` -> `run_action`, so an action body that awaited the
    work would suspend the App's message-pump task. So this presses the real key, waits for
    Settings, and then asks the app to answer another key; bounded waits fail rather than
    hang, and the `finally` releases anything left open.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        pressing = asyncio.create_task(pilot.press(HOST_REMOTE_CONTROL_KEY))
        answering: asyncio.Task[None] | None = None
        try:
            await _until(lambda: _is_settings(app), why="the key to open Settings")
            answering = asyncio.create_task(pilot.press("escape"))
            await asyncio.wait_for(asyncio.gather(pressing, answering), timeout=10)
            assert isinstance(app.screen, DashboardScreen)
            assert not _set_calls(control), "the key opens the row; it does not act"
        finally:
            for task in (pressing, answering):
                if task is not None and not task.done():
                    task.cancel()
            await _release_any_question(app)


@pytest.mark.parametrize(
    ("connection", "offered"),
    [
        (HostConnection.DISABLED, (RemoteControlState.ACTIVE,)),
        (HostConnection.CONNECTED, (RemoteControlState.INACTIVE,)),
    ],
    ids=lambda value: getattr(value, "value", None),
)
async def test_the_key_opens_the_row_that_says_what_the_press_costs(connection, offered) -> None:
    """The dashboard has no room for the warning, so the key acts on nothing there: it opens
    Settings with the cursor on the Codex row, whose lines say what each direction costs, and
    the press is made there (DEC-169)."""
    control = FakeHostRemoteControl(connection)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press(HOST_REMOTE_CONTROL_KEY)
        await _settle(app, pilot)
        assert _is_settings(app)
        choices = app.screen.query_one("#choices", OptionList)
        assert choices.highlighted is not None
        row = str(choices.get_option_at_index(choices.highlighted).prompt)
        assert row.startswith(CODEX_HOST.title), row
        for direction in offered:
            assert CODEX_HOST.cautions[direction] in row, row
        assert not _set_calls(control), "opening the row acts on nothing"

        await pilot.press("enter")
        await _settle(app, pilot)
        assert len(_set_calls(control)) == 1, control.calls


async def test_each_press_mints_a_fresh_idempotency_key(monkeypatch) -> None:
    """Two toggles, two keys — the fake refuses a repeat, exactly as the store does.

    A failed toggle burns its key, so a surface that reused one would make the owner's retry
    impossible: the second press would be answered "already handled" for something that
    demonstrably did not happen.
    """
    monkeypatch.setattr(settings_screen, "HOST_SETTLE_SECONDS", 0)
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        for _ in range(2):
            await _act(app, pilot)
        assert _set_calls(control) == ["set_state:active", "set_state:inactive"]
        assert len(control.claimed) == 2, "the second press reused the first press's key"
        assert all(key.startswith("tui-") for key in control.claimed)
        assert not announcements(app), "a repeated key would have failed the second toggle"


async def test_the_toggle_holds_the_busy_guard_while_it_is_in_flight() -> None:
    """`set_busy` is held across the command, so nothing else can start on top of it.

    Observed from *inside* the call rather than by blocking it and looking from outside: a
    fake that suspends mid-command holds the screen's message pump, which is what
    `pilot.pause()` waits to drain, so the observing test would hang rather than assert. The
    guard is a property of the window the command runs in, and this reads it there.
    """
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    seen: list[bool] = []
    original = control.set_state

    async def watched(command):
        seen.append(app.busy)
        return await original(command)

    control.set_state = watched  # type: ignore[method-assign]
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _act(app, pilot)
        assert seen == [True], "the command ran without the busy guard held"
        assert app.busy is False, "the guard was not released once the command landed"


async def test_a_failed_toggle_is_reported_rather_than_lost() -> None:
    control = FakeHostRemoteControl(HostConnection.DISABLED)

    async def raising(command):
        raise RuntimeError("the daemon fell over")

    control.set_state = raising  # type: ignore[method-assign]
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _act(app, pilot)
        assert any("the daemon fell over" in said for said in announcements(app))
        assert app.busy is False


async def test_a_toggle_refused_while_a_codex_session_starts_says_so() -> None:
    """BL-037: the toggle waited for a Codex session still starting and gave up. The owner is
    told which, not handed the exception's own words."""
    from remote_agents.ports.host_remote_control import CodexRemoteControlBusy

    control = FakeHostRemoteControl(HostConnection.DISABLED)

    async def refused(command):
        raise CodexRemoteControlBusy("held")

    control.set_state = refused  # type: ignore[method-assign]
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _act(app, pilot)
        said = announcements(app)
        assert any("a Codex session is still starting" in line for line in said), said
        assert not any("held" in line for line in said), said
        assert app.busy is False


async def test_the_key_is_inert_where_no_host_toggle_is_wired() -> None:
    """A dead-end entry is worse than an absent one: no modal, no command, no crash."""
    app = RemoteAgentsTui(_context(None))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _press_expecting_no_question(app, pilot)
        assert isinstance(app.screen, DashboardScreen)
        assert not announcements(app)


@pytest.mark.parametrize(
    "connection", [HostConnection.ERRORED, HostConnection.UNREACHABLE], ids=lambda c: c.value
)
async def test_a_reading_that_opens_two_directions_asks_which_rather_than_guessing(
    connection: HostConnection,
) -> None:
    """The policy declines to pick a side here, so the surface asks -- it does not pick either.

    **This replaced an earlier refusal, and the parity contract is what replaced it.** The key
    used to announce the reading and stop, which sounds careful and is not: the bot offers
    both directions as buttons for these two readings, so a terminal that offered none was
    rendering a smaller set than its sibling from the same policy -- exactly the divergence
    DEC-007's parity contract exists to catch. It caught this one
    (`tests/contract/test_session_actions_parity.py`).

    What survives from the refusal is the part that was right: the reading and its remedy are
    still announced, because "the button that could never explain itself" is the failure this
    whole line exists to end. What changed is that the owner is now also given the two
    choices; choosing one acts with no further question (DEC-169), which the next test pins.
    """
    control = FakeHostRemoteControl(connection)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        asking = await _asking(app, pilot)
        try:
            await _until(
                lambda: _shown(app, HostRemoteControlDirectionModal),
                why="the key to ask which direction",
            )
            options = app.screen.query_one("#choices", OptionList)
            rows = [
                str(options.get_option_at_index(index).prompt)
                for index in range(options.option_count)
            ]
            assert set(HOST_REMOTE_CONTROL_LABELS.values()) <= set(rows), rows
            assert rows[0] == "Cancel", "the way out must rest under the cursor"

            await pilot.press("escape")
            await _until(lambda: _is_settings(app), why="cancelling to return to Settings")
        finally:
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)

        assert not [call for call in control.calls if call.startswith("set_state")], (
            "cancelling the choice must not change the machine"
        )
        said = announcements(app)
        assert said, "the reading and its remedy are still what the owner needs"
        assert any(
            host_remote_control_line(control_status(control), CODEX_HOST.title) in one
            for one in said
        )


@pytest.mark.parametrize(
    "desired", [RemoteControlState.ACTIVE, RemoteControlState.INACTIVE], ids=lambda d: d.value
)
async def test_the_chosen_row_acts_with_no_further_press(desired: RemoteControlState) -> None:
    """An unclear reading opens the chooser; the row chosen there is the press (DEC-169)."""
    control = FakeHostRemoteControl(HostConnection.ERRORED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        asking = await _asking(app, pilot)
        try:
            await _until(
                lambda: _shown(app, HostRemoteControlDirectionModal),
                why="the key to ask which direction",
            )
            options = app.screen.query_one("#choices", OptionList)
            rows = [
                str(options.get_option_at_index(index).prompt)
                for index in range(options.option_count)
            ]
            options.highlighted = rows.index(HOST_REMOTE_CONTROL_LABELS[desired])
            await pilot.press("enter")
            await _answered(asking)
            await pilot.pause()
        finally:
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)
        assert _set_calls(control) == [f"set_state:{desired.value}"], control.calls
        assert _is_settings(app), "nothing was asked after the choice"


def control_status(control: FakeHostRemoteControl) -> HostRemoteControlStatus:
    """The reading the fake is currently reporting, without going through the service."""
    return HostRemoteControlStatus.observed(control.connection, server_name=control.server_name)


async def test_the_key_is_refused_while_the_surface_is_busy() -> None:
    control = FakeHostRemoteControl(HostConnection.DISABLED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        app.set_busy(True)
        await _press_expecting_no_question(app, pilot)
        assert isinstance(app.screen, DashboardScreen)
        assert not [call for call in control.calls if call.startswith("set_state")]
        app.set_busy(False)


# --- Pairing ---------------------------------------------------------------------------
#
# The one screen in this surface that renders a secret. Everything here is about the two
# properties that follow from that: it is offered only where a code could pair anything, and
# it is shown once and then gone -- no history, no re-open, no snapshot baseline holding a
# picture of it.


async def test_pairing_is_offered_only_where_there_is_a_link_to_pair_to() -> None:
    """`pair_available` is the policy; the key must not be a second opinion about it.

    Pairing while disabled would mint a code that expires unused, which reads to an owner as
    a broken feature rather than as an action that was never available.
    """
    for connection in (HostConnection.DISABLED, HostConnection.DAEMON_ABSENT):
        control = FakeHostRemoteControl(connection)
        app = RemoteAgentsTui(_context(control))
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.screen.confirm_host_pair()
            await pilot.pause()
            assert "pair" not in control.calls, connection


async def test_pairing_waits_for_a_slow_reading_and_goes_by_it() -> None:
    """The bot turned it off since the line was drawn: a code minted then pairs with nothing."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        control.connection = HostConnection.DISABLED
        control.slow = 1.0
        await app.screen.confirm_host_pair()
        await pilot.pause()
        assert "pair" not in control.calls


async def test_pairing_shows_the_code_and_when_it_expires() -> None:
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        pairing = asyncio.create_task(app.screen.confirm_host_pair())
        try:
            await _until(
                lambda: _shown(app, HostPairingCodeModal),
                why="the pairing code to be shown",
            )
            rendered = app.screen.rendered_code()
            assert "ZZZZ-9999" in rendered
            assert "expires" in rendered.lower()
            await pilot.press("escape")
            await _until(
                lambda: _shown(app, DashboardScreen),
                why="any key to dismiss the code",
            )
        finally:
            pairing.cancel()
        assert control.calls.count("pair") == 1


async def test_the_code_modal_dismisses_on_any_key_not_only_on_escape() -> None:
    """It is a notice, not a question. Every way out is the same way out."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        pairing = asyncio.create_task(app.screen.confirm_host_pair())
        try:
            await _until(
                lambda: _shown(app, HostPairingCodeModal),
                why="the pairing code to be shown",
            )
            await pilot.press("j")
            await _until(
                lambda: _shown(app, DashboardScreen),
                why="an ordinary key to dismiss the code",
            )
        finally:
            pairing.cancel()


async def test_the_real_pairing_key_shows_the_code_and_returns_cleanly() -> None:
    """The real key's own path: the code modal is awaited inside a worker (`_ask`).

    A bare `push_screen_wait` from the screen handler drew the code and then raised
    `NoActiveWorker` out of that handler -- the task-driven tests above cannot see it, because
    they cancel the task their own call made. So this goes through the binding and requires
    the handler to have finished without raising once the code is dismissed.
    """
    from remote_agents.adapters.tui.screens.dashboard import HOST_PAIR_KEY

    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    app = RemoteAgentsTui(_context(control))
    raised: list[BaseException] = []
    async with app.run_test() as pilot:
        await pilot.pause()
        original = app.screen.confirm_host_pair

        async def watched() -> None:
            try:
                await original()
            except BaseException as error:
                raised.append(error)
                raise

        app.screen.confirm_host_pair = watched  # type: ignore[method-assign]
        await pilot.press(HOST_PAIR_KEY)
        await _until(lambda: _shown(app, HostPairingCodeModal), why="the code to be shown")
        await pilot.press("j")
        await _until(lambda: _shown(app, DashboardScreen), why="the code to go")
        for _ in range(5):
            await pilot.pause()
    assert not raised, raised
    assert control.calls.count("pair") == 1


async def test_each_pairing_press_mints_a_fresh_idempotency_key() -> None:
    """The fake refuses a repeat, so a constant key would make the second press impossible."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        for _ in range(2):
            pairing = asyncio.create_task(app.screen.confirm_host_pair())
            try:
                await _until(
                    lambda: _shown(app, HostPairingCodeModal),
                    why="the pairing code to be shown",
                )
                await pilot.press("escape")
                await _until(
                    lambda: _shown(app, DashboardScreen),
                    why="the code to be dismissed",
                )
            finally:
                pairing.cancel()
        assert control.calls.count("pair") == 2
        assert len(control.claimed) == 2, "two presses reused one key"


async def test_the_pairing_modal_is_not_a_snapshot_fixture() -> None:
    """A baseline holding a picture of a secret is a secret committed to the repository.

    The other two confirms declare a `position` so the snapshot suite can commit a picture of
    them. This one declares none, deliberately, and the assertion is written here so that
    adding one later fails rather than quietly landing a rendered code in `snapshots/`.
    """
    assert getattr(HostPairingCodeModal, "position", "") == ""


async def test_a_failed_pairing_says_so_without_repeating_what_failed() -> None:
    """The failure path is the one that interpolates, because failures want context."""
    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    control.fail_with = RuntimeError("relay refused code ZZZZ-9999")
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.screen.confirm_host_pair()
        await pilot.pause()
        said = announcements(app)
        assert not isinstance(app.screen, HostPairingCodeModal)
        assert said, "a failure the owner is not told about is a surface that lied"
        assert "ZZZZ-9999" not in " ".join(said)


# --- What the pane actually paints ------------------------------------------------------


@pytest.mark.parametrize("width", [80, 100, 120], ids=lambda w: f"{w}col")
async def test_no_two_readings_paint_alike_at_any_width_we_support(width: int) -> None:
    """Distinctness *as painted*, which is a different claim from distinctness as computed.

    `test_no_two_connections_render_alike` asserts on `host_remote_control_line`, a pure
    function, and it passed while the pane showed two readings identically. `#limits-pane` is
    `text-wrap: nowrap; text-overflow: ellipsis` and its content is 28 columns at an
    80-column terminal, of which 23 are spent before the reading starts -- so ERRORED
    ("on, but its connection is broken") and CONNECTING ("on, still connecting") both painted
    as `Codex Remote Control · on, …`.

    Two readings looking alike is bad; *which* two is worse. ERRORED means the daemon
    answered and said its own link to the relay is broken, and it was painting as "on".

    So this asserts on the truncation, at the widths a person actually runs. It is a
    property of the words, so it is checked against the ellipsis rule rather than by
    screenshotting six terminals: the pane's own CSS is what does the cutting.
    """
    from remote_agents.adapters.tui.screens.dashboard import _HOST_CONNECTION_WORDS

    # 23 columns of title and separator, and one column for the ellipsis itself.
    budget = width - 52 - 1 - len(f"{CODEX_HOST.title} · ")
    painted: dict[str, HostConnection] = {}
    for connection, word in _HOST_CONNECTION_WORDS.items():
        visible = word if len(word) <= budget else word[:budget]
        assert visible not in painted, (
            f"at {width} columns {connection} and {painted[visible]} both paint as "
            f"{visible!r} -- an owner cannot tell them apart"
        )
        painted[visible] = connection


def test_no_reading_truncates_into_another_reading_s_word() -> None:
    """The sharper half of the rule above: a prefix must not READ as a different state.

    Distinctness alone would be satisfied by "on" and "on, broken" at a width that keeps
    both -- but at a narrower one the second becomes "on, …", which a person reads as the
    first. So no word may begin with another word.
    """
    from remote_agents.adapters.tui.screens.dashboard import _HOST_CONNECTION_WORDS

    words = list(_HOST_CONNECTION_WORDS.items())
    for connection, word in words:
        for other, other_word in words:
            if connection is other:
                continue
            assert not word.startswith(other_word), (
                f"{connection}'s {word!r} truncates into {other}'s {other_word!r}"
            )


def test_every_reading_has_a_sentence_for_the_screens_that_have_room() -> None:
    """The pane row cannot carry the nuance; the chooser can, and the bot already did."""
    from remote_agents.adapters.tui.screens.dashboard import _HOST_CONNECTION_EXPLANATIONS

    assert set(_HOST_CONNECTION_EXPLANATIONS) == set(HostConnection)
    assert len(set(_HOST_CONNECTION_EXPLANATIONS.values())) == len(HostConnection)


async def test_the_chooser_says_what_the_daemon_actually_reported() -> None:
    """ERRORED is not "could not be read": the daemon answered, and said its link is broken."""
    from remote_agents.adapters.tui.screens.dashboard import _HOST_CONNECTION_EXPLANATIONS

    control = FakeHostRemoteControl(HostConnection.ERRORED)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        asking = await _asking(app, pilot)
        try:
            await _until(
                lambda: _shown(app, HostRemoteControlDirectionModal),
                why="the chooser to open",
            )
            # `Static.render()` is what the widget hands the compositor, so this asserts on
            # what was mounted rather than on a string rebuilt from the same tables the
            # implementation reads.
            shown = str(app.screen.query_one("#status", Static).render())
            assert _HOST_CONNECTION_EXPLANATIONS[HostConnection.ERRORED] in shown
            assert "could not be read" not in shown
            await pilot.press("escape")
            await _until(lambda: _is_settings(app), why="cancelling")
        finally:
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)


async def test_the_chooser_says_what_each_direction_costs_before_the_press() -> None:
    """Turning it either way restarts the daemon, and running sessions lose their conversation.

    No question follows a press any more (DEC-169), so the chooser -- the screen an unclear
    reading puts in front of the press -- carries both directions' costs, from the one table
    the bot reads too (DEC-091).
    """
    control = FakeHostRemoteControl(HostConnection.UNREACHABLE)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test() as pilot:
        await pilot.pause()
        asking = await _asking(app, pilot)
        try:
            await _until(
                lambda: _shown(app, HostRemoteControlDirectionModal),
                why="the chooser to open",
            )
            shown = " ".join(str(app.screen.query_one("#status", Static).render()).split())
            for direction in (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE):
                assert " ".join(CODEX_HOST.cautions[direction].split()) in shown, shown
            assert "restarts" in shown and "lose the conversation" in shown
            await pilot.press("escape")
            await _until(lambda: _is_settings(app), why="cancelling")
        finally:
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)
        assert not _set_calls(control)


def test_the_pairing_modal_cannot_be_photographed_by_the_command_palette() -> None:
    """`ctrl+p` is a priority binding, so "any key dismisses it" never ran for it.

    The palette opens over the live modal and offers Save Screenshot, which writes an SVG of
    the visible screen -- pairing code included -- to disk. Bound at priority so the key
    dismisses the code rather than photographing it.
    """
    keys = {
        binding.key: binding
        for binding in HostPairingCodeModal.BINDINGS  # type: ignore[attr-defined]
    }
    assert "ctrl+p" in keys, "the command palette can still open over a live secret"
    assert keys["ctrl+p"].priority is True
    assert keys["ctrl+p"].action == "dismiss_code"


# --- console facelift sub-plan 2 Task 2.3: the limits pane gives the console bar its words -------


class _StoredDefault:
    """Claude's stored Remote Control default, settable per test."""

    def __init__(self, value) -> None:
        self.value = value

    async def read(self):
        return self.value


class _BarWords:
    def __init__(self) -> None:
        self.published: list[tuple | None] = []

    async def publish(self, marks, palette) -> None:
        self.published.append(None if marks is None else (tuple(marks), palette))


def _bar_context(control, stored, bar: _BarWords) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher((_record(),)),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            host_remote_controls=codex_host(control),
            remote_control_defaults=declared_remote_defaults(claude=stored),
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        console_publish_remote_control=bar.publish,
    )


def _drawn_words(app: RemoteAgentsTui) -> dict[str, str]:
    """The two Remote Control readings as the dashboard header drew them (R15)."""
    return _header_words(app)


async def _settle(app: RemoteAgentsTui, pilot) -> None:
    await pilot.pause()
    await app.workers.wait_for_complete()


async def test_the_limits_pane_publishes_the_words_it_draws_for_every_reading() -> None:
    from remote_agents.domain.remote_control import RemoteControlDefault
    from remote_agents.ports.console import RemoteControlTone

    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    stored = _StoredDefault(RemoteControlDefault.ON)
    bar = _BarWords()
    app = RemoteAgentsTui(_bar_context(control, stored, bar))
    seen = []

    async with app.run_test() as pilot:
        await app.push_screen(LimitsPaneScreen())
        for connection, value in (
            (HostConnection.CONNECTED, RemoteControlDefault.ON),
            (HostConnection.DISABLED, RemoteControlDefault.OFF),
            (HostConnection.UNREACHABLE, RemoteControlDefault.PROVIDER_DEFAULT),
            (HostConnection.ERRORED, RemoteControlDefault.OFF),
        ):
            control.connection = connection
            stored.value = value
            await app.screen._reload_limits()
            await _settle(app, pilot)
            marks, _palette = bar.published[-1]
            # The header is the dashboard's: read it from there, then come back to the pane
            # that publishes, so one reading is seen on both surfaces.
            await app.pop_screen()
            await app.screen._reload_limits()
            await _settle(app, pilot)
            drawn = _drawn_words(app)
            await app.push_screen(LimitsPaneScreen())
            await _settle(app, pilot)
            seen.append(({m.provider: m.word for m in marks}, drawn, marks))

    for published, drawn, _marks in seen:
        assert published == drawn, (published, drawn)
    tones = [{m.provider: m.tone for m in marks} for *_, marks in seen]
    assert tones == [
        {"claude": RemoteControlTone.ON, "codex": RemoteControlTone.ON},
        {"claude": RemoteControlTone.OFF, "codex": RemoteControlTone.OFF},
        {"claude": RemoteControlTone.UNKNOWN, "codex": RemoteControlTone.UNKNOWN},
        {"claude": RemoteControlTone.OFF, "codex": RemoteControlTone.BROKEN},
    ]
    assert [m.provider for m in seen[0][2]] == ["claude", "codex"], "the design's order"


async def test_a_host_that_declares_neither_publishes_no_mark() -> None:
    bar = _BarWords()
    app = RemoteAgentsTui(_bar_context(None, None, bar))
    async with app.run_test() as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _settle(app, pilot)
        marks, _ = bar.published[-1]

    assert marks == ()


async def test_leaving_the_limits_pane_publishes_the_unset() -> None:
    """A dead limits pane must leave no stale claim on the bar."""
    bar = _BarWords()
    app = RemoteAgentsTui(_bar_context(FakeHostRemoteControl(HostConnection.CONNECTED), None, bar))
    async with app.run_test() as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _settle(app, pilot)
        assert bar.published and bar.published[-1] is not None

    assert bar.published[-1] is None


async def test_the_dashboard_publishes_nothing_to_the_bar() -> None:
    """Bare `tui`'s dashboard draws its own Remote Control rows; the bar is the console's."""
    bar = _BarWords()
    app = RemoteAgentsTui(_bar_context(FakeHostRemoteControl(HostConnection.CONNECTED), None, bar))
    async with app.run_test() as pilot:
        await _settle(app, pilot)
        assert isinstance(app.screen, DashboardScreen)

    assert bar.published == []


async def test_a_theme_switch_publishes_the_words_again_in_the_new_colours() -> None:
    from remote_agents.adapters.tui.theme import THEMES, status_bar_palette

    bar = _BarWords()
    app = RemoteAgentsTui(_bar_context(FakeHostRemoteControl(HostConnection.CONNECTED), None, bar))
    async with app.run_test() as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _settle(app, pilot)
        app.theme = "relay-day"
        await _settle(app, pilot)

    palettes = [entry[1] for entry in bar.published if entry is not None]
    assert palettes[0] == status_bar_palette(THEMES[0])
    assert palettes[-1] == status_bar_palette(THEMES[1])


# --- console facelift sub-plan 3 Task 2.1, redesign R15: the Remote Control rows leave Limits ---


def _pane_rows(app: RemoteAgentsTui) -> list[str]:
    pane = app.screen.query_one("#limits-pane", OptionList)
    return [str(pane.get_option_at_index(index).prompt) for index in range(pane.option_count)]


async def test_under_console_hosting_the_header_is_the_counts_and_the_bar_hears_the_words() -> None:
    from dataclasses import replace

    from remote_agents.domain.remote_control import RemoteControlDefault

    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    stored = _StoredDefault(RemoteControlDefault.ON)
    bare_bar, console_bar = _BarWords(), _BarWords()

    bare = RemoteAgentsTui(_bar_context(control, stored, bare_bar))
    async with bare.run_test() as pilot:
        await _settle(bare, pilot)
        bare_header = _status(bare)
        await bare.push_screen(LimitsPaneScreen())
        await _settle(bare, pilot)
        bare_marks, _ = bare_bar.published[-1]

    console = RemoteAgentsTui(
        replace(_bar_context(control, stored, console_bar), console_hosted=True)
    )
    async with console.run_test() as pilot:
        await _settle(console, pilot)
        console_header = _status(console)
        await console.push_screen(LimitsPaneScreen())
        await _settle(console, pilot)
        console_rows = _limit_pane_lines(console)
        console_marks, _ = console_bar.published[-1]

    assert "Remote Control" in bare_header, "bare tui keeps the words in its header"
    assert "Remote Control" not in console_header, console_header
    assert not any("Remote Control" in row for row in console_rows), console_rows
    assert [(m.provider, m.word) for m in console_marks] == [
        (m.provider, m.word) for m in bare_marks
    ], "the bar hears the same readings the bare header draws"


async def test_settings_keeps_the_full_remote_control_wording_under_console_hosting() -> None:
    from dataclasses import replace

    from remote_agents.adapters.tui.screens.settings import SettingsScreen
    from remote_agents.domain.remote_control import RemoteControlDefault

    control = FakeHostRemoteControl(HostConnection.CONNECTED)
    stored = _StoredDefault(RemoteControlDefault.ON)
    app = RemoteAgentsTui(replace(_bar_context(control, stored, _BarWords()), console_hosted=True))
    async with app.run_test(size=(120, 30)) as pilot:
        await app.push_screen(SettingsScreen())
        await _settle(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        rows = [str(choices.get_option_at_index(i).prompt) for i in range(choices.option_count)]
    # Settings keeps both lines whole under console hosting (DEC-084/DEC-085): the limits pane
    # gave them up to the bar, so this is where the full wording lives.
    # The Codex row's own line is its first; the lines under it say what its press costs
    # (DEC-169), which `test_the_settings_codex_row_says_what_its_press_costs` pins.
    firsts = [row.splitlines()[0] for row in rows]
    assert "Claude Remote Control · on" in firsts, rows
    assert "Codex Remote Control · on" in firsts, rows


@pytest.mark.parametrize(
    ("connection", "offered"),
    [
        (HostConnection.DISABLED, (RemoteControlState.ACTIVE,)),
        (HostConnection.CONNECTED, (RemoteControlState.INACTIVE,)),
        (HostConnection.UNREACHABLE, (RemoteControlState.ACTIVE, RemoteControlState.INACTIVE)),
    ],
    ids=lambda value: getattr(value, "value", None),
)
async def test_the_settings_codex_row_says_what_its_press_costs(connection, offered) -> None:
    """One press acts (DEC-169, OD-19), so the row carries the warning before the press: for
    each direction the reading opens, the shared sentence (DEC-091), and no other."""
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    control = FakeHostRemoteControl(connection)
    app = RemoteAgentsTui(_context(control))
    async with app.run_test(size=(120, 40)) as pilot:
        await app.push_screen(SettingsScreen())
        await _settle(app, pilot)
        row = next(row for row in _settings_rows(app) if row.startswith(CODEX_HOST.title))
    for direction in RemoteControlState.ACTIVE, RemoteControlState.INACTIVE:
        said = CODEX_HOST.cautions[direction] in row
        assert said is (direction in offered), (direction, row)
    assert not _set_calls(control), "drawing the row acts on nothing"


# --- console facelift sub-plan 3 Task 2.3: the limits pane sizes its own tmux pane -------------


async def test_the_console_limits_pane_asks_tmux_for_exactly_the_rows_it_draws() -> None:
    """One row ("No agent limits reported.") inside a round border is three rows of pane."""
    from dataclasses import replace

    asked: list[int] = []

    async def fit(rows: int) -> None:
        asked.append(rows)

    context = replace(
        _bar_context(None, None, _BarWords()), console_hosted=True, console_fit_pane=fit
    )
    app = RemoteAgentsTui(context)
    async with app.run_test(size=(80, 20)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _settle(app, pilot)
        await pilot.pause(0.2)

    assert asked and asked[-1] == 3, asked


async def test_the_limits_pane_does_not_ask_when_it_already_fits() -> None:
    from dataclasses import replace

    asked: list[int] = []

    async def fit(rows: int) -> None:
        asked.append(rows)

    context = replace(
        _bar_context(None, None, _BarWords()), console_hosted=True, console_fit_pane=fit
    )
    app = RemoteAgentsTui(context)
    async with app.run_test(size=(80, 3)) as pilot:
        await app.push_screen(LimitsPaneScreen())
        await _settle(app, pilot)
        await pilot.pause(0.2)

    assert asked == [], asked


# --- OpenCode host pairing row ---------------------------------------------------------


def _pairing_context(pairing: FakeHostPairingService | None) -> TuiContext:
    return TuiContext(
        backend=backend_for(
            sessions=_Launcher((_record(),)),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=lambda: (_PROJECT,),
            catalogue=(_PROJECT,),
            host_pairing=pairing,
        ),
        profiles=(ProfileAvailability("claude", True),),
        attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
    )


def _settings_rows(app: RemoteAgentsTui) -> list[str]:
    choices = app.screen.query_one("#choices", OptionList)
    return [str(choices.get_option_at_index(i).prompt) for i in range(choices.option_count)]


async def _open_settings(app: RemoteAgentsTui, pilot) -> None:
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    await pilot.press(SETTINGS_KEY)
    await pilot.pause()
    assert isinstance(app.screen, SettingsScreen)


async def _open_opencode_actions(app: RemoteAgentsTui, pilot) -> asyncio.Task[None]:
    choices = app.screen.query_one("#choices", OptionList)
    target = next(
        i
        for i in range(choices.option_count)
        if OPENCODE_PAIRING_TITLE in str(choices.get_option_at_index(i).prompt)
    )
    while (choices.highlighted or 0) != target:
        await pilot.press("down")
        await pilot.pause()
    task = asyncio.create_task(pilot.press("enter"))
    await _until(
        lambda: _shown(app, OpenCodePairingActionModal),
        why="the OpenCode action chooser",
    )
    return task


async def _choose_action(app: RemoteAgentsTui, pilot, action: PairingAction) -> None:
    choices = app.screen.query_one("#choices", OptionList)
    target = next(
        i for i in range(choices.option_count) if choices.get_option_at_index(i).id == action.value
    )
    while (choices.highlighted or 0) != target:
        await pilot.press("down")
        await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()


async def test_the_settings_row_shows_the_shared_status_and_reachability() -> None:
    reading = fake_pairing_reading(route=RemoteRouteState.CONFIGURED)
    pairing = FakeHostPairingService(reading)
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        rows = _settings_rows(app)
    assert any(opencode_pairing_line(reading) in row for row in rows), rows

    app = RemoteAgentsTui(_pairing_context(None))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        assert any(opencode_pairing_line(None) in row for row in _settings_rows(app))


def _qr_modules(drawn: Text) -> list[list[bool]]:
    """Read a drawn QR back into modules: each cell's foreground is the upper module.

    Relies on `pairing_qr` appending one span per cell; Rich does not merge them unless
    `Text.simplify()` is called, which would make this read-back count cells by span length.
    """
    rows: list[list[bool]] = []
    for line in drawn.split("\n"):
        top: list[bool] = []
        bottom: list[bool] = []
        for span in line.spans:
            style = Style.parse(str(span.style))
            for _ in range(span.end - span.start):
                top.append(style.color.triplet.hex == "#000000")
                bottom.append(style.bgcolor.triplet.hex == "#000000")
        rows += [top, bottom]
    return rows


def _expected_qr_modules(url: str) -> list[list[bool]]:
    """The link's QR symbol with its 4-module light quiet zone, padded to an even height."""
    matrix = segno.make(url, error="m", micro=False).matrix
    size = len(matrix) + 8
    rows = [
        [
            0 <= r - 4 < len(matrix) and 0 <= c - 4 < len(matrix) and bool(matrix[r - 4][c - 4])
            for c in range(size)
        ]
        for r in range(size + size % 2)
    ]
    return rows


async def test_the_qr_is_shown_only_whole_and_says_how_to_make_room() -> None:
    """A cropped code does not scan and nothing on this screen scrolls, so it is whole or absent."""
    link = PairingLink("https://relay.invalid/auth/connect/" + "x" * 60)

    class Host(App[None]):
        def on_mount(self) -> None:
            self.push_screen(OpenCodePairingLinkModal(link, remote=True))

    async with Host().run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        modal = pilot.app.screen
        assert isinstance(modal, OpenCodePairingLinkModal)
        qr = modal.query_one("#opencode-pairing-qr", Static)
        note = modal.query_one("#opencode-pairing-qr-note", Static)
        assert qr.display is False
        assert "too small for the QR code" in str(note.content)
        assert "z" in str(note.content) and "Copy link" in str(note.content)

        await pilot.resize_terminal(140, 70)
        await pilot.pause()
        assert qr.display is True
        assert str(note.content) == OPENCODE_PAIRING_SCAN_NOTE
        assert qr.region.bottom <= 70 and qr.region.right <= 140, "drawn whole, not cropped"

        # At the edge, where an estimate would be one row short: at every width, the exact
        # need shows it whole and one row less hides it.
        for width in (45, 50, 60, 80, 120):
            columns, rows = modal._qr_needs(width)
            if columns > width:
                continue
            for height in (rows - 1, rows, rows + 1):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                if qr.display:
                    assert qr.region.bottom <= height, (width, height, qr.region)
                assert qr.display is (height >= rows), (width, height, rows)


async def test_cancelling_the_opencode_action_chooser_mutates_nothing() -> None:
    pairing = FakeHostPairingService(fake_pairing_reading())
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        opening = await _open_opencode_actions(app, pilot)
        modal = app.screen
        assert isinstance(modal, OpenCodePairingActionModal)
        choices = modal.query_one("#choices", OptionList)
        options = [
            (choices.get_option_at_index(i).id, str(choices.get_option_at_index(i).prompt))
            for i in range(choices.option_count)
        ]
        assert options[0][1] == "Cancel"
        shared_actions = opencode_pairing_actions(pairing.current)
        assert PairingAction.PAIR_REMOTE in shared_actions
        assert [option[0] for option in options[1:]] == [a.value for a in shared_actions]
        assert [option[1] for option in options[1:]] == [
            opencode_pairing_action_label(a) for a in shared_actions
        ]
        await pilot.press("escape")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
    assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)


async def test_a_failure_while_the_chooser_is_open_is_reported_and_not_waited_out() -> None:
    """The guard in `conftest.py`: without it this file stops rather than fails."""

    async def failing() -> None:
        app = RemoteAgentsTui(_pairing_context(FakeHostPairingService(fake_pairing_reading())))
        async with app.run_test() as pilot:
            await pilot.pause()
            await _open_settings(app, pilot)
            await _open_opencode_actions(app, pilot)
            raise AssertionError("the real failure")

    with pytest.raises(AssertionError, match="the real failure"):
        await asyncio.wait_for(failing(), timeout=15)


async def test_starting_the_shared_service_runs_once_on_the_choice_the_list_explained() -> None:
    """DEC-169: the chooser says what Start does, and choosing it is the one press."""
    stopped = fake_pairing_reading(PairingState.STOPPED, availability=ServiceAvailability.STOPPED)
    pairing = FakeHostPairingService(stopped)
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        opening = await _open_opencode_actions(app, pilot)
        listed = str(app.screen.query_one("#status", Static).content)
        assert OPENCODE_PAIRING_START_CONSEQUENCE in " ".join(listed.split()), listed
        assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
        await _choose_action(app, pilot, PairingAction.START_SERVICE)
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
        assert [c for c in pairing.calls if isinstance(c, tuple) and c[0] == "confirm"] == [
            ("confirm", PairingAction.START_SERVICE, True)
        ]
        assert type(app.screen).__name__ == "SettingsScreen", "no question followed the choice"
        assert any(opencode_pairing_line(pairing.current) in row for row in _settings_rows(app))


async def test_remote_exposure_runs_on_each_choice_and_shows_an_ephemeral_link_modal(
    remote_qualified: None,
) -> None:
    pairing = FakeHostPairingService(fake_pairing_reading())
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        opening = await _open_opencode_actions(app, pilot)
        listed = " ".join(str(app.screen.query_one("#status", Static).content).split())
        assert OPENCODE_PAIRING_EXPOSURE_CONSEQUENCE in listed, "the exposure is explained first"
        await pilot.press("escape")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
        assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)

        for expected in (1, 2):
            opening = await _open_opencode_actions(app, pilot)
            await _choose_action(app, pilot, PairingAction.PAIR_REMOTE)
            await _until(
                lambda: _shown(app, OpenCodePairingLinkModal),
                why="the phone pairing link modal",
            )
            link_modal = app.screen
            assert isinstance(link_modal, OpenCodePairingLinkModal)
            rendered = link_modal.rendered_link()
            assert pairing.remote_link in rendered
            assert "phone pairing link" in rendered
            assert "exposes this host to the internet" in rendered
            assert OPENCODE_PAIRING_GRANT_NOTE in rendered
            assert OPENCODE_PAIRING_SCOPE in rendered
            # The phone's way across: a QR code drawn module for module from the link.
            qr = link_modal.query_one("#opencode-pairing-qr", Static)
            assert _qr_modules(qr.content) == _expected_qr_modules(pairing.remote_link)
            assert getattr(OpenCodePairingLinkModal, "position", "") == ""
            assert OpenCodePairingLinkModal not in ALL_CONFIRMS
            assert pairing.remote_link not in repr(link_modal)
            await pilot.press("escape")
            await asyncio.wait_for(opening, timeout=5)
            await pilot.pause()
            assert not isinstance(app.screen, OpenCodePairingLinkModal)
            assert all(pairing.remote_link not in said for said in announcements(app))
            calls = [
                call
                for call in pairing.calls
                if isinstance(call, tuple) and call == ("confirm", PairingAction.PAIR_REMOTE, True)
            ]
            assert len(calls) == expected


async def test_the_chooser_keeps_every_row_on_a_24_row_terminal() -> None:
    """Six consequences run to about forty lines at 80 columns; drawn whole above the rows
    they pushed Cancel and every action off screen. The text scrolls; the rows stay."""
    pairing = FakeHostPairingService(fake_pairing_reading(route=RemoteRouteState.CONFIGURED))
    pairing.impact = PairingImpact(
        interrupts_shared_service=True,
        managed_sessions=3,
        running_turns=1,
        out_of_reach=("a - opencode - #1", "b - opencode - #2"),
    )
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        reading, proposals = await pairing.offered()
        app.push_screen(OpenCodePairingActionModal(reading, proposals))
        await pilot.pause()
        await pilot.pause()
        rows = app.screen.query_one("#choices", OptionList)
        assert rows.region.height >= rows.option_count, rows.region
        assert rows.region.bottom <= 24, rows.region
        assert app.focused is rows, "the keys go to the rows, not to the text above them"


async def test_a_local_link_modal_is_local_only_and_not_a_phone_connection() -> None:
    pairing = FakeHostPairingService(fake_pairing_reading())
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        opening = await _open_opencode_actions(app, pilot)
        assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
        await _choose_action(app, pilot, PairingAction.PAIR_LOCAL)
        await _until(
            lambda: _shown(app, OpenCodePairingLinkModal),
            why="the local-only link modal",
        )
        modal = app.screen
        assert isinstance(modal, OpenCodePairingLinkModal)
        rendered = modal.rendered_link()
        assert pairing.local_link in rendered
        assert "local-only link" in rendered
        assert OPENCODE_PAIRING_LOCAL_ONLY_NOTE in rendered
        assert "phone pairing link" not in rendered
        assert not modal.query("#opencode-pairing-qr"), "a local-only link is not for a phone"
        assert OPENCODE_PAIRING_GRANT_NOTE in rendered
        assert pairing.local_link not in repr(modal)
        await pilot.press("j")
        await asyncio.wait_for(opening, timeout=5)
        await pilot.pause()
        assert not isinstance(app.screen, OpenCodePairingLinkModal)
        assert all(pairing.local_link not in said for said in announcements(app))


async def test_an_inaccessible_reading_offers_no_action_and_explains_itself() -> None:
    foreign = fake_pairing_reading(
        PairingState.FOREIGN_LISTENER,
        availability=ServiceAvailability.FOREIGN_LISTENER,
    )
    pairing = FakeHostPairingService(foreign)
    app = RemoteAgentsTui(_pairing_context(pairing))
    async with app.run_test() as pilot:
        await pilot.pause()
        await _open_settings(app, pilot)
        choices = app.screen.query_one("#choices", OptionList)
        target = next(
            i
            for i in range(choices.option_count)
            if OPENCODE_PAIRING_TITLE in str(choices.get_option_at_index(i).prompt)
        )
        while (choices.highlighted or 0) != target:
            await pilot.press("down")
            await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert not isinstance(app.screen, OpenCodePairingActionModal)
        said = announcements(app)
        assert any(OPENCODE_PAIRING_STATE_NOTES[PairingState.FOREIGN_LISTENER] in m for m in said)
        assert not any(isinstance(call, tuple) and call[0] == "confirm" for call in pairing.calls)
