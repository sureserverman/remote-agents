"""The Settings screens against the redesign's golden files, and the root's summary lines when a
reading fails, hangs or has nowhere to come from."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from backends import (
    FakeHostRemoteControl,
    backend_for,
    codex_host,
    declared_limits,
    declared_remote_defaults,
)
from bot_goldens import golden_keys, golden_text, keys
from fake_telegram import FakeChat
from settings_backend import Stored, whole_backend

from remote_agents.adapters.telegram import settings as settings_module
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.model_defaults import ModelDefaultSettings
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import HostConnection, RemoteControlDefault

_AGENTS = ("claude", "codex", "opencode", "cursor-agent", "agy")


class _Unreadable:
    async def read(self, *_of: object) -> object:
        raise OSError("unreadable")


class _Hanging:
    async def read(self, *_of: object) -> object:
        await asyncio.Event().wait()


class _Models:
    async def read(self, profile_id: ProfileId) -> tuple[str | None, str | None]:
        return ("opus", "high") if str(profile_id) == "claude" else (None, None)


def _bot(**fields: object) -> PrivateBotBoundary:
    """The goldens' machine: a Codex switch that is on, a Claude default that is off, five agents
    of which four start on Ask me, and five accounts that are all read."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    descriptors = provider_descriptors()
    whole = whole_backend()

    class _Presets:
        async def read(self, profile_id: ProfileId) -> PermissionPreset:
            if str(profile_id) == "agy":
                return PermissionPreset.FULL_ACCESS
            return PermissionPreset.ASK

    wired = {
        "host_pairing": None,
        "limit_accounts": declared_limits(
            claude=Stored("status-line"),
            cursor_agent=Stored("usage-api"),
            opencode=Stored("usage-api"),
            agy=Stored("usage-command"),
        ),
        "host_remote_controls": codex_host(FakeHostRemoteControl(HostConnection.CONNECTED)),
        "remote_control_defaults": declared_remote_defaults(
            claude=Stored(RemoteControlDefault.OFF)
        ),
        "permission_presets": PermissionSettings(
            _Presets(),
            profiles={ProfileId(name): tuple(PermissionPreset) for name in _AGENTS},
            names={ProfileId(name): name.title() for name in _AGENTS},
        ),
        "model_defaults": ModelDefaultSettings(
            _Models(),
            declarations={
                d.profile_id: d.model_defaults for d in descriptors if d.model_defaults is not None
            },
            names={d.profile_id: d.name for d in descriptors},
        ),
        **fields,
    }
    return build_private_bot(7, 11, backend=replace(whole, **wired))


def _summaries(text: str) -> list[str]:
    return [block.split("\n", 1)[1] for block in text.split("\n\n")[1:]]


async def test_the_root_is_the_golden() -> None:
    screen = await _bot().settings.root()
    assert screen.text == golden_text("settings")
    assert keys(screen.keyboard) == golden_keys("settings")


async def test_settings_typed_in_the_chat_draws_the_golden() -> None:
    bot, chat = _bot(), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    (message,) = chat.content_messages
    assert message.text == golden_text("settings")
    drawn = [
        " | ".join(unpadded(button.text) for button in row)
        for row in message.reply_markup.inline_keyboard
    ]
    assert drawn == golden_keys("settings")


async def test_the_recovery_page_is_the_golden() -> None:
    bot = _bot(auto_rollover=Stored(False))
    screen = await bot.settings.recovery()
    assert screen.text == golden_text("settings-recovery")
    assert keys(screen.keyboard) == golden_keys("settings-recovery")


async def test_a_reading_that_fails_costs_only_its_own_words() -> None:
    whole = await _bot().settings.root()
    screen = await _bot(resume_interrupted=_Unreadable()).settings.root()

    assert _summaries(screen.text)[:-1] == _summaries(whole.text)[:-1]
    assert _summaries(screen.text)[-1] == "resume after restart could not be read · roll over off"
    assert keys(screen.keyboard) == golden_keys("settings")


async def test_a_reading_that_hangs_is_given_up_on(monkeypatch) -> None:
    monkeypatch.setattr(settings_module, "_SUMMARY_SECONDS", 0.05)
    screen = await asyncio.wait_for(_bot(early_reset_notice=_Hanging()).settings.root(), 5)

    assert _summaries(screen.text)[3] == "5 accounts read · early reset notice could not be read"
    assert _summaries(screen.text)[0] == "Codex on · Claude starts off"
    assert keys(screen.keyboard) == golden_keys("settings")


async def test_a_section_this_host_lacks_says_so_and_has_no_button() -> None:
    screen = await _bot(permission_presets=None).settings.root()

    assert "🛡️ <b>Launch permissions</b>\nunavailable on this machine" in screen.text
    assert keys(screen.keyboard) == [
        "📡 Remote Control | 🧠 Model and effort",
        "📊 Usage limits | ♻️ Recovery",
    ]


async def test_a_host_with_nothing_wired_draws_every_title_and_no_button() -> None:
    bot = build_private_bot(7, 11, backend=backend_for())
    screen = await bot.settings.root()

    assert _summaries(screen.text) == ["unavailable on this machine"] * 5
    assert screen.keyboard == ()


async def test_an_account_that_is_switched_off_is_not_counted_as_read() -> None:
    accounts = declared_limits(cursor_agent=Stored("off"), agy=Stored("off"))
    screen = await _bot(limit_accounts=accounts).settings.root()

    assert _summaries(screen.text)[3] == "3 accounts read · early reset notice 1h"
