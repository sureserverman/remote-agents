"""Telegram project selection, launches and saved conversations."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from html import escape

from remote_agents.adapters.telegram.callbacks import (
    launch_picks,
    permission_entity,
    picks_entity,
    split_permission_entity,
)
from remote_agents.adapters.telegram.grammar import STALE, result, subject
from remote_agents.adapters.telegram.labels import button
from remote_agents.adapters.telegram.navigation import (
    _button_rows,
    back_label,
    notice_line,
    paging_row,
    paired_rows,
)
from remote_agents.adapters.telegram.presenters import Button, RenderedMessage
from remote_agents.adapters.telegram.screen import ScreenActions
from remote_agents.adapters.telegram.screen import reply_arguments as _reply_arguments
from remote_agents.adapters.telegram.trust_notifications import TrustNotifier, render_trust_question
from remote_agents.application.commands import LaunchCommand, ResumeCommand
from remote_agents.application.conversations import resume_available
from remote_agents.application.errors import ProjectCreationError
from remote_agents.application.permission_presets import permission_word
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_admin import CreateProjectCommand
from remote_agents.application.project_catalog import (
    CatalogProject,
    paginate_catalogue,
    registry_problem,
)
from remote_agents.application.project_sessions import (
    NEW_SESSION,
    NO_HISTORY,
    PROJECT_UNAVAILABLE,
    HistoryRow,
    ProjectUnavailable,
    project_sessions,
)
from remote_agents.application.relative_time import age_short
from remote_agents.application.resume_flow import (
    RESUME_PAGE_SIZE,
    RESUME_PANE_UNAVAILABLE_MESSAGE,
)
from remote_agents.application.session_actions import state_word
from remote_agents.application.session_folders import (
    FOLDER_UNAVAILABLE_SENTENCE,
    SERVER_HOLD_SENTENCES,
    WORKTREE_REMOVED_SENTENCE,
)
from remote_agents.application.session_views import (
    paused_lines,
    selectable_area,
    session_generation,
    waiting_sessions,
    with_project_names,
)
from remote_agents.domain.conversations import ConversationReference
from remote_agents.domain.models import ProfileId, ProjectId, SessionRecord, SessionState
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.projects import ProjectIdentity
from remote_agents.domain.trust import answerable as trust_answerable
from remote_agents.ports.host_remote_control import CodexRemoteControlBusy

_LOG = logging.getLogger(__name__)

_DESCRIPTION_LENGTH = 48


#: Names a button drawn before 0.90.0 still sends: a stored token outlives the release that drew
#: it (DEC-011). Launch's and Resume's own lists are the one list of projects now, and the steps
#: between a project and its saved conversations are the project's screen.
_RETIRED_LISTS = frozenset(
    {"launch.open", "launch.page", "resume.open", "resume.projects", "resume.select"}
)
_RETIRED_STEPS = frozenset(
    {
        "launch.project",
        "resume.project",
        "resume.profile",
        "resume.page",
        "resume.permissions",
        "resume.permissions.set",
    }
)


def as_drawn_now(action: str, entity_id: str) -> tuple[str, str]:
    """The action and entity a retired button means today; any other passes through."""
    if action in _RETIRED_LISTS and entity_id.startswith("all|"):
        return "projects.page", entity_id
    if action in _RETIRED_STEPS:
        try:
            entity, _ = split_permission_entity(entity_id)
        except ValueError:
            return "projects.open", "projects"
        return "projects.show", entity.partition("|")[0]
    return ("projects.open", "projects") if action in _RETIRED_LISTS else (action, entity_id)


@dataclass(slots=True)
class ProjectListPlace:
    """The page of projects last drawn, which is the one a project's Back returns to.

    Process-local, as the sessions list's is: a project's screen drawn first thing after a
    restart goes Back to the first page.
    """

    view_id: str = "all"
    page: int = 1


def _split_launch(value: str) -> tuple[str, str]:
    project_id, separator, profile_id = value.partition("|")
    if not separator:
        raise ValueError("launch callback is invalid")
    return project_id, profile_id


def _history_button_text(row: HistoryRow) -> str:
    """`age · description`, the description cut at a word to fit one button. The agent is the
    button's icon. A row with a warning is marked; the message says it in full."""
    words = " ".join(row.described.split())
    if len(words) > _DESCRIPTION_LENGTH:
        kept = words[:_DESCRIPTION_LENGTH]
        whole_words = kept[:-1].rpartition(" ")[0]
        words = f"{whole_words or kept[:-1]}…"
    return f"{row.age} · {'⚠️ ' if row.warning else ''}{words}"


def _with_remote_control(remote_control: bool) -> str:
    """Name the flag the launch carried, and say nothing at all when it carried none.

    Only an affirmative has a phrase. There is no "without Remote Control" counterpart,
    because the absence covers three different situations the owner already understands --
    the row reads *off*, the row reads *Claude's default*, or this agent has no such setting
    at all -- and one sentence standing for all three would be read as a report about the
    first.

    Driven by what `SessionService.launch` actually passed, never by re-reading the setting
    here: the owner can edit the file between the launch and the reply, and a reply that
    disagreed with the launch is the disagreement class this stage exists to remove.
    """
    return " · with Remote Control" if remote_control else ""


@dataclass(kw_only=True)
class LaunchResumeScreens(ScreenActions):
    _project_views: dict[str, tuple[CatalogProject, ...]]
    _project_place: ProjectListPlace
    get_catalogue: Callable[[], tuple[CatalogProject, ...]]
    profiles: tuple[ProfileAvailability, ...]
    project_page_size: int
    refresh_catalogue: Callable[[], Awaitable[None]]
    trust_dialogs: Mapping[str, object]
    trust_notifier: TrustNotifier | None
    _provider_name: Callable[[str], str]
    permission_question: Callable[[str, str], Awaitable[RenderedMessage]]

    async def _launch_reply(
        self, entity_id: str, token: str, message_id: int, *, mode: str | None = None
    ) -> dict[str, object]:
        """Launch the chosen agent; `mode` is None for the agent press, which first asks for a
        mode when the project is contended (BL-116), else the mode that press chose."""
        if self.backend.sessions is None:
            return _reply_arguments(self._message("Launching is unavailable on this machine."))
        try:
            launch_entity, permissions = split_permission_entity(entity_id)
            project_id, profile_id = _split_launch(launch_entity)
        except ValueError:
            return _reply_arguments(self._message("That launch permission selection is invalid."))
        # Re-derived before the claim, not after. The confirmation screen checked both when it
        # drew the button, and a button now outlives the screen that drew it by any amount of
        # time -- so claiming first would burn the one-shot on a project that has since left
        # the catalogue and leave a FAILED row behind with no way to retry.
        if not any(project.opaque_id == project_id for project in self.get_catalogue()):
            return _reply_arguments(self._message(PROJECT_UNAVAILABLE))
        if not any(
            profile.profile_id == profile_id and profile.available for profile in self.profiles
        ):
            return _reply_arguments(self._message("That agent is unavailable on this machine."))
        if mode is None and await self.backend.sessions.worktree_offered(ProjectId(project_id)):
            # Asked, not launched: the agent press spends nothing, and each mode button is a
            # fresh one-shot for the message that carries it (DEC-011).
            return _reply_arguments(self._launch_mode_question(entity_id))
        settings = self.backend.permission_presets
        if permissions is not None and (
            settings is None or permissions not in settings.profiles.get(ProfileId(profile_id), ())
        ):
            return _reply_arguments(
                self._message("Launch permissions are unavailable for this agent.")
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(await self._project_sessions_reply(project_id, notice=STALE))
        try:
            outcome = await self.backend.sessions.launch(
                LaunchCommand(
                    ProjectId(project_id),
                    ProfileId(profile_id),
                    token,
                    # No label at launch: choosing the agent starts the session, and naming it
                    # is a later, optional act from the session's own menu (Task 2.3).
                    None,
                    mode="worktree" if mode == "worktree" else "regular",
                    permissions=permissions,
                )
            )
        except CodexRemoteControlBusy:
            # Refused before anything was recorded (BL-037), so pressing again is a real
            # attempt -- but not this button, whose token is spent. A fresh one, for the same
            # project and agent.
            return _reply_arguments(
                self._message(
                    result(
                        "Did not start",
                        worked=False,
                        why="Codex Remote Control is changing on this machine — launch again "
                        "in a moment. Nothing was started.",
                    ),
                    (
                        (
                            button(
                                "again",
                                "Launch again",
                                self._callback("launch.profile", entity_id, mutation=True)
                                if mode is None
                                else self._callback(
                                    "launch.mode",
                                    f"{entity_id}|{'w' if mode == 'worktree' else 'r'}",
                                    mutation=True,
                                ),
                            ),
                        ),
                    ),
                )
            )
        if outcome is None:
            return _reply_arguments(self._message("Session launch requested."))
        (record,) = with_project_names((outcome.record,), self.get_catalogue())
        about = subject(self.icons, record)
        if record.state is SessionState.FAILED:
            verb = "Did not start"
            if outcome.worktree_failed is not None:
                # Refused before any pane existed, as below; git's own reason says why.
                why = f"Its worktree could not be made: {outcome.worktree_failed}"
            elif outcome.folder_unavailable:
                why = FOLDER_UNAVAILABLE_SENTENCE
            elif outcome.server_hold is not None:
                why = SERVER_HOLD_SENTENCES[outcome.server_hold]
            elif outcome.worktree_removed:
                # Refused before any pane existed, so "its pane may still exist" would send the
                # owner looking for one (BL-116).
                why = WORKTREE_REMOVED_SENTENCE
            else:
                verb = "Did not become ready"
                why = "Its pane may still exist. Check this host, then open Sessions to recheck."
            return _reply_arguments(
                self._message(
                    result(verb, about, worked=False, why=why),
                    # The session only: the keyboard carries Sessions and Projects.
                    self._open_row(record),
                )
            )
        if record.state is SessionState.UNTRUSTED:
            return _reply_arguments(self._trust_question(record))
        return _reply_arguments(
            self._message(
                result("Started", about + _with_remote_control(outcome.remote_control)),
                self._open_row(record),
            )
        )

    def _open_row(self, record: SessionRecord) -> tuple[tuple[Button, ...], ...]:
        """`↗ Open #7`, alone on its row."""
        return (
            (
                button(
                    "open",
                    f"Open #{record.display.sequence}",
                    self._callback("session.detail", str(record.session_id)),
                ),
            ),
        )

    def _launch_mode_question(self, entity_id: str) -> RenderedMessage:
        """Another session is live on this project: work beside it, or in a worktree of its
        own (BL-116). Only ever drawn on contention; a lone launch is one press."""
        project_id = _split_launch(split_permission_entity(entity_id)[0])[0]
        return self._message(
            "🌿 <b>Another session is working in this project</b>\n"
            "Share its folder, or give this one its own worktree and branch?",
            (
                (
                    button(
                        "folder.shared",
                        "Shared folder",
                        self._callback("launch.mode", f"{entity_id}|r", mutation=True),
                    ),
                    button(
                        "folder.worktree",
                        "Own worktree",
                        self._callback("launch.mode", f"{entity_id}|w", mutation=True),
                    ),
                ),
            ),
            back=self._callback("projects.show", project_id),
            back_label=back_label(self._project_name(project_id)),
        )

    def _trust_question(self, record: SessionRecord) -> RenderedMessage:
        """The launch reply for a session that came up on its agent's folder-trust dialog.

        **The launch did not fail, and the reply must not read like it did.** What the owner
        got before this state existed was "Session did not become ready" after the whole
        startup budget -- true, and useless (DEC-016). The agent is up and one answer away.

        Both answers, on rows of their own, offered on the same conditions the detail screen
        uses: a profile whose dialog this project cannot read gets only the *no*.
        """
        session_value = str(record.session_id)
        answerable = trust_answerable(record.profile_id, self.trust_dialogs)
        # Through the shared renderer, not beside it. The notification sent on its own says
        # same thing about the same session, and two wordings for one question is one wording
        # plus a future divergence -- which is the shape DEC-043 keeps out of this adapter.
        #
        # `render_trust_question` rather than `self._message`: this reply is a question the
        # owner answers, and the two answers are the whole of it. It is the same barless
        # construction the activity notification uses (DEC-032).
        if self.trust_notifier is not None:
            # The reply *is* the question, so the pass that would otherwise send one five
            # seconds from now must stand down for this session. Told rather than inferred:
            # nothing in the record distinguishes "asked on a screen" from "not yet asked".
            self.trust_notifier.note_asked_on_screen(record.session_id)
        question = render_trust_question(
            record,
            answerable=answerable,
            trust=(
                self._callback("session.trust", session_value, mutation=True)
                if answerable
                else None
            ),
            decline=self._callback("session.decline", session_value, mutation=True),
            icons=self.icons,
            project=self._project_name(str(record.project_id)),
        )
        # Re-wrapped through `_message` so the bar comes back, and that is not a
        # contradiction of DEC-032 -- it is DEC-032. A notification is barless because it is a
        # *message*, outliving the screen it was sent from; this is a **screen the owner is
        # standing on** immediately after a launch, and every other launch reply carries the
        # bar. What the two share is the wording and the shape of the answers, which is what
        # the renderer is for; where the owner can go next is a property of the surface they
        # are on.
        return self._message(question.text, question.keyboard)

    async def _resume_reply(
        self, reference_value: str, token: str, message_id: int
    ) -> dict[str, object]:
        if self.backend.sessions is None or self.backend.conversations is None:
            return _reply_arguments(self._message("Resuming is unavailable on this machine."))
        # Everything re-derivable is re-derived **before** the claim, which is the ordering
        # `_launch_reply` records and the ordering this path did not have: claiming first
        # burns the one-shot on a conversation or a project that has since gone, and leaves
        # the owner a button that answers "already run" for something that never ran.
        try:
            reference_value, permissions = split_permission_entity(reference_value)
        except ValueError:
            return _reply_arguments(self._message("That resume permission selection is invalid."))
        reference_value, _, project_id = reference_value.partition("|")
        resolved = await self._resolve_resume(reference_value)
        if resolved is None and project_id:
            # An agent resolves only what this process listed, and the button outlives the
            # process (DEC-011). Its reference is the same one after the project is read again.
            try:
                view = await project_sessions(self.backend, project_id)
            except ProjectUnavailable as gone:
                return _reply_arguments(self._message(str(gone), self._projects_button()))
            resolved = await self._resolve_resume(reference_value)
            if resolved is None and view.history.note is not None:
                # The row may be of the agent that was silent just now, so it is not called gone.
                again = button("again", "Try again", self._callback("projects.show", project_id))
                return _reply_arguments(
                    self._message(
                        f"That conversation could not be found: {view.history.note}.",
                        ((again,), *self._projects_button()),
                    )
                )
        if resolved is None or resolved.summary.project_id is None:
            # A button of a row that has gone: the screen it was on, as it is now.
            return _reply_arguments(
                await self._project_sessions_reply(project_id, notice=STALE)
                if project_id
                else self._projects_reply(self.get_catalogue(), view_id="all", notice=STALE)
            )
        # The check the review screen used to carry. It moved to the act rather than leaving
        # with the screen -- a rendered row outlives the catalogue it was drawn from.
        if not any(
            project.opaque_id == str(resolved.summary.project_id)
            for project in self.get_catalogue()
        ):
            return _reply_arguments(self._message(PROJECT_UNAVAILABLE))
        # Re-checked at the *act*, not only where the row was drawn. This is the mitigation
        # `StopController.execute` already applies to every stop -- the rendered row is
        # re-tested against the shared policy before the command goes out -- and the resume
        # path did not have it on either surface. It matters more now that the row *is* the
        # act: there is no second screen between the catalogue read that drew it and the
        # resume it performs.
        if not resume_available(resolved.summary):
            return _reply_arguments(self._message("That conversation cannot be resumed safely."))
        # The last re-derivation `_launch_reply` did and this did not. A profile can stop
        # being available between the row being drawn and the row being pressed, and the
        # rendered row outlives the capability probe that drew it.
        if not any(
            profile.profile_id == str(resolved.summary.profile_id) and profile.available
            for profile in self.profiles
        ):
            return _reply_arguments(self._message("That agent is unavailable on this machine."))
        settings = self.backend.permission_presets
        if permissions is not None and (
            settings is None
            or permissions not in settings.profiles.get(resolved.summary.profile_id, ())
        ):
            return _reply_arguments(
                self._message("Launch permissions are unavailable for this agent.")
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(
                await self._project_sessions_reply(str(resolved.summary.project_id), notice=STALE)
            )
        try:
            outcome = await self.backend.sessions.resume(
                ResumeCommand(
                    resolved.summary.project_id,
                    resolved.summary.profile_id,
                    resolved,
                    token,
                    permissions=permissions,
                )
            )
        except CodexRemoteControlBusy:
            # Refused before anything was recorded (BL-037); the conversation is untouched.
            return _reply_arguments(
                self._message(
                    result(
                        "Not resumed",
                        worked=False,
                        why="Codex Remote Control is changing on this machine — resume again "
                        "in a moment. Nothing was started.",
                    )
                )
            )
        (record,) = with_project_names((outcome.record,), self.get_catalogue())
        about = subject(self.icons, record)

        def failed(verb: str, why: str) -> dict[str, object]:
            return _reply_arguments(self._message(result(verb, about, worked=False, why=why)))

        if outcome.pane_unavailable:
            return failed("Not resumed", RESUME_PANE_UNAVAILABLE_MESSAGE)
        if outcome.created and record.state is SessionState.FAILED and outcome.folder_unavailable:
            return failed("Did not start", FOLDER_UNAVAILABLE_SENTENCE)
        if outcome.created and record.state is SessionState.FAILED and outcome.worktree_removed:
            # Refused before any pane existed: there is nothing to attend to locally (BL-116).
            return failed("Did not start", WORKTREE_REMOVED_SENTENCE)
        if (
            outcome.created
            and record.state is SessionState.FAILED
            and outcome.server_hold is not None
        ):
            return failed("Did not start", SERVER_HOLD_SENTENCES[outcome.server_hold])
        if outcome.created and record.state is SessionState.FAILED:
            # A resume this press really did create, whose pane did not come up. Stage 3's
            # deliberate decision (`bb23946`, repaired in `4f2cf88`) that FAILED keeps its own
            # message about resolving trust locally — and the message is about *this press's*
            # resume, so it is owed the `created` guard that the rest of this method now has.
            #
            # It was FAILED-first and unguarded until close-out, which left the same
            # over-claim the `created` branch below exists to remove, just narrower: pressing
            # a conversation bound to an *existing* failed session said "Resume did not become
            # ready" — a sentence about an attempt this press never made — and withheld the
            # attachment explanation its sibling gives. Half-fixing an over-claim is how the
            # remaining half stops looking like one.
            return failed("Did not become ready", "Open Sessions after local attention.")
        if not outcome.created:
            # Nothing was started: the conversation was already bound and the service handed
            # back the existing record. This asks what the service **did**, where it used to
            # ask what state the record was in — and no question about the state can answer
            # it, because an already-bound RUNNING session and a resume that has just come up
            # are indistinguishable. That is how "Session resumed" came to be printed over a
            # live session this press had not touched, contradicting both the README and step
            # 12 of the acceptance checklist. The states that used to reach here (ENDED,
            # PRESERVED, STOP_REQUESTED, ORPHANED) still do, and RUNNING and STARTING now do
            # too, which is the whole of the repair.
            return _reply_arguments(
                self._message(
                    result(
                        "Not resumed",
                        about,
                        worked=False,
                        why="This conversation is attached to that session, which is now "
                        f"{state_word(record.state, record.orphan_provenance)}. It becomes "
                        "resumable again once that session has ended — open it to see what it "
                        "offers.",
                    ),
                    self._open_row(record),
                )
            )
        return _reply_arguments(self._message(result("Resumed", about), self._open_row(record)))

    async def _project_areas_reply(self) -> RenderedMessage:
        """Offer only the server-enumerated areas; a typed area never reaches the filesystem."""
        if self.backend.projects is None:
            return self._message("Adding a project is unavailable on this machine.")
        areas = tuple(
            area
            for area in await asyncio.to_thread(self.backend.projects.available_areas)
            if selectable_area(area)
        )
        if not areas:
            return self._message("No area is available for a new project.")
        return self._message(
            "➕ <b>Add project</b>\nSelect the area for the new project.",
            _button_rows(
                tuple(
                    button("projects.show", area, self._callback("project.area", area))
                    for area in areas
                )
            )
            # Cancel returns to the project list, which is the screen that offered Add
            # Project. It used to mint `nav.home`; Home was a defensible cancel target while
            # it was the root, and the sessions list -- which is what that action now answers
            # -- is the parent of nothing in this flow.
            + ((button("entry.cancel", "Cancel", self._callback("projects.open", "projects")),),),
        )

    def _project_review_reply(self, identity: ProjectIdentity) -> RenderedMessage:
        return self._message(
            f"➕ <b>Review new project</b>\nArea: {escape(identity.area)}\n"
            f"Name: {escape(identity.name)}",
            (
                (
                    button(
                        "sched.confirm",
                        "Create",
                        self._callback(
                            "project.confirm",
                            f"{identity.area}|{identity.name}",
                            mutation=True,
                        ),
                    ),
                ),
                (button("back", "Add project", self._callback("project.open", "areas")),),
                (button("entry.cancel", "Cancel", self._callback("projects.open", "projects")),),
            ),
        )

    async def _project_reply(
        self, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        """Create at most once per confirmation, then re-read the catalogue off the loop."""
        if self.backend.projects is None:
            return _reply_arguments(
                self._message("Adding a project is unavailable on this machine.")
            )
        if not self.callbacks.claim_mutation(
            token,
            owner_id=self.owner_user_id,
            chat_id=self.owner_chat_id,
            message_id=message_id,
        ):
            return _reply_arguments(self._stale_projects())
        area, separator, name = entity_id.partition("|")
        if not separator:
            return _reply_arguments(self._stale_projects())
        try:
            created = await asyncio.to_thread(
                self.backend.projects.create, CreateProjectCommand(area, name)
            )
        except ProjectCreationError as error:
            return _reply_arguments(
                self._message(result("Project not created", worked=False, why=str(error)))
            )
        except Exception:
            _LOG.exception("project creation failed outside the application's error contract")
            return _reply_arguments(
                self._message(result("Project not created", worked=False, why="Check this host."))
            )
        await self.refresh_catalogue()
        return _reply_arguments(
            self._message(result("Project created", escape(str(created.identity))))
        )

    def _projects_reply(
        self,
        projects: tuple[CatalogProject, ...],
        *,
        view_id: str,
        page: int = 1,
        notice: str | None = None,
    ) -> RenderedMessage:
        """Render one page of the project catalogue, or of a search in it."""
        self._project_views[view_id] = projects
        try:
            rendered = paginate_catalogue(projects, page, self.project_page_size)
        except ValueError:
            return self._stale_projects()
        self._project_place.view_id, self._project_place.page = view_id, rendered.page
        buttons = list(
            paired_rows(
                button(
                    "projects.show",
                    project.name,
                    self._callback("projects.show", project.opaque_id),
                )
                for project in rendered.projects
            )
        )
        buttons += paging_row(
            self._callback("projects.page", f"{view_id}|{rendered.page - 1}")
            if rendered.page > 1
            else None,
            self._callback("projects.page", f"{view_id}|{rendered.page + 1}")
            if rendered.page < rendered.page_count
            else None,
        )
        # Beside Search, because they answer the same moment: the project you wanted is not
        # on this screen. Add Project used to live on Home, one level up from the only screen
        # that can tell you it is missing.
        finders = [button("projects.search", "Search", self._callback("projects.search", "search"))]
        if self.backend.projects is not None:
            finders.append(
                button("project.open", "Add project", self._callback("project.open", "areas"))
            )
        buttons.append(tuple(finders))
        # No `back`. This screen had exactly one parent when Home was the only way to reach
        # it; the bar reaches it in one press from anywhere, so a Back pointing at Home now
        # lands the owner somewhere they were never standing — which is the one thing Back
        # must not do. `_message`'s contract is "pass it wherever there is a real parent",
        # and a screen reachable from everywhere has none. The bar is the way out.
        read = self.backend.registry_error
        problem = registry_problem(read() if read is not None else None)
        hint = (
            escape(problem)
            if problem and not rendered.projects
            else "Open one to see its sessions."
        )
        pages = f" · page {rendered.page}/{rendered.page_count}" if rendered.page_count > 1 else ""
        return self._message(
            f"{notice_line(notice)}📁 <b>Projects</b> · {len(projects)}{pages}\n<i>{hint}</i>",
            tuple(buttons),
        )

    def _stale_projects(self) -> RenderedMessage:
        """What a press on an old button gets where no narrower screen can be drawn again."""
        return self._projects_reply(self.get_catalogue(), view_id="all", notice=STALE)

    def _project_page_reply(self, entity_id: str) -> RenderedMessage:
        view_id, separator, page_value = entity_id.partition("|")
        if not separator or view_id not in {"all", "search"}:
            return self._stale_projects()
        try:
            page = int(page_value)
        except ValueError:
            return self._stale_projects()
        projects = self._project_views.get(view_id)
        if projects is None and view_id == "all":
            # The stored view is process-local, so a restart empties it while the button that
            # reads it now survives. "all" is reconstructible -- it is the current catalogue --
            # so paging re-renders rather than refusing, and only a search, whose query nobody
            # kept, has to send the owner back.
            projects = self.get_catalogue()
        if projects is None:
            return self._stale_projects()
        return self._projects_reply(projects, view_id=view_id, page=page)

    def _projects_button(self) -> tuple[tuple[Button, ...], ...]:
        return ((button("back", "Projects", self._callback("projects.open", "projects")),),)

    def _project_name(self, project_id: str) -> str:
        return next(
            (item.name for item in self.get_catalogue() if item.opaque_id == project_id),
            "Project",
        )

    async def _project_sessions_reply(
        self,
        project_id: str,
        mark: str | None = None,
        *,
        older: bool = True,
        notice: str | None = None,
    ) -> RenderedMessage:
        """A project's sessions, `New session`, then ten of its earlier ones.

        `mark` is the row the page turns from (`History.turned`); None is the newest ten.
        """
        place = self._project_place
        back = self._callback("projects.page", f"{place.view_id}|{place.page}")
        up = back_label("Projects")
        lead = notice_line(notice)
        try:
            view = await project_sessions(self.backend, project_id)
        except ProjectUnavailable as gone:
            return self._message(f"{lead}{gone}", back=back, back_label=up)
        history = view.history
        try:
            start = 0 if mark is None else history.turned(mark, older=older)
        except ValueError:
            return await self._project_sessions_reply(project_id, notice=STALE)
        shown = history.rows[start : start + RESUME_PAGE_SIZE]
        rows: list[tuple[Button, ...]] = []
        waiting = await waiting_sessions(self.backend.waiting_reason, view.sessions)
        paused = await paused_lines(
            self.backend.paused_turns, [str(record.session_id) for record in view.sessions]
        )
        for record in view.sessions:
            display = record.display
            generation = session_generation(record)
            parts = (
                f"#{display.sequence}" + (f" ({generation})" if generation else ""),
                display.custom_label,
                state_word(
                    record.state,
                    record.orphan_provenance,
                    waiting=str(record.session_id) in waiting,
                    paused=str(record.session_id) in paused,
                ),
                age_short(record.created_at),
            )
            rows.append(
                (
                    self.icons.button(
                        record.profile_id,
                        " · ".join(part for part in parts if part),
                        self._callback("session.detail", str(record.session_id)),
                    ),
                )
            )
        rows.append(
            (button("launch.agents", NEW_SESSION, self._callback("launch.agents", project_id)),)
        )
        # One press resumes (DEC-169); a second press of the same button is dropped (DEC-008).
        rows += [
            (
                self.icons.button(
                    row.summary.profile_id,
                    _history_button_text(row),
                    self._callback(
                        "resume.confirm", f"{row.summary.reference}|{project_id}", mutation=True
                    ),
                ),
            )
            for row in shown
        ]
        turns = []
        if start > 0:
            turns.append(
                button(
                    "projects.newer",
                    "Newer",
                    self._callback("projects.newer", f"{project_id}|{shown[0].mark}"),
                )
            )
        if start + len(shown) < len(history.rows):
            turns.append(
                button(
                    "projects.older",
                    "Older",
                    self._callback("projects.older", f"{project_id}|{shown[-1].mark}"),
                )
            )
        if turns:
            rows.append(tuple(turns))
        counts = " · ".join(
            f"{count} {word}"
            for count, word in ((len(view.sessions), "open"), (len(history.rows), "earlier"))
            if count
        )
        lines = [f"📁 <b>{escape(view.project.name)}</b> · {escape(view.project.area)}"]
        # A history an agent did not answer for is not called empty.
        if counts or history.note is None:
            lines.append(counts or NO_HISTORY)
        if shown:
            lines.append("<i>An earlier session resumes on one tap.</i>")
        # Once for each agent, however many of the rows shown are marked.
        lines += dict.fromkeys(f"⚠️ {escape(row.warning)}" for row in shown if row.warning)
        if history.note is not None:
            lines.append(escape(history.note))
        return self._message(lead + "\n".join(lines), tuple(rows), back=back, back_label=up)

    async def _resolve_resume(self, reference_value: str):
        if self.backend.conversations is None:
            return None
        try:
            reference = ConversationReference(reference_value)
        except ValueError:
            return None
        return await self.backend.conversations.resolve_for_resume(reference)

    async def _launch_permissions(
        self, entity_id: str
    ) -> (
        tuple[str, dict[str, PermissionPreset], dict[str, PermissionPreset], list[str]]
        | RenderedMessage
    ):
        """The project of a launch entity, what was picked, the permissions each agent would
        start with and what could not be read; or the screen that refuses the entity."""
        try:
            project_id, picks = launch_picks(entity_id)
        except ValueError:
            return self._stale_projects()
        if not any(project.opaque_id == project_id for project in self.get_catalogue()):
            return self._message(PROJECT_UNAVAILABLE)
        settings = self.backend.permission_presets
        if (
            split_permission_entity(entity_id)[1] is not None or picks
            if settings is None
            else any(
                pick not in settings.profiles.get(ProfileId(agent), ())
                for agent, pick in picks.items()
            )
        ):
            return self._message("Launch permissions are unavailable for this agent.")
        unread: list[str] = []
        shown: dict[str, PermissionPreset] = dict(picks)
        for item in self.profiles if settings is not None else ():
            agent = ProfileId(item.profile_id)
            if item.available and agent in settings.profiles and item.profile_id not in picks:
                try:
                    shown[item.profile_id] = await settings.read(agent)
                except Exception as error:
                    # Its launch is refused with this reason; the other agents can still start.
                    unread.append(f"{settings.title(agent)} could not be read: {error}")
        return project_id, picks, shown, unread

    def _preset_agents(self) -> tuple[str, ...]:
        """The available agents that take a permission choice."""
        settings = self.backend.permission_presets
        if settings is None:
            return ()
        return tuple(
            item.profile_id
            for item in self.profiles
            if item.available and ProfileId(item.profile_id) in settings.profiles
        )

    async def _profiles_reply(self, entity_id: str) -> RenderedMessage:
        """The agents of one project, over the permissions each would start with.

        The entity is the project and what was picked for this launch (`launch_picks`). A pick
        names its agent: one made for an agent never reaches another, whose own default its line
        shows. A pick from a message drawn before a pick named its agent is dropped, and the lines
        drawn here say so."""
        read = await self._launch_permissions(entity_id)
        if isinstance(read, RenderedMessage):
            return read
        project_id, _, shown, unread = read
        buttons = tuple(
            self.icons.button(
                profile.profile_id,
                self._provider_name(profile.profile_id),
                # The mutation is claimed here rather than on a review screen that no longer
                # exists. DEC-008 makes the *repeat* safe — a second press of the same button
                # is dropped by the one-shot claim, never serviced into a second session, and
                # Sub-plan 1 made that claim durable rather than process-local. It says
                # nothing about the first, unintended press; what makes that acceptable here
                # is specific to launch, namely that an unwanted launch creates a disposable
                # session and costs a stop.
                self._callback(
                    "launch.profile",
                    # What this message says is what its button starts, however old it is.
                    permission_entity(
                        f"{project_id}|{profile.profile_id}",
                        shown.get(profile.profile_id),
                    ),
                    mutation=True,
                ),
            )
            for profile in self.profiles
            if profile.available
        )
        agents = self._preset_agents()
        options = []
        if agents:
            options.append(
                button(
                    "launch.permissions",
                    "Permissions",
                    self._callback("launch.permissions.open", entity_id),
                )
            )
        if self.backend.schedules is not None:
            # Beside launching, not instead of it: the same agents, started later (DEC-114).
            options.append(
                button("schedule", "Schedule", self._callback("sched.agents", project_id))
            )
        name = self._project_name(project_id)
        listed = [agent for agent in agents if agent in shown]
        width = max((len(self._provider_name(agent)) for agent in listed), default=0) + 2
        table = [
            f"<code>{escape(self._provider_name(agent).ljust(width))}"
            f"{escape(permission_word(shown[agent]))}</code>"
            for agent in listed
        ]
        lines = [
            f"➕ <b>New session</b> · {escape(name)}",
            "<i>Starts on one tap, with these permissions:</i>"
            if table
            else "<i>Starts on one tap.</i>",
        ]
        if table:
            lines += ["", *table]
        return self._message(
            "\n".join((*lines, *map(escape, unread))),
            _button_rows(buttons) + ((tuple(options),) if options else ()),
            back=self._callback("projects.show", project_id),
            back_label=back_label(name),
        )

    async def _launch_permissions_reply(self, entity_id: str) -> RenderedMessage:
        """The agents whose permissions can be chosen for this launch, each with what it has."""
        read = await self._launch_permissions(entity_id)
        if isinstance(read, RenderedMessage):
            return read
        project_id, picks, shown, unread = read
        settings = self.backend.permission_presets
        rows = []
        for agent in self._preset_agents():
            label = self._provider_name(agent)
            preset = shown.get(agent)
            if preset is not None:
                label = f"{label}: {settings.value_label(ProfileId(agent), preset)}"
            rows.append(
                (
                    self.icons.button(
                        agent,
                        label,
                        self._callback(
                            "launch.permissions", picks_entity(project_id, agent, picks)
                        ),
                    ),
                )
            )
        name = self._project_name(project_id)
        return self._message(
            "\n".join(
                (
                    f"🛡️ <b>Launch permissions</b> · {escape(name)}",
                    "Choose an agent to set them for this session only.",
                    *map(escape, unread),
                )
            ),
            tuple(rows),
            back=self._callback("launch.agents", entity_id),
            back_label=back_label(NEW_SESSION),
        )

    async def reply_for(
        self, action: str, entity_id: str, token: str, message_id: int
    ) -> dict[str, object]:
        if action == "resume.confirm":
            return await self._resume_reply(entity_id, token, message_id)

        if action == "project.confirm":
            return await self._project_reply(entity_id, token, message_id)

        if action == "project.open":
            return _reply_arguments(await self._project_areas_reply())

        action, entity_id = as_drawn_now(action, entity_id)
        if action == "projects.open":
            await self.refresh_catalogue()
            return _reply_arguments(self._projects_reply(self.get_catalogue(), view_id="all"))

        if action == "projects.page":
            return _reply_arguments(self._project_page_reply(entity_id))

        if action == "projects.show":
            return _reply_arguments(await self._project_sessions_reply(entity_id))

        if action in {"projects.older", "projects.newer"}:
            project_id, _, mark = entity_id.partition("|")
            return _reply_arguments(
                await self._project_sessions_reply(
                    project_id, mark, older=action == "projects.older"
                )
            )

        if action == "launch.agents":
            return _reply_arguments(await self._profiles_reply(entity_id))

        if action == "launch.permissions.open":
            return _reply_arguments(await self._launch_permissions_reply(entity_id))

        if action == "launch.permissions":
            return _reply_arguments(await self.permission_question("launch", entity_id))

        if action == "launch.permissions.set":
            try:
                split_permission_entity(entity_id)
            except ValueError:
                return _reply_arguments(self._stale_projects())
            return _reply_arguments(await self._profiles_reply(entity_id))

        if action == "launch.profile":
            return await self._launch_reply(entity_id, token, message_id)

        if action == "launch.mode":
            entity_id, _, mode = entity_id.rpartition("|")
            return await self._launch_reply(
                entity_id, token, message_id, mode="worktree" if mode == "w" else "regular"
            )

        return _reply_arguments(self._stale_projects())
