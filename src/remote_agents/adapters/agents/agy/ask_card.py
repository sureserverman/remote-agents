"""Whether the question on Antigravity's screen is about the tool call its hook noted.

`PreToolUse` comes before a card and for calls that draw none, and nothing in it says which. The
title says that something waits and not what. So the noted words are used only when the card itself
shows them; anything less is told as a guess (`docs/acceptance-agy-permissions.md`).
"""

from __future__ import annotations

import re

from remote_agents.ports.agent_activity import MAXIMUM_DETAIL_CHARACTERS

_RULE = r"[ \t]*\n─{8,}\s*\n"
#: The last of each kind: an answer higher up can quote one.
_COMMAND = re.compile(
    rf"(?ms)^Command{_RULE}Requesting permission for:\n(?P<said>(?:(?!^Command{_RULE}).)*)"
    r"^Run this command\?[ \t]*$"
)
_FILE = re.compile(rf"(?m)^(?:Pending edit|Create file){_RULE}(?P<said>.+)$")
_QUESTION = re.compile(rf"(?ms)^Question{_RULE}Question \d+/\d+: (?P<said>.*?)\n\s*(?:> )?1\. ")
_SUBAGENT = re.compile(
    r"(?m)^ ?┃ .+ needs approval for .+\n ?┃ ─+[ \t]*\n(?P<said>(?: ?┃.*\n)*?) ?┃ ctrl\+k approve"
)
#: ` +3 -1` after a file's path.
_COUNTS = re.compile(r"(?:\s+[+-]\d+)+\s*$")


def shows_the_call(pane: str, words: str) -> bool:
    """Whether the card that stands last on `pane` is about `words`, the noted call's one line."""
    last: re.Match[str] | None = None
    for kind in (_COMMAND, _FILE, _QUESTION, _SUBAGENT):
        for card in kind.finditer(pane):
            if last is None or card.start() > last.start():
                last = card
    if last is None:
        return False
    said = last["said"]
    if last.re is _COMMAND:
        return words.startswith("$ ") and _same(said, words[2:])
    if last.re is _SUBAGENT:
        # Two can stand one above the other, and the title counts both.
        return words.startswith("$ ") and any(
            _same(re.sub(r"(?m)^ ?┃", "", block["said"]), words[2:])
            for block in _SUBAGENT.finditer(pane)
        )
    if last.re is _QUESTION:
        return _same(said, words)
    return _same(_COUNTS.sub("", said), words) or _cut_path_of(pane[: last.start()], said, words)


def _squeezed(text: str) -> str:
    """Without white space: the card wraps its words at the pane's width, with no mark."""
    return "".join(text.split())


def _same(said: str, words: str) -> bool:
    if len(words) >= MAXIMUM_DETAIL_CHARACTERS - 2 and words.endswith("…"):
        return _squeezed(said).startswith(_squeezed(words[:-1]))
    return bool(words) and _squeezed(said) == _squeezed(words)


def _cut_path_of(above: str, said: str, path: str) -> bool:
    """A narrow card cuts the path, often before the file's own name; the line that names the
    call, just above the card, has the name (`● Edited 1 file (hello.txt)`)."""
    name = _squeezed(path.rsplit("/", 1)[-1])
    call = _squeezed(above[above.rfind("\n● ") + 1 :])
    return bool(name) and path.startswith(said.rstrip()) and f"({name})" in call
