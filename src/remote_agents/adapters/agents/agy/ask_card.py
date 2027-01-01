"""What Antigravity's screen asks, held against the tool call its hook noted.

`PreToolUse` comes before a card and for calls that draw none, and nothing in it says which. The
title says that something waits and not what. So the noted words are used only when the card itself
shows them, and anything less is a guess (`docs/acceptance-agy-permissions.md`).

A command is the agent's own text and is drawn from the left edge, so it can hold rows that look
like another card. What kind of card it is, is read off the row of keys under it, which is
Antigravity's. Of the rows above a command, only those drawn bold are its own, which is why the
capture is styled. In the other cards a row like the header, drawn twice, makes the card a guess.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from unicodedata import east_asian_width

from remote_agents.ports.agent_activity import MAXIMUM_DETAIL_CHARACTERS
from remote_agents.ports.ask_notes import AskCard

_ESCAPE = re.compile(r"\x1b\[[0-9;:?]*[A-Za-z]")
_BOLD = re.compile(r"\s*(?:\x1b\[[0-9;]*m)*\x1b\[(?:\d+;)*1(?:;\d+)*m")
_RULE = re.compile(r"─{8,}")
_OVER = "Requesting permission for:"
#: The card wraps a command this far before the pane's edge (1.6.4 at 80 columns: 74 were filled,
#: and 75 were not), and nothing but that width tells a wrapped row from a line of its own.
MARGIN = 6
#: The keys of each kind, on one of the two rows above the pane's last. A list has other ones.
#: Compared in lower case: 1.6.4 wrote `Navigate`, 1.6.7 writes `navigate`.
_KEYS = {
    "  ↑/↓ navigate · tab amend": ("Command",),
    "  ↑/↓ navigate · f full diff": ("Pending edit", "Create file"),
    "  ↑/↓ navigate · enter select · esc skip": ("Question",),
}
_FIRST_CHOICE = re.compile(r"[> ] 1\. ")
_NUMBERED = re.compile(r"Question \d+/\d+: ")
_BLOCK = re.compile(r" ?┃ ?(.*)")
_NEEDS = re.compile(r"\S.* needs approval for \S")
#: ` +3 -1` after a file's path, whose own name may end like one of them.
_COUNTS = re.compile(r"(?:\s+\+\d+)?(?:\s+-\d+)?$")


@dataclass(frozen=True, slots=True)
class CommandCard:
    """The card that asks to run a command, all of it on the pane."""

    said: tuple[str, ...]
    """The rows of the command, wrapped at `width`, the first behind the card's own indent."""
    answers: tuple[str, ...]
    """The rows between its question and its keys."""
    width: int
    mark: str


def plain_rows(screen: str) -> list[str]:
    """The rows of a styled capture without escapes and padding, down to the last that is drawn."""
    rows = [_ESCAPE.sub("", row).rstrip() for row in screen.splitlines()]
    while rows and not rows[-1]:
        rows.pop()
    return rows


def card_on(screen: str) -> AskCard | None:
    """The question that waits on this styled capture, or None when none is drawn."""
    rows = plain_rows(screen)
    for keys, headers in _KEYS.items():
        if any(_is_keys(row, keys) for row in rows[-3:-1]):
            return _at_the_bottom(rows, _bold(screen), headers)
    blocks = [match[1].rstrip() for row in rows if (match := _BLOCK.fullmatch(row))]
    return _subagents(blocks) if blocks else None


def _keys_of_a_command(rows: Sequence[str]) -> int | None:
    (keys,) = (keys for keys, kind in _KEYS.items() if kind == ("Command",))
    at = [index for index in range(len(rows))[-3:-1] if _is_keys(rows[index], keys)]
    return at[-1] if at else None


def still_asks(screen: str) -> bool:
    """Whether a command card is drawn, however little of it: its keys, or its own row over the
    command, under which the keys are others while the owner types into the card."""
    rows, bold = plain_rows(screen), _bold(screen)
    return _keys_of_a_command(rows) is not None or any(
        row == _OVER and bold[index] for index, row in enumerate(rows)
    )


def end_of_command(screen: str) -> tuple[str, ...]:
    """The rows of a command whose card is too tall for the pane: all that are over its question."""
    rows, bold = plain_rows(screen), _bold(screen)
    ends = [i for i, row in enumerate(rows) if bold[i] and row == "Run this command?"]
    asks = [i for i, row in enumerate(rows) if bold[i] and row == _OVER]
    if not ends:
        return ()
    return tuple(rows[asks[-1] + 1 if asks and asks[-1] < ends[-1] else 0 : ends[-1]])


def rows_of_answers(screen: str) -> tuple[str, ...]:
    """The rows between a command card's question and its keys, or those of them on the pane."""
    rows, bold = plain_rows(screen), _bold(screen)
    ends = [i for i, row in enumerate(rows) if bold[i] and row == "Run this command?"]
    return tuple(rows[ends[-1] + 1 if ends else 0 : _keys_of_a_command(rows)])


def command_card(screen: str) -> CommandCard | None:
    """The whole card that waits on this styled capture for a command, or None."""
    rows, bold = plain_rows(screen), _bold(screen)
    keys = _keys_of_a_command(rows)
    headers = [
        index
        for index, row in enumerate(rows[:-1])
        if row == "Command" and bold[index] and _RULE.fullmatch(rows[index + 1])
    ]
    found = _said(rows, bold, headers[-1]) if headers else None
    if keys is None or found is None:
        return None
    asks, ends = found
    said = tuple(rows[asks + 1 : ends])
    width = len(rows[headers[-1] + 1])
    return CommandCard(said, tuple(rows[ends + 1 : keys]), width, _mark("Command", *said))


def _bold(screen: str) -> list[bool]:
    return [_BOLD.match(row) is not None for row in screen.splitlines()]


def _is_keys(row: str, keys: str) -> bool:
    """The row is cut at the pane's width; past `navigate · ` one sign tells the kinds apart."""
    row = row.lower()
    return row.startswith(keys) or (len(row) > len("  ↑/↓ navigate · ") and keys.startswith(row))


def _at_the_bottom(rows: list[str], bold: list[bool], kind: tuple[str, ...]) -> AskCard:
    headers = [
        index
        for index, row in enumerate(rows[:-1])
        if row in kind and _RULE.fullmatch(rows[index + 1])
    ]
    if kind == ("Command",):
        own = [index for index in headers if bold[index]]
        card = _command(rows, bold, own[-1]) if own else None
        if card is not None:
            return card
    elif len(headers) == 1:
        (at,) = headers
        width, under = len(rows[at + 1]), [row for row in rows[at + 2 :] if row]
        if kind != ("Question",):
            path = _line(_COUNTS.sub("", under[0]))
            # The card cuts a path at the pane's width, often before the file's name, and says
            # nothing of it. tmux drops a space at the end of a row, and a wide sign may not fit.
            whole = cells(under[0]) < width - 1
            return AskCard(_mark(rows[at], path), lambda words: whole and _is_path(path, words))
        first = _until(under, _FIRST_CHOICE)
        if first and _NUMBERED.match(first[0]):
            said = [_NUMBERED.sub("", first[0], count=1), *first[1:]]
            return AskCard(_mark("Question", *first), lambda words: _wrapped(said, words, width))
    # Its top is off the pane, or it holds a row like its own header. It can be told from another by
    # its choices, and holds nothing to compare a note with.
    choices = [index for index, row in enumerate(rows) if _FIRST_CHOICE.match(row)]
    left = rows[choices[-1] if choices else -14 : -1]
    return AskCard(_mark("?", *(re.sub(r"^> ", "  ", row) for row in left)), lambda _words: False)


def _said(rows: list[str], bold: list[bool], at: int) -> tuple[int, int] | None:
    """The two rows of a command card that the command stands between."""

    def own(row: str) -> list[int]:
        return [index for index in range(at, len(rows)) if bold[index] and rows[index] == row]

    asks, ends = own(_OVER), own("Run this command?")
    if not asks or not ends or asks[-1] > ends[-1]:
        return None
    return asks[-1], ends[-1]


def _command(rows: list[str], bold: list[bool], at: int) -> AskCard | None:
    found = _said(rows, bold, at)
    if found is None:
        return None
    said, width = rows[found[0] + 1 : found[1]], len(rows[at + 1])
    return AskCard(_mark("Command", *said), lambda words: _is_command(said, words, width))


def _subagents(rows: list[str]) -> AskCard | None:
    """The block a subagent asks in, above the box. Two of them, or one drawn inside a command, are
    a question all the same, and none is told from the other."""
    if not any(_NEEDS.match(row) for row in rows):
        return None
    mark = _mark("subagent", *rows)
    heads = [index for index, row in enumerate(rows) if _NEEDS.match(row)]
    ends = [index for index, row in enumerate(rows) if row.startswith("ctrl+k approve")]
    if len(heads) != 1 or len(ends) != 1 or not heads[0] + 1 < ends[0]:
        return AskCard(mark, lambda _words: False, holds_up=False)
    rule, said = rows[heads[0] + 1], rows[heads[0] + 2 : ends[0]]
    if _RULE.fullmatch(rule) is None:
        return AskCard(mark, lambda _words: False, holds_up=False)
    return AskCard(mark, lambda words: _is_command(said, words, len(rule)), holds_up=False)


def _is_command(said: Sequence[str], words: str, width: int) -> bool:
    return words.startswith("$ ") and _wrapped(said, words[2:], width, cut=_is_cut(words))


def _is_path(path: str, words: str) -> bool:
    return path.startswith(words[:-1]) if _is_cut(words) else path == words


def _is_cut(words: str) -> bool:
    return len(words) == MAXIMUM_DETAIL_CHARACTERS and words.endswith("…")


def _wrapped(said: Sequence[str], words: str, width: int, *, cut: bool | None = None) -> bool:
    """Whether the rows `said` are `words`, wrapped at `width`.

    The card breaks a line at a space, and drops the space; only a word longer than the pane is
    broken inside. So a break stands for a space in `words`, or for a place inside such a word.
    """
    if _is_cut(words) if cut is None else cut:
        words, cut = words[:-1], True
    at, rows = 0, [row for row in map(_line, said) if row]
    for index, row in enumerate(rows):
        if at and at < len(words):
            if words[at] == " ":
                at += 1
            elif cells(_word_at(words, at)) <= width - MARGIN:
                return False
        if cut and len(words) - at <= len(row):
            # A note is cut because there was more, so the card has more as well.
            more = len(row) > len(words) - at or index + 1 < len(rows)
            return more and row.startswith(words[at:])
        if not words.startswith(row, at):
            return False
        at += len(row)
    return bool(words) and at == len(words)


def _line(row: str) -> str:
    """One row as `bounded_detail_line` would keep it."""
    return "".join(character for character in " ".join(row.split()) if character.isprintable())


def _word_at(words: str, at: int) -> str:
    end = words.find(" ", at)
    return words[words.rfind(" ", 0, at) + 1 : None if end < 0 else end]


def cells(text: str) -> int:
    return sum(2 if east_asian_width(character) in "WF" else 1 for character in text)


def _until(rows: list[str], end: re.Pattern[str]) -> list[str]:
    for index, row in enumerate(rows):
        if end.match(row):
            return rows[:index]
    return []


def _mark(*rows: str) -> str:
    """What tells this card from the next, and no word of it: the same however its rows wrap. A card
    of which the pane shows only a part has another at another width, and is told once more."""
    return hashlib.sha256("".join("".join(rows).split()).encode("utf-8", "replace")).hexdigest()
