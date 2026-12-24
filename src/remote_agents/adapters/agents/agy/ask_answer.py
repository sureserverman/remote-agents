"""Antigravity's command question, answered by one key on its card.

Measured on 1.6.3 (`docs/acceptance-agy-permissions.md`). The card wraps a command with no mark, so
its rows cannot be joined back into it. The command is therefore the one that the hook noted before
the card was drawn, and the card says whether it asks for that one:

- **Every row between the card's own is the noted command, line by line.** A row may end where the
  width asks for it; any other end is a line break.
- **The note is of the step that asks.** Each model call takes the conversation's calls before it
  away (`EventLicence.forgets_asks`). Which conversation is the session's own can be wrong for a
  while (`docs/acceptance-agy-hooks.md`), so another agent's calls are never shown, and count
  against the one that is. Two different commands that both fit, one that may be drawn otherwise
  than it is written, or more calls than are kept, leave the card to the pane: the note that fits
  could then be of another call. It still rests on the hook having noted the call that asks. If
  that one is missing, another call that wraps to the same rows would be shown for it.
- **The digit is the one beside the answer**, and only beside `Yes, run command` and `No, cancel`.
  The two between them are lasting rules, and one of those is written into the owner's settings.
- **The key goes onto the card the owner was shown**: read again under the key lock (DEC-177).

Only a command card is answered. A file's card cuts its path, and shows no more of a change than
fits, and a command of more than some 450 characters is cut. A card is told from a later one by its
call's own note. Two calls of one step that run the very same words cannot be told apart, so the
second of them is left to the pane once the first was answered from here.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from hashlib import sha256
from unicodedata import category

from remote_agents.adapters.agents.agy.ask_card import (
    MARGIN,
    CommandCard,
    card_on,
    cells,
    command_card,
    plain_rows,
    still_asks,
)
from remote_agents.adapters.agents.agy.screens import MARKED_BOX
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_control import PendingPermission, PermissionAnswer
from remote_agents.ports.ask_answer import AskDelivery, AskPane, AskUnreadable
from remote_agents.ports.ask_notes import ASIDE_CALLS_KEPT, CALLS_KEPT, AskNote, AskNotes

_BOX = re.compile(MARKED_BOX, re.MULTILINE)
_INDENT = "   "
#: How a card ends a command that it does not show whole.
_CUT = "..."

_ANSWER = re.compile(r"[> ] (?P<digit>\d)\. (?P<words>.*)")
_YES = "Yes, run command"
_NO = "No, cancel"
_LASTING = "Yes, and always allow "
_WORDS = {PermissionAnswer.ONCE: _YES, PermissionAnswer.REJECT: _NO}


def runs(card: CommandCard, command: str) -> bool:
    """Whether the card's rows are this command. Spaces at the end of a line are not drawn."""
    rows = list(card.said)
    while rows and not rows[-1]:
        rows.pop()
    lines = command.rstrip().split("\n")
    at = 0
    for number, line in enumerate(lines):
        start, tail = 0, False
        while True:
            if at == len(rows):
                return False
            row, at = rows[at], at + 1
            used = cells(row)
            if at == 1:
                if not row.startswith(_INDENT):
                    return False
                row = row.removeprefix(_INDENT)
            if not line.startswith(row, start):
                return False
            start += len(row)
            rest = line[start:]
            if not rest.strip(" "):
                break
            # The card drops the one space it breaks at, and only a word wider than a row is broken
            # inside. After the last part of such a word it always starts a new row.
            inside = rest[0] != " "
            if inside:
                used += cells(rest[0])
            else:
                start += 1
                used += 1 + cells(rest[1:].split(" ", 1)[0])
            if used <= card.width - MARGIN and (inside or not tail):
                return False
            tail = inside
    return at == len(rows)


def digits(answers: Sequence[str]) -> dict[str, str] | None:
    """The digit beside each of the two answers, or None unless the card offers exactly those, first
    and last, and its lasting ones between them: another set of answers is another question."""
    rows = list(answers)
    while rows and not rows[-1]:
        rows.pop()
    found: list[str] = []
    for row in rows:
        answer = _ANSWER.fullmatch(row)
        if answer is not None:
            if answer["digit"] != str(len(found) + 1):
                return None
            found.append(answer["words"])
        elif not found or not found[-1].startswith(_LASTING):
            return None  # only a lasting answer goes on, with words of the command
    if len(found) < 2 or found[0] != _YES or found[-1] != _NO:
        return None
    if not all(words.startswith(_LASTING) for words in found[1:-1]):
        return None
    return {_YES: "1", _NO: str(len(found))}


@dataclass(frozen=True, slots=True)
class AgyAskAnswers:
    """`AskAnswers` for Antigravity: the command card on its pane, and the call its hook noted."""

    notes: AskNotes
    pane: AskPane
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: How long the card has to go after the key; it went at once in every run.
    gone_within: float = 3.0

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        screen = await self.pane.screen(session_id)
        if screen is None:
            raise AskUnreadable("the pane could not be read")
        if command_card(screen) is not None:
            return self._asked(session_id, screen)
        if still_asks(screen):
            raise AskUnreadable("a command card that is not whole")
        if card_on(screen) is not None or _box(screen):
            return None
        raise AskUnreadable("no question, and no empty box")

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> AskDelivery:
        screen = await self.pane.screen(session_id)
        card = None if screen is None else command_card(screen)
        offered = None if card is None else digits(card.answers)
        digit = None if offered is None else offered.get(_WORDS.get(answer, ""))
        if card is None or digit is None or request_id != expected.request_id:
            return AskDelivery.NOT_SENT

        def still_asked(now: str) -> bool:
            shown = command_card(now)
            try:
                asked = self._asked(session_id, now)
            except AskUnreadable:
                return False
            return shown is not None and digits(shown.answers) == offered and asked == expected

        if not await self.pane.press_when(session_id, digit, still_asked):
            return AskDelivery.NOT_SENT
        for _ in range(round(self.gone_within / 0.2)):
            await self.sleep(0.2)
            screen = await self.pane.screen(session_id)
            if screen is not None and _gone(screen, card):
                return AskDelivery.TAKEN
        return AskDelivery.UNCONFIRMED

    def _asked(self, session_id: SessionId, screen: str) -> PendingPermission | None:
        """The ask on this screen as the owner reads it. None when no answer from outside is for
        its card; `AskUnreadable` when it fits a noted call and may still be another's."""
        card = command_card(screen)
        if card is None or digits(card.answers) is None:
            return None
        if any(row.endswith(_CUT) for row in card.said):
            return None
        notes = self.notes.latest(str(session_id))
        fitting = [note for note in notes if note.command is not None and runs(card, note.command)]
        own = [note for note in fitting if not note.aside]
        if not own:
            return None
        aside = sum(note.aside for note in notes)
        if (
            len({note.command for note in fitting}) != 1
            or len(notes) - aside >= CALLS_KEPT
            or aside >= ASIDE_CALLS_KEPT
            or not all(map(_drawn_as_written, notes))
        ):
            raise AskUnreadable("the card may be about another call")
        return _shown(session_id, own[-1])


def _drawn_as_written(note: AskNote) -> bool:
    """Whether a card for this call shows the characters it was given. A sign that a terminal obeys,
    drops or lays over another could make one command look like the next."""
    if note.command is None:
        return note.ask != "shell"  # a command too long to be kept
    return all(
        sign == "\n" or (sign.isprintable() and category(sign) not in ("Mn", "Me"))
        for sign in note.command
    )


def _box(screen: str) -> bool:
    return _BOX.search("\n".join(plain_rows(screen))) is not None


def _gone(screen: str, card: CommandCard) -> bool:
    """Whether something else than this card is drawn: the box, or the next question."""
    after = command_card(screen)
    if after is not None or still_asks(screen):
        return after is not None and after.mark != card.mark
    return card_on(screen) is not None or _box(screen)


def _shown(session_id: SessionId, note: AskNote) -> PendingPermission:
    command = note.command or ""
    generation = sha256(f"{session_id}\0{note.at.isoformat()}".encode()).hexdigest()
    return PendingPermission(
        request_id=generation[:16],
        action="Command",
        resources=(command,),
        generation=generation,
        payload_digest=sha256(command.encode("utf-8", "surrogatepass")).hexdigest(),
    )
