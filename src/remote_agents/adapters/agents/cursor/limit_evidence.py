"""What a Grok stopped by a usage limit may leave behind for BL-112, and nothing the owner wrote.

No limit has been seen on Grok, so neither its sentence nor its screen is known, and no stop is
declared from this (DEC-061). Grok's own hook document (2.0.25) says `StopFailure` carries
`error` (`rate_limit` for a limit and for a server at capacity alike), `errorDetails`, the error's
text as `lastAssistantMessage`, and `subagentType`. Those four are kept, with the names of the
payload's other fields and none of their values. Of the screen, Grok's own hint row and the rows
that speak of a limit keep their words; every other row keeps its shape alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping

_LIMIT = "rate_limit"
_KEPT = ("error", "errorDetails", "lastAssistantMessage", "subagentType")
_MAXIMUM_TEXT = 1_000
_MAXIMUM_FIELDS = 40
#: Below this a value such as a turn number would be cut out of ordinary words.
_SHORTEST_QUOTE = 8

_PRIVATE = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE), "<id>"),
    (re.compile(r"(?<![\w:/.])~?/(?:[\w.@-]+/)*[\w.@-]+"), "<path>"),
    (re.compile(r"\b(?=\w*\d)[\w-]{24,}\b"), "<token>"),
)

_SPEAKS_OF_A_LIMIT = re.compile(
    r"\b(?:limits?|quota|usage|credits?|upgrade|resets?|429|exceeded|reached|exhausted"
    r"|too many requests|try again|capacity)\b",
    re.IGNORECASE,
)
_HINTS = re.compile(r"^  (?:\S+:\S+)(?:  │  \S+:\S+)*(?: {2,}\S.*)?$")
_BOX_ROW = re.compile(r"^  [│╭]")
_BOX_FOOT = re.compile(r"^  ╰─.*╯$")
_PROMPT = re.compile(r"^(?P<margin> {3,})❯ ")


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
        kept[name] = _without_private(value)[:_MAXIMUM_TEXT]
    return {
        "payload": kept,
        "fields": sorted(str(name)[:64] for name in document)[:_MAXIMUM_FIELDS],
    }


def limit_screen(screen: str) -> str:
    """The screen with every letter and digit outside a limit's own rows drawn as `x`."""
    rows = screen.split("\n")
    prompts = [number for number, row in enumerate(rows) if _PROMPT.match(row)]
    last = prompts[-1] if prompts else -1
    margin = len(_PROMPT.match(rows[last])["margin"]) if prompts else 0
    in_prompt = False
    kept: list[str] = []
    for number, row in enumerate(rows):
        if number == last:
            in_prompt = True
        elif in_prompt and row.strip():
            # A prompt's later rows, a blank one between them included, start under its text.
            in_prompt = len(row) - len(row.lstrip()) >= margin + 2
        speaks = (
            number > last
            and not in_prompt
            and not _BOX_ROW.match(row)
            and _SPEAKS_OF_A_LIMIT.search(row)
        )
        if speaks:
            kept.append(_without_private(row))
        elif _BOX_FOOT.match(row) or _HINTS.match(row):
            kept.append(row)
        else:
            kept.append(re.sub(r"[^\W_]", "x", row))
    return "\n".join(kept)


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
