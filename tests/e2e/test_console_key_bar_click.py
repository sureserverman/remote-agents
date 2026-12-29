"""A click on the console's key bar is the key it names, sent by a real client's terminal.

Only tmux can say which cells a `range=` covers and what its mouse event runs, so the console
here is a private server, shown by a client in an outer pane (`bar_console`), and each click is
the SGR bytes a terminal writes, typed into that client's terminal.

The function keys carry stand-in bindings that note their own name. What each real one does is
`console_binding_args`' and is proven elsewhere; here the question is which of them runs.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from bar_console import NIGHT, BarConsole, tmux, wait_for

from remote_agents.adapters.tmux.codec import CONSOLE_SESSION_NAME
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner
from remote_agents.adapters.tui.keys import status_bar_keys
from remote_agents.ports.console import SESSION_SELECTED_OPTION, StatusBarKey

#: tmux calls a second press within 300 ms on the same row a `SecondClick`, not a press.
_APART = 0.35

_ROW = 10  # the outer pane's last row, where the status line is


def _click(bar: BarConsole, column: int) -> None:
    """Press and let go of the left button at *column* (0-based) of the status row."""
    at = f"0;{column + 1};{_ROW}"
    _type(bar, f"\x1b[<{at}M\x1b[<{at}m")


def _type(bar: BarConsole, text: str) -> None:
    tmux(bar.outer, "send-keys", "-t", "o:", "-H", *(f"{ord(each):x}" for each in text))


def _ran(bar: BarConsole) -> str:
    return bar.tmux("show-options", "-gqv", "@ran")


def _runs(bar: BarConsole, column: int) -> str:
    """The keys a click at *column* runs, space-separated.

    `M-z` is bound to a full stop and typed after the click. Twice, the second once the first
    is seen, because `send-keys -K` queues its key behind input tmux has already read.
    """
    bar.tmux("set-option", "-g", "@ran", "")
    _click(bar, column)
    for seen in (1, 2):
        _type(bar, "\x1bz")
        assert wait_for(lambda seen=seen: _ran(bar).count(".") == seen), "the client took no input"
    time.sleep(_APART)
    return _ran(bar).replace(".", "").strip()


@pytest.fixture
def console(tmp_path: Path) -> Iterator:
    made: list[BarConsole] = []

    async def make(width: int) -> BarConsole:
        bar = BarConsole(width)
        made.append(bar)
        bar.start()
        bar.tmux("set-option", "-g", "mouse", "on")
        gateway = TmuxGateway(bar.inner, AsyncTmuxRunner(), intent_directory=tmp_path / "intents")
        await gateway.install_status_bar(status_bar_keys(), NIGHT)
        for number in range(1, 13):
            bar.tmux(
                "bind-key", "-T", "root", f"F{number}", "set-option", "-ga", "@ran", f"F{number} "
            )
        bar.tmux("bind-key", "-T", "root", "M-z", "set-option", "-ga", "@ran", ".")
        time.sleep(_APART)
        return bar

    yield make
    for bar in made:
        bar.close()


def _text(key: StatusBarKey, full: bool) -> str:
    return f"F{key.number} {key.label}" if full else f"F{key.number}{key.short}"


@pytest.mark.parametrize("width", [200, 110])
async def test_a_click_on_a_key_s_name_or_word_runs_that_key_and_a_gap_runs_none(
    console, width: int
) -> None:
    """Every key's first and last cell, and the first cell past it: tmux 3.4 to 3.7 end a range
    one cell late, which would give each gap to the key on its left."""
    bar = await console(width)
    full = width > 160
    row = bar.status_row()

    for key in status_bar_keys():
        text = _text(key, full)
        if not key.bound and not full:
            assert text not in row
            continue
        first = row.index(text)
        after = first + len(text)
        wanted = f"F{key.number}" if key.bound else ""
        assert _runs(bar, first) == wanted, f"the first cell of {text!r}"
        assert _runs(bar, after - 1) == wanted, f"the last cell of {text!r}"
        assert _runs(bar, after) == "", f"the gap after {text!r}"


async def test_a_click_on_the_right_end_runs_nothing(console) -> None:
    bar = await console(200)
    row = bar.status_row()
    start = row.index(CONSOLE_SESSION_NAME)

    assert _runs(bar, start) == ""
    assert _runs(bar, len(row) - 1) == ""
    # The client was taking these clicks.
    assert _runs(bar, row.index("F6 fresh")) == "F6"


async def test_a_click_on_a_dimmed_key_is_still_the_key(console) -> None:
    """The bar is a drawing; whether a key is refused is the screen's answer, as for a press."""
    bar = await console(200)
    bar.set(SESSION_SELECTED_OPTION, "0")
    row = bar.status_row()

    assert _runs(bar, row.index("F8 stop") + 4) == "F8"


async def test_a_click_in_another_session_s_status_line_still_selects_the_window(console) -> None:
    """The binding is the server's, and an agent's own session is not the console."""
    bar = await console(200)
    bar.tmux("new-session", "-d", "-s", "ra-other", "-n", "first", "sleep 600")
    bar.tmux("new-window", "-d", "-t", "ra-other:", "-n", "second", "sleep 600")
    client = bar.tmux("list-clients", "-F", "#{client_name}").strip()
    bar.tmux("switch-client", "-c", client, "-t", "ra-other:")
    row = bar.settled_row(lambda row: "second" in row)

    def window() -> str:
        return bar.tmux("display-message", "-p", "-t", "ra-other:", "#{window_name}").strip()

    assert window() == "first"
    assert _runs(bar, row.index("second")) == ""
    assert wait_for(lambda: window() == "second"), "the click selected no window"
