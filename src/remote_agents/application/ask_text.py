"""Whether a request can be shown whole, stated once rather than in each surface.

An approval is only an approval of what the owner could read. A surface that shortens a
command, or drops a character it cannot draw, is asking for consent to something else. This
module answers the one question both surfaces need -- can this text be shown exactly? -- so the
rule lives in one place and a surface cannot quietly restate it.
"""

from __future__ import annotations

from remote_agents.ports.terminal_text import encodable_text


def whole_request(texts: tuple[str, ...], limit: int) -> str | None:
    """The request's own text when it can be shown exactly, else None.

    Newlines are allowed and everything else must be printable: a control character is a byte
    the owner cannot see, and a total past `limit` is a message that cannot hold it. `None`
    means "offer the pane instead", never "show a shortened version".
    """
    if not texts or any(not text.strip() or encodable_text(text) != text for text in texts):
        return None
    joined = "\n".join(encodable_text(text) for text in texts)
    if not joined or len(joined) > limit:
        return None
    if any(character != "\n" and not character.isprintable() for character in joined):
        return None
    return joined
