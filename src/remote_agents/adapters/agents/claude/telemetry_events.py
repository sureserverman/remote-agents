"""What Claude's exported events say, in this project's words.

Measured on Claude Code 2.1.358 (`docs/acceptance-claude-telemetry.md`). An event also carries the
account's ids, and words: the provider's error text, a custom command's name. So each thing that is
read is named here, and nothing else of an event is looked at.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime

from remote_agents.ports.session_telemetry import AgentEvent

_TOOL_BEGINS, _TOOL_ENDS, _ANSWERED = "tool_decision", "tool_result", "api_request"
#: The rest is about plugins, skills and hooks, and says nothing of the agent's own work.
_WORK = frozenset(
    {
        _TOOL_BEGINS,
        _TOOL_ENDS,
        _ANSWERED,
        "user_prompt",
        "assistant_response",
        "api_error",
        "subagent_completed",
    }
)
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
#: Far past what one request can use, so that a made-up figure cannot spoil a total by much.
_MOST_TOKENS, _MOST_DOLLARS = 100_000_000, 10_000.0


def telemetry_event(name: str, at: datetime, said: Mapping[str, object]) -> AgentEvent | None:
    """One event, or None where it is not Claude at work."""
    if name not in _WORK:
        return None
    conversation = _text(said.get("session.id"))
    if name == _ANSWERED:
        # Cache reads are left out: every request reads the whole conversation again.
        new = _count(said.get("input_tokens")) + _count(said.get("cache_creation_tokens"))
        written = _count(said.get("output_tokens"))
        cost = _dollars(said.get("cost_usd"))
        return AgentEvent(name, at, conversation, tokens_in=new, tokens_out=written, cost_usd=cost)
    # A helper's calls come in the session's name, and can outlive its turn.
    if name not in (_TOOL_BEGINS, _TOOL_ENDS) or "agent_id" in said:
        return AgentEvent(name, at, conversation)
    tool, call = _text(said.get("tool_name")), _text(said.get("tool_use_id"))
    return AgentEvent(
        name,
        at,
        conversation,
        tool=tool if _TOOL_NAME.fullmatch(tool) else "",
        begins=call if name == _TOOL_BEGINS and said.get("decision") == "accept" else "",
        ends=call if name == _TOOL_ENDS else "",
    )


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _count(value: object) -> int:
    return value if type(value) is int and 0 <= value <= _MOST_TOKENS else 0


def _dollars(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value) if math.isfinite(value) and 0 <= value <= _MOST_DOLLARS else 0.0
