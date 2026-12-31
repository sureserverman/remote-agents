"""Global destinations on the private bot's interactive screens."""

from collections.abc import Iterable
from html import escape

from telegram import KeyboardButton, ReplyKeyboardMarkup

from remote_agents.adapters.telegram.grammar import Html
from remote_agents.adapters.telegram.labels import button, marked
from remote_agents.adapters.telegram.presenters import Button
from remote_agents.adapters.telegram.stops import CONFIRMED_FORCE
from remote_agents.application.session_actions import CLEANUP, FORCE, GRACEFUL

DESTINATIONS = {
    "Sessions": ("sessions.open", "sessions"),
    "Limits": ("limits.page", "1"),
    "Projects": ("projects.open", "projects"),
    "Settings": ("settings.open", "default"),
}

_FLOW = {
    "sessions": "sessions",
    "session": "sessions",
    "remote": "sessions",
    "projects": "projects",
    "launch": "projects",
    "project": "projects",
    "resume": "projects",
    "sched": "projects",
    "schedule": "projects",
    "schedules": "sessions",
    "settings": "settings",
    "host": "settings",
}


def flow_of(action: str) -> str | None:
    if action in {GRACEFUL, CLEANUP, FORCE, CONFIRMED_FORCE}:
        return "sessions"
    return _FLOW.get(action.partition(".")[0])


#: Each label of the navigation keyboard, and the destination it opens.
_KEYBOARD = {marked(name.casefold(), name): name for name in DESTINATIONS}


def destination_of(text: str) -> str | None:
    """The destination a message names: a keyboard label, or its bare word, typed or sent by a
    keyboard an older version drew. Only a label's own mark counts, so `📄 Sessions` names none."""
    return text if text in DESTINATIONS else _KEYBOARD.get(text)


def back_label(destination: str) -> str:
    """`‹ Sessions`: a Back button says where it goes."""
    return marked("back", destination)


def paging_row(
    previous: str | None, following: str | None, *, words: tuple[str, str] = ("Prev", "Next")
) -> tuple[tuple[Button, ...], ...]:
    """`‹ Prev` and `Next ›` on one row, each where there is a page to turn to; else no row."""
    row = []
    if previous is not None:
        row.append(button("prev", words[0], previous))
    if following is not None:
        row.append(button("next", words[1], following))
    return (tuple(row),) if row else ()


PAIR_LABEL_LIMIT = 22
"""The longest label, mark and all, that a phone shows whole when two share a row."""


def paired_rows(buttons: Iterable[Button]) -> tuple[tuple[Button, ...], ...]:
    """Buttons in their order, two to a row; one with a longer label takes a row of its own."""
    rows: list[tuple[Button, ...]] = []
    half: Button | None = None
    for item in buttons:
        if len(item.text) > PAIR_LABEL_LIMIT:
            if half is not None:
                rows.append((half,))
                half = None
            rows.append((item,))
        elif half is None:
            half = item
        else:
            rows.append((half, item))
            half = None
    if half is not None:
        rows.append((half,))
    return tuple(rows)


def navigation_keyboard() -> ReplyKeyboardMarkup:
    labels = [KeyboardButton(label) for label in _KEYBOARD]
    return ReplyKeyboardMarkup(
        [labels[:2], labels[2:]],
        resize_keyboard=True,
        is_persistent=True,
    )


def notice_line(notice: str | None) -> str:
    """The lead line and a blank one, or nothing at all — never an empty line for no notice.

    A result of `grammar` is markup already; any other string is plain words and is escaped.

    `None` has to render byte-identically to the screen before this parameter existed,
    or every test pinning the sessions list becomes a test of this function instead.
    """
    if notice is None:
        return ""
    return f"{notice if isinstance(notice, Html) else escape(notice)}\n\n"


def _button_rows(buttons: tuple[Button, ...], width: int = 2) -> tuple[tuple[Button, ...], ...]:
    return tuple(tuple(buttons[index : index + width]) for index in range(0, len(buttons), width))


def _page_number(value: str) -> int:
    """Read a page from a token this bot minted, falling back to the first page."""
    try:
        return int(value)
    except ValueError:
        return 1
