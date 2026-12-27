"""Whether a request can be shown whole, stated once rather than in each surface.

An approval is only an approval of what the owner could read. A surface that shortens a
command, or drops a character it cannot draw, is asking for consent to something else. This
module answers the one question both surfaces need -- can this text be shown exactly? -- so the
rule lives in one place and a surface cannot quietly restate it.
"""

from __future__ import annotations

import re
from unicodedata import bidirectional

from remote_agents.ports.agent_control import PermissionAnswer
from remote_agents.ports.ask_spool import HELPER_WAIT_SECONDS
from remote_agents.ports.terminal_text import encodable_text

#: What one approval view may carry. Beyond it a surface cannot show the request faithfully.
ASK_TEXT_LIMIT = 1500

#: A helper's question on both surfaces: who asks and how long the notice can be answered.
HELPER_ASK_NOTE = (
    f"A helper agent asks. It waits {HELPER_WAIT_SECONDS} seconds for an answer; "
    "after that, the question is in the pane."
)
#: When a helper's wait ends unanswered: the question is then the pane's to show.
HELPER_IN_THE_PANE = "The wait is over. The question is in the pane."

#: Each answer's name, on its button or row and in the sentence that reports it, on both surfaces.
PERMISSION_LABELS = {
    PermissionAnswer.ONCE: "Allow once",
    PermissionAnswer.ALWAYS: "Always allow",
    PermissionAnswer.REJECT: "Reject",
}
PERMISSION_TOO_LONG = "Cannot be shown whole here. Open the pane to answer it."
#: Characters Python calls printable that a screen draws as nothing, or as a blank.
_UNSEEN = frozenset(
    chr(code)
    for first, last in (
        (0x034F, 0x034F),
        (0x115F, 0x1160),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x2800, 0x2800),
        (0x3164, 0x3164),
        (0xFE00, 0xFE0F),
        (0xFFA0, 0xFFA0),
        (0x13441, 0x13442),
        (0x16FE4, 0x16FE4),
        (0x1D159, 0x1D159),
        (0xE0100, 0xE01EF),
    )
    for code in range(first, last + 1)
)
#: A shell joins two lines at a backslash, and not when a space follows it. Both are drawn alike.
_UNSEEN_SPACE = re.compile(r"\\ +$", re.MULTILINE)
#: Letters written right to left. A screen draws a run of them, and the spaces and signs between,
#: in the other order: `cp <a> <b>` then reads `cp <b> <a>`.
_RIGHT_TO_LEFT = frozenset({"R", "AL", "AN"})

PERMISSION_CHANGED = (
    "The request changed since this was shown. Nothing was sent. Refresh the session."
)
PERMISSION_GRANT_UNSHOWN = "Review the persistent grant in the pane."
PERMISSION_UNCONFIRMED = "The decision was not confirmed. Check the pane before acting again."


def whole_request(texts: tuple[str, ...], limit: int) -> str | None:
    """The request's own text when it can be shown exactly, else None.

    Newlines are allowed and everything else must be seen, and in the order it is in: a control
    character or a blank letter is one the owner cannot see, right-to-left letters are drawn in
    another order, a space between a backslash and the end of its line decides whether the next
    line is a command of its own, and a total past `limit` is a message that cannot hold it. `None`
    means "offer the pane instead", never "show a shortened version".
    """
    if not texts or any(not text.strip() or encodable_text(text) != text for text in texts):
        return None
    joined = "\n".join(encodable_text(text) for text in texts)
    if not joined or len(joined) > limit:
        return None
    if _UNSEEN_SPACE.search(joined) or any(
        character != "\n" and not _seen(character) for character in joined
    ):
        return None
    return joined


def _seen(character: str) -> bool:
    return (
        character.isprintable()
        and character not in _UNSEEN
        and bidirectional(character) not in _RIGHT_TO_LEFT
    )
