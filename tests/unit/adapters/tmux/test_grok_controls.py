"""Grok Build's terminal controls for `cursor-agent` panes (Stage 2, Task 2.2).

A pane is read and typed into only once it was verified to run Grok (Task 2.1, DEC-177). An
unverified pane gets nothing: no prompt, no stop keys, no trust answer.

Every capture replayed here was measured on a real pane (`tests/fixtures/grok_migration/`,
Stage 1 Task 1.1 and the wrapped drafts of 2026-12-07). The expected state of each comes from
the action `terminal.json` records for it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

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
    main_area,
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
    COMPOSER_HOLDS_TEXT,
    GENERATION_UNVERIFIED,
    NOT_IDLE,
    TURN_RUNNING,
    PromptOutcome,
    PromptReason,
)

from .test_send_prompt import PromptPane

_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "grok_migration"
_GROK = "cursor-agent"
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


@pytest.mark.parametrize("name", ["current_idle_100.txt", "current_trust_100.txt"])
def test_the_grok_controls_never_read_another_program_s_screen_as_idle_or_answerable(name) -> None:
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


# --- terminal: only a verified pane gets a key --------------------------------------------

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
        "Grok Build",
        graceful_keys=("C-d", "C-d"),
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


def test_the_owners_stop_ends_a_running_grok_turn() -> None:
    """Measured on 2.0.25: the turn's command ends with it and the exit is clean
    (`docs/acceptance-2026-12-21-grok-quit-mid-turn.md`)."""
    pane = _pane("signed_in_busy_100.txt", "exit_confirm_100.txt", "exit_confirm_100.txt")

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["C-d", "C-d"]


def _screens(*screens: str) -> PromptPane:
    return PromptPane(list(screens), profile="cursor-agent")


def _with_draft(screen: str) -> str:
    """The screen with text the owner typed in its box."""
    drafted, count = re.subn(r"│ ❯ {8}", "│ ❯ and now", screen)
    assert count == 1
    return drafted


def _quoting(screen: str, sentence: str) -> str:
    """The screen with the sentence in its transcript, directly above the box."""
    head, box, foot = screen.rpartition("  ╭")
    return f"{head}     {sentence}\n{box}{foot}"


@pytest.mark.parametrize(
    "screen",
    [
        _capture("signed_in_busy_100.txt"),
        # Not a turn at all: the transcript only says the words a running one draws.
        _quoting(_capture("signed_in_idle_100.txt"), "press Ctrl+c:cancel"),
    ],
)
def test_no_stop_is_sent_onto_text_the_owner_typed_while_a_turn_runs(screen: str) -> None:
    pane = _screens(_with_draft(screen), _capture("exit_confirm_100.txt"))

    observation = asyncio.run(
        _terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE)
    )

    assert pane.keys == []
    assert observation.detail == COMPOSER_HOLDS_TEXT


def test_the_exit_notice_quoted_on_the_screen_is_not_the_notice() -> None:
    """The second key is sent on Grok's own hint row alone: a transcript line and a session's
    title in the sidebar may both hold the sentence, over a card that came up between the keys."""
    sentence = "Ctrl+d:press again to quit"
    quoted = _quoting(_capture("signed_in_idle_100.txt"), sentence)
    titled = _capture("wide_idle_183.txt").replace(f"{'Saved session 2':<28}", f"{sentence:<28}")
    assert sentence in titled
    for screen in (quoted, titled):
        pane = _screens(_capture("signed_in_idle_100.txt"), screen, screen)
        asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))
        assert pane.keys == ["C-d"]
        assert classify(screen, profile_composers()[_GROK]) is PaneState.IDLE


@pytest.mark.parametrize("hint", ["Ctrl+d:press again to quit", "Ctrl+c:cancel"])
def test_a_hint_in_a_card_a_thought_or_the_box_is_not_grok_s_hint_row(hint: str) -> None:
    """Those rows start two columns in as well, behind a `┃` or the box's own `│`."""
    descriptor = profile_composers()[_GROK]
    idle = _capture("signed_in_idle_100.txt")
    thought = _quoting(idle, "").replace("     \n", f"  ┃  │ echo {hint}\n", 1)
    typed, count = re.subn(r"│ ❯ {40}", f"│ ❯ why {hint}".ljust(43), idle)
    assert hint in thought and count == 1

    assert classify(thought, descriptor) is PaneState.IDLE
    assert classify(typed, descriptor) is PaneState.COMPOSING


def test_a_wide_pane_s_own_exit_notice_is_the_notice() -> None:
    wide = "wide_exit_confirm_183.txt"
    pane = _pane("wide_idle_183.txt", wide, wide)

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys == ["C-d", "C-d"]


def test_a_kept_look_holds_none_of_the_owner_s_other_sessions() -> None:
    pane = _pane("wide_idle_183.txt")

    look = asyncio.run(_terminal(pane, GROK_PROGRAM).pane_look(pane.session_id))

    assert look is not None and "Saved session" not in look.screen


def test_a_rollover_s_stop_never_ends_a_running_grok_turn() -> None:
    pane = _pane("signed_in_busy_100.txt", "exit_confirm_100.txt")

    observation = asyncio.run(
        _terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE, only_if_idle=True)
    )

    assert pane.keys == []
    assert observation.detail == NOT_IDLE


def test_an_exit_not_measured_mid_turn_is_not_sent_into_one() -> None:
    declared = profile_composers()[_GROK]
    unmeasured = replace(declared, composer=replace(declared.composer, exit_ends_turn=False))
    pane = _pane("signed_in_busy_100.txt", "exit_confirm_100.txt")

    observation = asyncio.run(
        _terminal(pane, GROK_PROGRAM, {_GROK: unmeasured}).graceful_stop(pane.session_id, _PROFILE)
    )

    assert pane.keys == []
    assert observation.detail == TURN_RUNNING


def test_the_declared_exit_is_the_recorded_verdict() -> None:
    record = (
        Path(__file__).resolve().parents[4] / "docs/acceptance-2026-12-21-grok-quit-mid-turn.md"
    )
    verdict = record.read_text(encoding="utf-8").split("\nVerdict: ")[1].split("\n")[0]
    composer = profile_composers()[_GROK].composer

    assert composer.exit_ends_turn is (verdict == "closes cleanly")
    assert composer.interrupt == ()


@pytest.mark.parametrize("columns", [100, 50])
def test_a_stop_reaches_a_grok_pane_that_shows_only_a_suggestion(columns: int) -> None:
    """The suggestion is not the owner's text: a stop refused over it named a draft nobody typed."""
    pane = _pane(f"suggestion_{columns}.txt")

    asyncio.run(_terminal(pane, GROK_PROGRAM).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys


@pytest.mark.parametrize(
    ("name", "detail"),
    [
        ("signed_in_draft_100.txt", None),
        ("suggestion_typed_over_100.txt", None),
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
    """A Grok binding whose declared screens are missing must not fall back to an unguarded
    stop (Stage 2 review, pass A: `/quit Enter Enter` reached a busy Grok pane)."""
    pane = _pane("signed_in_busy_100.txt")
    composers = {k: v for k, v in profile_composers().items() if k != _GROK}

    stop = asyncio.run(
        _terminal(pane, GROK_PROGRAM, composers).graceful_stop(pane.session_id, _PROFILE)
    )

    assert pane.keys == []
    assert stop.detail == GENERATION_UNVERIFIED


@pytest.mark.parametrize("generation", [CliGeneration("cursor"), CliGeneration("vim")])
def test_a_pane_bound_to_another_program_gets_no_key(generation) -> None:
    """A reading the profile does not declare is no licence, even over Grok's idle screen."""
    pane = _pane("signed_in_idle_100.txt")
    terminal = _terminal(pane, generation)

    stop = asyncio.run(terminal.graceful_stop(pane.session_id, _PROFILE))
    prompt = asyncio.run(terminal.send_prompt(pane.session_id, "hello"))

    assert pane.typed == []
    assert stop.detail == GENERATION_UNVERIFIED and stop.live
    assert prompt.reason is PromptReason.GENERATION_UNVERIFIED


def test_a_grok_trust_answer_presses_y_onto_its_own_dialog_only() -> None:
    pane = _pane("trust_100.txt", "trust_100.txt", "trust_100.txt", "signed_in_idle_100.txt")

    answer = asyncio.run(_terminal(pane, GROK_PROGRAM).answer_trust(pane.session_id))

    assert pane.keys == ["y"]
    assert answer.pressed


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
    ("line", "checked"),
    [
        ("grok 2.0.15 (f5c6f2a85b5a, public 1.0.106) [unified]", True),
        ("grok 2.0.16", True),
        ("2026.12.04-3564be9", False),
        ("cursor-agent 9.9", False),
        ("", False),
    ],
)
def test_the_screen_check_runs_only_while_the_alias_reads_as_grok(line, checked) -> None:
    """Grok Build is checked over its signed-out screens (BL-155); any other line is never
    guessed."""
    from remote_agents.application.screen_checks import UNTOLD, unchecked_reason
    from remote_agents.ports.screen_check import InstalledAgent

    (cursor,) = [d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent"]
    assert cursor.screen_check is not None
    reason = unchecked_reason(cursor, InstalledAgent(Path("/bin/x"), "v", line))
    assert reason == (None if checked else UNTOLD)


def _terminal_without_lookup(pane: PromptPane, profiles=None) -> TmuxTerminal:
    """A terminal composed with no `generation_of` at all, as a caller that forgot it would."""
    profile = LaunchProfile(
        "/usr/bin/cursor-agent",
        ("/usr/bin/cursor-agent",),
        {},
        "Grok Build",
        graceful_keys=("C-d", "C-d"),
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
def test_with_no_lookup_a_cursor_agent_pane_gets_no_key(name) -> None:
    """BL-151: a terminal composed with no lookup has verified nothing, so it types nothing."""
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


@pytest.mark.parametrize(
    "name",
    [
        "remote_off_120.txt",
        "remote_connected_120.txt",
        "remote_after_first_ended_120.txt",
        "remote_paused_120.txt",
        "remote_other_window_120.txt",
        "remote_remove_confirm_120.txt",
        "remote_off_after_remove_120.txt",
    ],
)
def test_the_remote_control_panel_is_a_dialog_that_no_keyed_path_types_into(name) -> None:
    assert classify(_capture(name), profile_composers()[_GROK]) is PaneState.DIALOG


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
        ("remote_menu_120.txt", "/remote", "/remote"),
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


#: How the captures of the program the alias ran before Grok are named.
_BEFORE_GROK = ("legacy_", "current_")


def test_no_grok_screen_without_a_menu_reads_as_one() -> None:
    """Swept over every recorded Grok screen: only those with the menu open read a menu, and
    every screen with a composer and no menu reads menu-free above its box."""
    descriptor = profile_composers()[_GROK]
    folder = Path(__file__).resolve().parents[3] / "fixtures" / "grok_migration"
    names = sorted(p.name for p in folder.glob("*.txt") if not p.name.startswith(_BEFORE_GROK))
    menus = {
        "command_menu_open_120.txt",
        "command_menu_fuzzy_120.txt",
        "remote_menu_120.txt",
    }
    menus |= {f"suggestion_pasted_over_{columns}.txt" for columns in (100, 50)}
    for name in names:
        capture = (folder / name).read_text(encoding="utf-8")
        screen = _screen(capture, descriptor.composer)
        read = re.search(descriptor.composer.command_menu, screen, re.M) is not None
        shown = unstyled(main_area(capture, descriptor))
        absent = re.search(descriptor.composer.menu_absent, shown) is not None
        assert read is (name in menus), name
        if name in menus:
            assert not absent, name
        elif re.search(r"^  │ ❯", shown, re.M):
            assert absent, name


def test_a_permission_card_reads_as_a_dialog_with_its_keys_or_without() -> None:
    """After an `Esc`, or while a refusal's reason is typed, the card still waits and its hint row
    no longer says `N/M:select`."""
    grok = profile_composers()["cursor-agent"]
    cards = {
        path.stem
        for path in _FIXTURES.glob("*.txt")
        if "reject (type to" in unstyled(path.read_text()) or "(●) ❯" in unstyled(path.read_text())
    }
    assert {
        f"permission_card_{state}_100" for state in ("unfocused", "feedback", "pattern")
    } <= cards
    for path in _FIXTURES.glob("*.txt"):
        screen = path.read_text()
        if path.stem in cards:
            assert classify(screen, grok, "") is PaneState.DIALOG, path.stem
        elif "permission_card" in path.stem:
            assert classify(screen, grok, "") is not PaneState.DIALOG, path.stem
        else:
            assert "Tab:permission" not in unstyled(screen), path.stem
            assert "Enter:send  │  Esc:back" not in unstyled(screen), path.stem
            assert "Enter:save  │  Esc:cancel" not in unstyled(screen), path.stem


def test_managed_open_command_menu_waits_for_a_delayed_menu() -> None:
    idle = _capture("signed_in_idle_100.txt")
    menu = _capture("remote_menu_120.txt")
    pane = PromptPane([idle] * 5 + [menu], profile="cursor-agent")
    terminal = _terminal(pane, GROK_PROGRAM)

    opened = asyncio.run(
        terminal.open_command_menu(
            pane.session_id,
            "/remote",
            lambda screen: "❯" in screen,
            lambda screen: "Control this computer from your phone" in screen,
        )
    )

    assert opened is True
    assert pane.keys == ["/remote", "Enter"]


def test_composition_binds_grok_control_to_the_production_pane_and_lock(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from owned_sockets import owned_socket

    from remote_agents.adapters.agents.cursor import descriptor as cursor_descriptor
    from remote_agents.adapters.agents.cursor.remote_control import GrokRemoteControl
    from remote_agents.adapters.agents.running_program import running_program
    from remote_agents.adapters.tmux.control_pane import PanelControlPane
    from remote_agents.composition.backend import _bind_control_panes
    from remote_agents.production import ProductionPaths

    paths = ProductionPaths.for_home(tmp_path / "home")
    descriptor = cursor_descriptor()
    spec = replace(descriptor.remote_control, control=GrokRemoteControl())
    descriptor = replace(descriptor, remote_control=spec)
    socket_name = owned_socket("bind")
    runtime = SimpleNamespace(
        terminal=object(),
        gateway=SimpleNamespace(socket_name=socket_name),
        executables={_PROFILE: Path("/tools/cursor-agent")},
        environment={
            "HOME": str(paths.home),
            "PATH": "/usr/bin:/bin",
            "TERM": "dumb",
        },
    )

    _bind_control_panes([descriptor], runtime, paths)

    pane = spec.control._pane
    assert isinstance(pane, PanelControlPane)
    temporary = pane._temporary
    suffix = hashlib.sha256(str(_PROFILE).encode()).hexdigest()[:8]
    assert temporary.socket_name == f"{socket_name}-control-{suffix}"
    assert temporary.working_directory == paths.state_directory / "remote-control" / str(_PROFILE)
    assert temporary.argv == ("/tools/cursor-agent",)
    assert temporary.environment["TERM"] == "xterm-256color"
    assert temporary.program_of is running_program, "a pane on macOS would never be verified"
    assert temporary.environment["GROK_CLAUDE_HOOKS_ENABLED"] == "0"
    assert spec.control._lock == paths.state_directory / "remote-control" / f"{_PROFILE}.lock"
    kept = paths.state_directory / "remote-control" / f"{_PROFILE}.reading"
    kept.parent.mkdir(parents=True, mode=0o700)
    kept.write_text("not a reading")
    assert "could not be read" in (asyncio.run(spec.control.status()).reason or "")


def test_a_temporary_pane_process_that_ignores_hangup_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from remote_agents.adapters.tmux import control_pane

    monkeypatch.setattr(control_pane, "_PROCESS_END_SECONDS", 0.05)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import signal, time\n"
                "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
                "print('ready', flush=True)\n"
                "time.sleep(60)\n"
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        info = control_pane._proc_info(process.pid)
        started = info[1] if info is not None else None
        assert control_pane._end_after_hangup(process.pid, started) is True
        process.wait(timeout=5)
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
