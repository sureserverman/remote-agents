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

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Protocol

from remote_agents.domain.models import SessionId
from remote_agents.ports.terminal import PromptDelivery, PromptOutcome, PromptReason

_LOG = logging.getLogger(__name__)

TurnRunning = Callable[[SessionId], Awaitable[bool | None]]
"""Whether a session's provider says a turn runs: `AgentControl.working` by session, answering
False for a provider with no control (`SessionService.working`)."""


async def says_running(turn_running: TurnRunning | None, session_id: SessionId) -> bool:
    """True only when the provider's own control answered that a turn runs (BL-166).

    Asked before an unattended path types into a screen that reads idle: OpenCode's footer
    spinner is its only busy sign on screen, and a server that says a turn runs outweighs it.
    Anything short of that answer -- no control, unknown, a raise -- leaves the screen to
    decide, as before: the screen's own checks still refuse what they always refused.
    """
    if turn_running is None:
        return False
    try:
        return await turn_running(session_id) is True
    except Exception:
        _LOG.exception("could not ask whether a turn runs on %s; the screen decides", session_id)
        return False


def guarded_send(
    send: Callable[[SessionId, str], Awaitable[PromptDelivery]],
    turn_running: TurnRunning | None,
    idle: Callable[[SessionId], Awaitable[bool]] | None = None,
) -> Callable[[SessionId, str], Awaitable[PromptDelivery]]:
    """`send`, refused as BUSY while the provider says a turn runs (`says_running`).

    For an unattended path with no wait of its own: what it does with a busy screen it then
    does with a busy server. With `idle`, the screen is read first and the server is asked only
    when the screen would take the text: a dialog, a gone pane or a busy screen keeps its own,
    more specific refusal (a server says "running" while an answer is pending, too)."""

    async def send_unless_running(session_id: SessionId, text: str) -> PromptDelivery:
        if await _screen_would_type(idle, session_id) and await says_running(
            turn_running, session_id
        ):
            return PromptDelivery(PromptOutcome.REFUSED, PromptReason.BUSY)
        return await send(session_id, text)

    return send_unless_running


async def _screen_would_type(
    idle: Callable[[SessionId], Awaitable[bool]] | None, session_id: SessionId
) -> bool:
    """Whether the screen reads idle; True with no reader. A read that raises is not idle: the
    send's own check then refuses with its reason."""
    if idle is None:
        return True
    try:
        return await idle(session_id)
    except Exception:
        _LOG.exception("could not read whether %s's screen is idle", session_id)
        return False


class PermissionAnswer(Enum):
    """What the owner decided about one permission request, in this project's words."""

    ONCE = "once"
    ALWAYS = "always"
    REJECT = "reject"


class TouchKind(Enum):
    """What an approval lets an agent do to one thing it names."""

    ADD = "add"
    CHANGE = "change"
    DELETE = "delete"
    MOVE = "move"
    READ = "read"
    WRITE = "write"
    NETWORK = "network"


@dataclass(frozen=True, slots=True)
class Touch:
    """One thing a request names that is no command: a file it edits, or an access it wants."""

    kind: TouchKind
    path: str | None = None
    """From the session's folder when it ends in there on the disk, else whole."""
    moved_to: str | None = None
    outside: bool = False
    """`path` or `moved_to` is not in the session's folder."""
    replaces: bool = False
    """A new or moved file takes the place of one that is there."""
    added: int = 0
    removed: int = 0
    """Lines of the edit."""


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
    touches: tuple[Touch, ...] = field(default=(), kw_only=True)
    """What it edits or wants access to, all of it, where the provider names these apart."""
    save: tuple[str, ...] = ()
    generation: str = field(default="", repr=False)
    payload_digest: str = field(default="", repr=False)
    """The patterns an "always allow" would grant. Part of what the owner is agreeing to."""
    asker: str | None = None
    """For a helper agent's question, its asker's name: a digest, never the agent id."""


@dataclass(frozen=True, slots=True)
class FormOption:
    """One choice: the value that is sent and the words the owner reads.

    They are separate on purpose. A surface renders `label` and submits `value`; conflating
    them would send display text as an answer, which the measured provider shape allows and
    which a later form could silently depend on.

    `description` is the provider's own second sentence about the choice, already reduced to
    one bounded line. It is shown beside the label where a surface has the room and is never
    part of what is sent: a description that changed is still the same value.
    """

    value: str
    label: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class FormField:
    """One field of a form, as the provider declared it."""

    key: str
    type: str
    title: str | None = None
    description: str | None = None
    options: tuple[FormOption, ...] = ()
    multiple: bool = False
    custom: bool = False
    """Whether this field accepts a value the owner types, beyond its options."""
    whole: bool = True
    """Whether the words above are all the provider sent. False where some were cut or cannot be
    seen, so a surface that answers in one press leaves the question to the session's page."""


@dataclass(frozen=True, slots=True)
class PendingForm:
    """One form an agent is blocked on, every field of it.

    **All fields, not the first.** A form is one answer to one question, and a surface that
    shows only field 0 and calls the result "answered" has decided something the owner never
    saw. `question`, `field_key` and `options` remain for a surface that has a single-field
    screen; they are the first field's, never a substitute for the rest.
    """

    form_id: str
    title: str
    fields: tuple[FormField, ...]
    generation: str = field(default="", repr=False)
    payload_digest: str = field(default="", repr=False)

    @property
    def first(self) -> FormField | None:
        return self.fields[0] if self.fields else None

    @property
    def field_key(self) -> str | None:
        first = self.first
        return None if first is None else first.key

    @property
    def question(self) -> str | None:
        first = self.first
        if first is None:
            return None
        return first.description or first.title

    @property
    def options(self) -> tuple[tuple[str, str], ...]:
        first = self.first
        return () if first is None else tuple((o.value, o.label) for o in first.options)


@dataclass(frozen=True, slots=True)
class QueuedItem:
    """One prompt the provider is holding for this conversation.

    Measured on 2.5.1 through `GET /api/session/{id}/inbox`: a user item carries its own
    `id`, its `payload.text` and a `delivery` of `queue` (waits for the turn to end) or
    `steer` (delivered before the next model call). The other inbox kinds — synthetic,
    compaction, move — are the agent's internal entries and are not surfaced.
    """

    item_id: str
    delivery: str
    text: str


class AgentControl(Protocol):
    """One provider's asks, answerable without a pane."""

    interrupts_subagents: bool
    """Whether this control declares `interrupt_all` (DEC-122).

    A control without the declaration is never asked for its family; absence is declared, never
    guessed from the presence of a method.
    """

    async def working(self, session_id: SessionId) -> bool | None:
        """Whether this session has work running: True, False, or None when unknown.

        `False` is knowledge -- no work is running -- and `None` is the absence of an answer
        from a provider that has such a server. A provider with no server at all does not
        reach this port; its caller answers `False` because a pane-only turn ends with the
        pane. The caller is deciding whether to type, so `None` must be treated as "do not".
        """
        ...

    async def at_work(self, session_id: SessionId) -> bool | None:
        """Whether anything of this session runs, its subagents included. None when unknown.

        `working` is about the session's own turn, which can be over while a subagent works on.
        This one is for a caller about to take the session's server away.
        """
        ...

    async def family_at_work(self, session_id: SessionId) -> tuple[str, ...] | None:
        """The same family as `at_work`, naming the conversations working now, or None.

        An empty tuple is known idle; None is unknown. A surface binds an Interrupt all press
        to the family it drew, so it passes this back as `expected` and a different family is
        refused rather than interrupted.
        """
        ...

    async def asking(self, session_id: SessionId) -> bool | None:
        """Whether a request waits that this session's pane may be showing. None when unknown.

        `pending_permission` and `pending_form` answer None both for "nothing" and for "could
        not be read". This one keeps them apart, for a caller about to call a pane stuck.
        """
        ...

    async def pending_permission(self, session_id: SessionId) -> PendingPermission | None:
        """The request this session is blocked on, or None when it is not waiting on one."""
        ...

    async def answer_permission(
        self,
        session_id: SessionId,
        request_id: str,
        answer: PermissionAnswer,
        *,
        expected: PendingPermission,
    ) -> bool:
        """Answer one request. False when the server refused or the request is gone."""
        ...

    async def pending_form(self, session_id: SessionId) -> PendingForm | None:
        """The form this session is blocked on, or None."""
        ...

    async def turn_started_at(self, session_id: SessionId) -> datetime | None:
        """When the turn this session is running started, or None when nothing says.

        The provider has no turn identifier on its API, so the turn's own marker is what an
        interrupt can be bound to: a control drawn for turn A must not stop turn B that began
        after A finished (DEC-191). None means the provider keeps no such record, and a
        surface then offers no interrupt rather than one it cannot aim.
        """
        ...

    async def interrupt(self, session_id: SessionId) -> bool:
        """Stop the turn that is running now, keeping the session, the pane and its draft.

        True only when the provider *confirmed* it. A refusal, a timeout or a server that
        could not be reached is False: the caller says the interrupt was not confirmed rather
        than inferring success from the absence of an error.

        This is not a stop. Nothing about the session record changes, the pane stays
        attachable and an unsent draft stays where the owner left it.
        """
        ...

    async def interrupt_all(self, session_id: SessionId) -> int | None:
        """End this session's turn and every subagent of it, and return how many it ended.

        Only called on a control that declares `interrupts_subagents`. None when the family
        could not be read or its end was not confirmed; 0 when nothing was running.
        """
        ...

    async def queued(self, session_id: SessionId) -> tuple[QueuedItem, ...] | None:
        """The prompts this provider is holding for the conversation, in its own order.

        `()` is knowledge: the provider answered and nothing is waiting. `None` is the absence
        of an answer — no such queue on this provider, or a server that could not be read — and
        a surface that showed it as empty would be inventing a fact.
        """
        ...

    async def cancel_queued(self, session_id: SessionId, item_id: str) -> bool | None:
        """Remove one held prompt. False for a refusal and None for an unreliable reply.

        A provider that cannot distinguish a successful cancel from a no-op on an already
        delivered item leaves `affirmative_cancellation` false; callers then report `uncertain`
        and withhold automatic replacement.
        """
        ...

    async def enqueue(self, session_id: SessionId, text: str, *, token: str, delivery: str) -> bool:
        """Hold `text` in the provider's queue, addressed by the caller's own token.

        `token` is an idempotency key: the measured route returns the original item rather
        than adding a second one when the same id is sent twice. **The provider's identifier
        shape is the adapter's business**, not the caller's — 2.5.1 requires `msg_` and
        answers 400 otherwise — so a caller supplies a token and the adapter composes it.
        """
        ...

    async def answer_form(
        self,
        session_id: SessionId,
        form_id: str,
        answer: dict[str, str],
        *,
        expected: PendingForm,
    ) -> bool:
        """Answer a form's fields by their keys. False when refused or gone."""
        ...

    async def cancel_form(
        self, session_id: SessionId, form_id: str, *, expected: PendingForm
    ) -> bool:
        """Settle a form without an answer, when the owner dismisses it."""
        ...
