"""`MessageRoute`: an agent's own way in for a message, declared on its descriptor.

The port says what every route answers; the registry builds the declared ones and leaves an
agent that declares none out, so a caller's `in` is the whole question.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import message_routes, provider_descriptors
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import (
    MessageRoute,
    MessageRouteContext,
    RouteState,
    RouteStatus,
)
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome


class _Route:
    words = "through its test door"
    steers = False

    def __init__(self, context: MessageRouteContext) -> None:
        self.context = context

    async def ready(self, session_id: SessionId) -> RouteState:
        del session_id
        return RouteState.ready()

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        del session_id, text, token
        return PromptDelivery(PromptOutcome.SENT)

    async def steer(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        del session_id, text, token
        raise AssertionError("this route steers nothing")


def _context(tmp_path: Path) -> MessageRouteContext:
    async def no_conversation(session_id: SessionId):
        del session_id
        raise AssertionError("building a route asks nothing")

    return MessageRouteContext(
        activity_directory=tmp_path,
        present_conversation=no_conversation,
        servers={},
        pane_title=no_conversation,
        pane_screen=no_conversation,
    )


def test_a_ready_route_carries_no_reason() -> None:
    state = RouteState.ready()

    assert state.status is RouteStatus.READY
    assert state.is_ready
    assert state.reason is None


def test_an_unavailable_route_says_why() -> None:
    state = RouteState.unavailable("no_server")

    assert state.status is RouteStatus.UNAVAILABLE
    assert not state.is_ready
    assert state.reason == "no_server"


@pytest.mark.parametrize(
    ("status", "reason"), [(RouteStatus.READY, "no_server"), (RouteStatus.UNAVAILABLE, None)]
)
def test_a_state_and_its_reason_agree(status: RouteStatus, reason: str | None) -> None:
    with pytest.raises(ValueError):
        RouteState(status, reason)


def test_the_registry_builds_a_declared_route_with_the_context(tmp_path: Path) -> None:
    first, second, *_ = provider_descriptors()
    context = _context(tmp_path)

    routes = message_routes(
        context, (replace(first, message_route=_Route), replace(second, message_route=None))
    )

    assert set(routes) == {first.profile_id}
    route: MessageRoute = routes[first.profile_id]
    assert route.words == "through its test door"
    assert route.context is context  # type: ignore[attr-defined]


def test_the_registry_holds_exactly_the_agents_that_declare_a_route(tmp_path: Path) -> None:
    built = provider_descriptors()
    routes = message_routes(_context(tmp_path), built)

    assert {type(route.steers) for route in routes.values()} == {bool}
    assert set(message_routes(_context(tmp_path), built)) == {
        descriptor.profile_id for descriptor in built if descriptor.message_route is not None
    }
