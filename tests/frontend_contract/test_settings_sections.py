"""Each Settings row is under one section, the same one on both surfaces (ARCH-07)."""

from __future__ import annotations

import re
from collections import Counter
from html import unescape

import settings_page
from fake_telegram import FakeChat
from settings_backend import whole_backend

from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.settings import settings_rows
from remote_agents.application.rollover_setting import ROLLOVER_ROW, ROLLOVER_TITLE
from remote_agents.application.settings_sections import settings_sections

OWNER, CHAT = 7, 11


async def _on_the_console(backend) -> tuple[list[str], dict[str, list[str]]]:  # noqa: ANN001
    """The headings, and the full title of each row under the section it is drawn in."""
    app = RemoteAgentsTui(TuiContext(backend=backend, profiles=(), attach_argv=lambda _: ()))
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.show_settings()
        await pilot.pause()
        drawn = settings_page.sections(app)
        assert [row.id for _, rows in drawn for row in rows] == list(settings_rows(backend))
        return [heading for heading, _ in drawn], {
            heading: [settings_page.full_title(app, row.id) for row in rows]
            for heading, rows in drawn
        }


async def _in_the_bot(backend, titles: list[str]) -> dict[str, list[str]]:  # noqa: ANN001
    """Which of `titles` each page behind a root button draws, by the button."""
    bot, chat = build_private_bot(OWNER, CHAT, backend=backend), FakeChat()
    await bot.settings_command(chat.message_update("/settings"), None)
    (page,) = chat.content_messages
    buttons = [
        unmarked(unpadded(button.text))
        for row in page.reply_markup.inline_keyboard
        for button in row
        if unpadded(button.text)
    ]
    found = {}
    for name in buttons:
        await bot.settings_command(chat.message_update("/settings"), None)
        (page,) = chat.content_messages
        token = next(
            button.callback_data
            for row in page.reply_markup.inline_keyboard
            for button in row
            if unmarked(unpadded(button.text)) == name
        )
        await bot.callback(chat.press(token), None)
        labels = [unmarked(unpadded(b.text)) for r in page.reply_markup.inline_keyboard for b in r]
        text = "\n".join([unescape(re.sub(r"<[^>]+>", "", page.text)), *labels])
        found[name] = [title for title in titles if title in text]
    return found


async def test_both_surfaces_put_every_row_under_the_same_one_section() -> None:
    backend = whole_backend()
    headings, console = await _on_the_console(backend)
    shared = [section for section in settings_sections(backend) if not section.console_only]
    terminal = headings[-1]

    assert headings == [section.title.upper() for section in settings_sections(backend)]
    titles = [title for rows in console.values() for title in rows]
    assert max(Counter(titles).values()) == 1, "a row is under two headings"

    # An agent that takes no preset has no button in the bot, which says so in the page's text.
    named = {title: title for title in titles} | {
        "Pi launch permissions": "Pi has no permissions to choose here.",
        ROLLOVER_TITLE: ROLLOVER_ROW,  # the bot's button reads the one-line title
    }
    bot = await _in_the_bot(backend, list(named.values()))
    assert list(bot) == [section.title for section in shared], "the bot has no This terminal"
    assert {name.upper(): set(rows) for name, rows in bot.items()} == {
        heading: {named[title] for title in rows}
        for heading, rows in console.items()
        if heading != terminal
    }
    assert console[terminal] == ["Theme", "Project order"]
