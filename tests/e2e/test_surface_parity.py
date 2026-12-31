"""The capabilities this plan set out to give the local surface, each exercised by name.

The plan's opening paragraph enumerates exactly what the bot had and the terminal did not:
sessions list, detail and state, copy attach, graceful/cleanup/force stop, Claude Remote
Control, inspect output, and resume. Each gets its own probe below, so "parity" is a
checkable claim rather than a summary sentence, and losing one names itself in the failure.

Every probe drives the real app through Pilot and asserts an observable effect — a rendered
screen, or a command that reached the launcher. None of them can pass by falling through.

**"Parity" here names a checklist, not a comparison, and the file has never done otherwise.**
Only the local surface is driven below — there is no Telegram boundary in this module. What
is asserted is that the terminal *has* each capability the bot had, one probe per item; what
is not asserted is that the two produce the same words for it. The cross-surface comparisons
live in `tests/contract/*_parity.py`, and several of those now compare one shared function
with itself and say so. Stated because a file named `test_surface_parity` is otherwise read
as the thing that would catch a divergence, and it is not (DEC-019).
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime

import pytest
from backends import FakeHostRemoteControl, SessionUseCaseDouble, backend_for, codex_host
from stop_results import a_clean_stop, a_verified_force_stop
from textual.widgets import OptionList, TextArea
from tui_feedback import status
from tui_positions import position

from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.confirm import (
    HostPairingCodeModal,
)
from remote_agents.adapters.tui.screens.dashboard import HOST_REMOTE_CONTROL_KEY
from remote_agents.application.commands import (
    CleanupCommand,
    ForceStopCommand,
    GracefulStopCommand,
    RemoteControlCommand,
    ResumeCommand,
)
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import ResumeOutcome
from remote_agents.application.session_views import with_project_names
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

_PROJECT = CatalogProject("opaque-existing", "existing", "infra", "Registered")
_REFERENCE = "c-" + "0" * 16


def _record(state: SessionState = SessionState.RUNNING) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-existing"),
        ProfileId("claude"),
        # The opaque_id, as the store holds it: this file compares what the two
        # surfaces draw, and both now resolve that to the project name. A fixture
        # whose slug was already the name compared two renders neither of which had
        # to resolve anything.
        SessionDisplayIdentity("opaque-existing", "claude", "regular", 1),
        state,
        datetime.now(UTC),
    )


class _Everything(SessionUseCaseDouble):
    def __init__(self, state: SessionState) -> None:
        self.record = _record(state)
        self.issued: list[object] = []

    async def refresh_readiness(self):
        return (self.record,)

    async def list_sessions(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return "tmux -L remote-agents attach-session -t ra-x:"

    async def graceful_stop(self, command):
        self.issued.append(command)
        return a_clean_stop()

    async def cleanup(self, command) -> None:
        self.issued.append(command)

    async def force_stop(self, command):
        self.issued.append(command)
        return a_verified_force_stop()

    async def remote_control_state(self, _session_id) -> RemoteControlState:
        """The confirmation's reading. UNKNOWN, which DEC-003 sends to ACTIVE."""
        return RemoteControlState.UNKNOWN

    async def set_remote_control(self, command):
        self.issued.append(command)
        return RemoteControlState.ACTIVE

    async def resume(self, command):
        self.issued.append(command)
        return ResumeOutcome(self.record, created=True)


class _Conversations:
    def _summary(self, reference: ConversationReference) -> ConversationSummary:
        return ConversationSummary(
            reference,
            ProfileId("claude"),
            ProjectId("opaque-existing"),
            ConversationState.RESUMABLE,
            datetime.now(UTC),
            description="a saved conversation",
        )

    async def catalogue(self, query):
        return ConversationCataloguePage(
            (self._summary(ConversationReference(_REFERENCE)),), query.page, 1
        )

    async def resolve_for_resume(self, reference):
        return ResolvedConversation(self._summary(reference), ProviderConversationId("pid"))

    async def capabilities(self):
        return (ProfileResumeCapability(ProfileId("claude"), True, True),)


async def _capture(_session_id) -> str:
    return "Claude Code ready"


#: One host toggle for the two probes below, connected so both the direction and the pairing
#: are on offer -- `pair_available` is false everywhere else, and a probe cannot assert a
#: capability the policy is refusing.
_HOST_CONTROL = FakeHostRemoteControl(HostConnection.CONNECTED)


def _app(state: SessionState = SessionState.RUNNING) -> tuple[RemoteAgentsTui, _Everything]:
    launcher = _Everything(state)
    return (
        RemoteAgentsTui(
            TuiContext(
                backend=backend_for(
                    sessions=launcher,  # type: ignore[arg-type]
                    projects=object(),  # type: ignore[arg-type]
                    refresh_catalogue=lambda: (_PROJECT,),
                    catalogue=(_PROJECT,),
                    capture=_capture,
                    conversations=_Conversations(),  # type: ignore[arg-type]
                    host_remote_controls=codex_host(_HOST_CONTROL),
                ),
                profiles=(ProfileAvailability("claude", True),),
                attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
            )
        ),
        launcher,
    )


def _choices(app: RemoteAgentsTui) -> OptionList:
    return app.screen.query_one("#choices", OptionList)


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in _choices(app).options]


def _status(app: RemoteAgentsTui) -> str:
    return str(app.screen.query_one("#status").content)


def _breadcrumb(app: RemoteAgentsTui) -> str:
    """The header trail, which is where the session's own name lives since the status split."""
    return app.screen.sub_title or ""


def _keys(app: RemoteAgentsTui) -> list[str | None]:
    return [option.id for option in _choices(app).options]


async def _settle_position(app, pilot, expected: str) -> None:
    """Wait for the surface to reach a position, rather than assuming one pump got it there.

    A single `pilot.pause()` drains whatever happened to be queued at that moment, which is
    not the same claim as "the screen has been pushed". Under contention the modal probes
    lost that race and failed with the previous position -- a failure about the machine, not
    about the surface. Same reason `settle()` replaced a lone `pause()` in the snapshot
    harness, and the same reason `settle_ready` replaced a fixed sleep in the e2e launch
    tests: wait for the condition the assertion is about.
    """
    for _ in range(200):
        if position(app) == expected:
            return
        await pilot.pause()
    assert position(app) == expected


async def _choose(app, pilot, key: str) -> None:
    """Select a rendered entry by key, refusing to act on one the surface never offered.

    Calling the handler directly would prove only that a method exists. A capability the
    owner cannot reach is not a capability, so every probe goes through this.

    The event is built from the widget's own option rather than from a stand-in: `OptionList`
    carries row identity as `Option.id`, so the message this constructs is the one the widget
    would post, and a key the surface never rendered cannot be smuggled past the assertion by
    fabricating an item to carry it.
    """
    assert key in _keys(app), f"the surface offers no {key!r} entry to select"
    choices = _choices(app)
    index = choices.get_option_index(key)
    await app.screen.on_option_list_option_selected(
        OptionList.OptionSelected(choices, choices.get_option_at_index(index), index)
    )
    await pilot.pause()


async def _open_detail(app, launcher, pilot) -> None:
    """Reach the detail the way an owner does: through the sessions list."""
    await app.action_sessions()
    await pilot.pause()
    await _choose(app, pilot, str(launcher.record.session_id))


# --- one probe per capability; each asserts an observable effect --------------------


async def _probe_sessions_list(app, launcher, pilot) -> None:
    await app.action_sessions()
    await pilot.pause()
    await _settle_position(app, pilot, "SESSIONS")
    assert any("existing" in row for row in _rows(app))


async def _probe_detail(app, launcher, pilot) -> None:
    await app.action_sessions()
    await pilot.pause()
    await _choose(app, pilot, str(launcher.record.session_id))
    await _settle_position(app, pilot, "SESSION_DETAIL")
    # Parity is unchanged; which region says what is not. The session's name is the header's
    # breadcrumb and its state is the one-line status, so both halves of "the local surface
    # names the session and its state" are still asserted, from the two places they moved to.
    # Both surfaces resolve the project's opaque_id to its catalogue name, so parity is
    # asserted against the named record. Against the stored one this compared two renders
    # neither of which had to resolve anything, which is not the parity this file claims.
    (named,) = with_project_names((launcher.record,), (_PROJECT,))
    assert named.display.rendered in _breadcrumb(app)
    assert launcher.record.display.project_slug not in _breadcrumb(app)
    assert launcher.record.state.value in _status(app)


async def _probe_copy_attach(app, launcher, pilot) -> None:
    await _open_detail(app, launcher, pilot)
    await _choose(app, pilot, "attach")
    assert "attach-session" in _status(app)


async def _probe_graceful(app, launcher, pilot) -> None:
    await _open_detail(app, launcher, pilot)
    await _choose(app, pilot, "graceful")
    assert any(isinstance(item, GracefulStopCommand) for item in launcher.issued)


async def _probe_cleanup(app, launcher, pilot) -> None:
    await _open_detail(app, launcher, pilot)
    await _choose(app, pilot, "cleanup")
    assert any(isinstance(item, CleanupCommand) for item in launcher.issued)


async def _probe_force(app, launcher, pilot) -> None:
    """The one capability whose confirmation is a modal, so the probe answers rather than selects.

    `_choose` cannot drive the second step any more: selecting `force` suspends its handler
    until the modal is answered, so awaiting it to completion would wait for an answer the
    probe has not given yet. The keys below are that answer — down onto the confirm row, then
    enter — which is also the only way the owner can reach it.
    """
    await _open_detail(app, launcher, pilot)
    asking = asyncio.create_task(_choose(app, pilot, "force"))
    await pilot.pause()
    await _settle_position(app, pilot, "FORCE_MODAL")
    assert launcher.issued == [], "force must not fire on the first selection"
    await pilot.press("down")
    await pilot.press("enter")
    await asyncio.wait_for(asking, timeout=5)
    assert any(isinstance(item, ForceStopCommand) for item in launcher.issued)


async def _probe_remote_control(app, launcher, pilot) -> None:
    await _open_detail(app, launcher, pilot)
    # One row, named for its subject rather than for a direction: the terminal reads the pane
    # at the press and resolves the direction there, exactly as the bot does. One press acts
    # (DEC-169), so the probe selects and does not answer anything.
    await _choose(app, pilot, "remote-control")
    await _settle_position(app, pilot, "SESSION_DETAIL")
    assert any(isinstance(item, RemoteControlCommand) for item in launcher.issued)


async def _probe_inspect(app, launcher, pilot) -> None:
    await _open_detail(app, launcher, pilot)
    await _choose(app, pilot, "inspect")
    await _settle_position(app, pilot, "INSPECT")
    assert "Claude Code ready" in app.screen.query_one("#output", TextArea).text


async def _probe_resume(app, launcher, pilot) -> None:
    await _choose(app, pilot, "opaque-existing")
    await app.workers.wait_for_complete()
    await pilot.pause()
    # Choosing the conversation *is* the resume: the confirmation that used to stand between
    # them is gone, matching the bot, which retired its own review step for the same reason.
    await _choose(app, pilot, _REFERENCE)
    assert any(isinstance(item, ResumeCommand) for item in launcher.issued), (
        f"choosing a conversation must issue the resume; the launcher saw {launcher.issued}"
    )
    assert app.return_value is not None, "a ready resume must hand back an attach request"


async def _probe_host_remote_control(app, launcher, pilot) -> None:
    """The host toggle: the reading is drawn, the real key opens its row, and one press on the
    row acts once (DEC-169).

    Driven from the dashboard rather than a session detail, because its subject is the
    machine -- there is no row to open first, which is the structural difference from
    `_probe_remote_control` above and the reason both are listed.

    **It presses the key.** The first version asked the screen which directions it would offer
    for a status the test built itself, which is the "ask the surface what it
    would do" shape this file exists to avoid: deleting the binding, or stopping
    `action_host_remote_control` from posting, left it green. This one goes through the
    binding to the daemon's own command, which is what "losing one names itself in the
    failure" means.
    """
    del launcher
    await pilot.pause()
    # The reading is the dashboard header's since the limits redesign (R15), worded as the
    # console bar words it: `Remote Control  claude <word> · codex <word>`.
    header = status(app)
    assert re.search(r"codex \S", header), header

    connection = _HOST_CONTROL.connection
    before = [call for call in _HOST_CONTROL.calls if call.startswith("set_state")]
    from remote_agents.adapters.tui.screens.settings import SettingsScreen

    await asyncio.wait_for(pilot.press(HOST_REMOTE_CONTROL_KEY), timeout=10)
    try:
        for _ in range(200):
            await pilot.pause()
            if isinstance(app.screen, SettingsScreen):
                break
        assert isinstance(app.screen, SettingsScreen), "the key did not open its row"
        await app.workers.wait_for_complete()
        assert not [c for c in _HOST_CONTROL.calls if c.startswith("set_state")][len(before) :], (
            "the key acted before its row was shown"
        )
        pressing = asyncio.create_task(pilot.press("enter"))
        for _ in range(200):
            await pilot.pause()
            if len([c for c in _HOST_CONTROL.calls if c.startswith("set_state")]) > len(before):
                break
        await asyncio.wait_for(pressing, timeout=10)
        acted = [c for c in _HOST_CONTROL.calls if c.startswith("set_state")][len(before) :]
        assert len(acted) == 1, f"the host row's press acted {len(acted)} times, not once"
    finally:
        # The press changed the shared fake's machine; the probes after this one read it.
        _HOST_CONTROL.connection = connection
        if isinstance(app.screen, SettingsScreen):
            await pilot.press("escape")
            for _ in range(200):
                await pilot.pause()
                if not isinstance(app.screen, SettingsScreen):
                    break


async def _probe_host_pairing(app, launcher, pilot) -> None:
    """Pairing: offered where there is a link to pair to, and it produces a code once."""
    del launcher
    await pilot.pause()
    assert app.screen.host_pair_offered(
        HostRemoteControlStatus.observed(HostConnection.CONNECTED, server_name=None)
    )
    before = _HOST_CONTROL.calls.count("pair")
    pairing = asyncio.create_task(app.screen.confirm_host_pair())
    try:
        await _settle_position(app, pilot, "")
    except Exception:  # noqa: BLE001 -- the modal declares no position, so settle by type
        pass
    for _ in range(50):
        await pilot.pause()
        if isinstance(app.screen, HostPairingCodeModal):
            break
    assert isinstance(app.screen, HostPairingCodeModal), "no pairing code was shown"
    await pilot.press("escape")
    await pilot.pause()
    pairing.cancel()
    assert _HOST_CONTROL.calls.count("pair") == before + 1


# The state each capability needs to be offered at all, from the shared policy.
CAPABILITIES = {
    "sessions list": (_probe_sessions_list, SessionState.RUNNING),
    "session detail and state": (_probe_detail, SessionState.RUNNING),
    "copy attach": (_probe_copy_attach, SessionState.RUNNING),
    "graceful stop": (_probe_graceful, SessionState.RUNNING),
    "cleanup": (_probe_cleanup, SessionState.PRESERVED),
    "force stop": (_probe_force, SessionState.RUNNING),
    "claude remote control": (_probe_remote_control, SessionState.RUNNING),
    "inspect output": (_probe_inspect, SessionState.RUNNING),
    "resume": (_probe_resume, SessionState.RUNNING),
    "codex host remote control": (_probe_host_remote_control, SessionState.RUNNING),
    "codex host pairing": (_probe_host_pairing, SessionState.RUNNING),
}


@pytest.mark.parametrize("capability", sorted(CAPABILITIES))
async def test_the_local_surface_has_every_bot_capability(capability: str) -> None:
    probe, state = CAPABILITIES[capability]
    app, launcher = _app(state)
    async with app.run_test() as pilot:
        await probe(app, launcher, pilot)


def test_every_capability_reached_by_a_binding_has_one() -> None:
    """Two capabilities are entered by keystroke rather than by a rendered row.

    Without this, deleting a binding makes the capability unreachable while every probe
    that called the action method directly stayed green — which is the same "a method
    exists" mistake the probes were rewritten to avoid.
    """
    bound = {binding.key: binding.action for binding in RemoteAgentsTui.BINDINGS}
    assert bound.get("f7") == "add_project"
    assert bound.get("f2") == "settings"


def test_the_parity_claim_names_every_capability_the_plan_enumerated() -> None:
    """Guards the set itself: shrinking it would make the parametrized test weaker silently."""
    expected = {
        "sessions list",
        "session detail and state",
        "copy attach",
        "graceful stop",
        "cleanup",
        "force stop",
        "claude remote control",
        "inspect output",
        "resume",
        # Added by the 2026-09-03 Codex Remote Control plan. Listed rather than folded
        # into "claude remote control": the two have different subjects -- a live owned
        # pane and this machine -- and a checklist that merged them would let either one
        # disappear behind the other.
        "codex host remote control",
        "codex host pairing",
    }
    assert set(CAPABILITIES) == expected


async def test_fresh_result_names_the_same_source_folder_and_permissions(tmp_path):
    """Fresh acts on its press (DEC-169); both surfaces' results carry the same facts."""
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from fake_telegram import FakeChat
    from test_telegram_fake_backend import _button
    from tui_feedback import announcements

    from remote_agents.adapters.telegram.service import build_private_bot
    from remote_agents.application.session_folders import FreshTarget
    from remote_agents.domain.profiles import PermissionPreset
    from remote_agents.ports.terminal import TerminalObservation

    base, sessions = _app()
    source = sessions.record
    sessions.fresh_target = AsyncMock(return_value=FreshTarget(tmp_path))
    sessions.fresh_successor = AsyncMock(side_effect=ValueError("stopped for the test"))
    sessions.continuation_permissions = AsyncMock(return_value=PermissionPreset.ASK)
    sessions.inspect = AsyncMock(
        return_value=TerminalObservation(
            source.session_id,
            True,
            False,
            project_id=source.project_id,
            profile_id=source.profile_id,
        )
    )
    app = RemoteAgentsTui(
        replace(
            base.services,
            pane_idle=AsyncMock(return_value=True),
            console_present_overlay=AsyncMock(return_value=source.session_id),
        )
    )
    app.replace_with_fresh = AsyncMock()
    async with app.run_test() as pilot:
        await pilot.press("f6")
        for _ in range(20):
            await pilot.pause()
            if app.replace_with_fresh.await_count:
                break
        local = " ".join(announcements(app))
    app.replace_with_fresh.assert_awaited_once()
    bot = build_private_bot(7, 11, backend=base.services.backend)
    chat = FakeChat()
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = bot.view.anchor()
    for label in ("existing · Claude · regular · #1", "More", "Fresh session"):
        await bot.callback(chat.press(_button(chat.messages[anchor], label)), None)
    for value in ("#1", str(tmp_path), "claude", "ask"):
        assert value in local.lower() and value in chat.messages[anchor].text.lower()
