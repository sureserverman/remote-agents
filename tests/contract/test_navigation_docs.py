"""The README and the runbook name the bot's destinations and commands the bot really has.

Both kept telling the owner to press buttons and send commands a release had replaced: prose is
the one place no compiler and no other test reads.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from remote_agents.adapters.telegram.navigation import (
    DESTINATIONS,
    destination_of,
    navigation_keyboard,
)
from remote_agents.adapters.telegram.service import _OWNER_COMMANDS

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
RUNBOOK = (ROOT / "docs" / "operator-runbook.md").read_text(encoding="utf-8")


def _sentence(text: str, start: str) -> str:
    """From `start` to the end of its sentence, on one line. The start must be there once."""
    flat = " ".join(text.split())
    assert flat.count(start) == 1, f"{start!r} is there {flat.count(start)} times"
    return re.split(r"\.(?: |$)", flat[flat.index(start) :], maxsplit=1)[0]


@pytest.mark.parametrize(
    ("document", "start"),
    [
        (README, "The owner’s Telegram menu includes"),
        (RUNBOOK, "The report must be healthy, with no default/global commands and"),
    ],
    ids=["readme", "runbook"],
)
def test_the_command_menu_is_listed_as_the_bot_publishes_it(document: str, start: str) -> None:
    named = re.findall(r"`/([a-z]+)`", _sentence(document, start))

    assert sorted(named) == sorted(command.command for command in _OWNER_COMMANDS)


def test_the_readme_draws_the_keyboard_the_bot_sends() -> None:
    rows = [[key.text for key in row] for row in navigation_keyboard().keyboard]
    drawn = " / ".join(" · ".join(row) for row in rows)

    assert f"**{drawn}**" in README
    assert [destination_of(label) for row in rows for label in row] == list(DESTINATIONS)


@pytest.mark.parametrize("document", [README, RUNBOOK], ids=["readme", "runbook"])
def test_no_document_sends_the_owner_to_the_buttons_projects_replaced(document: str) -> None:
    flat = " ".join(document.split())
    sent = re.findall(
        r"(?:[Oo]pen|[Pp]ress|[Ff]rom|[Tt]ap|[Cc]hoose) \**(?:Launch|Resume)\b(?! from the palette)"
        r".{0,40}|Launch/Resume|Launch's agent|Resume's conversation|project's chooser",
        flat,
    )

    assert not sent
