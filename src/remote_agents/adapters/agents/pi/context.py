"""How full a Pi session's context is, read off the footer Pi draws.

Under the box stand the folder and then the figures, `↑1.2k ↓80 1.0%/128k (auto)   a-model`: the
share of the model's window in use, and that window, both Pi's own and both rounded by it. Measured
on 0.85.1 at 100, 50 and 40 columns (`docs/acceptance-pi-screens.md` § Footer). A row that is too
long is cut at its end, sometimes inside the window, `51.1%/12...`: that one is not read. Nor is
the `?` Pi draws after `/compact`, until its next answer.
"""

from __future__ import annotations

import re

from remote_agents.adapters.agents.pi.screens import BOX_END
from remote_agents.ports.agent_usage import ContextWindow

#: Tokens in, out, from the cache and to it, the cache's hit rate, and the price.
_AMOUNTS = r"(?:(?:[↑↓RW]\d+(?:\.\d)?[kM]?|CH\d+\.\d%|\$\d+\.\d{3}(?: \(sub\))?) )*"
_FIGURES = re.compile(
    rf"{_AMOUNTS}(?P<percent>\d+\.\d)%/(?P<window>\d+(?:\.\d)?)(?P<scale>[kM]?)(?= |$)"
)
_SCALE = {"": 1, "k": 1_000, "M": 1_000_000}
#: An extension may add up to this many rows under the figures.
_ROWS_UNDER = 3


def footer_context(screen: str) -> ContextWindow | None:
    """The footer's figures, or None when it does not state both in full.

    Only the row right under the folder's counts, and only the first folder's under the box: an
    answer, a draft, an extension's rows and its status line can each hold such a figure.
    """
    rows = [row.rstrip() for row in screen.splitlines() if row.strip()]
    ends = [index for index, row in enumerate(rows) if re.fullmatch(BOX_END, row)]
    if not ends:
        return None
    under = rows[ends[-1] + 1 :]
    # The list a typed `/` opens, and an extension's rows: each starts with a blank or the mark.
    while under and under[0].startswith((" ", "→")):
        under.pop(0)
    if not 2 <= len(under) <= 2 + _ROWS_UNDER or not under[0].startswith(("~", "/")):
        return None
    figures = _FIGURES.match(under[1])
    if figures is None:
        return None
    window = round(float(figures["window"]) * _SCALE[figures["scale"]])
    return (
        ContextWindow(round(float(figures["percent"]) * window / 100), window) if window else None
    )
