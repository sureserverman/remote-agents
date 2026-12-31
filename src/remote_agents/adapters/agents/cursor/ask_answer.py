"""Grok Build's permission ask, answered by one key on its card.

Measured on 2.0.25 (`docs/acceptance-2026-12-21-grok-ask-answer.md`). Grok's hook says only that it
asks, so the card on the screen is the one place the command can be read, and the digit drawn
beside an answer is the one way to give it. Hence three rules, all of them here:

- **The card must be whole, with the keys.** Every row between its title and its answers is read;
  a card that is cut, asks for a file edit, or has given its keys away, is left to the pane.
- **The digit is the row's own, read each time.** Yes is `2` on one card and `3` on another, whose
  `1` is a lasting rule.
- **The key goes onto the card the owner was shown, and nothing else**: the session last reported
  an ask, and the screen under the key lock shows that very card (DEC-177). Only Grok's input box,
  or another command's card, says afterwards that it was answered.

A card is told from a later one with the same command by the report that announced it. The
service reads reports twice a minute: until it has read that one, a press on the earlier notice,
if its own card was answered in the pane, answers the later card with the very same command.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256

from remote_agents.adapters.agents.cursor.grok_screens import GROK_COMPOSER
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import (
    AskDelivery,
    AskPane,
    AskUnreadable,
    NewestReport,
    NoForms,
)

#: The card's rows, below everything else on the screen but Grok's own hint row. That row offers
#: `N/M:select` only while the card has the keys: after an `Esc` a digit goes elsewhere, and while
#: a refusal's reason is typed a digit is part of it.
_CARD = re.compile(r"(?P<card>(?:^  ┃[^\n]*\n)+)\s*^ +\d+/\d+:select[^\n]*\s*\Z", re.MULTILINE)
#: Grok's input box, which a card stands in place of (`GROK_COMPOSER`).
_BOX = re.compile(GROK_COMPOSER.composer, re.MULTILINE)

_ESCAPE = re.compile(r"\x1b(?:\[([0-9;:]*)([@-~])|\][^\x07\x1b]*(?:\x07|\x1b\\))")
#: Grok draws a space at the end of a row, or at a row's break, as an underlined `·`; one that is
#: part of the command is not underlined. This stands for the first kind here.
_SPACE = "\ue000"
#: And this follows anything else underlined: a character Grok will not draw, written out, as
#: `\u{a0}`. What the owner would read is then not the command, so the card is left to the pane.
_ODD = "\ue001"

#: A card, with the keys or without them, and the heading of one that a helper agent raised.
_ANY_CARD = re.compile(r"(?P<card>(?:^  ┃[^\n]*\n)+)\s*^  \S[^\n]*\s*\Z", re.MULTILINE)
_HELPERS = re.compile(r'Subagent ".*')

_ANSWER = re.compile(r"(?:(?P<digit>\d) | {2})\([●○]\) (?P<words>.*)")
_YES = "Yes, proceed"
_NO = "No, reject (type to add feedback)"
_WORDS = {PermissionAnswer.ONCE: _YES, PermissionAnswer.REJECT: _NO}
_FILE = re.compile(r"›  Allow Edit to .+\?")
#: The rows a command's card may end with besides those two. Neither is ever chosen.
_LASTING = ("Always allow: ", "Never allow: ", "Yes, and don't ask again for")
_SCOPE = re.compile(
    r"(?:(?:←/→|←|→) (?:widen/narrow|widen|narrow) scope)?(?: · )?(?:e edit pattern)?"
)


@dataclass(frozen=True, slots=True)
class Card:
    """A whole command card that holds the keys."""

    command: str
    digits: tuple[tuple[str, str], ...]

    def digit(self, answer: PermissionAnswer) -> str | None:
        return dict(self.digits).get(_WORDS.get(answer, ""))


def command_card(screen: str) -> Card | None:
    """The command card this screen, escapes included, ends with. None for any other screen and
    any other card."""
    if _SPACE in screen or _ODD in screen:
        return None
    found = _CARD.search(_drawn(screen))
    if found is None:
        return None
    rows = [line[3:].removeprefix("  ") for line in found["card"].splitlines()]
    while rows and not rows[0]:
        rows.pop(0)
    # A title of Grok's own, then the command, each of its lines behind a bar.
    if len(rows) < 2 or not rows[0].startswith("›  ") or not rows[1].startswith("│"):
        return None
    lines: list[str] = []
    for at, row in enumerate(rows[1:], start=1):
        if row.startswith("│"):
            lines.append(_ended(row.removeprefix("│").removeprefix(" ")))
        elif row.startswith("┆"):
            # A line broken in two. A space at the break is drawn on one side of it, in the
            # column that is otherwise empty when that is the lower one.
            row = row.removeprefix("┆")
            lines[-1] += _ended(" " + row[1:] if row.startswith(_SPACE) else row.removeprefix(" "))
        else:
            break
    rest = [row for row in rows[at:] if _SCOPE.fullmatch(row) is None]
    digits = _answers(rest)
    command = "\n".join(lines)
    if digits is None or not command.strip() or {_SPACE, _ODD, "\x1b"} & set(command):
        return None
    return Card(command, digits)


def standing_card(screen: str) -> str | None:
    """`ProviderDescriptor.standing_card`: the digest of a helper agent's whole card.

    Only a helper's. While one waits, Grok goes on reporting the requests that it approves for
    other helpers. While the conversation's own card or question waits it reports nothing more, so
    a report there is a new question, though it may ask for the same command again
    (`docs/acceptance-2026-12-21-grok-ask-answer.md`, 2.0.31, 2026-12-31).
    """
    found = _ANY_CARD.search(_drawn(screen))
    rows = [] if found is None else [line[3:].strip() for line in found["card"].splitlines()]
    rows = [row for row in rows if row]
    if not rows or _HELPERS.match(rows[0]) is None:
        return None
    asks: list[str] = []
    for row in rows:
        if _ANSWER.fullmatch(row) or _ANSWER.fullmatch("  " + row):
            return sha256("\n".join(asks).encode("utf-8")).hexdigest()
        if row.startswith("…"):  # drawn in part: another command may start the same way
            return None
        if _SCOPE.fullmatch(row) is None:
            asks.append(row)
    return None


def _asks_for_a_file(screen: str) -> bool:
    """Whether the card that holds the keys is a file edit's, which no answer from here is for. It
    has Grok's own title and no command under it, which a command's always has."""
    found = _CARD.search(_drawn(screen))
    rows = [] if found is None else [line[3:].strip() for line in found["card"].splitlines()]
    rows = [row for row in rows if row]
    return (
        bool(rows)
        and _FILE.fullmatch(rows[0]) is not None
        and not any(row.startswith(("│", "┆")) for row in rows)
    )


def _ended(row: str) -> str:
    text = row.rstrip(_SPACE)
    return text + " " * (len(row) - len(text))


def _drawn(screen: str) -> str:
    """The screen's rows without escapes or padding, what Grok underlined marked."""
    parts: list[str] = []
    underlined, at = False, 0
    for escape in _ESCAPE.finditer(screen):
        text = screen[at : escape.start()]
        if underlined and text:
            text = text.replace("·", _SPACE) + (_ODD if text.strip(" ·\n") else "")
        parts.append(text)
        at = escape.end()
        if escape[2] == "m":
            underlined = _underlines(escape[1].split(";"), underlined)
    parts.append(screen[at:])
    return "\n".join(line.rstrip(" ") for line in "".join(parts).split("\n"))


def _underlines(styles: list[str], underlined: bool) -> bool:
    at = 0
    while at < len(styles):
        style = styles[at]
        if style in ("38", "48", "58"):  # a colour, whose own numbers follow
            at += {"5": 2, "2": 4}.get("".join(styles[at + 1 : at + 2]), 0)
        elif style in ("", "0", "24", "4:0"):
            underlined = False
        elif style == "4" or style.startswith("4:"):
            underlined = True
        at += 1
    return underlined


def _box(screen: str) -> bool:
    """Whether Grok's input box is drawn, so that no card is."""
    rows = [line for line in _drawn(screen).splitlines() if line]
    return _BOX.search("\n".join(rows)) is not None


def _answers(rows: list[str]) -> tuple[tuple[str, str], ...] | None:
    """The digit beside each of the two answers, or None unless the card offers exactly those and
    its lasting ones: another set of answers is another question."""
    digits: dict[str, str] = {}
    lasting = False
    for row in rows:
        answer = _ANSWER.fullmatch(row)
        if answer is None:
            if not lasting or not row.startswith("      "):
                return None
            continue  # the wrapped words of a lasting answer
        words, digit = answer["words"], answer["digit"]
        lasting = words.startswith(_LASTING)
        if lasting:
            continue
        if words not in (_YES, _NO) or digit is None or words in digits:
            return None
        digits[words] = digit
    if len(digits) != 2 or len(set(digits.values())) != 2:
        return None
    return tuple(digits.items())


@dataclass(frozen=True, slots=True)
class GrokAskAnswers(NoForms):
    """`AskAnswers` for Grok Build: the card on its pane, while its last word was that it asks."""

    asks = "a command"

    pane: AskPane
    newest: NewestReport
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: How long the card has to go after the key; it went at once in every run.
    gone_within: float = 3.0

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        report = await self.newest(str(session_id))
        if report is None or report[0] is not ActivityKind.NEEDS_ANSWER:
            return None
        screen = await self.pane.screen(session_id)
        if screen is None:
            raise AskUnreadable("the pane could not be read")
        card = command_card(screen)
        if card is not None:
            return _shown(session_id, card, report[1])
        if _box(screen) or _asks_for_a_file(screen):
            return None
        raise AskUnreadable("no whole command card, and no input box")

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        report = await self.newest(str(session_id))
        screen = await self.pane.screen(session_id)
        card = None if screen is None else command_card(screen)
        if (
            report is None
            or report[0] is not ActivityKind.NEEDS_ANSWER
            or card is None
            or request_id != expected.request_id
            or _shown(session_id, card, report[1]) != expected
        ):
            return AskDelivery.NOT_SENT
        digit = card.digit(answer)
        if digit is None:
            return AskDelivery.NOT_SENT
        if not await self.pane.press_when(session_id, digit, lambda now: command_card(now) == card):
            return AskDelivery.NOT_SENT
        for _ in range(round(self.gone_within / 0.2)):
            await self.sleep(0.2)
            screen = await self.pane.screen(session_id)
            if screen is None:
                continue
            after = command_card(screen)
            if _box(screen) or (after is not None and after.command != card.command):
                return AskDelivery.TAKEN
        return AskDelivery.UNCONFIRMED


def _shown(session_id: SessionId, card: Card, report: int) -> PendingPermission:
    """The card as the owner reads it. The report that announced it tells it from a later card
    with the same command."""
    generation = sha256(f"{session_id}\0{report}".encode()).hexdigest()
    return PendingPermission(
        request_id=generation[:16],
        action="Command",
        resources=(card.command,),
        generation=generation,
        payload_digest=sha256(card.command.encode()).hexdigest(),
    )
