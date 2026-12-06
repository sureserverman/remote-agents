"""The screen-check alert on the bot: sent once, escaped once, and deleted when resolved."""

from __future__ import annotations

from pathlib import Path

from backends import backend_for
from fake_telegram import OWNER_CHAT_ID, OWNER_USER_ID, FakeChat

from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.screen_checks import ScreenCheckAlert


def _rig():
    chat = FakeChat()
    boundary = build_private_bot(OWNER_USER_ID, OWNER_CHAT_ID, backend=backend_for())
    notifier = boundary.screen_check_notifier
    assert notifier is not None
    return chat, notifier


def _alert(version: str = "0.175.0", profile: str = "codex", name: str = "Codex"):
    return ScreenCheckAlert(profile, name, version, "0.77.0", Path("/s/codex-0.175.0"))


async def test_a_failure_sends_one_message_with_the_version_escaped() -> None:
    chat, notifier = _rig()
    notifier.attach(chat.bot)
    await notifier.notify(_alert("0.175.0<b>"))
    (message,) = chat.content_messages
    assert "⚠ Codex 0.175.0&lt;b&gt; changed its screen." in message.text
    assert "Screens saved in /s/codex-0.175.0." in message.text
    await notifier.pass_once()
    assert len(chat.content_messages) == 1


async def test_a_notice_is_held_until_the_bot_attaches() -> None:
    chat, notifier = _rig()
    await notifier.notify(_alert())
    assert chat.content_messages == []
    notifier.attach(chat.bot)
    await notifier.pass_once()
    assert len(chat.content_messages) == 1


async def test_a_resolved_agent_has_its_message_deleted() -> None:
    chat, notifier = _rig()
    notifier.attach(chat.bot)
    await notifier.notify(_alert())
    await notifier.notify(_alert("2.1.400", profile="claude", name="Claude"))
    await notifier.resolve("codex")
    (left,) = chat.content_messages
    assert left.text.startswith("⚠ Claude 2.1.400")
    await notifier.resolve("claude")
    assert chat.content_messages == []


async def test_a_resolution_before_the_send_drops_the_held_notice() -> None:
    chat, notifier = _rig()
    await notifier.notify(_alert())
    await notifier.resolve("codex")
    notifier.attach(chat.bot)
    await notifier.pass_once()
    assert chat.content_messages == []


async def test_a_newer_failure_replaces_the_older_message() -> None:
    chat, notifier = _rig()
    notifier.attach(chat.bot)
    await notifier.notify(_alert("0.175.0"))
    await notifier.resolve("codex")
    await notifier.notify(_alert("0.176.0"))
    (message,) = chat.content_messages
    assert "0.176.0" in message.text
    await notifier.notify(_alert("0.177.0"))
    (message,) = chat.content_messages
    assert "0.177.0" in message.text


async def test_a_refused_send_is_retried_on_the_next_pass() -> None:
    chat, notifier = _rig()
    notifier.attach(chat.bot)
    chat.bot.send_error = RuntimeError("network down")
    await notifier.notify(_alert())
    assert chat.content_messages == []
    chat.bot.send_error = None
    await notifier.pass_once()
    assert len(chat.content_messages) == 1
