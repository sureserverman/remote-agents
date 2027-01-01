"""What a project opens on: its sessions, `New session`, and one history of every agent.

Decided once for both surfaces (DEC-043, DEC-091): which rows there are, their order, what a
history row says and what is said when an agent does not answer. Each surface draws its own
session rows, buttons and keys around it.

**A conversation an open session is known to hold is listed once.** The catalogues list every
conversation of the project, the one a session is in now included, and opening that from the
history would put a second pane on it. So those are left out. A resumed
session holds the one it was resumed from, for as long as its record stands: a press on it would
be refused. A live session also holds the one its agent reported or was bound to
(`Backend.conversation_of`). One whose agent runs no hook of ours and was launched, not resumed,
is not known, and its conversation is listed in the history too.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from remote_agents.application.backend import Backend
from remote_agents.application.conversations import ConversationCatalogueQuery, resume_available
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.relative_time import age_short
from remote_agents.application.resume_flow import RESUME_PAGE_SIZE
from remote_agents.application.session_views import listed_sessions, with_project_names
from remote_agents.application.thread_binding import LIVE_STATES
from remote_agents.domain.cli_generation import launch_token
from remote_agents.domain.conversations import ConversationSummary
from remote_agents.domain.models import ProfileId, ProjectId, SessionRecord

NEW_SESSION = "New session"
NO_HISTORY = "No earlier sessions"
PROJECT_UNAVAILABLE = "The project is no longer available."

#: A conversation some listed session is in, by its agent and that agent's own id for it.
Held = frozenset[tuple[ProfileId, str]]


class ProjectUnavailable(LookupError):
    """The project left the registry or its folder is gone; its text is what to say."""

    def __init__(self) -> None:
        super().__init__(PROJECT_UNAVAILABLE)


@dataclass(frozen=True, slots=True)
class HistoryRow:
    """One earlier conversation, resumed by its `summary.reference`."""

    summary: ConversationSummary
    loaded: bool = False
    """Whether the agent's shared server has it loaded, outside any session of ours."""

    @property
    def warning(self) -> str | None:
        """What to know before resuming it, drawn with the row because nothing asks first
        (DEC-169). Only a warning: loaded does not say that a pane shows it."""
        if not self.loaded:
            return None
        return (
            f"Loaded on {self.agent.capitalize()}'s daemon. It may be open in another pane, "
            "which would take this session's permissions."
        )

    @property
    def agent(self) -> str:
        return launch_token(str(self.summary.profile_id))

    @property
    def age(self) -> str:
        return age_short(self.summary.updated_at)

    @property
    def described(self) -> str:
        return self.summary.description or "(no description)"

    def line(self, described: str | None = None) -> str:
        """`agent · age · description`; a surface with little room hands in a cut one."""
        return f"{self.agent} · {self.age} · {described or self.described}"

    @property
    def mark(self) -> str:
        """This row's place, for a surface that pages (`History.turned`)."""
        return f"{self.summary.updated_at.isoformat()}|{self.summary.reference}"


@dataclass(frozen=True, slots=True)
class History:
    """A project's earlier conversations, newest first across every agent."""

    rows: tuple[HistoryRow, ...] = ()
    unanswered: tuple[ProfileId, ...] = ()

    @property
    def note(self) -> str | None:
        """The one line that names the agents whose rows are missing, or None."""
        names = [launch_token(str(profile_id)) for profile_id in self.unanswered]
        if not names:
            return None
        *others, last = names
        return (
            f"{', '.join(others)} and {last} did not answer" if others else f"{last} did not answer"
        )

    @property
    def footnote(self) -> str | None:
        """The one line under the rows: who is missing, else that there are none. A history an
        agent did not answer for is not called empty."""
        return self.note or (None if self.rows else NO_HISTORY)

    def turned(self, mark: str, *, older: bool) -> int:
        """Where the page after the row `mark` names starts, or the page before it.

        By the row and not by a page number. The agents are asked again for every page, so one
        that answers only some of the time moves every number, and rows of the others would be
        on no page. Raises `ValueError` for a mark that is not one.
        """
        at, _, reference = mark.partition("|")
        when = datetime.fromisoformat(at)
        place = sum(row.summary.updated_at > when for row in self.rows)
        for index, row in enumerate(self.rows[place:], place):
            if row.summary.updated_at != when:
                break
            if str(row.summary.reference) == reference:
                place = index + older
                break
        if not older:
            return max(0, place - RESUME_PAGE_SIZE)
        return place if place < len(self.rows) else max(0, len(self.rows) - RESUME_PAGE_SIZE)


@dataclass(frozen=True, slots=True)
class ProjectSessions:
    """Everything a project's screen shows, in the order it shows it."""

    project: CatalogProject
    sessions: tuple[SessionRecord, ...]
    history: History

    @property
    def entries(self) -> tuple[SessionRecord | str | HistoryRow, ...]:
        """The listed sessions, then `NEW_SESSION`, then the history rows."""
        return (*self.sessions, NEW_SESSION, *self.history.rows)


async def project_sessions(backend: Backend, project_id: str) -> ProjectSessions:
    """Read a project's screen, or raise `ProjectUnavailable`.

    The history is all of it, whichever part a surface shows: each page read by itself would be
    cut from whoever answered that time.

    The catalogue is read again rather than taken from the surface: that read is what drops a
    project that left the registry and one whose folder is gone.
    """
    catalogue = (
        backend.catalogue
        if backend.refresh_catalogue is None
        else await asyncio.to_thread(backend.refresh_catalogue)
    )
    project = next((item for item in catalogue if item.opaque_id == project_id), None)
    if project is None:
        raise ProjectUnavailable
    records = () if backend.sessions is None else await listed_sessions(backend.sessions)
    held = await asyncio.to_thread(_held, backend, records)
    return ProjectSessions(
        project,
        with_project_names(
            (record for record in records if str(record.project_id) == project_id), catalogue
        ),
        await _history(backend, project_id, held),
    )


async def _history(backend: Backend, project_id: str, held: Held) -> History:
    if backend.conversations is None:
        return History()
    answer = await backend.conversations.catalogue(
        ConversationCatalogueQuery(
            1, RESUME_PAGE_SIZE, project_id=ProjectId(project_id), held=held, whole=True
        )
    )
    if answer.unavailable_reason == "project_not_available":
        raise ProjectUnavailable
    return History(
        tuple(
            HistoryRow(item, loaded=item.reference in answer.loaded)
            for item in answer.conversations
            if resume_available(item)
        ),
        answer.unanswered,
    )


def _held(backend: Backend, records: Iterable[SessionRecord]) -> Held:
    held = set()
    for record in records:
        current = (
            backend.conversation_of(record.session_id)
            if backend.conversation_of is not None and record.state in LIVE_STATES
            else None
        )
        for conversation in (current, record.resume_source_id):
            if conversation is not None:
                held.add((record.profile_id, conversation))
    return frozenset(held)
