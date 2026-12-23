"""The pane-state classifier, against the real captures of `docs/acceptance-2026-09-22-...`.

Every file under `tests/fixtures/panes/<agent>/` was taken from a real pane on the installed build
(Task 1.2 of the prompt-relay plan), and its name says what the screen was showing. The relay types
into a pane only on IDLE, so the property that matters most is one-sided: **no capture that is not
an idle composer may classify as IDLE.** The rest -- that each idle capture does classify as IDLE,
each dialog as DIALOG -- is what makes the relay useful rather than merely safe.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import (
    PaneState,
    classify,
    composer_draft,
    enter_refusal,
    in_shell_mode,
    shell_line_refusal,
    turn_ended,
    unstyled,
)
from remote_agents.ports.provider_descriptor import ProviderDescriptor

_PANES = Path(__file__).resolve().parents[3] / "fixtures" / "panes"

#: The fixture directory is named for the agent; the descriptor for its profile. Grok Build's
#: captures live in `fixtures/grok_migration/`; `test_grok_controls.py` pins each one's state.
_PROFILE = {"claude": "claude", "codex": "codex", "opencode": "opencode"}

#: Captures whose composer is buried under a command menu drawn below it. They are not idle, and
#: the classifier cannot read a draft out of them either, so UNKNOWN is the honest answer.
_MENU_OVER_COMPOSER = {"codex/composed_slash"}

#: OpenCode draws its slash menu as a boxed overlay above the composer, like its other overlays,
#: so it reads as a dialog (BL-166). Before, this capture read COMPOSING with the whole menu taken
#: as its draft, and `Enter` was already refused (`draft_not_seen`).
_MENU_AS_DIALOG = {"opencode/composed_slash"}

#: Shell mode (`!`) is not the prompt composer -- anything submitted there runs as a command --
#: so its composer is deliberately not matched and the screen reads UNKNOWN (Stage 2 gate).
_SHELL_MODE = {
    "claude/composed_shell_mode",
    "codex/composed_shell_mode",
    "codex/composed_shell_mode_0158",
    "codex/composed_shell_mode_0169_wrapped",
    "codex/composed_shell_mode_0174",
    "codex/composed_shell_mode_0174_wrapped",
}


def _descriptor(agent: str):
    return next(
        descriptor
        for descriptor in provider_descriptors()
        if str(descriptor.profile_id) == _PROFILE[agent]
    )


def _captures() -> list[tuple[str, str]]:
    return sorted(
        (path.parent.name, path.stem)
        for path in _PANES.glob("*/*.txt")
        if path.parent.name in _PROFILE
    )


def _expected(agent: str, name: str) -> PaneState:
    if f"{agent}/{name}" in _MENU_OVER_COMPOSER | _SHELL_MODE:
        return PaneState.UNKNOWN
    if f"{agent}/{name}" in _MENU_AS_DIALOG:
        return PaneState.DIALOG
    for prefix, state in (
        ("idle", PaneState.IDLE),
        ("busy", PaneState.BUSY),
        ("dialog", PaneState.DIALOG),
        ("composed", PaneState.COMPOSING),
    ):
        if name.startswith(prefix):
            return state
    raise AssertionError(f"{agent}/{name}.txt does not say what it shows")


def test_the_captures_are_there_to_be_classified() -> None:
    """Vacuity guard: a glob over an empty directory would pass every case below."""
    agents = {agent for agent, _name in _captures()}
    assert agents == set(_PROFILE), agents
    assert len(_captures()) >= 40


@pytest.mark.parametrize(("agent", "name"), _captures(), ids=lambda value: value)
def test_every_capture_classifies_as_its_name_says(agent: str, name: str) -> None:
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")

    assert classify(screen, _descriptor(agent)) is _expected(agent, name)


@pytest.mark.parametrize("capture", sorted(_SHELL_MODE))
def test_every_shell_mode_capture_is_read_as_shell_mode(capture: str) -> None:
    """UNKNOWN alone does not keep a stop out: `graceful_stop` types into an UNKNOWN screen, so
    only `in_shell_mode` stops `/exit Enter` running as a command (Codex 0.158.0 moved its
    `Shell mode` label to a line of its own, and the pattern stopped matching)."""
    agent, name = capture.split("/")
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")

    assert in_shell_mode(screen, _descriptor(agent))


@pytest.mark.parametrize(("agent", "name"), _captures(), ids=lambda value: value)
def test_no_capture_of_another_agent_reads_as_idle(agent: str, name: str) -> None:
    """A declaration matched against the wrong agent's screen must not find an idle composer."""
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")
    for other in _PROFILE:
        if other != agent:
            assert classify(screen, _descriptor(other)) is not PaneState.IDLE, other


@pytest.mark.parametrize("agent", sorted(_PROFILE))
@pytest.mark.parametrize(
    "screen",
    ["", "\n\n\n", "$ ls\nREADME.md  src\n$ ", "Connection to host closed.\n"],
    ids=["blank", "newlines", "a-shell", "unrelated"],
)
def test_a_screen_that_is_not_the_agent_is_unknown(agent: str, screen: str) -> None:
    assert classify(screen, _descriptor(agent)) is PaneState.UNKNOWN


@pytest.mark.parametrize("agent", sorted(_PROFILE))
def test_a_truncated_capture_is_not_idle(agent: str) -> None:
    """The top half of an idle screen, cut before its composer, says nothing about the composer."""
    lines = (_PANES / agent / "idle.txt").read_text(encoding="utf-8").rstrip("\n").splitlines()
    top = "\n".join(lines[: len(lines) // 2])

    assert classify(top, _descriptor(agent)) is not PaneState.IDLE


@pytest.mark.parametrize("agent", sorted(_PROFILE))
def test_a_dialog_wins_over_an_idle_composer_on_the_same_screen(agent: str) -> None:
    """An idle composer with any of this agent's dialogs drawn above it is DIALOG, never IDLE."""
    descriptor = _descriptor(agent)
    idle = (_PANES / agent / "idle.txt").read_text(encoding="utf-8")
    dialogs = sorted((_PANES / agent).glob("dialog_*.txt"))
    assert dialogs, f"no dialog captured for {agent}"

    for path in dialogs:
        dialog = path.read_text(encoding="utf-8")
        assert classify(f"{dialog}\n{idle}", descriptor) is PaneState.DIALOG, path.name


def test_a_descriptor_without_a_composer_is_unknown() -> None:
    from dataclasses import replace

    descriptor = replace(_descriptor("claude"), composer=None)
    idle = (_PANES / "claude" / "idle.txt").read_text(encoding="utf-8")

    assert classify(idle, descriptor) is PaneState.UNKNOWN


@pytest.mark.parametrize(
    ("agent", "draft"),
    [
        ("claude", "Count from 1 to 60, one number per line, then say the word pong.\n"
                   "This second line mentions Enter and C-c as plain words."),
        ("codex", "Write about 300 words on why terminal multiplexers are useful.\n"
                  "Second line, plain words: Enter and C-c."),
        ("opencode", "Write about 300 words on why terminal multiplexers are useful.\n"
                     "Second line, plain words: Enter and C-c."),
    ],
)  # fmt: skip
def test_the_draft_is_read_back_line_for_line(agent: str, draft: str) -> None:
    """What `send_prompt` compares its paste against before it may press Enter."""
    screen = (_PANES / agent / "composed.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor(agent)) == draft


def test_codex_reads_a_draft_back_over_a_wrapped_footer() -> None:
    """0.169 wraps a long model line where 0.168 cut it short (`idle_0169_wrapped.md`)."""
    screen = (_PANES / "codex" / "composed_0169_wrapped.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor("codex")) == "first line of a draft\nsecond line"


@pytest.mark.parametrize("head", ["›", "!"], ids=["composer", "shell"])
def test_codex_reading_a_wrapped_footer_stays_linear_in_the_screen(head: str) -> None:
    """Letting the footer wrap must not make the pattern backtrack over every split of the
    screen: a first draft took 2.5 s on 200 such rows, and the binder reads every few seconds."""
    row = "  " + " · ".join(["word"] * 20)
    screen = f"{head} hi\n" + "\n".join([row] * 400) + "\nan unindented last line"
    started = time.monotonic()

    classify(screen, _descriptor("codex"))
    in_shell_mode(screen, _descriptor("codex"))

    assert time.monotonic() - started < 0.5


def test_codex_may_submit_a_whole_shell_line_over_a_wrapped_footer() -> None:
    """The binder presses Enter only when this says the pasted line is all there, in shell mode."""
    screen = (_PANES / "codex" / "composed_shell_mode_0169_wrapped.txt").read_text(encoding="utf-8")
    line = (
        "!/usr/bin/true bind-thread --activity-dir /tmp/pytest-of-user/pytest-139/"
        "test_codex_permission_presets_0/home/.local/state/remote-agents --session 95f007f9"
        " --nonce abc"
    )

    assert shell_line_refusal(screen, _descriptor("codex"), line) is None


def test_codex_reads_a_draft_back_over_its_0174_rule() -> None:
    """0.174 draws a rule between the draft and the footer (`idle_0174.md`)."""
    screen = (_PANES / "codex" / "composed_0174_wrapped.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor("codex")) == "first line of a draft\nsecond line"


@pytest.mark.parametrize("name", ["composed_shell_mode_0174", "composed_shell_mode_0174_wrapped"])
def test_codex_may_submit_a_whole_shell_line_over_its_0174_rule(name: str) -> None:
    """The binder's line on 0.174, whole on one row and wrapped over two."""
    screen = (_PANES / "codex" / f"{name}.txt").read_text(encoding="utf-8")
    line = (
        "!/usr/bin/true bind-thread --activity-dir /tmp/a/very/long/path/to/the/activity/"
        "directory/of/remote-agents --session 95f007f9 --nonce abc"
    )

    assert in_shell_mode(screen, _descriptor("codex"))
    assert shell_line_refusal(screen, _descriptor("codex"), line) is None


@pytest.mark.parametrize("agent", sorted(_PROFILE))
def test_an_idle_composer_reads_back_an_empty_draft(agent: str) -> None:
    screen = (_PANES / agent / "idle.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor(agent)) == ""


@pytest.mark.parametrize(
    ("agent", "folded"),
    [
        ("claude", "[Pasted text #1]"),
        ("codex", "[Pasted Content 2969 chars]"),
        ("opencode", "[Pasted ~1 lines]"),
    ],
)
def test_a_folded_long_paste_is_read_back_as_its_placeholder(agent: str, folded: str) -> None:
    screen = (_PANES / agent / "composed_long.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor(agent)) == folded


def test_opencode_folds_a_long_cross_root_adopt_request_and_enter_may_be_pressed() -> None:
    """OpenCode 2.6.4 folds a bracketed paste of 167 characters into `[Pasted ~1 lines]`
    (measured 2026-12-20 on a 120-column pane: 150 characters stayed whole, 167 and 200
    folded). A cross-root adopt request with a worktree root is that long, so without the
    fold declared every such rollover failed `not-typed` with a stranded draft."""
    from remote_agents.adapters.tmux.composer import enter_refusal

    screen = (_PANES / "opencode" / "composed_long.txt").read_text(encoding="utf-8")
    text = (
        "run the executing-plans skill with --adopt-handoff h-0123456789abcdef0123"
        " --handoff-root /home/user/dev/ai-tools/staged-planning/.claude/worktrees/"
        "rollover-root-causes"
    )

    assert enter_refusal(screen, _descriptor("opencode"), text) is None


def test_codex_is_busy_whatever_its_working_line_is_headed() -> None:
    """Codex heads the line with its reasoning summary, not always `Working`."""
    busy = (_PANES / "codex" / "busy.txt").read_text(encoding="utf-8")
    planning = busy.replace(
        "• Working (2s • esc to interrupt)", "• Planning edits (9s • esc to interrupt)"
    )
    assert planning != busy, "the busy fixture's working line moved"

    assert classify(planning, _descriptor("codex")) is PaneState.BUSY


def test_codex_is_busy_on_the_hollow_frame_of_its_spinner_too() -> None:
    """Codex 0.155.1 draws the working line's bullet as `•` and `◦` on alternate frames.

    `busy_hollow.txt` is a real `◦` frame taken mid-turn. Matching `•` alone read every other
    frame of a running turn as an idle composer, and the relay typed into it (the live drill's
    Codex cases, 2026-09-23).
    """
    hollow = (_PANES / "codex" / "busy_hollow.txt").read_text(encoding="utf-8")
    assert "◦" in hollow, "the fixture is the hollow frame"

    assert classify(hollow, _descriptor("codex")) is PaneState.BUSY


# --- a turn drawn only in the pane's title ----------------------------------------------------
#
# While Codex 0.155.1 streams its answer the screen is byte-identical to a finished turn, and only
# the title says otherwise: a braille spinner leads it for the whole turn (measured 2026-09-23).


def test_codex_with_a_spinning_title_is_busy_over_an_idle_composer() -> None:
    idle = (_PANES / "codex" / "idle.txt").read_text(encoding="utf-8")

    spinning = "⠋ Count to 150 | workspace"
    assert classify(idle, _descriptor("codex"), spinning) is PaneState.BUSY
    assert classify(idle, _descriptor("codex"), "Count to 150 | workspace") is PaneState.IDLE


def test_claude_s_title_marks_nothing_so_its_idle_composer_stays_idle() -> None:
    idle = (_PANES / "claude" / "idle.txt").read_text(encoding="utf-8")

    assert classify(idle, _descriptor("claude"), "✳ Count 1 to 150") is PaneState.IDLE


def test_a_dialog_still_wins_over_a_spinning_title() -> None:
    dialog = (_PANES / "codex" / "dialog_approval.txt").read_text(encoding="utf-8")

    spinning = "⠋ Run tests | workspace"
    assert classify(dialog, _descriptor("codex"), spinning) is PaneState.DIALOG


# --- Claude's suggested next message is not a draft -----------------------------------------


def test_claude_s_dim_suggestion_reads_as_an_idle_composer_only_when_styled() -> None:
    """After a turn Claude 2.1.280 fills its empty composer with a suggestion, drawn dim.

    As plain text it is a draft like any other, which is why every relayed message to such a
    pane was refused ("the agent's input already holds text") until the relay's captures kept
    their styling (`capture-pane -e`). The fixture is the bottom of a real owner pane.
    """
    styled = (_PANES / "claude" / "idle_suggestion.txt").read_text(encoding="utf-8")
    plain = re.sub(r"\x1b\[[0-9;:?]*[A-Za-z]", "", styled)

    assert classify(styled, _descriptor("claude")) is PaneState.IDLE
    assert classify(plain, _descriptor("claude")) is PaneState.COMPOSING


def _grok() -> ProviderDescriptor:
    return next(d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent")


@pytest.mark.parametrize("columns", [100, 50])
def test_grok_s_italic_suggestion_reads_as_an_idle_composer(columns: int) -> None:
    """Grok 2.0.25 draws its suggested next message in italics, not dim, so a pane left on one
    read COMPOSING, and a message, a stop and a rollover were each refused over text nobody typed.
    Text typed or pasted over it is never italic (2026-12-22, a stand-in model)."""
    grok = _PANES.parent / "grok_migration"
    suggested = (grok / f"suggestion_{columns}.txt").read_text(encoding="utf-8")
    drafts = ("typed", "command", "mention", "pasted", "pasted_lines")

    assert classify(suggested, _grok()) is PaneState.IDLE
    assert classify(unstyled(suggested), _grok()) is PaneState.COMPOSING
    for how in drafts:
        draft = (grok / f"suggestion_{how}_over_{columns}.txt").read_text(encoding="utf-8")
        assert classify(draft, _grok()) is not PaneState.IDLE, how


def test_only_the_style_an_agent_draws_a_suggestion_in_is_read_as_one() -> None:
    """Claude's italics and Grok's dim text are not suggestions, so a draft in them is a draft."""
    claude = (_PANES / "claude" / "idle_suggestion.txt").read_text(encoding="utf-8")
    grok = (_PANES.parent / "grok_migration" / "suggestion_100.txt").read_text(encoding="utf-8")
    row = next(line for line in claude.splitlines() if "❯" in line)
    assert "\x1b[2m" in row and "\x1b[3m" in grok
    claude = claude.replace(row, row.replace("\x1b[2m", "\x1b[3m"))

    assert classify(claude, _descriptor("claude")) is PaneState.COMPOSING
    assert classify(grok.replace("\x1b[3m", "\x1b[2m"), _grok()) is PaneState.COMPOSING


# --- A named session draws its name into the composer's top rule ---------------------------------

_NAMED = (_PANES / "claude" / "idle_named_session.txt").read_text(encoding="utf-8")
_NAMED_SUGGESTION = "❯\xa0\x1b[2msuggested follow-up prompt text\x1b[0m"


def test_a_named_claude_session_is_read_through_the_name_in_its_top_rule() -> None:
    """`──── ra-<id> ─` over the composer read UNKNOWN, so the multitor rollover of 2026-12-13
    waited ten minutes for an idle pane that was idle all along (`predecessor-not-idle`). A typed
    draft and shell mode must read the same under the name as under a bare rule; shell mode most
    of all, since a stop types `/exit Enter` into a screen it does not see as shell mode."""
    assert "─ ra-8cfff524-bd2d-4c69-bdbe-dc4a2218ff63 ─\n" in _NAMED
    assert _NAMED.count(_NAMED_SUGGESTION) == 1, "the named fixture's composer line moved"
    typed = _NAMED.replace(_NAMED_SUGGESTION, "❯\xa0a draft I typed myself")
    shell = _NAMED.replace(_NAMED_SUGGESTION, "!\xa0ls")

    assert classify(_NAMED, _descriptor("claude")) is PaneState.IDLE
    assert classify(typed, _descriptor("claude")) is PaneState.COMPOSING
    assert composer_draft(typed, _descriptor("claude")) == "a draft I typed myself"
    assert in_shell_mode(shell, _descriptor("claude"))
    assert classify(shell, _descriptor("claude")) is PaneState.UNKNOWN


# --- R8: the planning plugin's boxed plan panel is not transcript ---------------------------------

_NAMED_FOOTER = "\x1b[38;5;246m✻\x1b[39m \x1b[38;5;246mBaked for 35s · done 5:59 PM\x1b[39m"
_MARKED = datetime(2026, 12, 4, 12, 23, 0, tzinfo=UTC)
_AFTER_MARK = _MARKED + timedelta(minutes=1)


def test_R8_boxed_panel_reads_idle() -> None:
    """A session whose hook marked a turn reads idle only once the screen shows that turn over:
    the last transcript line above the input box must be Claude's `✻ … · done` footer. Under the
    planning plugin's boxed panel (`╭─ ⚙ <plan> ▐██░▌ … ─╯`) that last line was the panel's
    bottom border, so a marked predecessor whose turn had ended read busy -- the one shape of
    the seven `predecessor-not-idle` rollovers that left a screen. The panel is skipped whole;
    a running turn above it, or an answer with no footer, still reads busy."""
    claude = _descriptor("claude")
    assert _NAMED.count(_NAMED_FOOTER) == 1, "the named fixture's footer moved"
    busy = (_PANES / "claude" / "busy_under_plan_panel.txt").read_text(encoding="utf-8")
    unended = _NAMED.replace(_NAMED_FOOTER, "● An answer still being written")

    assert classify(_NAMED, claude, turn_started_at=_MARKED, now=_AFTER_MARK) is PaneState.IDLE
    assert classify(busy, claude, turn_started_at=_MARKED, now=_AFTER_MARK) is PaneState.BUSY
    assert classify(busy, claude) is PaneState.BUSY
    assert classify(unended, claude, turn_started_at=_MARKED, now=_AFTER_MARK) is PaneState.BUSY
    # A rounded box with no band row in it is answer text, read like any other line.
    unbanded = _NAMED.replace("⚙", "-")
    assert classify(unbanded, claude, turn_started_at=_MARKED, now=_AFTER_MARK) is PaneState.BUSY


def test_R8_only_a_session_exact_hook_s_word_overrides_a_busy_screen() -> None:
    """Codex files a hook event by folder and time (`hook_identity`, DEC-126): a subagent's or a
    hand-started Codex's `completed` lands under the session, so its word is no proof that the
    session's own turn ended. Claude's hook runs in the pane and names its session exactly."""
    from remote_agents.adapters.tmux.composer import idle_by_agent_word
    from remote_agents.ports.provider_descriptor import HookIdentity

    busy = (_PANES / "claude" / "busy.txt").read_text(encoding="utf-8")
    codex_busy = (_PANES / "codex" / "busy_tool.txt").read_text(encoding="utf-8")
    claude, codex = _descriptor("claude"), _descriptor("codex")
    assert codex.activity is not None and codex.activity.identity is HookIdentity.PAYLOAD_THREAD
    assert classify(codex_busy, codex) is PaneState.BUSY

    assert idle_by_agent_word(busy, claude, PaneState.BUSY, _MARKED, None) is True
    assert idle_by_agent_word(codex_busy, codex, PaneState.BUSY, _MARKED, None) is False


def test_a_draft_in_a_truecolour_is_still_a_draft() -> None:
    """`38;2;r;g;b` carries `2`s that are a colour model and a channel, not the dim attribute.

    Closed with a full reset, so a misread `2` would strip only the draft and leave the composer
    to be found empty -- IDLE -- rather than strip everything after it and fall back to the
    plain draft by accident, which is how the first version of this test passed a broken parse.
    """
    styled = (_PANES / "claude" / "composed_styled.txt").read_text(encoding="utf-8")
    coloured = styled.replace(
        "a draft I typed myself", "\x1b[38;2;2;2;2ma draft I typed myself\x1b[0m"
    )
    assert coloured != styled, "the styled draft fixture moved"

    assert classify(coloured, _descriptor("claude")) is PaneState.COMPOSING
    assert composer_draft(coloured, _descriptor("claude")) == "a draft I typed myself"


def test_a_claude_answer_that_quotes_a_dialogs_footer_is_no_dialog() -> None:
    idle = (_PANES / "claude" / "idle.txt").read_text(encoding="utf-8")
    quoted = "● The footer reads:\n\n  enter to select · esc to cancel\n\n"
    assert classify(quoted + idle, _descriptor("claude")) is PaneState.IDLE


def test_a_hyperlink_at_the_head_of_a_dialog_line_does_not_hide_the_dialog() -> None:
    """Claude draws OSC 8 links; one opening a dialog's line must not unanchor its pattern."""
    dialog = (_PANES / "claude" / "dialog_approval.txt").read_text(encoding="utf-8")
    line = next(line for line in dialog.splitlines() if "Do you want to proceed?" in line)
    linked = dialog.replace(line, "\x1b]8;;https://example.invalid\x1b\\" + line, 1)
    assert linked != dialog

    assert classify(linked, _descriptor("claude")) is PaneState.DIALOG


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_every_live_trust_dialog_is_a_declared_dialog(agent: str) -> None:
    """The check between a sequence's keys reads declared dialog patterns only, not the trust
    fallback; a live trust dialog must still be one it sees."""
    from remote_agents.adapters.tmux.composer import dialog_on_screen

    trust = (_PANES / agent / "dialog_trust.txt").read_text(encoding="utf-8")

    assert dialog_on_screen(trust, _descriptor(agent))


# --- Has the running turn ended? (BL-108) -------------------------------------------------------
#
# Captured 2026-09-24 from a real Claude 2.1.282 pane on the owner's own settings. Kept apart from
# the per-agent directories above, whose names say what the *screen alone* reads: a streaming
# answer reads IDLE there, which is the very gap the turn marker closes.
_TURN_STATES = _PANES / "turn_states"


def _turn_state(agent: str, name: str) -> str:
    return (_TURN_STATES / agent / f"{name}.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "ended"),
    [
        ("finished_footer", True),
        ("interrupted", True),
        ("streaming_answer", False),
        # The previous turn's footer is still on screen, above the new prompt and its answer:
        # only the last line above the input box counts.
        ("streaming_below_old_footer", False),
    ],
)
def test_claude_turn_ended_reads_the_last_line_above_the_box(name: str, ended: bool) -> None:
    assert turn_ended(_turn_state("claude", name), _descriptor("claude")) is ended


@pytest.mark.parametrize(
    ("name", "ended"),
    [
        ("idle_after_turn", True),
        ("idle_after_long_turn", True),
        ("idle_suggestion", True),
        ("composed_long", True),
        # A fresh session, and one whose last output is a slash command's: nothing says a turn
        # ended there, so a marker on such a screen (which no measured path leaves) holds.
        ("idle", False),
        ("idle_remote_control_disconnected", False),
        ("busy_plan_status", False),
        ("busy_starting", False),
    ],
)
def test_claude_turn_ended_on_the_existing_captures(name: str, ended: bool) -> None:
    screen = (_PANES / "claude" / f"{name}.txt").read_text(encoding="utf-8")

    assert turn_ended(screen, _descriptor("claude")) is ended


def test_a_right_aligned_hint_below_the_end_line_does_not_hide_it() -> None:
    """The interrupted capture has a right-aligned tmux tip between its end line and the box."""
    screen = _turn_state("claude", "interrupted")
    assert "tmux detected" in screen

    assert turn_ended(screen, _descriptor("claude")) is True


def test_an_end_line_that_is_not_last_does_not_count() -> None:
    finished = _turn_state("claude", "finished_footer")
    box = finished.index("\n────")
    streaming = f"{finished[:box]}\n● and one more line still streaming{finished[box:]}"

    assert turn_ended(streaming, _descriptor("claude")) is False


@pytest.mark.parametrize(("agent", "name"), [c for c in _captures() if c[0] == "codex"])
def test_codex_turn_ended_is_its_screen_and_title_reading_not_busy(agent: str, name: str) -> None:
    """Codex declares no end line: it has ended when nothing on screen or in the title says busy."""
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")
    descriptor = _descriptor(agent)

    busy = classify(screen, descriptor) is PaneState.BUSY
    found = composer_draft(screen, descriptor) is not None
    assert turn_ended(screen, descriptor) is (found and not busy)
    assert turn_ended(screen, descriptor, title="⠋ codex") is False


def test_a_screen_with_no_composer_has_not_ended() -> None:
    assert turn_ended("", _descriptor("claude")) is False
    assert turn_ended("$ ls\n", _descriptor("codex")) is False


# --- The busy rule with a turn marker (BL-108) -----------------------------------------------

_NOW = datetime(2026, 9, 24, 22, 0, tzinfo=UTC)
_FRESH = _NOW - timedelta(seconds=0.5)
_OLD = _NOW - timedelta(seconds=30)


@pytest.mark.parametrize(
    ("name", "started", "state"),
    [
        ("streaming_answer", None, PaneState.IDLE),  # the gap: the screen alone reads idle
        ("streaming_answer", _FRESH, PaneState.BUSY),
        ("streaming_answer", _OLD, PaneState.BUSY),
        ("streaming_below_old_footer", _OLD, PaneState.BUSY),
        ("interrupted", None, PaneState.IDLE),
        ("interrupted", _FRESH, PaneState.BUSY),  # younger than the grace: the hook wins
        ("interrupted", _OLD, PaneState.IDLE),
        ("finished_footer", _OLD, PaneState.IDLE),
    ],
)
def test_a_marked_claude_turn_is_busy_until_its_screen_shows_the_end(
    name: str, started: datetime | None, state: PaneState
) -> None:
    screen = _turn_state("claude", name)

    assert classify(screen, _descriptor("claude"), turn_started_at=started, now=_NOW) is state


def test_a_marked_codex_turn_is_busy_only_within_the_grace_when_its_screen_is_idle() -> None:
    idle = (_PANES / "codex" / "idle.txt").read_text(encoding="utf-8")
    codex = _descriptor("codex")

    assert classify(idle, codex, turn_started_at=_FRESH, now=_NOW) is PaneState.BUSY
    assert classify(idle, codex, turn_started_at=_OLD, now=_NOW) is PaneState.IDLE


@pytest.mark.parametrize(("agent", "name"), _captures(), ids=lambda value: value)
def test_a_marker_never_turns_a_non_idle_capture_idle(agent: str, name: str) -> None:
    """The marker can only add a BUSY: every capture reads the same or busier with one."""
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")
    descriptor = _descriptor(agent)
    without = classify(screen, descriptor)

    for started in (_FRESH, _OLD):
        marked = classify(screen, descriptor, turn_started_at=started, now=_NOW)
        assert marked is without or marked is PaneState.BUSY, (started, without, marked)


def test_a_marker_from_the_future_is_not_trusted_over_the_screen() -> None:
    """A clock stepped back must not hold a finished turn busy for as long as the step."""
    far_future = _NOW + timedelta(minutes=10)
    near_future = _NOW + timedelta(seconds=1)
    claude = _descriptor("claude")

    ended = _turn_state("claude", "finished_footer")
    assert classify(ended, claude, turn_started_at=far_future, now=_NOW) is PaneState.IDLE
    assert classify(ended, claude, turn_started_at=near_future, now=_NOW) is PaneState.BUSY


@pytest.mark.parametrize(
    "spoof",
    [
        "  ⎿  Interrupted",  # the start of Claude's line, as an answer could print it
        "  ⎿  Interrupted by the user",
        "  ✻ Worked for 3s · done 9:25 PM",  # a footer, indented as answer text always is
        "● ✻ Worked for 3s · done 9:25 PM",
    ],
)
def test_a_line_the_agent_prints_does_not_read_as_its_turn_ending(spoof: str) -> None:
    """Answer text is indented or bulleted; Claude's own end lines are drawn exactly (DEC-104)."""
    finished = _turn_state("claude", "finished_footer")
    box = finished.index("\n────")
    streaming = f"{finished[:box]}\n{spoof}{finished[box:]}"

    assert turn_ended(streaming, _descriptor("claude")) is False


def test_every_declared_end_pattern_is_backed_by_a_captured_screen() -> None:
    """A pattern with no real screen behind it is a guess about how the agent draws its end."""
    for agent in _PROFILE:
        declared = _descriptor(agent).composer
        if declared is None:
            continue
        screens = (
            [path.read_text(encoding="utf-8") for path in (_TURN_STATES / agent).glob("*.txt")]
            if (_TURN_STATES / agent).is_dir()
            else []
        )
        for pattern in declared.turn_ended:
            assert any(
                re.search(pattern, line) for screen in screens for line in screen.splitlines()
            ), f"{agent}: no captured screen draws {pattern!r}"


def test_codex_0159_s_warning_status_line_does_not_hide_the_draft() -> None:
    """0.159.0 draws `⚠ 1 warning · f2 to view` right-aligned under the model line while a draft
    is in the composer -- the hint line gone, the warning left. Measured 2026-09-29, with the
    account's weekly-limit warning raised; every Codex relay read DRAFT_NOT_SEEN until then."""
    screen = (_PANES / "codex" / "composed_0159_warning.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor("codex")) == "hello draft"


def test_claude_reads_the_end_line_under_the_plan_progress_band() -> None:
    """2026-10-08: the plan band sat between the end line and the box, so a marked idle pane
    was never seen ended and a rollover against it failed `predecessor-not-idle`."""
    screen = (_PANES / "claude" / "idle_under_plan_band.txt").read_text(encoding="utf-8")

    assert turn_ended(screen, _descriptor("claude")) is True
    marked = datetime(2020, 1, 1, tzinfo=UTC)  # long past the grace: the screen decides
    assert classify(screen, _descriptor("claude"), turn_started_at=marked) is PaneState.IDLE


def test_a_transcript_line_that_mentions_the_gear_is_not_a_band() -> None:
    """Only the band's shape (a gear, then a progress bar) is skipped, not any line with `⚙`."""
    finished = _turn_state("claude", "finished_footer")
    lines = finished.rstrip("\n").splitlines()
    box = next(i for i, line in enumerate(lines) if line.startswith("─"))
    lines.insert(box, "⚙ settings were changed by the agent")

    assert turn_ended("\n".join(lines) + "\n", _descriptor("claude")) is False


def _busy_captures() -> list[tuple[str, str]]:
    return [(agent, name) for agent, name in _captures() if name.startswith("busy")]


@pytest.mark.parametrize(("agent", "name"), _busy_captures())
def test_a_busy_screen_holds_no_draft(agent: str, name: str) -> None:
    """Right after Enter the composer is empty and the agent is working, which is how a submit is
    confirmed. A hint an agent draws on the composer line is not text anyone typed: read as a
    draft, every relayed message comes back "Typed, but not confirmed" (live drill,
    2026-10-09)."""
    screen = (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor(agent)) in ("", None)


#: OpenCode 2.6.4 under a footer plugin (a plan-progress status line), captured 2026-12-18 from
#: a live pane and given neutral text: the plugin draws its rows under OpenCode's own footer row
#: (`ctrl+p commands`), and that row's left slot holds the spinner while a turn runs -- the
#: `esc interrupt` hint beside it shrinks away -- and the working folder, truncated to `…`, once
#: it is over.
_PLAN_FOOTER = ("idle_plan_footer", "busy_plan_footer", "busy_plan_footer_dim")


@pytest.mark.parametrize("name", _PLAN_FOOTER)
def test_opencode_reads_its_screen_under_a_footer_plugin(name: str) -> None:
    screen = (_PANES / "opencode" / f"{name}.txt").read_text(encoding="utf-8")

    assert classify(screen, _descriptor("opencode")) is _expected("opencode", name)


def test_opencode_reads_the_still_spinner_of_a_session_without_animations_as_busy() -> None:
    """With animations off OpenCode draws `[⋯]` where the spinner would be (2.6.4's footer)."""
    screen = (_PANES / "opencode" / "busy_plan_footer.txt").read_text(encoding="utf-8")
    still = screen.replace("■■■■■⬝⬝", "[⋯]    ", 1)
    assert still != screen

    assert classify(still, _descriptor("opencode")) is PaneState.BUSY


def test_opencode_rows_under_the_box_are_not_ignored_without_its_footer_row() -> None:
    """Only rows under OpenCode's own footer row are a plugin's: without that row, a box with
    many lines under it is not known to be the composer in use."""
    screen = (_PANES / "opencode" / "idle_plan_footer.txt").read_text(encoding="utf-8")
    unanchored = "\n".join(line.replace("ctrl+p commands", "") for line in screen.split("\n"))

    assert classify(unanchored, _descriptor("opencode")) is not PaneState.IDLE


def test_opencode_reads_the_real_draft_under_a_box_quoted_just_above_it() -> None:
    """BL-166 (3): the short tail reaches the screen's end within four rows, so a box quoted
    right above a compact composer used to match first and hand back the quoted draft."""
    screen = (_PANES / "opencode" / "composed_quoted_box_near.txt").read_text(encoding="utf-8")

    assert composer_draft(screen, _descriptor("opencode")) == "real draft under the quote"


@pytest.mark.parametrize("gap", [0, 1])
def test_opencode_a_box_quoted_within_four_rows_above_an_empty_composer_is_not_read(
    gap: int,
) -> None:
    """A quoted box whose bottom row lies within the short tail's four rows of the screen's
    end (a compact real box of two rows and a footer under it): the screen is the real box's,
    never the quoted box's COMPOSING. Gap 2 and more already fell outside the old tail."""
    rows = [
        "  some transcript line",
        "     ┃  quoted draft text",
        "     ┃  Build · Quoted Model",
        "     ╹▀▀▀▀▀▀▀▀▀▀▀▀",
        *[""] * gap,
        "  ┃  Build · Real Model",
        "  ╹▀▀▀▀▀▀▀▀▀▀▀▀",
        "   /work  tab agents  ctrl+p commands",
    ]
    screen = "\n".join(rows)

    assert composer_draft(screen, _descriptor("opencode")) != "quoted draft text"
    assert classify(screen, _descriptor("opencode")) is not PaneState.COMPOSING


def test_opencode_box_quoted_in_the_transcript_is_not_the_composer_in_use() -> None:
    """A box and footer row quoted above (an agent printing a capture) must not match in place
    of the real box: that one holds a typed draft, so the screen is COMPOSING, never IDLE."""
    screen = (_PANES / "opencode" / "idle_plan_footer.txt").read_text(encoding="utf-8")
    lines = screen.split("\n")
    box = next(i for i, line in enumerate(lines) if line.lstrip().startswith("┃"))
    footer = next(i for i, line in enumerate(lines) if "ctrl+p commands" in line)
    quoted = [f"     {line.strip()}" for line in lines[box : footer + 1]]
    drafted = lines[box:]
    drafted[0] = "  ┃  typed but not sent"
    composed = "\n".join(lines[:4] + quoted + lines[4:box] + drafted)

    assert classify(composed, _descriptor("opencode")) is PaneState.COMPOSING


_OVERLAYS = sorted((_PANES / "opencode").glob("dialog_overlay_*.txt"))


def test_opencode_s_overlays_are_recorded_with_and_without_a_footer_plugin() -> None:
    """BL-166 (2): the ctrl+p palette, the model and agent pickers and the slash menu, each
    captured from real OpenCode 2.6.4 started --standalone in a throwaway home, plain and under
    the planning footer plugin."""
    names = {path.stem for path in _OVERLAYS}
    for what in ("palette", "model_picker", "agent_picker", "slash_menu"):
        assert {f"dialog_overlay_{what}", f"dialog_overlay_{what}_footer"} <= names, what


@pytest.mark.parametrize("path", _OVERLAYS, ids=lambda path: path.stem)
def test_an_opencode_overlay_over_the_composer_is_a_dialog_and_enter_is_refused(path) -> None:
    """An overlay drawn over the box leaves the box and footer row visible; it must never read
    IDLE or COMPOSING, or a relayed message is typed into the menu."""
    screen = path.read_text(encoding="utf-8")
    descriptor = _descriptor("opencode")

    assert classify(screen, descriptor) is PaneState.DIALOG
    assert enter_refusal(screen, descriptor, "hello") is not None


@pytest.mark.parametrize("path", _OVERLAYS, ids=lambda path: path.stem)
def test_an_opencode_overlay_capture_holds_no_owner_detail(path) -> None:
    screen = path.read_text(encoding="utf-8")

    for leak in ("/home/", "/tmp/", "ra-occ", "@", "/Users/"):
        assert leak not in screen, leak
