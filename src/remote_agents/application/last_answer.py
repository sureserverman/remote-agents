"""Show an agent's last answer to the owner who asked for it, and keep none of it.

The reader is the agent's own (`ProviderDescriptor.last_answer`), and it alone decides which
conversation is the session's. This adds what is the same for every agent: only a running session
is read, for a bounded time, and the text is cut to the surface's bounds and made safe to draw.
Nothing here stores the text, or logs it: a failure is logged by its kind alone.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from remote_agents.application.captures import render_capture
from remote_agents.domain.models import ProfileId, SessionId, SessionState
from remote_agents.ports.last_answer import AnswerState, LastAnswerReader
from remote_agents.ports.session_store import SessionStore
from remote_agents.ports.terminal_text import encodable_text

_LOG = logging.getLogger(__name__)

READ_BOUND = 5.0
"""Seconds an agent has to answer: the owner waits for it."""

LAST_ANSWER_LABEL = "Last answer"

READ_FROM_SCREEN = "This agent's answer is read from its screen"

_SENTENCES = {
    AnswerState.NONE: "There is no answer yet.",
    AnswerState.UNREACHABLE: "The agent could not be reached, so its last answer was not read.",
    AnswerState.UNPROVEN: (
        "It is not certain which conversation this session shows, so no answer was read."
    ),
}


def last_answer_offered(state: SessionState) -> bool:
    """Whether a surface offers it: on a running session, whichever its agent is."""
    return state is SessionState.RUNNING


def no_answer_sentence(state: AnswerState) -> str:
    """Why there is no answer to show."""
    return _SENTENCES[state]


@dataclass(frozen=True, slots=True)
class ShownAnswer:
    """What a surface draws. `truncated` says that the beginning of a longer answer is left out."""

    state: AnswerState
    text: str = field(default="", repr=False)
    truncated: bool = False


_WORDLESS = ShownAnswer(AnswerState.NONE)


class LastAnswers:
    def __init__(
        self,
        store: SessionStore,
        readers: Mapping[ProfileId, LastAnswerReader],
        *,
        bound: float = READ_BOUND,
    ) -> None:
        self._store = store
        self._readers = dict(readers)
        self._bound = bound

    def reads(self, profile_id: ProfileId) -> bool:
        """Whether this agent can be asked for its last answer."""
        return profile_id in self._readers

    async def read(self, session_id: SessionId, *, max_lines: int, max_bytes: int) -> ShownAnswer:
        """The last answer within the caller's bounds, its end kept, or why there is none."""
        record = await self._store.get(session_id)
        if record is None or record.state is not SessionState.RUNNING:
            return ShownAnswer(AnswerState.UNPROVEN)
        reader = self._readers.get(record.profile_id)
        if reader is None:
            return ShownAnswer(AnswerState.UNPROVEN)
        try:
            async with asyncio.timeout(self._bound):
                answer = await reader.read(session_id)
        except Exception as error:
            # Its kind alone: what it says may hold the answer.
            _LOG.warning("reading %s's last answer failed: %s", session_id, type(error).__name__)
            return ShownAnswer(AnswerState.UNREACHABLE)
        if answer.state is not AnswerState.ANSWERED:
            return ShownAnswer(answer.state)
        raw, truncated = _ending(answer.text, max_lines, max_bytes)
        text = render_capture(raw, max_lines=max_lines, max_bytes=max_bytes).text
        return ShownAnswer(AnswerState.ANSWERED, text, truncated) if text else _WORDLESS


def _ending(text: str, max_lines: int, max_bytes: int) -> tuple[bytes, bool]:
    """The last of `text` that the bounds allow, and whether more came before it. `render_capture`
    keeps the beginning, which of an answer is the part to lose."""
    lines = encodable_text(text).replace("\x00", "").rstrip().splitlines()
    whole = "\n".join(lines).encode()
    kept = "\n".join(lines[-max_lines:]).encode()[-max_bytes:]
    # The cut may be inside a letter, and only the first one can be.
    return kept.decode(errors="ignore").encode(), len(kept) < len(whole)
