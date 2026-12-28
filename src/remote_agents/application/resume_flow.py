"""What the resume flow needs before either surface can draw anything, decided once.

How many saved conversations a page of a project's history shows, and which agents a restart
may reopen. No step of the flow is here: each surface keeps its own screens and its own reads,
and `resume_available` -- whether one *conversation* may be reopened -- lives beside
`ConversationService` in `application/conversations.py`, a policy question about one record.
"""

from __future__ import annotations

from remote_agents.domain.conversations import ProfileResumeCapability

#: How many saved conversations one page of the resume catalogue holds, on every surface.
#:
#: One number rather than two because a surface is not the thing that decides it: the owner
#: pages through the same provider catalogue whichever way they reached it, and two surfaces
#: that page differently give the same conversation two different addresses. It stays inside
#: `ConversationCatalogueQuery`'s accepted 1..50 bound, which is checked by a test rather than
#: by inspection — a shared constant the shared query refuses would fail both surfaces at once.
RESUME_PAGE_SIZE = 10


def restart_resumable(capability: ProfileResumeCapability) -> bool:
    """Whether the restart resume may reopen this agent's sessions after a lost server.

    Not whether the agent can *list* what it saved (`catalogue_available`): the pass reopens
    the session's own marked conversation, so it needs no list to choose from.
    """
    return capability.selected_resume_available


RESUME_PANE_UNAVAILABLE_MESSAGE = (
    "Resume is on hold because the existing session's pane could not be verified. "
    "Nothing new was started. Open Sessions to inspect it."
)
