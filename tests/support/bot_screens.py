"""What a test reads off a drawn bot screen: buttons by their words, and wrapped facts whole."""

from __future__ import annotations

import re

from remote_agents.adapters.telegram.labels import unmarked
from remote_agents.adapters.telegram.presenters import unpadded

MORE = "More"


def named(message) -> dict[str, str]:  # noqa: ANN001
    """The buttons of a message, each under the words it says without its mark."""
    rows = getattr(getattr(message, "reply_markup", None), "inline_keyboard", ())
    return {unmarked(unpadded(button.text)): button.callback_data for row in rows for button in row}


async def card_buttons(chat, boundary, anchor: int, label: str = "") -> dict[str, str]:  # noqa: ANN001
    """Everything a session's card offers, behind `More` too, leaving the screen `label` is on.

    With no label, or one the card itself shows, the card stays on the screen when it has no More.
    """
    first = named(chat.messages[anchor])
    if label in first or MORE not in first:
        return first
    await boundary.callback(chat.press(first[MORE], on=anchor), None)
    return first | named(chat.messages[anchor])


def joined(text: str) -> str:
    """A fact the card wrapped to a phone's width, as the one line it is."""
    return re.sub(r"\n {9}", " · ", text)


async def card_rows(boundary, session_id) -> list[list]:  # noqa: ANN001
    """The rows a session's card offers, then the rows behind its `More`, drawn without a chat."""
    card = await boundary.sessions._detail_reply(str(session_id))
    rows = [list(row) for row in card.keyboard]
    if not any(unmarked(unpadded(button.text)) == MORE for row in rows for button in row):
        return rows
    behind = await boundary.sessions._detail_reply(str(session_id), more=True)
    return [*rows, *(list(row) for row in behind.keyboard)]
