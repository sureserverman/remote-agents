"""The curated Claude Remote Control sequences, their classification, and the bare read."""

from __future__ import annotations

import pathlib
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import profile_composers
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.remote_control import (
    REMOTE_CONTROL_DISCONNECT_KEYS,
    REMOTE_CONTROL_DISMISS_MENU_KEYS,
    REMOTE_CONTROL_ENABLE_KEYS,
    REMOTE_CONTROL_OPEN_MENU_KEYS,
    RemoteControlState,
    classify_remote_control_capture,
    remote_control_menu_is_open,
    remote_control_was_enabled,
)
from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal, _plain
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.remote_control import RemoteControlState as DomainRemoteControlState
from remote_agents.ports.terminal import RemoteControlRefusal, RemoteControlRefused

# Two enums spell these three words, and a test that mixes them fails on `is` while printing
# two values that look identical. `classify_remote_control_capture` above answers in the tmux
# adapter's own `RemoteControlState`; `TmuxTerminal` converts to the domain's before it
# returns (`runtime._remote_control_state`), because the domain's is what the port, the
# record and both surfaces carry. The read below is a port method, so it is asserted against
# the domain's.


def test_remote_control_enable_and_disconnect_interactions_are_fixed() -> None:
    assert REMOTE_CONTROL_ENABLE_KEYS == ("/remote-control", "Enter")
    assert REMOTE_CONTROL_DISCONNECT_KEYS == ("Up", "Up", "Enter")


def test_capture_classification_uses_the_latest_known_transition() -> None:
    capture = "/remote-control is active\nRemote Control disconnected.\n"

    assert classify_remote_control_capture(capture) is RemoteControlState.INACTIVE


def test_capture_classification_fails_closed_for_unknown_output() -> None:
    assert classify_remote_control_capture("Claude Code") is RemoteControlState.UNKNOWN


# --- Reading the pane without typing at it ------------------------------------------------
#
# `remote_control` has always captured and classified before it acts -- that read is what
# lets it refuse a disable from an unreadable pane. Now that one button has to name the
# direction it implies, the *confirm* step needs the same reading with none of the
# consequences, so the terminal exposes the read on its own. The one property worth pinning
# mechanically is that it stays a read: a method that types into somebody's pane while the
# owner is still deciding whether to press the button is the failure this separation exists
# to make impossible.

_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")
_PROFILE = ProfileId("claude")


def _pane(*, dead: str = "0", profile: str = "claude") -> str:
    return "|".join(
        (
            f"ra-{_SESSION}",
            "$1",
            "%3",
            "100",
            dead,
            "",
            "2",
            str(_SESSION),
            "opaque-editor",
            profile,
        )
    )


class _Runner:
    """Answers `list-panes` from a fixed listing and `capture-pane` from a fixed screen."""

    def __init__(self, listing: str, capture: str) -> None:
        self._listing = listing
        self._capture = capture
        self.calls: list[tuple[str, ...]] = []

    async def run(self, *argv: str) -> str:
        self.calls.append(argv)
        if "list-panes" in argv:
            return self._listing
        if "capture-pane" in argv:
            return self._capture
        return ""

    @property
    def keys_sent(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if "send-keys" in call]


def _terminal(runner: _Runner) -> TmuxTerminal:
    profile = LaunchProfile(
        executable="/bin/sh",
        argv=("/bin/sh", "-c", "true"),
        environment={},
        readiness_marker=None,
        graceful_keys=("C-c",),
    )
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-remote-control-read", runner),
        {ProjectId("opaque-editor"): Path("/")},
        {_PROFILE: profile},
        startup_timeout=0.05,
        # The composer is what tells an idle prompt from a dialog or a running turn, and the
        # toggle types only onto an idle one (BL-055), as the relay does (DEC-099).
        composers=profile_composers(),
    )


@pytest.mark.parametrize(
    ("capture", "expected"),
    [
        ("/remote-control is active\n", DomainRemoteControlState.ACTIVE),
        ("Disconnect this session\n", DomainRemoteControlState.ACTIVE),
        (
            "/remote-control is active\nRemote Control disconnected.\n",
            DomainRemoteControlState.INACTIVE,
        ),
        ("Claude Code\n", DomainRemoteControlState.UNKNOWN),
    ],
)
async def test_the_read_classifies_the_same_three_markers_the_toggle_does(
    capture: str, expected: DomainRemoteControlState
) -> None:
    runner = _Runner(_pane(), capture)

    assert await _terminal(runner).remote_control_state(_SESSION) is expected


async def test_the_read_types_nothing_at_the_pane() -> None:
    """The whole point of the separation: a reading costs the owner no keypress."""
    runner = _Runner(_pane(), "/remote-control is active\n")

    await _terminal(runner).remote_control_state(_SESSION)

    assert runner.keys_sent == [], "a read must never send keys into somebody's session"


@pytest.mark.parametrize(
    ("dead", "profile"),
    [("1", "claude"), ("0", "codex")],
)
async def test_a_pane_that_cannot_be_read_answers_unknown_rather_than_guessing(
    dead: str, profile: str
) -> None:
    """A dead pane and a non-Claude pane are both "no reading", which is what UNKNOWN means.

    Deliberately the same guard `remote_control` applies before it types, so the confirm
    screen and the mutation cannot disagree about whether this session is toggleable at all.
    """
    runner = _Runner(_pane(dead=dead, profile=profile), "/remote-control is active\n")

    assert (
        await _terminal(runner).remote_control_state(_SESSION) is DomainRemoteControlState.UNKNOWN
    )
    assert runner.keys_sent == []


# --- Never type at a pane whose menu is not on screen -------------------------------------
#
# `remote_control(INACTIVE)` used to send the open-menu keys, sleep a fixed interval, and then
# send `Up, Up, Enter` on faith. Measured on claude 2.1.269: when no menu is showing, those
# three keys walk the prompt history and **submit** it -- a disposable pane started a real
# Claude turn and began running shell commands, from what the owner pressed as "turn Remote
# Control off". The curated keys are right; what was missing is the proof that they are being
# aimed at a menu.


class _ScriptedRunner(_Runner):
    """A runner whose capture answer changes as the sequence progresses.

    `captures` is consumed one per `capture-pane`, with the last value repeating -- which is
    what lets a test say "the pane shows no menu, and still shows no menu after we asked for
    one", the case that used to reach the arrows.
    """

    def __init__(self, listing: str, captures: list[str]) -> None:
        super().__init__(listing, "")
        self._captures = list(captures)

    async def run(self, *argv: str) -> str:
        self.calls.append(argv)
        if "list-panes" in argv:
            return self._listing
        if "capture-pane" in argv:
            screen = self._captures[0] if len(self._captures) == 1 else self._captures.pop(0)
            # As tmux does: styling only when `-e` asks for it.
            return screen if "-e" in argv else _plain(screen)
        return ""

    @property
    def keys_typed(self) -> tuple[str, ...]:
        """Every key sent, in order, flattened.

        Flat because `TmuxGateway.send_keys` issues one `send-keys` per key -- it resolves the
        *target* once for the sequence, which is a different thing. Order-sensitive and total
        rather than a membership test: `("Up",) in keys` passes on a run that sent the arrows
        and on one that sent them twice, and the defect this file pins is entirely about which
        keys followed which reading.
        """
        return tuple(call[-1] for call in self.calls if "send-keys" in call)


_MENU = (
    "   Remote Control\n"
    "   This session is available in the Claude mobile app and at\n"
    "   https://claude.ai/code/session_01LVuapCEgnwSEb4Z8J7JgZc.\n"
    "     Disconnect this session\n"
    "     Show QR code  Scan with your phone to open this session\n"
    "   ❯ Continue\n"
    "   Enter to select · Esc to continue\n"
)
_PANES = Path(__file__).resolve().parents[3] / "fixtures" / "panes" / "claude"


def _claude(name: str) -> str:
    return (_PANES / f"{name}.txt").read_text(encoding="utf-8")


#: A real idle Claude pane: the only screen the toggle's `/remote-control` + `Enter` may land on.
_NO_MENU = _claude("idle")
_DISCONNECTED = "❯ /remote-control\n  ⎿  Remote Control disconnected.\n"


def test_the_row_must_sit_on_its_own_line_above_the_footer() -> None:
    """One line carrying both markers is the forgery in miniature, and it used to pass.

    The anchoring fixed *where* a match may be; it still accepted a single last line that
    spelled both. Prose does that readily -- "Disconnect this session, then hit Esc to
    continue" is an ordinary sentence. The real menu never does: the row and the footer are
    different rows of a widget.
    """
    assert not remote_control_menu_is_open("Disconnect this session, then hit Esc to continue\n")


def test_the_lookback_is_measured_in_screen_rows_not_in_words() -> None:
    """Blank lines are rows. Filtering them let a row 31 rows up be 'within eight lines'.

    A rendered page with blank-line spacing is exactly that shape, so the window this was
    meant to be was not the window it was.
    """
    far_apart = (
        "     Disconnect this session\n" + "\n" * 30 + "   Enter to select · Esc to continue\n"
    )

    assert not remote_control_menu_is_open(far_apart)


def test_the_menu_predicate_needs_both_of_its_markers() -> None:
    """Fail-closed on purpose: a missing marker means *do not send the arrows*.

    Requiring both the row and the footer costs a disable the day Claude rewords either --
    and that failure is a refusal, which is the direction a guard is allowed to be wrong in.
    """
    assert remote_control_menu_is_open(_MENU)
    assert not remote_control_menu_is_open(_NO_MENU)
    assert not remote_control_menu_is_open(_DISCONNECTED)
    assert not remote_control_menu_is_open("     Disconnect this session\n")
    assert not remote_control_menu_is_open("   Enter to select · Esc to continue\n")


def test_the_menu_markers_are_never_spelled_on_one_line_of_this_module() -> None:
    """The forgery this predicate was rewritten for, kept out by construction.

    Not a substitute for the anchoring below -- a reader of *any* file could still put both
    strings adjacent -- but this module is the one file guaranteed to be on screen whenever
    somebody is working on this guard, which is exactly when they would be toggling panes.
    """
    source = (_REPO_ROOT / "src/remote_agents/adapters/tmux/remote_control.py").read_text()

    assert not any(
        "Disconnect this session" in line and "Esc to continue" in line
        for line in source.splitlines()
    )


async def test_a_disable_whose_menu_never_appears_sends_no_arrows_and_says_unknown() -> None:
    """The defect, pinned. The pane shows no menu before or after the open attempt.

    What must NOT happen is `Up, Up, Enter`: at a bare prompt those keys submit the owner's
    previous message. So the whole sequence list is asserted, and it ends at the open attempt.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _NO_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.UNKNOWN
    assert runner.keys_typed == (
        REMOTE_CONTROL_OPEN_MENU_KEYS + REMOTE_CONTROL_DISMISS_MENU_KEYS
    ), "the arrows were sent at a pane with no menu on it -- at a prompt they submit history"


async def test_a_disable_whose_menu_is_already_open_does_not_ask_for_it_again() -> None:
    """Asking twice is what closed it. `Enter` on the open menu selects its resting `Continue`.

    That is the exact path the live drill took: enable found the pane already connected and
    left the menu up, the disable sent the open keys at an open menu and dismissed it, and the
    arrows then landed on the prompt.
    """
    # The first sees the menu; the next two are the proofs a settle apart (one frame is not
    # proof); the fourth is read under the key lock with the arrows, and the fifth and sixth
    # before the second and third arrow; the seventh is the result.
    runner = _ScriptedRunner(_pane(), [*[_MENU] * 6, _DISCONNECTED])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.INACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_DISCONNECT_KEYS


async def test_a_disable_opens_the_menu_when_it_is_closed_and_then_uses_it() -> None:
    # The prompt, then the prompt again before the open-menu `Enter`, then the menu for the two
    # proofs, the locked read and the two reads between the arrows; then the result.
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _NO_MENU, *[_MENU] * 5, _DISCONNECTED])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.INACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS + REMOTE_CONTROL_DISCONNECT_KEYS


async def test_an_enable_that_finds_the_menu_closes_it_rather_than_leaving_it_up() -> None:
    """A connected pane reads UNKNOWN, so *on* is proposed and the enable keys open the menu.

    Measured: `/remote-control` + Enter enables a disconnected pane, and opens the status menu
    on a connected one. The second case is a no-op that must not cost the owner a menu sitting
    over their work -- so it is dismissed with `Escape`, which types nothing, and reported for
    what it is.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert result is DomainRemoteControlState.ACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS + REMOTE_CONTROL_DISMISS_MENU_KEYS


async def test_an_enable_of_a_disconnected_pane_is_unchanged() -> None:
    """The path that always worked, pinned so the guard above cannot quietly break it."""
    active = "❯ /remote-control\n  /remote-control is active · Continue here, on your phone\n"
    runner = _ScriptedRunner(_pane(), [_NO_MENU, active])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert result is DomainRemoteControlState.ACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS


_ENABLED = "❯ /remote-control\n  /remote-control is active · Continue here, on your phone\n"


async def test_a_disable_that_enabled_a_disconnected_pane_reports_what_it_actually_did() -> None:
    """The open-menu keys **are** the enable keys, and on a disconnected pane they enable.

    `REMOTE_CONTROL_OPEN_MENU_KEYS` and `REMOTE_CONTROL_ENABLE_KEYS` are the same tuple,
    because `/remote-control` is one command whose meaning depends on the pane: it opens the
    status menu on a connected session and turns Remote Control *on* for a disconnected one.
    A connected-and-idle pane and a disconnected-and-idle pane print nothing and are
    indistinguishable before the keys, so a disable aimed at the second one enables it.

    That side effect cannot be prevented -- refusing to send the keys at an unreadable pane
    is what made the toggle unable to reach *off* at all. What it must not do is **lie**. This
    method used to answer a hardcoded UNKNOWN here, throwing away a capture that plainly said
    `/remote-control is active`; the record then stored "nothing happened" while the session
    had just become remotely drivable, and the surface showed the owner the wrong thing.

    Reporting the truth also makes it self-correcting: the record moves to ACTIVE, the next
    press finds the menu, and that one disables. Found by the Stage 1 gate's Tier-2 review.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _ENABLED])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.ACTIVE, (
        "a disable that enabled the pane must say so -- UNKNOWN reads as 'nothing happened'"
    )
    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS, "and the arrows still never fly"


# --- The markers must come from a menu, not from text that happens to contain them ---------
#
# The first version of this predicate was `all(marker in capture for marker in markers)` over
# the whole capture. Both markers sit on **one line of this project's own source**, so any
# Claude pane showing `remote_control.py` -- or this test file, or the acceptance document, or
# a grep hit, or a diff of any of them -- satisfied it. The owner's sessions run *in this
# repository*. A press of "turn it off" against such a pane would have found the guard
# satisfied, sent `Up, Up, Enter` at a bare prompt, and submitted their last message.
#
# The real menu is a bottom-anchored widget: its footer is the last thing on the screen,
# because it replaces Claude's input box while it is up. Text being *displayed* is followed by
# that input box. That is the difference the predicate now reads, and it is structural rather
# than lexical.

_REPO_ROOT = Path(__file__).resolve().parents[4]


#: A pane's height, for the window this sweep slides. Twenty-four is the conventional default
#: and the drill's panes run at it; the exact number matters less than that the sweep looks at
#: *windows* rather than at whole files.
_PANE_ROWS = 24


def _tracked_text_files() -> list[pathlib.Path]:
    from subprocess import run

    listed = run(
        ["git", "ls-files"], cwd=_REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    return [_REPO_ROOT / name for name in listed]


def test_no_window_of_any_tracked_file_reads_as_a_menu() -> None:
    """The forgery sweep, done the way a pane actually shows a file.

    Reading whole files only ever exercised each file's *last* line, which is not the threat:
    a pane shows a **window**. This slides one pane-height window down every tracked file and
    asserts that none of them reads as a menu on screen.

    It found what the whole-file version could not -- the acceptance document's own verbatim
    transcript of the menu, which ends a window at its footer and passed. That block is now
    written with its footer marker broken, and this test is what keeps the next verbatim
    transcript from quietly re-arming the guard against the repository it guards.
    """
    offenders = []
    for path in _tracked_text_files():
        try:
            lines = path.read_text().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for end in range(len(lines)):
            window = "\n".join(lines[max(0, end - _PANE_ROWS + 1) : end + 1]) + "\n"
            if remote_control_menu_is_open(window):
                offenders.append(f"{path.relative_to(_REPO_ROOT)}:{end + 1}")
                break

    assert offenders == [], (
        "a pane displaying these would license `Up, Up, Enter` at whatever is on screen: "
        f"{offenders}"
    )


def test_the_menu_is_recognised_by_its_footer_being_last_and_its_row_being_near() -> None:
    assert remote_control_menu_is_open(_MENU)
    assert remote_control_menu_is_open(_MENU + "\n\n   \n"), "trailing blank lines are not content"


@pytest.mark.parametrize(
    "capture",
    [
        pytest.param(_MENU + "❯ \n  ⏵⏵ auto mode on\n", id="menu-text-with-the-prompt-below-it"),
        pytest.param(
            "   Enter to select · Esc to continue\n", id="footer-alone-with-no-disconnect-row"
        ),
        pytest.param(
            "     Disconnect this session\n"
            + "x\n" * 12
            + "   Enter to select · Esc to continue\n",
            id="row-too-far-above-the-footer",
        ),
        pytest.param(_NO_MENU, id="an-ordinary-prompt"),
        pytest.param(_DISCONNECTED, id="the-disconnected-line"),
        pytest.param("", id="nothing-at-all"),
    ],
)
def test_anything_that_is_not_a_menu_on_screen_is_refused(capture: str) -> None:
    assert not remote_control_menu_is_open(capture)


_REWORDED_MENU = (
    "   Remote Control\n"
    "   This session is available in the Claude mobile app.\n"
    "     Disconnect this session\n"
    "   ❯ Continue\n"
    "   Enter to choose · Esc to go back\n"
)


async def test_an_enable_puts_away_a_menu_it_does_not_recognise() -> None:
    """Fail-closed on the *keys* must not mean fail-open on the owner's screen.

    The predicate that licenses the arrows is deliberately strict, so the day Claude rewords
    the menu it stops being recognised. If the enable path keyed its `Escape` off that same
    predicate, a reword would leave the status menu sitting over the owner's work -- and the
    next thing this project sends that pane is a graceful stop's `/exit` + `Enter`, which the
    open menu would swallow, selecting its resting *Continue* instead of exiting.

    So the dismiss is keyed off the *enable banner's absence* rather than off recognising a
    menu. We typed `/remote-control` ourselves and the two documented outcomes are the banner
    or the menu; anything that is not the banner gets an `Escape`, which dismisses a menu and
    costs nothing at a prompt. No second marker to forge, which is what the broader predicate
    this replaced would have been.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _REWORDED_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS + REMOTE_CONTROL_DISMISS_MENU_KEYS
    assert result is DomainRemoteControlState.ACTIVE, (
        "the row is still on screen, so the pane is still connected -- say so"
    )


async def test_an_enable_that_produced_nothing_recognisable_still_tidies_up() -> None:
    """Same rule, and here it is the only thing standing between a stray screen and a stop."""
    runner = _ScriptedRunner(_pane(), [_NO_MENU, "something we have never seen\n"])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS + REMOTE_CONTROL_DISMISS_MENU_KEYS
    assert result is DomainRemoteControlState.UNKNOWN


async def test_the_arrows_need_the_menu_on_two_consecutive_reads() -> None:
    """One frame is not proof. A capture is a picture of a pane mid-repaint as readily as of a
    settled one, and Claude's renderer erases its dynamic region before rewriting it -- so a
    single frame can show the transcript's last line as the screen's last line. Two reads a
    settle apart cannot both land in that gap.

    This is the cheapest defence against the class Critical 1 belongs to, and unlike the
    marker anchoring it does not depend on any string at all.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _MENU, _NO_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert REMOTE_CONTROL_DISCONNECT_KEYS[0] not in runner.keys_typed, (
        "one frame showing a menu is not two"
    )
    assert result is DomainRemoteControlState.UNKNOWN


async def test_a_disable_puts_away_a_menu_it_could_not_use() -> None:
    """The enable path tidies up after itself; so must this one, and for the same reason.

    A refusal that walks away leaves Claude's status menu sitting over the owner's work, and
    the next thing this project sends that pane is a graceful stop's `/exit` + `Enter`, which
    an open menu swallows -- selecting its resting `Continue` instead of exiting. The stop
    would report success and the agent would still be running.
    """
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _REWORDED_MENU])

    await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS + REMOTE_CONTROL_DISMISS_MENU_KEYS


def test_the_enable_banner_is_read_from_the_tail_not_from_anywhere_on_screen() -> None:
    """The dismiss guard must not inherit the defect the menu guard was rewritten for.

    Two things had to change together. The short form `/remote-control is active` appears in
    this module -- `classify_remote_control_capture` searches for it -- and *within the file's
    last twelve lines*, so tail-anchoring alone still matched a pane displaying the code that
    looks for it. The marker is the banner's full phrase now, which that search does not
    spell.

    The residual is recorded on the function: a file quoting the whole phrase would still
    match. Tolerable here and not on the menu predicate, because this one licenses an `Escape`
    and that one licenses `Up, Up, Enter`.
    """
    source = (_REPO_ROOT / "src/remote_agents/adapters/tmux/remote_control.py").read_text()

    assert "/remote-control is active" in source, "the short form is still searched for here"
    assert not remote_control_was_enabled(source), "and must not be mistaken for the banner"
    assert remote_control_was_enabled(_ENABLED)


# --- The toggle types only into an idle composer (BL-055) ----------------------------------------
#
# `/remote-control` + `Enter`, sent into an approval dialog, is an `Enter` on the dialog's resting
# yes option: an approval nobody gave (DEC-063's never-approve clause). Sent into a running turn
# it queues a command the owner did not type. So both the enable keys and the open-menu keys go
# only onto a capture that classifies IDLE -- taken under the key lock, styled, so Claude's dim
# suggestion is no draft.


@pytest.mark.parametrize(
    ("screen", "reason"),
    [
        ("dialog_approval", RemoteControlRefusal.ASKING),
        ("busy", RemoteControlRefusal.BUSY),
        ("busy_plan_status", RemoteControlRefusal.BUSY),
        ("composed", RemoteControlRefusal.COMPOSING),
    ],
)
@pytest.mark.parametrize(
    "desired", [DomainRemoteControlState.ACTIVE, DomainRemoteControlState.INACTIVE]
)
async def test_a_refusal_at_a_dialog_busy_or_drafting_pane_says_why_and_types_nothing(
    screen: str, reason: RemoteControlRefusal, desired: DomainRemoteControlState
) -> None:
    """BL-109: the refused capture is in hand, so the refusal names what it saw.

    A bare UNKNOWN here told the owner nothing and cleared the stored reading, though the pane
    was left exactly as it was.
    """
    runner = _ScriptedRunner(_pane(), [_claude(screen)])

    with pytest.raises(RemoteControlRefused) as refused:
        await _terminal(runner).remote_control(_SESSION, desired)

    assert refused.value.reason is reason
    assert runner.keys_typed == (), f"keys reached a pane showing {screen}"


@pytest.mark.parametrize(
    "desired", [DomainRemoteControlState.ACTIVE, DomainRemoteControlState.INACTIVE]
)
async def test_a_refusal_at_an_unrecognised_screen_says_so_and_types_nothing(
    desired: DomainRemoteControlState,
) -> None:
    runner = _ScriptedRunner(_pane(), ["something we have never seen\n"])

    with pytest.raises(RemoteControlRefused) as refused:
        await _terminal(runner).remote_control(_SESSION, desired)

    assert refused.value.reason is RemoteControlRefusal.UNRECOGNISED
    assert runner.keys_typed == ()


async def test_a_dialog_raised_mid_sequence_refuses_as_composing_and_sends_no_enter() -> None:
    """`/remote-control` went in, then a dialog came up before its `Enter`: the composer now
    holds the command, and Remote Control did not change."""
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _claude("dialog_approval")])

    with pytest.raises(RemoteControlRefused) as refused:
        await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert refused.value.reason is RemoteControlRefusal.COMPOSING
    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS[:1], "the Enter followed the dialog"


@pytest.mark.parametrize("screen", ["idle_suggestion", "idle_multiline_status"])
async def test_an_idle_pane_with_a_suggestion_or_a_long_status_line_gets_the_enable_keys(
    screen: str,
) -> None:
    """Both read COMPOSING or UNKNOWN from a plain capture before 0.47.x, and refused."""
    runner = _ScriptedRunner(_pane(), [_claude(screen)])

    await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert runner.keys_typed[: len(REMOTE_CONTROL_ENABLE_KEYS)] == REMOTE_CONTROL_ENABLE_KEYS


async def test_the_screen_that_licenses_the_keys_is_a_styled_capture() -> None:
    runner = _ScriptedRunner(_pane(), [_claude("idle_suggestion")])

    await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    first_key = next(i for i, call in enumerate(runner.calls) if "send-keys" in call)
    judged = [call for call in runner.calls[:first_key] if "capture-pane" in call]
    assert judged and "-e" in judged[-1], "a dim suggestion is only told from a draft when styled"


def test_a_terminal_without_a_composer_types_nothing_at_all() -> None:
    """No composer means nothing can tell an idle prompt from a dialog, so nothing licenses keys."""
    import asyncio

    runner = _ScriptedRunner(_pane(), [_claude("idle")])
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-remote-control-read", runner),
        {ProjectId("opaque-editor"): Path("/")},
        {},
        startup_timeout=0.05,
    )

    state = asyncio.run(terminal.remote_control(_SESSION, DomainRemoteControlState.ACTIVE))

    assert state is DomainRemoteControlState.UNKNOWN
    assert runner.keys_typed == ()


# --- The markers read from real styled captures ---------------------------------------------------
#
# Captured 2026-09-23 on claude 2.1.280 (session ids redacted to zeros). The toggle now judges a
# styled capture, and the banner's phrase is split by a colour change mid-marker
# (`/remote-control is active\x1b[38;5;246m · Continue here`) and followed by an OSC 8 link, so
# the markers are read from `_plain(capture)`. The menu fixture's footer is stored broken
# (`Esc to {continue}`), as the acceptance document's is: a pane displaying this file must not
# read as a menu (`test_no_window_of_any_tracked_file_reads_as_a_menu`).

_REMOTE_CONTROL_PANES = Path(__file__).resolve().parents[3] / "fixtures" / "panes"


def _real_menu() -> str:
    stored = (_REMOTE_CONTROL_PANES / "remote_control" / "claude_menu.txt").read_text()
    return stored.replace("Esc to {continue}", "Esc to continue")


def test_the_real_banner_is_read_only_once_its_styling_is_removed() -> None:
    styled = _claude("idle_remote_control_enabled")

    assert not remote_control_was_enabled(styled), "the colour change splits the marker"
    assert remote_control_was_enabled(_plain(styled))
    assert classify_remote_control_capture(_plain(styled)) is RemoteControlState.ACTIVE


def test_the_real_disconnected_line_and_menu_read_through_their_styling() -> None:
    disconnected = _plain(_claude("idle_remote_control_disconnected"))

    assert classify_remote_control_capture(disconnected) is RemoteControlState.INACTIVE
    assert remote_control_menu_is_open(_plain(_real_menu()))


async def test_an_idle_pane_already_showing_the_real_banner_is_left_alone() -> None:
    """Already on: nothing typed, and the answer is what the pane says."""
    runner = _ScriptedRunner(_pane(), [_claude("idle_remote_control_enabled")])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert result is DomainRemoteControlState.ACTIVE
    assert runner.keys_typed == ()


async def test_an_idle_disconnected_pane_is_enabled_and_needs_no_tidying() -> None:
    runner = _ScriptedRunner(
        _pane(),
        [_claude("idle_remote_control_disconnected"), _claude("idle_remote_control_enabled")],
    )

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert result is DomainRemoteControlState.ACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS


async def test_no_arrow_goes_to_a_menu_gone_by_the_read_taken_under_the_lock() -> None:
    """Two reads proved the menu; the third, taken with the arrows under the key lock, did not.

    A stop from the other surface landing between the proofs and the arrows would have closed
    the menu, and `Up, Up, Enter` at the prompt submits the owner's last message.
    """
    runner = _ScriptedRunner(_pane(), [_MENU, _MENU, _MENU, _NO_MENU])

    await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert REMOTE_CONTROL_DISCONNECT_KEYS[0] not in runner.keys_typed


class _OldMarker:
    """A turn marker started long ago: the hook said a turn is running, nothing ended it."""

    def start(self, session_id: str) -> None: ...

    def end(self, session_id: str) -> None: ...

    def started_at(self, session_id: str):
        from datetime import UTC, datetime, timedelta

        return datetime.now(UTC) - timedelta(seconds=60)

    def sessions(self) -> tuple[str, ...]:
        return ()


async def test_nothing_is_typed_into_a_marked_turn_still_streaming() -> None:
    """BL-108 for the toggle: Claude streams with an idle-looking screen; its marker says busy."""
    streaming = (_PANES.parent / "turn_states" / "claude" / "streaming_answer.txt").read_text(
        encoding="utf-8"
    )
    runner = _ScriptedRunner(_pane(), [streaming])
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-remote-control-read", runner),
        {},
        {},
        startup_timeout=0.05,
        composers=profile_composers(),
        turn_markers=_OldMarker(),
    )

    with pytest.raises(RemoteControlRefused) as refused:
        await terminal.remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert refused.value.reason is RemoteControlRefusal.BUSY
    assert runner.keys_typed == ()


# --- A key step after keys reached the pane is a read, never a refusal (Stage 2 gate) ----------
#
# "Not changed" is true only while nothing has been typed. Once `/remote-control` + `Enter` went
# in, Remote Control may have changed, so a held lock or an interrupted sequence after that point
# answers with what the pane was last read to say -- a reading -- and never with a refusal.


def _lock_held_from(monkeypatch, acquisition: int) -> None:
    """The pane's key lock is free for the first `acquisition - 1` holds, then held elsewhere."""
    from remote_agents.adapters.tmux import gateway as gateway_module
    from remote_agents.adapters.tmux.key_lock import KeysBusy

    count = 0

    class Lock:
        async def __aenter__(self):
            nonlocal count
            count += 1
            if count >= acquisition:
                raise KeysBusy("another sender holds this pane's keys")

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(gateway_module.TmuxGateway, "_keys_for", lambda self, session: Lock())


async def test_a_held_lock_at_the_enable_tidy_up_answers_a_reading_not_a_refusal(
    monkeypatch,
) -> None:
    """The enable keys went in; the banner was not seen; the dismiss met a held lock."""
    _lock_held_from(monkeypatch, 2)
    runner = _ScriptedRunner(_pane(), [_claude("idle_remote_control_disconnected"), _NO_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.ACTIVE)

    assert result is DomainRemoteControlState.UNKNOWN
    assert runner.keys_typed == REMOTE_CONTROL_ENABLE_KEYS


async def test_a_held_lock_at_the_disable_tidy_up_answers_a_reading_not_a_refusal(
    monkeypatch,
) -> None:
    """The open-menu keys -- the enable keys -- went in, no menu came, the dismiss met a lock."""
    _lock_held_from(monkeypatch, 2)
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _NO_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.UNKNOWN
    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS


async def test_a_held_lock_at_the_arrows_answers_the_menu_s_reading(monkeypatch) -> None:
    """Two reads proved the menu; the arrows' hold met another sender. The menu says connected."""
    _lock_held_from(monkeypatch, 2)
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _MENU, _MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.ACTIVE
    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS


async def test_a_menu_gone_after_the_first_arrow_answers_a_reading() -> None:
    """The first `Up` went, then the menu was gone: a reading, not "the composer holds text"."""
    # Guard and pre-`Enter` reads, two settle reads, the arrows' guard, then the re-check.
    runner = _ScriptedRunner(_pane(), [_NO_MENU, _NO_MENU, _MENU, _MENU, _MENU, _NO_MENU])

    result = await _terminal(runner).remote_control(_SESSION, DomainRemoteControlState.INACTIVE)

    assert result is DomainRemoteControlState.UNKNOWN
    assert runner.keys_typed == REMOTE_CONTROL_OPEN_MENU_KEYS + REMOTE_CONTROL_DISCONNECT_KEYS[:1]


def _temporary_pane(tmp_path: Path, monkeypatch, runner):
    from remote_agents.adapters.agents.cursor import descriptor
    from remote_agents.adapters.tmux.control_pane import TemporaryControlPane, TemporaryPaneSettings

    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
    settings = TemporaryPaneSettings("a-control", tmp_path / "folder", ("/tools/cursor-agent",))
    return TemporaryControlPane(settings, descriptor(), runner=runner)


async def test_with_no_control_socket_nothing_is_run(tmp_path: Path, monkeypatch) -> None:
    runner = _Runner("", "")
    pane = _temporary_pane(tmp_path, monkeypatch, runner)
    assert pane.has_leftover() is False
    assert await pane.end_leftover() is False
    assert runner.calls == []


async def test_a_socket_whose_server_is_gone_is_cleared_and_nothing_fails(
    tmp_path: Path, monkeypatch
) -> None:
    class _NoServer(_Runner):
        async def run(self, *argv: str) -> str:
            await super().run(*argv)
            raise RuntimeError("no server running")

    runner = _NoServer("", "")
    pane = _temporary_pane(tmp_path, monkeypatch, runner)
    pane._socket_path.parent.mkdir()
    pane._socket_path.touch()
    assert pane.has_leftover() is True
    assert await pane.end_leftover() is False
    assert not pane._socket_path.exists()
    assert {call[3] for call in runner.calls} == {"list-panes", "kill-session"}


def test_a_temporary_pane_on_macos_is_verified_from_the_process_table(
    tmp_path: Path, monkeypatch
) -> None:
    from mac_processes import mac_process

    from remote_agents.adapters.agents.running_program import running_program
    from remote_agents.adapters.tmux.control_pane import _runs_program

    program = tmp_path / "agent-host"
    program.write_text("#!/bin/sh\necho 'grok 2.0.25 (d45bc0d81417)'\n")
    program.chmod(0o755)
    proc = mac_process(monkeypatch, tmp_path, 61, program)

    def program_of(pid: int) -> str | None:
        return running_program(pid, proc=proc)

    assert _runs_program(61, r"grok \d+", program_of)
    assert not _runs_program(61, r"Python \d+", program_of)
    program.unlink()
    assert not _runs_program(61, r"grok \d+", program_of)
