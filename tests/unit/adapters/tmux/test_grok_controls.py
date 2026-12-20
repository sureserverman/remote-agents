"""Generation-aware terminal controls for `cursor-agent` panes (Stage 2, Task 2.2).

Each pane is read and typed into with the controls of the program it was verified to run
(Task 2.1): legacy Cursor's, or Grok Build's, keyed `cursor-agent@grok`. A pane whose program
is unverified gets none: no prompt, no stop keys, no trust answer.

Every capture replayed here was measured on a real pane (`tests/fixtures/grok_migration/`,
Stage 1 Task 1.1 and the wrapped drafts of 2026-12-07). The expected state of each comes from
the action `terminal.json` records for it.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.generation import CURSOR as CURSOR_PROGRAM
from remote_agents.adapters.agents.cursor.generation import GROK as GROK_PROGRAM
from remote_agents.adapters.agents.registry import (
    profile_composers,
    profile_trust_dialogs,
    provider_descriptors,
)
from remote_agents.adapters.tmux.composer import (
    PaneState,
    _screen,
    classify,
    composer_draft,
    enter_refusal,
    owner_dialog,
    unstyled,
)
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import LaunchProfile, TerminalWaits, TmuxTerminal
from remote_agents.adapters.tmux.trust import classify_trust_capture, plan_trust_keys
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import ProfileId
from remote_agents.domain.trust import TrustState
from remote_agents.ports.terminal import (
    GENERATION_UNVERIFIED,
    TURN_RUNNING,
    PromptOutcome,
    PromptReason,
)

from .test_send_prompt import PromptPane

_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "grok_migration"
_GROK = "cursor-agent@grok"
_CURSOR = "cursor-agent"
_PROFILE = ProfileId("cursor-agent")


def _capture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


#: Each measured capture's state, from the action Stage 1 recorded for it.
_GROK_STATES = {
    "signed_out": PaneState.DIALOG,  # hold for owner login
    "signed_out_idle": PaneState.DIALOG,  # hold for owner login
    "signed_out_draft": PaneState.COMPOSING,  # preserve draft
    "trust": PaneState.DIALOG,  # owner trust decision
    "idle": PaneState.IDLE,  # type only after an idle composer read-back
    "draft": PaneState.COMPOSING,  # preserve draft
    "busy": PaneState.BUSY,  # withhold queue release
    "permission": PaneState.DIALOG,  # owner permission decision
    "cancel": PaneState.IDLE,  # the turn is over; its release is the event licence's (Stage 3)
    "exit_confirm": PaneState.DIALOG,  # withhold automatic exit
    "quoted_prompt": PaneState.IDLE,  # classify by the final composer, never a quoted marker
    "plan_approval": PaneState.DIALOG,  # withhold while the plan card holds the keyboard
    "connection_retry": PaneState.BUSY,  # offline turns retry while busy
}
_CURSOR_STATES = {
    "trust": {"normal": PaneState.DIALOG, "narrow": PaneState.UNKNOWN},
    "idle": PaneState.IDLE,
    "draft": PaneState.COMPOSING,
    "busy": PaneState.BUSY,
    "permission": PaneState.DIALOG,
    "quoted_prompt": PaneState.IDLE,
}


def _rows(generation: str) -> list[tuple[str, str, str]]:
    matrix = json.loads((_FIXTURES / "terminal.json").read_text())[generation]
    return [
        (width, case, row["capture"].split("/", 1)[1])
        for width, cases in matrix.items()
        for case, row in cases.items()
        if row.get("capture")
    ]


def test_every_measured_grok_capture_has_an_expected_state() -> None:
    measured = {case for _width, case, _name in _rows("grok")}
    assert measured == set(_GROK_STATES)


@pytest.mark.parametrize(("width", "case", "name"), _rows("grok"))
def test_every_grok_capture_reads_as_its_recorded_action(width, case, name) -> None:
    assert classify(_capture(name), profile_composers()[_GROK]) is _GROK_STATES[case]


@pytest.mark.parametrize(("width", "case", "name"), _rows("cursor"))
def test_every_legacy_capture_still_reads_as_before(width, case, name) -> None:
    expected = _CURSOR_STATES.get(case)
    if expected is None:
        pytest.skip(f"{case}: recorded without a classifier state")
    expected = expected[width] if isinstance(expected, dict) else expected
    assert classify(_capture(name), profile_composers()[_CURSOR]) is expected


@pytest.mark.parametrize("name", ["signed_in_idle_100.txt", "trust_100.txt"])
def test_the_legacy_controls_never_read_a_grok_screen_as_idle_or_answerable(name) -> None:
    capture = _capture(name)
    assert classify(capture, profile_composers()[_CURSOR]) is not PaneState.IDLE
    assert classify_trust_capture(capture, profile_trust_dialogs()[_CURSOR]) is not (
        TrustState.AWAITING
    )


@pytest.mark.parametrize("name", ["current_idle_100.txt", "current_trust_100.txt"])
def test_the_grok_controls_never_read_a_legacy_screen_as_idle_or_answerable(name) -> None:
    capture = _capture(name)
    assert classify(capture, profile_composers()[_GROK]) is not PaneState.IDLE
    assert classify_trust_capture(capture, profile_trust_dialogs()[_GROK]) is not (
        TrustState.AWAITING
    )


# --- draft read-back, at both widths ------------------------------------------------------


@pytest.mark.parametrize("name", ["signed_in_draft_100.txt", "signed_in_draft_50.txt"])
def test_a_draft_reads_back_as_typed(name) -> None:
    assert composer_draft(_capture(name), profile_composers()[_GROK]) == (
        "draft marker only, do not send"
    )


_WRAPPED = "wrap marker alpha beta gamma delta epsilon zeta eta theta iota kappa lambda"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("signed_out_draft_wrapped_50.txt", _WRAPPED),
        ("signed_out_draft_multiline_50.txt", f"{_WRAPPED}\nsecond line"),
        ("signed_out_draft_multiline_100.txt", f"{_WRAPPED}\nsecond line"),
    ],
)
def test_a_wrapped_or_multiline_draft_reads_back_as_what_was_typed(name, text) -> None:
    descriptor = profile_composers()[_GROK]
    capture = _capture(name)

    assert classify(capture, descriptor) is PaneState.COMPOSING
    assert enter_refusal(capture, descriptor, text) is None
    assert enter_refusal(capture, descriptor, "something else") is not None


@pytest.mark.parametrize(
    "name",
    [
        "signed_out_100.txt",
        "signed_out_50.txt",
        "signed_out_idle_100.txt",
        "signed_out_idle_50.txt",
    ],
)
def test_a_signed_out_grok_is_the_owners_to_answer(name) -> None:
    assert owner_dialog(_capture(name), profile_composers()[_GROK]) is not None


#: What the hourly screen check sees in its throwaway home: `throwaway_home/`, captured
#: 2026-12-20 on Grok 2.0.15 at the check's own 120 columns, with the checker's own launch
#: line (`_agent_argv`). The signed-out notice holds the keys: the check presses Esc to reach
#: it, and only that dialog may stand in for idle (Task 2.2).
_THROWAWAY_HOME = {
    "sign_in.txt": PaneState.DIALOG,
    "signed_out_idle.txt": PaneState.DIALOG,
    "signed_out_draft.txt": PaneState.COMPOSING,
}


@pytest.mark.parametrize(("name", "state"), sorted(_THROWAWAY_HOME.items()))
def test_the_throwaway_home_screens_read_as_recorded(name, state) -> None:
    assert classify(_capture(f"throwaway_home/{name}"), profile_composers()[_GROK]) is state


def test_the_signed_out_idle_screen_is_the_signed_out_notice() -> None:
    dialog = owner_dialog(
        _capture("throwaway_home/signed_out_idle.txt"), profile_composers()[_GROK]
    )
    assert dialog is not None and dialog.names == "a signed-out Grok Build"


@pytest.mark.parametrize("name", sorted(_THROWAWAY_HOME))
def test_a_throwaway_home_capture_holds_nothing_of_this_host(name) -> None:
    import getpass
    import re
    import socket

    capture = _capture(f"throwaway_home/{name}")
    assert socket.gethostname() not in capture
    assert getpass.getuser() not in capture
    assert str(Path.home()) not in capture
    assert not re.search(r"/(home|Users|tmp)/", capture), "a path outside the throwaway home"
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", capture), "an account email"
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", capture)


# --- trust --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["trust_100.txt", "trust_50.txt"])
def test_grok_trust_is_answered_by_its_own_letter(name) -> None:
    """Measured 2026-12-07: no row is selectable (Down moves nothing); `y` trusts, `n` quits."""
    dialog = profile_trust_dialogs()[_GROK]
    capture = _capture(name)

    assert classify_trust_capture(capture, dialog) is TrustState.AWAITING
    assert plan_trust_keys(capture, dialog, accept=True) == ("y",)
    assert plan_trust_keys(capture, dialog, accept=False) == ("n",)


def test_no_trust_key_is_planned_off_a_screen_that_is_not_asking() -> None:
    dialog = profile_trust_dialogs()[_GROK]
    assert plan_trust_keys(_capture("signed_in_idle_100.txt"), dialog) is None


# --- terminal: each pane gets its own generation's controls -------------------------------

_WAITS = TerminalWaits(
    prompt_settle=0.0, trust_answer=0.0, trust_cursor=0.0, trust_hold=0.0, interrupt=0.0
)


def _terminal(pane: PromptPane, generation: CliGeneration | None, composers=None) -> TmuxTerminal:
    async def generation_of(session_id):
        assert session_id == pane.session_id
        return generation

    profile = LaunchProfile(
        "/usr/bin/cursor-agent",
        ("/usr/bin/cursor-agent",),
        {},
        "Cursor",
        graceful_keys=("/quit", "Enter", "Enter"),
    )
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-grok-controls", pane),
        {},
        {_PROFILE: profile},
        startup_timeout=0.05,
        composers=profile_composers() if composers is None else composers,
        trust_dialogs=profile_trust_dialogs(),
        waits=_WAITS,
        generation_of=generation_of,
    )


def _pane(*names: str) -> PromptPane:
    return PromptPane([_capture(name) for name in names], profile="cursor-agent")


def test_a_grok_stop_is_two_ctrl_d_from_verified_idle_after_the_notice() -> None:
    pane = _pane("signed_in_idle_100.txt", "exit_confirm_100.txt", "exit_confirm_100.txt")

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["C-d", "C-d"]


def test_a_grok_composer_with_a_status_line_below_it_reads_as_idle() -> None:
    # Grok draws `[ui.status_line]` and the plan progress rows under the box: four lines
    # where the 2026-12-07 captures had two. Captured from the owner's pane, 2026-12-11.
    capture = _capture("signed_in_idle_status_line.txt")

    assert composer_draft(capture, profile_composers()[_GROK]) == ""
    assert classify(capture, profile_composers()[_GROK]) is PaneState.IDLE


def test_a_grok_stop_under_a_status_line_sends_ctrl_d() -> None:
    pane = _pane("signed_in_idle_status_line.txt", "exit_confirm_100.txt", "exit_confirm_100.txt")

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["C-d", "C-d"]


def test_a_grok_stop_without_the_notice_sends_no_second_key() -> None:
    pane = _pane("signed_in_idle_100.txt", "signed_in_idle_100.txt")

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["C-d"]


@pytest.mark.parametrize(
    ("name", "detail"),
    [
        ("signed_in_busy_100.txt", TURN_RUNNING),
        ("signed_in_connection_retry_50.txt", TURN_RUNNING),
        ("signed_in_draft_100.txt", None),
        ("signed_in_permission_100.txt", None),
        ("signed_in_plan_approval_50.txt", None),
        ("trust_100.txt", None),
        ("signed_out_100.txt", None),
    ],
)
def test_a_grok_pane_that_is_not_idle_gets_no_stop_key(name, detail) -> None:
    pane = _pane(name)

    observation = asyncio.run(
        _terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE)
    )

    assert pane.keys == []
    assert observation.live
    if detail is not None:
        assert observation.detail == detail


def test_a_legacy_pane_still_stops_with_its_own_keys() -> None:
    pane = _pane("current_idle_100.txt")

    asyncio.run(_terminal(pane, CURSOR_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["/quit", "Enter", "Enter"]


@pytest.mark.parametrize("name", ["signed_in_idle_100.txt", "current_idle_100.txt"])
def test_an_unverified_pane_gets_no_key_from_any_control(name) -> None:
    pane = _pane(name)
    terminal = _terminal(pane, None)

    stop = asyncio.run(terminal.graceful_stop(pane.session_id, _PROFILE))
    prompt = asyncio.run(terminal.send_prompt(pane.session_id, "hello"))
    trust = asyncio.run(terminal.answer_trust(pane.session_id))
    idle = asyncio.run(terminal.pane_idle(pane.session_id))

    assert pane.typed == []
    assert stop.detail == GENERATION_UNVERIFIED and stop.live
    assert prompt.outcome is PromptOutcome.REFUSED
    assert prompt.reason is PromptReason.GENERATION_UNVERIFIED
    assert trust.pressed is False
    assert idle is False


def test_a_bound_program_without_declared_screens_gets_no_stop_key() -> None:
    """A Grok binding whose `cursor-agent@grok` screens are missing must not fall back to an
    unguarded stop (Stage 2 review, pass A: `/quit Enter Enter` reached a busy Grok pane)."""
    pane = _pane("signed_in_busy_100.txt")
    composers = {k: v for k, v in profile_composers().items() if k != _GROK}

    stop = asyncio.run(
        _terminal(pane, GROK_PROGRAM, composers).graceful_stop(pane.session_id, _PROFILE)
    )

    assert pane.keys == []
    assert stop.detail == GENERATION_UNVERIFIED


@pytest.mark.parametrize(
    ("generation", "name"),
    [
        (CURSOR_PROGRAM, "signed_in_idle_100.txt"),
        (CURSOR_PROGRAM, "signed_in_idle_50.txt"),
        (GROK_PROGRAM, "current_idle_100.txt"),
    ],
)
def test_a_stop_onto_the_other_programs_screen_types_nothing(generation, name) -> None:
    """Bound one way, showing the other program: neither's exit keys go in (pass A, item 4)."""
    pane = _pane(name)

    stop = asyncio.run(_terminal(pane, generation).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == []
    assert stop.detail == GENERATION_UNVERIFIED


def test_a_grok_trust_answer_presses_y_onto_its_own_dialog_only() -> None:
    pane = _pane("trust_100.txt", "trust_100.txt", "trust_100.txt", "signed_in_idle_100.txt")

    answer = asyncio.run(_terminal(pane, GROK_PROGRAM).answer_trust(pane.session_id))

    assert pane.keys == ["y"]
    assert answer.pressed


def test_a_legacy_trust_answer_is_never_typed_onto_a_grok_dialog() -> None:
    """A pane recorded as Cursor that shows Grok's dialog is not answered with Cursor's keys."""
    pane = _pane("trust_100.txt")

    answer = asyncio.run(_terminal(pane, CURSOR_PROGRAM).answer_trust(pane.session_id))

    assert pane.keys == []
    assert answer.pressed is False


def test_a_screen_that_changes_after_the_look_refuses_the_prompt() -> None:
    """Idle when looked at, busy at the guarded look under the key lock: nothing is pasted."""
    pane = _pane("signed_in_idle_100.txt", "signed_in_busy_100.txt")
    terminal = _terminal(pane, GROK_PROGRAM)

    assert asyncio.run(terminal.pane_idle(pane.session_id)) is True
    delivery = asyncio.run(terminal.send_prompt(pane.session_id, "hello"))

    assert delivery.outcome is PromptOutcome.REFUSED
    assert not any("paste-buffer" in call for call in pane.calls)


def test_cursor_agent_reserves_f2_for_grok() -> None:
    """Grok binds F2, so the console's prefix-F2 forward must reach a cursor-agent pane."""
    (cursor,) = [d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent"]
    assert "F2" in cursor.reserved_keys


@pytest.mark.parametrize(
    ("line", "checked_as", "unchecked"),
    [
        ("grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]", "Grok Build", None),
        ("grok 2.0.16", "Grok Build", None),
        ("2026.12.04-3564be9", None, "needs a login"),
        ("cursor-agent 9.9", None, "could not be told"),
        ("", None, "could not be told"),
    ],
)
def test_the_screen_check_reads_the_program_the_alias_runs(line, checked_as, unchecked) -> None:
    """DEC-155 as amended (BL-155): Grok Build is checked over its signed-out screens; legacy
    Cursor still needs a login (OD-1); a line neither declares is never guessed."""
    from remote_agents.application.screen_checks import installed_screens
    from remote_agents.ports.screen_check import InstalledAgent

    (cursor,) = [d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent"]
    assert cursor.screen_check is None
    screens, reason = installed_screens(cursor, InstalledAgent(Path("/bin/x"), "v", line))
    if checked_as is None:
        assert screens is None and unchecked in reason
    else:
        assert reason is None and screens.name == checked_as
        assert screens.screen_check is not None
        assert screens.composer == profile_composers()[_GROK].composer


def _terminal_without_lookup(pane: PromptPane, profiles=None) -> TmuxTerminal:
    """A terminal composed with no `generation_of` at all, as a caller that forgot it would."""
    profile = LaunchProfile(
        "/usr/bin/cursor-agent",
        ("/usr/bin/cursor-agent",),
        {},
        "Cursor",
        graceful_keys=("/quit", "Enter", "Enter"),
    )
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-grok-controls", pane),
        {},
        {_PROFILE: profile} if profiles is None else profiles,
        startup_timeout=0.05,
        composers=profile_composers(),
        trust_dialogs=profile_trust_dialogs(),
        waits=_WAITS,
    )


@pytest.mark.parametrize("name", ["signed_in_idle_100.txt", "current_idle_100.txt"])
def test_with_no_lookup_a_two_program_pane_gets_no_key(name) -> None:
    """BL-151: no lookup used to read every pane as legacy Cursor, so a Grok pane got `/quit`."""
    pane = _pane(name)
    terminal = _terminal_without_lookup(pane)

    stop = asyncio.run(terminal.graceful_stop(pane.session_id, _PROFILE))
    prompt = asyncio.run(terminal.send_prompt(pane.session_id, "hello"))
    trust = asyncio.run(terminal.answer_trust(pane.session_id))

    assert pane.typed == []
    assert stop.detail == GENERATION_UNVERIFIED and stop.live
    assert prompt.outcome is PromptOutcome.REFUSED
    assert prompt.reason is PromptReason.GENERATION_UNVERIFIED
    assert trust.pressed is False


# --- The adopt line, a `/` command with arguments (backlog-sweep Task 3.2). Measured on Grok
# 2.0.25: a bracketed paste, as the guarded send types, opens no command menu and leaves the
# draft as pasted; typed key by key, Grok's fuzzy menu replaces the draft with its highlighted
# entry (`/p` became `/personas`), so `Enter` there would run that entry.

_ADOPT = "/planning:executing-plans --adopt-handoff h-0123456789abcdef0123"


@pytest.mark.parametrize(
    "name",
    ["adopt_line_pasted_160.txt", "adopt_line_pasted_100.txt", "adopt_line_pasted_50.txt"],
)
def test_the_pasted_adopt_line_is_submitted_as_typed(name) -> None:
    descriptor = profile_composers()[_GROK]
    capture = _capture(name)

    assert classify(capture, descriptor) is PaneState.COMPOSING
    assert enter_refusal(capture, descriptor, _ADOPT) is None


@pytest.mark.parametrize(
    ("name", "draft", "first"),
    [
        ("command_menu_open_120.txt", "/", "/memory"),
        ("command_menu_fuzzy_120.txt", "/personas", "/personas"),
    ],
)
def test_an_open_command_menu_is_read_as_the_entry_enter_would_run(name, draft, first) -> None:
    """The menu's highlighted entry is what `Enter` runs. A lone `/` is offered `/memory`, so
    it is refused; the fuzzy menu wrote its entry into the draft, so the two agree."""
    descriptor = profile_composers()[_GROK]
    capture = _capture(name)

    menu = re.search(descriptor.composer.command_menu, _screen(capture, descriptor.composer), re.M)
    assert menu is not None and menu.group("first") == first
    assert composer_draft(capture, descriptor) == draft
    expected = None if draft == first else PromptReason.MENU
    assert enter_refusal(capture, descriptor, draft) is expected
    assert enter_refusal(capture, descriptor, _ADOPT) is not None


def test_a_pasted_bare_command_is_never_submitted_without_a_readable_menu() -> None:
    """With no arguments the menu rule holds: no menu was read, so `Enter` is not pressed."""
    descriptor = profile_composers()[_GROK]
    capture = _capture("command_pasted_bare_160.txt")

    assert enter_refusal(capture, descriptor, "/planning:exec") is PromptReason.MENU


def test_no_grok_screen_without_a_menu_reads_as_one() -> None:
    """Swept over every recorded Grok screen: only the two with the menu open read a menu, and
    every screen with a composer and no menu reads menu-free above its box."""
    descriptor = profile_composers()[_GROK]
    folder = Path(__file__).resolve().parents[3] / "fixtures" / "grok_migration"
    names = sorted(p.name for p in folder.glob("*.txt") if not p.name.startswith("legacy_"))
    menus = {"command_menu_open_120.txt", "command_menu_fuzzy_120.txt"}
    for name in names:
        capture = (folder / name).read_text(encoding="utf-8")
        screen = _screen(capture, descriptor.composer)
        read = re.search(descriptor.composer.command_menu, screen, re.M) is not None
        absent = re.search(descriptor.composer.menu_absent, unstyled(capture)) is not None
        assert read is (name in menus), name
        if name in menus:
            assert not absent, name
        elif re.search(r"^  │ ❯", capture, re.M):
            assert absent, name
