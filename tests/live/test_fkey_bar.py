"""Live drill: the real console wears the function-key bar, and the real panes feed it (DEC-105).

Everything else about the bar is proven piecewise: the format on a scratch client
(`tests/unit/adapters/tmux/test_codec_status_bar.py`), each publisher headless. What only a
drill shows is the whole: `remote-agents` entered from a bare shell, the four real pane
processes publishing through the real gateway, and the owner's terminal showing the result.

**Why the console here is named `remote-agents`, in a private `TMUX_TMPDIR`.** The drill
enters it the way the owner does, from a bare shell, and a bare shell builds on the
production name. tmux resolves `-L remote-agents` under `$TMUX_TMPDIR`, the server hands its
environment to every pane, and so every tmux call the panes make lands on this private
server. (Since DEC-144 a `remote-agents-test-` console would serve the panes too; the entry
from a bare shell is what still needs the production name.)

A slip in that isolation is the incident DEC-042 recorded -- a test console driving the
owner's real one -- so it is **guarded rather than trusted**: the owner's real console
(default `TMUX_TMPDIR`) is read before and after, and the drill fails if its panes or its
bar options changed. Not opt-in, for `test_weekly_pace`'s reason: it drives its own servers
against a fabricated HOME and is a stage gate's command. It skips only without tmux.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from console_drill import Drill as _Drill
from console_drill import drill_console
from console_drill import wait as _wait

from remote_agents.adapters.tmux.codec import CONSOLE_SESSION_NAME
from remote_agents.adapters.tui.keys import status_bar_keys

_SGR = re.compile(r"\x1b\[([0-9;]*)m")

#: The design's two key rows (handoff README § 2), text only.
_FULL_KEYS = (
    "F1 help  F2 settings  F3 panes  F4 waiting  F5 refresh  F6 fresh  F7 add project  F8 stop  "
    "F9 force stop  F10 close console  F11 terminal  F12 projects"
)
_COMPACT_KEYS = (
    "F1help F2setup F3panes F4waiting F5refresh F6fresh F7addproj F8stop F9kill F10close "
    "F12projects"
)

#: Each agent with a Remote Control, as Settings names it and as the bar does, in the bar's order.
_IN_THE_BAR = {
    "Claude": "claude",
    "Codex": "codex",
    "Grok": "cursor-agent",
    "Antigravity": "agy",
}
#: The Settings row each mark is the reading of. The limits pane names an agent on its lines too,
#: but never with what the row is about.
_MARKED = {
    "Claude · new sessions": "claude",
    "Codex · this computer": "codex",
    "Grok · this computer": "cursor-agent",
    "Antigravity · this computer": "agy",
}

#: Longer than the limits pane's own refresh (60 seconds), which is what corrects the bar.
_AGREE_BOUND = 90.0


@pytest.fixture(scope="module")
def drill() -> Iterator[_Drill]:
    with drill_console(200, 50) as running:
        yield running


def _fg_at(styled_row: str, text: str) -> str:
    """The SGR foreground in force where *text* begins in a styled captured row."""
    plain, colours, current = [], [], ""
    index = 0
    while index < len(styled_row):
        match = _SGR.match(styled_row, index)
        if match:
            params = match.group(1).split(";")
            for i, param in enumerate(params):
                if param in {"38"}:
                    current = ";".join(params[i : i + (5 if params[i + 1] == "2" else 3)])
                elif param in {"0", "39", ""}:
                    current = ""
            index = match.end()
            continue
        plain.append(styled_row[index])
        colours.append(current)
        index += 1
    return colours["".join(plain).index(text)]


def _remote_control_words(screen: str) -> dict[str, str]:
    """The Remote Control rows' state words as a pane drew them (Settings, since the facelift)."""
    words = {}
    for line in screen.splitlines():
        # Stops at whichever edge the pane draws: a round border's `│` or a tall one's `▎`.
        found = re.search(rf"({'|'.join(_MARKED)})\s{{2,}}(.+?)\s*(?:[│▎▕]|$)", line)
        if found:
            words[_MARKED[found.group(1)]] = found.group(2).strip()
    return words


def _bar_says_what_settings_says(drill: _Drill) -> bool:
    """Each surface reads on its own, so on a slow machine one corrects itself before the other."""
    words = _remote_control_words(drill.screen())
    if len(words) != len(_IN_THE_BAR):
        return False
    said = " · ".join(f"{name} {words[name]}" for name in _IN_THE_BAR.values())
    return f"Remote Control  {said}  " in drill.bar()


# --- the drill ---------------------------------------------------------------------------------


def test_the_full_bar_at_200_reads_the_design_line_and_every_right_end_fits(drill) -> None:
    """The keys as the design draws them, and a right end that is whole, never clipped.

    Waited on until the limits pane has published, because the right end before that is only
    the session name, which fits anything and proves nothing.
    """
    drill.resize(200, 50)
    row = _wait(lambda: _published(drill.bar()))

    assert row, drill.bar()
    assert row.startswith(_FULL_KEYS + " "), row
    assert len(row) == 200
    right = row[len(_FULL_KEYS) :].strip()
    assert right.endswith(CONSOLE_SESSION_NAME), row
    # Whatever the words, the right end is whole: never a fragment cut off at its left.
    assert right.startswith(("Remote Control  ", "RC ")), row


def _published(row: str) -> str | None:
    """*row*, once the limits pane's Remote Control reading is on it (words or marks)."""
    return row if ("Remote Control  claude" in row or " RC " in row) else None


def test_the_bar_s_remote_control_words_equal_the_settings_lines(drill) -> None:
    """The bar and Settings agree, and the limits pane no longer draws either line (R10).

    Settings reads the same facts on its own path and keeps their full wording under console
    hosting (DEC-084/DEC-085), so it is the independent witness the limits pane was until the
    console facelift moved these lines off it.
    """
    drill.resize(280, 50)
    assert _wait(lambda: "Remote Control  claude" in drill.bar() or None), drill.bar()
    assert not _remote_control_words(drill.screen()), (
        f"the limits pane still draws a Remote Control line: {drill.screen()}"
    )

    drill.focus("feed")
    drill.press("F2")

    agreed = _wait(lambda: _bar_says_what_settings_says(drill), bound=_AGREE_BOUND)
    bar, screen = drill.bar(), drill.screen()
    drill.press("Escape")
    drill.resize(200, 50)

    assert agreed, f"the bar and Settings never agreed.\nbar: {bar}\nSettings:\n{screen}"


def test_the_compact_bar_at_100_has_no_f11(drill) -> None:
    drill.resize(100, 30)
    row = _wait(lambda: (bar := drill.bar()).startswith("F1help") and bar)
    drill.resize(200, 50)

    assert row.rstrip() == _COMPACT_KEYS or row.startswith(_COMPACT_KEYS + " "), row
    assert "11" not in row
    assert row.rstrip().endswith(("RC ", "?", "●", "○")) or row.rstrip() == _COMPACT_KEYS, row


def test_session_keys_carry_the_dim_colour_with_no_row_selected(drill) -> None:
    drill.resize(200, 50)
    styled = _wait(lambda: drill.bar(styled=True) if drill.bar().startswith(_FULL_KEYS) else None)
    assert styled, drill.bar()
    dim = _fg_at(styled, "F11 terminal")
    key = _fg_at(styled, "F1 help")

    assert dim != key
    for entry in status_bar_keys():
        if not entry.bound:
            continue
        colour = _fg_at(styled, f"F{entry.number} {entry.label}")
        assert (colour == dim) is entry.needs_selection, (entry.label, colour, dim, key)


def test_a_selected_row_lights_the_keys_and_the_rename_box_says_esc_cancels(drill) -> None:
    drill.resize(200, 50)
    drill.add_session()
    drill.focus("sessions")

    def lit_row() -> str | None:
        styled = drill.bar(styled=True)
        return styled if _fg_at(styled, "F8 stop") != _fg_at(styled, "F11 terminal") else None

    lit = _wait(lit_row, bound=40)
    assert lit, drill.screen()

    drill.press("r")
    typing = _wait(lambda: "esc cancels" in drill.bar(), bound=15)
    screen = drill.screen()
    drill.press("Escape")
    back = _wait(lambda: "esc cancels" not in drill.bar(), bound=15)
    # Rename opened the session's detail under the rename box; leave it too, so the pane is
    # back on its list for the next drill step.
    drill.press("Escape")
    listed = _wait(lambda: "Sessions ›" not in drill.screen(), bound=15)

    assert typing, screen
    assert back, drill.screen()
    assert listed, drill.screen()


def test_the_bar_survives_an_agent_in_the_left_slot_and_the_f12_round_trip(drill) -> None:
    drill.resize(200, 50)
    drill.focus("sessions")
    drill.press("Enter")
    shown = _wait(
        lambda: "sleep" in drill.inner(
            "display-message", "-p", "-t", f"{CONSOLE_SESSION_NAME}:.0", "#{pane_current_command}"
        ),
        bound=15,
    )  # fmt: skip
    assert shown, drill.screen()
    assert drill.bar().startswith(_FULL_KEYS), "the bar left with the surface"

    drill.press("F12")
    home = _wait(
        lambda: "sleep" not in drill.inner(
            "display-message", "-p", "-t", f"{CONSOLE_SESSION_NAME}:.0", "#{pane_current_command}"
        ),
        bound=15,
    )  # fmt: skip
    assert home, drill.screen()
    assert drill.bar().startswith(_FULL_KEYS)


def test_the_bar_takes_only_the_row_tmux_s_own_status_line_took_at_80x24(drill) -> None:
    """R8, measured rather than assumed: the bar costs the panes no row.

    R8 expected every pane to lose a row. It does not: tmux's `status` is `on` by default, so
    the console already gave its bottom row to tmux's own status line (the owner's console on
    2026-09-25: a 45-row window in a 46-row client). The bar replaces that line. So the
    property is that the window is exactly one row shorter than the client -- the default's
    cost -- and not two. What the limits pane holds at 80x24 is therefore unchanged by this
    plan (DEC-100's 58% cap is the dashboard's, which bare `tui` draws with no bar at all).
    """
    drill.resize(80, 24)
    heights = _wait(
        lambda: (
            drill.inner(
                "display-message", "-p", "-t", f"{CONSOLE_SESSION_NAME}:",
                "#{window_height} #{client_height}",
            ).split()
            if drill.bar().startswith("F1help")
            else None
        ),
        bound=15,
    )  # fmt: skip
    default_status = drill.inner("show-options", "-gv", "status").strip()
    drill.resize(200, 50)

    assert heights, drill.screen()
    window, client = (int(value) for value in heights)
    assert default_status == "on", "tmux's own default would not have drawn a status line"
    assert window == client - 1, (window, client)
