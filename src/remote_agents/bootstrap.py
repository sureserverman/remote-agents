"""Composition root for the private Telegram control-plane service."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.adapters.agents.hook_identity import publishing_rosters
from remote_agents.adapters.agents.registry import (
    HookInstallError,
    claude_status_line_hop_installed,
    default_settings_path,
    grok_hook_state,
    hook_provider_that_replaced,
    install_agent_hooks,
    opencode_plugin_state,
    prepare_hook_downgrade,
    profiles_bound_by_thread,
    program_table,
    remove_agent_hooks,
    remove_retired_hook_files,
)
from remote_agents.adapters.agents.thread_binding import FileThreadBindings
from remote_agents.adapters.projects.registry import load_registry
from remote_agents.adapters.sqlite.database import (
    StoreBelowFloorError,
    database_is_ready,
    leased_connection,
    open_domain_database,
    open_ui_database,
    restore_database,
    ui_database_path,
)
from remote_agents.adapters.sqlite.migrations import MIGRATIONS, UI_MIGRATIONS
from remote_agents.adapters.sqlite.permission_bindings import PERMISSION_REASON
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.sqlite.schedule_store import SQLiteScheduleStore
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.supervisor.launchd import LaunchdSupervisor
from remote_agents.adapters.telegram.service import (
    PrivateBotBoundary,
    audit_owner_metadata,
    run_private_bot,
)
from remote_agents.adapters.tmux.codec import switch_client_argv
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import (
    probe_profiles,
)
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner
from remote_agents.adapters.tui import PANE_NAMES
from remote_agents.domain.cli_generation import declare_programs

if TYPE_CHECKING:
    # Annotations only. The terminal's own modules are imported inside the functions that
    # need them, so `serve` never loads the terminal library and a failure in it cannot
    # reach the bot — naming them here would undo that.
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.adapters.tui.model import AttachRequest
    from remote_agents.domain.remote_control import HostRemoteControlStatus
    from remote_agents.ports.host_remote_control import HostRemoteControl
from remote_agents.agent_event import HOOK_COMMAND_PROVIDERS, run_session_id, spool_from_stdin
from remote_agents.application.console import CloseOutcome
from remote_agents.application.doctor import (
    SandboxReading,
    credential_file_report,
    production_doctor,
    profile_doctor,
)
from remote_agents.application.errors import ProjectCreationError
from remote_agents.application.project_admin import CreateProjectCommand
from remote_agents.application.schedule_times import schedule_zone_line
from remote_agents.application.thread_binding import LIVE_STATES
from remote_agents.composition.backend import (
    ProjectCatalogueProvider,
    _project_creator,
)
from remote_agents.composition.onboarding import (
    DEFAULT_REPOSITORY,
    _host_platform,
    _onboard,
    _owner_id,
    _release_state,
    _run_upgrade,
    _supervisor_for_host,
)
from remote_agents.composition.service import (
    _serve_with_reconciliation,
    build_worktree_listing,
)
from remote_agents.composition.telegram import _private_boundary
from remote_agents.composition.tui import (
    _console_composer,
    _resolve_profile_executable,
    _surface_socket,
    local_context,
)
from remote_agents.config import (
    TELEGRAM_SECRET_VARIABLES,
    ConfigError,
    TelegramSecrets,
    describe_schema_drift,
    load_config,
    load_secrets,
)
from remote_agents.domain.models import SessionId, SessionState
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.argv_text import (
    NonEchoingArgumentParser,
    refuse_a_credential_shaped_value,
)
from remote_agents.ports.service_supervisor import SupervisorKind
from remote_agents.ports.tmux_server import SOCKET_NAME
from remote_agents.production import ProductionPaths
from remote_agents.statusline import hop_from_stdin

_LOG = logging.getLogger(__name__)
_RECONCILE_INTERVAL_SECONDS = 60.0


def _installable_provider(name: str) -> str:
    """The name as typed, or a refusal naming the provider that replaced a retired one.

    `choices` answers every other wrong name. The retired name itself is not repeated: the
    parser prints no word the operator typed.
    """
    replacement = hook_provider_that_replaced(name)
    if replacement is not None:
        raise argparse.ArgumentTypeError(
            f"that agent is no longer supported and `{replacement}` replaced it: "
            f"use --provider {replacement}"
        )
    return name


def main(
    argv: list[str] | None = None,
    *,
    serve_runner: Callable[[TelegramSecrets, PrivateBotBoundary], Awaitable[None]] = (
        run_private_bot
    ),
) -> int:
    """Run the current composition-root command-line interface."""
    # Every command below may read a session row or compose a terminal, and both read the
    # declared program table, which fails loudly until a root declares it (BL-151).
    declare_programs(program_table())
    parser = NonEchoingArgumentParser(
        prog="remote-agents",
        description="Private Telegram control plane for local agent sessions.",
    )
    subcommands = parser.add_subparsers(dest="command")
    doctor_parser = subcommands.add_parser("doctor")
    doctor_parser.add_argument("--config", type=Path)
    doctor_parser.add_argument("--fake-terminal", action="store_true")
    doctor_parser.add_argument("--profiles", action="store_true")
    doctor_parser.add_argument("--json", action="store_true")
    # BL-030: the append-only lifecycle history has been written since migration 1 with
    # nothing able to read it back, so the runbook described an audit trail an operator could
    # only reach by opening sqlite by hand. It lands on `doctor` rather than on the bot or the
    # TUI because it is a read-only diagnostic, which is what `doctor` already is -- and
    # because adding a row to either surface would move the parity contract for a report
    # neither surface has a use for mid-session.
    doctor_parser.add_argument("--history", type=str, default=None)
    restore_parser = subcommands.add_parser("restore-database")
    restore_parser.add_argument("--database", type=Path, required=True)
    restore_parser.add_argument("--backup", type=Path)
    serve_parser = subcommands.add_parser("serve")
    serve_parser.add_argument("--config", type=Path, required=True)
    telegram_audit_parser = subcommands.add_parser("telegram-ui-audit")
    telegram_audit_parser.add_argument("--json", action="store_true")
    add_project_parser = subcommands.add_parser("add-project")
    add_project_parser.add_argument("--config", type=Path)
    add_project_parser.add_argument("--area", required=True)
    add_project_parser.add_argument("--name", required=True)
    tui_parser = subcommands.add_parser("tui")
    tui_parser.add_argument("--config", type=Path)
    # One process per tmux pane: a Textual app owns a terminal, and the console is three
    # panes side by side. `choices` is what refuses an unknown name — before anything is
    # composed, rather than after a database is opened for a surface that does not exist.
    pane_parser = subcommands.add_parser("pane")
    pane_parser.add_argument("name", choices=sorted(PANE_NAMES))
    pane_parser.add_argument("--config", type=Path)
    # What the console's own keys run. They exist because a tmux key cannot do either of
    # these itself: tmux can select a window, but it cannot read our pane marks and work out
    # which exchange brings the surface home, and it cannot slide a split and then remember
    # across an exchange that it did. Not a surface — each arranges panes and exits.
    console_parser = subcommands.add_parser("console")
    # `close` is the third, and the only one that destroys anything: it removes the console
    # session and hands the owner back their shell (DEC-096). It is a verb rather than
    # something F10 does in-process because the process doing the teardown would otherwise be
    # inside the session it kills — and one that dies between "send the agent home" and "kill"
    # neither finishes nor reports.
    console_parser.add_argument("action", choices=("projects", "panes", "close"))
    agent_event_parser = subcommands.add_parser("agent-event")
    agent_event_parser.add_argument("--activity-dir", type=Path)
    agent_event_parser.add_argument("--provider", choices=HOOK_COMMAND_PROVIDERS, default="claude")
    # The calling tool shell's managed session, for a handoff writer (DEC-128).
    session_id_parser = subcommands.add_parser("session-id")
    session_id_parser.add_argument("--activity-dir", type=Path)
    # The wrapper around the owner's status-line command; `--then` is that command.
    statusline_parser = subcommands.add_parser("statusline")
    statusline_parser.add_argument("--then", default=None)
    statusline_parser.add_argument("--state-dir", type=Path)
    # `allow_abbrev=False` is load-bearing, not tidiness. argparse accepts any unambiguous
    # prefix by default, so `--bot-token` -- the obvious name, the one an operator reaches for
    # first -- was silently accepted as an abbreviation of `--bot-token-file`, which put a
    # credential in argv and then printed it in the "cannot read the bot token file …" error.
    # The whole point of having no such flag was defeated by argparse inventing one.
    onboard_parser = subcommands.add_parser("onboard", allow_abbrev=False)
    # Mutually exclusive, because the two are opposite intentions and the handler has to check
    # one of them first: `--install-daemon --remove` silently removed and never installed, with
    # nothing said. argparse refuses the pair before anything is composed.
    onboard_daemon = onboard_parser.add_mutually_exclusive_group()
    onboard_daemon.add_argument("--install-daemon", action="store_true")
    onboard_daemon.add_argument("--remove", action="store_true")
    # In the same group, because asking is the opposite intention from acting and the handler
    # has to check one of them first -- whichever lost would be silently ignored, which is the
    # defect that put `--install-daemon` and `--remove` in a group to begin with.
    onboard_daemon.add_argument("--print-daemon-path", action="store_true")
    onboard_parser.add_argument("--yes", action="store_true")
    # A path, never a value: `/proc/<pid>/cmdline` is world-readable on Linux, so a token given
    # as an argument is disclosed to every process on the host and kept in shell history.
    onboard_parser.add_argument("--bot-token-file", type=Path)
    # Declared **so that it can be refused**, which is the only way to refuse it quietly:
    # argparse's own "unrecognized arguments: --bot-token <value>" prints the value too, so
    # leaving the name undefined is not the same as making it unusable. `SUPPRESS` keeps it out
    # of `--help`, where advertising it would invite the mistake this exists to catch.
    onboard_parser.add_argument(
        "--bot-token", dest="rejected_token", default=None, help=argparse.SUPPRESS
    )
    onboard_parser.add_argument("--owner-user-id", type=_owner_id)
    onboard_parser.add_argument("--dev-root", type=Path)
    onboard_parser.add_argument("--owner-chat-id", type=_owner_id)
    # `upgrade`, because `uv tool upgrade` cannot do it: the install pins an exact git rev, so
    # uv re-resolves it to itself and reports `Nothing to upgrade` while doing nothing. The pin
    # stays -- a daemon that moved whenever the default branch moved is worse -- so the verb it
    # took away is supplied here instead.
    upgrade_parser = subcommands.add_parser("upgrade")
    upgrade_parser.add_argument("--version", type=str, default=None)
    upgrade_parser.add_argument("--repository", type=str, default=DEFAULT_REPOSITORY)
    upgrade_parser.add_argument("--check", action="store_true")
    install_hooks_parser = subcommands.add_parser("install-agent-hooks")
    install_hooks_parser.add_argument(
        "--provider", type=_installable_provider, choices=HOOK_COMMAND_PROVIDERS, default="claude"
    )
    install_hooks_parser.add_argument("--settings", type=Path)
    install_hooks_parser.add_argument("--activity-dir", type=Path)
    install_hooks_parser.add_argument("--remove", action="store_true")
    install_hooks_parser.add_argument(
        "--prepare-downgrade",
        action="store_true",
        help="Retire the drained OpenCode hook roster before installing a pre-0.84 release",
    )
    arguments = parser.parse_args(argv)
    if arguments.command == "agent-event":
        # Delegated rather than implemented here: `__main__` routes the installed hook command
        # straight to that module without importing this one, and two copies of a path that
        # promises never to raise would eventually stop agreeing about how it does that.
        return spool_from_stdin(arguments.activity_dir, provider=arguments.provider)
    if arguments.command == "session-id":
        # Delegated like `agent-event`: one implementation, reached without this module first.
        directory = arguments.activity_dir
        return run_session_id([] if directory is None else ["--activity-dir", str(directory)])
    if arguments.command == "statusline":
        # Delegated for the same reason as `agent-event`, on a path that runs far more often.
        return hop_from_stdin(arguments.then, arguments.state_dir)
    if arguments.command == "upgrade":
        return _run_upgrade(arguments)
    if arguments.command == "install-agent-hooks":
        # Wrapped below rather than at each call: `refuse_a_credential_shaped_value` raises
        # `ValueError`, and this branch already turns a `HookInstallError` into a printed line.
        # --settings names the file to operate on, and --activity-dir the spool the installed
        # command will write to. Both default to the owner's real ones and exist so that the
        # live drill can drive a real agent end to end without going near either.
        try:
            for option, given in (
                ("--settings", arguments.settings),
                ("--activity-dir", arguments.activity_dir),
            ):
                if given is not None:
                    refuse_a_credential_shaped_value(option, str(given))
            if arguments.prepare_downgrade:
                if arguments.remove or arguments.settings:
                    raise ValueError(
                        "Do not combine --prepare-downgrade with --remove or --settings"
                    )
                spool = (
                    arguments.activity_dir
                    or ProductionPaths.for_home(Path.home()).activity_directory
                )
                prepare_hook_downgrade(arguments.provider, spool)
                print("OpenCode roster retired. Keep the service stopped until rollback finishes.")
                return 0
            settings_path = arguments.settings or default_settings_path(
                Path.home(), provider=arguments.provider
            )
            outcome = (
                remove_agent_hooks(settings_path, provider=arguments.provider)
                if arguments.remove
                else install_agent_hooks(
                    settings_path,
                    activity_directory=arguments.activity_dir,
                    provider=arguments.provider,
                )
            )
            # Only beside the owner's real file: a drill names another one, with `--settings`
            # or the provider's own root variable, and must not reach into their home.
            real = default_settings_path(Path.home(), provider=arguments.provider, environment={})
            retired = (
                remove_retired_hook_files(Path.home(), provider=arguments.provider)
                if settings_path == real
                else ""
            )
        except (HookInstallError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        print(outcome.summary + retired)
        return 0
    if arguments.command == "onboard":
        try:
            return _onboard(arguments)
        except (ConfigError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
    if arguments.command == "doctor":
        if arguments.profiles:
            # The files a launch runs (`resolve_profile_executable`), not PATH's: Stage 4 review.
            home = Path.home()
            result = profile_doctor(
                probe_profiles(
                    closed_profiles(),
                    resolve=lambda executable: _resolve_profile_executable(executable, home),
                )
            )
            print(json.dumps(result, sort_keys=True) if arguments.json else result)
            return 0
        if arguments.history is not None:
            return _print_session_history(arguments)
        paths = ProductionPaths.for_home(Path.home())
        config_path = arguments.config or paths.config_path
        # `add-project` and `tui` have both caught ConfigError here for as long as they have
        # existed; `doctor` did not, which meant the one command an operator runs *before*
        # trusting a deploy raised a traceback on exactly the input it exists to diagnose
        # (BL-029). Diagnose first, then decide whether there is anything left to check.
        drift = describe_schema_drift(config_path)
        if not drift["readable"]:
            # Report the one thing that was actually observed, and say plainly that nothing
            # else was. The obvious shape here is to call `production_doctor` with every
            # component set False, and it is wrong: `core_ready=False` renders as
            # `registry_unavailable`, `tmux_ready=False` as `tmux_unavailable`, and neither
            # was ever probed -- the registry path and the database path are read *out of*
            # the config that would not load. That report would assert six failures nobody
            # looked for, on a host where tmux may be perfectly fine, and send an operator
            # chasing five phantoms behind one real fault.
            report = {
                "healthy": False,
                "config": drift,
                "components": {},
                "checked": False,
                # The one thing still knowable when the config is not: it is read from the
                # running process, never from the file that failed. Every other field here is
                # withheld precisely because it would have to come out of that file.
                "platform": _host_platform(),
            }
            print(json.dumps(report, sort_keys=True) if arguments.json else report)
            return 1
        # Guarded even though `describe_schema_drift` just proved the file loads, which is the
        # try/except the plan asked for and the check-then-act above does not replace. The two
        # calls are two separate reads, so an operator editing the deployed config in the
        # window between them would land the very traceback BL-029 exists to remove -- and
        # editing that file is exactly what someone running `doctor` is about to do.
        try:
            config = load_config(config_path)
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 1
        result = _doctor_report(paths, config, drift)
        print(json.dumps(result, sort_keys=True) if arguments.json else result)
    if arguments.command == "restore-database":
        restore_database(arguments.database, arguments.backup)
        print("database restored")
    if arguments.command == "telegram-ui-audit":
        paths = ProductionPaths.for_home(Path.home())
        try:
            secrets = _load_private_telegram_secrets(paths)
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 1
        result = asyncio.run(audit_owner_metadata(secrets))
        print(json.dumps(result, sort_keys=True) if arguments.json else result)
        return 0 if result["healthy"] else 1
    if arguments.command == "add-project":
        paths = ProductionPaths.for_home(Path.home())
        try:
            config = load_config(arguments.config or paths.config_path)
            # Observed BEFORE the create, because the create is what brings it into existence.
            registry_was_absent = not Path(config.registry_path).exists()
            created = _project_creator(config).create(
                CreateProjectCommand(arguments.area.strip(), arguments.name.strip())
            )
        except (ConfigError, ProjectCreationError) as error:
            print(error, file=sys.stderr)
            return 1
        if registry_was_absent:
            # **Creating the registry is allowed (DEC-060); creating it SILENTLY is not.**
            #
            # Auto-creation turns one specific misconfiguration into a silent success. A
            # `registry_path` that is typo'd, points at an unmounted volume, or carries a home
            # baked in on another machine -- which `config/remote-agents.example.toml` did, with
            # a `/home/...` path that exists on no Mac -- used to surface as
            # `core: registry_unavailable` and get investigated. Now it produces a brand-new
            # empty registry at the wrong place, a success, and a green `doctor`, while the real
            # registry sits untouched and unused.
            #
            # The dead end this replaced at least complained. Saying so restores the signal that
            # auto-creation removes, at the cost of one line, and it goes to stderr so stdout
            # stays exactly the created path for anything parsing it.
            print(
                f"note: created a new projects registry at {config.registry_path}\n"
                f"      if your projects are registered somewhere else, check `registry_path` in "
                f"your config --\n"
                f"      a wrong path creates an empty registry here instead of using yours.",
                file=sys.stderr,
            )
        print(created.path)
        return 0
    if arguments.command == "tui":
        from remote_agents.adapters.tui.app import run_local_terminal

        return _run_surface(arguments.config, run_local_terminal, "the local terminal surface")
    if arguments.command == "pane":
        return _enter_pane(arguments.name, arguments.config)
    if arguments.command == "console":
        return _console_arrange(arguments.action)
    if arguments.command == "serve":
        # **Deliberately unguarded, and the leak it was blamed for is closed elsewhere.** A
        # reviewer found `serve --config=<token>` printing `FileNotFoundError: … '<token>'`
        # above the redacted message, and the obvious repair was a handler here. The actual
        # cause was the *exception chain*: `raise ... from error` prints the cause above the
        # message, so redacting the message while the traceback repeats it is not redacting.
        # `config._unreadable`'s raise breaks the chain for a path that does not exist, which
        # fixes it for every reader rather than for this one.
        #
        # A handler here would also change what `serve` promises: it raises `ConfigError` today,
        # `tests/integration/test_live_service.py` pins that it does so *after* closing its
        # database, and swallowing it into an exit status is a contract change this plan has no
        # business making on the way past.
        return _serve(arguments, serve_runner)
    if arguments.command is None:
        # The bare name was unclaimed — no arguments fell through every branch above and
        # exited 0 silently — so this claims it for the one thing a bare invocation can
        # mean: enter the console.
        return _enter_console()
    return 0


def _open_domain_store(paths: ProductionPaths, **kwargs):
    """Open the domain store, through the opener that refuses one from before 0.42.0.

    **Every domain open goes through here, and that is the point.** Migration 14 drops the
    tables such a store still keeps its bot rows in, and a plain `open_database` would apply it
    and report success. `serve`, `tui`, `pane` and `--history` each open this store, so the
    guard is structural rather than remembered: `test_no_domain_open_bypasses_the_floor` fails
    if another call site appears.
    """
    return paths.open_database(open_domain_database, migrations=MIGRATIONS, **kwargs)


def _open_both_stores(paths: ProductionPaths, wants_unit_directory: bool):
    """Open the domain store and the surface store, the domain one first.

    A domain store that is refused leaves no `ui.sqlite3` behind it.
    """
    connection = _open_domain_store(paths, include_unit_directory=wants_unit_directory)
    try:
        # Beside the domain one. `StoreWatch` fingerprints only the domain file, so what the bot
        # writes about itself no longer looks like a session changing.
        return connection, open_ui_database(ui_database_path(paths.database_path))
    except BaseException:
        # The domain store is already open by the time this second open can fail — a corrupt
        # `ui.sqlite3`, a full disk, a bad UI migration. `_serve` carries a comment worrying
        # about exactly this shape for a single connection; adding a second open reintroduced
        # it, and nothing closed the first.
        connection.close()
        raise


def _configure_service_logging() -> None:
    """Make the service's own INFO lines reach the journal, and nothing else's.

    **Nothing in `src/` configured logging at all**, so the root logger sat at its default
    WARNING and every `_LOG.info` in this codebase was unreachable on the deployed service —
    eighteen of them, plus thirty-five `_LOG.debug`. Only warnings and uncaught tracebacks ever
    appeared. `application/console.py` had said so in prose for months ("there is no logging
    configured anywhere in `src/`"); what was missing was anybody needing it to be false.

    Found by the live acceptance gate for the limits watch, which asked the journal to show the
    watch taking its baseline. The line was written, shipped as 0.44.1, and still did not
    appear. A unit test cannot catch this: it asserts on a logger, and the thing that was wrong
    was that nobody had ever configured one.

    **Root stays at WARNING; only `remote_agents` is lifted.** `httpx` emits a line per request
    and this service polls Telegram continuously, so a root logger at INFO would bury the
    service's own output in HTTP chatter — an observability change that left the journal less
    readable than it found it.

    Called from `_serve` alone. The TUI and the one-shot verbs write to a terminal that is
    about to be taken by the alternate screen or to exit, and neither has a journal to reach.
    """
    root = logging.getLogger()
    if not root.handlers:
        # `basicConfig` is a no-op when the root logger already has a handler, so it is used
        # for what it is good at -- attaching one to stderr, which is what systemd captures --
        # and the levels below are set outright rather than left to that conditional.
        logging.basicConfig()
    root.setLevel(logging.WARNING)
    logging.getLogger("remote_agents").setLevel(logging.INFO)


def _serve(arguments, serve_runner) -> int:
    """Run the installed service. Extracted so `main` can guard it like every other command."""
    _configure_service_logging()
    paths = ProductionPaths.for_home(Path.home())
    config = _private_state_config(arguments.config, paths)
    wants_unit_directory = _supervisor_for_host().kind is SupervisorKind.SYSTEMD
    paths.ensure_directories(include_unit_directory=wants_unit_directory)
    paths.require_private_environment()
    try:
        connection, ui_connection = _open_both_stores(paths, wants_unit_directory)
    except StoreBelowFloorError as error:
        # One line in the journal, not a traceback above it: it names the command to run.
        print(f"The service could not start: {error}", file=sys.stderr)
        return 1
    # Resolved **once** and threaded into both consumers. The duplicate call this
    # replaces was harmless while the only source was `os.environ`, which cannot change
    # inside a running process: two reads were the same read. The private-file fallback is
    # a file on disk, so two independent resolutions can straddle a credential rotation
    # and pair a new bot token with a stale owner id -- and the owner id is what seeds the
    # ACL. Making it a parameter is what stops the pair coming apart.
    try:
        # Inside the `try`, not above it: resolution raises on a partial environment or on
        # a credential file that fails its guard, and the database is already open by then.
        # Above the `try`, that exception skips `finally` and leaves the connection open.
        serve_secrets = _resolve_serve_secrets(paths)
        with publishing_rosters(paths.activity_directory):
            asyncio.run(
                _serve_with_reconciliation(
                    _private_boundary(
                        config,
                        connection,
                        paths,
                        serve_secrets,
                        ui_connection=ui_connection,
                        runner=serve_runner,
                    ),
                    _RECONCILE_INTERVAL_SECONDS,
                    config.activity_poll_seconds,
                )
            )
    finally:
        connection.close()
        ui_connection.close()
    return 0


def _enter_console(
    *,
    environment: Mapping[str, str] | None = None,
    console_exists: Callable[[], Awaitable[bool]] | None = None,
    ensure_console: Callable[[], Awaitable[bool]] | None = None,
    show_projects: Callable[[], Awaitable[None]] | None = None,
    show_projects_timeout: float = 5.0,
    exec_argv: Callable[[str, tuple[str, ...]], None] = os.execvp,
) -> int:
    """Enter the console: ensure it exists and become its client, honoring the hosting.

    The bare invocation's whole meaning. A client already on our server is told it is
    already there, and told what F12 does — this line said "F12 returns to the
    dashboard" until Sub-plan 3, which was the tab model's answer and named a surface the
    console does not run; a foreign tmux client gets the command printed rather than a nested
    client; a bare shell ensures the console — one window of three panes, running
    `remote-agents pane projects|sessions|feed` — and execs the attach, exactly the handoff
    shape a ready launch has always used. An exec that cannot happen prints the same command
    and exits non-zero, so the console is never lost behind a silent failure.

    "Window 0 running `remote-agents tui`" until Sub-plan 3, which is what a single-pane
    console was. `_console_composer` supplies a command per pane now, so that is no longer
    the shape this builds.

    **Entry starts at the projects surface** (BL-103). Re-entry used to come up with whichever
    agent was last shown in front, with the projects surface parked in that agent's window,
    and since F10 and every deploy go through close and re-enter, that was the usual sight.
    So between a successful ensure and the attach, the surface is sent home, as `close()`
    already does on the way out (DEC-096). It is not done in `ensure`, which every pane calls
    at its own start. A move that fails is logged and the attach still happens: a cosmetic
    step never stands between the owner and the console. When `ensure_console` is injected
    and `show_projects` is not, nothing is moved, so a caller's stub never reaches real tmux.

    **No console is built over a state no pane can start on.** Each pane would print its reason
    and exit, and the console would close over all of them within a second, with exit status 0.
    So the check every pane makes is made here first, where the owner can read the answer. Not
    for a console already standing: its panes run, and it is the way to the sessions in it.
    """
    from remote_agents.adapters.tmux.codec import console_attach_argv
    from remote_agents.adapters.tui.attach import HostingMode, hosting_mode

    values = os.environ if environment is None else environment
    mode = hosting_mode(values)
    command = " ".join(console_attach_argv())
    if mode is HostingMode.CONSOLE:
        # Both keys, because this line is the only place the program itself tells the owner
        # what the console binds — `doctor` reports whether a console is *possible*, not what
        # it costs in keys. The fold is named second and by its table: it is the one key here
        # that reads differently on a host with its own prefix.
        print(
            "Already in the console. F12 shows the projects pane; "
            "prefix h folds the right column away."
        )
        return 0
    if mode is HostingMode.FOREIGN:
        print(
            "Already inside another tmux. Detach first and run `remote-agents`, or attach "
            f"from a new terminal with:\n{command}"
        )
        return 0
    if ensure_console is None:
        composer = _console_composer()
        ensure_console = composer.ensure
        console_exists = composer.exists
        if show_projects is None:
            show_projects = composer.show_projects
    if (
        console_exists is not None
        and not asyncio.run(console_exists())
        and _state_for_a_surface(None, "the console") is None
    ):
        return 1
    if not asyncio.run(ensure_console()):
        print(
            "The console could not be prepared. Check tmux on this host, or run: "
            "remote-agents doctor",
            file=sys.stderr,
        )
        return 1
    if show_projects is not None:
        # Bounded: the tmux runner's own bound (30 s per call since v0.70.5) is far too long
        # to keep the owner out of the console over a cosmetic move.
        try:
            asyncio.run(asyncio.wait_for(show_projects(), show_projects_timeout))
        except Exception:
            _LOG.exception("entering the console: the projects surface could not be brought home")
    argv = console_attach_argv()
    try:
        exec_argv(argv[0], argv)
    except OSError:
        print(f"Could not attach automatically. Attach with:\n{command}", file=sys.stderr)
        return 1
    return 0


def _console_arrange(action: str) -> int:
    """Rearrange the console's panes and exit — the route back from an agent, or the fold.

    Deliberately not a surface: it holds no database handle, renders nothing, and its whole
    life is one exchange or one fold. It is presentation like everything else the composer
    does, so a failure here is a log line and a non-zero exit, never a session's problem
    (DEC-006).
    """
    if action == "projects":
        asyncio.run(_console_composer().show_projects())
        return 0
    if action == "panes":
        asyncio.run(_console_composer().toggle_panes())
        return 0
    if action == "close":
        return _console_close()
    # pragma: no cover - argparse `choices` is the real guard
    print(f"unknown console action: {action}", file=sys.stderr)
    return 1


def _console_close() -> int:
    """Tear the console down and say, in the two places the owner can still see, what happened.

    **There is nowhere to print.** This runs detached, off any pane, and the terminal it might
    have written to is the one being handed back. So a refusal reaches the owner through the
    console's own status bar — `flash`, the one surface still standing — and through the exit
    status, which is what a deploy script reads.

    Silent on success, and on a console that was already gone: both are the state the owner
    asked for, and a line on the status bar of a console about to vanish would be a line
    nobody sees. Non-zero only on a refusal, which is the case where F10 appeared to do
    nothing and the owner is owed a reason.
    """
    composer = _console_composer()
    report = asyncio.run(composer.close())
    if report.outcome is not CloseOutcome.REFUSED:
        return 0
    # The reason, not a paraphrase of it: `close()` already worded it for the owner, and a
    # second wording here would be a second vocabulary for one condition (DEC-043).
    asyncio.run(composer.flash(report.reason or "the console was not closed"))
    return 1


def _state_for_a_surface(config_path: Path | None, label: str):
    """The configuration and paths a surface runs on, or None with the reason printed."""
    paths = ProductionPaths.for_home(Path.home())
    try:
        config = _private_state_config(config_path or paths.config_path, paths)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return None
    wants_unit_directory = _supervisor_for_host().kind is SupervisorKind.SYSTEMD
    paths.ensure_directories(include_unit_directory=wants_unit_directory)
    try:
        # Migrates when it must, and is closed again: a surface leases its own connection.
        _open_domain_store(paths, include_unit_directory=wants_unit_directory).close()
    except (TimeoutError, StoreBelowFloorError) as error:
        # The panes start together, so a stuck set-up holder or a store from before the floor
        # stops each one: one sentence naming the cause, not a traceback per pane (v0.70.1
        # release review).
        print(f"{label.capitalize()} could not start: {error}", file=sys.stderr)
        return None
    return config, paths


def _run_surface(
    config_path: Path | None,
    runner: Callable[[TuiContext], AttachRequest | None],
    label: str,
) -> int:
    """Compose the local surface over the private store, run it, and honor what it hands back.

    One body, two entry points — `tui`'s combined dashboard and `pane`'s single-pane
    surface — because everything except *which surface runs* is identical: the same
    confinement check, the same migration, the same lease, the same failure message, the
    same attach handoff. Written twice, the copies had already started to drift within one
    stage, which is what a Tier-2 review caught.

    Migrations and the pre-migration backup run once, on a real connection that is closed
    before the surface starts; the surface itself works over a per-operation lease and holds
    no database handle between operations (DEC-035). That is the stated answer to the
    question DEC-023 recorded as open, superseded at the console-surface plan's close-out:
    the surface may now be long-lived beside attached sessions, and what keeps DEC-005's
    two-writer story simple is no longer "the terminal exec'd away", it is that the
    terminal's handle exists only inside a single store operation. The README states the
    reworded guarantee.

    Three pane processes start together and each runs this. They take turns on the set-up lock
    (`store_setup_lock`), and a migration already applied is a version read — so the
    concurrency is the two-writer story the bot and the surface already told, at one more
    writer.
    """
    from remote_agents.adapters.tui.attach import attach_to

    ready = _state_for_a_surface(config_path, label)
    if ready is None:
        return 1
    config, paths = ready
    connection = leased_connection(config.database_path)
    request = None
    try:
        request = runner(local_context(config, connection, paths))
    except Exception:
        _LOG.exception("%s failed", label)
        print(
            f"{label.capitalize()} failed. Any session it started is listed by:\n"
            "tmux -L remote-agents list-sessions",
            file=sys.stderr,
        )
        return 1
    finally:
        connection.close()
    return attach_to(request, switch_argv=_switch_argv())


def _switch_argv() -> Callable[[SessionId], tuple[str, ...]]:
    """The `switch-client` builder a console-hosted surface execs, on its own server.

    Bound to the socket this process runs inside, for `_surface_socket`'s reason: a surface in a
    disposable console that switched the client on the production server would be moving the
    owner's terminal from a test (DEC-144).
    """
    return partial(switch_client_argv, socket=_surface_socket())


def _enter_pane(name: str, config_path: Path | None = None) -> int:
    """Compose and run one console pane surface — the same composition `tui` runs."""
    from remote_agents.adapters.tui.panes import run_pane_surface

    return _run_surface(
        config_path, lambda context: run_pane_surface(name, context), f"the {name} pane"
    )


def _private_state_config(config_path: Path, paths: ProductionPaths):
    """Load a configuration that may only write inside the private state directory."""
    config = load_config(config_path)
    if config.database_path != paths.database_path:
        raise ConfigError(
            "production database path must be "
            f"{paths.database_path}; refusing to write outside the private state directory"
        )
    return config


def _console_features_available(working_directory: Path) -> bool:
    """Probe, on a disposable socket, whether this host's tmux can host the console.

    `doctor` is the one command an operator runs before trusting a deploy, so the console's
    window contract is proved here — by the same round trip the console will actually make —
    rather than discovered as a mid-composition failure the first time the surface starts.
    Any failure is a plain no: the probe is diagnosis, never a gate that can crash `doctor`.
    """
    from remote_agents.adapters.tmux.feature_probe import probe_features

    try:
        return probe_features(working_directory).panes_splittable
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return False


def _console_marks(socket: str = SOCKET_NAME) -> tuple[tuple[str, str, bool], ...] | None:
    """Read every slot-marked pane on the production server, for `doctor` (BL-043).

    Read-only: one `list-panes`. Beside `_console_features_available` and for its reason
    (DEC-015): the tmux knowledge stays in the composition root, and the doctor gets plain
    rows. A diagnostic never raises.

    **No server is no marks; a failed read is no answer.** tmux exits 1 naming the socket it
    could not reach when nothing is running, and that is a clean console. A timeout, a missing
    `tmux`, or any other failure answers None, so `doctor` omits the two fields rather than
    reporting a renamed console as absent.
    """
    from remote_agents.adapters.tmux.codec import console_marks_argv, parse_console_marks

    try:
        completed = subprocess.run(
            console_marks_argv(socket),
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if completed.returncode != 0:
            no_server = completed.returncode == 1 and (
                "no server running" in completed.stderr
                or "No such file or directory" in completed.stderr
            )
            return () if no_server else None
        return parse_console_marks(completed.stdout)
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return None


def _kept_worktrees(config) -> tuple[tuple[str, str, str], ...] | None:
    """Every session worktree recorded and not removed, with why it is kept, for `doctor`
    (BL-116). Read-only: a read-only connection, git's read verbs, and nothing migrated -- a
    store not at this build's schema answers None. Bounded overall, and a diagnostic never
    raises: any failure answers None, and `doctor` omits the list rather than report it empty.
    """
    try:
        if not database_is_ready(config.database_path):
            return None
        catalogue = ProjectCatalogueProvider(config.registry_path)
        catalogue.refresh()
        connection = sqlite3.connect(f"{config.database_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            kept = build_worktree_listing(connection=connection, project_paths=catalogue.paths)
            return asyncio.run(asyncio.wait_for(kept(), timeout=_KEPT_WORKTREES_TIMEOUT_SECONDS))
        finally:
            connection.close()
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return None


def _permission_failures(config) -> int | None:
    """How many running sessions have a permission failure that stands, for `doctor`. Read-only.

    A diagnostic never raises: any failure answers None, and `doctor` omits the line. A store
    from before the state table has no such sessions to count, and answers None too.
    """
    try:
        if not database_is_ready(config.database_path):
            return None
        connection = sqlite3.connect(f"{config.database_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return connection.execute(
                f"""SELECT COUNT(*) FROM session_permission_state p
                   JOIN sessions s ON s.session_id = p.session_id
                   WHERE {PERMISSION_REASON} IS NOT NULL AND s.state = ?""",
                (SessionState.RUNNING.value,),
            ).fetchone()[0]
        finally:
            connection.close()
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return None


def _unbound_sessions(config, paths: ProductionPaths) -> int | None:
    """How many live sessions would be refused a handoff, for `doctor`. Read-only.

    Running, of a provider that binds, not resumed, and not named by the rule `session-id` asks.
    Sessions started before this version count too: they are refused the same. A diagnostic
    never raises: any failure answers None, and `doctor` omits the line.
    """
    try:
        if not database_is_ready(config.database_path):
            return None
        hooks = profiles_bound_by_thread()
        bindings = FileThreadBindings(paths.activity_directory)
        connection = sqlite3.connect(f"{config.database_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            records = asyncio.run(SQLiteSessionStore(connection).list((SessionState.RUNNING,)))
        finally:
            connection.close()
        return sum(
            1
            for record in records
            if str(record.profile_id) in hooks
            and record.resume_source_id is None
            and not bindings.names(str(record.session_id), hooks[str(record.profile_id)])
        )
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return None


def _agents_in_use(config) -> dict[str, tuple[str, ...]] | None:
    """What uses each agent now, for `doctor` (BL-204). Read-only.

    A live session, a schedule that is not paused, a rollover that is not over. The automatic
    rollover switch is one for the whole computer, so by itself it names no agent. A diagnostic
    never raises: any failure answers None, and no agent counts as in use.
    """
    try:
        if not database_is_ready(config.database_path):
            return None
        connection = sqlite3.connect(f"{config.database_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            records = asyncio.run(SQLiteSessionStore(connection).list(LIVE_STATES))
            schedules = asyncio.run(SQLiteScheduleStore(connection).list())
            rollovers = asyncio.run(SQLiteRolloverStore(connection).open_rollovers())
        finally:
            connection.close()
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        return None
    sessions = Counter(str(record.profile_id) for record in records)
    scheduled = Counter(str(row.profile_id) for row in schedules if not row.paused)
    rolling = {str(rollover.profile_id) for rollover in rollovers}

    def counted(number: int, noun: str) -> tuple[str, ...]:
        return (f"{number} {noun}{'' if number == 1 else 's'}",) if number else ()

    return {
        agent: (
            *counted(sessions[agent], "live session"),
            *counted(scheduled[agent], "schedule"),
            *(("a rollover under way",) if agent in rolling else ()),
        )
        for agent in {*sessions, *scheduled, *rolling}
    }


def _service_pid(supervisor) -> int | None:
    """The running service's process id, under systemd only: launchd's pid verb would start a
    job that is not running."""
    if supervisor.kind is not SupervisorKind.SYSTEMD:
        return None
    completed = subprocess.run(
        supervisor.pid_command(),
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    )
    text = completed.stdout.strip()
    return int(text) if completed.returncode == 0 and text.isdigit() else None


def _service_search_path(supervisor, *, proc: Path = Path("/proc")) -> str | None:
    """The PATH the service looks for agents on, or None when it cannot be told.

    Read from the running service, whose PATH is not this shell's; on macOS it is the one the
    service's agent file carries. Nothing else of its environment is kept. Never raises."""
    try:
        if isinstance(supervisor, LaunchdSupervisor):
            return os.pathsep.join(str(folder) for folder in supervisor.search_path())
        pid = _service_pid(supervisor)
        if not pid:
            return None
        for item in (proc / str(pid) / "environ").read_bytes().split(b"\0"):
            if item.startswith(b"PATH="):
                return os.fsdecode(item[5:])
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        pass
    return None


def _service_lacks(supervisor, home: Path) -> tuple[str, ...] | None:
    """The agents a launch by the service would not find, or None when its PATH is not known."""
    path = _service_search_path(supervisor)
    if path is None:
        return None
    return tuple(
        str(profile.profile_id)
        for profile in closed_profiles()
        if resolve_profile_executable(profile.executable, home, path=path) is None
    )


def _sandbox_labels(supervisor) -> tuple[SandboxReading, ...]:
    """The AppArmor label of each process that decides whether a pane can sandbox (BL-147).

    The service's, under systemd only (launchd's pid verb would start a job that is not
    running), whose label the next tmux server inherits; the dedicated tmux server's, which
    every pane inherits and which outlives a service restart; and each provider daemon's that
    runs turns outside the pane and outlives the server, with the provider's own stop hint.
    Each is read on its own and an unreadable one is left out, so one failure never hides the
    others. Never raises.
    """
    from remote_agents.adapters.agents.registry import agent_daemons
    from remote_agents.adapters.supervisor.pane_confinement import read_confinement

    def tmux_server() -> int | None:
        gateway = TmuxGateway(SOCKET_NAME, AsyncTmuxRunner())
        return asyncio.run(asyncio.wait_for(gateway.server_pid(), timeout=5))

    readers: list[tuple[str, Callable[[], int | None], str | None]] = [
        ("service", partial(_service_pid, supervisor), None),
        ("tmux_server", tmux_server, None),
    ]
    try:
        readers += [("agent_daemon", daemon.pid, daemon.stop_hint) for daemon in agent_daemons()]
    except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
        pass
    readings: list[SandboxReading] = []
    for holder, read_pid, fix in readers:
        try:
            pid = read_pid()
            label = None if pid is None else read_confinement(pid)
        except Exception:  # noqa: BLE001 — a diagnostic probe reports, it never raises
            continue
        if label is not None:
            readings.append(SandboxReading(holder, label, fix))  # type: ignore[arg-type]
    return tuple(readings)


_KEPT_WORKTREES_TIMEOUT_SECONDS = 30.0
"""Bounds the whole listing: each git read has its own bound, and a host with many kept
worktrees must not hold `doctor` for minutes."""


def _command_succeeds(argv: tuple[str, ...]) -> bool:
    """Check one fixed local dependency command without a shell or captured content."""
    try:
        completed = subprocess.run(
            argv,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _doctor_report(paths: ProductionPaths, config, drift: dict[str, object]) -> dict[str, object]:
    """Build the installed service's health report -- the one `doctor` prints, for both callers.

    Extracted from `doctor`'s own branch when onboarding needed to end with it. Extracted rather
    than reimplemented, and that is the whole decision: a bespoke "did that work?" summary at the
    end of onboarding would be a second report to keep in step with the first, and the second one
    is the one nobody remembers to update when a component is added. Now there is one function,
    and `doctor` and `onboard` cannot disagree about what a healthy host is.
    """
    registry = load_registry(config.registry_path)
    catalogue = ProjectCatalogueProvider(config.registry_path).refresh()
    profiles = probe_profiles(
        closed_profiles(),
        resolve=lambda executable: _resolve_profile_executable(executable, paths.home),
    )
    supervisor = _supervisor_for_host()
    in_use = _agents_in_use(config)
    return production_doctor(
        core_ready=registry.error is None,
        database_ready=database_is_ready(config.database_path),
        ui_store_ready=database_is_ready(ui_database_path(config.database_path), UI_MIGRATIONS),
        tmux_ready=_command_succeeds(("tmux", "-L", SOCKET_NAME, "-V")),
        tmux_console_ready=_console_features_available(paths.home),
        console_marks=_console_marks(),
        worktrees=_kept_worktrees(config),
        unbound_sessions=_unbound_sessions(config, paths),
        permission_failures=_permission_failures(config),
        sandbox=_sandbox_labels(supervisor),
        telegram_ready=_telegram_credentials_are_private(paths),
        service_ready=_command_succeeds(supervisor.liveness_command()),
        profiles=profiles,
        registered_projects=len(registry.projects),
        catalogue_projects=len(catalogue.catalogue),
        # Carried on the healthy path too, so a green report says the config *was* compared
        # rather than leaving the operator to infer it from the absence of a complaint. Silence
        # and a passed check look identical otherwise.
        config_drift=drift,
        credential_file=_credential_file_state(paths),
        platform=_host_platform(),
        supervisor_kind=supervisor.kind,
        liveness_meaning=supervisor.liveness_meaning,
        release=_release_state(),
        claude_limits=_claude_limits_state(paths),
        hooks=_hooks_lines(paths),
        grok_hook=grok_hook_state(default_settings_path(paths.home, provider="grok")),
        opencode_plugin=_opencode_plugin_state(paths),
        limit_accounts=_limits_source_lines(config, paths),
        schedule_zone=schedule_zone_line(),
        screen_checks=_screen_check_lines(paths),
        remote_control=_remote_control_lines(paths),
        typed_again=_typed_again(),
        heard_from_daemon=_heard_from_daemon(),
        telemetry=_telemetry_line(config, paths),
        agents_in_use=in_use,
        service_lacks=_service_lacks(supervisor, paths.home) if in_use else None,
    )


def _telemetry_line(config, paths: ProductionPaths) -> str:
    """Whether the service hears its sessions' exports, asked of its own hold and of the port."""
    from remote_agents.application.doctor import telemetry_line
    from remote_agents.ports.session_telemetry import port_held

    port, held = config.telemetry_port, port_held(paths.telemetry_port_path)
    taken = False
    if port is not None and held is None:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                taken = True
        except OSError:
            pass
    return telemetry_line(port, held=held, taken=taken)


def _hooks_lines(paths: ProductionPaths) -> dict[str, str]:
    """Every curated agent that takes hooks, and how its own stand. One that cannot be read costs
    its line and never the report."""
    from remote_agents.adapters.agents.registry import hook_state, provider_descriptors
    from remote_agents.application.doctor import hooks_line
    from remote_agents.ports.hook_review import HookState

    lines: dict[str, str] = {}
    for descriptor in provider_descriptors():
        if descriptor.hooks is None:
            continue
        name = str(descriptor.hooks)
        review = None if descriptor.composer is None else descriptor.composer.hook_review
        waiting = None
        try:
            state = hook_state(name, default_settings_path(paths.home, provider=name))
        except HookInstallError as error:
            # Only the path can be refused here, and the installer would refuse it too.
            lines[str(descriptor.profile_id)] = f"{HookState.UNREADABLE.value} ({error})"
            continue
        except Exception:
            _LOG.exception("could not read the hooks of %s", descriptor.profile_id)
            state = HookState.UNREADABLE
        # Asked only of hooks that are there: an agent with none of ours has none to wait for.
        if review is not None and state is HookState.INSTALLED:
            try:
                waiting = asyncio.run(review.waiting(paths.home))
            except Exception:
                _LOG.exception("could not ask which hooks of %s wait", descriptor.profile_id)
        lines[str(descriptor.profile_id)] = hooks_line(
            name, state, review=None if review is None else review.title, waiting=waiting
        )
    return lines


_REMOTE_CONTROL_TIMEOUT_SECONDS = 15.0
"""Bounds one agent's reading, which runs that agent's own program."""


def _remote_control_lines(paths: ProductionPaths) -> dict[str, str]:
    """How Remote Control for this computer stands, for each agent that declares one. A read
    changes nothing, and one that fails costs its own line's reading and never the report."""
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.doctor import remote_control_line

    async def read(control: HostRemoteControl) -> HostRemoteControlStatus | None:
        try:
            return await asyncio.wait_for(control.status(), _REMOTE_CONTROL_TIMEOUT_SECONDS)
        except Exception as error:  # noqa: BLE001 — a diagnostic probe reports, it never raises
            _LOG.warning("could not read a Remote Control: %s", type(error).__name__)
            return None

    async def read_all(controls: list[HostRemoteControl]) -> list[HostRemoteControlStatus | None]:
        return await asyncio.gather(*map(read, controls))

    declared = {
        str(descriptor.profile_id): descriptor.remote_control.control
        for descriptor in provider_descriptors(agy_home=paths.home)
        if descriptor.remote_control is not None
    }
    read_now = asyncio.run(read_all(list(declared.values())))
    return dict(zip(declared, map(remote_control_line, read_now), strict=True))


_ASK_A_DAEMON_TIMEOUT_SECONDS = 15.0


def _daemon_says(asked: Callable[[], Awaitable[bool | None]]) -> bool | None:
    """What a running daemon answers `doctor`, or None when it does not say."""

    async def ask() -> bool | None:
        try:
            return await asyncio.wait_for(asked(), _ASK_A_DAEMON_TIMEOUT_SECONDS)
        except Exception as error:  # noqa: BLE001 — a diagnostic probe reports, it never raises
            _LOG.warning("could not ask an agent's daemon: %s", type(error).__name__)
            return None

    return asyncio.run(ask())


def _heard_from_daemon() -> dict[str, bool]:
    """Of each agent that declares a `thread_watch`, whether its running daemon tells of it."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    return {
        str(descriptor.profile_id): descriptor.daemon is not None
        and descriptor.daemon.tells_a_listener is not None
        and _daemon_says(descriptor.daemon.tells_a_listener) is True
        for descriptor in provider_descriptors()
        if descriptor.thread_watch is not None
    }


def _typed_again() -> tuple[str, ...]:
    """The agents whose running daemon no longer takes a message by the route they declare. One
    that does not say is left out."""
    from remote_agents.adapters.agents.registry import provider_descriptors

    return tuple(
        str(descriptor.profile_id)
        for descriptor in provider_descriptors()
        if descriptor.daemon is not None
        and descriptor.daemon.takes_messages is not None
        and _daemon_says(descriptor.daemon.takes_messages) is False
    )


def _screen_check_lines(paths: ProductionPaths) -> dict[str, str] | None:
    """What the service's screen check last read for each agent, from the record it keeps.

    Read only: `doctor` never runs a check itself, because a check starts real agents for up to
    a minute each. A record that cannot be read costs this line and never the report."""
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.tmux.screen_check import JsonScreenCheckLedger
    from remote_agents.application.doctor import screen_check_lines
    from remote_agents.ports.screen_check import NO_RECIPE

    try:
        descriptors = provider_descriptors()
        return screen_check_lines(
            JsonScreenCheckLedger(paths.state_directory / "screen-checks.json").read(),
            checkable=tuple(str(d.profile_id) for d in descriptors if d.screen_check is not None),
            unchecked={str(d.profile_id): NO_RECIPE for d in descriptors if d.screen_check is None},
        )
    except Exception:
        _LOG.exception("could not read the screen-check record")
        return None


def _limits_source_lines(config, paths: ProductionPaths) -> dict[str, str]:
    """Which source each declared limits switch names, worded with its cost, by config key.

    One loop over the specs the verticals declare (BL-164), so a new switch is reported with no
    edit here. The value is the loaded config's, where a refused file is worth reporting; the
    sentence is the spec's own (`LimitsSourceSpec.report`), so a credential file and the host
    it names stay spelled in the vertical that reads them. A provider account's line is under
    `limit_accounts.<its id>`, where its switch is kept, and ends with the place its key is kept,
    by the place's name alone.
    """
    from remote_agents.adapters.accounts import registry as accounts
    from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.application.limit_accounts import key_line
    from remote_agents.composition.limit_accounts import key_sources, keys_held

    lines: dict[str, str] = {}
    agents = provider_descriptors(opencode_home=paths.home, pi_home=paths.home)
    entered = EnteredKeyFile(paths.account_keys_path)
    for descriptor in agents:
        spec = descriptor.limits_source
        if spec is None:
            continue
        value = getattr(config, spec.config_key, spec.default)
        lines[spec.config_key] = spec.report.get(value, value)
    for account in accounts.account_descriptors():
        spec = account.switch
        value = config.limit_accounts.get(spec.config_key)
        said = spec.report[value if value in spec.cycle else spec.default]
        held = keys_held(account, key_sources(account, agents, entered))
        lines[f"limit_accounts.{account.id}"] = f"{said} · {key_line(held)}"
    return lines


def _claude_limits_state(paths: ProductionPaths) -> str:
    """One sentence on where the Claude figure comes from: is the status-line hop installed?

    Read off the owner's Claude settings file through the installer's own recogniser
    (`claude_status_line_hop_installed`), so this line and `install-agent-hooks --remove`
    agree about what installed means. The not-installed sentence names the command that
    installs it, because that is the whole action the reader can take.
    """
    settings_path = default_settings_path(paths.home, provider="claude")
    installed = claude_status_line_hop_installed(settings_path)
    if installed:
        return "status-line hop installed"
    return "status-line hop not installed (run remote-agents install-agent-hooks --provider claude)"


_OPENCODE_PLUGIN_LINES = {
    "current": "OpenCode plugin current",
    "out_of_date": "OpenCode plugin out of date (run remote-agents install-agent-hooks)",
    "not_ours": (
        "OpenCode plugin path holds something the installer did not write"
        " (move it aside, then run remote-agents install-agent-hooks)"
    ),
}


def _opencode_plugin_state(paths: ProductionPaths) -> str | None:
    """Whether the installed OpenCode plugin is this build's; None when none is installed.

    Asked through the installer's own path rule and ownership test (`opencode_plugin_state`), so
    the advice is a command the installer will carry out: a stale plugin of ours is replaced by
    `install-agent-hooks`, while anything else at that path is refused until it is moved aside.
    A probe that fails costs this line and never the report.
    """
    try:
        state = opencode_plugin_state(default_settings_path(paths.home, provider="opencode"))
    except HookInstallError as error:
        return f"OpenCode plugin could not be read: {error}"
    except Exception:
        _LOG.exception("could not read the installed OpenCode plugin")
        return "OpenCode plugin could not be read"
    return None if state is None else _OPENCODE_PLUGIN_LINES[state]


def _telegram_credentials_are_private(paths: ProductionPaths) -> bool:
    """Verify only the private credential-file boundary; never read or print its values."""
    try:
        paths.require_private_environment()
    except ConfigError:
        return False
    return True


def _credential_file_state(paths: ProductionPaths) -> dict[str, object]:
    """Ask the in-process parser whether the credential file still resolves, without reading it out.

    This is the check that makes retiring `EnvironmentFile=` safe to do at all. While systemd
    read the file, its parser was the one that mattered and this one was exercised only on
    macOS; afterwards ours is the only reader on both platforms. The two disagree about quoted
    values, `;` comments, lines without `=`, backslash escapes and line continuations, so a
    file that started the service yesterday can refuse to start it after the unit changes --
    and the previous Telegram check would still report green, because it stats permissions
    without parsing.

    Nothing about the file's contents reaches the report: a diagnostic that prints the token to
    explain that the token is wrong has done more damage than the fault it names.
    """
    try:
        paths.require_private_environment()
    except ConfigError:
        # Already reported by the `telegram` component; named here so the two agree.
        return credential_file_report(
            readable=False, names_resolved=False, reason="credential_file_unavailable"
        )
    try:
        _load_private_telegram_secrets(paths)
    except ConfigError:
        return credential_file_report(
            readable=True, names_resolved=False, reason="credential_file_unresolved"
        )
    return credential_file_report(readable=True, names_resolved=True, reason=None)


def _resolve_serve_secrets(
    paths: ProductionPaths, *, environment: Mapping[str, str] | None = None
) -> TelegramSecrets:
    """Resolve the Telegram credential for a serving process, from either supported source.

    The environment is tried first and the checked private file second, and that order is the
    decision rather than an implementation detail.

    **The original reason has since expired, and the ordering is now kept for a different one
    -- recorded rather than quietly re-justified.** It was: on the Linux host the two sources
    were the same path, because the unit's `EnvironmentFile=` named exactly `environment_path`,
    so ordering could not change which values arrived, only which *parser* read them; env-first
    kept the running host on systemd's parser and was said to "stop mattering the day
    `EnvironmentFile=` leaves the unit". Task 2.0 was that day. No unit declares
    `EnvironmentFile=` any more, so systemd injects nothing, the environment is normally empty
    for a serving process, and on both platforms the file is what is actually read.

    What the ordering does now is narrower and worth keeping: it lets an operator override the
    file for one invocation without editing it -- exporting the three variables to reproduce a
    fault, or to run against a second bot -- and it keeps any host that still injects them
    (a hand-written unit, a shell wrapper, a container) working exactly as before rather than
    being silently switched to a different source by an upgrade. Both are reasons to prefer an
    explicit, per-process signal over a file on disk, which is the general form of the rule.

    The fallback is what makes a launchd host possible at all. `launchd.plist(5)` has no
    `EnvironmentFile` equivalent, and its only mechanism -- `EnvironmentVariables` -- puts the
    value inside the plist, where `launchctl print` reads it back. So on macOS nothing injects
    the variables and the file is the only source; `require_private_environment` has always
    enforced 0600, owner and regular-file-ness on it, by the same POSIX calls on both platforms.
    That used to end "no test runs on Darwin yet, so that is a claim about the code, not a
    measured one". It is measured now: the two-OS CI matrix runs `tests/integration` -- which
    holds `test_secret_sources.py` -- on `macos-latest` in a manual run, and the macOS acceptance
    drill onboarded a real Mac whose credential file `require_private_environment` accepted.

    **A partial environment refuses rather than falling back**, and that distinction is the
    reason this is a function rather than an `or`. Absent means nothing injected the variables,
    which is what a launchd host looks like. Partial means something tried and got it wrong --
    a typo'd variable name, a rotation that rewrote only the token line -- and the two are
    indistinguishable to a check that merely asks whether all three arrived. Falling back there
    would start the service on the *previous* credential and say nothing, which is strictly
    worse than the pre-existing behaviour it would replace: both serve call sites used to reach
    `load_secrets()` at its raising default, so any missing variable stopped the process.
    Nothing downstream would catch it either -- `doctor`'s Telegram component checks the file's
    permissions, not which credential the running service actually resolved.
    """
    values = os.environ if environment is None else environment
    # **Membership, not truthiness.** A blank assignment -- `REMOTE_AGENTS_OWNER_CHAT_ID=` --
    # is a line somebody wrote, and one upstream template variable going empty blanks all three
    # at once. Asking whether any *value* is truthy answers "no" for that file exactly as it
    # does for a host that injected nothing, so the resolver would fall back and serve the
    # previous credential without a word. Asking whether the *key* is there separates "nothing
    # ran" from "something ran and produced nothing".
    if any(name in values for name in TELEGRAM_SECRET_VARIABLES):
        # An injection mechanism is present and is expected to supply all three.
        # `production=True` is what turns a gap -- missing or blank, which `load_secrets`
        # already treats alike -- into a ConfigError naming the variables, rather than a silent
        # fall-through to a different credential.
        injected = load_secrets(values)
        assert injected is not None
        return injected
    return _load_private_telegram_secrets(paths)


def _load_private_telegram_secrets(paths: ProductionPaths) -> TelegramSecrets:
    """Read the checked private credential file, for the audit *and* for a serving process.

    It had one caller when it was written -- the read-only `telegram-ui-audit` -- and the
    docstring said so. It now has two: `_resolve_serve_secrets` reaches it on any host where
    nothing injected the variables, which is every launchd host. That makes this a live
    credential path rather than a diagnostic one, so an error path loosened or a result cached
    here on the assumption that only a diagnostic reads it would change what the running
    service authenticates as.
    """
    environment_path = paths.require_private_environment()
    environment: dict[str, str] = {}
    try:
        contents = environment_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        # The fourth member of the decode class swept in this stage, and the only one that
        # had no handler at all: every other malformed-environment-file path here raises
        # ConfigError, so a truncated or wrongly-encoded file was the one shape that came out
        # as a raw traceback. The message deliberately says nothing about the file's content
        # -- this is the credential file.
        raise ConfigError("Telegram environment file is unreadable") from error
    for line in contents.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        name, separator, value = stripped.partition("=")
        if not separator:
            raise ConfigError("Telegram environment file contains an invalid assignment")
        # A *matched* surrounding quote pair is stripped, because on the Linux host this file
        # and the unit's `EnvironmentFile=` are the same path -- so systemd's parser reads it
        # there and this one reads it on macOS, and the two disagreeing means identical bytes
        # produce two different bot tokens. systemd unquotes; a bare `partition` would keep the
        # quotes and authenticate as `"token"`, failing at runtime with nothing pointing back
        # here. Unbalanced quotes are left alone rather than half-eaten.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        environment[name] = value
    secrets = load_secrets(environment)
    assert secrets is not None
    return secrets


def _print_session_history(arguments) -> int:
    """Print one session's recorded lifecycle events (BL-030).

    Reads through the same private-state guard every other command uses, so a history read
    cannot be pointed at a database outside the owner's state directory. Nothing here is
    mutable and nothing is sent anywhere -- it is the read half the table has been missing.
    """
    paths = ProductionPaths.for_home(Path.home())
    try:
        # Called for its refusal, not its value: `_private_state_config` raises when the
        # config names a database outside the owner's private state directory, which is what
        # stops a history read being pointed at an arbitrary file.
        _private_state_config(arguments.config or paths.config_path, paths)
        session_id = SessionId.parse(arguments.history)
    except (ConfigError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    try:
        connection = _open_domain_store(paths)
    except StoreBelowFloorError as error:
        print(f"The history could not be read: {error}", file=sys.stderr)
        return 1
    try:
        store = SQLiteSessionStore(connection)
        record = asyncio.run(store.get(session_id))
        if record is None:
            print(f"no session recorded for {session_id}", file=sys.stderr)
            return 1
        events = asyncio.run(store.events(session_id))
    finally:
        connection.close()
    if arguments.json:
        print(
            json.dumps(
                {
                    "session": str(session_id),
                    "state": record.state.value,
                    "events": [
                        {
                            "event": event.event_type,
                            "at": event.created_at.isoformat(),
                            "error_code": event.error_code,
                        }
                        for event in events
                    ],
                },
                sort_keys=True,
            )
        )
        return 0
    print(f"{session_id} · {record.state.value}")
    for event in events:
        suffix = f" ({event.error_code})" if event.error_code else ""
        print(f"  {event.created_at.isoformat()}  {event.event_type}{suffix}")
    return 0
