"""The hook's entry point, deliberately reachable without the composition root.

`bootstrap` is where every adapter is wired together, so importing it costs the Telegram
service, httpx, sqlite3, rich and asyncio. That is the right price for starting the service
and the wrong one for this: the command installed into the operator's global settings file
fires on `Stop`, `StopFailure`, `Notification` and `SessionEnd` in *every* Claude session on
the machine, including every session this service did not start and will do nothing about.
Measured before the split, that was 678 modules and about a quarter of a second per event,
in front of an environment check whose whole purpose is to answer "not mine" immediately.

So the module lives beside the composition root rather than inside it, and `__main__` routes
to it before `bootstrap` is imported at all. `bootstrap` still owns the subcommand for a
caller that already has it loaded -- `main(["agent-event"])` keeps working -- and delegates
here, so there is one implementation and not two that must agree.

`session-id` lives here too, because it asks the hook's question from the other side: a handoff
writer, run as an agent's tool command, asks which managed session it belongs to, and gets the
answer the hook drain would give for that agent (DEC-128). `bind-thread` is the command that makes
that answer possible for a fresh conversation: the service types it once into its own pane.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from remote_agents.adapters.agents.hook_licences import HOOK_NAMES
from remote_agents.ports.argv_text import NonEchoingArgumentParser

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from remote_agents.ports.provider_descriptor import HookLicence

#: `session-id`'s exit for a shell no managed session owns, and for any failure to tell. The
#: handoff writer reads it as "unsupervised" and writes nothing; 2 stays argparse's usage error.
NOT_MANAGED = 3

HOOK_PROVIDERS = ("claude", "codex", "opencode", "cursor")
"""Hook names on the currently launchable profile descriptors (including shell identity)."""


# Every name a licence is declared for: each profile's own hook, and the hook of each other
# program a profile declares (Grok's is no profile descriptor's: `cursor-agent` keeps Cursor's
# licence). Read from the one door the hook may afford (`hook_licences`), never named here.
HOOK_COMMAND_PROVIDERS = HOOK_NAMES


def spool_from_stdin(activity_directory: Path | None, *, provider: str = "claude") -> int:
    """Read one hook payload from stdin and record it, reporting success whatever happens.

    Every import is deferred into the call for the reason the module docstring gives: a hook
    that decides it has nothing to do should pay for as little as possible on the way to that
    conclusion.
    """
    from remote_agents.adapters.agents.activity_spool import spool_agent_event
    from remote_agents.config import ConfigError
    from remote_agents.production import ProductionPaths

    try:
        resolved = activity_directory or ProductionPaths.for_home(Path.home()).activity_directory
    except (ConfigError, RuntimeError):
        return 0
    try:
        payload = sys.stdin.buffer
    except (AttributeError, ValueError):
        # `sys.stdin` is None when the process was started with no stdin at all, and a closed
        # one raises. Both were outside every guard here, so the attribute access itself
        # raised into the agent's session -- the one outcome this whole path is arranged to
        # prevent, arriving before the function that promises never to raise was even called.
        return 0

    # The one vertical this hook was installed for, imported only once the spool has decided
    # the session is ours, and inside its guard: a descriptor would cost every vertical and
    # its usage readers, and even one vertical is too much for the "not mine" path (BL-050).
    def licence() -> HookLicence | None:
        from remote_agents.adapters.agents.hook_licences import hook_licence

        return hook_licence(provider)

    return spool_agent_event(
        payload, activity_directory=resolved, licence=licence, hook_name=provider
    )


def run_agent_event(argv: list[str] | None = None) -> int:
    """Parse this subcommand's own arguments, so reaching it needs no other parser."""
    # `NonEchoingArgumentParser`, like every other parser in this project. This one is the
    # reason the architecture test exists: `__main__` routes `agent-event` here *without*
    # importing `bootstrap` -- deliberately, because the hook fires in every Claude session and
    # the composition root costs 678 modules -- so the defence `bootstrap` had did not reach the
    # shipped entry point, and `remote-agents agent-event --bot-token=<token>` printed the
    # credential through the exact message the leak was first filed for. The test driving it
    # drove `bootstrap.main`, which is not the path the console script takes.
    parser = NonEchoingArgumentParser(prog="remote-agents agent-event")
    parser.add_argument("--activity-dir", type=Path)
    parser.add_argument("--provider", choices=HOOK_COMMAND_PROVIDERS, default="claude")
    arguments = parser.parse_args(argv)
    return spool_from_stdin(arguments.activity_dir, provider=arguments.provider)


def resolve_session_id(
    environment: Mapping[str, str],
    cwd: str | None,
    activity_directory: Path | None,
    *,
    licence: Callable[[str], HookLicence | None],
) -> str | None:
    """The managed session the calling tool shell belongs to, by its provider's own rule.

    A shell carrying the thread variable of a provider that names its sessions from the payload
    is placed by an exact thread binding against the live roster through
    `hook_identity.resolve`. Its session
    variable is never read: the shell inherits the environment of whichever pane started the
    provider's daemon, measured naming another session (DEC-128). No roster, or none that places
    the thread, is nobody's -- where the hook, with no roster, keeps the variable: a handoff
    stamped with a session the variable merely inherited is worse than none.

    A provider that names its sessions by conversation sets its own variable in each shell, and
    that one decides where it is set. The conversation variable this project launched a pane with
    is only inherited, so it names no session on a server that session shares.

    Any other shell is named by its pane's variable, as its hooks are -- unless such a
    provider's roster names that variable's session, or exists and cannot be trusted. A daemon
    shell whose thread variable is missing carries the starter's variable; a trusted roster that
    lists the starter tells it apart, an untrusted one cannot, so both are nobody's. With no
    roster written at all (no service yet), the variable decides, as it does for the hook.

    The exact binding is a recorded resume id, or a thread bound by `bind-thread`. Current-turn
    and conversation marks may veto it but cannot establish ownership: their bootstrap uses
    folder/time heuristics. A fresh conversation without a binding refuses. The shell may change
    folders before asking without changing its recorded binding.
    """
    from remote_agents.adapters.agents.hook_identity import (
        UNTRUSTED,
        inspect_roster,
        resolve,
        roster_path,
    )
    from remote_agents.ports.provider_descriptor import HookIdentity
    from remote_agents.ports.session_identity import SESSION_ID_VARIABLE, safe_session_id

    inherited = safe_session_id(environment.get(SESSION_ID_VARIABLE))
    for hook_name in HOOK_PROVIDERS:
        found = licence(hook_name)
        if found is None or found.identity not in {
            HookIdentity.PAYLOAD_THREAD,
            HookIdentity.PAYLOAD_CONVERSATION,
        }:
            continue
        roster = (
            None
            if activity_directory is None
            else inspect_roster(roster_path(activity_directory, hook_name))
        )
        if roster is UNTRUSTED:
            return None
        if found.identity is HookIdentity.PAYLOAD_CONVERSATION:
            from remote_agents.adapters.agents.turn_markers import FileConversationOwners

            def place(conversation: str | None, roster=roster) -> str | None:
                """The live session that owns this conversation, by the roster or its owner mark."""
                if conversation is None or activity_directory is None:
                    return None
                if roster is None:
                    return FileConversationOwners(activity_directory).owner(conversation)
                return resolve(
                    conversation,
                    cwd,
                    roster,
                    conversation_only=True,
                    activity_directory=activity_directory,
                )

            def shared(session_id: str | None, found=found) -> bool:
                """Whether the session runs where an inherited variable may be another pane's."""
                return (
                    session_id is not None
                    and activity_directory is not None
                    and found.on_shared_server is not None
                    and found.on_shared_server(activity_directory, session_id)
                )

            variable, shell_variable = found.conversation_variable, found.shell_variable
            passed_on = None if variable is None else safe_session_id(environment.get(variable))
            if shell_variable is not None and environment.get(shell_variable) is not None:
                # The provider's own word for this one shell, so it decides alone. A shell it
                # places nowhere is nobody's: the server it runs in may have been started from
                # any agent's pane, whose id is then all that the shell inherited.
                stated = safe_session_id(environment.get(shell_variable))
                session_id = place(stated)
                if session_id is not None:
                    return session_id
                if passed_on is not None:
                    return inherited if roster is None and stated == passed_on else None
                return None
            elif passed_on is not None:
                session_id = place(passed_on)
                if session_id is None and roster is None:
                    session_id = inherited
                return None if shared(session_id) else session_id
            # No conversation variable: a legacy v1 shell on this provider can still be named
            # by a live pane on the roster only if that id is actually on it. Beside a roster
            # that does not name it, another provider's shell still falls through to its own
            # environment rule below.
            if roster and any(entry.session_id == inherited for entry in roster):
                return None if shared(inherited) else inherited
            continue
        thread = None if found.thread_variable is None else environment.get(found.thread_variable)
        if thread:
            return (
                resolve(
                    thread, cwd, roster, require_exact=True, activity_directory=activity_directory
                )
                if roster
                else None
            )
        if roster and any(entry.session_id == inherited for entry in roster):
            return None
    return inherited


def run_session_id(argv: list[str] | None = None) -> int:
    """Print the calling shell's managed session id alone on one line; exit 3 when it has none.

    It writes one file: the root its caller reports. On the exit-0 path, when the caller's
    environment carries `PLANNING_HANDOFF_ROOT`, the root it names is recorded for the session
    under `<activity directory>/roots/` if it passes `acceptable_root`. A refused or unwritten root
    prints one line on stderr and never changes stdout or the exit code.

    Besides that one file it only reads: the environment, the folder and the roster file, and
    never the database. Any failure past argument parsing and before the id is printed exits 3,
    never a traceback: the writer then writes nothing, which is the safe answer to a question
    this could not settle.
    """
    from remote_agents.adapters.agents.hook_licences import hook_licence
    from remote_agents.adapters.agents.reported_roots import FileReportedRoots
    from remote_agents.adapters.workflow.roots import acceptable_root
    from remote_agents.config import ConfigError
    from remote_agents.ports.session_identity import HANDOFF_ROOT_VARIABLE
    from remote_agents.production import ProductionPaths

    parser = NonEchoingArgumentParser(prog="remote-agents session-id")
    parser.add_argument("--activity-dir", type=Path)
    arguments = parser.parse_args(argv)
    activity_directory = arguments.activity_dir
    if activity_directory is None:
        try:
            activity_directory = ProductionPaths.for_home(Path.home()).activity_directory
        except (ConfigError, RuntimeError):
            activity_directory = None
    try:
        cwd: str | None = os.getcwd()
    except OSError:
        # A folder removed under the shell; the exact resume id can still place its thread.
        cwd = None
    try:
        session_id = resolve_session_id(os.environ, cwd, activity_directory, licence=hook_licence)
    except Exception:
        session_id = None
    if session_id is None:
        if sys.stderr is not None:
            # None when fd 2 was closed, and `print(file=None)` would write to stdout.
            print("remote-agents: this shell belongs to no managed session", file=sys.stderr)
        return NOT_MANAGED
    try:
        print(session_id, flush=True)
    except OSError:
        # A closed stdout (`BrokenPipeError`): the writer did not get the id.
        return NOT_MANAGED
    reported = os.environ.get(HANDOFF_ROOT_VARIABLE)
    if reported is None:
        return 0
    why = None
    try:
        root = acceptable_root(reported)
        if root is None:
            why = "not an absolute path to a git top level this user owns"
        elif activity_directory is None:
            why = "no activity directory"
        else:
            roots = FileReportedRoots(activity_directory, accept=acceptable_root)
            if not roots.record(session_id, root):
                why = "could not write it"
    except Exception:
        why = "could not write it"
    if why is not None and sys.stderr is not None:
        try:
            print(f"session-id: root not recorded: {why}", file=sys.stderr)
        except OSError:
            pass
    return 0


def run_bind_thread(argv: list[str] | None = None) -> int:
    """Spend the launch's nonce to bind this shell's thread to the session; exit 3 when refused.

    The service types this into its own pane. Success prints nothing, because the pane shows it.
    Every refusal says why on stderr, naming no secret, and writes nothing. Both flags are optional
    to the parser so a missing one is a refusal like any other, not a usage error.
    """
    from remote_agents.adapters.agents.hook_licences import hook_licence
    from remote_agents.adapters.agents.thread_binding import consume_nonce
    from remote_agents.ports.provider_descriptor import HookIdentity
    from remote_agents.production import ProductionPaths

    parser = NonEchoingArgumentParser(prog="remote-agents bind-thread")
    parser.add_argument("--session")
    parser.add_argument("--nonce")
    parser.add_argument("--activity-dir", type=Path)
    arguments = parser.parse_args(argv)
    why: str | None
    try:
        activity_directory = (
            arguments.activity_dir or ProductionPaths.for_home(Path.home()).activity_directory
        )
        thread = None
        for hook_name in HOOK_PROVIDERS:
            found = hook_licence(hook_name)
            if found is None or found.identity is not HookIdentity.PAYLOAD_THREAD:
                continue
            if found.thread_variable is not None and os.environ.get(found.thread_variable):
                thread = os.environ[found.thread_variable]
                break
        why = (
            "this shell has no thread"
            if thread is None
            else consume_nonce(activity_directory, arguments.session, arguments.nonce, thread)
        )
    except Exception:
        why = "could not bind"
    if why is None:
        return 0
    if sys.stderr is not None:
        try:
            print(f"remote-agents: thread not bound: {why}", file=sys.stderr)
        except OSError:
            pass
    return NOT_MANAGED
