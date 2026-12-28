"""The launch wizard's ends: the project list, and the agent choice that launches.

Between them stands the project's own screen (`project_sessions.py`), whose `New session` row
opens the agent choice. Each owns the rows it renders and what a row means when
it is chosen, so the position an event belongs to is decided by which screen is on top of the
stack rather than by an `if` chain re-reading a field.

**It was four, and it lost two steps, one per plan.** The optional label went first: a name
chosen before the launch is chosen before there is anything to look at, and nothing could
change it afterwards — so the surface asked for a name at the one moment the owner knew least,
and then never asked again. Naming a session now lives on the session, as the detail's Rename
row, which is also where the bot has always done it; `telegram/service.py` records the same
decision for the same reason. `label_or_error` and `LabelWithinBound` outlived the step and
belong to that entry now.

**Then the review step went, and losing the label is why it could.** That position existed to
protect a typed label from an escape that would clear it. Without one it held two list
selections, re-pickable in two keystrokes, and guarded nothing at all — while a resume, which
commits to the same kind of act, had no equivalent position. DEC-033 says a step the
other surface does not have is a step to remove. `ProfilesScreen` inherited what actually
belonged to the *act* rather than to the position: the sentence naming the consequence, the
resting cursor that stops a repeated keypress committing, and the failure handling.

**`ProjectReviewScreen` in `project.py` is a different screen and stays**, and that asymmetry
is deliberate rather than an oversight: it holds a *typed* project name that `NameScreen.populate`
also clears, so its work is still work escape cannot give back. It is therefore the one
remaining subclass of `GatheredSelectionScreen` — the class stays because the screen that needs
it needs it, not because two screens once shared it.

**One back-path shortcut is deliberately gone**, and this is where the pair that `project.py`
refers back to was removed. Back at the review used to jump straight to the
agent list; on a real stack it is one level. Its sibling — Escape at the label jumping past the
agent choice to the project list — left with the label screen itself rather than being fixed.
Both subjects have now outlived the positions they were about, which is why this paragraph
names them in the past tense and no code enforces either.
"""

from __future__ import annotations

import contextlib
from dataclasses import replace
from typing import cast

from textual import events
from textual.binding import Binding
from textual.content import Content
from textual.timer import Timer
from textual.widgets import Input, OptionList
from textual.widgets.option_list import OptionDoesNotExist

from remote_agents.adapters.tui.model import _BACK
from remote_agents.adapters.tui.preferences import (
    ALPHABETICAL,
    PROJECT_ORDER_LABELS,
    RECENCY,
)
from remote_agents.adapters.tui.rows import project_row_content
from remote_agents.adapters.tui.screens.base import (
    AGE_TICK_SECONDS,
    NEVER_EMPTY,
    ChoiceScreen,
    row_width,
)
from remote_agents.application.project_catalog import (
    REGISTERED_GROUP,
    CatalogProject,
    search_catalogue,
)
from remote_agents.application.relative_time import age
from remote_agents.domain.models import ProfileId, ProjectId
from remote_agents.domain.profiles import PermissionPreset

#: What the status line says about each order, on the positions that describe the list in
#: their status (the dashboard puts the sessions' counts there instead). The sentence names the
#: order the list is in *and* the key, because the key is the only way to discover it.
_ORDER_SENTENCE = {
    RECENCY: "most recently used first. / filters, o for alphabetical.",
    ALPHABETICAL: "in alphabetical order. / filters, o for most recently used.",
}

#: The pane title's hint for each order -- `Projects · recent first · o toggles order`.
#:
#: The table moved to `preferences.py` when Settings grew a row saying the same words, and this
#: name is kept as the alias rather than replaced at its twenty-odd call sites: what the pane
#: calls an order and what the row calls it are now one object, so DEC-043 is satisfied by
#: identity instead of by two tables agreeing.
_ORDER_TITLE = PROJECT_ORDER_LABELS

PROJECTS_HINT = "enter choose · / filter · o order"
"""The keymap under the status on the projects positions."""

PROJECTS_PLACEHOLDER = "filter projects"

#: How long the filter waits for the typing to stop before it re-searches the catalogue.
#: Every keystroke used to run `search_catalogue` over the whole catalogue and rebuild every
#: row, so a five-character word did that work five times and threw four of the answers away.
#: 120ms is under the ~200ms at which a pause starts to read as lag, and above a fast typist's
#: inter-key interval, so an ordinary word searches once.
_FILTER_DEBOUNCE = 0.12


#: A permissions row's key, before the id of the agent it is for.
_PERMISSIONS = "permissions:"


class ProjectsScreen(ChoiceScreen):
    """The resting position of the whole surface, and the bottom of the screen stack.

    It is the app's default screen rather than a pushed one, which is what makes "the stack
    can never empty" structural instead of a rule every back path has to remember.
    """

    empty_state = "No project matches that filter."

    position = "PROJECTS"
    filter_placeholder = PROJECTS_PLACEHOLDER
    can_refresh = True
    crumb = "Projects"

    DEFAULT_CSS = """
    ProjectsScreen #choices {
        border: round $secondary; text-wrap: nowrap; text-overflow: ellipsis;
    }
    """

    BINDINGS = [
        # Bare letters, which the redesign made affordable here: the keyboard now rests on the
        # *rows*, and `/` is how the owner reaches the filter -- so `o` is a key, not a typed
        # character, until they have pressed `/`, after which `Input` takes every printable key
        # first and `o` is once more a letter. `ctrl+t` stays as the hidden alias that works
        # from inside the filter too. Screen bindings, not app-level ones: they mean something
        # only where a project list is drawn. Hidden from the footer; the pane title carries
        # them, which is where they are true.
        Binding("slash", "focus_filter", "filter", show=False),
        Binding("o", "toggle_project_order", "order", show=False),
        Binding("ctrl+t", "toggle_project_order", "order", show=False),
    ]

    async def populate(self) -> None:
        # Before the first draw, not after it. `ChoiceScreen.on_mount` awaits this method and
        # renders nothing itself, so the ordering the app applies here is in place for the
        # very first list the owner sees -- see `RemoteAgentsTui.ensure_catalogue_ordered`
        # for why the app's own `on_mount` is the wrong hook. Idempotent, so the screens that
        # subclass this one do not each re-order the same snapshot.
        await self.tui.ensure_catalogue_ordered()
        self.render_projects()
        self.set_interval(AGE_TICK_SECONDS, self._tick_project_ages)

    async def on_reveal(self) -> None:
        """Come back to a clean list after a flow, and to the list you left after an excursion.

        **Two ways of arriving here, and they were the same code until the Alt layer made the
        difference visible.** Backing out of a *flow* — the owner chose a project, walked into
        the agent list, and came back — lands on a clean, unfiltered list with the keyboard on
        the rows. That is deliberate and pinned: the query was one they had finished with, and a
        bare pop would return them to a narrowed list with no sign of why. `test_returning_to_
        the_project_list_clears_the_filter_and_rests_on_the_rows` is its argument in full.

        An **excursion** is not that. An F-key opens a session detail about a row in *another*
        pane and Escape comes straight back; the owner never left this list, never finished with
        their query, and did not choose anything here. Clearing the filter there is the same
        defect as clearing it on Ctrl+R, which `refresh_contents` already refuses on the grounds
        that a key which does not leave the position has no business discarding what the list is
        narrowed by. The Stage 3 gate requires exactly this state to survive.

        So the two are told apart by a mark the F-key sets and this consumes, rather than by
        this method guessing from what happens to be on the stack.
        """
        from textual.widgets import Input

        if not self.consume_excursion():
            self.render_projects()
            return
        entry = self.query_one("#filter", Input)
        self.render_projects(entry.value, keep_focus=True)
        entry.focus()

    async def refresh_contents(self) -> None:
        """Re-read the catalogue, so a project another process created becomes selectable.

        This is what Ctrl+R has always done, and it belongs here because here is the only
        place it was ever *for*: the catalogue is what this screen renders. On a failed read
        the rows are deliberately left alone — the catalogue already drawn is stale, not
        wrong, and blanking it would take away projects the owner can still launch.
        """
        from textual.widgets import Input

        # Keep whatever the owner has typed. `render_projects()` defaults to clearing the
        # filter and moving the keyboard, which is right on the way *back* into this screen
        # and wrong here: Refresh does not leave the position, so it has no business
        # discarding the query the list is currently narrowed by. The stage's own rule
        # exempts this filter from the flow-jump protection on the grounds that leaving is
        # the ordinary thing to do here — an argument that does not reach a key which stays.
        query = self.query_one("#filter", Input).value
        # Consume any search the last keystroke scheduled. Without this, Ctrl+R pressed inside
        # the debounce window leaves that timer to fire after this render and run one more
        # `search_catalogue` over the same query — the duplicate work the debounce exists to
        # remove, reintroduced by the key whose whole job is to re-read once.
        self._flush_filter()
        if not await self.tui.reload_catalogue():
            self.announce("The project catalogue could not be re-read. Check this host.")
            return
        self.render_projects(query, keep_focus=True)

    def render_projects(self, query: str = "", *, keep_focus: bool = False) -> None:
        """Draw the catalogue, filtered by whatever is typed in the filter input.

        **The keyboard rests on the rows, and `/` takes it to the filter** -- the redesign's
        arrangement, and a reversal of the one before it, which focused the filter on every
        render so typing filtered at once. That is what made every bare letter unavailable as a
        key here; with the rows holding the keyboard, `o` toggles the order and `/` is one
        keystroke from filtering, which is what the hint row (and, on the console's pane, the
        footer line under the list) advertises.

        Three columns: the name, `registered`/`unregistered`, and the project's last-launch age
        against the right edge, muted, from the same usage read that ordered the list
        (`RemoteAgentsTui.project_last_used`).
        Laid out to the pane's measured width, so the rows are redrawn on resize.
        """
        if not self.showing:
            return
        catalogue = self.tui.catalogue
        projects = search_catalogue(catalogue, query) if query else catalogue
        # A registry that could not be read lists nothing, which must not read as a filter
        # that matched nothing.
        problem = None if query else self.tui.registry_problem
        self.empty_state = problem or type(self).empty_state
        entry = self.query_one("#filter", Input)
        entry.display = True
        entry.placeholder = PROJECTS_PLACEHOLDER
        choices = self.query_one("#choices", OptionList)
        self.set_pane_title(
            choices,
            f"Projects[$text-muted] {len(projects)} · {_ORDER_TITLE[self.tui.project_order]}[/]",
        )
        self._project_width = row_width(choices) or None
        self._drawn_projects = {project.opaque_id: project for project in projects}
        self._project_ages = self._drawn_project_ages()
        self._marked_project = None
        self._describe_projects(len(projects))
        self.show_choices(
            tuple((project.opaque_id, self._project_prompt(project)) for project in projects),
            focus=not keep_focus,
        )
        self._repaint_project_marker()
        if not keep_focus:
            entry.value = ""

    def _project_prompt(self, project: CatalogProject, *, marked: bool = False) -> Content:
        return project_row_content(
            project.name,
            project.group == REGISTERED_GROUP,
            self.tui.project_last_used.get(project.opaque_id),
            self._project_width,
            marked=marked,
        )

    def _drawn_project_ages(self) -> tuple[str, ...]:
        used = self.tui.project_last_used
        return tuple(
            "" if (when := used.get(key)) is None else age(when) for key in self._drawn_projects
        )

    def _tick_project_ages(self) -> None:
        """Re-render the drawn rows in place when a last-launch age has moved on; nothing is read.

        A project launched into seconds ago reads `5s ago`, and the list is refilled only when
        the catalogue is, so without this the age stood still while it grew wrong. In place, as
        the marker repaint does, so the cursor never moves.
        """
        if not (self.showing and self._drawn_projects):
            return
        ages = self._drawn_project_ages()
        if ages == self._project_ages:
            return
        self._project_ages = ages
        choices = self.query_one("#choices", OptionList)
        for key, project in self._drawn_projects.items():
            with contextlib.suppress(OptionDoesNotExist):
                choices.replace_option_prompt(
                    key, self._project_prompt(project, marked=key == self._marked_project)
                )

    def _repaint_project_marker(self) -> None:
        """Move the `▸` onto the row the cursor is on, in place, as the sessions list does.

        Only the two rows that change are re-rendered (`replace_option_prompt`), so the list is
        never refilled from a highlight handler and the cursor never moves under the owner.
        """
        if not self.showing:
            return
        choices = self.query_one("#choices", OptionList)
        index = choices.highlighted
        key = None
        if index is not None:
            # Read from the list a moment ago, but a refill can still leave it behind; a row
            # that has gone is nothing marked, as in the loop below.
            with contextlib.suppress(OptionDoesNotExist):
                key = choices.get_option_at_index(index).id
        if key == self._marked_project:
            return
        for row, marked in ((self._marked_project, False), (key, True)):
            project = self._drawn_projects.get(row or "")
            if project is None:
                continue
            # A row this screen drew may not be in the list any more: a repeated key is
            # dropped on fill, and a later fill replaces the list outright.
            with contextlib.suppress(OptionDoesNotExist):
                choices.replace_option_prompt(row, self._project_prompt(project, marked=marked))
        self._marked_project = key if key in self._drawn_projects else None

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "choices":
            self._repaint_project_marker()

    def _describe_projects(self, count: int) -> None:
        """The status and hint for a position whose whole content is the project list.

        The active order is named in words and the region takes no severity: DEC-010 is
        explicit that colour is a second signal and never the only one, and an order is a
        fact about the list rather than a condition to report. `DashboardScreen` overrides
        this to say nothing -- its status carries the sessions' counts.
        """
        if self.framed:
            # The frame's title carries the count and the order, and the footer line the keys.
            self.set_status("", hint="")
            return
        order = _ORDER_SENTENCE[self.tui.project_order]
        self.set_status(
            f"Choose a project — {count} available, {order}",
            hint=PROJECTS_HINT,
        )

    def action_focus_filter(self) -> None:
        """`/`: hand the keyboard to the filter. Enter, down or escape hand it back."""
        self.query_one("#filter", Input).focus()

    def key_escape(self, event: events.Key) -> None:
        """Escape inside the filter returns to the rows, keeping the query.

        Only while the entry holds the keyboard: everywhere else escape is the app's `back`,
        which this handler must not swallow. Guarded exactly as `key_down` is.
        """
        entry = self.query_one("#filter", Input)
        if not entry.has_focus:
            return
        event.stop()
        event.prevent_default()
        self._flush_filter()
        self._enter_results()

    def on_resize(self, event: events.Resize) -> None:
        """Lay the two columns out again for the new width, keeping query and keyboard."""
        if not self.showing:
            return
        found = self.query("#filter")
        if not found:
            return
        self.render_projects(found.first(Input).value, keep_focus=True)

    async def action_toggle_project_order(self) -> None:
        """Swap the order, keep the query, and say which order is now in force.

        `keep_focus=True` for the reason Refresh was corrected by: this key does not leave the
        position, so it has no business discarding what the owner has typed in the filter --
        or moving the keyboard out of it.
        """
        query = self.query_one("#filter", Input).value
        # Consume any search the last keystroke scheduled, for the reason `refresh_contents`
        # does: a timer armed inside the 120ms debounce would otherwise fire after this render
        # and re-search the same query, which is the duplicate work the debounce exists to
        # remove. Harmless here -- the redundant render would use the same query and the new
        # order -- but the two methods share one contract ("keep the query, do not move the
        # keyboard") and an asymmetry between them is how the two quietly diverge.
        self._flush_filter()
        await self.tui.switch_project_order()
        self.render_projects(query, keep_focus=True)

    def __init__(self) -> None:
        super().__init__()
        #: The scheduled re-search, kept so the next keystroke can cancel it.
        self._filter_timer: Timer | None = None
        #: What that scheduled search will look for. Held separately from the timer because
        #: the two ways out of the filter — enter and down — have to apply it *now* rather
        #: than wait, and they need the query to do it.
        self._pending_query: str | None = None
        #: What the last draw laid out, so the cursor's marker can be moved without a refill.
        #: Per instance: a class-level `{}` would be one dict shared by every projects screen.
        self._drawn_projects: dict[str, CatalogProject] = {}
        self._project_width: int | None = None
        self._marked_project: str | None = None
        #: The last-launch ages the drawn rows carry (`_tick_project_ages`).
        self._project_ages: tuple[str, ...] = ()

    def on_input_changed(self, event: Input.Changed) -> None:
        """Schedule the re-search, replacing any the previous keystroke scheduled.

        Cancel-and-reschedule is cancel-on-re-entry, which DEC-008 forbids in this adapter —
        but the decision's own text carves out exactly this case ("a debounced filter or a
        catalogue refresh"), because what is abandoned here is a *read* whose answer is
        already stale. What DEC-008 actually forbids is Textual's cancel-on-re-entry worker
        mode — the `exclusive` flag on a `@work` group. So this is a `Timer`: the behaviour
        the decision permits, without the worker mode it does not.

        **Corrected at Task 2.1's Tier-1 review.** This paragraph used to claim the decision
        "enforces that with an unconditional grep for the literal flag assignment", and that
        the sentence had been written around the token to avoid tripping that sweep. **No such
        check exists** — searched across `tests/architecture/` and the whole tree, the flag
        appears only in prose like this and in `run_worker`/`@work` calls that never pass it.
        The claim was also self-refuting, since the sentence making it names the token twice.
        DEC-008 is held by review and by comments like this one, which is a weaker guarantee
        than the old wording promised and is the one actually in force.
        """
        event.stop()
        self._pending_query = event.value
        if self._filter_timer is not None:
            self._filter_timer.stop()
        self._filter_timer = self.set_timer(_FILTER_DEBOUNCE, self._apply_pending_filter)

    def _apply_pending_filter(self) -> None:
        self._filter_timer = None
        query, self._pending_query = self._pending_query, None
        if query is None:
            return
        # `render_projects` returns early when the screen is no longer showing, which is what
        # keeps a timer that outlives a navigation from repainting a position the owner left.
        self.render_projects(query, keep_focus=True)

    def _flush_filter(self) -> None:
        """Apply a scheduled search immediately, because the owner is about to act on it.

        Without this the debounce introduces its own defect: type `oth`, press down inside the
        120ms, and the keyboard lands on rows that are still the *unfiltered* catalogue — so
        the row under the cursor is not the one the owner was looking at when they pressed.
        """
        if self._filter_timer is not None:
            self._filter_timer.stop()
        self._apply_pending_filter()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Move from the filter into the filtered list, so arrows and enter can pick."""
        event.stop()
        self._flush_filter()
        self._enter_results()

    def key_down(self, event: events.Key) -> None:
        """Down-arrow leaves the filter for the rows, which enter alone used to be able to do.

        `Input` binds no `down`, so the key bubbles from the focused entry to this screen and
        this handler is what it reaches. Guarded on the entry actually holding the keyboard:
        once focus is on the list, `OptionList` consumes `down` as cursor movement and never
        gets here.
        """
        entry = self.query_one("#filter", Input)
        if not entry.has_focus:
            return
        event.stop()
        self._flush_filter()
        self._enter_results()

    def _enter_results(self) -> None:
        choices = self.query_one("#choices", OptionList)
        if choices.options:
            choices.highlighted = 0
            choices.focus()


class ProfilesScreen(ChoiceScreen):
    """The curated agents, each named with the reason it cannot be launched here.

    **This is the launch flow's commit position**, and it became one when the review step
    between it and the launch was removed. That step guarded nothing: DEC-033 removed the
    label that gave it a reason to exist, and what was left was two list selections that
    escape gives back in two keystrokes. A resume has no equivalent position — choosing
    the conversation *is* its commit — which is the asymmetry DEC-033 says to resolve by
    removing the step the other surface does not have.

    Two things followed the act onto this screen rather than dying with the position that
    used to hold them, and both are load-bearing:

    - **The consequence is said before it happens.** A ready launch execs this process away
      (DEC-023), which is the largest thing this surface does, and the owner reads it on the
      screen that commits to it. The wording covers both routes because `attach_to` has more
      than one: with `TMUX` set it refuses to nest and prints the command instead, and an
      `execvp` that raises does the same.
    - **No repeated keypress commits here**, on either the success path or the failure path,
      and the two are guarded by different things. DEC-007's mitigation is why the list grows a
      Back row and rests on it (`render_profiles`); the app's `_leaving` flag is what refuses a
      second selection once a launch has succeeded. Neither covers a launch that *failed* —
      `_busy` is cleared before the FAILED return and `_leaving` is never set — so `choose`
      refuses any selection arriving while the cursor rests on nothing.
    """

    #: The curated profile list is the host's own configuration; a host offering none could
    #: not launch anything at all, so an empty agent list is a broken install, not a state.
    #: The Back row goes through `trailing` rather than `entries` for the reason
    #: `show_choices` gives: a list holding nothing but Back is empty in every sense the owner
    #: cares about, and passing it as data is how a screen silently opts out of its own empty
    #: state. `NEVER_EMPTY` is the honest answer here either way.
    empty_state = NEVER_EMPTY

    position = "PROFILES"
    #: No severity, per DEC-010: this is an instruction about what is about to happen, not a
    #: report of a condition. Inherited whole from the review position, whose own comment
    #: recorded that "or prints how to reach it" is not hedging but the other half of the
    #: truth — `docs/operator-runbook.md` treats running this surface inside tmux as ordinary.
    status = (
        "Choose an agent — a ready launch hands this terminal to the session's pane, "
        "or prints how to reach it."
    )

    @property
    def crumb(self) -> str:
        """The project this wizard is launching into — unless the trail already names it.

        The project's sessions stand between the project list and this screen, and their crumb
        is the project; repeating it here would make the trail say the same thing twice in a
        row, which is the exact defect the label step's crumb was once removed for. So this
        yields the project only when nothing beneath it already did — which today means the
        path where this screen is pushed without them (tests, and any future direct entry).
        """
        from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen

        stack = self.app.screen_stack
        index = stack.index(self) if self in stack else -1
        if index >= 1 and isinstance(stack[index - 1], ProjectSessionsScreen):
            return ""
        project = self.tui.selection.project
        return f"{project.area}/{project.name}" if project is not None else "Agent"

    async def populate(self) -> None:
        self.hide_entry()
        self._permission_defaults: dict[ProfileId, PermissionPreset] = {}
        settings = self.services.backend.permission_presets
        for profile_id in settings.profiles if settings is not None else ():
            try:
                self._permission_defaults[profile_id] = await settings.read(profile_id)
            except Exception as error:
                self.announce(f"{settings.title(profile_id)} could not be read: {error}")
        self.render_profiles()

    async def on_reveal(self) -> None:
        await self.populate()

    def render_profiles(self, *, resting: bool = True) -> None:
        """Draw the agents, resting the cursor on the row that commits nothing.

        **The resting row is the whole of DEC-007's mitigation at this position**, and it
        arrived with the act. The old resume list went through the identical
        transformation when its own confirmation was removed, and its comment names the
        hazard in the words that apply here unchanged: two enters from the list before this
        one — one to arrive, one still queued — would otherwise start a session and exec this
        terminal away. The rule being applied is *no repeated keypress commits at a commit
        position*, not "review screens rest on Back"; whether the rows are data or actions
        does not enter into it.

        **The cost is one key**, and it depends on an upstream default worth naming: Down from
        the resting row reaches the first agent because Textual's `OptionList.action_cursor_down`
        goes through `find_next_enabled`, which *wraps*. `find_next_enabled_no_wrap` ships
        beside it, and were the widget ever to use that the first agent would be a full
        list-length away with nothing failing.

        `resting=False` — rest on **nothing** — is what the failure path asks for, and it is a
        different question from where the cursor rests on arrival. See `choose`.
        """
        entries = tuple(
            (
                profile.profile_id,
                self.services.offered_as(profile.profile_id)
                if profile.available
                else f"{self.services.offered_as(profile.profile_id)}"
                f"  (unavailable: {profile.blocked_reason})",
            )
            for profile in self.services.profiles
        )
        settings = self.services.backend.permission_presets
        if settings is not None:
            for profile in self.services.profiles:
                agent = ProfileId(profile.profile_id)
                if profile.available and agent in settings.profiles:
                    shown = self._picked(agent) or self._permission_defaults.get(agent)
                    entries += (
                        (
                            f"{_PERMISSIONS}{agent}",
                            f"{settings.title(agent)} · {settings.value_label(agent, shown)}",
                        ),
                    )
        if self.services.backend.schedules is not None and self.tui.selection.project is not None:
            # Beside launching, not instead of it: the same agents, started later (DEC-114).
            entries += (("schedule", "Schedule a session"),)
        self.show_choices(
            entries,
            highlight=len(entries) if resting else None,
            trailing=((_BACK, "Back"),),
        )

    def _picked(self, profile_id: ProfileId) -> PermissionPreset | None:
        """The preset picked for this agent for this launch, or None for its default."""
        return self.tui.selection.permissions.get(profile_id)

    def _resting_on_nothing(self) -> bool:
        """Whether the list is drawn with no row under the cursor.

        Read from the widget rather than tracked in a flag, so it cannot disagree with what is
        on screen. Answers `False` when the list has not been filled yet — a screen with no
        `#choices` yet has nothing queued against it either, and raising `NoMatches` out of a
        message handler would exit the app.
        """
        choices = self.query("#choices")
        if not choices:
            return False
        return cast(OptionList, choices.first()).highlighted is None

    async def choose(self, key: str) -> None:
        if key == _BACK:
            # Kept beside the central `_BACK` branch in
            # `ChoiceScreen.on_option_list_option_selected` rather than left to it, for the
            # reason that branch's own comment gives: `choose` is called directly, by tests
            # and by `after_command`, without passing through the handler at all.
            await self.tui.go_back()
            return
        if self._resting_on_nothing():
            # **A commit position commits the row the cursor is on, and nothing else.**
            #
            # This is what makes the failure re-render below load-bearing rather than
            # cosmetic. One terminal read can carry several Enters — key autorepeat, a double
            # tap, buffered stdin over a laggy link — and the driver parses them into key
            # events posted back to back, so every one of them is turned into its own
            # selection *before* the first handler runs. Each selection carries the agent row
            # it was built from, so moving the cursor does not disarm the ones already queued;
            # only refusing them here does.
            #
            # The success path never needed this: `_leave` sets `_leaving`, `busy` reads it,
            # and it is never cleared. The failure path has no such guard —
            # `RemoteAgentsTui.launch` clears `_busy` in a `finally` that runs *before* its
            # FAILED return — so the second of a queued pair met an open guard and launched a
            # second agent into the same project, with a different idempotency key, while the
            # owner was reading a toast about the first. Pinned by
            # `test_two_queued_enters_on_a_failed_launch_start_exactly_one_session`.
            #
            # Deliberately *not* fixed by holding `_busy` open: that flag means "a command is
            # in flight", and after a failed launch none is. The true statement is about the
            # cursor, so that is what is checked.
            return
        if key.startswith(_PERMISSIONS):
            from remote_agents.adapters.tui.screens.permissions import PermissionsScreen

            agent = ProfileId(key.removeprefix(_PERMISSIONS))
            settings = self.services.backend.permission_presets
            if settings is None or agent not in settings.profiles:
                self.announce("Launch permissions are unavailable.")
                return
            try:
                current = self._picked(agent) or await settings.read(agent)
            except Exception as error:
                self.announce(f"Launch permissions could not be read: {error}")
                return

            async def save(value: PermissionPreset | None) -> None:
                picks = {k: v for k, v in self.tui.selection.permissions.items() if k != agent}
                if value is not None:
                    picks[agent] = value
                self.tui.selection = replace(self.tui.selection, permissions=picks)

            await self.advance_to(
                PermissionsScreen(
                    current,
                    save,
                    allow_inherit=True,
                    choices=settings.choices(agent),
                    title=settings.title(agent),
                    lacks=settings.lacks(agent),
                )
            )
            return
        if key == "schedule":
            from remote_agents.adapters.tui.screens.schedule import ScheduleScreen

            if self.tui.selection.project is not None:
                await self.advance_to(ScheduleScreen(self.tui.selection.project))
            return
        profile = next((item for item in self.services.profiles if item.profile_id == key), None)
        if profile is None or not profile.available:
            reason = profile.blocked_reason if profile is not None else "unknown profile"
            self.announce(f"That agent cannot be launched here: {reason}", severity="warning")
            return
        agent = ProfileId(profile.profile_id)
        self.tui.selection = replace(
            self.tui.selection,
            profile=profile,
            shown_permission=self._picked(agent) or self._permission_defaults.get(agent),
        )
        project = self.tui.selection.project
        if project is not None and await self.services.backend.sessions.worktree_offered(
            ProjectId(project.opaque_id)
        ):
            # Another session is live on this project: ask where this one works before
            # launching it (BL-116). A lone launch stays this one keypress.
            await self.advance_to(LaunchModeScreen())
            return
        failure = await self.tui.launch()
        if failure is None:
            return
        # Re-render before reporting, so the cursor leaves the agent row and a second enter
        # cannot re-issue a launch nobody deliberately chose. **The reasoning is inherited
        # from the review position and was never about it**: `RemoteAgentsTui.launch` clears
        # `_busy` in a `finally`, so the guard is open again the moment a failure returns.
        #
        # Rested on **nothing** rather than on Back, which is where arrival rests. Back is a
        # legal place for the cursor to sit and a terrible place to *move* it to: a queued
        # enter would then walk the owner out of the flow, away from a status line holding
        # the attach command they may need in a minute. `SessionsScreen._draw_listing` takes
        # the same option for the same reason — a list whose keys act on a live session may
        # not have its cursor moved by anything but the owner.
        #
        # **It does not reset the status**, and the predecessor's comment here said it did.
        # `render_review` called `set_status` as part of re-rendering; `render_profiles` does
        # not, and neither does `show_choices`. Harmless today — the failure's own status is
        # written on the next line either way — but it stated an ordering constraint that does
        # not exist, which is the kind of thing a later reorder trusts. Found by the Stage 1
        # gate's second review pass, which measured it rather than reading it.
        self.render_profiles(resting=False)
        # Deliberately *not* severity-coloured, and this is the closest call of the five sites
        # considered. `failure.status` is the half the owner may still need in a minute: the
        # attach command, or where to go next. Some values of it do report a condition
        # ("Nothing was started"), which is the argument for colouring it; against that, the
        # *why* already goes to a toast under the region split, and colouring a string whose
        # content varies would mean the same region is sometimes an explanation and sometimes
        # an instruction, in the same colour.
        self.set_status(failure.status)
        self.announce(failure.explanation)


class LaunchModeScreen(ChoiceScreen):
    """Another session is working in this project: share its folder, or work in a worktree
    and branch of its own (BL-116). Pushed by `ProfilesScreen` only on contention.

    **The launch's commit position when it is shown**, so it takes `ProfilesScreen`'s two
    guards with it. On arrival the list rests on Back, so a held enter reaching this screen
    goes back rather than launching (enters already queued on the agent list are dropped by
    `advance_to`, which pushes only from a showing screen). After a failure it rests on
    nothing and refuses a selection made there, since `_busy` is clear again by then.
    """

    empty_state = NEVER_EMPTY

    position = "MODE"
    crumb = "Mode"
    status = (
        "Another session is working in this project. Share its folder, or give this one "
        "its own worktree and branch?"
    )

    async def populate(self) -> None:
        self.hide_entry()
        self.render_modes()

    def render_modes(self, *, resting: bool = True) -> None:
        """Draw the two modes, resting on Back on arrival and on nothing after a failure."""
        entries = (("regular", "Shared folder"), ("worktree", "Own worktree"))
        self.show_choices(
            entries,
            highlight=len(entries) if resting else None,
            trailing=((_BACK, "Back"),),
        )

    async def choose(self, key: str) -> None:
        if key == _BACK:
            await self.tui.go_back()
            return
        choices = self.query("#choices")
        if choices and cast(OptionList, choices.first()).highlighted is None:
            # A queued enter after a failure, as `ProfilesScreen.choose` refuses one.
            return
        if key not in ("regular", "worktree"):
            return
        failure = await self.tui.launch(mode=key)
        if failure is None:
            return
        self.render_modes(resting=False)
        self.set_status(failure.status)
        self.announce(failure.explanation)
