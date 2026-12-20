"""The screen-check journey: the real pass, the real checker on a real tmux, the real bot boundary
whose sends land in a fake chat.

Installed agents read quietly: a check each, no message. An agent whose screen no pattern reads
gets one alert naming it and its version, kept through further passes, and deleted when a later
check of it reads -- here after a remote-agents update, which is what re-checks a version.
"""

from __future__ import annotations

import shutil
import sys
from html import unescape
from pathlib import Path

import pytest
from backends import backend_for
from fake_telegram import OWNER_CHAT_ID, OWNER_USER_ID, FakeChat

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.screen_check import (
    JsonScreenCheckLedger,
    TmuxScreenChecker,
    installed_agents,
)
from remote_agents.application.screen_checks import InstalledAgent, ScreenCheckPass
from remote_agents.composition.tui import _resolve_profile_executable
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import ComposerScreen, ProviderDescriptor
from remote_agents.ports.screen_check import ScreenCheck, ScreenCheckOutcome

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")

_FAKE = Path(__file__).resolve().parent / "fake_agents" / "screen_check_agent.py"
_CHECKED = ("codex", "claude", "opencode")


def _fake(mode: str) -> ProviderDescriptor:
    return ProviderDescriptor(
        ProfileId("fake"),
        glyph="F",
        name="Fake Agent",
        composer=ComposerScreen(
            composer=r"^> (?P<draft>[^\n]*)\n-- fake agent --\Z",
            placeholders=(r"Type here",),
            shell=r"^! [^\n]*\n-- shell --\Z",
        ),
        screen_check=ScreenCheck(arguments=(str(_FAKE), mode), shell_mode=True),
    )


def _chat():
    chat = FakeChat()
    boundary = build_private_bot(OWNER_USER_ID, OWNER_CHAT_ID, backend=backend_for())
    notifier = boundary.screen_check_notifier
    notifier.attach(chat.bot)
    return chat, notifier


def _pass(
    tmp_path, notifier, descriptors, installed, own_version="0.77.0", idle_seconds=60.0
) -> ScreenCheckPass:
    # `platform="linux"` on every host: the guard is for the real agents' logins (BL-150); the
    # real-agent test below skips off Linux instead.
    checker = TmuxScreenChecker(
        tmp_path / "screen-checks", idle_seconds=idle_seconds, platform="linux"
    )
    return ScreenCheckPass(
        descriptors=descriptors,
        installed=installed,
        checker=checker,
        ledger=JsonScreenCheckLedger(tmp_path / "screen-checks.json"),
        own_version=own_version,
        notify=notifier.notify,
        resolve=notifier.resolve,
    )


async def test_installed_agents_pass_quietly(tmp_path) -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("BLOCKED: the check is measured on Linux only (BL-150)")
    installed = installed_agents(lambda name: _resolve_profile_executable(name, Path.home()))
    missing = [profile for profile in _CHECKED if profile not in installed]
    if missing:
        pytest.skip(f"BLOCKED: not installed on this host: {', '.join(missing)}")
    chat, notifier = _chat()
    await _pass(tmp_path, notifier, provider_descriptors(), lambda: installed).run_once()
    records = JsonScreenCheckLedger(tmp_path / "screen-checks.json").read()
    assert {profile: records[profile].outcome for profile in _CHECKED} == dict.fromkeys(
        _CHECKED, ScreenCheckOutcome.PASS
    ), {profile: (r.step, r.reason, r.captures) for profile, r in records.items()}
    # The `cursor-agent` alias is checked as the program it runs (BL-155): Grok Build passes
    # over its signed-out screens; legacy Cursor is recorded `needs a login`, never a failure.
    alias = installed.get("cursor-agent")
    if alias is not None:
        record = records["cursor-agent"]
        if alias.version_line.startswith("grok "):
            assert (record.outcome, record.agent_name) == (ScreenCheckOutcome.PASS, "Grok Build")
        else:
            assert record.outcome is ScreenCheckOutcome.NOT_CHECKED, record
    assert chat.content_messages == []


async def test_an_unreadable_agent_alert_is_sent_once_and_removed(tmp_path) -> None:
    chat, notifier = _chat()
    agent = {"fake": InstalledAgent(Path(sys.executable), "9.9")}

    unreadable = (_fake("unknown"),)
    await _pass(tmp_path, notifier, unreadable, lambda: agent, idle_seconds=5).run_once()
    (alert,) = chat.content_messages
    # As Telegram shows it: the message is HTML, escaped once (DEC-014).
    text = unescape(alert.text)
    assert text.startswith("⚠ Fake Agent 9.9 changed its screen.")
    assert "remote-agents 0.77.0 can't read it" in text
    assert "messages to Fake Agent sessions will be refused" in text
    assert f"Screens saved in {tmp_path / 'screen-checks' / 'fake-9.9'}." in text
    assert (tmp_path / "screen-checks" / "fake-9.9" / "idle.txt").exists()

    await _pass(tmp_path, notifier, unreadable, lambda: agent, idle_seconds=5).run_once()
    assert [m.message_id for m in chat.content_messages] == [alert.message_id]

    # remote-agents is updated and now reads the agent's screen.
    fixed = _pass(tmp_path, notifier, (_fake("readable"),), lambda: agent, own_version="0.77.1")
    await fixed.run_once()
    assert chat.content_messages == []
    record = JsonScreenCheckLedger(tmp_path / "screen-checks.json").read()["fake"]
    assert (record.outcome, record.remote_agents_version) == (ScreenCheckOutcome.PASS, "0.77.1")
