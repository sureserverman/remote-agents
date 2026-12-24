"""Antigravity's command question, answered by one key on its card.

Measured on 1.6.3 (`docs/acceptance-agy-permissions.md`). The card wraps a command with no mark, so
its rows cannot be joined back into it. The command is therefore the one that the hook noted before
the card was drawn, and the card says whether it asks for that one:

- **Every row between the card's own is the noted command, line by line.** A row may end where the
  width asks for it; any other end is a line break.
- **The note is of the step that asks.** Each model call takes the conversation's calls before it
  away (`EventLicence.forgets_asks`). Which conversation is the session's own can be wrong for a
  while (`docs/acceptance-agy-hooks.md`), so another agent's calls are never shown, and count
  against the one that is. A second call that may be drawn like this card (`_may_be`), or more calls
  than are kept, leave the card to the pane: the note that fits could then be of another call. It
  still rests on the hook having noted the call that asks. If that one is missing, another call that
  wraps to the same rows would be shown for it.
- **The digit is the one beside the answer**, and only beside `Yes, run command` and `No, cancel`.
  The others are lasting rules, and half of those are written into the owner's settings.
- **The key goes onto the card the owner was shown**: read again under the key lock (DEC-177).

Only a command card is answered. A file's card cuts its path, and shows no more of a change than
fits, and a command of more than some 450 characters is cut. A card is told from a later one by its
call's own note. Two calls of one step that run the very same words cannot be told apart, so both
are left to the pane. A command card that is left to it is still told as one that waits
(`_unshown`), so the owner reads where to answer it and an older request is seen to be over.

A refusal ends the turn, and no hook tells of that, so the turn's mark is taken away here.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from hashlib import sha256
from unicodedata import category

from remote_agents.adapters.agents.agy.ask_card import (
    MARGIN,
    CommandCard,
    card_on,
    cells,
    command_card,
    end_of_command,
    plain_rows,
    rows_of_answers,
    still_asks,
)
from remote_agents.adapters.agents.agy.screens import MARKED_BOX
from remote_agents.adapters.agents.ask_notes import sure_letters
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
_LASTING_NO = "No, and always deny "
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
    """The digit beside each of the two answers, or None unless the card offers exactly those, each
    before its own lasting ones: another set of answers is another question. The lasting refusals
    are there only once a command like it was refused (seen 2026-12-24, agy 1.6.4)."""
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
        elif not found or not found[-1].startswith((_LASTING, _LASTING_NO)):
            return None  # only a lasting answer goes on, with words of the command
    if _NO not in found or found[0] != _YES:
        return None
    no = found.index(_NO)
    if not all(words.startswith(_LASTING) for words in found[1:no]):
        return None
    if not all(words.startswith(_LASTING_NO) for words in found[no + 1 :]):
        return None
    return {_YES: "1", _NO: str(no + 1)}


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
        card, question = command_card(screen), card_on(screen)
        if card is not None:
            return self._asked(session_id, card)
        if still_asks(screen):
            if question is None:
                raise AskUnreadable("a command card that the owner types into")
            return self._clipped(session_id, screen, question.mark)
        if question is not None or _box(screen):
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
        if not expected.resources:
            return AskDelivery.NOT_SENT  # its command was never shown

        def still_asked(now: str) -> bool:
            shown = command_card(now)
            if shown is None or digits(shown.answers) != offered:
                return False
            try:
                return self._asked(session_id, shown) == expected
            except AskUnreadable:
                return False

        if not await self.pane.press_when(session_id, digit, still_asked):
            return AskDelivery.NOT_SENT
        for _ in range(round(self.gone_within / 0.2)):
            await self.sleep(0.2)
            screen = await self.pane.screen(session_id)
            if screen is not None and _gone(screen, card):
                if answer is PermissionAnswer.REJECT:
                    await self.pane.settle_turn(session_id)
                return AskDelivery.TAKEN
        return AskDelivery.UNCONFIRMED

    def _clipped(self, session_id: SessionId, screen: str, mark: str) -> PendingPermission:
        """A command card whose top is off the pane. Where its end is that of one call, it is that
        call's request without its words: a pane made smaller shows the same one."""
        notes = self.notes.latest(str(session_id))
        end = sure_letters("".join(end_of_command(screen)))
        ends = [
            note
            for note in notes
            if not note.aside
            and (
                _too_long(note)
                or note.command
                and sure_letters(note.command).endswith(end)
                and _quoted(screen, note.command)
            )
        ]
        if len(ends) != 1 or _too_long(ends[0]):
            return _unshown(session_id, mark)
        return replace(_shown(session_id, ends[0]), resources=())

    def _asked(self, session_id: SessionId, card: CommandCard) -> PendingPermission | None:
        """This card as the owner reads it: with its command, or `_unshown` where that is not known
        for certain. None for another question. `AskUnreadable` when only another agent's calls make
        it uncertain: they come while the card waits, and it is still the one that was shown."""
        if digits(card.answers) is None:
            return None
        notes = self.notes.latest(str(session_id))
        own = [note for note in notes if not note.aside]
        aside = [note for note in notes if note.aside]
        fitting = [note for note in own if note.command is not None and runs(card, note.command)]
        if len(fitting) != 1 or not _drawn_as_written(fitting[0].command or ""):
            return _unshown(session_id, card.mark)
        (asks,) = fitting
        if len(own) >= CALLS_KEPT or any(_may_be(card, note) for note in own if note is not asks):
            return _unshown(session_id, card.mark)
        # The very same command of a helper is what the owner reads and allows, whoever asks.
        if len(aside) >= ASIDE_CALLS_KEPT or any(
            _may_be(card, note) for note in aside if note.command != asks.command
        ):
            raise AskUnreadable("the card may be about another agent's call")
        return _shown(session_id, asks)


def _drawn_as_written(command: str) -> bool:
    """Whether a card shows the characters it was given. A sign that a terminal obeys, drops or lays
    over another could make one command look like the next."""
    return all(
        sign == "\n" or (sign.isprintable() and category(sign) not in ("Mn", "Me"))
        for sign in command
    )


def _too_long(note: AskNote) -> bool:
    return note.command is None and note.ask == "shell"


def _may_be(card: CommandCard, note: AskNote) -> bool:
    """Whether this call could be drawn as the card is. One that is not drawn as it is written, or
    that the card cuts, is held against it by the letters alone that are sure to be drawn."""
    if note.command is None:
        return _too_long(note) and (
            note.letters is None  # it can draw over them, or its note is of an older hook
            or len(sure_letters("".join(card.said))) >= note.letters
            or any(row.endswith(_CUT) for row in card.said)
        )
    if any(category(sign) == "Cc" and sign not in "\n\t" for sign in note.command):
        return True  # it can move the cursor, and draw over what is there
    if runs(card, note.command):
        return True
    said = sure_letters(note.command)
    if not _drawn_as_written(note.command) and said == sure_letters("".join(card.said)):
        return True
    return any(
        said.startswith(sure_letters("".join(card.said[: row + 1]).removesuffix(_CUT)))
        for row, text in enumerate(card.said)
        if text.endswith(_CUT)
    )


def _quoted(screen: str, command: str) -> bool:
    """Whether what the card's last lasting answer quotes can be of this command: how it begins, as
    much as is on the pane. True too when none of that is."""
    said, persists, _ = sure_letters("".join(rows_of_answers(screen))).rpartition("'(Persist")
    if not persists:
        return True
    _, opens, quoted = said.rpartition("with'")
    if not opens:
        quoted = said.removeprefix("'")
    return quoted.removesuffix(_CUT) in sure_letters(command)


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


def _unshown(session_id: SessionId, mark: str) -> PendingPermission:
    """A command that waits and is answered in its pane: with no words, it gets no button."""
    generation = sha256(f"{session_id}\0{mark}".encode()).hexdigest()
    return PendingPermission(
        request_id=generation[:16],
        action="Command",
        resources=(),
        generation=generation,
        payload_digest=sha256(b"").hexdigest(),
    )
