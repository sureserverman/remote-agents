"""Grok's Remote Control panel, read from the measured screens of 2026-12-28.

Every panel fixture was captured on Grok Build 2.0.25 through the owner's own login
(`docs/acceptance-grok-remote-control.md`, Task 1.1). The reader is pure: it returns what the
panel says and nothing else, and refuses a screen that is not a whole panel rather than guess
a state such as Off from a cut-off frame.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.remote_panel import (
    PanelAction,
    PanelRow,
    PanelSwitch,
    remote_panel,
)

_FIXTURES = Path(__file__).resolve().parents[4] / "fixtures" / "grok_migration"


def _capture(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "switch", "selected", "enter"),
    [
        ("remote_off_120.txt", PanelSwitch.OFF, PanelRow.REMOTE_CONTROL, PanelAction.TURN_ON),
        (
            "remote_connected_120.txt",
            PanelSwitch.CONNECTED,
            PanelRow.REMOTE_CONTROL,
            PanelAction.PAUSE,
        ),
        (
            "remote_after_first_ended_120.txt",
            PanelSwitch.CONNECTED,
            PanelRow.REMOTE_CONTROL,
            PanelAction.PAUSE,
        ),
        (
            "remote_paused_120.txt",
            PanelSwitch.PAUSED,
            PanelRow.REMOTE_CONTROL,
            PanelAction.RESUME,
        ),
        (
            "remote_other_window_120.txt",
            PanelSwitch.OTHER_WINDOW,
            PanelRow.REMOTE_CONTROL,
            PanelAction.PAUSE,
        ),
        (
            "remote_remove_confirm_120.txt",
            None,
            PanelRow.REMOVE_CONFIRMATION,
            PanelAction.REMOVE,
        ),
        (
            "remote_off_after_remove_120.txt",
            PanelSwitch.OFF,
            PanelRow.REMOTE_CONTROL,
            PanelAction.TURN_ON,
        ),
    ],
)
def test_every_measured_panel_reads_its_state_row_and_enter_action(name, switch, selected, enter):
    panel = remote_panel(_capture(name))

    assert panel is not None
    assert (panel.switch, panel.selected, panel.enter, panel.waiting) == (
        switch,
        selected,
        enter,
        (),
    )
    assert panel.remove_offered is (
        switch in {PanelSwitch.CONNECTED, PanelSwitch.PAUSED, PanelSwitch.OTHER_WINDOW}
    )


@pytest.mark.parametrize(
    "name", ["remote_menu_120.txt", "remote_trust_120.txt", "signed_in_idle_100.txt"]
)
def test_a_screen_that_is_not_the_panel_reads_as_nothing(name) -> None:
    assert remote_panel(_capture(name)) is None


@pytest.mark.parametrize(
    "cut",
    [
        "top_row_only",
        "no_bottom_border",
        "no_footer",
        "footer_without_escape",
        "cut_mid_panel",
        "short_right_edge",
        "renamed_title",
        "unknown_state",
        "state_disagrees_with_enter",
    ],
)
def test_a_cut_off_or_unknown_panel_reads_as_nothing_never_off(cut: str) -> None:
    lines = _capture("remote_off_120.txt").splitlines()

    if cut == "top_row_only":
        screen = "\n".join(lines[:8]) + "\n"
        assert "Remote Control    Off" in screen, "the cut screen still shows the Off row"
    elif cut == "no_bottom_border":
        screen = "\n".join(line for line in lines if "└" not in line)
    elif cut == "no_footer":
        screen = "\n".join(line for line in lines if "↑↓ move" not in line)
    elif cut == "footer_without_escape":
        screen = "\n".join(lines).replace("Esc close", "            ")
    elif cut == "cut_mid_panel":
        screen = "\n".join(lines[:30]) + "\n"
    elif cut == "short_right_edge":
        screen = "\n".join(line[:90] for line in lines)
    elif cut == "renamed_title":
        screen = "\n".join(lines).replace("┌─ Remote Control ", "┌─ Remote Blah ")
    elif cut == "unknown_state":
        screen = "\n".join(lines).replace("Remote Control    Off", "Remote Control    Maybe")
    else:
        screen = "\n".join(lines).replace("Enter turn on", "Enter pause")

    assert remote_panel(screen) is None


def test_a_waiting_device_is_a_row_and_its_code_is_never_kept() -> None:
    lines = _capture("remote_off_120.txt").splitlines()
    at = next(index for index, line in enumerate(lines) if "No device is paired" in line)
    line = lines[at]
    left, right = line.index("│"), line.rindex("│")
    inner = line[left + 1 : right]
    lines[at] = (
        line[: left + 1]
        + "   Pixel 9   ZZZZ-9999   123456".ljust(len(inner))
        + "│"
        + line[right + 1 :]
    )

    panel = remote_panel("\n".join(lines) + "\n")

    assert panel is not None
    assert panel.waiting == ("Pixel 9",)
    for secret in ("ZZZZ-9999", "123456"):
        assert secret not in repr(panel)
        assert secret not in str(panel)


def test_the_reader_returns_no_provider_text_from_a_screen_it_does_not_know() -> None:
    poison = "/home/operator/.grok/auth.json token=sk-abcdef0123456789"
    panel = remote_panel(f"{poison}\n")
    assert panel is None
