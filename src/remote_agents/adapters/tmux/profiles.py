"""Local executable/version checks for closed profile definitions."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from remote_agents.adapters.tmux.runtime import LaunchProfile
from remote_agents.domain.cli_generation import declared_programs
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import (
    ProfileCompatibility,
    ProfileDefinition,
    ProfileError,
    opencode_session_id,
)
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.session_identity import (
    HANDOFF_VERSIONS_VARIABLE,
    SESSION_ID_VARIABLE,
    SUPERVISOR_ID_COMMAND_VARIABLE,
    SUPPORTED_HANDOFF_VERSIONS,
)
from remote_agents.ports.terminal_text import probe_version_line

_RESUME_ARGUMENTS = {
    "claude": ("--resume",),
    "codex": ("resume",),
    # Grok Build, once the channel switch points the alias at it: `--resume <uuid>` reopens that
    # session in its own recorded folder (2.0.13, measured 2026-12-08). Reached by a restart
    # resume `GrokConversations.holds` confirmed, or by a session its catalogue listed.
    "cursor-agent": ("--resume",),
    "opencode": ("--session",),
    # From the folder the conversation was held in: from another one Pi asks whether to fork it,
    # and an id with no file ends it at once (`docs/acceptance-pi-events.md`, 0.85.1).
    "pi": ("--session",),
    # From any folder. An id that is not there opens a new, empty conversation
    # (`docs/acceptance-agy-files.md`, 1.6.3).
    "agy": ("--conversation",),
}


@dataclass(frozen=True)
class _PrivateSession:
    version: re.Pattern[str]
    arguments: tuple[str, ...]
    variable: str
    new_id: Callable[[str], str]
    #: The same recipe when this service owns the server: `{server}` is the address it chose,
    #: and `password_variable` carries the credential it minted. None when the provider has no
    #: server this adapter can own.
    served_arguments: tuple[str, ...] | None = None
    password_variable: str | None = None
    #: The recipe on the provider's own shared server, which the CLI finds by itself.
    shared_arguments: tuple[str, ...] | None = None


# The shared v2 server outlives its client and runs every session on the host, so a pane on it
# carries no identity. A private server runs this pane's session alone, so it inherits it.
_PRIVATE_SESSIONS = {
    "opencode": _PrivateSession(
        re.compile(r"^(?:opencode\s+)?v?2\."),
        ("--standalone", "--session"),
        "REMOTE_AGENTS_OPENCODE_SESSION",
        opencode_session_id,
        served_arguments=("--server", "{server}", "--session"),
        password_variable="OPENCODE_PASSWORD",
        shared_arguments=("--session",),
    ),
}


_READINESS_MARKERS = {
    "claude": "Claude Code",
    "codex": "Codex",
    # **`Ask anything`, and deliberately not the punctuation after it.** This read
    # `Ask anything...` — three ASCII full stops — and opencode draws `Ask anything…`, one
    # U+2026. They never matched, so every opencode launch waited out the whole 20-second
    # startup budget and reported `startup_error` for an agent that had come up fine. Found on
    # the owner's live service on 2026-09-10, by a drill for an unrelated feature; nothing in
    # the suite could see it, because the marker was only ever compared against itself.
    #
    # Matched on the words alone so a vendor's choice between an ellipsis character and three
    # dots — or a change of the prompt that follows — costs nothing.
    "opencode": "Ask anything",
    "cursor-agent": "Grok Build",
    # The context figure on the last row, `0.0%/128k`, drawn with the prompt box. Not the version
    # line, which `quietStartup` hides, and not `0.0%/`, which only a fresh session shows
    # (`docs/acceptance-pi-screens.md`, 0.85.1).
    "pi": "%/",
    # The last row, under the empty box, and never on the trust question or a first-run page
    # (`docs/acceptance-agy-screens.md`, 1.6.3).
    "agy": "? for shortcuts",
}
#: The fixed variables a profile's launch adds for the program it declares are the vertical's
#: (`VerifiedProgram.environment`), read from the declared program table.
#: The one readiness blocker: claude's *pre-trust* line, spelled here as a readiness fact.
#:
#: A readiness blocker is a string whose presence alone **answers** the launch: an agent that
#: has drawn its folder-trust question has finished starting and will not start further, so the
#: first capture carrying one is the conclusion rather than a reason to poll on to the end of
#: the budget.
#:
#: **No dialog wording is a blocker** (BL-052). Codex's question and cursor-agent's heading used
#: to be listed here. Every dialog is now recognised by `TmuxTerminal._is_awaiting_trust`'s
#: classifier, which needs the vertical's question, its affirmative and its `identifies_by`
#: together, read from the declarations composition hands the terminal (`trust_dialogs`). One
#: string alone is too easy to meet: an agent that merely *writes* a dialog's heading would
#: otherwise read as stopped on it, and the decline guard would let its pane be killed. On every
#: committed capture the classifier gives the answer the old strings gave.
#:
#: claude's entry is drawn on the same screen as its dialog, as the box's first line
#: (`tests/fixtures/panes/claude/dialog_trust.txt`), and is not part of the dialog the vertical
#: declares. It is the one lone-phrase trigger left, and it predates BL-052.
_PRE_TRUST_SCREENS = {
    "claude": ("Accessing workspace:",),
}


#: How long after its readiness marker each agent may still raise a folder-trust dialog.
#:
#: **Measured 2026-09-08, in wall-clock** -- see
#: `docs/acceptance-2026-09-08-untrusted-launch.md` section 1. Sample counts are not used:
#: each poll costs a tmux round-trip as well as its sleep, so converting a sample index at the
#: sleep interval understates real elapsed time.
#:
#: `codex` is the entry that earns the mechanism. Its banner and its dialog are **0.081-0.084 s
#: apart** across five launches, and its banner is its readiness marker -- so a launch whose
#: deciding capture lands in that window reports a ready agent that is about to stop on a
#: question. 0.1 s is the measured maximum plus one poll interval (0.01 s), rounded up.
#: **0.158.0 widened the gap to 0.247-0.263 s** (five launches, 2026-09-28): its banner is now
#: a placeholder composer ("Ask Codex to do anything") drawn before the dialog, so 0.3 s.
#: **0.162.0 widened it again, past 0.3 s**: 0.262-0.460 s over 30 launches into fresh git
#: repos (2026-10-09), and 13 of them returned ready over a pane that then drew the dialog.
#: 0.75 s is the owner's ruling, about 1.6x the worst gap measured, and was re-measured
#: against the same drill (`docs/acceptance-2026-10-09-codex-trust-settle.md`). **Launches
#: only:** a resume has no readiness marker, so its window opens at the first thing its pane
#: draws rather than at a banner, and no resume was measured.
#:
#: `claude` is 0.0 because ten launches produced **no dialog at all** on this host, which makes
#: its gap *undefined* rather than zero. The number is a floor chosen in the absence of the
#: race, not a measurement of it, and the acceptance document says so; a host that does raise
#: the dialog is where to re-measure. (The measurement covered `claude-remote` too, which was
#: the same binary under a second curated id and is retired as of 0.41.0.)
#:
#: `cursor-agent` runs Grok Build, which raised no trust question in the copy measured, so its
#: gap is unmeasured. 0.35 s is kept from the program the alias ran before (0.22 s measured
#: 2026-12-08, times about 1.6, Codex's rule): it costs a launch a third of a second, and a
#: window too short would record a launch RUNNING over a question.
#:
#: `pi` asks before it draws its ready sign, 0.23 s after the launch (six launches, 0.85.1,
#: 2026-12-23), so a launch has no gap. A resume has no ready sign and opens its window at the
#: first thing drawn, which is the question itself. 0.23 s times about 1.6, Codex's rule.
#:
#: `agy` asks before it draws its ready sign too. Its logo comes first: the question followed it by
#: 0.03-0.11 s in 18 of 22 starts and by 1.00-1.15 s in the other 4 (1.6.3, 2026-12-23, alone and
#: five at once), and a resume opens its window at that logo. 1.15 s times about 1.6.
#:
#: `opencode` is absent rather than zero, because an unmeasured agent and an agent measured at
#: zero are different things and the `.get` default is where the first belongs.
_TRUST_SETTLE_SECONDS = {
    "claude": 0.0,
    "codex": 0.75,
    "cursor-agent": 0.35,
    "pi": 0.4,
    "agy": 1.8,
}

#: What each agent draws only after its shared daemon has answered, for an agent whose daemon a
#: Remote Control change restarts (BL-037).
#:
#: **Measured 2026-10-10 on codex-cli 0.162.1** (`docs/acceptance-2026-10-codex-enable-race.md`).
#: Codex draws its banner and prompt at about 0.33 s, before its daemon answers (0.55 s), and
#: its footer -- `<model> <effort> · <cwd> · ...` -- at 1.06-1.26 s. The footer names the model,
#: which comes from the handshake's `model/list`. It was on screen in every pane that survived a
#: daemon restart and absent from every pane that died. The cwd after ` · ` is what this
#: matches: the prompt's own hint line (`← for agents · ? for shortcuts`) has no path in it.
#:
#: Absent for every other agent: they start no shared daemon a change can restart.
_HANDSHAKE_MARKERS = {
    "codex": re.compile(r" · [~/]"),
}


def probe_profiles(
    profiles: tuple[ProfileDefinition, ...],
    *,
    resolve: Callable[[str], Path | None] | None = None,
    run_version: Callable[[tuple[str, ...]], str] | None = None,
) -> tuple[ProfileCompatibility, ...]:
    """Probe each fixed profile independently without launching an interactive agent."""
    resolve = _resolve_executable if resolve is None else resolve
    run_version = _run_version if run_version is None else run_version
    results: list[ProfileCompatibility] = []
    for profile in profiles:
        path = resolve(profile.executable)
        if path is None:
            results.append(
                ProfileCompatibility(
                    profile.profile_id, False, None, "BLOCKED", "executable_missing"
                )
            )
            continue
        try:
            printed = run_version((str(path), *profile.version_argv))
        except (OSError, subprocess.SubprocessError):
            printed = None
        version = None if printed is None else probe_version_line(printed)
        if version is None:
            results.append(
                ProfileCompatibility(
                    profile.profile_id, True, None, "AVAILABLE", "version_probe_failed"
                )
            )
            continue
        results.append(ProfileCompatibility(profile.profile_id, True, version, "AVAILABLE", None))
    return tuple(results)


def _resolve_executable(executable: str) -> Path | None:
    resolved = shutil.which(executable)
    return Path(resolved) if resolved is not None else None


def _run_version(argv: tuple[str, ...]) -> str:
    executable_directory = str(Path(argv[0]).parent)
    environment = os.environ | {
        "PATH": f"{executable_directory}:{os.environ.get('PATH', '')}".rstrip(":")
    }
    completed = subprocess.run(
        argv,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=5,
        env=environment,
    )
    return completed.stdout


def build_launch_profile(
    definition: ProfileDefinition,
    executable: Path,
    session_id: SessionId,
    environment: dict[str, str],
    *,
    remote_control: bool = False,
    version: str | None = None,
    server: AgentServerAddress | None = None,
) -> LaunchProfile:
    """Resolve a reviewed definition into a fixed tmux profile for one opaque session.

    `remote_control` selects between the definition's two curated argvs. An agent with no
    reviewed variant **ignores** it rather than refusing: the answer comes from one host-wide
    setting read once per launch, not per agent, so launching codex while the Claude row reads
    *on* is the ordinary case and not an error to report to the owner.
    """
    if not executable.is_absolute():
        raise ValueError("profile executable must be absolute")
    curated_argv = definition.launch_argv
    if remote_control and definition.remote_control_argv is not None:
        curated_argv = definition.remote_control_argv
    argv = tuple(
        str(executable)
        if index == 0
        else f"ra-{session_id}"
        if argument == "{managed_name}"
        else argument
        for index, argument in enumerate(curated_argv)
    )
    argv, environment = private_session_launch(
        definition.profile_id, version, argv, environment, session_id, server=server
    )
    return LaunchProfile(
        str(executable),
        argv,
        _with_session_identity(
            environment | dict(declared_programs().launch_environment(definition.profile_id)),
            session_id,
            shared=_on_shared_server(definition.profile_id, version, server),
        ),
        _READINESS_MARKERS[str(definition.profile_id)],
        definition.graceful_keys,
        _PRE_TRUST_SCREENS.get(str(definition.profile_id), ()),
        _TRUST_SETTLE_SECONDS.get(str(definition.profile_id), 0.0),
        _HANDSHAKE_MARKERS.get(str(definition.profile_id)),
    )


def supports_private_session(profile_id: ProfileId, version: str | None) -> bool:
    """Whether the installed CLI is the generation this adapter's recipe was measured on."""
    recipe = _PRIVATE_SESSIONS.get(str(profile_id))
    return bool(recipe and recipe.version.match(version or ""))


def private_session_launch(
    profile_id: ProfileId,
    version: str | None,
    argv: tuple[str, ...],
    environment: dict[str, str],
    session_id: SessionId,
    resume_id: str | None = None,
    server: AgentServerAddress | None = None,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Use an exact conversation, on this service's server when it owns one.

    Without a server the provider's private one is used (`--standalone` for OpenCode 2); with
    one, the pane is only a client of a server this service started, so its address and the
    credential minted for it travel in the argv and the environment. The password is a secret:
    it goes into the pane's environment because that is the only channel the server reads it
    from, and the intent document that records this launch is written 0600 for that reason.

    On a shared server the pane carries neither, nor the conversation variable: when that
    server is stopped the pane starts it with its own environment, and every session on the
    host would inherit what this one carried.
    """
    recipe = _PRIVATE_SESSIONS.get(str(profile_id))
    if recipe and recipe.version.match(version or ""):
        conversation = resume_id or recipe.new_id(str(session_id))
        if server is not None and server.shared and recipe.shared_arguments is not None:
            private = (recipe.variable, recipe.password_variable)
            return (argv[0], *recipe.shared_arguments, conversation), {
                name: value for name, value in environment.items() if name not in private
            }
        if server is not None and recipe.served_arguments is not None:
            arguments = tuple(
                server.base_url if argument == "{server}" else argument
                for argument in recipe.served_arguments
            )
            served = dict(environment)
            if recipe.password_variable is not None:
                served[recipe.password_variable] = server.password
            return (argv[0], *arguments, conversation), served | {recipe.variable: conversation}
        return (argv[0], *recipe.arguments, conversation), environment | {
            recipe.variable: conversation
        }
    return argv, environment


def _on_shared_server(
    profile_id: ProfileId, version: str | None, server: AgentServerAddress | None
) -> bool:
    """Whether this pane is a client of a server other sessions run on too."""
    return server is not None and server.shared and supports_private_session(profile_id, version)


def _with_session_identity(
    environment: dict[str, str], session_id: SessionId, *, shared: bool = False
) -> dict[str, str]:
    """Name the session in its own environment, without writing into the shared curated one.

    `bootstrap._local_runtime` builds one allowed-environment mapping and closes over it for
    every profile factory, so mutating it would leak one session's identity into the next
    launch. A copy per profile is what keeps the variables per-session.

    A pane on a shared server gets the command alone: it is one string for the whole host,
    while the id and the handoff versions would leak into every session that server runs.
    """
    if shared:
        identity = (SESSION_ID_VARIABLE, HANDOFF_VERSIONS_VARIABLE)
        kept = {name: value for name, value in environment.items() if name not in identity}
        return kept | {SUPERVISOR_ID_COMMAND_VARIABLE: supervisor_id_command()}
    return environment | {
        HANDOFF_VERSIONS_VARIABLE: ",".join(map(str, SUPPORTED_HANDOFF_VERSIONS)),
        SESSION_ID_VARIABLE: str(session_id),
        SUPERVISOR_ID_COMMAND_VARIABLE: supervisor_id_command(),
    }


def supervisor_id_command() -> str:
    """The command a handoff writer runs to ask which managed session it belongs to (DEC-128).

    It names the running interpreter by absolute path, so an older `remote-agents` earlier on
    the pane's `PATH` cannot answer. `sys.argv[0]` is not used: under pytest, and in the live
    test, it names pytest rather than this program. `python -m remote_agents` is a supported
    entry point (`src/remote_agents/__main__.py`). The interpreter runs isolated (`-I`): the
    writer runs this from the checkout it works in, and plain `-m` would put that folder first
    on `sys.path`, so a `remote_agents` package there would answer for this install and a
    module named like the standard library's would break it. `-I` also ignores the pane's
    `PYTHON*` variables and the user's site directory; this install's own packages still load.
    """
    if not Path(sys.executable).is_absolute():
        raise ValueError("the running interpreter's path must be absolute")
    return shlex.join([sys.executable, "-I", "-m", "remote_agents", "session-id"])


def bind_thread_line(activity_directory: Path, session_id: str, nonce: str) -> str:
    """The `!` line that spends a launch's nonce, by this install's own interpreter.

    `-I` for the reason `session-id`'s command gives. The directory is named, because a pane's
    shell cannot be asked to agree with the service about where the store is.
    """
    if not Path(sys.executable).is_absolute():
        raise ValueError("the running interpreter's path must be absolute")
    return "!" + shlex.join(
        [
            sys.executable,
            "-I",
            "-m",
            "remote_agents",
            "bind-thread",
            "--activity-dir",
            str(activity_directory),
            "--session",
            session_id,
            "--nonce",
            nonce,
        ]
    )


def build_resume_profile(
    definition: ProfileDefinition,
    executable: Path,
    session_id: SessionId,
    source_id: ProviderConversationId,
    environment: dict[str, str],
    *,
    version: str | None = None,
    server: AgentServerAddress | None = None,
) -> LaunchProfile:
    """Resolve only a curated provider resume argv into a managed launch profile."""
    if not executable.is_absolute():
        raise ValueError("profile executable must be absolute")
    arguments = _RESUME_ARGUMENTS.get(str(definition.profile_id))
    if arguments is None:
        raise ProfileError("profile has no qualified selected-resume command")
    argv = (str(executable), *definition.launch_argv[1:], *arguments, source_id.value)
    argv, environment = private_session_launch(
        definition.profile_id,
        version,
        argv,
        environment,
        session_id,
        source_id.value,
        server=server,
    )
    return LaunchProfile(
        str(executable),
        argv,
        _with_session_identity(
            environment | dict(declared_programs().launch_environment(definition.profile_id)),
            session_id,
            shared=_on_shared_server(definition.profile_id, version, server),
        ),
        # A resumed agent never reprints the banner in _READINESS_MARKERS, so requiring one
        # here marked every resumed session failed once its startup window elapsed, while
        # its pane carried on working. Blockers still apply: those are drawn on resume too.
        # The started mark (`SessionStart` also fires on resume) could tell a resume that hangs
        # from one that is live. The owner closed BL-142 on 2026-11-18: no hung resume has been
        # seen, and such a check must never fail a working resume on a host with old hooks.
        None,
        definition.graceful_keys,
        _PRE_TRUST_SCREENS.get(str(definition.profile_id), ()),
        # Read from the same table as the launch construction. A resumed profile carries no
        # marker at all, so any live pane counts as ready -- which makes the settle worth
        # strictly more here than at launch, and a second table is how the more exposed of
        # the two would keep the default forever.
        _TRUST_SETTLE_SECONDS.get(str(definition.profile_id), 0.0),
        # The handshake follows a resume as it follows a launch.
        _HANDSHAKE_MARKERS.get(str(definition.profile_id)),
    )
