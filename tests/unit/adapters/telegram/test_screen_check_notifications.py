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
    await notifier.pass_once()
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


async def test_an_alert_offered_every_pass_is_sent_once() -> None:
    chat, notifier = _rig()
    notifier.attach(chat.bot)
    for _ in range(3):
        await notifier.notify(_alert())
        await notifier.pass_once()
    assert len(chat.content_messages) == 1


async def test_after_a_restart_a_sent_alert_is_not_repeated_and_a_lost_one_is_sent() -> None:
    """The service restarts several times a day. The store outlives it; the held queue does not."""
    from remote_agents.adapters.telegram.expiring_notices import InMemoryExpiringNoticeStore
    from remote_agents.adapters.telegram.screen_check_notifications import ScreenCheckNotifier

    chat, first = _rig()
    store = InMemoryExpiringNoticeStore()
    first = ScreenCheckNotifier(view=first._view, notices=store)
    first.attach(chat.bot)
    await first.notify(_alert())
    await first.notify(_alert("2.1.400", profile="claude", name="Claude"))
    (sent_codex, _) = chat.content_messages

    unsent = ScreenCheckNotifier(view=first._view, notices=store)
    await unsent.notify(_alert("1.20.0", profile="opencode", name="OpenCode"))  # never attached

    restarted = ScreenCheckNotifier(view=first._view, notices=store)
    restarted.attach(chat.bot)
    await restarted.notify(_alert())
    await restarted.notify(_alert("1.20.0", profile="opencode", name="OpenCode"))
    texts = [message.text for message in chat.content_messages]
    assert len(texts) == 3, texts
    assert chat.content_messages[0].message_id == sent_codex.message_id
    assert texts[2].startswith("⚠ OpenCode 1.20.0")

    await restarted.resolve("codex")
    assert all(not text.startswith("⚠ Codex") for text in (m.text for m in chat.content_messages))


# -- an unreadable notice store sends nothing; a resolve is idempotent (Task 4.2) ----------


def _store_that_can_fail():
    from remote_agents.adapters.telegram.expiring_notices import InMemoryExpiringNoticeStore

    class Store(InMemoryExpiringNoticeStore):
        failing = True

        async def standing(self, kind):
            if self.failing:
                raise OSError("the notice store could not be read")
            return await super().standing(kind)

    return Store()


async def test_an_unreadable_notice_store_sends_nothing_that_pass_and_once_after() -> None:
    from remote_agents.adapters.telegram.screen_check_notifications import ScreenCheckNotifier

    chat, built = _rig()
    store = _store_that_can_fail()
    notifier = ScreenCheckNotifier(view=built._view, notices=store)
    notifier.attach(chat.bot)

    await notifier.notify(_alert())
    assert chat.content_messages == [], "sent with nothing known about what was already sent"

    store.failing = False
    await notifier.notify(_alert())
    await notifier.notify(_alert())
    assert len(chat.content_messages) == 1


async def test_resolving_twice_removes_the_notice_once_and_sends_nothing() -> None:
    from remote_agents.adapters.telegram.expiring_notices import InMemoryExpiringNoticeStore
    from remote_agents.adapters.telegram.screen_check_notifications import ScreenCheckNotifier

    chat, built = _rig()
    store = InMemoryExpiringNoticeStore()
    first = ScreenCheckNotifier(view=built._view, notices=store)
    first.attach(chat.bot)
    await first.notify(_alert())
    assert len(chat.content_messages) == 1

    restarted = ScreenCheckNotifier(view=built._view, notices=store)
    restarted.attach(chat.bot)
    await restarted.resolve("codex")
    await restarted.resolve("codex")

    assert chat.content_messages == []
    assert await store.standing("screen-check") == ()
