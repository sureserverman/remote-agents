"""Answering the question an agent is waiting on, where its server can be asked.

An ask is a fact the agent publishes and then blocks on: a permission request, or a form. Some
agents expose only the pane (Claude, Codex), and the console answers those by pressing keys into
the pane it shows; the bot cannot, and does not try (DEC-047, DEC-099). An agent whose turns run
in a server this service owns can be asked and answered over that server instead, which is what
this port is: the pending ask for a session, and one answer to it.

The request's identifier never reaches this project's store. It is read at the moment the owner
answers and used once, so a button carries the session and not an id, and a stale press finds
nothing pending rather than answering something that moved.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from remote_agents.domain.models import SessionId


class PermissionAnswer(Enum):
    """What the owner decided about one permission request, in this project's words."""

    ONCE = "once"
    ALWAYS = "always"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class PendingPermission:
    """One permission request an agent is blocked on, as the surface needs to show it.

    **The resources are the full text, not a preview.** A surface that authorises an action has
    to show what it authorises; the 240-character line in a notification is a feed summary and
    is not that. A caller that cannot render them faithfully must offer the pane instead.
    """

    request_id: str
    """The provider's identifier for this request. Used once, never stored."""
    action: str | None
    """The class of thing being approved (`shell`, `edit`, ...), read as a plain token."""
    resources: tuple[str, ...]
    """Everything the request is about, in the provider's order, unabridged."""
    save: tuple[str, ...] = ()
    """The patterns an "always allow" would grant. Part of what the owner is agreeing to."""


@dataclass(frozen=True, slots=True)
class PendingForm:
    """One form an agent is blocked on, with the first question and its options."""

    form_id: str
    title: str
    question: str | None
    #: The field an answer settles, so a surface can build `{key: value}` without knowing the
    #: question's shape. None when the form's first field carries no key.
    field_key: str | None
    options: tuple[tuple[str, str], ...]
    """Each option as (value, label), in the provider's order: the value is what is sent."""


class AgentControl(Protocol):
    """One provider's asks, answerable without a pane."""

    async def working(self, session_id: SessionId) -> bool | None:
        """Whether this session has work running: True, False, or None when unknown.

        `False` is knowledge -- no work is running -- and `None` is the absence of an answer
        from a provider that has such a server. A provider with no server at all does not
        reach this port; its caller answers `False` because a pane-only turn ends with the
        pane. The caller is deciding whether to type, so `None` must be treated as "do not".
        """
        ...

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        """The request this session is blocked on, or None when it is not waiting on one."""
        ...

    async def answer_permission(
        self, session_id: SessionId, request_id: str, answer: PermissionAnswer
    ) -> bool:
        """Answer one request. False when the server refused or the request is gone."""
        ...

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        """The form this session is blocked on, or None."""
        ...

    async def answer_form(
        self, session_id: SessionId, form_id: str, answer: dict[str, str]
    ) -> bool:
        """Answer a form's fields by their keys. False when refused or gone."""
        ...

    async def cancel_form(self, session_id: SessionId, form_id: str) -> bool:
        """Settle a form without an answer, when the owner dismisses it."""
        ...
