"""How full a Grok session's context is, read off the header Grok Build draws.

The first written row of a conversation is `<branch> <folder>   17k / 256k │ [Dashboard]`: the
tokens in use and the model's window, both Grok's own figures and both rounded by it. Measured
on 2.0.13 and 2.0.25 at 50 to 160 columns (`tests/fixtures/grok_migration/`). Where Grok has a
sidebar, at 140 columns and wider, the row is `[Sidebar] <branch> <folder>   17k / 256k` instead
(2.0.25, `wide_idle_183.txt`). The welcome screen and the plan card draw no figures.
"""

from __future__ import annotations

import re

from remote_agents.ports.agent_usage import ContextWindow

_TOKENS = r"\d+(?:\.\d+)?[kM]?"
_HEADER = re.compile(
    rf"\s*(?:\S.*\s)?(?P<used>{_TOKENS}) / (?P<limit>{_TOKENS}) │ \[Dashboard\]\s*"
)
_HEADER_WITH_SIDEBAR = re.compile(
    rf"\s*\[Sidebar\] (?:\S.*\s)?(?P<used>{_TOKENS}) / (?P<limit>{_TOKENS})\s*"
)
_SCALE = {"k": 1_000, "M": 1_000_000}


def header_context(screen: str) -> ContextWindow | None:
    """The header's figures, or None when the first written row does not state both in full."""
    first = next((line for line in screen.splitlines() if line.strip()), "")
    header = _HEADER.fullmatch(first) or _HEADER_WITH_SIDEBAR.fullmatch(first)
    if header is None:
        return None
    limit = _count(header["limit"])
    return ContextWindow(_count(header["used"]), limit) if limit else None


def _count(figure: str) -> int:
    scale = _SCALE.get(figure[-1])
    return round(float(figure)) if scale is None else round(float(figure[:-1]) * scale)
