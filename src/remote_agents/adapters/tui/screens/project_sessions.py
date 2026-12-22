"""What a project opens on: its sessions, `New session`, and one history of every agent.

Which rows there are, their order and their words are `application/project_sessions.py`'s, the
same for the phone. This screen draws them, says where the cursor rests, and reads.

**It reads from a worker, not from `populate`.** Asking four agents takes as long as the slowest
one, up to its limit. Awaited in `populate` or `on_reveal`, that would hold the pane the owner
came from, and Escape with it. So the rows that need no read are drawn at once, and the rest
arrives under them. `_read_number` drops an answer that a later read has replaced.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from textual import events
from textual.content import Content
from textual.widgets import OptionList
from textual.widgets.option_list import OptionDoesNotExist

from remote_agents.adapters.tui.model import _BACK, _EMPTY, LaunchSelection
from remote_agents.adapters.tui.rows import history_contents, session_contents
from remote_agents.adapters.tui.screens.base import (
    AGE_TICK_SECONDS,
    NEVER_EMPTY,
    ChoiceScreen,
    held_option_id,
    row_width,
)
from remote_agents.adapters.tui.screens.launch import ProfilesScreen
from remote_agents.adapters.tui.screens.sessions import session_ages
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.project_sessions import (
    NEW_SESSION,
    PROJECT_UNAVAILABLE,
    ProjectSessions,
    ProjectUnavailable,
    project_sessions,
)

_LOG = logging.getLogger(__name__)

#: How often the running sessions are read again while the screen stays open, as the other lists.
_SESSIONS_REREAD_SECONDS = 60.0

_NEW = "launch"
_SESSION_PREFIX = "session:"


class ProjectSessionsScreen(ChoiceScreen):
    """One project's sessions, running and past."""

    #: `New session` is always offered, so this position cannot be empty by construction.
    empty_state = NEVER_EMPTY
    position = "PROJECT_SESSIONS"
    status = "Open a session, start one, or resume one."
    can_refresh = True
    #: Its session rows carry the context gauge, which the app reads only for a screen saying so.
    draws_session_rows = True

    DEFAULT_CSS = """
    ProjectSessionsScreen #choices { text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, project: CatalogProject) -> None:
        super().__init__()
        self.project = project
        #: The last answer drawn, or None before the first and after the project went.
        self.view: ProjectSessions | None = None
        self._read_number = 0
        self._ages: tuple[str, ...] = ()

    @property
    def crumb(self) -> str:
        """The project just chosen — the one fact the trail cannot already carry."""
        return f"{self.project.area}/{self.project.name}"

    async def populate(self) -> None:
        self.hide_entry()
        self._draw()
        self._start_reading()
        self.set_interval(AGE_TICK_SECONDS, self._tick_ages)
        self.set_interval(_SESSIONS_REREAD_SECONDS, self._reread_sessions)

    async def on_reveal(self) -> None:
        self._start_reading()

    async def refresh_contents(self) -> None:
        self._start_reading()

    # Reading ---------------------------------------------------------------------

    def _start_reading(self) -> None:
        self._read_number += 1
        self.set_status("Reading this project's sessions…")
        self.run_worker(self._read(self._read_number), name="project-sessions", exit_on_error=False)

    async def _read(self, number: int) -> None:
        """Read the whole screen and draw it, unless it was left or asked for again meanwhile."""
        try:
            view = await project_sessions(self.services.backend, self.project.opaque_id)
            await self.tui.refresh_rollover_marks(view.sessions)
        except ProjectUnavailable:
            if self._is_current(number):
                self.view = None
                self.set_status(f"{PROJECT_UNAVAILABLE} Press escape to go back.", severity="error")
                self.draw_failure_rows(((_BACK, "Back"),))
            return
        except Exception as error:
            _LOG.exception("a project's sessions could not be read")
            if self._is_current(number):
                # The rows stay: what was drawn is old, not wrong, and a session can still be
                # started from here.
                self.set_status(
                    "This project's sessions could not be read. Ctrl+R tries again.",
                    severity="error",
                )
                self.announce(f"This project's sessions could not be read: {error}")
            return
        if not self._is_current(number):
            return
        self.view = view
        self.set_status(self.status)
        self._draw()
        await self.tui.refresh_context_windows(view.sessions)
        self._repaint()

    def _is_current(self, number: int) -> bool:
        return number == self._read_number and self.showing

    async def _reread_sessions(self) -> None:
        """Keep the running rows true while the screen stays open; the agents are asked again
        only when a session came or went, since that moves its conversation too."""
        if self.view is None or not self.showing or self.tui.busy:
            return
        try:
            records = await self.tui.load_sessions()
        except Exception:
            _LOG.debug("a project's running sessions could not be re-read", exc_info=True)
            return
        if self.view is None or not self.showing:
            return
        mine = tuple(
            record for record in records if str(record.project_id) == self.project.opaque_id
        )
        if {record.session_id for record in mine} != {
            record.session_id for record in self.view.sessions
        }:
            self._start_reading()
            return
        self.view = replace(self.view, sessions=mine)
        self._repaint()

    # Drawing ---------------------------------------------------------------------

    def _entries(self, width: int | None) -> tuple[tuple[str, str | Content], ...]:
        """Every row with its key, the ones that need no read when there is no answer yet."""
        entries: list[tuple[str, str | Content]] = []
        view = self.view
        if view is not None:
            contents = session_contents(
                [self.tui.row_parts(record) for record in view.sessions], width
            )
            entries += [
                (f"{_SESSION_PREFIX}{record.session_id}", content)
                for record, content in zip(view.sessions, contents, strict=True)
            ]
        entries.append((_NEW, NEW_SESSION))
        if view is not None:
            rows = view.history.rows
            entries += [
                (str(row.summary.reference), content)
                for row, content in zip(rows, history_contents(rows, width), strict=True)
            ]
            if view.history.footnote is not None:
                entries.append((_EMPTY, view.history.footnote))
        if self.services.backend.schedules is not None:
            entries += [("schedule", "Schedule a session"), ("schedules", "All schedules")]
        return (*entries, (_BACK, "Back"))

    def _draw(self) -> None:
        """Fill the list, on the row the cursor was on, else on `New session`.

        **`New session` is the resting row because it commits nothing** (DEC-007): it opens the
        agent choice, which rests on Back. The rows above it open a session and the rows under
        it resume one, so neither may be where a repeated enter lands.
        """
        if not self.showing:
            return
        choices = self.query_one("#choices", OptionList)
        held = held_option_id(choices)
        entries = self._entries(row_width(choices) or None)
        keys = [key for key, _content in entries]
        self._ages = self._ages_now()
        self.show_choices(entries, highlight=keys.index(held if held in keys else _NEW))

    def _repaint(self) -> None:
        """Lay the drawn rows out again in place, so neither the cursor nor a queued selection
        moves (DEC-069)."""
        if not self.showing or self.view is None:
            return
        choices = self.query_one("#choices", OptionList)
        self._ages = self._ages_now()
        for key, content in self._entries(row_width(choices) or None):
            try:
                choices.replace_option_prompt(key, content)
            except OptionDoesNotExist:
                continue

    def _ages_now(self) -> tuple[str, ...]:
        if self.view is None:
            return ()
        return (
            *session_ages(self.view.sessions),
            *(row.age for row in self.view.history.rows),
        )

    def _tick_ages(self) -> None:
        if self.showing and self._ages_now() != self._ages:
            self._repaint()

    def on_resize(self, event: events.Resize) -> None:
        # After the layout this event starts, when the list has its new width.
        self.call_after_refresh(self._repaint)

    # Choosing --------------------------------------------------------------------

    async def choose(self, key: str) -> None:
        if key == _BACK:
            await self.tui.go_back()
            return
        if key == _NEW:
            # A fresh selection rather than a patched one: an agent left from an abandoned pass
            # must not survive.
            self.tui.selection = replace(LaunchSelection(), project=self.project)
            await self.advance_to(ProfilesScreen())
            return
        if key == "schedule":
            from remote_agents.adapters.tui.screens.schedule import ScheduleScreen

            await self.advance_to(ScheduleScreen(self.project))
            return
        if key == "schedules":
            from remote_agents.adapters.tui.screens.schedule import SchedulesScreen

            await self.advance_to(SchedulesScreen(self.project))
            return
