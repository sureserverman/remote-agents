"""Each vertical's declared limits words, by the names the tests used before ARCH-10.

The words were `application/limits_source.py`'s until each vertical declared its own switch
(Task 3.4 removed that module). Tests that check a surface draws the declared words read them
here, off the specs themselves. Whether the words are still those v0.84.2 showed is pinned
with literal text in `tests/unit/adapters/agents/test_declared_limits_words.py`, not here.
"""

from __future__ import annotations

from remote_agents.adapters.agents.claude.limits_source import LIMITS_SOURCE as _CLAUDE
from remote_agents.adapters.agents.cursor.limits_source import LIMITS_SOURCE as _CURSOR
from remote_agents.adapters.agents.opencode.limits_source import LIMITS_SOURCE as _OPENCODE
from remote_agents.application.provider_settings import next_choice

LIMITS_SOURCE_TITLE = _CLAUDE.title
LIMITS_SOURCE_LABELS = dict(_CLAUDE.labels)

CURSOR_LIMITS_SOURCE_TITLE = _CURSOR.title
CURSOR_LIMITS_SOURCE_LABELS = dict(_CURSOR.labels)
CURSOR_LIMITS_CONFIRM_QUESTION = _CURSOR.confirm_question
CURSOR_LIMITS_CONFIRM_LABEL = _CURSOR.confirm_label
CURSOR_LIMITS_ON = _CURSOR.confirm_value

OPENCODE_LIMITS_SOURCE_TITLE = _OPENCODE.title
OPENCODE_LIMITS_SOURCE_LABELS = dict(_OPENCODE.labels)
OPENCODE_LIMITS_CONFIRM_QUESTION = _OPENCODE.confirm_question
OPENCODE_LIMITS_CONFIRM_LABEL = _OPENCODE.confirm_label
OPENCODE_LIMITS_ON = _OPENCODE.confirm_value


def next_limits_source(current: str) -> str:
    return next_choice(_CLAUDE.cycle, current)


def next_cursor_limits_source(current: str) -> str:
    return next_choice(_CURSOR.cycle, current)


def next_opencode_limits_source(current: str) -> str:
    return next_choice(_OPENCODE.cycle, current)
