"""The rollover's stop (DEC-115): sent only onto an idle composer, judged under the key lock the
keys are sent under, and never by interrupting a turn. Anything else is refused as `not_idle`
with nothing typed, so a turn that started after the rollover looked is left running."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.ports.terminal import NOT_IDLE

from .test_graceful_stop_never_sent import _PROFILE, _claude_pane, _composed_terminal


@pytest.mark.parametrize(
    "screen",
    ["busy", "busy_tool", "busy_starting", "composed", "composed_shell_mode", "dialog_approval"],
)
def test_a_pane_that_is_not_idle_gets_no_key_at_all(screen: str) -> None:
    pane = _claude_pane(screen)

    observation = asyncio.run(
        _composed_terminal(pane).graceful_stop(pane.session_id, _PROFILE, only_if_idle=True)
    )

    assert pane.keys == [], "not even the Esc that interrupts a running turn"
    assert observation.detail == NOT_IDLE
    assert observation.live and not observation.preserved


@pytest.mark.parametrize("screen", ["idle", "idle_after_turn", "idle_narrow"])
def test_an_idle_pane_gets_the_exit_keys(screen: str) -> None:
    pane = _claude_pane(screen)

    asyncio.run(
        _composed_terminal(pane).graceful_stop(pane.session_id, _PROFILE, only_if_idle=True)
    )

    assert pane.keys == ["/exit", "Enter"]


def test_without_the_guard_a_busy_pane_is_still_interrupted_and_stopped() -> None:
    """The owner's stop is unchanged: it has to reach an agent mid-turn."""
    pane = _claude_pane("busy")

    asyncio.run(_composed_terminal(pane).graceful_stop(pane.session_id, _PROFILE))

    assert pane.keys, "the owner's stop sends its keys onto a running turn"


@pytest.mark.parametrize(
    ("screen", "idle"),
    [
        ("idle", True),
        ("idle_after_turn", True),
        ("busy", False),
        ("composed", False),
        ("dialog_approval", False),
    ],
)
def test_the_idle_look_reads_the_composer(screen: str, idle: bool) -> None:
    pane = _claude_pane(screen)

    assert asyncio.run(_composed_terminal(pane).pane_idle(pane.session_id)) is idle
    assert pane.keys == [], "a look types nothing"


def test_a_look_at_a_pane_that_went_away_reads_not_idle() -> None:
    from pathlib import Path

    from .test_send_prompt import PromptPane

    fixtures = Path(__file__).resolve().parents[3] / "fixtures/panes/claude"
    pane = PromptPane([(fixtures / "idle.txt").read_text()], fail_on="capture-pane")

    assert asyncio.run(_composed_terminal(pane).pane_idle(pane.session_id)) is False


def test_an_agent_that_declares_an_interrupt_is_never_interrupted_by_this_stop() -> None:
    """Codex declares `Escape` to end a running turn, and the owner's stop presses it first.
    The rollover's stop never does: a busy Codex pane gets no key at all."""
    from pathlib import Path

    from remote_agents.adapters.agents.registry import profile_composers
    from remote_agents.adapters.tmux.gateway import TmuxGateway
    from remote_agents.adapters.tmux.runtime import LaunchProfile, TmuxTerminal
    from remote_agents.domain.models import ProfileId

    from .test_send_prompt import PromptPane

    busy = Path(__file__).resolve().parents[3] / "fixtures/panes/codex/busy.txt"
    pane = PromptPane([busy.read_text(encoding="utf-8")], profile="codex", title="⠏ ⠏ | w")
    codex = ProfileId("codex")
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-graceful", pane),
        {},
        {
            codex: LaunchProfile(
                "/usr/bin/codex",
                ("/usr/bin/codex",),
                {},
                None,
                graceful_keys=("/exit", "Enter", "Enter"),
            )
        },
        startup_timeout=0.05,
        composers=profile_composers(),
    )

    asyncio.run(terminal.graceful_stop(pane.session_id, codex))
    assert "Escape" in pane.keys, "the owner's stop does interrupt: the test can see it"
    pane.calls.clear()

    observation = asyncio.run(terminal.graceful_stop(pane.session_id, codex, only_if_idle=True))

    assert pane.keys == []
    assert observation.detail == NOT_IDLE


def test_a_pane_that_goes_before_its_title_is_read_is_a_stop_never_sent() -> None:
    from pathlib import Path

    from remote_agents.ports.terminal import UNKNOWN_SESSION

    from .test_send_prompt import PromptPane

    fixtures = Path(__file__).resolve().parents[3] / "fixtures/panes/claude"
    pane = PromptPane([(fixtures / "idle.txt").read_text()], fail_on="#{pane_title}")

    observation = asyncio.run(
        _composed_terminal(pane).graceful_stop(pane.session_id, _PROFILE, only_if_idle=True)
    )

    assert observation.detail == UNKNOWN_SESSION and not observation.live
    assert pane.keys == []


@pytest.mark.parametrize(
    ("screen", "state"),
    [("idle", "idle"), ("busy", "busy"), ("composed", "composing"), ("dialog_approval", "dialog")],
)
def test_R12_the_look_names_what_the_idle_look_judged_and_keeps_the_screen_plain(
    screen: str, state: str
) -> None:
    from pathlib import Path

    from remote_agents.ports.terminal import PANE_EXCERPT_ROWS

    from .test_send_prompt import PromptPane

    fixtures = Path(__file__).resolve().parents[3] / "fixtures/panes/claude"
    plain = (fixtures / f"{screen}.txt").read_text(encoding="utf-8")
    # A styled capture, as `capture-pane -e` gives: a reset closing every row.
    pane = PromptPane(["\n".join(f"{row}\x1b[0m" for row in plain.splitlines())])
    terminal = _composed_terminal(pane)

    look = asyncio.run(terminal.pane_look(pane.session_id))

    assert look is not None and look.state == state
    assert (look.state == "idle") is asyncio.run(terminal.pane_idle(pane.session_id))
    assert "\x1b" not in look.screen and look.screen.strip()
    assert len(look.screen.splitlines()) <= PANE_EXCERPT_ROWS
    assert pane.keys == [], "a look types nothing"


def test_R12_a_look_at_a_pane_that_went_away_is_none() -> None:
    from pathlib import Path

    from .test_send_prompt import PromptPane

    fixtures = Path(__file__).resolve().parents[3] / "fixtures/panes/claude"
    pane = PromptPane([(fixtures / "idle.txt").read_text()], fail_on="capture-pane")

    assert asyncio.run(_composed_terminal(pane).pane_look(pane.session_id)) is None


# -- R8: the agent's own word that its turn ended, after `ready` ---------------------------------

_ENDED = datetime(2026, 12, 4, 12, 23, 35, tzinfo=UTC)


@pytest.mark.parametrize(
    "screen", ["busy", "busy_tool", "busy_plan_status", "busy_under_plan_panel"]
)
def test_R8_a_turn_the_agent_said_ended_gets_the_exit_keys_over_a_busy_screen(screen: str) -> None:
    """The screen reads busy, and has read an ended turn busy seven times; the Stop hook's end
    after `ready` decides, judged under the same key lock as before."""
    pane = _claude_pane(screen)
    terminal = _composed_terminal(pane)

    assert asyncio.run(terminal.pane_idle_after_turn(pane.session_id, _ENDED)) is True
    assert pane.keys == [], "a look types nothing"
    asyncio.run(
        terminal.graceful_stop(pane.session_id, _PROFILE, only_if_idle=True, turn_ended_at=_ENDED)
    )
    assert pane.keys == ["/exit", "Enter"]


@pytest.mark.parametrize("screen", ["composed", "composed_shell_mode", "dialog_approval"])
def test_R8_the_agent_s_word_never_types_into_a_draft_a_dialog_or_an_unread_screen(
    screen: str,
) -> None:
    pane = _claude_pane(screen)
    terminal = _composed_terminal(pane)

    assert asyncio.run(terminal.pane_idle_after_turn(pane.session_id, _ENDED)) is False
    observation = asyncio.run(
        terminal.graceful_stop(pane.session_id, _PROFILE, only_if_idle=True, turn_ended_at=_ENDED)
    )
    assert pane.keys == []
    assert observation.detail == NOT_IDLE


def test_R8_a_turn_marked_after_the_agent_s_end_is_a_newer_prompt_and_keeps_running(
    tmp_path: Path,
) -> None:
    from remote_agents.adapters.agents.turn_markers import FileTurnMarkers

    markers = FileTurnMarkers(tmp_path)
    pane = _claude_pane("busy")
    markers.start(str(pane.session_id))
    terminal = _composed_terminal(pane, turn_markers=markers)
    ended = datetime.now(UTC) - timedelta(minutes=1)

    assert asyncio.run(terminal.pane_idle_after_turn(pane.session_id, ended)) is False
    observation = asyncio.run(
        terminal.graceful_stop(pane.session_id, _PROFILE, only_if_idle=True, turn_ended_at=ended)
    )
    assert pane.keys == []
    assert observation.detail == NOT_IDLE


def _busy_with_draft(name: str) -> str:
    """A busy capture with a typed draft in its composer -- the last `❯` line; the first is the
    transcript's echo of the turn's prompt."""
    from pathlib import Path as _Path

    fixtures = _Path(__file__).resolve().parents[3] / "fixtures/panes/claude"
    lines = (fixtures / f"{name}.txt").read_text(encoding="utf-8").split("\n")
    last = max(i for i, line in enumerate(lines) if line.startswith("❯"))
    lines[last] = "❯\xa0a draft I typed myself"
    return "\n".join(lines)


@pytest.mark.parametrize("screen", ["busy", "busy_tool", "busy_plan_status"])
def test_R8_a_draft_under_a_busy_line_is_never_typed_into(screen: str) -> None:
    """`classify` reads BUSY before it looks at the draft, so a screen with both reads BUSY,
    the one state the agent's word overrides. The draft still keeps the keys back (DEC-099)."""
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.tmux.composer import PaneState, classify, composer_draft

    from .test_send_prompt import PromptPane

    capture = _busy_with_draft(screen)
    claude = next(
        d for d in provider_descriptors() if d.composer is not None and "❯" in d.composer.composer
    )
    assert classify(capture, claude) is PaneState.BUSY, "the draft hides under the busy reading"
    assert composer_draft(capture, claude) == "a draft I typed myself"
    pane = PromptPane([capture])
    terminal = _composed_terminal(pane)

    assert asyncio.run(terminal.pane_idle_after_turn(pane.session_id, _ENDED)) is False
    observation = asyncio.run(
        terminal.graceful_stop(pane.session_id, _PROFILE, only_if_idle=True, turn_ended_at=_ENDED)
    )
    assert pane.keys == []
    assert observation.detail == NOT_IDLE
