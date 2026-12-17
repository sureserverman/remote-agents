"""The provider's own queue: listed, cancelled and replaced without inventing a prompt.

Two queues exist for one session and they are not the same queue:

* **The local deferred message** — this project's own row, newest-wins, delivered by
  `PromptRelay` after the session's next finished turn (`application/prompt_relay.py`).
* **The provider's inbox** — items the agent itself holds, measured on 2.5.1 as
  `GET /api/session/{id}/inbox` → `{id, sessionID, time, type, payload:{text}, delivery}`, with
  `delivery` either `queue` (waits for the turn to end) or `steer` (delivered before the next
  model call).

A surface shows them **separately and labelled**, because they are owned by different things
and cancelled by different routes. Nothing here mirrors a prompt into both: the relay queues
only when the pane refused the send, and a provider enqueue is only ever an explicit
replacement of a provider item the owner just removed.

**A cancel settles only an item this surface observed.** The item's identity, its delivery
and its text are fixed when the row is drawn, re-read when the press arrives, and the delete
is issued only if all three still match. A queued item is also the one thing that can be
delivered between the two reads -- the agent can take it at the end of its turn -- so "it is
gone" is a normal outcome and is reported as the item having already gone, never as a
cancellation.

**A replacement is two steps and reports both.** The provider has no atomic replace: the old
item is removed, then the new one is enqueued. Removal is confirmed by re-reading before
anything is sent, the enqueue happens exactly once, and a partial result says which half
happened. The replacement text is never dropped silently: the caller keeps it.

Only `queue` items are replaced. Enqueueing with `steer` would deliver the text into the
running turn, which is a different act from waiting behind it and one this project has not
qualified.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from remote_agents.ports.prompt_rules import prompt_text, text_refusal
from remote_agents.ports.terminal import PromptReason

#: The provider's word for an item that waits behind the running work.
QUEUE_DELIVERY = "queue"

#: The provider's word for an item delivered before the next model call.
STEER_DELIVERY = "steer"


@dataclass(frozen=True, slots=True)
class QueueEntry:
    """One item the provider is holding, as a surface needs to show and bind it.

    `text` is the whole message, not a preview: the cancel and the replacement are checked
    against it at press time, so a truncated copy would authorise the wrong item. A surface
    that cannot show it faithfully shows less of it and still binds the whole.
    """

    item_id: str
    delivery: str
    text: str

    @property
    def replaceable(self) -> bool:
        """Whether this item may be replaced: only one that waits behind the turn."""
        return self.delivery == QUEUE_DELIVERY


class QueueMutation(StrEnum):
    """What came of one cancel or replacement."""

    CANCELLED = "cancelled"
    REPLACED = "replaced"
    GONE = "gone"
    """The item had already been delivered, cancelled or replaced."""
    CHANGED = "changed"
    """The item is still there but is not the one that was shown."""
    UNKNOWN = "unknown"
    """The inbox could not be read, so nothing was sent."""
    UNAVAILABLE = "unavailable"
    """This provider has no queue this project can manage."""
    NOT_ATTEMPTED = "not-attempted"
    """The removal was refused or not confirmed, so no replacement was enqueued."""
    UNCERTAIN = "uncertain"
    """The provider cannot prove a cancellation rather than a delivery; nothing new was sent."""
    REMOVED_NOT_REPLACED = "removed-not-replaced"
    """The old item went and the new one was refused: the replacement was not sent."""
    REFUSED = "refused"
    """The replacement text broke a send rule; nothing was removed."""


@dataclass(frozen=True, slots=True)
class QueueReceipt:
    """One mutation's outcome, and the reason when there is one to name."""

    mutation: QueueMutation
    reason: str | None = None


_SENTENCES = {
    QueueMutation.CANCELLED: "Cancelled that queued message.",
    QueueMutation.REPLACED: "Replaced the queued message.",
    QueueMutation.GONE: "That message had already gone — it was delivered or cancelled.",
    QueueMutation.CHANGED: (
        "The queued message changed since this was shown. Nothing was sent. Refresh the session."
    ),
    QueueMutation.UNKNOWN: "The queue could not be read. Nothing was sent.",
    QueueMutation.UNAVAILABLE: "This session's agent keeps no queue this surface can manage.",
    QueueMutation.NOT_ATTEMPTED: "The old message was not removed. Nothing was sent.",
    QueueMutation.UNCERTAIN: (
        "The queued message's fate could not be confirmed: it may still be waiting or may "
        "already have been delivered."
    ),
    QueueMutation.REMOVED_NOT_REPLACED: (
        "The old message was removed, but the replacement was not sent."
    ),
    QueueMutation.REFUSED: "That replacement was not sent.",
}


_REFUSAL_WORDS = {
    PromptReason.EMPTY: "there was nothing to send",
    PromptReason.SHELL: "a message starting with ! would run as a shell command",
}

COMMAND_REFUSAL = (
    "a / line would reach the agent as a command, and running commands from here is not "
    "qualified — type it in the pane instead"
)
"""Why a `/` line is refused on the provider's prompt route (Task 3.5, not qualified).

The guarded paste refuses a `/` command when the agent declares no command menu (DEC-099,
`PromptReason.MENU`), but an enqueue is not a paste: the text arrives as a prompt in the
agent's turn, past the composer's menu check. OpenCode 2.5.1 publishes
`POST /api/session/{id}/command` with `{name, text}` and `GET /api/command` for discovery, and
the repair plan requires those to be measured before any surface routes one. Nothing has been
measured, so nothing is routed: a line beginning with `/` is refused here rather than sent as
a prompt whose meaning depends on a menu nobody read.
"""


def replacement_refusal(text: str) -> str | None:
    """Why this text may not be held as a replacement, in words, or None when it may.

    The same rules the relay applies before pasting (`text_refusal`), for the same reason: a
    message that could never be typed should be refused while the owner is still looking at
    what they wrote, not held in a queue and delivered hours later. Only the text's own rules
    apply — an enqueue does not paste into a composer, so the composer-specific refusals do
    not.

    **A `/` line is refused as well, and that is this route's own rule.** The paste guard
    refuses one only when the agent declares no command menu; here the text is delivered as a
    prompt, past that guard, so the answer cannot depend on which composer the agent has. Until
    the provider's command route is measured, a slash line is not sent from here.
    """
    reason = text_refusal(text)
    if reason is not None:
        return _REFUSAL_WORDS.get(reason, "the message cannot be sent")
    if prompt_text(text).startswith("/"):
        return COMMAND_REFUSAL
    return None


def queue_sentence(receipt: QueueReceipt) -> str:
    """The shared outcome sentence, with any reason the receipt carries.

    A partial replacement names both halves, and the caller still holds the replacement text:
    the sentence is about what happened, not a promise about what comes next.
    """
    said = _SENTENCES[receipt.mutation]
    if receipt.reason:
        return f"{said} {receipt.reason}"
    return said
