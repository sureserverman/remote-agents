"""Codex's `/` menu is read before `Enter`: it runs the marked entry, not the text (0.179.0)."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.composer import (
    PaneState,
    _screen,
    classify,
    composer_draft,
    enter_refusal,
    unstyled,
)
from remote_agents.ports.terminal import PromptOutcome, PromptReason

PANES = FIXTURES / "panes" / "codex"
CODEX = next(d for d in provider_descriptors() if str(d.profile_id) == "codex")
WIDTHS = (100, 50)
IDLE = (PANES / "idle_0174.txt").read_text(encoding="utf-8")


def _capture(name: str, width: int) -> str:
    return (PANES / f"composed_{name}_{width}.txt").read_text(encoding="utf-8")


def _first(capture: str) -> str | None:
    screen = _screen(capture, CODEX.composer)
    menu = re.search(CODEX.composer.command_menu, screen, re.MULTILINE)
    return None if menu is None else menu.group("first")


def _menu_free(capture: str) -> bool:
    return re.search(CODEX.composer.menu_absent, unstyled(capture)) is not None


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize(
    ("name", "draft", "first"),
    [
        ("menu_open", "/", "/model"),
        ("menu_prefix", "/st", "/status"),
        ("menu_status", "/status", "/status"),
    ],
)
def test_the_marked_entry_is_what_enter_would_run(name, draft, first, width) -> None:
    capture = _capture(name, width)
    assert classify(capture, CODEX) is PaneState.COMPOSING
    assert composer_draft(capture, CODEX) == draft, "no menu row is taken for the draft"
    assert _first(capture) == first
    assert not _menu_free(capture)
    assert enter_refusal(capture, CODEX, draft) is (None if draft == first else PromptReason.MENU)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_composer_alone_does_not_let_a_command_through(width) -> None:
    unread = replace(CODEX, composer=replace(CODEX.composer, command_menu=None))
    assert enter_refusal(_capture("menu_status", width), unread, "/status") is PromptReason.MENU


@pytest.mark.parametrize("width", WIDTHS)
def test_a_command_with_arguments_is_sent_without_a_menu_and_a_bare_one_is_not(width) -> None:
    assert enter_refusal(_capture("command_arguments", width), CODEX, "/status now") is None
    unknown = _capture("command_unknown", width)
    assert enter_refusal(unknown, CODEX, "/zzz") is PromptReason.MENU


def test_a_menu_row_it_cannot_read_holds_a_command_with_arguments() -> None:
    lines = _capture("command_arguments", 100).splitlines()
    box = next(at for at, line in enumerate(lines) if line.startswith("› /status now"))
    lines[box - 2] = "  /status  something new"
    assert enter_refusal("\n".join(lines), CODEX, "/status now") is PromptReason.MENU


@pytest.mark.parametrize("width", WIDTHS)
def test_an_argument_menu_lets_through_only_the_value_it_marks(width) -> None:
    """`Enter` was seen to run `/goal pause` as typed with this menu open (0.179.0)."""
    capture = _capture("argument_menu", width)
    assert _first(capture) is None
    assert enter_refusal(capture, CODEX, "/goal pause") is None
    lines = capture.splitlines()
    (marked,) = (at for at, line in enumerate(lines) if unstyled(line).startswith("› pause"))
    lines[marked] = "› clear"
    assert enter_refusal("\n".join(lines), CODEX, "/goal pause") is PromptReason.MENU


@pytest.mark.parametrize("width", WIDTHS)
def test_a_bare_command_with_more_lines_under_it_is_not_entered(width) -> None:
    """Codex runs `/status` and drops the second line."""
    capture = _capture("command_lines", width)
    assert composer_draft(capture, CODEX) is not None
    assert enter_refusal(capture, CODEX, "/status\nplease") is PromptReason.MENU


def test_a_usage_warning_above_the_composer_is_not_a_menu() -> None:
    (warning,) = (line for line in IDLE.splitlines() if "⚠ weekly limit" in unstyled(line))
    lines = _capture("command_arguments", 100).splitlines()
    box = next(at for at, line in enumerate(lines) if unstyled(line).startswith("› /status now"))
    assert not unstyled(lines[box - 2]).strip() and not unstyled(lines[box - 3]).strip()
    lines[box - 2] = warning
    assert enter_refusal("\n".join(lines), CODEX, "/status now") is None
    lines[box - 3] = "  /status  something new"
    assert enter_refusal("\n".join(lines), CODEX, "/status now") is PromptReason.MENU


def test_a_menu_free_box_further_up_says_nothing_about_this_one() -> None:
    lines = _capture("command_arguments", 100).splitlines()
    box = next(at for at, line in enumerate(lines) if unstyled(line).startswith("› /status now"))
    quoted = ["", lines[box - 1], "› /status now", ""]
    lines[box - 2 : box - 1] = [*quoted, "  /status  something new"]
    assert enter_refusal("\n".join(lines), CODEX, "/status now") is PromptReason.MENU


def test_a_message_in_the_transcript_is_not_a_menu() -> None:
    """One with two spaces after its first word would read as one, and `Enter` would then run the
    very command that was typed."""
    lines = _capture("command_unknown", 100).splitlines()
    box = next(at for at, line in enumerate(lines) if line.startswith("› /zzz"))
    lines[box - 3 : box - 1] = ["› /zzz of mine", ""]
    said = "\n".join(lines)
    assert composer_draft(said, CODEX) == "/zzz"
    assert _first(said) is None
    assert enter_refusal(said, CODEX, "/zzz") is PromptReason.MENU


def test_no_codex_screen_without_a_menu_reads_as_one() -> None:
    menus = {f"composed_menu_{name}_{w}" for name in ("open", "prefix", "status") for w in WIDTHS}
    seen = {path.stem: path.read_text(encoding="utf-8") for path in PANES.glob("*.txt")}
    assert menus < set(seen)
    assert {name for name, capture in seen.items() if _first(capture) is not None} == menus
    assert not [name for name in menus if _menu_free(seen[name])]


class _Pane(InterruptPane):
    """Idle, then holding what was pasted, then idle again once `Enter` is pressed."""

    def __init__(self, tmp_path, pasted: str) -> None:
        super().__init__(tmp_path, "codex", IDLE, IDLE, marked=False)
        self._pasted = pasted

    async def run(self, *argv: str) -> str:
        if "paste-buffer" in argv:
            self.before = self._pasted
        return await super().run(*argv)


async def test_a_command_is_typed_and_run_and_an_unknown_one_is_not_entered(tmp_path) -> None:
    pane = _Pane(tmp_path / "known", _capture("menu_status", 100))
    sent = await pane.terminal.send_prompt(pane.session_id, "/status")
    assert sent.outcome is PromptOutcome.SENT
    assert pane.keys == ["Enter"]

    pane = _Pane(tmp_path / "unknown", _capture("command_unknown", 100))
    held = await pane.terminal.send_prompt(pane.session_id, "/zzz")
    assert (held.outcome, held.reason) == (PromptOutcome.UNCONFIRMED, PromptReason.MENU)
    assert pane.keys == []
