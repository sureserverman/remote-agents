"""A message sent to a working agent: what the owner is told, and what both pages then show.

The bot sends it, through the real relay and the real chooser; the console types into the agent's
own pane and sends none. Both pages say whether a message goes into a running turn, and neither
may show one that went as if it still waited.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.application.session_views import steered_sentence
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.message_route import RouteState
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

OWNER, CHAT = 7, 11
AGENT = ProfileId("claude")
"""An agent that declares no route: a surface that asked the profile would say so here."""
TEXT = "look at the parser too"

_SENT = PromptDelivery(PromptOutcome.SENT)
_LOST = PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


def _refused(reason: PromptReason) -> PromptDelivery:
    return PromptDelivery(PromptOutcome.REFUSED, reason)


class _Sessions(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("opaque-editor"),
            AGENT,
            SessionDisplayIdentity("Demo", "Claude", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

    async def list_sessions(self):
        return (self.record,)

    async def get(self, _session_id):
        return self.record

    async def inspect(self, _query):
        return None

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None


class _Terminal:
    async def inspect(self, _session_id):
        return SimpleNamespace(live=True, profile_id=AGENT)

    async def send_prompt(self, _session_id, _text):
        return _refused(PromptReason.BUSY)


class _Route:
    """A working agent's way in: `send` answers `refusal`, `steer` answers `steered`."""

    words = "over its opaque wire"

    def __init__(self, refusal: PromptReason, steered: PromptDelivery | None) -> None:
        self.refusal, self.answer = refusal, steered
        self.steers = steered is not None
        self.steered: list[str] = []

    async def ready(self, _session_id):
        return RouteState.ready()

    async def send(self, _session_id, _text, *, token):
        return _refused(self.refusal)

    async def steer(self, _session_id, text, *, token):
        self.steered.append(text)
        return self.answer


class _Host:
    """One running session, its relay and its chooser, under both surfaces."""

    def __init__(self, tmp_path: Path, route: _Route) -> None:
        self.sessions, self.route = _Sessions(), route
        self.session_id = self.sessions.record.session_id
        self.delivery = MessageDelivery(_Terminal(), {AGENT: route})
        self.relay = PromptRelay(
            _Terminal(),
            SQLiteQueuedPromptStore(open_ui_database(tmp_path / "ui.sqlite3")),
            self.sessions,
            queues_for=lambda _profile: True,
            delivery=self.delivery,
        )
        self.chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
        self.bot = build_private_bot(
            OWNER,
            CHAT,
            backend=self.backend(),
            profiles=(ProfileAvailability(str(AGENT), True, None),),
            message_relay=self.relay,
            relayable=frozenset({str(AGENT)}),
        )

    def backend(self):
        return backend_for(
            sessions=self.sessions,
            projects=object(),
            refresh_catalogue=tuple,
            message_delivery=self.delivery,
        )

    async def says(self, text: str) -> tuple[str, list[str]]:
        """The owner sends `text` from the bot: the reply, and the buttons under it."""
        await self.bot.sessions_command(self.chat.message_update("/sessions"), None)
        anchor = self.bot.view.anchor()
        for label in ("Demo", "Send message"):
            await self.bot.callback(self.chat.press(self._token(anchor, label)), None)
        await self.bot.text(self.chat.message_update(text), None)
        return _plain(self.chat.messages[anchor].text), self._labels(anchor)

    def _buttons(self, anchor: int):
        rows = self.chat.messages[anchor].reply_markup.inline_keyboard
        return [button for row in rows for button in row]

    def _labels(self, anchor: int) -> list[str]:
        return [unpadded(button.text) for button in self._buttons(anchor)]

    def _token(self, anchor: int, label: str) -> str:
        for button in self._buttons(anchor):
            if unpadded(button.text).endswith(label):
                return button.callback_data
        raise AssertionError(f"no {label!r} button in {self._labels(anchor)}")


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


async def _telegram(host: _Host) -> str:
    detail = await host.bot.sessions._detail_reply(str(host.session_id))
    rows = detail.keyboard.inline_keyboard if hasattr(detail.keyboard, "inline_keyboard") else ()
    labels = [unpadded(button.text) for row in rows for button in row]
    return "\n".join((_plain(detail.text), *labels))


async def _tui(host: _Host) -> str:
    app = RemoteAgentsTui(
        TuiContext(
            backend=host.backend(),
            profiles=(ProfileAvailability(str(AGENT), True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(host.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        return "\n".join(str(option.prompt) for option in choices.options)


_PAGES = pytest.mark.parametrize("surface,page", surface_pairs(telegram=_telegram, tui=_tui))


@_PAGES
@pytest.mark.parametrize("steers", [True, False])
async def test_both_pages_say_whether_a_message_goes_into_a_running_turn(
    tmp_path, surface, page, steers
) -> None:
    route = _Route(PromptReason.BUSY, _SENT if steers else None)
    (line,) = [
        " ".join(line.split())
        for line in (await page(_Host(tmp_path, route))).splitlines()
        if line.startswith("messages ")
    ]
    also = ", also while it works" if steers else ""
    assert line == f"messages over its opaque wire{also}", surface


@_PAGES
async def test_a_steered_message_is_said_once_and_waits_nowhere(tmp_path, surface, page) -> None:
    host = _Host(tmp_path, _Route(PromptReason.BUSY, _SENT))

    reply, buttons = await host.says(TEXT)

    assert host.route.steered == [TEXT]
    assert reply.startswith("✅ Sent · #1 Demo\nSent into the running turn")
    # An agent may drop it without a word (docs/acceptance-steer.md), so the owner is told now.
    assert "interrupted before" in reply and "lost" in reply
    assert not any("queued" in label for label in buttons)
    shown = await page(host)
    assert TEXT not in shown and "queued" not in shown, surface


@_PAGES
async def test_an_unconfirmed_one_may_have_arrived_and_is_not_offered_again(
    tmp_path, surface, page
) -> None:
    host = _Host(tmp_path, _Route(PromptReason.BUSY, _LOST))

    reply, buttons = await host.says(TEXT)

    assert "Not confirmed" in reply and "may have arrived" in reply
    assert not any("queued" in label or "again" in label.lower() for label in buttons)
    assert host.route.steered == [TEXT]
    shown = await page(host)
    assert TEXT not in shown and "queued" not in shown, surface


@pytest.mark.parametrize("steered", [_SENT, _LOST], ids=["steered", "unconfirmed"])
async def test_the_owner_is_told_that_the_message_that_waited_is_gone(tmp_path, steered) -> None:
    host = _Host(tmp_path, _Route(PromptReason.BUSY, steered))
    held, _buttons = await host.says("/compact")
    assert held.startswith("⏳ Queued · #1 Demo\n")

    reply, _buttons = await host.says(TEXT)

    assert reply.count("It replaced the message that was waiting.") == 1
    assert "/compact" not in await _telegram(host)


@pytest.mark.parametrize(
    ("refusal", "steered", "text", "why"),
    [
        (PromptReason.BUSY, None, TEXT, "The agent is working"),
        (PromptReason.DIALOG, _SENT, TEXT, "The agent is asking a question"),
        (PromptReason.BUSY, _refused(PromptReason.DIALOG), TEXT, "The agent is asking a question"),
        (PromptReason.BUSY, _SENT, "/compact", "The agent is working"),
    ],
    ids=["no way in", "a question", "a question that just opened", "a command"],
)
async def test_what_cannot_go_into_the_turn_is_held_and_says_why(
    tmp_path, refusal, steered, text, why
) -> None:
    host = _Host(tmp_path, _Route(refusal, steered))

    reply, buttons = await host.says(text)

    assert reply.startswith(f"⏳ Queued · #1 Demo\n{why}. It will be sent")
    assert any(label.endswith("Cancel queued message") for label in buttons)
    assert text in await _telegram(host)


def test_the_sentence_names_the_session_and_no_agent() -> None:
    said = steered_sentence("<b>Demo</b>")
    assert "<b>Demo</b>" in said
    agents = [str(agent.profile_id) for agent in provider_descriptors()]
    assert [name for name in agents if name in said.lower()] == []
