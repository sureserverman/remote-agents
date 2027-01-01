"""Compose the local terminal surface: runtime, console wiring, and the TUI context."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.adapters.agents.mode_changes import FileModeChanges
from remote_agents.adapters.agents.registry import (
    connected_resumes,
    launch_permissions,
    message_inboxes,
    profile_composers,
    profile_names,
    profile_pairing,
    profile_servers,
    profile_trust_dialogs,
    program_table,
    provider_descriptors,
    server_permissions,
    telemetry_launches,
)
from remote_agents.adapters.agents.turn_markers import (
    FileConversationMarks,
    FileStartedMarks,
    FileTurnMarkers,
)
from remote_agents.adapters.sqlite.activity_store import SQLiteActivityStore
from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.tmux.codec import attach_argv
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import (
    build_launch_profile,
    build_resume_profile,
    probe_profiles,
)
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, TmuxTerminal
from remote_agents.application.console import CONSOLE_BINDINGS, RecoveryReport
from remote_agents.application.session_folders import SessionFolders
from remote_agents.application.store_watch import StoreWatch
from remote_agents.composition.backend import (
    ProjectCatalogueProvider,
    compose_backend,
    require_frontend_capabilities,
    worktree_parts,
)
from remote_agents.composition.limits_source import limits_switch_from_config
from remote_agents.domain.cli_generation import declare_programs
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import ProfileCompatibility, closed_profiles
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.tmux_server import SOCKET_NAME, hosting_socket
from remote_agents.production import ProductionPaths

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LocalRuntime:
    """The terminal and profile availability every local surface composes identically."""

    terminal: TmuxTerminal
    # What the probe observed, before anything narrowed it. This used to sit beside a
    # `profiles` field holding the Telegram wizard's narrowing, which the local surface then
    # converted back -- two narrowings of one probe, free to diverge. `compose_backend` now
    # narrows this once into `Backend.profiles` and both surfaces read that.
    compatibility: tuple[ProfileCompatibility, ...]
    # The gateway the terminal wraps, carried separately so the composition root can wire
    # console capabilities (client switching) without widening the terminal port for a
    # concern that is presentation, not lifecycle.
    gateway: TmuxGateway
    # The servers this process owns, by profile. Carried for the same reason as the gateway:
    # answering an ask reads the same server the launch started, and a second owner would
    # trust a second set of records.
    servers: dict[str, AgentServers] = field(default_factory=dict)
    #: The host pairing a provider declares, when its installed generation has one.
    pairing: object | None = None
    #: What the probe resolved, kept so the backend can fold the same runtime declarations
    #: against the same executables, versions and environment the terminal was built with.
    executables: dict[ProfileId, Path] = field(default_factory=dict)
    versions: dict[ProfileId, str | None] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)


#: The variables a managed pane inherits from whatever composed the runtime.
#:
#: Deliberately tiny: the agent is launched through `os.execvpe`, which *replaces* the
#: environment rather than adding to it, so this tuple is the whole world the process gets.
#:
#: The second row is the owner's login session, by address only: the user bus (`systemctl
#: --user`, the keyring), the display (a password dialog on the desktop) and the SSH agent.
#: Without them an agent could reach none of these, while a shell the owner opened by hand
#: could (DEC-158). Each names a socket or a file this user can already open, so none is a
#: secret. A composer that has no such variable passes none on, as with `COLORTERM`. The
#: values are the composer's own, read when it started: a service started before the desktop
#: session exported its display has none to give.
#:
#: Pi's continuation switches are non-secret feature flags: without them a Pi plan run started
#: from a managed pane stops early where the same run in a terminal continues (BL-201).
_INHERITED_ENVIRONMENT = (
    "HOME", "LANG", "LC_ALL", "PATH", "TERM", "COLORTERM",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
    "SSH_AUTH_SOCK",
    "PI_PLAN_CONTINUE", "PI_PLAN_CONTINUE_MAX", "PI_PLAN_CONTINUE_HOOK_TIMEOUT",
)  # fmt: skip

#: What `TERM` becomes when the composing process has none, and the values that count as none.
#:
#: `execvpe` replacing the environment is also why tmux's own `default-terminal` never reaches
#: the agent: tmux sets `TERM` for the shell it spawns, the fixed runner then execs over it
#: with exactly the mapping above, and whatever tmux set is gone. So the value here is the
#: only `TERM` an agent ever sees.
#:
#: The bot is a **systemd user service**, and a systemd service has no controlling terminal
#: and therefore no `TERM`. The local surface is a TUI and always has one. That single
#: difference is why a session launched from the bot rendered in white while the identical
#: session launched from the TUI rendered in colour: with `TERM` absent, every agent CLI's
#: colour detection (`supports-color`, and the equivalents in the Rust and Go CLIs) reports no
#: capability and falls back to monochrome. Verified against the stored launch intents on this
#: host — bot-launched intents carried no `TERM` key at all, TUI-launched ones carried
#: `xterm-256color` — rather than inferred from the symptom.
#:
#: `xterm-256color` because it is the entry the TUI-launched panes were already proving works,
#: and because it is present in the base terminfo database of every platform this project
#: supports. `dumb` is treated as absent for the same reason it exists: it is the value a
#: process announces when it knows nothing about its terminal, and a pane on this socket
#: always has one.
_DEFAULT_TERM = "xterm-256color"
_COLOURLESS_TERMS = frozenset({"", "dumb", "unknown"})


def _curated_environment(source: Mapping[str, str]) -> dict[str, str]:
    """Return the launch environment every managed pane gets, with a usable `TERM` guaranteed.

    `COLORTERM` is inherited but never invented: it is the terminal's own claim about truecolour
    support, and a composing process that has one is passing on something it was told. Asserting
    it on behalf of a service that has no terminal would be this function guessing at a
    capability instead of supplying a missing default.
    """
    environment = {name: source[name] for name in _INHERITED_ENVIRONMENT if name in source}
    if environment.get("TERM", "").strip().lower() in _COLOURLESS_TERMS:
        environment["TERM"] = _DEFAULT_TERM
    return environment


def _surface_socket(environment: Mapping[str, str] | None = None) -> str:
    """The tmux server this process drives: the one it runs inside, else production.

    Read from `$TMUX` rather than fixed, so a surface inside a disposable `remote-agents-test-`
    console can only ever reach that console (DEC-144). A bare shell, a systemd service and a
    foreign tmux client have no server of ours around them and keep the production one.
    """
    return hosting_socket(os.environ if environment is None else environment) or SOCKET_NAME


def _local_runtime(
    config,
    paths: ProductionPaths,
    project_paths,
    descriptors=None,
    *,
    folder_for,
    socket_name: str | None = None,
    generation_of=None,
) -> LocalRuntime:
    """Compose the one tmux terminal and profile probe that every surface shares.

    `folder_for` has no default on purpose: it is where every pane starts, and a production
    runtime composed without it would start a worktree session in the main checkout (BL-116).

    `socket_name` is the server, when the caller is not a surface: the bot passes the
    production one, so a service that inherited a stale test `$TMUX` still manages the
    owner's sessions (DEC-144). Surfaces leave it None and get `_surface_socket()`.

    `generation_of` is which program each `cursor-agent` pane was verified to run (Stage 2):
    the terminal types only into a verified pane. Every production caller passes the store's
    lookup. None leaves every pane of a profile that declares a program unverified, so it gets
    no key (BL-151); any other profile reads as before.
    """
    # Which program each profile's panes must be verified to run, from the same descriptors, and
    # declared for the views and launch lists that render a record and are handed nothing else.
    programs = program_table(descriptors)
    declare_programs(programs)
    definitions = closed_profiles()
    compatibility = probe_profiles(
        definitions,
        resolve=lambda executable: _resolve_profile_executable(executable, paths.home),
    )
    definitions_by_id = {definition.profile_id: definition for definition in definitions}
    executables = {
        result.profile_id: _resolve_profile_executable(
            definitions_by_id[result.profile_id].executable, paths.home
        )
        for result in compatibility
    }
    profile_factories = {}
    resume_profile_factories = {}
    allowed_environment = _curated_environment(os.environ)
    profile_directories = sorted(
        {str(executable.parent) for executable in executables.values() if executable is not None}
    )
    allowed_environment["PATH"] = ":".join(
        (*profile_directories, allowed_environment.get("PATH", ""))
    ).rstrip(":")
    for result in compatibility:
        executable = executables[result.profile_id]
        if result.available and executable is not None:
            definition = definitions_by_id[result.profile_id]
            profile_factories[result.profile_id] = _profile_factory(
                definition, executable, allowed_environment, version=result.version
            )
            resume_profile_factories[result.profile_id] = _resume_profile_factory(
                definition, executable, allowed_environment, version=result.version
            )
    # The servers managed sessions run on, by profile: built by the registry from each vertical's
    # own declaration, so this root names no provider (see `profile_servers`).
    servers = profile_servers(
        executables,
        {result.profile_id: result.version for result in compatibility},
        paths.state_directory,
        allowed_environment,
        paths.home,
        paths.activity_directory,
        descriptors=descriptors,
    )
    gateway = TmuxGateway(
        socket_name or _surface_socket(),
        AsyncTmuxRunner(),
        intent_directory=paths.intent_directory,
        # Both surfaces' runtimes come from here, so both name the same lock files and their
        # keystrokes into one pane are serialised across the two processes (BL-056).
        key_lock_directory=paths.key_lock_directory,
    )
    terminal = TmuxTerminal(
        gateway,
        project_paths,
        {},
        startup_timeout=20,
        profile_factories=profile_factories,
        resume_profile_factories=resume_profile_factories,
        # Which agents can be asked the folder-trust question, and the dialog to read each
        # with — read off the registry here because this is the one place allowed to know both
        # the adapter and the provider packages. The same mapping goes to the bot's
        # availability policy, so what a surface offers and what the terminal will do cannot
        # disagree.
        #
        # **`descriptors` is threaded in rather than rebuilt**, on the same argument
        # `compose_backend` makes for folding usage readers from the set it already has: a
        # descriptor constructs its vertical's collaborators, and Claude's usage reader takes
        # the owner's stated context ceiling. A second build here made one *without* it, which
        # is a reader carrying this project's assumption instead of the owner's number — the
        # invented value DEC-061 forbids, arriving through the composition rather than the
        # reader. Caught by `test_compose_backend_hands_the_readers_the_declared_ceiling`, which
        # counts every construction — **but only through `compose_backend`'s own entry point.**
        # An earlier version of this comment claimed that test covered the production paths. It
        # does not, and both of them were still building a second set while it said so; the gate
        # evaluator found the gap by reading the call sites rather than the claim. What covers
        # them now is `test_every_production_composition_builds_one_descriptor_set`.
        servers=servers,
        trust_dialogs=profile_trust_dialogs(descriptors),
        launch_permissions=launch_permissions(descriptors),
        connected_resumes=connected_resumes(descriptors),
        server_permissions=server_permissions(descriptors),
        message_inboxes=message_inboxes(paths.activity_directory, descriptors),
        telemetry=telemetry_launches(paths, descriptors),
        # The agents a relayed message may be typed into, and how each draws its composer
        # (DEC-099) -- from the same descriptor set, for the same reason.
        composers=profile_composers(descriptors),
        # What each managed agent's own hook said about a turn it started (BL-108, DEC-104),
        # over the spool the hook writes into -- read by the relay with the capture it judges.
        turn_markers=FileTurnMarkers(paths.activity_directory),
        # The agent's own word that it came up (DEC-135), read beside the screen's.
        started_marks=FileStartedMarks(paths.activity_directory),
        conversation_marks=FileConversationMarks(paths.activity_directory),
        # Nothing is typed into a pane whose permission mode is being changed (DEC-204).
        mode_changes=FileModeChanges(paths.mode_change_directory),
        # Where each pane starts: the session's worktree when it has one (BL-116).
        folder_for=folder_for,
        generation_of=generation_of,
        programs=programs,
    )
    pairing = profile_pairing(
        executables,
        {result.profile_id: result.version for result in compatibility},
        paths.home,
        paths.state_directory,
        allowed_environment,
        descriptors=descriptors,
    )
    return LocalRuntime(
        terminal,
        compatibility,
        gateway,
        servers,
        pairing,
        dict(executables),
        {result.profile_id: result.version for result in compatibility},
        dict(allowed_environment),
    )


#: What the console's projects key runs — this program, asking for the surface back.
def _projects_command() -> tuple[str, ...]:
    """The argv the projects binding runs, built from this interpreter rather than a name.

    `sys.executable -m remote_agents` and not the bare `remote-agents` script, for the reason
    `create_console` already builds its dashboard command that way: the console is started
    from whatever interpreter the owner installed this into, and a root binding that assumed
    a console script on `PATH` would work on the developer's host and fail on a pipx install.
    """
    return (sys.executable, "-I", "-m", "remote_agents", "console", "projects")


def _panes_command() -> tuple[str, ...]:
    """The argv the fold key runs, built the same way and for the same pipx reason."""
    return (sys.executable, "-I", "-m", "remote_agents", "console", "panes")


def _close_command() -> tuple[str, ...]:
    """The argv `quit` runs under console hosting, built the same way and for the same reason."""
    return (sys.executable, "-I", "-m", "remote_agents", "console", "close")


async def _launch_console_close() -> None:
    """Start the console teardown and return, without waiting for it and without a pane.

    **`start_new_session=True` is the whole of it.** The caller is a surface pane the teardown
    is about to remove, and tmux kills a pane's process group. A new session puts the closer in
    a group of its own before `exec`, so the kill that ends this pane does not reach it -- which
    is the property `close()` depends on: it has an agent to send home and an arrangement to
    verify before it may kill anything, and a teardown that died half-way through would leave a
    console nobody finished tearing down and nobody reported on.

    **Output is discarded, and that is not carelessness.** The pty it would inherit belongs to
    the pane being handed back, so a write after the session goes lands on a closed descriptor.
    The two things the owner can still see are the console's own status bar, which `console
    close` flashes a refusal to, and the exit status, which a deploy script reads -- neither of
    them this process's stdout.

    Nothing is awaited past the spawn. `create_subprocess_exec` returns once the child exists,
    and this surface has no use for its result: by the time there is one, this pane is gone.
    """
    await asyncio.create_subprocess_exec(
        *_close_command(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )


def _console_composer(gateway=None, home: Path | None = None):
    """Build the one console composer shape, so four call sites cannot drift apart.

    They already had: `_enter_console`, `_console_arrange` and `local_context` each construct
    one, and only the last has a gateway of its own to reuse. What must not differ between
    them is the dashboard command, the projects command and the home directory — a composer
    that disagreed with its siblings about any of those would install a binding running a
    different program, or create a console somewhere else.

    **`compose_service` (for `serve`) is the fourth, and it is why the lock file is supplied
    here rather than by each caller.** The bot arranges the console too now — it steps it
    aside before a stop destroys a pane — so the composers in two different processes have to
    be naming the same file or the lock excludes nothing. One factory, one path, and a caller
    cannot forget it. Derived from the owner's home the way every other production path is.
    """
    # **Imported here rather than at module scope**, and it is an invariant rather than a
    # style: `remote_agents.bootstrap` imports this module, and `serve` must never load Textual
    # — a failure in the terminal library must not be able to reach the bot
    # (`test_the_composition_root_does_not_load_the_terminal_library`). This function only runs
    # under console hosting, where Textual is loaded anyway. Same shape as `local_context`'s own
    # deferred `hosting_mode` import, for the same reason.
    from remote_agents.adapters.agents.registry import reserved_keys_by_profile
    from remote_agents.application.console import ConsoleComposer, console_panes_binding
    from remote_agents.ports.console import ConsolePaneSlot

    return ConsoleComposer(
        gateway if gateway is not None else TmuxGateway(_surface_socket(), AsyncTmuxRunner()),
        (sys.executable, "-I", "-m", "remote_agents", "tui"),
        home if home is not None else Path.home(),
        projects_command=_projects_command(),
        panes_command=_panes_command(),
        # The root row plus the fold key. **Joined here and nowhere else**, because the two live
        # on opposite sides of a layer boundary: the root set and the argument for its size
        # belong to `application/console.py`, and folding the column is a convenience declared
        # apart from the budget on purpose. The composition root is the one place allowed to
        # know both (the same split `attach_to`'s injected `switch_argv` makes).
        bindings=CONSOLE_BINDINGS + (console_panes_binding(),),
        # Which keys each curated agent already binds, folded from the providers' own
        # descriptors (DEC-070). Supplied here rather than defaulted in the composer, because a
        # console that forwards function keys and does not know the reservations takes
        # OpenCode's F2 from the owner without a word -- `ConsoleComposer` refuses to be built
        # that way rather than trusting this line to be remembered.
        reserved_keys=reserved_keys_by_profile(),
        arrangement_lock=ProductionPaths.for_home(
            home if home is not None else Path.home()
        ).console_lock_path,
        # One process per pane. Which entry point each pane runs is composition policy, the
        # same as which entry point *is* the dashboard, so it is decided here rather than
        # spelled inside the composer that arranges them.
        # The function-key bar (DEC-105), asked for only when `ensure` installs it. Deferred
        # for this function's own reason: the bot builds a composer here too, and the key table
        # and the themes are Textual's.
        status_bar=partial(_status_bar, home if home is not None else Path.home()),
        pane_commands={
            slot: (sys.executable, "-I", "-m", "remote_agents", "pane", name)
            for slot, name in (
                (ConsolePaneSlot.PROJECTS, "projects"),
                (ConsolePaneSlot.SESSIONS, "sessions"),
                (ConsolePaneSlot.LIMITS, "limits"),
                (ConsolePaneSlot.FEED, "feed"),
            )
        },
    )


def _status_bar(home: Path):
    """The bar's keys and the owner's remembered theme's colours, for `ConsoleComposer.ensure`.

    The theme is the one the surface remembers (`preferences.read_theme`), so a console built
    by `remote-agents` from a bare shell wears the same colours its panes are drawn in.
    """
    from remote_agents.adapters.tui.keys import status_bar_keys
    from remote_agents.adapters.tui.preferences import read_theme
    from remote_agents.adapters.tui.theme import THEMES, status_bar_palette

    chosen = read_theme(ProductionPaths.for_home(home).preferences_path)
    theme = next((theme for theme in THEMES if theme.name == chosen), THEMES[0])
    return status_bar_keys(), status_bar_palette(theme)


def _console_notes(composer, resident_pane: str | None) -> RecoveryReport | None:
    """Run the console's start-only repair and carry its report to the surface, or nothing.

    A named seam for two reasons. First, what it replaced was a `print` to stderr, and a
    `print` here is erased microseconds later when Textual takes the alternate screen —
    invisible for the entire session it describes; naming the hand-over lets a test assert
    that nothing reaches either stream, which is the actual defect.

    Second, **it must not be able to take the surface down**, and that is not free.
    `settle`'s own try block starts *after* it reads the pane arrangement, so a tmux hiccup
    there escapes it — and uncaught, it would reach `_run_surface`'s handler and exit instead
    of starting a degraded surface. DEC-040 restates the rule this protects: every composer
    method degrades to a log line, and a console that cannot be settled is still a console.
    Found by a Tier-2 review, which also noted the plan had promised this guarantee and never
    built it.
    """
    try:
        return asyncio.run(composer.settle(resident_pane))
    except Exception:
        _LOG.exception("the console could not be settled; the surface starts anyway")
        return None


def _console_opener(composer) -> Callable[[str], Awaitable[str | None]]:
    """What "open this session" means under console hosting: an exchange of panes.

    A named seam rather than a closure inside `local_context`, so the wiring can be asserted
    against the executed capability instead of against bootstrap's source text — a substring
    check for the same wiring once matched the *service* composition too, and deleting it
    from the local one left the suite green (`tests/integration/test_tui_bootstrap.py`).

    `show` and not `open`: DEC-039's accepted cost 1 names this replacement by hand. A tmux
    client attaches to a *session*, so the switch route lands wherever the vacated window
    ends up rather than on the agent; under the swap model the console reaches an agent by
    exchanging its left pane, which follows the pane whatever is hosting it (DEC-040).
    """

    async def open_in_console(session_id: str) -> str | None:
        return await composer.show(SessionId.parse(session_id))

    return open_in_console


def local_context(config, connection, paths: ProductionPaths):
    """Compose the local terminal surface over the same store the service uses.

    The terminal's own modules are imported here rather than at module scope, so the
    service never loads the terminal library and a failure in it cannot reach serve. The
    descriptor too: `serve` imports this module for the runtime it shares, and the engine loads
    no frontend package (ARCH-08).
    """
    from remote_agents.adapters.tui import FRONTEND
    from remote_agents.adapters.tui.attach import HostingMode, hosting_mode
    from remote_agents.adapters.tui.context import FEED_LIMIT, TuiContext

    projects = ProjectCatalogueProvider(config.registry_path)
    # One build, threaded — the same reason `compose_service` and `compose_backend` do it.
    # Fixing this inside `compose_backend` alone left both production paths building a second,
    # ceiling-less set, because each hands it a runtime it had already built.
    descriptors = provider_descriptors(
        claude_context_window=(
            config.claude_context_window if config.claude_context_window_stated else None
        ),
        claude_context_window_stated=config.claude_context_window_stated,
        claude_limits_path=paths.claude_limits_path,
        claude_context_directory=paths.claude_context_directory,
        # The file the config was loaded from, not `paths.config_path`: `--config` can name
        # another, and the switch must be read back from the one the owner is editing.
        limits_switch_for=limits_switch_from_config(config.path or paths.config_path),
        claude_home=paths.home,
        # The Cursor CLI's own login, read only when the owner switched Cursor's limits on.
        cursor_home=paths.home,
        opencode_home=paths.home,
        pi_home=paths.home,
        activity_directory=paths.activity_directory,
        agy_home=paths.home,
    )
    # One git boundary and one set of worktree rows for this process (DEC-046). Built before
    # the runtime because the terminal asks it where each pane starts.
    worktrees = worktree_parts(connection)
    runtime = _local_runtime(
        config,
        paths,
        projects.paths,
        descriptors,
        folder_for=SessionFolders(projects.paths, worktrees.store, worktrees.folders).folder_for,
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )

    open_in_console = None
    console_sync = None
    console_flash = None
    console_show_settings = None
    console_close = None
    console_publish_selection = None
    console_read_selection = None
    console_pane_focused = None
    console_holds_slot = None
    console_status_bar = None
    console_fit_pane = None
    console_publish_session_selected = None
    console_publish_typing = None
    console_publish_remote_control = None
    hide_in_console = None
    console_recovery = None
    # The classification itself, kept as a value rather than left inside the `if`: the surface
    # needs the *fact* as well as the capabilities, because one of its decisions -- what its
    # footer entries *say* -- is not a call it makes but a shape it is built in
    # (`adapters/tui/keys.py::CONSOLE_FOOTER_LABELS`, BL-097). Decided here, where hosting is
    # already decided once, so the app never asks the environment itself.
    console_hosted = hosting_mode(os.environ) is HostingMode.CONSOLE
    if console_hosted:
        # Hosted by a client on our own server: opening a session **exchanges** its pane into
        # the console's left slot, every sessions reload notices what the other writer did to
        # whatever is displayed, and the surface stays alive. Everywhere else these fields
        # stay None and the surface keeps the exec-attach contract untouched. ensure() runs
        # before the app starts so the common failure is met here first and logged; the
        # capabilities are then wired regardless — deliberately, because under console hosting
        # an exec-attach would cost the surface its own process (attach.py), so a degraded
        # console keeps retrying quietly per pass rather than re-routing opens through exec.
        composer = _console_composer(runtime.gateway, paths.home)
        if not asyncio.run(composer.ensure()):
            # Wiring continues regardless (see above), but the operator hears about it
            # here once, at the surface's front door, not only in per-pass debug logs.
            console_recovery = RecoveryReport(
                (),
                (
                    "the console could not be prepared — check tmux on this host, "
                    "or run: remote-agents doctor",
                ),
                settled=False,
            )
        else:
            # The start-only repair, run by the process that *is* the console's window and by
            # nothing else — `_enter_console`'s throwaway composer must not, because entering
            # an already-running console is a re-entry rather than a start. What it could not
            # put right is told to the owner here, at the same front door: an unsettled
            # console reported only to a log is not reported.
            # `$TMUX_PANE` is this process's own pane. Passed so `settle` can refuse when the
            # dashboard is running somewhere other than the console's left slot: hosting is
            # decided by the socket name, which is true of every pane on this server.
            console_recovery = _console_notes(composer, os.environ.get("TMUX_PANE"))

        open_in_console = _console_opener(composer)
        console_sync = composer.sync
        console_flash = composer.flash
        console_show_settings = composer.show_settings
        # Not `composer.close` -- deliberately, and the difference is the point. The surface
        # must *launch* the teardown, never run it: this process is one of the panes the
        # teardown removes (DEC-096).
        console_close = _launch_console_close
        # Straight onto the gateway rather than through the composer: publishing a selection is
        # one `set-option` on the console session and needs none of the arrangement reasoning
        # the composer exists for. Both wired on every console pane, because which of them a
        # pane *uses* is a question about the screen it is showing, not about the process --
        # `SessionsPaneScreen` publishes and every other position reads, and `selected_session`
        # decides that by position. Wiring them per-pane here would put that decision in two
        # places and let them disagree.
        console_publish_selection = runtime.gateway.publish_selection
        console_read_selection = runtime.gateway.read_selection
        # The read side's gate, bound here to the one pane id this process will ever be in.
        # `$TMUX_PANE` is fixed for the life of a pane -- an exchange moves the pane, it does
        # not renumber it -- so the *identity* is start-time knowledge and only its *position*
        # has to be asked for per press, which is what `holds_console_slot` reads.
        #
        # Left `None` when tmux set no `TMUX_PANE`, which under CONSOLE hosting should not
        # happen: an absent gate refuses every session key, so the failure mode of a surprise
        # is a layer that does not work rather than one that acts on the wrong console's
        # selection.
        pane_id = os.environ.get("TMUX_PANE")
        if pane_id:
            console_pane_focused = partial(runtime.gateway.console_pane_focused, pane_id)
            console_holds_slot = partial(runtime.gateway.holds_console_slot, pane_id)
            console_fit_pane = partial(runtime.gateway.fit_pane_height, pane_id)
        # The bar is re-issued on a theme switch with the key table bound in here, so the
        # surface hands over only the palette it alone knows (DEC-105).
        from remote_agents.adapters.tui.keys import status_bar_keys

        console_status_bar = partial(runtime.gateway.install_status_bar, status_bar_keys())
        # The bar's two flags, straight onto the gateway for `console_publish_selection`'s
        # reason: one `set-option` each, none of the composer's arrangement reasoning.
        console_publish_session_selected = runtime.gateway.publish_session_selected
        console_publish_typing = partial(runtime.gateway.publish_typing, pane_id=pane_id)
        console_publish_remote_control = runtime.gateway.publish_remote_control
        # The stop paths ask the console to step out of the way before a pane is destroyed.
        # Wired only where a composer exists: elsewhere `SessionService` keeps the destruction
        # contract it has always had. The bot builds a composer of its own for this one
        # operation (see `compose_service`), so both writers now hide before destroying;
        # what still reaches `sync` is a hide that timed out, a degraded console, or a pane
        # that ended without either writer asking.
        hide_in_console = composer.hide

    # The same backend the service composes, over this process's leased connection
    # (ARCH-B1, ARCH-B2). The console capabilities above are this surface's alone and stay
    # out of it (ARCH-B3); `hide_in_console` is not one of those -- the bot wires its own,
    # from a hide-only composer -- so it goes in as a parameter here.
    backend = require_frontend_capabilities(
        FRONTEND,
        compose_backend(
            config,
            connection,
            paths,
            projects=projects,
            runtime=runtime,
            hide_in_console=hide_in_console,
            activity_feed=lambda: SQLiteActivityStore(connection).recent(limit=FEED_LIMIT),
            worktrees=worktrees,
        ),
    )
    return TuiContext(
        # What each agent is called, from the one descriptor set built above.
        names=profile_names(descriptors),
        # The whole backend, as `compose_service` hands the bot the same object. What used
        # to be eight arguments taken out of it one at a time -- launcher, creator,
        # refresh_catalogue, catalogue, capture, conversations, activity_feed,
        # max_label_length -- is one, so a capability added to the backend cannot reach one
        # surface and miss the other.
        backend=backend,
        # The same tuple the bot gets, from the same narrowing (`_narrow_profiles`). This
        # was a second narrowing, and its comment recorded why it had to drop the reason:
        # `ProfileCompatibility.reason` meant either "blocked because" or "no version
        # because", and this surface's old type read any reason as blocking, so passing it
        # through unconditionally took the whole surface down with `an available profile has
        # no blocking reason` when a version probe merely timed out. Dropping the note
        # avoided the crash and lost the diagnostic. Splitting the field means the note now
        # *reaches* this surface -- `launch.py` still renders only `blocked_reason`, so an
        # owner here sees no difference yet between a quiet probe and one that timed out.
        # DEC-045 accepted cost 1. What changed is that the information is present to render,
        # rather than discarded three layers earlier.
        profiles=backend.profiles,
        # Per-surface, and staying that way: DEC-039 keeps the attach route this surface's
        # own rather than following the host the way the bot's does.
        attach_argv=lambda session_id: attach_argv(SessionId.parse(session_id)),
        console_hosted=console_hosted,
        console_cycle_session=composer.cycle_session if console_hosted else None,
        console_pane_focused=console_pane_focused,
        console_agent_focused=runtime.gateway.console_agent_focused if console_hosted else None,
        console_visible_selection=runtime.gateway.visible_selection if console_hosted else None,
        console_prefix=runtime.gateway.console_prefix if console_hosted else None,
        console_present_overlay=partial(composer.present_overlay, os.environ["TMUX_PANE"])
        if console_hosted and os.environ.get("TMUX_PANE")
        else None,
        console_focus_session=composer.focus_session if console_hosted else None,
        console_toggle_panes=composer.toggle_panes if console_hosted else None,
        console_displayed_session=composer.displayed_session if console_hosted else None,
        pane_idle=runtime.terminal.pane_idle,
        open_in_console=open_in_console,
        console_sync=console_sync,
        console_flash=console_flash,
        console_show_settings=console_show_settings,
        console_close=console_close,
        console_publish_selection=console_publish_selection,
        console_read_selection=console_read_selection,
        console_holds_slot=console_holds_slot,
        console_status_bar=console_status_bar,
        console_fit_pane=console_fit_pane,
        console_publish_session_selected=console_publish_session_selected,
        console_publish_typing=console_publish_typing,
        console_publish_remote_control=console_publish_remote_control,
        console_recovery=console_recovery,
        # The declared boundary's answer to where a surface preference lives, not this
        # surface's own (DEC-046): the path is wired here and read through a total reader.
        preferences_path=paths.preferences_path,
        # Its own watcher rather than a path added to the store's: DEC-090 keeps the watched
        # store free of anything a surface writes about itself. One per process, like the backend.
        preference_events=StoreWatch((paths.preferences_path,)),
    )


def _profile_factory(
    definition, executable: Path, environment: dict[str, str], *, version: str | None = None
):
    return lambda session_id, remote_control, server: build_launch_profile(
        definition,
        executable,
        session_id,
        environment,
        remote_control=remote_control,
        version=version,
        server=server,
    )


def _resume_profile_factory(
    definition, executable: Path, environment: dict[str, str], *, version: str | None = None
):
    return lambda session_id, source_id, server: build_resume_profile(
        definition,
        executable,
        session_id,
        source_id,
        environment,
        version=version,
        server=server,
    )


def _resolve_profile_executable(executable: str, home: Path) -> Path | None:
    return resolve_profile_executable(executable, home)
