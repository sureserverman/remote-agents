"""What a Grok stopped by a usage limit may leave behind for BL-112 (DEC-187).

No limit has been seen on Grok, so neither its sentence nor its screen is known, and no stop is
declared from this (DEC-061). Grok's own hook document (2.0.25) says `StopFailure` carries
`error` (`rate_limit` for a limit and for a server at capacity alike), `errorDetails`, the error's
text as `lastAssistantMessage`, and `subagentType`. No run has shown that text is never the answer
the limit cut short, so of both texts only the sentences that speak of a limit are kept, with the
names of the payload's other fields and none of their values. Of the screen, Grok's own hints and
such rows of the last block above its box keep their words; every other row keeps its shape alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

_LIMIT = "rate_limit"
_KEPT = ("error", "errorDetails", "lastAssistantMessage", "subagentType")
_TEXTS = ("errorDetails", "lastAssistantMessage")
_MAXIMUM_TEXT = 300
#: What is read of a text: the patterns are slow on a very long one, and the agent waits for
#: its hook.
_READ_TEXT = 4_000
_MAXIMUM_FIELDS = 40
#: Below this a value such as a turn number would be cut out of ordinary words.
_SHORTEST_QUOTE = 8

_PRIVATE = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE), "<id>"),
    # A folder's name may hold spaces, and nothing says where such a path ends: what follows one
    # goes with it, up to a mark or the sentence's end.
    (
        re.compile(
            r"(?<![\w/.~])(?:file://|~\w*(?=/)|\.{1,2}(?=/))?/[^\s/,;\"'`<>]"
            r"(?:[^,;\"'`<>\n.!?]|[.!?](?!\s|$))*"
        ),
        "<path>",
    ),
    # `clients/acme` too, but not Grok's own site, a rate such as `tokens/day`, or a date.
    (
        re.compile(
            r"(?<![\w/.<-])(?!\w+/(?:s|sec|min|minute|hour|day|week|month)\b)"
            r"(?!\d+(?:/\d+)+(?!\.?[\w/@-]))(?!(?:[\w-]+\.)*(?:grok\.com|x\.ai|x\.com)/)"
            r"[\w.@-]+(?:/[\w.@-]+)+"
        ),
        "<path>",
    ),
    (re.compile(r"\b(?=\w*\d)[\w-]{24,}\b"), "<token>"),
)

_SPEAKS_OF_A_LIMIT = re.compile(
    r"\b(?:limits?|quota|usage|credits?|upgrade|resets?|429|exceeded|reached|exhausted"
    r"|too many requests|try again|capacity)\b",
    re.IGNORECASE,
)
_HINT = r"(?:(?:Shift|Ctrl|Alt)\+[A-Za-z]{1,9}|Enter|Esc|Tab|[A-Za-z]|\d+/\d+):[a-z][a-z -]{0,23}"
_HINTS = re.compile(rf"^  {_HINT}(?:  │  {_HINT})*(?: {{2,}}\[unified\])?$")
#: How far above the box the last thing Grok drew may reach.
_LAST_BLOCK = 6
#: Grok's transcript starts here; a prompt's later rows start two further in.
_MARGIN = 5
_BOX_HEAD = re.compile(r"^  ╭─")
_BOX_FOOT = re.compile(r"^  ╰─.*╯$")
_PROMPT = re.compile(r"^ *❯ ")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def limit_payload(document: Mapping[str, object]) -> Mapping[str, object] | None:
    """The redacted record of a payload that names a limit, or None for any other."""
    if document.get("hook_event_name") != "StopFailure" or document.get("error") != _LIMIT:
        return None
    others = sorted(
        {
            text
            for name, value in document.items()
            if name not in _KEPT
            for text in _strings(value)
            if len(text) >= _SHORTEST_QUOTE
        },
        key=len,
        reverse=True,
    )
    kept: dict[str, str] = {}
    for name in _KEPT:
        value = document.get(name)
        if not isinstance(value, str):
            continue
        for other in others:
            value = value.replace(other, "<another field>")
        if len(value) > _READ_TEXT:
            # Up to a space, so that no half of a path or an address is left at the end.
            value = value[:_READ_TEXT].rpartition(" ")[0]
        value = _without_private(value)
        kept[name] = (_of_a_limit(value) if name in _TEXTS else value)[:_MAXIMUM_TEXT]
    return {
        "payload": kept,
        "fields": sorted(str(name)[:64] for name in document)[:_MAXIMUM_FIELDS],
    }


def limit_screen(screen: str) -> str:
    """The screen with every letter and digit outside a limit's own rows drawn as `x`."""
    rows = screen.split("\n")
    last = _last_block(rows)
    kept: list[str] = []
    for number, row in enumerate(rows):
        if (number in last and _SPEAKS_OF_A_LIMIT.search(row)) or _BOX_FOOT.match(row):
            kept.append(_without_private(row))
        elif _HINTS.match(row):
            kept.append(row)
        else:
            kept.append(re.sub(r"[^\W_]", "x", row))
    return "\n".join(kept)


def _last_block(rows: list[str]) -> set[int]:
    """The rows Grok drew last above its box that no prompt of the owner's can be on."""
    boxes = [number for number, row in enumerate(rows) if _BOX_HEAD.match(row)]
    if not boxes:
        return set()
    number = boxes[-1] - 1
    while number >= 0 and not rows[number].strip():
        number -= 1
    block: set[int] = set()
    while number >= 0 and rows[number].strip() and len(block) < _LAST_BLOCK:
        row = rows[number]
        # `┃` rows are Grok's thinking and its commands, never an error of the service.
        if len(row) - len(row.lstrip()) <= _MARGIN and not _PROMPT.match(row) and "┃" not in row:
            block.add(number)
        number -= 1
    return block


def _of_a_limit(text: str) -> str:
    """The text's sentences that speak of a limit, with the length of each other one."""
    sentences = [part for part in _SENTENCE.split(text) if part.strip()]
    return " ".join(
        part if _SPEAKS_OF_A_LIMIT.search(part) else f"<{len(part)} characters>"
        for part in sentences
    )


def _without_private(text: str) -> str:
    for pattern, name in _PRIVATE:
        text = pattern.sub(name, text)
    return text


def _strings(value: object) -> Iterator[str]:
    """Every string inside a payload's value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for inner in value.values():
            yield from _strings(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _strings(inner)
