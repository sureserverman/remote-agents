"""A session on a shared server that takes its messages by a route, as `serve` wires one: the real
chooser over the real permission pass. What a sender does is seen from the agent's side."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.permission_apply import PermissionApplyPass
from remote_agents.domain.models import ProfileId, SessionId, SessionRecord
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.message_route import RouteState
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, TerminalObservation
from remote_agents.ports.turn_interrupt import CONVERSATION_PENDING, ConversationResolution

from .test_permission_apply import THREAD, FakeBindings, FakeServer


class _Route:
    words = "through its test door"

    def __init__(self, sessions: RoutedSessions) -> None:
        self._sessions = sessions

    async def ready(self, session_id: SessionId) -> RouteState:
        del session_id
        return RouteState.ready()

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        del token
        state = self._sessions.bindings.states.get(session_id)
        applied = None if state is None else state.applied
        self._sessions.received.append((text, self._sessions.bound, applied))
        return PromptDelivery(PromptOutcome.SENT)


class RoutedSessions:
    """`ready` and `delivery` are what a pass that types by itself is handed.

    The route is ready from the start, so only a sender's own wait keeps a message back."""

    def __init__(
        self, profile: ProfileId, sessions: Callable[[], Sequence[SessionRecord]], sleep
    ) -> None:
        self.server, self.bindings = FakeServer(), FakeBindings()
        self.received: list[tuple[str, bool, PermissionPreset | None]] = []
        """Each message that reached the agent: its text, whether the pane had said which
        conversation it shows, and the preset in force."""
        self.pasted: list[str] = []
        self.bound = False
        self._profile, self._sessions = profile, sessions
        self.ready = PermissionApplyPass(
            self.bindings,
            sessions=self._owed,
            appliers={str(profile): self.server},
            resolve_conversation=self._resolve,
            bound=self._wait_bound,
            sleep=sleep,
        ).wait_ready
        self.delivery = MessageDelivery(self, {profile: _Route(self)})  # type: ignore[arg-type]

    async def _owed(self) -> Sequence[SessionRecord]:
        records = self._sessions()
        for record in records:
            if record.session_id not in self.bindings.states:
                self.bindings.pending(record.session_id, PermissionPreset.ASK)
        return records

    async def _resolve(self, session_id: SessionId) -> ConversationResolution:
        del session_id
        if self.bound:
            return ConversationResolution(thread=THREAD)
        return ConversationResolution(pending=CONVERSATION_PENDING)

    async def _wait_bound(self, session_id: SessionId, profile: ProfileId, *, tell: bool) -> bool:
        del session_id, profile, tell
        self.bound = True
        return True

    # What the chooser asks of the pane.

    async def inspect(self, session_id: SessionId) -> TerminalObservation:
        return TerminalObservation(session_id, True, False, profile_id=self._profile)

    async def send_prompt(self, session_id: SessionId, text: str) -> PromptDelivery:
        del session_id
        self.pasted.append(text)
        return PromptDelivery(PromptOutcome.SENT)
