"""How full an Antigravity session's context is, read off the box it draws.

The lower rule of the prompt box ends in ` ctx 5% ──`, which the launch asks for: Antigravity's own
share, in whole percent, with no count of tokens and no size of the window. Measured on 1.6.3
(`docs/acceptance-agy-screens.md` § Context mark). A card, the trust question and a page of
Antigravity's own take the box's place or its keys, and then nothing is read.
"""

from __future__ import annotations

import re

from remote_agents.adapters.agents.agy.screens import MARKED_BOX
from remote_agents.ports.agent_usage import ContextWindow

_BOX = re.compile(MARKED_BOX, re.MULTILINE)


def divider_context(screen: str) -> ContextWindow | None:
    """The mark on the box at the bottom of the pane, or None when no box with one is there."""
    box = _BOX.search("\n".join(row.rstrip() for row in screen.splitlines()).rstrip("\n"))
    if box is None or len(box["percent"]) > 3 or int(box["percent"]) > 100:
        return None
    return ContextWindow(None, reported_percent=float(box["percent"]))
