"""OpenCode's own way in for a message: a prompt posted to the server its session runs on.

Measured on 2.6.7 (`docs/acceptance-opencode-message-route.md`). The post touches no composer, so
a draft stays, and OpenCode holds a message that meets a running turn until that turn has ended.

**A prompt runs in the conversation it is posted to, seen or not.** The owner can leave the
conversation the session was launched on (`/new`, the session list), and neither the launch record
nor the conversation mark moves then. The pane's title does: it is `OC | <title>` of what the pane
shows. So the route is ready only while that title is this conversation's and no other's, and in
every other case the message is pasted into what the owner sees.
"""

from __future__ import annotations

from remote_agents.adapters.agents.opencode.api import SEARCH_LIMIT, OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import MessageRouteContext, PaneTitle, RouteState
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

_TITLE_PREFIX = "OC | "
_CUT_MARK = "…"
_CUT_AT_LEAST = 20
"""A title past 40 characters is drawn as its first 37 and the mark. Counted in UTF-16 units
there, so fewer characters can be left here. A shorter one that ends in the mark is whole."""


class OpenCodeMessageRoute:
    """One host's OpenCode sessions, each addressed through the server it already runs on."""

    words = "through its server"

    def __init__(self, control: OpenCodeControl | None, pane_title: PaneTitle) -> None:
        self._control = control
        """None for a generation that runs no server."""
        self._pane_title = pane_title

    async def ready(self, session_id: SessionId) -> RouteState:
        target = None if self._control is None else await self._control.target(session_id)
        if target is None:
            return RouteState.unavailable("no_server")
        api, conversation = target
        status, title = await api.title(conversation)
        if status == 404:
            # OpenCode creates the conversation at its first prompt.
            return RouteState.unavailable("no_conversation")
        if status != 200:
            return RouteState.unavailable("no_answer")
        shown = await self._pane_title(session_id)
        if title is None or not _shows(shown, title):
            return RouteState.unavailable("another_conversation")
        if not await _only_match(api, conversation, title, shown):
            return RouteState.unavailable("ambiguous_title")
        return RouteState.ready()

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        target = None if self._control is None else await self._control.target(session_id)
        if self._control is None or target is None:
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.NOT_RUNNING)
        # A state that cannot be read stops nothing: OpenCode itself holds a message that meets a
        # running turn or an open question.
        if await self._control.asking(session_id):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
        if await self._control.working(session_id):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        api, conversation = target
        if await api.prompt(conversation, text, token=token):
            return PromptDelivery(PromptOutcome.SENT)
        return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)


def message_route(context: MessageRouteContext) -> OpenCodeMessageRoute:
    servers = context.servers.get("opencode")
    control = None if servers is None else OpenCodeControl(servers, context.activity_directory)
    return OpenCodeMessageRoute(control, context.pane_title)


async def _only_match(api: OpenCodeApi, conversation: str, title: str, shown: str) -> bool:
    """Whether the pane's title can be no other conversation's. A search that does not find this
    one, or that may have more to show, answers nothing."""
    found = await api.titled(title[:_CUT_AT_LEAST])
    if found is None or len(found) >= SEARCH_LIMIT:
        return False
    return [each for each, other in found if other and _shows(shown, other)] == [conversation]


def _shows(shown: str, title: str) -> bool:
    """Whether a pane titled `shown` shows a conversation titled `title`."""
    if not shown.startswith(_TITLE_PREFIX):
        return False
    drawn, whole = _flat(shown.removeprefix(_TITLE_PREFIX)), _flat(title)
    if drawn == whole:
        return True
    cut = len(drawn) > _CUT_AT_LEAST and drawn.endswith(_CUT_MARK)
    return cut and whole.startswith(drawn.removesuffix(_CUT_MARK).rstrip())


def _flat(text: str) -> str:
    """A title as a terminal draws it: a tab or a line break is a space."""
    return " ".join(text.split())
