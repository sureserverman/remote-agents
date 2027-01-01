"""Grok's Remote Control panel, read from the measured screens of 2026-12-28.

Every panel fixture was captured on Grok Build 2.0.25 through the owner's own login
(`docs/acceptance-grok-remote-control.md`, Task 1.1). The reader is pure: it returns what the
panel says and nothing else, and refuses a screen that is not a whole panel rather than guess
a state such as Off from a cut-off frame.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from grok_phone_panel import Phone, draw

from remote_agents.adapters.agents.cursor.remote_panel import (
    PanelAction,
    PanelRow,
    PanelSwitch,
    parse_remote_devices,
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
    assert (panel.switch, panel.selected, panel.enter) == (switch, selected, enter)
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


@pytest.mark.parametrize(
    ("name", "devices", "answers", "settled"),
    (
        ("remote_phone_asking_120.ansi", [("asking", False)], False, True),
        ("remote_phone_asking_selected_120.ansi", [("asking", True)], True, True),
        ("remote_phone_working_120.ansi", [("asking", True)], False, False),
        ("remote_phone_paired_120.ansi", [("paired", False)], False, True),
        ("remote_phone_paired_selected_120.ansi", [("paired", True)], False, True),
        ("remote_phone_refused_120.ansi", [], False, True),
        ("remote_connected_120.txt", [], False, True),
    ),
)
def test_every_recorded_phone_row_reads_with_its_state_and_its_selection(
    name, devices, answers, settled
) -> None:
    """A paired phone stands under the same heading as one that asks."""
    read = parse_remote_devices(_capture(name))

    assert read is not None
    assert [(d.state.value, d.selected) for d in read.devices] == devices
    assert all(d.name == "example phone one" for d in read.devices)
    assert [d.code for d in read.devices] == [
        "####-####" if state == "asking" else None for state, _ in devices
    ]
    assert (read.answers_offered, read.settled, read.unread) == (answers, settled, False)


def test_several_phones_read_apart_and_a_list_still_loading_is_not_an_empty_one() -> None:
    read = parse_remote_devices(
        draw([Phone("One", "AAAA-1111"), Phone("Two", "x", paired=True), Phone("3", "B 2")], 5)
    )
    assert read is not None
    assert [(d.name, d.code, d.selected) for d in read.devices] == [
        ("One", "AAAA-1111", False),
        ("Two", None, False),
        ("3", "B 2", True),
    ]
    loading = _capture("remote_phone_refused_120.ansi").replace(
        "No device is paired or asking to pair", "Reading the devices…                 "
    )
    read = parse_remote_devices(loading)
    assert read is not None and not read.settled and read.devices == ()
    assert parse_remote_devices(_capture("signed_in_idle_100.txt")) is None
    assert parse_remote_devices("\n".join(loading.split("\n")[:20])) is None


def test_a_phone_s_name_cannot_pass_for_its_state_and_an_unknown_row_is_noticed() -> None:
    sly = "Foo paired · x"
    read = parse_remote_devices(draw([Phone(sly, "AAAA-1111"), Phone("a asking", "", paired=True)]))
    assert read is not None and not read.unread
    assert [(d.name, d.state.value) for d in read.devices] == [
        (sly, "asking"),
        ("a asking", "paired"),
    ]
    changed = draw([Phone("One", "AAAA-1111")]).replace("One asking", "One waits!")
    read = parse_remote_devices(changed)
    assert read is not None and read.devices == () and read.unread


def test_a_code_is_in_nothing_that_prints_a_phone() -> None:
    screen = _capture("remote_phone_asking_selected_120.ansi").replace("####-####", "ZZZZ-9999")
    read = parse_remote_devices(screen)

    assert read is not None and read.devices[0].code == "ZZZZ-9999"
    assert "ZZZZ-9999" not in f"{read!r} {read} {read.devices[0]!r} {remote_panel(screen)!r}"


def test_the_reader_returns_no_provider_text_from_a_screen_it_does_not_know() -> None:
    poison = "/home/operator/.grok/auth.json token=sk-abcdef0123456789"
    panel = remote_panel(f"{poison}\n")
    assert panel is None
