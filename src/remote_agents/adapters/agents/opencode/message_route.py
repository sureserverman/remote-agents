"""OpenCode's own way in for a message: a prompt posted to the server its session runs on.

Measured on 2.6.7 (`docs/acceptance-opencode-message-route.md`). The post touches no composer, so
a draft stays, and OpenCode holds a message that meets a running turn until that turn has ended.

**A prompt runs in the conversation it is posted to, seen or not.** The owner can leave the
conversation the session was launched on (`/new`, the session list), and neither the launch record
nor the conversation mark moves then. The pane's title does: it is `OC | <title>` of what the pane
shows.

**And under the agent and model the server holds, not the ones picked in the pane.** The pane tells
the server its choice only with a message typed there. Posted to a pane on Plan, a message ran as
Build, which may edit files.

So the route is ready only while the title is this conversation's and no other's, and the line
under the input names what the server holds. In every other case the message is pasted into what
the owner sees.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from typing import Any

from remote_agents.adapters.agents.opencode.api import SEARCH_LIMIT, OpenCodeApi
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.domain.models import SessionId
from remote_agents.ports.message_route import (
    MessageRouteContext,
    PaneRead,
    RouteState,
    RouteUnusable,
)
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

_TITLE_PREFIX = "OC | "
_CUT_MARK = "…"
_CUT_AT_LEAST = 20
"""A title past 40 characters is drawn as its first 37 and the mark. Counted in UTF-16 units
there, so fewer characters can be left here. A shorter one that ends in the mark is whole."""
_CHOICE = re.compile(r"^[ \t]*┃[ \t]+(?P<choice>\S[^\n]*)\n[ \t]*╹▀", re.MULTILINE)
"""The last line of the input box: `<agent> · <model> <provider>`, and ` · <variant>` when it is
not the default one. A side panel may stand to its right, after a gap."""
_COVERED = "input_covered"
_CHECK_BOUND = 6.0
"""Seconds everything before the post may take, well inside the chooser's bound on a send. Past
it, nothing was sent, and that must be said while it is still known."""


class OpenCodeMessageRoute:
    """One host's OpenCode sessions, each addressed through the server it already runs on."""

    words = "through its server"

    def __init__(
        self,
        control: OpenCodeControl | None,
        pane_title: PaneRead,
        pane_screen: PaneRead,
        *,
        check_bound: float = _CHECK_BOUND,
    ) -> None:
        self._control = control
        """None for a generation that runs no server."""
        self._pane_title = pane_title
        self._pane_screen = pane_screen
        self._check_bound = check_bound

    async def ready(self, session_id: SessionId) -> RouteState:
        target = None if self._control is None else await self._control.target(session_id)
        if target is None:
            return RouteState.unavailable("no_server")
        why = await self._why_not(session_id, *target)
        if why is None or why == _COVERED:
            # Most likely by a question, which is `send`'s to refuse.
            return RouteState.ready()
        return RouteState.unavailable(why)

    async def send(self, session_id: SessionId, text: str, *, token: str) -> PromptDelivery:
        try:
            async with asyncio.timeout(self._check_bound):
                checked = await self._checked(session_id)
        except RouteUnusable:
            raise
        except Exception as error:
            raise RouteUnusable("the checks before the post did not end") from error
        if isinstance(checked, PromptDelivery):
            return checked
        api, conversation = checked
        if await api.prompt(conversation, text, token=token):
            return PromptDelivery(PromptOutcome.SENT)
        return PromptDelivery(PromptOutcome.UNCONFIRMED, PromptReason.NOT_CONFIRMED)

    async def _checked(self, session_id: SessionId) -> PromptDelivery | tuple[OpenCodeApi, str]:
        """Where to post, or the refusal. The pane is compared last, right before the post: the
        owner may be at it."""
        target = None if self._control is None else await self._control.target(session_id)
        if self._control is None or target is None:
            raise RouteUnusable("no_server")
        # A state that cannot be read stops nothing: OpenCode itself holds a message that meets a
        # running turn or an open question.
        if await self._control.asking(session_id):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.DIALOG)
        if await self._control.working(session_id):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        why = await self._why_not(session_id, *target)
        if why is not None:
            raise RouteUnusable(why)
        return target

    async def _why_not(
        self, session_id: SessionId, api: OpenCodeApi, conversation: str
    ) -> str | None:
        """Why a prompt posted now would not be the one the pane would send, or None."""
        status, held = await api.session(conversation)
        if status == 404:
            # OpenCode creates the conversation at its first prompt.
            return "no_conversation"
        if status != 200:
            return "no_answer"
        choice = await _held_choice(api, held)
        shown, title = await self._pane_title(session_id), held.get("title")
        if not isinstance(title, str) or not _shows(shown, title):
            return "another_conversation"
        if not await _only_match(api, conversation, title, shown):
            return "ambiguous_title"
        drawn = _drawn_choice(await self._pane_screen(session_id))
        if drawn is None:
            return _COVERED
        return None if drawn == choice else "another_choice"


def message_route(context: MessageRouteContext) -> OpenCodeMessageRoute:
    servers = context.servers.get("opencode")
    control = None if servers is None else OpenCodeControl(servers, context.activity_directory)
    return OpenCodeMessageRoute(control, context.pane_title, context.pane_screen)


async def _held_choice(api: OpenCodeApi, held: Mapping[str, Any]) -> str | None:
    """The line the pane draws for the agent and model the server holds, or None when any part of
    it has no name."""
    model, location = held.get("model"), held.get("location")
    if not isinstance(model, Mapping) or not isinstance(location, Mapping):
        return None
    folder, provider_id = location.get("directory"), model.get("providerID")
    if not isinstance(folder, str):
        return None
    agents, models, providers = await asyncio.gather(
        *(api.named(kind, folder) for kind in ("agent", "model", "provider"))
    )
    agent = _name(agents, id=held.get("agent"))
    name = _name(models, id=model.get("id"), providerID=provider_id)
    provider = _name(providers, id=provider_id)
    if agent is None or name is None or provider is None:
        return None
    variant = model.get("variant")
    chosen = f" · {variant}" if variant and variant != "default" else ""
    return _flat(f"{agent} · {name} {provider}{chosen}").casefold()


def _name(rows: Sequence[Mapping[str, Any]], **identity: object) -> str | None:
    for row in rows:
        if all(row.get(key) == value for key, value in identity.items()):
            name = row.get("name")
            return name if isinstance(name, str) and name else None
    return None


def _drawn_choice(screen: str) -> str | None:
    """The agent and model the pane would send with, off the input box: the last box drawn. The
    pane capitalises an agent's name, so the case says nothing."""
    boxes = _CHOICE.findall(screen)
    return _flat(re.split(r"\s{3,}", boxes[-1])[0]).casefold() if boxes else None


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
