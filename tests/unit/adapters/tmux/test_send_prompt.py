"""`send_prompt` types an owner's message into an idle pane, and nowhere else (DEC-099).

Driven at the argv level: the runner below answers tmux as a real server would (real `list-panes`
lines, real captures from `tests/fixtures/panes/claude/`), and records every argument vector and
every byte handed to `load-buffer` on stdin. So "the text is never a `send-keys` argument" is a
statement about the calls actually made, not about which method was called.

The two rules that carry the safety, each with its own cases:
- **Nothing is typed unless a fresh capture reads an empty, idle composer.** Busy, a dialog, a
  composer already holding text, an unrecognised screen, a dead pane: refused, nothing sent.
- **`Enter` is pressed only on a capture showing the pasted draft and no dialog** -- a dialog can
  arrive between the check and the paste, and every approval opens on its yes option. Otherwise
  the delivery is reported unconfirmed and no key is pressed, ever twice.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cursor_generation import runs_grok

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import TerminalWaits, TmuxTerminal
from remote_agents.domain.models import SessionId
from remote_agents.ports.terminal import PromptOutcome, PromptReason

from .support_targeting import pane_line

_PANES = Path(__file__).resolve().parents[3] / "fixtures" / "panes"
_WAITS = TerminalWaits(prompt_settle=0.0, prompt_bound=2.0)


def _screen(agent: str, name: str) -> str:
    return (_PANES / agent / f"{name}.txt").read_text(encoding="utf-8")


#: The draft `claude/composed.txt` shows, so a paste of it reads back as itself.
_DRAFTED = (
    "Count from 1 to 60, one number per line, then say the word pong.\n"
    "This second line mentions Enter and C-c as plain words."
)


class PromptPane:
    """One managed pane on a fake server: a listing, a queue of screens, and a record."""

    def __init__(
        self,
        screens: list[str],
        *,
        profile: str = "claude",
        dead: bool = False,
        listed: bool = True,
        hang_on: str | tuple[str, ...] | None = None,
        fail_on: str | None = None,
        title: str = "",
    ) -> None:
        self.session_id = SessionId.new()
        self._title = title
        self._screens = list(screens)
        self._profile = profile
        self._dead = dead
        self._listed = listed
        self._hang_on = hang_on
        self._fail_on = fail_on
        self.calls: list[tuple[str, ...]] = []
        self.stdin: list[str] = []

    def _line(self) -> str:
        fields = pane_line("%1", self.session_id, "2").split("|")
        fields[4] = "1" if self._dead else "0"
        fields[9] = self._profile
        return "|".join(fields)

    async def run(self, *argv: str) -> str:
        self.calls.append(argv)
        hangs = (self._hang_on,) if isinstance(self._hang_on, str) else (self._hang_on or ())
        if any(word in argv for word in hangs):
            await asyncio.sleep(3600)
        first_capture = "capture-pane" in argv and not any(
            "capture-pane" in call for call in self.calls[:-1]
        )
        if self._fail_on == "first-capture" and first_capture:
            raise RuntimeError("tmux command failed: something tmux has never said before")
        if self._fail_on is not None and self._fail_on in argv:
            raise RuntimeError("tmux command failed: something tmux has never said before")
        if "list-panes" in argv:
            return self._line() if self._listed else ""
        if "capture-pane" in argv:
            return self._screens.pop(0) if len(self._screens) > 1 else self._screens[0]
        if "#{pane_title}" in argv:
            return self._title
        return ""

    async def feed(self, data: str, *argv: str) -> str:
        self.stdin.append(data)
        return await self.run(*argv)

    @property
    def typed(self) -> list[tuple[str, ...]]:
        return [
            call for call in self.calls if {"send-keys", "paste-buffer", "load-buffer"} & set(call)
        ]

    @property
    def keys(self) -> list[str]:
        return [call[-1] for call in self.calls if "send-keys" in call]


def _terminal(pane: PromptPane) -> TmuxTerminal:
    composers = {
        str(descriptor.profile_id): descriptor
        for descriptor in provider_descriptors()
        if descriptor.composer is not None
    }
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-prompt", pane),
        {},
        {},
        startup_timeout=1.0,
        composers=composers,
        waits=_WAITS,
        generation_of=runs_grok,
    )


def _send(pane: PromptPane, text: str):
    return asyncio.run(_terminal(pane).send_prompt(pane.session_id, text))


# --- the idle path -------------------------------------------------------------------------


def test_an_idle_pane_gets_the_text_through_a_buffer_then_one_enter() -> None:
    pane = PromptPane(
        [_screen("claude", "idle"), _screen("claude", "composed"), _screen("claude", "busy")]
    )

    delivery = _send(pane, _DRAFTED)

    assert delivery.outcome is PromptOutcome.SENT
    assert pane.stdin == [_DRAFTED], "the text travels on stdin to load-buffer, and only there"
    load = next(call for call in pane.calls if "load-buffer" in call)
    paste = next(call for call in pane.calls if "paste-buffer" in call)
    buffer = f"ra-relay-{pane.session_id}"
    assert load[-3:] == ("-b", buffer, "-")
    assert {"-d", "-p", "-r"} <= set(paste) and buffer in paste
    assert pane.keys == ["Enter"], "exactly one key, and it is Enter"


@pytest.mark.parametrize(
    ("profile", "text", "typed"),
    [
        ("agy", "look at @he", "look at @he "),
        ("agy", "see @a.py\nand @b.py", "see @a.py\nand @b.py "),
        ("agy", "/btw look at @he", "/btw look at @he "),
        ("agy", "@he is a file", "@he is a file"),
        ("agy", "mail me@example.org", "mail me@example.org"),
        ("agy", "/model", "/model"),
        ("claude", "look at @he", "look at @he"),
    ],
)
def test_a_file_named_last_is_closed_with_a_space_where_its_list_takes_enter(
    profile: str, text: str, typed: str
) -> None:
    """Antigravity opens a list on it, and `Enter` picks a file and sends nothing."""
    pane = PromptPane([_screen(profile, "idle")], profile=profile)

    _send(pane, text)

    assert pane.stdin == [typed]


def test_a_one_program_pane_is_typed_into_with_no_lookup() -> None:
    """BL-151 leaves only a profile running several programs unverified without a lookup:
    a Claude pane on a terminal composed with none still gets its prompt."""
    pane = PromptPane(
        [_screen("claude", "idle"), _screen("claude", "composed"), _screen("claude", "busy")]
    )
    composers = {
        str(descriptor.profile_id): descriptor
        for descriptor in provider_descriptors()
        if descriptor.composer is not None
    }
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-prompt", pane),
        {},
        {},
        startup_timeout=1.0,
        composers=composers,
        waits=_WAITS,
    )

    delivery = asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))

    assert delivery.outcome is PromptOutcome.SENT
    assert pane.keys == ["Enter"]


def test_every_capture_the_relay_judges_by_keeps_its_styling() -> None:
    """`-e`: Claude's suggested next message is told from a draft only by being drawn dim."""
    pane = PromptPane(
        [_screen("claude", "idle"), _screen("claude", "composed"), _screen("claude", "busy")]
    )
    assert _send(pane, _DRAFTED).outcome is PromptOutcome.SENT

    captures = [call for call in pane.calls if "capture-pane" in call]
    assert captures and all("-e" in call for call in captures), captures


def test_the_text_is_never_an_argument_to_any_tmux_call() -> None:
    hostile = "Enter\nC-c\n$(rm -rf ~)\n; kill-server"
    pane = PromptPane([_screen("claude", "idle"), _screen("claude", "idle")])

    _send(pane, hostile)

    for call in pane.calls:
        for line in hostile.splitlines():
            assert line not in call, f"{line!r} reached argv: {call}"


# --- refused before anything is typed ----------------------------------------------------


@pytest.mark.parametrize(
    ("screen", "reason"),
    [
        (("claude", "busy"), PromptReason.BUSY),
        (("claude", "busy_tool"), PromptReason.BUSY),
        (("claude", "dialog_approval"), PromptReason.DIALOG),
        (("claude", "composed"), PromptReason.COMPOSING),
        (("codex", "idle"), PromptReason.UNRECOGNISED),
    ],
    ids=["busy", "busy-tool", "dialog", "composing", "another-agents-screen"],
)
def test_a_pane_that_is_not_idle_is_refused_by_name_and_nothing_is_typed(screen, reason) -> None:
    pane = PromptPane([_screen(*screen)])

    delivery = _send(pane, "hello")

    assert delivery.outcome is PromptOutcome.REFUSED
    assert delivery.reason is reason
    assert pane.typed == [] and pane.stdin == []


@pytest.mark.parametrize(("dead", "listed"), [(True, True), (False, False)], ids=["dead", "gone"])
def test_a_pane_that_is_not_running_is_refused_before_anything_is_typed(dead, listed) -> None:
    """DEC-022: `send-keys` into a dead pane exits 0, so liveness is read first."""
    pane = PromptPane([_screen("claude", "idle")], dead=dead, listed=listed)

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
    assert pane.typed == []


def test_an_agent_that_declares_no_composer_is_never_typed_into() -> None:
    pane = PromptPane([_screen("claude", "idle")], profile="no-such-agent")

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.NO_COMPOSER)
    assert pane.typed == []


@pytest.mark.parametrize(
    "text", ["", "   \n\t ", "\x1b\x03\r\x7f"], ids=["empty", "blank", "controls"]
)
def test_empty_or_control_only_text_is_refused(text: str) -> None:
    pane = PromptPane([_screen("claude", "idle")])

    delivery = _send(pane, text)

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.EMPTY)
    assert pane.typed == []


@pytest.mark.parametrize("text", ["!rm -rf build", "  !ls", "\n!whoami"])
def test_a_message_that_would_run_as_a_shell_command_is_refused(text: str) -> None:
    """The owner's ruling (DEC-099): a leading `!` enters shell mode in Claude and Codex."""
    pane = PromptPane([_screen("claude", "idle")])

    delivery = _send(pane, text)

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.SHELL)
    assert pane.typed == []


def test_control_characters_are_stripped_before_the_buffer() -> None:
    """`ESC [201~` would end the bracketed paste early; CR and ETX would act as keys."""
    pane = PromptPane([_screen("claude", "idle"), _screen("claude", "idle")])

    _send(pane, "one\x1b[201~two\rthree\x03four\r\nfive")

    (sent,) = pane.stdin
    assert "\x1b" not in sent and "\x03" not in sent and "\r" not in sent
    assert sent == "one[201~two\nthreefour\nfive"


# --- the Enter guard ----------------------------------------------------------------------


def test_a_dialog_that_appears_after_the_paste_gets_no_enter() -> None:
    pane = PromptPane([_screen("claude", "idle"), _screen("claude", "dialog_approval")])

    delivery = _send(pane, _DRAFTED)

    assert delivery.outcome is PromptOutcome.UNCONFIRMED
    assert delivery.reason is PromptReason.DIALOG
    assert pane.keys == [], "an Enter here would answer the dialog on its yes option"


def test_a_capture_that_does_not_show_the_draft_gets_no_enter() -> None:
    pane = PromptPane([_screen("claude", "idle"), _screen("claude", "composed")])

    delivery = _send(pane, "something else entirely")

    assert (delivery.outcome, delivery.reason) == (
        PromptOutcome.UNCONFIRMED,
        PromptReason.DRAFT_NOT_SEEN,
    )
    assert pane.keys == []


def test_a_folded_long_paste_counts_as_the_draft() -> None:
    long = "Long relayed message word. " * 110
    pane = PromptPane(
        [_screen("claude", "idle"), _screen("claude", "composed_long"), _screen("claude", "busy")]
    )

    delivery = _send(pane, long)

    assert delivery.outcome is PromptOutcome.SENT
    assert pane.keys == ["Enter"]


def test_a_submit_that_is_not_seen_is_unconfirmed_and_never_repeated() -> None:
    pane = PromptPane(
        [_screen("claude", "idle"), _screen("claude", "composed"), _screen("claude", "composed")]
    )

    delivery = _send(pane, _DRAFTED)

    assert (delivery.outcome, delivery.reason) == (
        PromptOutcome.UNCONFIRMED,
        PromptReason.SUBMIT_NOT_SEEN,
    )
    assert pane.keys == ["Enter"], "one Enter, never a second"
    assert len(pane.stdin) == 1, "one paste, never a second"


#: The message measured in `opencode/composed_submitting.txt` and `opencode/busy_submitted.txt`.
_OPENCODE_SENT = "Reply with exactly the word PONG and nothing else. Do not use tools."


def test_a_submit_drawn_late_is_read_again_and_sent_with_one_enter() -> None:
    """OpenCode 2.6.4 keeps a session's first message in its box for about 0.7 s after `Enter`
    (measured 2026-12-20 on a real pane, 0.1 s apart: `composed_submitting.txt` until 0.64 s, then
    `busy_submitted.txt`), longer than the half-second settle. One read after `Enter` reported every
    such delivery unconfirmed, the live rollover's plan command among them. The read is repeated;
    the key never is."""
    submitting = _screen("opencode", "composed_submitting")
    pane = PromptPane(
        [
            _screen("opencode", "idle"),
            submitting,
            submitting,
            _screen("opencode", "busy_submitted"),
        ],
        profile="opencode",
    )

    delivery = _send(pane, _OPENCODE_SENT)

    assert delivery.outcome is PromptOutcome.SENT, delivery
    assert pane.keys == ["Enter"], "one Enter, never a second"
    assert len(pane.stdin) == 1, "one paste, never a second"


def test_a_slash_command_is_submitted_only_when_the_menu_offers_exactly_it() -> None:
    menu = _screen("claude", "composed_slash")
    sent = PromptPane([_screen("claude", "idle"), menu, _screen("claude", "idle")])
    partial = PromptPane([_screen("claude", "idle"), menu.replace("❯\xa0/status", "❯\xa0/stat")])

    assert _send(sent, "/status").outcome is PromptOutcome.SENT
    assert sent.keys == ["Enter"]
    delivery = _send(partial, "/stat")
    assert (delivery.outcome, delivery.reason) == (
        PromptOutcome.UNCONFIRMED,
        PromptReason.MENU,
    )
    assert partial.keys == [], "Enter would run the highlighted /status, not what was typed"


def test_a_tmux_call_that_never_returns_is_bounded() -> None:
    pane = PromptPane([_screen("claude", "idle")], hang_on="paste-buffer")

    delivery = _send(pane, "hello")

    assert delivery.outcome is PromptOutcome.UNCONFIRMED
    assert delivery.reason is PromptReason.TIMEOUT
    assert pane.keys == []


# --- Tier-1 review findings (2026-09-23) --------------------------------------------------


def test_a_slash_command_whose_menu_cannot_be_read_gets_no_enter() -> None:
    """Fail closed: a declared menu pattern that does not match is not a menu that agreed."""
    composed = _screen("claude", "composed")
    typed, replaced = re.subn(
        r"^❯\s*Count from[^\n]*\n\s+This second line[^\n]*$", "❯ /logout", composed, flags=re.M
    )
    assert replaced == 1, "the fixture's draft moved; rebuild this screen"
    pane = PromptPane([_screen("claude", "idle"), typed])

    delivery = _send(pane, "/logout")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.UNCONFIRMED, PromptReason.MENU)
    assert pane.keys == []


def test_a_timeout_inside_load_buffer_still_deletes_the_buffer() -> None:
    """The server may hold the owner's words even though the call never returned."""
    pane = PromptPane([_screen("claude", "idle")], hang_on="load-buffer")

    delivery = _send(pane, "hello")

    assert delivery.reason is PromptReason.TIMEOUT
    buffer = f"ra-relay-{pane.session_id}"
    assert any("delete-buffer" in call and buffer in call for call in pane.calls), pane.calls


@pytest.mark.parametrize("failing", ["paste-buffer", "send-keys"])
def test_any_other_tmux_failure_mid_delivery_is_unconfirmed_not_raised(failing: str) -> None:
    screens = [_screen("claude", "idle"), _screen("claude", "composed")]
    pane = PromptPane(screens, fail_on=failing)

    delivery = _send(pane, _DRAFTED)

    assert (delivery.outcome, delivery.reason) == (
        PromptOutcome.UNCONFIRMED,
        PromptReason.TMUX_ERROR,
    )


def test_a_tmux_failure_before_anything_was_typed_is_a_refusal() -> None:
    """Nothing reached the pane, so the owner is told so -- not that it may have landed."""
    pane = PromptPane([_screen("claude", "idle")], fail_on="first-capture")

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
    assert pane.typed == []


def test_a_tmux_failure_leaving_the_mode_is_a_refusal_with_nothing_typed() -> None:
    """`copy-mode -q` runs before the paste, so a failure there typed nothing."""
    pane = PromptPane([_screen("claude", "idle")], fail_on="copy-mode")

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
    assert pane.typed == []


def test_a_busy_pane_is_refused_without_leaving_its_mode() -> None:
    """Out of a mode only to type: a refused relay keeps the owner's scroll-back."""
    pane = PromptPane([_screen("claude", "busy")])

    _send(pane, "hello")

    assert pane.typed == []
    assert not any("copy-mode" in call for call in pane.calls), pane.calls


def test_a_cleanup_that_hangs_does_not_outlast_the_bound() -> None:
    """The buffer's deletion is bounded too, or a stalled tmux freezes the bot after all."""
    import time

    pane = PromptPane([_screen("claude", "idle")], hang_on=("load-buffer", "delete-buffer"))
    started = time.monotonic()

    delivery = _send(pane, "hello")

    assert delivery.reason is PromptReason.TIMEOUT
    assert time.monotonic() - started < 6, "the cleanup ran past the relay's time bound"


# --- Stage 2 gate evaluator, Material (2026-09-23) -----------------------------------------


def test_an_empty_shell_mode_composer_is_not_idle() -> None:
    """Claude's `!` shell mode: anything pasted and submitted there runs as a shell command."""
    shell = re.sub(r"^❯\s*$", "! ", _screen("claude", "idle"), count=1, flags=re.M)
    assert shell != _screen("claude", "idle"), "the idle fixture's composer moved"
    pane = PromptPane([shell])

    delivery = _send(pane, "hello")

    assert delivery.outcome is PromptOutcome.REFUSED
    assert pane.typed == []


def test_another_sender_holding_the_pane_is_a_refusal_not_an_exception(
    monkeypatch, tmp_path
) -> None:
    from remote_agents.adapters.tmux import gateway as gateway_module
    from remote_agents.adapters.tmux.key_lock import KeysBusy

    class Held:
        async def __aenter__(self):
            raise KeysBusy("another process is still typing into this pane")

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(gateway_module.TmuxGateway, "_keys_for", lambda self, session: Held())
    pane = PromptPane([_screen("claude", "idle")])

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.KEYS_BUSY)
    assert pane.typed == []


def test_a_tmux_failure_finding_the_pane_is_a_refusal_not_an_exception(monkeypatch) -> None:
    from remote_agents.adapters.tmux import gateway as gateway_module

    async def broken(self, session_id):
        raise RuntimeError("tmux command failed: something tmux has never said before")

    monkeypatch.setattr(gateway_module.TmuxGateway, "_following_target", broken)
    pane = PromptPane([_screen("claude", "idle")])

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
    assert pane.typed == []


@pytest.mark.parametrize("agent", ["opencode"])
def test_a_slash_command_is_refused_before_pasting_where_no_menu_can_be_read(agent: str) -> None:
    """Pasted and never submitted, it would strand a draft that refuses every later message."""
    pane = PromptPane([_screen(agent, "idle")], profile=agent)

    delivery = _send(pane, "/status")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.MENU)
    assert pane.typed == []


# --- Stage 2 gate, adversarial second pass (2026-09-23) -------------------------------------


def test_a_hard_wrapped_long_token_still_reads_back_as_the_draft() -> None:
    """A URL longer than the pane wraps without a space; the draft must still match."""
    url = "https://example.com/" + "a" * 150
    composed = re.sub(
        r"^❯\s*Count from[^\n]*\n\s+This second line[^\n]*$",
        "❯ " + url[:100] + "\n  " + url[100:],
        _screen("claude", "composed"),
        flags=re.M,
    )
    pane = PromptPane([_screen("claude", "idle"), composed, _screen("claude", "busy")])

    assert _send(pane, url).outcome is PromptOutcome.SENT
    assert pane.keys == ["Enter"]


def test_a_draft_drawn_a_frame_late_is_read_again_before_giving_up() -> None:
    pane = PromptPane(
        [
            _screen("claude", "idle"),
            _screen("claude", "idle"),  # the paste not yet drawn
            _screen("claude", "composed"),
            _screen("claude", "busy"),
        ]
    )

    assert _send(pane, _DRAFTED).outcome is PromptOutcome.SENT
    assert pane.keys == ["Enter"]


@pytest.mark.parametrize(
    "text", ["\ufeff/logout", "\u200b!rm -rf build", "a\u202eb", "one\u2028two"],
    ids=["bom-slash", "zwsp-bang", "bidi", "line-separator"],
)  # fmt: skip
def test_invisible_format_characters_cannot_hide_a_command_prefix(text: str) -> None:
    from remote_agents.ports.prompt_rules import prompt_text

    cleaned = prompt_text(text)

    assert not any(ord(ch) in (0xFEFF, 0x200B, 0x202E, 0x2028) for ch in cleaned), repr(cleaned)
    if text.endswith("two"):
        assert cleaned == "one\ntwo"


# --- a turn Codex draws only in its title ----------------------------------------------------
#
# Codex 0.155.1 draws no busy line while it streams its answer: the composer rows are the same
# bytes as after the turn. Its pane title carries a braille spinner for the whole turn
# (`⠋ Count to 150 | workspace`, measured 2026-09-23), so the relay reads the title too, under
# the same lock hold as the capture it judges.

_SPINNING = "⠋ Count to 150 | workspace"


def test_a_codex_pane_whose_title_spins_is_refused_busy_and_nothing_is_typed() -> None:
    pane = PromptPane([_screen("codex", "idle")], profile="codex", title=_SPINNING)

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.BUSY)
    assert pane.typed == []


@pytest.mark.parametrize("name", ["busy", "busy_hollow", "busy_tool", "busy_0170_survivor"])
def test_a_codex_busy_line_on_screen_is_refused_as_busy_on_screen(name: str) -> None:
    """BL-137: the on-screen busy line is a running turn, whatever the title says; the title
    alone is also a Codex boot, so only the line earns `BUSY_ON_SCREEN`."""
    for title in (_SPINNING, "workspace"):
        pane = PromptPane([_screen("codex", name)], profile="codex", title=title)

        delivery = _send(pane, "hello")

        assert (delivery.outcome, delivery.reason) == (
            PromptOutcome.REFUSED,
            PromptReason.BUSY_ON_SCREEN,
        ), title
        assert pane.typed == []


@pytest.mark.parametrize(
    "line",
    [
        "• Starting MCP servers (0s • esc to interrupt)",
        "◦ Booting MCP server: slow (3s • esc to interrupt)",
        "• Press esc to interrupt if this takes too long…",
    ],
    ids=["mcp-start", "mcp-boot", "transcript-line"],
)
def test_a_codex_busy_line_that_is_not_a_running_turn_is_plain_busy(line: str) -> None:
    """A boot's MCP status and a transcript line match Codex's busy pattern, so the pane is not
    typed into, but neither is a turn that outlived the pane (BL-137, DEC-142)."""
    idle = _screen("codex", "idle_0170_after_reboot")
    screen = idle.replace("› Ask Codex to do anything", f"{line}\n› Ask Codex to do anything", 1)
    assert line in screen
    pane = PromptPane([screen], profile="codex", title="workspace")

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.BUSY)
    assert pane.typed == []


def test_a_codex_boot_whose_title_spins_over_an_idle_screen_is_plain_busy() -> None:
    """Measured on 0.170.0 after a reboot, a slow MCP server starting (Task 3.1)."""
    pane = PromptPane(
        [_screen("codex", "idle_0170_after_reboot")], profile="codex", title="⠋ ra-restart"
    )

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.BUSY)
    assert pane.typed == []


def test_a_codex_pane_whose_title_has_stopped_spinning_gets_the_text() -> None:
    pane = PromptPane(
        [_screen("codex", "idle"), _screen("codex", "composed"), _screen("codex", "idle")],
        profile="codex",
        title="Count to 150 | workspace",
    )

    assert _send(pane, "hello").outcome is not PromptOutcome.REFUSED
    assert pane.stdin == ["hello"]


def test_the_title_is_read_inside_the_lock_right_before_the_pre_paste_capture(
    monkeypatch,
) -> None:
    from remote_agents.adapters.tmux import gateway as gateway_module

    pane = PromptPane([_screen("codex", "idle")], profile="codex", title=_SPINNING)

    class Recorded:
        async def __aenter__(self):
            pane.calls.append(("lock-taken",))

        async def __aexit__(self, *_):
            pane.calls.append(("lock-released",))

    monkeypatch.setattr(gateway_module.TmuxGateway, "_keys_for", lambda self, session: Recorded())

    _send(pane, "hello")

    def step(call: tuple[str, ...]) -> str:
        if call[0].startswith("lock"):
            return call[0]
        if "#{pane_title}" in call:
            return "title"
        return "capture" if "capture-pane" in call else ""

    judged = [step(call) for call in pane.calls if step(call)]
    assert judged[:3] == ["lock-taken", "title", "capture"], judged
    assert judged[-1] == "lock-released", judged


def test_a_title_read_that_fails_is_a_refusal_and_nothing_is_typed() -> None:
    """The title read is the first tmux call under the lock; its failure touches nothing."""
    pane = PromptPane([_screen("codex", "idle")], profile="codex", fail_on="#{pane_title}")

    delivery = _send(pane, "hello")

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.REFUSED, PromptReason.TMUX_ERROR)
    assert pane.typed == []


def test_the_title_is_never_in_the_steps_repr() -> None:
    from remote_agents.adapters.tmux.gateway import PromptSteps

    assert "Count to 150" not in repr(PromptSteps("screen", title=_SPINNING))


# --- the turn marker, read under the same hold as the capture (BL-108) -----------------------

_TURN_STATES = _PANES / "turn_states"


def _turn_state(name: str) -> str:
    return (_TURN_STATES / "claude" / f"{name}.txt").read_text(encoding="utf-8")


class _Markers:
    """A `TurnMarkers` that records when it was read, against the pane's calls so far."""

    def __init__(self, pane: PromptPane, age: float | None) -> None:
        self._pane = pane
        self._started = None if age is None else datetime.now(UTC) - timedelta(seconds=age)
        self.read_after: list[tuple[str, ...]] | None = None
        self.ended: list[str] = []

    def start(self, session_id: str) -> None:
        raise AssertionError("the terminal never starts a turn")

    def end(self, session_id: str) -> None:
        self.ended.append(session_id)
        self._started = None

    def started_at(self, session_id: str) -> datetime | None:
        assert session_id == str(self._pane.session_id)
        self.read_after = list(self._pane.calls)
        return self._started

    def sessions(self) -> tuple[str, ...]:
        return () if self._started is None else (str(self._pane.session_id),)


def _marked_send(pane: PromptPane, markers: _Markers, text: str = _DRAFTED):
    composers = {
        str(descriptor.profile_id): descriptor
        for descriptor in provider_descriptors()
        if descriptor.composer is not None
    }
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-prompt", pane),
        {},
        {},
        startup_timeout=1.0,
        composers=composers,
        waits=_WAITS,
        turn_markers=markers,
    )
    return asyncio.run(terminal.send_prompt(pane.session_id, text))


@pytest.mark.parametrize("age", [0.2, 60.0])
def test_a_marked_turn_still_streaming_is_refused_as_busy_and_nothing_is_typed(age: float) -> None:
    pane = PromptPane([_turn_state("streaming_answer")])
    markers = _Markers(pane, age)

    delivery = _marked_send(pane, markers)

    assert delivery.outcome is PromptOutcome.REFUSED
    assert delivery.reason is PromptReason.BUSY
    assert pane.typed == []
    assert markers.ended == []


def test_an_interrupted_turn_older_than_the_grace_is_typed_into_and_its_marker_ended() -> None:
    pane = PromptPane(
        [_turn_state("interrupted"), _screen("claude", "composed"), _screen("claude", "busy")]
    )
    markers = _Markers(pane, 60.0)

    delivery = _marked_send(pane, markers)

    assert delivery.outcome is PromptOutcome.SENT
    assert markers.ended == [str(pane.session_id)]


def test_an_interrupted_screen_under_a_fresh_marker_waits() -> None:
    pane = PromptPane([_turn_state("interrupted")])
    markers = _Markers(pane, 0.2)

    delivery = _marked_send(pane, markers)

    assert delivery.reason is PromptReason.BUSY
    assert pane.typed == []
    assert markers.ended == []


def test_no_marker_reads_the_screen_alone_as_before() -> None:
    pane = PromptPane(
        [_turn_state("streaming_answer"), _screen("claude", "composed"), _screen("claude", "busy")]
    )
    markers = _Markers(pane, None)

    assert _marked_send(pane, markers).outcome is PromptOutcome.SENT
    assert markers.ended == []


def test_the_marker_is_read_after_the_capture_and_before_anything_is_typed() -> None:
    """Inside the one key-lock hold the capture is taken under (DEC-103), never beside it."""
    pane = PromptPane([_turn_state("streaming_answer")])
    markers = _Markers(pane, 60.0)

    _marked_send(pane, markers)

    assert markers.read_after is not None
    assert any("capture-pane" in call for call in markers.read_after)
    assert not any(
        {"load-buffer", "paste-buffer", "send-keys"} & set(call) for call in markers.read_after
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _clocked_terminal(pane: PromptPane, markers: _Markers, clock: _Clock) -> TmuxTerminal:
    composers = {
        str(descriptor.profile_id): descriptor
        for descriptor in provider_descriptors()
        if descriptor.composer is not None
    }
    return TmuxTerminal(
        TmuxGateway("remote-agents-test-prompt", pane),
        {},
        {},
        startup_timeout=1.0,
        composers=composers,
        waits=_WAITS,
        turn_markers=markers,
        clock=clock,
    )


def test_a_marked_turn_whose_transcript_stands_still_long_enough_is_over() -> None:
    """After an Esc and a `/clear`, no end line is left; a static screen still shows no turn."""
    cleared = _screen("claude", "idle")
    pane = PromptPane([cleared, cleared, _screen("claude", "composed"), _screen("claude", "busy")])
    markers = _Markers(pane, 600.0)
    clock = _Clock()
    terminal = _clocked_terminal(pane, markers, clock)

    first = asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))
    clock.now += 25.0
    second = asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))

    assert first.reason is PromptReason.BUSY
    assert second.outcome is PromptOutcome.SENT
    assert markers.ended == [str(pane.session_id)]


def test_a_transcript_that_moved_is_not_standing_still() -> None:
    pane = PromptPane([_turn_state("streaming_answer"), _turn_state("streaming_below_old_footer")])
    markers = _Markers(pane, 600.0)
    clock = _Clock()
    terminal = _clocked_terminal(pane, markers, clock)

    asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))
    clock.now += 25.0
    second = asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))

    assert second.reason is PromptReason.BUSY
    assert markers.ended == []


def test_a_transcript_still_for_less_than_the_window_is_not_over() -> None:
    cleared = _screen("claude", "idle")
    pane = PromptPane([cleared])
    markers = _Markers(pane, 600.0)
    clock = _Clock()
    terminal = _clocked_terminal(pane, markers, clock)

    asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))
    clock.now += 10.0
    second = asyncio.run(terminal.send_prompt(pane.session_id, _DRAFTED))

    assert second.reason is PromptReason.BUSY
    assert markers.ended == []


# --- a draft that shows only its end ---------------------------------------------------------

_LONG = json.loads((_PANES.parent / "agy_draft_views.json").read_text(encoding="utf-8"))["drafts"]
_ALONE = [name for name, draft in _LONG.items() if not draft["typed"]]


class LongDraftPane(PromptPane):
    """An Antigravity whose box holds `rows` once pasted into, and moves as the real one's does."""

    def __init__(self, rows: list[str], size: int, *, shows: dict[int, str] | None = None) -> None:
        super().__init__([_screen("agy", "idle")], profile="agy")
        self._rows, self._size = rows, size
        self._cursor, self._top = len(rows) - 1, len(rows) - size
        self._shows = shows or {}
        self._held = False
        self.keys_pressed: list[str] = []

    async def run(self, *argv: str) -> str:
        if "paste-buffer" in argv:
            self._held = True
        if "send-keys" in argv:
            for key in argv[argv.index("-t") + 2 :]:
                self._press(key)
        answer = await super().run(*argv)
        if "capture-pane" not in argv or not self._held:
            return answer
        if len(self.keys_pressed) in self._shows:
            return self._shows[len(self.keys_pressed)]
        rule = "─" * 80
        return "\n".join([rule, *self.view(), f"{rule[10:]} ctx 0% ──", " " * 60 + "Gemini"])

    def _press(self, key: str) -> None:
        self.keys_pressed.append(key)
        last = len(self._rows) - 1
        self._cursor = {"C-Home": 0, "C-End": last, "Down": min(self._cursor + 1, last)}.get(
            key, self._cursor
        )
        self._top = min(max(self._top, self._cursor - self._size + 1), self._cursor)
        self._held = self._held and key != "Enter"

    def view(self) -> list[str]:
        below = len(self._rows) - self._top - self._size
        return [
            *([f"> ↑ {self._top} more line{'s' * (self._top > 1)}"] if self._top else []),
            *self._rows[self._top : self._top + self._size],
            *([f"  ↓ {below} more line{'s' * (below > 1)}"] if below > 0 else []),
        ]


@pytest.mark.parametrize("name", _LONG)
def test_the_pane_of_these_tests_moves_as_antigravity_s_does(name: str) -> None:
    draft = _LONG[name]
    pane, size = LongDraftPane(draft["rows"], draft["size"]), draft["size"]
    for look, measured in enumerate(draft["views"]):
        for key in (
            [[], ["C-Home"], ["Down"] * (2 * size - 1)][look] if look < 3 else (["Down"] * size)
        ):
            pane._press(key)
        assert pane.view() == measured, look


@pytest.mark.parametrize("name", _ALONE)
def test_a_draft_taller_than_its_box_is_read_whole_before_enter(name: str) -> None:
    draft = _LONG[name]
    pane = LongDraftPane(draft["rows"], draft["size"])

    assert _send(pane, draft["text"]).outcome is PromptOutcome.SENT

    assert pane.keys_pressed[0] == "C-Home"
    assert pane.keys_pressed[-2:] == ["C-End", "Enter"]
    assert set(pane.keys_pressed[1:-2]) <= {"Down"}


@pytest.mark.parametrize("name", _ALONE)
def test_a_word_typed_at_the_cursor_between_two_looks_is_seen_by_a_later_one(name: str) -> None:
    """The row has room for it, so no count changes. Only what follows the last look goes unseen."""

    class Typing(LongDraftPane):
        looks, typed_after = 0, 0

        def view(self) -> list[str]:
            drawn = super().view()
            self.looks += 1
            if self.looks == self.typed_after:
                self._rows = [*self._rows]
                self._rows[self._cursor] += " no"
            return drawn

    draft = _LONG[name]
    alone = Typing(draft["rows"], draft["size"])
    assert _send(alone, draft["text"]).outcome is PromptOutcome.SENT

    for look in range(1, alone.looks):
        pane = Typing(draft["rows"], draft["size"])
        pane.typed_after = look
        assert _send(pane, draft["text"]).outcome is PromptOutcome.UNCONFIRMED, look
        assert "Enter" not in pane.keys_pressed, look


@pytest.mark.parametrize("name", _ALONE)
def test_a_page_nobody_asked_for_means_that_someone_moved_the_cursor(name: str) -> None:
    """Seen once, and back in its place at the next look. A late draw shows the page before."""

    class Moved(LongDraftPane):
        looks, moved_at = 0, 0

        def view(self) -> list[str]:
            self.looks += 1
            if self.looks != self.moved_at:
                return super().view()
            here, self._top = self._top, 1 if self._top != 1 else 2
            drawn, self._top = super().view(), here
            return drawn

    draft = _LONG[name]
    alone = Moved(draft["rows"], draft["size"])
    assert _send(alone, draft["text"]).outcome is PromptOutcome.SENT

    for look in range(2, alone.looks + 1):
        pane = Moved(draft["rows"], draft["size"])
        pane.moved_at = look
        assert _send(pane, draft["text"]).outcome is PromptOutcome.UNCONFIRMED, look
        assert "Enter" not in pane.keys_pressed, look


@pytest.mark.parametrize("name", [name for name in _LONG if name not in _ALONE])
def test_words_typed_in_front_of_a_long_message_are_not_submitted_with_it(name: str) -> None:
    """Few words, the message's own sentence once more, or all of it: wherever they stand."""
    draft = _LONG[name]
    pane = LongDraftPane(draft["rows"], draft["size"])

    delivery = _send(pane, draft["text"])

    assert delivery.outcome is PromptOutcome.UNCONFIRMED
    assert delivery.reason is PromptReason.DRAFT_NOT_SEEN
    assert "Enter" not in pane.keys_pressed
    assert pane.keys_pressed[-1] == "C-End", "the owner types on where they were"


@pytest.mark.parametrize("name", _ALONE)
def test_one_other_row_anywhere_in_a_long_draft_is_noticed(name: str) -> None:
    draft = _LONG[name]
    for at in range(len(draft["rows"])):
        rows = [*draft["rows"][:at], "  no, wait", *draft["rows"][at:]]
        pane = LongDraftPane(rows, draft["size"])
        assert _send(pane, draft["text"]).outcome is PromptOutcome.UNCONFIRMED, at
        assert "Enter" not in pane.keys_pressed, at


@pytest.mark.parametrize(
    ("then", "reason"),
    [("dialog_trust", PromptReason.DIALOG), ("idle", PromptReason.DRAFT_NOT_SEEN)],
)
@pytest.mark.parametrize("pressed", [1, 12, 23])
def test_a_screen_that_changes_during_the_look_gets_no_enter(
    then: str, reason: PromptReason, pressed: int
) -> None:
    draft = _LONG["prose_39x24"]
    pane = LongDraftPane(draft["rows"], draft["size"], shows={pressed: _screen("agy", then)})

    delivery = _send(pane, draft["text"])

    assert (delivery.outcome, delivery.reason) == (PromptOutcome.UNCONFIRMED, reason)
    assert "Enter" not in pane.keys_pressed


@pytest.mark.parametrize("late", [1, 2, 3])
def test_a_view_that_is_drawn_late_is_waited_for(late: int) -> None:
    class Late(LongDraftPane):
        waiting, drawn = 0, None

        def view(self) -> list[str]:
            fresh = super().view()
            if self.drawn is not None and fresh != self.drawn and self.waiting < late:
                self.waiting += 1
                return self.drawn
            self.drawn, self.waiting = fresh, 0
            return fresh

    draft = _LONG["prose_39x24"]
    pane = Late(draft["rows"], draft["size"])

    delivery = _send(pane, draft["text"])

    assert (delivery.outcome is PromptOutcome.SENT) is (late < 3)
    assert ("Enter" in pane.keys_pressed) is (late < 3)


def test_a_first_line_that_reads_like_the_pane_s_mark_is_a_line_of_the_message() -> None:
    """Nothing is out of sight here, so Ctrl+Home changes nothing."""
    rows = ["> ↑ 3 more lines", "  the rest of it"]
    pane = LongDraftPane(rows, size=2)

    assert _send(pane, "↑ 3 more lines\nthe rest of it").outcome is PromptOutcome.SENT
    assert pane.keys_pressed == ["C-Home", "C-End", "Enter"]


@pytest.mark.parametrize("size", [1, 2, 6])
@pytest.mark.parametrize("mark", ["↑ 3 more lines", "↓ 3 more lines"])
def test_a_last_line_that_reads_like_the_pane_s_mark_is_a_line_of_the_message(
    mark: str, size: int
) -> None:
    lines = [f"line {number}" for number in range(12)] + [mark]
    rows = ["> line 0", *(f"  {line}" for line in lines[1:])]
    pane = LongDraftPane(rows, size)

    assert _send(pane, "\n".join(lines)).outcome is PromptOutcome.SENT


def test_a_first_line_like_the_mark_is_read_in_a_message_taller_than_its_box_too() -> None:
    lines = ["↑ 3 more lines", *(f"line {number}" for number in range(12))]
    pane = LongDraftPane([f"> {lines[0]}", *(f"  {line}" for line in lines[1:])], size=6)

    assert _send(pane, "\n".join(lines)).outcome is PromptOutcome.SENT
