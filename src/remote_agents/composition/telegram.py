"""Compose the Telegram service boundary over the shared backend."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path

from remote_agents import __version__
from remote_agents.adapters.agents.registry import (
    adopt_templates,
    profile_composers,
    profile_glyphs,
    profile_limit_screens,
    profile_names,
    profile_reported_kinds,
    profile_resume_checks,
    profile_trust_dialogs,
    profiles_keeping_a_draft,
    profiles_that_roll_over_with_a_note,
    profiles_watched_by_title,
    profiles_with_finished_events,
    provider_descriptors,
)
from remote_agents.adapters.agents.reported_roots import FileReportedRoots
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.callback_state_store import SQLiteCallbackStateStore
from remote_agents.adapters.sqlite.chat_view_store import SQLiteChatViewStore
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.expiring_notices import SQLiteExpiringNoticeStore
from remote_agents.adapters.sqlite.interrupted_resumes import SQLiteInterruptedResumes
from remote_agents.adapters.sqlite.limit_stop_store import SQLiteLimitStopStore
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.sqlite.standing_notification_store import (
    SQLiteStandingNotificationStore,
)
from remote_agents.adapters.sqlite.trust_notifications import SQLiteTrustNotificationStore
from remote_agents.adapters.telegram import FRONTEND
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.screen_check import (
    JsonScreenCheckLedger,
    TmuxScreenChecker,
    installed_agents,
)
from remote_agents.adapters.workflow.roots import acceptable_root
from remote_agents.application.activity import CodexApprovalWatcher
from remote_agents.application.interrupted_resume import resume_checks
from remote_agents.application.limit_lifts import LimitLiftWatcher
from remote_agents.application.limit_resume import LimitResume
from remote_agents.application.limit_stops import LimitScreenWatcher, LimitStopClassifier
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.application.reconcile import ReconciliationService, SessionLocks
from remote_agents.application.rollover import rollover_notice_settled
from remote_agents.application.schedule_times import host_zone
from remote_agents.application.schedules import SchedulePass, limit_stopped_in, still_working_in
from remote_agents.application.screen_checks import ScreenCheckPass
from remote_agents.application.session_folders import SessionFolders
from remote_agents.composition.backend import (
    ProjectCatalogueProvider,
    compose_backend,
    generation_binder,
    require_frontend_capabilities,
    worktree_parts,
)
from remote_agents.composition.service import (
    ServiceComposition,
    build_permission_apply_pass,
    build_restart_resume,
    build_rollover_pass,
    build_thread_binder,
    build_worktree_cleanup,
    live_session_check,
)
from remote_agents.composition.tui import (
    _console_composer,
    _local_runtime,
    _resolve_profile_executable,
)
from remote_agents.config import (
    TelegramSecrets,
    read_claude_limits_source,
    read_cursor_limits_source,
    read_opencode_limits_source,
    read_resume_after_limit,
    read_resume_interrupted,
)
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_usage import AgentLimits
from remote_agents.ports.tmux_server import SOCKET_NAME
from remote_agents.production import ProductionPaths


async def _no_limits() -> tuple[AgentLimits, ...]:
    """The limits read of a backend that has none: every stop lifts on its schedule alone."""
    return ()


def _private_boundary(
    config,
    connection,
    paths: ProductionPaths,
    secrets: TelegramSecrets,
    *,
    ui_connection,
) -> ServiceComposition:
    """Compose the Telegram surface over **two** stores.

    `connection` is the domain store — sessions, their events, their activity, and the
    idempotency claims that cross processes. `ui_connection` is what this surface writes about
    itself: callback tokens, the live view's anchor, standing and trust notifications.

    They are separate because `StoreWatch` fingerprints a file. While the four stores below held
    the domain connection, minting a keyboard changed the watched bytes, the watcher published a
    change, and the open sessions page redrew — republishing its own change about thirty times a
    minute until Telegram flood-banned the bot. Keyword-only and required, because a default
    here would silently restore exactly that.
    """
    projects = ProjectCatalogueProvider(config.registry_path)
    # **One build of the descriptors for this whole composition**, with the owner's stated
    # ceiling, threaded into everything that folds them. Built here rather than left to each
    # caller because a descriptor constructs its vertical's collaborators — Claude's usage
    # reader among them — so three unthreaded folds meant three throwaway readers carrying this
    # project's assumed context window instead of the owner's number (DEC-061). `compose_backend`
    # makes the same build for the same reason; the gate evaluator found that fixing it there
    # left both production paths untouched, because each hands `compose_backend` a runtime it
    # had already built.
    descriptors = provider_descriptors(
        claude_context_window=(
            config.claude_context_window if config.claude_context_window_stated else None
        ),
        claude_context_window_stated=config.claude_context_window_stated,
        claude_limits_path=paths.claude_limits_path,
        claude_context_directory=paths.claude_context_directory,
        # The file the config was loaded from, not `paths.config_path`: `--config` can name
        # another, and the switch must be read back from the one the owner is editing.
        claude_limits_switch=partial(read_claude_limits_source, config.path or paths.config_path),
        claude_home=paths.home,
        # Off unless the owner switched it on: the read uses the Cursor CLI's own login.
        cursor_limits_switch=partial(read_cursor_limits_source, config.path or paths.config_path),
        cursor_home=paths.home,
        opencode_limits_switch=partial(
            read_opencode_limits_source, config.path or paths.config_path
        ),
        opencode_home=paths.home,
    )
    # One git boundary and one set of worktree rows for this process (DEC-046), handed to
    # `compose_backend` so every later reader in this process gets this pair, not its own.
    # Built before the runtime because the terminal asks it where each pane starts.
    worktrees = worktree_parts(connection)
    runtime = _local_runtime(
        config,
        paths,
        projects.paths,
        descriptors,
        folder_for=SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
        # The service manages the production server whatever `$TMUX` it inherited (DEC-144).
        socket_name=SOCKET_NAME,
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )
    terminal = runtime.terminal
    store = SQLiteSessionStore(connection)
    # One lock map, shared by the two objects that write session state. See the note on the
    # ReconciliationService below: this single binding is the fix, and two instances here
    # would look identical and repair nothing.
    locks = SessionLocks()
    # **The bot arranges the console too, for one operation only: stepping it aside before a
    # stop destroys a pane.** Without this the owner stopping a displayed session from their
    # phone left the agent's pane to be killed *inside* the console window, so the console sat
    # a pane short — sessions and feed stretched across the whole width — until its next
    # reload put the projects surface back, up to ten seconds later.
    #
    # This is the half of DEC-005 that is answered rather than accepted. Its premise was one
    # writer over the panes by construction, and what made a second one safe is
    # `console_lock`: both composers are built by `_console_composer`, so both name the same
    # lock file, and neither decides from a reading the other is about to invalidate. The bot
    # never *builds* a console — nothing here calls `ensure` — and `hide` degrades to nothing
    # on a host with no console at all, which is every host that has not run `remote-agents`.
    console = _console_composer(runtime.gateway, paths.home)
    # The one backend this process hands its frontend (ARCH-B1). `locks` and the console
    # hide are the service's own wiring and go in here; the reconciler and approval watcher
    # below are not the frontend's to drive and stay outside it (ARCH-B3).
    backend = require_frontend_capabilities(
        FRONTEND,
        compose_backend(
            config,
            connection,
            paths,
            projects=projects,
            runtime=runtime,
            # The same store the reconciler and approval watcher below are given. Inert
            # today -- SQLiteSessionStore holds only its connection -- but two instances
            # where there was one stops being inert the moment it gains a cache or a
            # statement pool, and this composition is the one place all three consumers are
            # meant to agree.
            store=store,
            locks=locks,
            hide_in_console=console.hide,
            worktrees=worktrees,
        ),
    )
    # Named rather than inlined, because the serve loop needs the pass the factory built: the
    # boundary owns it (it speaks through the live view and mints against the same callbacks),
    # and `ServiceComposition` is what puts it on a clock.
    finishing = profiles_with_finished_events(descriptors)
    # The markers the agents' hooks write into the spool (BL-108, DEC-104): the relay's sweep
    # ends those of sessions that are gone, and the service's fast check reads which to re-check.
    turn_markers = FileTurnMarkers(paths.activity_directory)
    relay = PromptRelay(
        terminal,
        SQLiteQueuedPromptStore(ui_connection),
        store,
        queues_for=lambda profile: str(profile) in finishing,
        turn_markers=turn_markers,
        stuck=backend.pane_reconnect.stale,
    )
    boundary = build_private_bot(
        secrets.owner_user_id,
        secrets.owner_chat_id,
        # The durable store, not the in-memory default: a restart used to void every
        # button in the chat, and only this half of the pair actually fixes that.
        callbacks=SQLiteCallbackStateStore(ui_connection),
        # And the durable anchor for the same reason: a restart that forgot which
        # message the live view is would send a second one and leave the first above it,
        # still holding buttons that — since Stage 1 — still resolve.
        anchors=SQLiteChatViewStore(ui_connection),
        # And the durable standing notifications, which close the other half of that
        # same defect. A restart that forgot which message a session's notification is
        # sent a *second* one on the session's next report and left the first above the
        # live view — observed in the chat on 2026-08-20, when the 21:23 restart turned
        # one session's alert into one message above the menu and one below.
        standing=SQLiteStandingNotificationStore(ui_connection),
        # The whole backend, not five of its fields taken out and handed over one at a
        # time. `catalogue` and `max_label_length` came through here too and are on it;
        # the boundary seeds its render copy of the first from `Backend.catalogue`.
        backend=backend,
        # Profiles come off the backend like everything else now. They were a separate
        # argument for as long as `Backend.profiles` held the domain type and this
        # surface needed its own narrowing; `compose_backend` does that narrowing once,
        # so the line that used to be the plausible-looking mistake is the correct one.
        profiles=backend.profiles,
        # Each curated profile's mark, folded here rather than looked up at render time.
        # The registry is the one module that may import every vertical (ARCH-02/ARCH-04),
        # and the bot is one that may import none, so the mapping is built on this side of
        # that line and handed over — the same shape `usage_readers` is folded in with.
        glyphs=profile_glyphs(descriptors),
        # Each curated profile's name, folded and handed over for the same reason as the
        # marks: the verticals declare it and this surface imports none of them (BL-101).
        names=profile_names(descriptors),
        # The other provider fact this surface is handed rather than knowing: which
        # profiles it may offer *both* answers to. Read off the same registry as the
        # marks, and the same mapping the terminal is given, so the button and the
        # keypress cannot disagree about who can be answered.
        trust_dialogs=profile_trust_dialogs(descriptors),
        project_page_size=config.project_page_size,
        # The durable home for the one standing trust question per session (migration 12).
        # Its absence is what a boundary without a trust pass looks like, so supplying it is
        # the whole of the wiring here.
        trust_store=SQLiteTrustNotificationStore(ui_connection),
        # The early-reset and failed-rollover messages that delete themselves, remembered in
        # the UI store so a restart cannot strand one in the chat.
        notice_store=SQLiteExpiringNoticeStore(ui_connection),
        # When a failed rollover's message is over before its hour: the rule is the pass's.
        rollover_settled=rollover_notice_settled(SQLiteRolloverStore(connection), store.get),
        # The prompt relay (DEC-099): its queue lives in the UI store (DEC-090), it types only
        # through the terminal both surfaces share, and it queues only for agents whose
        # "finished" event this service drains -- all read off the one descriptor set.
        message_relay=relay,
        relayable=frozenset(profile_composers(descriptors)),
    )
    limit_stops = SQLiteLimitStopStore(connection)
    # Beside the rollover pass that waits on it. Runs whether or not rollover is switched on: a
    # handoff the owner asks for by hand needs the binding as much.
    thread_binder = build_thread_binder(
        connection=connection,
        store=store,
        terminal=terminal,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
        notify=None if boundary.binding_notifier is None else boundary.binding_notifier.notify,
    )
    # Beside the binder it follows: a preset is applied to a thread the binder has named, and
    # automatic work waits on both.
    permission_apply = build_permission_apply_pass(
        connection=connection,
        store=store,
        descriptors=descriptors,
        activity_directory=paths.activity_directory,
        binder=thread_binder,
        notify=(
            None
            if boundary.binding_notifier is None
            else boundary.binding_notifier.notify_permissions
        ),
    )
    # The fire pass (DEC-114): launches through the one session use case, types through the
    # terminal's guarded send, and tells the owner through the boundary's notifier. Wired only
    # where the backend manages schedules, which `compose_backend` always does in production.
    schedule_pass = (
        None
        if backend.schedules is None
        or backend.sessions is None
        or boundary.schedule_notifier is None
        else SchedulePass(
            SQLiteScheduleStore(connection),
            launch=backend.sessions.launch,
            send=terminal.send_prompt,
            # Before its prompt: a first turn running for minutes could not be bound until it
            # ended, and a handoff inside that turn would refuse. And its permissions first:
            # the prompt is not typed into a session running on its provider's default (OD-2).
            ready=lambda session_id, profile_id: permission_apply.wait_ready(
                session_id, profile_id, tell=True
            ),
            limit_stopped=limit_stopped_in(store, limit_stops),
            working=still_working_in(store, turn_markers),
            notify=boundary.schedule_notifier.notify,
            zone=host_zone,
        )
    )
    return ServiceComposition(
        boundary,
        terminal,
        # Readiness is wired in deliberately: without it, reconciliation promotes any
        # FAILED session with a live pane to RUNNING, including one stopped dead on a
        # trust dialog it cannot answer. Observed in the wild 2026-08-14.
        #
        # The locks are shared with the SessionService above, and that sharing is the whole
        # fix for the InvalidTransition crashes: the reconciler runs on a timer beside the
        # service and writes `record_event` directly, so without a lock in common it would
        # overwrite the state of a session whose graceful stop is between its own two writes.
        # Constructing two SessionLocks here would type-check, run, and fix nothing.
        ReconciliationService(
            store,
            confirm_ready=terminal.confirm_ready,
            locks=locks,
            # A live `cursor-agent` pane with no generation yet is read after a restart.
            after_pass=generation_binder(connection, terminal).recover,
        ),
        # The profiles whose licence declares a pane-title watch beside the hook (DEC-063).
        CodexApprovalWatcher(
            store, terminal.pane_title, watched_profiles=profiles_watched_by_title(descriptors)
        ),
        paths.activity_directory,
        SQLiteActivityStore(connection),
        trust_notifier=boundary.trust_notifier,
        limit_reset_notifier=boundary.limit_reset_notifier,
        prompt_relay=relay,
        relay_announcer=boundary.announce_relayed,
        relay_notice_flush=boundary.flush_relay_notices,
        drain=locks.drain,
        turn_markers=turn_markers,
        hook_roster=backend.sessions.announce_sessions,
        live_session=live_session_check(store),
        # The limits read both surfaces share, and each vertical's own limit sentence: a limit
        # stop is given the window that stopped it before it is recorded or delivered.
        limit_classifier=(
            None
            if backend.limits is None
            else LimitStopClassifier(store, backend.limits, profile_limit_screens(descriptors))
        ),
        # Codex and Cursor Agent report no limit event, so their stop is read off the pane.
        limit_screen_watcher=LimitScreenWatcher(
            store,
            terminal.capture,
            profile_limit_screens(descriptors),
            reported=profile_reported_kinds(descriptors),
            # A stop already up at the first pass after a restart is reported when the record
            # has not seen it: its newest recorded stop says something else.
            history=SQLiteActivityStore(connection),
        ),
        # A stop whose limit lifted has its line retired from the bot's message, once. The same
        # shared limits read as the classifier; without one, stops lift on their schedule only.
        limit_lift_watcher=LimitLiftWatcher(
            store,
            limit_stops,
            backend.limits if backend.limits is not None else _no_limits,
            lambda stop: boundary.notifier.retire_line(
                stop.session_id, ActivityKind.LIMIT_REACHED, observed_at=stop.stopped_at
            ),
            # And, with the Settings switch on (its default), one nudge typed into the lifted
            # session through the terminal's guarded send -- never the owner's relay queue.
            resume=LimitResume(
                send=terminal.send_prompt,
                # A daemon that restarted while the session sat stopped has forgotten its
                # preset; it is applied again before the session is told to carry on.
                ready=permission_apply.wait_ready,
                enabled=_resume_switch(
                    backend.resume_after_limit, config.path or paths.config_path
                ),
                settled=lambda stop: boundary.notifier.line_settled(
                    stop.session_id, ActivityKind.LIMIT_REACHED, observed_at=stop.stopped_at
                ),
                amend=lambda stop, reason: boundary.notifier.retire_line(
                    stop.session_id,
                    ActivityKind.LIMIT_REACHED,
                    observed_at=stop.stopped_at,
                    note=reason,
                ),
            ),
            # Cursor keeps the owner's draft at its stop, so its lift is retired, never nudged.
            retire_only=profiles_keeping_a_draft(descriptors),
        ),
        schedule_pass=schedule_pass,
        schedule_notifier=boundary.schedule_notifier,
        # The same outcome rows the lift watcher writes, pruned daily by the service (BL-111).
        limit_stop_outcomes=limit_stops,
        # The rollover pass (DEC-115), built beside the loop that runs it. Wired only where the
        # backend has sessions, the switch and the rollover rows, which production always does;
        # the switch, read afresh each pass, keeps workflow rollovers idle until the owner turns
        # it on. A note rollover is walked whatever it says: the owner's press asked for it.
        thread_binder=thread_binder,
        binding_notifier=boundary.binding_notifier,
        # The screen check (2026-12-06): each new agent version is started in a throwaway home
        # with no login and its screens read; the alert is the bot's own notice.
        screen_check_pass=ScreenCheckPass(
            descriptors=descriptors,
            installed=partial(
                installed_agents,
                lambda executable: _resolve_profile_executable(executable, paths.home),
            ),
            checker=TmuxScreenChecker(paths.state_directory / "screen-checks"),
            ledger=JsonScreenCheckLedger(paths.state_directory / "screen-checks.json"),
            own_version=__version__,
            notify=boundary.screen_check_notifier.notify,
            resolve=boundary.screen_check_notifier.resolve,
        ),
        screen_check_notifier=boundary.screen_check_notifier,
        permission_apply=permission_apply,
        rollover_pass=(
            None
            if backend.sessions is None
            or backend.auto_rollover is None
            or backend.rollovers is None
            else build_rollover_pass(
                connection=connection,
                sessions=backend.sessions,
                terminal=terminal,
                binder=thread_binder,
                ready=permission_apply.wait_ready,
                enabled=backend.auto_rollover.read,
                project_paths=projects.paths,
                adopt_templates=adopt_templates(descriptors),
                note_rollable=profiles_that_roll_over_with_a_note(descriptors),
                notify=(
                    None
                    if boundary.rollover_notifier is None
                    else boundary.rollover_notifier.notify
                ),
                # The same gate `drain` shuts (DEC-046), held across each persist-and-act.
                operation=locks.operation,
                worktrees=worktrees.store,
                folders=worktrees.folders,
                # What `remote-agents session-id` recorded, by the same rule it wrote with.
                reported=FileReportedRoots(paths.activity_directory, accept=acceptable_root),
                refresh_projects=projects.add_new_projects,
            )
        ),
        rollover_notifier=boundary.rollover_notifier,
        # The worktree cleanup (BL-116), here and nowhere else: `serve` alone removes folders,
        # through the same git boundary and rows the launches use, inside the gate `drain`
        # shuts (DEC-046).
        worktree_cleanup=build_worktree_cleanup(
            connection=connection,
            git=worktrees.git,
            worktrees=worktrees.store,
            sessions=store,
            project_paths=projects.paths,
            operation=locks.operation,
        ),
        # The restart resume pass (DEC-127), run once by `serve` as a task beside polling: it
        # reads what a lost tmux server interrupted before the first reconcile ends it, resumes
        # through the one session use case, and nudges through the terminal's guarded send.
        restart_resume=(
            None
            if backend.sessions is None or backend.conversations is None
            else build_restart_resume(
                store=store,
                terminal=terminal,
                turn_markers=turn_markers,
                conversation_marks=FileConversationMarks(paths.activity_directory),
                started_marks=FileStartedMarks(paths.activity_directory),
                rollovers=SQLiteRolloverStore(connection),
                capabilities=backend.conversations.capabilities,
                outcomes=SQLiteInterruptedResumes(connection),
                resume=backend.sessions.resume,
                folder_of=worktrees.store.folder_for,
                bound_folder_of=(
                    None if worktrees.folders is None else worktrees.folders.folder_for
                ),
                # A turn that survived the pane is not nudged: the provider's own server says
                # it is still running, and only the provider can say (repair 2.3).
                working=backend.sessions.working,
                owned_profiles=frozenset(runtime.servers),
                # Grok reopens only an id its own record holds for that folder (Task 4.2).
                confirm=resume_checks(
                    profile_resume_checks(descriptors),
                    SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
                ),
                enabled=_restart_resume_switch(config.path or paths.config_path),
                notify=(
                    None if boundary.restart_notifier is None else boundary.restart_notifier.notify
                ),
                stopping=lambda: locks.draining,
                # The nudge waits for the resumed session's permissions (OD-2).
                ready=permission_apply.wait_ready,
                # Beside the store both processes share, so a second `serve` resumes nothing.
                lock_path=config.database_path.with_name("restart-resume.lock"),
            )
        ),
        restart_notifier=boundary.restart_notifier,
    )


def _restart_resume_switch(path: Path) -> Callable[[], Awaitable[bool]]:
    """The service's read of the restart switch: fresh, and off on any doubt -- it launches."""

    async def read() -> bool:
        return await asyncio.to_thread(read_resume_interrupted, path, when_unsure=False)

    return read


def _resume_switch(setting: object | None, path: Path) -> Callable[[], Awaitable[bool]]:
    """The service's read of the resume switch: fresh, and off on any doubt.

    Not the Settings row's read. That one draws the default for a file it cannot read; this one
    decides whether the service types into a pane, so a half-edited file reads as off
    (`read_resume_after_limit(when_unsure=False)`). A composition that wired no switch is off.
    """
    if setting is None:

        async def off() -> bool:
            return False

        return off

    async def read() -> bool:
        return await asyncio.to_thread(read_resume_after_limit, path, when_unsure=False)

    return read
