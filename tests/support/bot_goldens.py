"""The bot's screens and notifications, held to the redesign's golden files byte for byte.

`<id>.html` is the text as sent with `parse_mode=HTML`; `<id>.keys.txt` is the keyboard: a row a
line, buttons split by ` | `, a colour in braces.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from remote_agents.adapters.telegram.presenters import unpadded

GOLDEN = Path(__file__).parents[1] / "unit" / "adapters" / "telegram" / "golden" / "bot"


def golden_text(name: str) -> str:
    return (GOLDEN / f"{name}.html").read_text(encoding="utf-8").rstrip("\n")


def golden_keys(name: str) -> list[str]:
    path = GOLDEN / f"{name}.keys.txt"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def keys(keyboard: Iterable[Iterable[object]]) -> list[str]:
    """A keyboard in the golden notation: this bot's own buttons, or Telegram's."""
    return [
        " | ".join(
            unpadded(button.text) + (f" {{{button.style}}}" if button.style else "")
            for button in row
        )
        for row in keyboard
    ]
