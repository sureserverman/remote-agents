"""What a project opens on: its sessions, `New session`, and one history of every agent.

Which rows there are, their order and their words are `application/project_sessions.py`'s, the
same for the phone. This screen draws them, says where the cursor rests, and reads.

**It reads from a worker, not from `populate`.** Asking four agents takes as long as the slowest
one, up to its limit. Awaited in `populate` or `on_reveal`, that would hold the pane the owner
came from, and Escape with it. So the rows that need no read are drawn at once, and the rest
arrives under them. `_read_number` drops an answer that a later read has replaced.

**The history has no "older" row (DEC-050).** The next page is read as the cursor nears the end of
what is loaded, and goes under it. Reading the screen again reads as many pages as were loaded.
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
from remote_agents.application.conversations import resume_available
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.project_sessions import (
    NEW_SESSION,
    PROJECT_UNAVAILABLE,
    ProjectSessions,
    ProjectUnavailable,
    history_page,
    project_sessions,
)
from remote_agents.domain.conversations import ConversationReference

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
    #: How close to the last loaded row the cursor comes before the next page is read.
    load_ahead = 3

    DEFAULT_CSS = """
    ProjectSessionsScreen #choices { text-wrap: nowrap; text-overflow: ellipsis; }
    """

    def __init__(self, project: CatalogProject) -> None:
        super().__init__()
        self.project = project
        #: The last answer drawn, or None before the first and after the project went.
        self.view: ProjectSessions | None = None
        self._read_number = 0
        #: Whether the read of that number is still out, the whole screen or an older page.
        self._reading = False
        #: Whether the status line says what a resume came to, which a timed read leaves alone:
        #: it can be the command that reaches the pane.
        self._shows_result = False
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
        self._shows_result = False
        self._start_reading()

    async def refresh_contents(self) -> None:
        self._shows_result = False
        self._start_reading()

    # Reading ---------------------------------------------------------------------

    def _start_reading(self) -> None:
        self._read_number += 1
        self._reading = True
        if not self._shows_result:
            self.set_status("Reading this project's sessions…")
        self.run_worker(self._read(self._read_number), name="project-sessions", exit_on_error=False)

    async def _read(self, number: int) -> None:
        """Read the whole screen and draw it, unless it was left or asked for again meanwhile."""
        try:
            view = await self._read_view(number)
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
        finally:
            self._finished(number)
        if not self._is_current(number):
            return
        self.view = view
        self._say_what_to_do()
        self._draw()
        await self.tui.refresh_context_windows(view.sessions)
        self._repaint()

    async def _read_view(self, number: int) -> ProjectSessions:
        """The screen's answer, with as many pages of history as are loaded now."""
        backend = self.services.backend
        view = await project_sessions(backend, self.project.opaque_id)
        loaded = 1 if self.view is None else self.view.history.page
        while view.history.page < min(loaded, view.history.page_count) and self._is_current(number):
            older = await history_page(backend, view, view.history.page + 1)
            view = replace(view, history=view.history.extended(older))
        return view

    def _is_current(self, number: int) -> bool:
        return number == self._read_number and self.showing

    def _finished(self, number: int) -> None:
        if number == self._read_number:
            self._reading = False

    def on_option_list_option_highlighted(self, _event: OptionList.OptionHighlighted) -> None:
        self._read_older_if_near_the_end()

    def _read_older_if_near_the_end(self) -> None:
        """Read the next page once the cursor is on one of the last loaded history rows, unless
        a read is out already: a held arrow asks at every row."""
        if self.view is None or self._reading or not self.showing:
            return
        history = self.view.history
        if history.page >= history.page_count:
            return
        near = {str(row.summary.reference) for row in history.rows[-self.load_ahead :]}
        if held_option_id(self.query_one("#choices", OptionList)) not in near:
            return
        self._reading = True
        if not self._shows_result:
            self.set_status("Reading older sessions…")
        self.run_worker(
            self._read_older(self._read_number, self.view),
            name="older-sessions",
            exit_on_error=False,
        )

    async def _read_older(self, number: int, view: ProjectSessions) -> None:
        """Put the next page under the rows, unless the screen was left or read again meanwhile."""
        try:
            older = await history_page(self.services.backend, view, view.history.page + 1)
        except ProjectUnavailable:
            if self._is_current(number):
                self._start_reading()
            return
        except Exception as error:
            _LOG.exception("older sessions could not be read")
            if self._is_current(number):
                self._say_what_to_do()
                self.announce(f"Older sessions could not be read: {error}")
            return
        finally:
            self._finished(number)
        if not self._is_current(number) or self.view is None:
            return
        self.view = replace(self.view, history=view.history.extended(older))
        self._say_what_to_do()
        self._draw()
        # The cursor can be near the end still: it moved while this was out, or the page was
        # short. Drawing it on the same row says nothing, so it is asked here.
        self._read_older_if_near_the_end()

    def _say_what_to_do(self) -> None:
        if not self._shows_result:
            self.set_status(self.status)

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
            entries.append(("schedules", "All schedules"))
        return (*entries, (_BACK, "Back"))

    def _draw(self, *, hold: bool = True) -> None:
        """Fill the list, on the row the cursor was on if `hold`, else on `New session`.

        **`New session` is the resting row because it commits nothing** (DEC-007): it opens the
        agent choice, which rests on Back. The rows above it open a session and the rows under
        it resume one, so neither may be where a repeated enter lands.
        """
        if not self.showing:
            return
        choices = self.query_one("#choices", OptionList)
        held = held_option_id(choices) if hold else None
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
        if key == "schedules":
            from remote_agents.adapters.tui.screens.schedule import SchedulesScreen

            await self.advance_to(SchedulesScreen(self.project))
            return
        if key.startswith(_SESSION_PREFIX):
            await self._open_session(key.removeprefix(_SESSION_PREFIX))
            return
        await self._resume(key)

    async def _open_session(self, session_id: str) -> None:
        async with self.holding_the_guard():
            try:
                record = await self.tui.current_record(session_id)
            except Exception as error:
                _LOG.exception("a session could not be read before opening it")
                self.announce(f"That session could not be read: {error}")
                return
        if record is None:
            self.announce("That session is no longer available.", severity="warning")
            self._start_reading()
            return
        await self.tui._open_or_leave(session_id)

    async def _resume(self, key: str) -> None:
        """Resume the conversation behind a history row, with the agent it belongs to.

        Guarded across the read (DEC-024). `issue_resume` runs outside, because it takes and
        clears the guard itself.
        """
        conversations = self.services.backend.conversations
        if conversations is None:
            return
        async with self.holding_the_guard():
            try:
                resolved = await conversations.resolve_for_resume(ConversationReference(key))
            except ValueError:
                self.announce("That conversation selection is not valid.", severity="warning")
                return
            except Exception as error:
                _LOG.exception("conversation resolve failed")
                self.announce(f"That conversation could not be resolved: {error}")
                return
        if resolved is None:
            self.announce("That conversation is no longer available.", severity="warning")
            self._start_reading()
            return
        if not resume_available(resolved.summary):
            # The list and this answer are two reads of the agent, and they can disagree.
            self.announce("That conversation can no longer be resumed.", severity="warning")
            return
        await self.tui.issue_resume(self, self.project, str(resolved.summary.profile_id), resolved)

    async def redraw_after_failure(self) -> None:
        """Keep the rows, which are still true, and rest the cursor off the one that failed, so
        a second enter does not resume it again."""
        self._shows_result = True
        self._read_number += 1
        self._reading = False
        self._draw(hold=False)
