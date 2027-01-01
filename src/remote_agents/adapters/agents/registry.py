"""The one table mapping each curated provider to its declared capabilities (ARCH-04).

`ProfileUsageReaders` proved the shape in miniature — a closed dispatch from provider
identity to the object that answers for it — and this module generalizes it: one
`ProviderDescriptor` per provider, every capability either the wired object or a declared
`None` (DEC-061). This is the only module that imports every provider's adapter code;
composition consumes the table and nothing below it (ARCH-02).

`sessions` is a factory taking the live project-path mapping, because a conversation
catalogue is scoped to the workspaces a host currently offers while the registry itself is
not. `hooks` carries the provider name this module's install surface accepts — the values
themselves live in each vertical's `hooks.py`. `activity` is the `HookLicence` the same
`hooks.py` declares (BL-050); the hook reaches it through `hook_licences` without building a
descriptor, and composition folds it here into what the title and limit-screen watches need.

Each vertical builds its own descriptor (`<provider>.descriptor()`); this module also
carries the two cross-provider surfaces the retired flat modules held: the usage dispatch
(`ProfileUsageReaders`) and the hook-install API (`install_agent_hooks` and friends, whose
refusal-ladder design record is kept verbatim below as `_HOOK_INSTALL_DESIGN_RECORD`).

The usage seam's design record, moved whole from the retired `usage.py`:

Read what each provider has spent, from the working files the provider itself maintains.

Every *session* number below is lifted out of a file the provider was going to write
regardless, which is what makes a usage read safe to do from inside a Telegram render: the
worst case is a few kilobytes of tail-reading and an answer of `None`. Two *account* reads
are the exceptions, each bounded and each stamped (DEC-087): Codex's windows are asked of a
`codex app-server` child this process owns and reclaims, one answer a minute and every wait
bounded, with the rollout file as the fallback; and, only when the owner has switched
`limits.claude_limits_source` to `usage-api`, Claude's are asked of the usage endpoint with
the owner's own token, five seconds bounded, with the status-line hop's recording as the
fallback. A third is opt-in the same way: when the owner has switched
`limits.cursor_limits_source` to `usage-api`, Cursor's month is asked of Cursor's server with
the Cursor CLI's own login (`cursor.usage_api`). OpenCode's and Antigravity's are opt-in too
(`limits.opencode_limits_source`, `limits.agy_limits_source`); Antigravity's own `agy usage` is
run, which asks Google. With the default switches nothing here but Codex's own server touches the
network.

**The providers publish very different amounts, and the asymmetry is the whole shape of this
module.** Measured on this host on 2026-08-27 rather than taken from documentation, because
none of these formats is documented and all of them are free to change:

| profile       | context window                      | rate-limit windows              |
| ------------- | ----------------------------------- | ------------------------------- |
| claude        | transcript `message.usage` per turn | the status-line hop's recording |
| codex         | rollout `token_count.info`          | app server; rollout as fallback |
| opencode      | `opencode.db` `message.data.tokens` | none written down               |
| cursor-agent  | the pane's header, `grok_context`    | nothing; opt-in, Cursor's API   |
| pi            | its extension, or else its footer   | none                            |
| agy           | the `ctx` mark under its input box  | nothing; opt-in, `agy usage`    |

**Claude's limits are the one number that is not the session's own.** Claude Code receives
`rate_limits` from the API and hands them to a *status line* command; it never persists them.
So this project's installer wraps the owner's status-line command in a hop of its own
(`remote_agents.statusline`, installed by `install-agent-hooks --provider claude`), which
records `rate_limits` as received to `ProductionPaths.claude_limits_path` and then runs the
previous command unchanged. `ClaudeUsageReader` reads that recording and nothing else. It is
fenced as the borrowed cache it replaces was (DEC-061, amended by sub-plan 01 of the
2026-09-13 plan): the figure is stamped `stale_source` so presentation always says where it
came from, an unreadable or absent recording is simply no answer, and one older than
`_STALE_LIMIT_AGE` is discarded rather than shown. The reader is handed the path by the
composition root and is otherwise ignorant of the host. The usage API is a second source,
opt-in behind `limits.claude_limits_source` (sub-plan 01, Stage 3), and defaults off.

**Matching a managed session to a provider conversation.** A resumed session already names its
conversation (`UsageQuery.resume_source_id`) and every reader short-circuits on it. A fresh
launch does not, so the conversation is found by the two facts the service does know: the
workspace the pane was opened in, and when. That is a heuristic, and it is bounded to the one
case it can get wrong — two sessions launched into the *same* directory with the *same* profile
inside the same window, which is the arrangement `Concurrent Agent Sessions Share One Checkout`
already advises against. It cannot silently attribute another *project's* usage to a session,
because the workspace is matched exactly.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from re import Pattern
from types import MappingProxyType

from remote_agents.adapters.agents import agy, claude, codex, cursor, opencode, pi
from remote_agents.adapters.agents.agy.hooks import PROVIDER as _AGY
from remote_agents.adapters.agents.agy.limits_source import AgyLimitsSource
from remote_agents.adapters.agents.agy.usage import AgyUsageReader
from remote_agents.adapters.agents.claude.hooks import PROVIDER as _CLAUDE
from remote_agents.adapters.agents.claude.usage import ClaudeUsageReader
from remote_agents.adapters.agents.codex.account_limits import CodexAccountLimitsReader
from remote_agents.adapters.agents.codex.hooks import PROVIDER as _CODEX
from remote_agents.adapters.agents.codex.launch_lock import CodexLaunchLock
from remote_agents.adapters.agents.cursor.generation import read_process_generation
from remote_agents.adapters.agents.cursor.hooks import GROK_PROVIDER
from remote_agents.adapters.agents.cursor.usage import CursorUsageReader
from remote_agents.adapters.agents.hook_settings import (
    ISOLATED,
    HookInstallError,
    _foreign_status_line_note,
    _foreign_variant_note,
    _holds_our_groups,
    _holds_our_status_line,
    _HookProvider,
    _is_our_group,
    _is_our_plugin_entry,
    _mentions_our_subcommand,
    _OwnedFile,
    _read_settings,
    _refuse_a_path_we_may_not_look_at,
    _refuse_a_planted_plugin_path,
    _refuse_a_spool_others_can_reach,
    _refuse_if_changed_since_it_was_read,
    _refuse_when_removal_would_not_restore,
    _remove_owned_file,
    _remove_plugin,
    _with_ours,
    _without_ours,
    _write_atomically,
    _write_owned_file,
    _write_plugin,
    embedded_command,
    hook_command_for,
    read_hook_document,
    read_settings_document,
)
from remote_agents.adapters.agents.named_hook_entry import (
    install_named_entry,
    named_entry_state,
    remove_named_entry,
    runs_nothing_of_ours,
)
from remote_agents.adapters.agents.opencode.containment import SharedServerContainment
from remote_agents.adapters.agents.opencode.downgrade import (
    prepare_opencode_downgrade,
)
from remote_agents.adapters.agents.opencode.hooks import PROVIDER as _OPENCODE
from remote_agents.adapters.agents.opencode.plugin import (
    LEGACY_PLUGIN_PATH,
    PLUGIN_MARKER,
    rendered_by_this_build,
)
from remote_agents.adapters.agents.opencode.usage import OpenCodeUsageReader
from remote_agents.adapters.agents.pi.hooks import PROVIDER as _PI
from remote_agents.adapters.agents.pi.usage import PiUsageReader
from remote_agents.adapters.agents.running_program import running_program
from remote_agents.adapters.agents.session_telemetry import FileTelemetryRecords
from remote_agents.domain.cli_generation import ProgramTable
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import LaunchPermissions, closed_profiles
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource
from remote_agents.ports.agent_control import AgentControl
from remote_agents.ports.agent_server import AgentServers
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    UsageQuery,
)
from remote_agents.ports.ask_answer import AskAnswerContext, AskAnswers
from remote_agents.ports.ask_notes import AskCard
from remote_agents.ports.hook_review import HookState
from remote_agents.ports.host_pairing import HostPairing
from remote_agents.ports.last_answer import LastAnswerReader
from remote_agents.ports.limit_screen import LimitScreen
from remote_agents.ports.message_inbox import MessageInboxes
from remote_agents.ports.message_route import MessageRoute, MessageRouteContext
from remote_agents.ports.provider_descriptor import (
    AgentDaemon,
    HookIdentity,
    HookLicence,
    LimitsSourceSpec,
    ProviderDescriptor,
    RuntimeContext,
    TrustDialog,
)
from remote_agents.ports.provider_errors import ProviderUnavailable
from remote_agents.ports.remote_control_default import RemoteControlDefaultPort
from remote_agents.ports.server_permissions import ServerPermissions
from remote_agents.ports.session_compact import SessionCompact
from remote_agents.ports.session_telemetry import (
    ReadTelemetryEvent,
    SessionTelemetryLaunch,
    TelemetryLaunch,
    TelemetryLaunchContext,
    TelemetryLaunchFactory,
    TelemetryPaths,
    port_held,
    read_key,
    session_token,
)
from remote_agents.ports.thread_watch import ThreadWatch, ThreadWatchContext
from remote_agents.ports.turn_interrupt import InterruptKey, PresentConversation, TurnInterrupt

ProjectPaths = Mapping[ProjectId, Path]

# What a file-backed reader can raise while lifting a figure out of a provider's working files:
# the file went away or is unreadable, a document whose shape changed under an upgrade, a number
# that does not survive arithmetic, a database another program has locked. Named once so the two
# limits dispatches below catch the same set, and nothing wider -- see `account_limits`.
_FILE_FAULTS: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    ArithmeticError,
    sqlite3.Error,
)
# What a reader reached over a connection can raise on top of those, and a file never can.
_CONNECTION_FAULTS: tuple[type[BaseException], ...] = (TimeoutError, ProviderUnavailable)


class ProfileUsageReaders:
    """Dispatch a usage query to the reader for its profile, and never raise at a caller.

    Total by construction: an unknown profile, an unreadable file, a database another program
    has locked, a JSON document whose shape changed under an upgrade — all of them are one
    session's usage line going missing, and none of them is worth failing the screen that line
    sits on. That is the same trade `ClaudeSessionCatalogue` makes for the resume catalogue and
    the same one `activity_spool` makes inside the hook, for the same reason: this is a
    decoration on a screen whose real content is the session's state and its actions.
    """

    def __init__(
        self,
        readers: Iterable[object] | None = None,
        *,
        context_window: int | None = None,
        context_window_stated: bool = False,
    ) -> None:
        resolved = tuple(
            readers
            if readers is not None
            else (
                ClaudeUsageReader(
                    context_window=context_window, context_window_stated=context_window_stated
                ),
                CodexAccountLimitsReader(),
                OpenCodeUsageReader(),
                CursorUsageReader(),
                PiUsageReader(),
                AgyLimitsSource(None, AgyUsageReader()),
            )
        )
        self._readers = resolved
        self._by_profile = {
            profile: reader
            for reader in resolved
            for profile in reader.profiles  # type: ignore[attr-defined]
        }

    @property
    def profiles(self) -> frozenset[ProfileId]:
        """Which profiles this set can answer for, so a gap is assertable rather than latent.

        A curated profile with no reader answers `None` forever, and `None` renders as "no
        conversation matched yet" — a sentence that invites the owner to wait for something that
        is never coming. That is the failure a coverage test needs to be able to see.
        """
        return frozenset(self._by_profile)

    def limits(self) -> tuple[AgentLimits, ...]:
        """One entry per reader, in composition order, and never an exception at a caller.

        Per *reader* rather than per profile: `ClaudeUsageReader` answers for two profiles that
        share one account, and an entry each would render one plan's windows twice under two
        names. `limits_profile` is what each reader files its answer under.

        A reader that fails still contributes its entry, carrying no windows. Dropping it
        instead would be indistinguishable, on the screen, from a provider that publishes
        nothing — and those two are exactly the cases DEC-061 requires stay apart.
        """
        answers = []
        for reader in self._readers:
            profile = self._limits_profile_of(reader)
            if profile is None:
                continue
            try:
                answer = reader.limits()  # type: ignore[attr-defined]
            except _FILE_FAULTS:
                # `UNREADABLE`, not a bare empty answer. This branch is the one absence that
                # names a *fault* -- the provider's files are there and this process could not
                # read them -- and rendering it the way a provider that publishes nothing
                # renders would hide a broken host behind a legitimate silence (DEC-061).
                answer = AgentLimits(profile, absence=LimitsAbsence.UNREADABLE)
            answers.append(_publish_inventory_capability(reader, answer))
        return tuple(answers)

    async def account_limits(self) -> tuple[AgentLimits, ...]:
        """`limits()`, for a caller that is already on an event loop and wants no thread of its own.

        The same answer, entry for entry, and the same promises: one per reader, composition
        order, never an exception at the caller. What differs is how each reader is asked. A
        reader that offers `limits_async` -- the shape a provider reached over RPC takes, where
        the read is a request on a connection rather than a sweep of a directory -- is awaited
        in place; every other reader is the file-backed kind and its `limits()` goes to a
        worker thread, because a filesystem sweep on the loop is what `_limits_reader` was
        written to keep off it. All are asked at once, since several ask a program or a server and
        the lift pass gives the whole read 8 s; the answers keep the order the readers were
        composed in.

        Dispatches to the readers it was given and composes none of its own (DEC-046): the set
        is built once by `compose_backend`, and this is only the second way of asking it.
        """

        async def ask(reader: object, profile: ProfileId) -> AgentLimits:
            try:
                limits_async = getattr(reader, "limits_async", None)
                if limits_async is not None:
                    answer = await limits_async()
                else:
                    answer = await asyncio.to_thread(reader.limits)  # type: ignore[attr-defined]
            except _FILE_FAULTS + _CONNECTION_FAULTS:
                # `limits()`'s clause, with the two faults a connection can suffer and a file
                # cannot added: a request that never came back, and a provider that would not
                # answer or answered nonsense (`ProviderUnavailable`, the port-level category
                # `ProtocolError` sits under). Each is this host failing to read a figure the
                # provider keeps, so each is filed under `UNREADABLE` for the same reason as the
                # file faults are: a broken host must not render as a quiet one (DEC-061). Still
                # not `Exception` -- an `AttributeError` raised inside a reader is a bug, and it
                # is meant to surface exactly as it does on the sync path.
                answer = AgentLimits(profile, absence=LimitsAbsence.UNREADABLE)
            return _publish_inventory_capability(reader, answer)

        labelled = [(reader, self._limits_profile_of(reader)) for reader in self._readers]
        return tuple(
            await asyncio.gather(*(ask(reader, label) for reader, label in labelled if label))
        )

    @staticmethod
    def _limits_profile_of(reader: object) -> ProfileId | None:
        """The label a reader files its account entry under, or `None` for a reader without one.

        Read inside the guard, not before it. `__init__` takes `Iterable[object]` with no
        protocol, so a reader without a label is reachable -- and reading it outside the try
        raised `AttributeError` straight through the boundary `limits()` promises never raises.
        An unlabelled reader is skipped rather than given a fallback name, because there is no
        honest name to give it.

        Narrowed to the attribute access alone. Wrapping the `limits()` call in the same guard
        swallowed an `AttributeError` raised *inside* a reader -- a real bug -- and dropped its
        entry, which is the opposite of what the `UNREADABLE` clause promises. Shared by both
        dispatches so the two cannot disagree about which readers are asked.
        """
        try:
            return reader.limits_profile  # type: ignore[attr-defined]
        except AttributeError:
            return None

    def forget_except(self, kept: frozenset[str]) -> None:
        """Ask each reader that keeps a record per managed session to drop all but `kept`'s.

        Found the way `aclose` is: a reader without `forget_except` keeps nothing to drop.
        Today that is Claude's alone, for the context figure its status-line hop records
        (DEC-146). A reader's failure is its own; the others are still asked.
        """
        for reader in self._readers:
            forget = getattr(reader, "forget_except", None)
            if forget is None:
                continue
            try:
                forget(kept)
            except OSError:
                continue

    async def aclose(self) -> None:
        """Reclaim whatever a reader holds open -- today, Codex's app-server child.

        Total over readers that own nothing: the file readers have no `aclose`, and asking is
        the same `getattr` `account_limits` uses to find `limits_async`. Errors propagate to
        the caller, which is a shutdown path that bounds and swallows them once for every
        provider helper it reclaims (`composition.service`).
        """
        for reader in self._readers:
            close = getattr(reader, "aclose", None)
            if close is not None:
                await close()

    def read(self, query: UsageQuery) -> AgentUsage | None:
        reader = self._by_profile.get(query.profile_id)
        if reader is None:
            return None
        try:
            return reader.read(query)  # type: ignore[attr-defined]
        except (OSError, ValueError, ArithmeticError, sqlite3.Error):
            return None


def provider_descriptors(
    *,
    claude_context_window: int | None = None,
    claude_context_window_stated: bool = False,
    claude_limits_path: Path | None = None,
    claude_context_directory: Path | None = None,
    limits_switch_for: Callable[[LimitsSourceSpec], Callable[[], str]] | None = None,
    claude_home: Path | None = None,
    cursor_home: Path | None = None,
    opencode_home: Path | None = None,
    pi_home: Path | None = None,
    activity_directory: Path | None = None,
    agy_home: Path | None = None,
    agy_remote_control_lock: Path | None = None,
) -> tuple[ProviderDescriptor, ...]:
    """One descriptor per provider, in stable UI order, each built by its own vertical.

    The keyword arguments thread the host's facts through to each builder: the one
    owner-configurable capability (DEC-061 — the ceiling reaches the reader only when the
    owner stated it), where the status-line hop records the plan's windows and each managed
    session's own context figure, where Pi's extension leaves its sessions' figures, and the
    home each provider's credential file lives under -- all of which only the composition root
    knows (DEC-046).

    `limits_switch_for` builds each limits switch from the spec its vertical declares
    (ARCH-10, BL-164): composition hands one factory over its config file, and the registry
    asks it for every declared spec. Another provider's switch costs its spec and its
    `config.py` key, and no argument here.
    """

    def switch(spec: LimitsSourceSpec) -> Callable[[], str] | None:
        return None if limits_switch_for is None else limits_switch_for(spec)

    return (
        claude.descriptor(
            context_window=claude_context_window,
            context_window_stated=claude_context_window_stated,
            limits_path=claude_limits_path,
            context_directory=claude_context_directory,
            limits_switch=switch(claude.LIMITS_SOURCE),
            home=claude_home,
            telemetry_records=(
                None if activity_directory is None else FileTelemetryRecords(activity_directory)
            ),
        ),
        codex.descriptor(),
        opencode.descriptor(
            limits_switch=switch(opencode.LIMITS_SOURCE),
            home=opencode_home,
        ),
        cursor.descriptor(limits_switch=switch(cursor.LIMITS_SOURCE), home=cursor_home),
        pi.descriptor(home=pi_home, activity_directory=activity_directory),
        agy.descriptor(
            limits_switch=switch(agy.LIMITS_SOURCE),
            home=agy_home,
            remote_control_lock=agy_remote_control_lock,
        ),
    )


def glyph_of(profile_id: ProfileId) -> str:
    """The mark a surface draws for one *profile*, or nothing at all.

    Profiles and providers need not be the same set — four curated spellings and four
    verticals today, and the resolution below does not assume they match. `claude-remote` was
    the fifth: `claude --remote-control` under a second curated id, which had to draw claude's
    mark. Retired in 0.41.0, it is an id no vertical declares, so it draws nothing — which is
    what `test_glyph_of_draws_nothing_for_the_retired_second_spelling_of_claude` pins. The
    resolution stays as it was, because it is what a *future* second spelling would travel
    through, and because a table of aliases kept here is the thing it exists to avoid.

    **Resolved through the executable the domain already curates, not through an alias table
    kept here.** A table would work today and would be a registry edit every time a vertical
    gained a second spelling, which is precisely the edit DEC-070 says a new provider must
    not cost: a fifth provider declares its mark in its own package, and any `-remote`-style
    spelling of it curated in `domain/profiles.py` resolves here for free. The registry adds
    no mark of its own; it only answers with one a vertical declared.

    Total, and empty for anything unrecognised — the trade `ProfileUsageReaders.read` makes,
    for the same reason: the caller is a render, and a render that raises over one unknown
    profile takes the whole keyboard with it. Empty is also what both surfaces collapse to
    the label they drew before this field existed.
    """
    by_provider = {
        str(descriptor.profile_id): descriptor.glyph for descriptor in provider_descriptors()
    }
    name = str(profile_id)
    if name in by_provider:
        return by_provider[name]
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    return by_provider.get(executables.get(name, ""), "")


def trust_dialog_of(profile_id: ProfileId) -> TrustDialog | None:
    """How this *profile*'s agent asks about folder trust, or None when it never asks.

    `glyph_of`'s resolution, for the other provider-discriminating value, and resolved the same
    way for the same reason: it goes through the executable the domain curates rather than
    through an alias table kept here. `claude-remote` was the case that demanded it — the same
    binary drawing the same dialog under a second curated id — and it is retired in 0.41.0, so
    this now answers `None` for it like any id no vertical declares. A fifth provider that
    declares a dialog, and any `-remote`-style spelling of it someone curates later, becomes
    answerable without an edit anywhere but its own package (DEC-070).

    `None` is an answer, not a gap (DEC-009): `opencode` raises no folder-trust dialog on any
    host measured, and this is the value that keeps a Trust button off its sessions. Total, and
    `None` for anything unrecognised, for the reason `glyph_of` is total: the callers are a
    render and a launch, and neither should take an unknown profile as an exception.
    """
    by_provider = {
        str(descriptor.profile_id): descriptor.trust_dialog for descriptor in provider_descriptors()
    }
    name = str(profile_id)
    if name in by_provider:
        return by_provider[name]
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    return by_provider.get(executables.get(name, ""))


def _runtime_context(
    descriptor: ProviderDescriptor,
    executables: Mapping[ProfileId, Path],
    versions: Mapping[ProfileId, str | None],
    state_directory: Path,
    environment: Mapping[str, str],
    home: Path,
) -> RuntimeContext | None:
    """What this descriptor's factory is told, or None when it has nothing to build with."""
    executable = executables.get(descriptor.profile_id)
    if executable is None:
        return None
    return RuntimeContext(
        executable=executable,
        state_directory=state_directory,
        home=home,
        environment=environment,
        version=versions.get(descriptor.profile_id),
    )


def profile_servers(
    executables: Mapping[ProfileId, Path],
    versions: Mapping[ProfileId, str | None],
    state_directory: Path,
    environment: Mapping[str, str],
    home: Path,
    activity_directory: Path | None = None,
    *,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, AgentServers]:
    """Every provider that declares a server outside its pane, keyed by profile.

    Folded from the declarations rather than named: a provider is present exactly when its
    vertical says it has one *and* its factory answers for the generation installed. A
    generation that cannot serve returns None, which is how v1 and an unprobed version stay
    absent instead of gaining a capability they never had.
    """
    servers: dict[str, AgentServers] = {}
    built_descriptors = provider_descriptors() if descriptors is None else descriptors
    for descriptor in built_descriptors:
        runtime = descriptor.runtime
        if runtime is None or runtime.servers is None:
            continue
        context = _runtime_context(
            descriptor, executables, versions, state_directory, environment, home
        )
        if context is None:
            continue
        context = replace(context, activity_directory=activity_directory)
        built = runtime.servers(context)
        if built is not None:
            servers[str(descriptor.profile_id)] = built
    return servers


def profile_controls(
    servers: Mapping[str, AgentServers],
    executables: Mapping[ProfileId, Path],
    versions: Mapping[ProfileId, str | None],
    state_directory: Path,
    environment: Mapping[str, str],
    home: Path,
    activity_directory: Path | None = None,
    *,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, AgentControl]:
    """Every profile whose asks can be read and answered over a server it owns."""
    controls: dict[ProfileId, AgentControl] = {}
    built_descriptors = provider_descriptors() if descriptors is None else descriptors
    for descriptor in built_descriptors:
        runtime = descriptor.runtime
        if runtime is None or runtime.control is None:
            continue
        owner = servers.get(str(descriptor.profile_id))
        if owner is None:
            continue
        context = _runtime_context(
            descriptor, executables, versions, state_directory, environment, home
        )
        if context is None:
            continue
        controls[descriptor.profile_id] = runtime.control(
            owner, replace(context, activity_directory=activity_directory)
        )
    return controls


def profile_pairing(
    executables: Mapping[ProfileId, Path],
    versions: Mapping[ProfileId, str | None],
    home: Path,
    state_directory: Path | None = None,
    environment: Mapping[str, str] | None = None,
    *,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> HostPairing | None:
    """The host pairing a provider declares, when its generation has one.

    At most one provider may declare it -- the subject is the machine -- and a second is a
    wiring bug rather than something to merge.
    """
    state = state_directory or home / ".local" / "state" / "remote-agents"
    built_descriptors = provider_descriptors() if descriptors is None else descriptors
    found: HostPairing | None = None
    for descriptor in built_descriptors:
        runtime = descriptor.runtime
        if runtime is None or runtime.host_pairing is None:
            continue
        context = _runtime_context(
            descriptor, executables, versions, state, environment or {}, home
        )
        if context is None:
            continue
        built = runtime.host_pairing(context)
        if built is None:
            continue
        if found is not None:
            owners = sorted(
                str(other.profile_id)
                for other in built_descriptors
                if other.runtime is not None and other.runtime.host_pairing is not None
            )
            raise ValueError(
                f"more than one provider declares host pairing ({owners}); the subject is the "
                "machine, so exactly one may own it"
            )
        found = built
    return found


def launch_permissions(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, LaunchPermissions]:
    """How each agent that takes a permission preset at launch is told it."""
    built = provider_descriptors() if descriptors is None else descriptors
    for descriptor in built:
        declared = descriptor.launch_permissions
        if declared is not None and declared.profile_id != descriptor.profile_id:
            raise ValueError(f"{descriptor.profile_id} declares another agent's launch permissions")
    return {
        descriptor.profile_id: descriptor.launch_permissions
        for descriptor in built
        if descriptor.launch_permissions is not None
    }


def connected_resumes(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, tuple[str, ...]]:
    """What a resume adds after its conversation to start connected, for the agents it is said to.

    They are the ones whose default is kept in `config.toml`: an agent with a setting of its own
    reads that at every start, a resumed one too, and an argument would override it. The words are
    what the curated connected launch adds to the ordinary one.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    curated = {definition.profile_id: definition for definition in closed_profiles()}
    said = {}
    for descriptor in built:
        default = descriptor.remote_control_default
        if default is None or default.config_key is None:
            continue
        definition = curated[descriptor.profile_id]
        ordinary, connected = definition.launch_argv, definition.remote_control_argv
        if connected is None or connected[: len(ordinary)] != ordinary:
            raise ValueError(f"{descriptor.profile_id}'s connected launch is not its own and more")
        said[descriptor.profile_id] = connected[len(ordinary) :]
    return said


def turn_interrupts(
    keyed: TurnInterrupt,
    activity_directory: Path,
    present_conversation: PresentConversation,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, TurnInterrupt]:
    """How each declaring profile's running turn is ended. `keyed` is the terminal, which sends an
    `InterruptKey`; a profile with a server control is not here."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: keyed
        if isinstance(descriptor.turn_interrupt, InterruptKey)
        else descriptor.turn_interrupt(activity_directory, present_conversation)
        for descriptor in built
        if descriptor.turn_interrupt is not None
    }


def ask_answers(
    context: AskAnswerContext,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, AskAnswers]:
    """How each declaring profile's permission asks are answered. A profile with a server control
    is not here."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.ask_answers(context)
        for descriptor in built
        if descriptor.ask_answers is not None
    }


def message_routes(
    context: MessageRouteContext,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, MessageRoute]:
    """Each declaring profile's own way in for a message. A profile whose messages are typed into
    its pane is not here."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.message_route(context)
        for descriptor in built
        if descriptor.message_route is not None
    }


def last_answer_readers(
    context: MessageRouteContext,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, LastAnswerReader]:
    """What reads a session's last answer, for each declaring profile."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.last_answer(context)
        for descriptor in built
        if descriptor.last_answer is not None
    }


def session_compacts(
    context: MessageRouteContext,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, SessionCompact]:
    """What asks each declaring profile's agent to compact a session. A profile that is compacted
    only by its own `/compact` is not here."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.compact(context)
        for descriptor in built
        if descriptor.compact is not None
    }


def thread_watches(
    context: ThreadWatchContext,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, ThreadWatch]:
    """What hears each declaring profile's turns and waits from its agent's shared server."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.thread_watch(context)
        for descriptor in built
        if descriptor.thread_watch is not None
    }


def message_inboxes(
    activity_directory: Path,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, MessageInboxes]:
    """Where each agent that takes messages from files has its sessions' inboxes."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: MessageInboxes(activity_directory / descriptor.message_inbox)
        for descriptor in built
        if descriptor.message_inbox
    }


def telemetry_launches(
    paths: TelemetryPaths,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, SessionTelemetryLaunch]:
    """What each exporting agent's launch gains while the service listens, or None when it does
    not. Asked at each launch: the service may have started or stopped since."""

    def told(factory: TelemetryLaunchFactory) -> SessionTelemetryLaunch:
        def launch(session_id: SessionId, folder: Path) -> TelemetryLaunch | None:
            port = port_held(paths.telemetry_port_path)
            key = None if port is None else read_key(paths.telemetry_key_path)
            if port is None or key is None:
                return None
            made = session_token(key, str(session_id))
            return factory(TelemetryLaunchContext(port, made, paths.home, folder))

        return launch

    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: told(descriptor.telemetry.launch)
        for descriptor in built
        if descriptor.telemetry is not None
    }


def telemetry_readers(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, ReadTelemetryEvent]:
    """How the events of each agent that exports them are read."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.telemetry.event
        for descriptor in built
        if descriptor.telemetry is not None
    }


def server_permissions(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, ServerPermissions]:
    """How each agent that takes a permission preset on its server is told it."""
    built = provider_descriptors() if descriptors is None else descriptors
    return {
        descriptor.profile_id: descriptor.server_permissions
        for descriptor in built
        if descriptor.server_permissions is not None
    }


def profile_trust_dialogs(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, TrustDialog]:
    """Every curated profile that *can* be asked, and the dialog to read it with.

    `profile_glyphs`' fold, and the answer to "which profiles are answerable" — which used to
    be a hand-written frozenset in the domain naming claude and claude-remote, and was
    therefore a second place to remember when a provider learned to declare its dialog. It is
    now derived: a profile is answerable exactly when its vertical declares a dialog.

    Profiles that declare none are **absent** rather than present-with-None, so a caller's
    `in` is the whole question and there is no third state to mishandle.

    **Takes the descriptors, like `usage_readers` does, and the reason is that building one is
    not free.** A descriptor constructs its vertical's collaborators eagerly — Claude's usage
    reader among them — so a fold that called `trust_dialog_of` per profile rebuilt all four
    descriptors five times over, and a composition that folded here *and* built its own
    descriptors afterwards constructed Claude's reader twice with different arguments. The
    first version of this did both. Callers that have descriptors pass them; the rest get a
    single build.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor.trust_dialog for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        dialog = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if dialog is not None:
            resolved[name] = dialog
    return resolved


def profile_composers(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, ProviderDescriptor]:
    """Every curated profile that may be typed into, and the descriptor to read its pane with.

    `profile_trust_dialogs`' fold, for the prompt relay (DEC-099): a profile is present exactly
    when its vertical declares a `composer`, and absent otherwise, so a caller's `in` is the
    whole question. Keyed like the trust mapping, through each profile's executable, so a
    profile named for an alias reads its agent's declaration.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if descriptor is not None and descriptor.composer is not None:
            resolved[name] = descriptor
    return resolved


def program_table(descriptors: tuple[ProviderDescriptor, ...] | None = None) -> ProgramTable:
    """Which program each profile's panes must be verified to run, folded from the verticals'
    `program` declarations, for the binder, the terminal and the views. A profile that declares
    none is absent."""
    built = provider_descriptors() if descriptors is None else descriptors
    declared = [(str(d.profile_id), d.program) for d in built if d.program is not None]
    return ProgramTable(
        programs={profile: program.name for profile, program in declared},
        environments={
            profile: program.environment for profile, program in declared if program.environment
        },
    )


def agent_daemons(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> tuple[AgentDaemon, ...]:
    """Every provider's turn-running process outside the pane, for `doctor` (BL-147)."""
    built = provider_descriptors() if descriptors is None else descriptors
    return tuple(descriptor.daemon for descriptor in built if descriptor.daemon is not None)


def profile_limit_screens(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, LimitScreen]:
    """Every curated profile whose vertical declares how its agent words a limit stop.

    `profile_composers`' fold, for the limit-stop classifier and the limit-screen watch: a
    profile is present exactly when its vertical declares a `limit_screen`, keyed through each
    profile's executable like the other folds.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if descriptor is not None and descriptor.limit_screen is not None:
            resolved[name] = descriptor.limit_screen
    return resolved


def profiles_read_off_the_screen(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose context is read off their pane (`context_screen`), those whose
    `usage` reader is asked first among them."""
    composers = profile_composers(descriptors)
    return frozenset(name for name, d in composers.items() if d.context_screen is not None)


def profile_resume_checks(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, Callable[[str, Path], bool]]:
    """Every curated profile whose vertical confirms a conversation before a restart resume.

    `profile_limit_screens`' fold over `ProviderDescriptor.confirm_resume` (Task 4.2).
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if descriptor is not None and descriptor.confirm_resume is not None:
            resolved[name] = descriptor.confirm_resume
    return resolved


def profiles_keeping_a_draft(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose limit screen keeps the owner's draft (`LimitScreen.keeps_draft`).

    The lift pass retires such a profile's lifted stop and never nudges it (DEC-110).
    """
    screens = profile_limit_screens(descriptors)
    return frozenset(name for name, screen in screens.items() if screen.keeps_draft)


def profiles_with_finished_events(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose agent reports a "finished" event this project drains.

    Exactly those whose vertical declares `hooks`: the hook (or OpenCode's plugin) is what
    spools `COMPLETED`. The prompt relay queues a message only for these (DEC-099) -- for any
    other agent nothing would ever deliver it, so it refuses instead.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    finishing = set()
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if descriptor is not None and descriptor.hooks is not None:
            finishing.add(name)
    return frozenset(finishing)


def profiles_busy_outside_a_turn(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose screen also reads busy over work that is no turn."""
    return frozenset(
        name
        for name, descriptor in _profile_descriptors(descriptors).items()
        if descriptor.composer is not None and descriptor.composer.busy_outside_a_turn
    )


def profiles_marked_unreported(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose rows say when nothing reports their activity."""
    found = _profile_descriptors(descriptors)
    return frozenset(name for name, descriptor in found.items() if descriptor.marks_unreported)


def hooks_missing(
    profile_id: str,
    home: Path,
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> bool:
    """Whether this agent's settings hold none of our hooks, so nothing reports its activity.

    Read each time it is asked: an install while the service runs counts at once. Only a plain
    absence answers True. Hooks of another build still report, and settings that cannot be read
    say nothing either way. A named entry that was emptied by hand is an absence too.
    """
    descriptor = _profile_descriptors(descriptors).get(profile_id)
    if descriptor is None or descriptor.hooks is None:
        return False
    name = str(descriptor.hooks)
    try:
        if _provider(name).named_entry is not None:
            return runs_nothing_of_ours(default_settings_path(home, provider=name), _provider(name))
        return hook_state(name, default_settings_path(home, provider=name)) is HookState.MISSING
    except (HookInstallError, OSError):
        return False


def _profile_descriptors(
    descriptors: tuple[ProviderDescriptor, ...] | None,
) -> dict[str, ProviderDescriptor]:
    """Every curated profile's descriptor, found by its id or else by its executable's."""
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    found = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(profile.executable or "")
        if descriptor is not None:
            found[name] = descriptor
    return found


def _profile_licences(
    descriptors: tuple[ProviderDescriptor, ...] | None,
) -> dict[str, HookLicence]:
    """Every curated profile whose vertical declares a hook licence, folded like the others."""
    return {
        name: descriptor.activity
        for name, descriptor in _profile_descriptors(descriptors).items()
        if descriptor.activity is not None
    }


def activity_source_of(
    profile_id: str, descriptors: tuple[ProviderDescriptor, ...] | None = None
) -> ActivitySource:
    """How this profile's activity is observed, as its vertical's licence declares it.

    `UNOBSERVED` for a profile with no licence -- a retired id a stored session can still name,
    or anything uncurated -- which is the safe direction to fall: nothing waits on hook reports
    no launch can produce.

    Today only tests call it, to pin each profile's answer; composition hands the watchers the
    folds below instead, built once over the descriptors it already has.
    """
    licence = _profile_licences(descriptors).get(profile_id)
    return ActivitySource.UNOBSERVED if licence is None else licence.source


def reported_kinds_of(
    profile_id: str, descriptors: tuple[ProviderDescriptor, ...] | None = None
) -> frozenset[ActivityKind]:
    """The kinds this profile's hook reports without inference; empty for one with no licence."""
    licence = _profile_licences(descriptors).get(profile_id)
    return frozenset() if licence is None else licence.reports


def profiles_named_by_payload(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, str]:
    """Each curated profile whose hook names its session from its payload, with its hook name.

    What `HookRosterPublisher` writes rosters for (DEC-126): a profile outside this mapping keeps
    its pane's environment, and no roster is written for its hook.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    named = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        descriptor = by_provider.get(name) or by_provider.get(profile.executable)
        if (
            descriptor is not None
            and descriptor.hooks is not None
            and descriptor.activity is not None
            and descriptor.activity.identity
            in {HookIdentity.PAYLOAD_THREAD, HookIdentity.PAYLOAD_CONVERSATION}
        ):
            named[name] = descriptor.hooks
    return named


def profiles_conversation_roots(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, Callable[[str], str]]:
    """Each payload-named profile whose fresh conversation root is derived from its managed id."""
    built = provider_descriptors() if descriptors is None else descriptors
    roots: dict[str, Callable[[str], str]] = {}
    for descriptor in built:
        if (
            descriptor.activity is not None
            and descriptor.activity.identity
            in {HookIdentity.PAYLOAD_THREAD, HookIdentity.PAYLOAD_CONVERSATION}
            and descriptor.activity.conversation_root is not None
        ):
            roots[str(descriptor.profile_id)] = descriptor.activity.conversation_root
    return roots


def profiles_bound_by_thread(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, str]:
    """Each payload-named profile whose tool shells carry a thread variable, with its hook name.

    What a launch asks a binding for: the shell has to be able to say its thread.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor for descriptor in built}
    named = {}
    for name, hook in profiles_named_by_payload(built).items():
        activity = by_provider[name].activity if name in by_provider else None
        if activity is not None and activity.thread_variable is not None:
            named[name] = hook
    return named


def profiles_watched_by_title(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> Mapping[str, Pattern[str]]:
    """The curated profiles whose hook needs a pane-title watch beside it (`HYBRID`, DEC-063),
    each with the approval title its vertical declares (`action_required_title`, BL-131).

    What `CodexApprovalWatcher` reads titles for and nothing else: a profile outside this set
    costs no tmux round trip, because its title can never carry the marker. A `HYBRID` profile
    that declares no title is left out, since there would be nothing to match.
    """
    return MappingProxyType(
        {
            name: descriptor.action_required_title
            for name, descriptor in _profile_descriptors(descriptors).items()
            if descriptor.activity is not None
            and descriptor.activity.source is ActivitySource.HYBRID
            and descriptor.action_required_title is not None
        }
    )


def profiles_answering_their_own_asks(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose hook also reports asks the agent answered itself (DEC-213)."""
    return frozenset(
        name
        for name, descriptor in _profile_descriptors(descriptors).items()
        if descriptor.activity is not None and descriptor.activity.tells_answered_asks
    )


def profiles_waking_unseen(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose own work wakes them without a hook (`wakes_unseen`)."""
    return frozenset(
        name
        for name, descriptor in _profile_descriptors(descriptors).items()
        if descriptor.activity is not None and descriptor.activity.wakes_unseen
    )


def profiles_telling_steps(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[str]:
    """The curated profiles whose sessions can say what they are doing now (`step_source`)."""
    return frozenset(
        name
        for name, descriptor in _profile_descriptors(descriptors).items()
        if descriptor.step_source
    )


def standing_cards(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> Mapping[str, Callable[[str], str | None]]:
    """The curated profiles that can tell a standing question from a new one on their screen."""
    return MappingProxyType(
        {
            name: descriptor.standing_card
            for name, descriptor in _profile_descriptors(descriptors).items()
            if descriptor.standing_card is not None
        }
    )


def ask_cards(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> Mapping[str, Callable[[str], AskCard | None]]:
    """The curated profiles whose hook notes the calls it may ask about, each with its vertical's
    own reading of the question on its screen (`HookLicence.ask_card`)."""
    return MappingProxyType(
        {
            name: licence.ask_card
            for name, licence in _profile_licences(descriptors).items()
            if licence.ask_card is not None
        }
    )


def profile_reported_kinds(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, frozenset[ActivityKind]]:
    """The activity kinds each curated profile's hook reports without inference.

    A profile absent here reports nothing: the limit-screen watch reads its pane for any stop
    its hook does not report.
    """
    return {name: licence.reports for name, licence in _profile_licences(descriptors).items()}


def adopt_templates(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[ProfileId, str]:
    """Each rollable profile's adopt template (DEC-115, DEC-122): what the rollover pass types
    into a successor running it. A reader looks one up by a pane's controls key
    (`ProgramTable.controls_key`), so an unverified pane finds none. A profile whose vertical
    declares none is absent."""
    return {
        descriptor.profile_id: descriptor.adopt_template
        for descriptor in (provider_descriptors() if descriptors is None else descriptors)
        if descriptor.adopt_template is not None
    }


def profiles_that_roll_over(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[ProfileId]:
    """The profiles whose sessions may be rolled over (DEC-115): those whose vertical declares an
    adopt template, because its program runs a ported plan executor that writes handoff
    envelopes. Derived from the templates, so the two can never disagree. An unverified pane has
    no controls key, so its session is never in it.
    """
    return frozenset(adopt_templates(descriptors))


def profiles_that_roll_over_with_a_note(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> frozenset[ProfileId]:
    """The profiles whose sessions may roll over with a note (BL-119): those whose vertical
    declares `note_rollover`. A profile declaring `False` is absent, and neither surface offers
    the action on its sessions."""
    return frozenset(
        descriptor.profile_id
        for descriptor in (provider_descriptors() if descriptors is None else descriptors)
        if descriptor.note_rollover
    )


def profile_glyphs(descriptors: tuple[ProviderDescriptor, ...] | None = None) -> dict[str, str]:
    """Every curated profile's mark, as one mapping a composition can hand to a surface.

    The fold `usage_readers` is for usage, done for identity: a frontend gets the whole
    answer once, at composition time, rather than reaching into the registry from a render.
    Keyed by the profile's string spelling because that is what a session record carries.

    It exists as a named function rather than a comprehension at the composition site so
    that what a surface is handed and what a test asserts about are the same expression —
    a second copy of the fold would agree with this one on the day it was written and
    answer to nothing afterwards. It folds over the *profiles*, not the descriptors, and the
    two counts are free to differ — they were five and four until `claude-remote` was retired
    in 0.41.0, and a fold that assumes they match is one where the next second spelling
    silently loses its mark.
    """
    # Folded from one build of the descriptors rather than one per profile: a descriptor
    # constructs its vertical's collaborators, so `glyph_of` per profile built all four of them
    # five times over. Same shape, same fix, as `profile_trust_dialogs` below — including
    # taking the set from a caller that already has one.
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor.glyph for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        resolved[name] = by_provider.get(name) or by_provider.get(executables.get(name, ""), "")
    return resolved


def profile_names(descriptors: tuple[ProviderDescriptor, ...] | None = None) -> dict[str, str]:
    """Every curated profile's display name, folded once for a composition to hand over.

    `profile_glyphs`' fold for the descriptor's other surface-facing identity field, resolved
    the same way: over the profiles, through the executable for a second spelling, and from
    one build of the descriptors. A profile no descriptor names is left out, so the surface
    that renders it says it has no name rather than inventing one (BL-101).
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor.name for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        found = by_provider.get(name) or by_provider.get(executables.get(name, ""))
        if found:
            resolved[name] = found
    return resolved


def reserved_keys_by_profile(
    descriptors: tuple[ProviderDescriptor, ...] | None = None,
) -> dict[str, frozenset[str]]:
    """Every curated profile, and the keys its agent already binds that a console must not take.

    `profile_glyphs`' fold for the other declared-per-provider value, resolved the same way and
    taking the descriptors for the same reason: a descriptor constructs its vertical's
    collaborators, so a fold that rebuilt them per profile would build all four of them four
    times over. Callers that already hold descriptors pass them.

    **Total, and empty rather than missing.** A profile no vertical declares reserves nothing,
    which is the same shape of answer as a provider that binds no function key — so the caller
    composing a forwarding script asks one question and gets one kind of answer, instead of
    telling an unknown profile apart from a provider with nothing to reserve and having to
    decide what the difference means. `profile_trust_dialogs` omits its absences for the
    opposite reason: there, `in` *is* the question the caller is asking.

    The keys are tmux's spelling (`F1`…`F12`), because the caller binds and forwards them with
    tmux. The declaration itself lives in the provider's own package (DEC-070); this only folds.
    """
    built = provider_descriptors() if descriptors is None else descriptors
    by_provider = {str(descriptor.profile_id): descriptor.reserved_keys for descriptor in built}
    executables = {str(profile.profile_id): profile.executable for profile in closed_profiles()}
    resolved = {}
    for profile in closed_profiles():
        name = str(profile.profile_id)
        declared = by_provider.get(name)
        if declared is None:
            declared = by_provider.get(executables.get(name, ""), frozenset())
        resolved[name] = declared
    return resolved


def usage_readers(descriptors: tuple[ProviderDescriptor, ...]) -> ProfileUsageReaders:
    """Fold the registry's usage capabilities into the one dispatch both surfaces share.

    Built from the descriptors rather than from this module's own list, so the registry —
    not a second table — decides which providers answer usage queries (DEC-046: one set of
    readers per host).
    """
    return ProfileUsageReaders(
        readers=tuple(
            descriptor.usage for descriptor in descriptors if descriptor.usage is not None
        )
    )


# --- The hook-install surface -----------------------------------------------------------
#
# Moved whole from the retired `hook_install.py`; its module docstring below is the design
# record for why every refusal exists, kept verbatim. The constant is deliberately inert
# prose — source-readable documentation, not dead code; do not "clean it up".

_HOOK_INSTALL_DESIGN_RECORD = """\
Merge this project's agent-event hooks into a Claude Code settings file, reversibly.

The file this writes is not ours. It is the operator's live agent configuration, it holds
their own hooks — including, on the machine this was written for, a ``SessionEnd`` hook of
their own, under an event this installer used to write to and no longer does (DEC-051) — and a
bad write to it breaks every agent session on the machine at once. So the whole module is
arranged around leaving that file exactly as it was found apart from the groups it adds, and
around refusing outright when it cannot promise that.

Three decisions carry most of that weight.

*Byte-for-byte removal is proved, not hoped for.* Rewriting a parsed document with
``json.dumps`` picks an indentation, a separator style and a trailing newline of its own, and
whichever it picks is probably not the file's, so removal would hand back a reformatted file
rather than the original. Instead the file's own formatting is *recovered*: candidate styles
are rendered against the untouched parsed document until one reproduces the original bytes
exactly, and that style is what both install and removal serialize with. A file no candidate
reproduces — one holding a number whose text does not survive a float round trip, say — is
refused rather than silently reformatted. On top of that, install runs its own removal against
the document it is about to write and checks the result renders back to the bytes on disk. The
reversibility guarantee is therefore checked on the operator's real file at install time, not
argued for here.

*Our groups are found by what they run — not by what they say.* There is nowhere in the
documented hook schema to put a marker key, and inventing one risks tripping a validator
upstream, so a group is recognised as ours when every command in it, split into words, has
``-m remote_agents agent-event`` after the interpreter and its ``-I``, followed by nothing or by
the one option this installer knows how to add — and when the group carries no key but
``hooks``, since the groups written here are matcherless and carry nothing else. Ignoring the
interpreter in front is what makes reinstalling after the virtualenv moves replace the stale
entry instead of adding a second.

Comparing parsed words rather than searching the text is the part that matters. Substring
matching, which is what this did first, made an operator's own hook ours as soon as its
command happened to contain that phrase — a reminder echoed in a wrapper script, a grep in
an auditing one — and ``--remove`` then deleted it outright. Mentioning a command and
running it have to be different things here, because the cost of confusing them is somebody
else's hook, and this module has no way to give that back.

*The hooks are installed without matchers.* ``StopFailure`` and ``Notification`` each
discriminate on a field of their own — ``error`` and ``notification_type``, as the installed
bundle spells them — and a matcher here would have to enumerate the values each can take. The
spool on the other end reads that field and keeps only the reasons Claude's licence maps, so
filtering in the settings file would only add a second place to keep in step with upstream,
and a value added there would go silently unreported. Every instance is received and the
licence decides (BL-131). Two of those three names were wrong
here until the Stage 3 gate compared them with the agent rather than with our own fixtures;
see the comment on Claude's licence (``claude/hooks.py`` ``_RECORD``) for what that cost.
"""


_PROVIDERS = {
    provider.name: provider for provider in (_CLAUDE, _CODEX, _OPENCODE, GROK_PROVIDER, _PI, _AGY)
}


def _provider(name: str) -> _HookProvider:
    try:
        return _PROVIDERS[name]
    except KeyError:
        raise HookInstallError(f"unsupported hook provider: {name}") from None


@dataclass(frozen=True, slots=True)
class HookInstallOutcome:
    """What one install or removal actually did, for a caller that has to report it."""

    settings_path: Path
    changed: bool
    summary: str


def codex_daemon_guard(path: Path | None) -> CodexLaunchLock:
    """Build the lock Codex launches and Codex Remote Control changes share (BL-037).

    Here for `remote_control_defaults`'s reason: this module is the one importer of a
    provider package. Not a descriptor field: the lock's file is a path the composition owns,
    and the descriptor is built without one.
    """
    return CodexLaunchLock(path)


def remote_control_defaults(
    descriptors: Iterable[ProviderDescriptor], home: Path
) -> dict[ProfileId, RemoteControlDefaultPort]:
    """The port over each declaring provider's stored Remote Control default, by profile id,
    in registry order (ARCH-10).

    The vertical declares the setting (`ProviderDescriptor.remote_control_default`); this
    module resolves the file it lives in, because a vertical asking the registry for its own
    path is a cycle -- the registry is the only module allowed to import the vertical
    (`test_a_provider_lives_in_one_package`). The composition root asks for the capability and
    never learns which package implements it. A default kept in `config.toml` is not here: the
    root builds it, for an adapter may not import `remote_agents.config`.
    """
    return {
        descriptor.profile_id: descriptor.remote_control_default.port(
            default_settings_path(home, provider=str(descriptor.profile_id))
        )
        for descriptor in descriptors
        if descriptor.remote_control_default is not None
        and descriptor.remote_control_default.port is not None
    }


#: Whether a live `cursor-agent` pane runs Grok Build, read off its process. Re-exported for the
#: composition root for the same reason (ARCH-04).
read_cli_generation = read_process_generation

#: The file behind a process, on Linux and on macOS, for the temporary pane of a panel-driven host
#: switch. Re-exported for the composition root for the same reason (ARCH-04).
program_of_process = running_program


def claude_status_line_hop_installed(settings_path: Path) -> bool:
    """Whether the status-line hop is wrapped into this settings file, as the installer sees it.

    Asked through the installer's own recogniser and its total reader, so `doctor` and
    `--remove` cannot disagree about what "installed" means: a wrapper in a shape the
    installer would not unwrap is not installed here either. A file that is absent or cannot
    be read answers no, which is the honest reading for a report and never a refusal.
    """
    return _holds_our_status_line(read_settings_document(settings_path))


#: The generated plugin is a few KB; a file past this is not one this project rendered.
_PLUGIN_READ_LIMIT = 65_536


def prepare_hook_downgrade(provider: str, spool: Path) -> None:
    """Only the OpenCode adapter owns a pre-0.84 roster migration."""
    prepare = {_OPENCODE.name: prepare_opencode_downgrade}.get(provider)
    if prepare is None:
        raise HookInstallError("Only --provider opencode supports --prepare-downgrade.")
    prepare(spool)


def opencode_plugin_state(settings_path: Path) -> str | None:
    """Whether the OpenCode plugin beside this settings file is this build's, for `doctor`.

    `"current"`; `"out_of_date"` -- ours by the installer's own test (a regular file that begins
    with the generated-file marker) but another build's text, which `install-agent-hooks`
    replaces: v0.70's sends no session id, so its sessions never come back after a restart
    (BL-134); `"not_ours"` -- a link, a pipe, any non-regular file, an unreadable one, or one
    without the marker, which the installer refuses to overwrite; None when nothing is there.

    Read as the turn markers are: without following a link, without blocking on a pipe, a
    regular file only, and bounded, so no file at this path can hang or exhaust `doctor`. A
    folder this user may not search raises `HookInstallError`: what it holds is not known.
    """
    _refuse_closed_folders(settings_path, _OPENCODE)
    written = _agent_event_argv(Path(sys.executable), None, _OPENCODE)

    def current(text: str) -> bool:
        return rendered_by_this_build(text) and embedded_command(text) == written

    path = _plugin_path(settings_path, _OPENCODE)
    state = _plugin_file_state(path, PLUGIN_MARKER, current)
    if state is None:
        state = _plugin_file_state(
            settings_path.parent / LEGACY_PLUGIN_PATH, PLUGIN_MARKER, current
        )
        return "out_of_date" if state == "current" else state
    return state


def _plugin_file_state(
    path: Path, marker: str, rendered_by_this_build: Callable[[str], bool]
) -> str | None:
    if path.parent.is_symlink():
        return "not_ours"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return "not_ours"
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return "not_ours"
        data = b""
        while len(data) <= _PLUGIN_READ_LIMIT:
            chunk = os.read(descriptor, _PLUGIN_READ_LIMIT + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:
        return "not_ours"
    finally:
        os.close(descriptor)
    if not data.startswith(marker.encode("utf-8")):
        return "not_ours"
    if len(data) > _PLUGIN_READ_LIMIT:
        return "out_of_date"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "out_of_date"
    return "current" if rendered_by_this_build(text) else "out_of_date"


def default_settings_path(
    home: Path, *, provider: str = "claude", environment: Mapping[str, str] | None = None
) -> Path:
    """Locate the settings file the agent reads, given the home directory to look under.

    **`XDG_CONFIG_HOME` is honoured for a provider whose config lives under `.config`**, which
    today is opencode alone -- claude and codex keep their own dotdirectories and are untouched
    by this branch. A gate evaluator found the assumption undisclosed and pointed at this
    stage's own evidence for why it matters: `docs/acceptance-2026-09-06-opencode-activity.md`
    relocated OpenCode's configuration with exactly that variable to run the measurement. On a
    host that sets it, assuming `~/.config` would create a config file and a plugin that OpenCode
    never reads, and report `installed the opencode activity plugin in ...` over the top.

    A *relative* value is ignored rather than resolved, as the XDG specification requires: it
    would resolve against whichever directory this command happened to be run from, which is the
    same failure `_refuse_a_spool_others_can_reach` refuses a relative `--activity-dir` for.
    """
    selected = _provider(provider)
    relative = selected.configuration_relative_path
    resolved = os.environ if environment is None else environment
    if selected.root_variable and (root := resolved.get(selected.root_variable)):
        rooted = selected.read_root(root, home) if selected.read_root else Path(root).absolute()
        return rooted.joinpath(*relative.parts[selected.root_parts :])
    if relative.parts and relative.parts[0] == ".config":
        # Resolved here rather than bound as a default at import: `os.environ` as a default
        # argument is a live mapping and so reads correctly for `monkeypatch.setenv`, but it
        # freezes the *object*, which a test replacing `os.environ` wholesale would not see.
        # Passing `{}` is also how a caller says "answer about this home, not this shell" --
        # which two tests needed and did not have.
        configured = resolved.get("XDG_CONFIG_HOME")
        if configured and Path(configured).is_absolute():
            return Path(configured).joinpath(*relative.parts[1:])
    return home / relative


def _agent_event_argv(
    executable: Path, activity_directory: Path | None, provider: _HookProvider
) -> list[str]:
    """Spell the spool command as argv, which is the form that cannot be re-split.

    The one source both shapes are rendered from. A hook settings file wants a string, and the
    generated plugin spawns without a shell and wants a list; deriving the string from the list
    means the two spellings cannot drift into disagreeing about which command this project
    installed.
    """
    argv = [str(executable), ISOLATED, "-m", "remote_agents", "agent-event"]
    if not provider.flagless:
        argv += ["--provider", provider.name]
    if activity_directory is not None:
        argv += ["--activity-dir", str(activity_directory)]
    return argv


def agent_event_command(
    executable: Path, activity_directory: Path | None = None, *, provider: str = "claude"
) -> str:
    """Spell the hook command against a named interpreter rather than the caller's PATH.

    A hook runs with whatever environment the agent happened to have, and the console script
    lives in a virtualenv's ``bin`` that need not be on it — a hook that silently fails to
    resolve is worse than no hook, because nothing reports it. Naming the interpreter that is
    performing the install fixes the resolution at a moment when it is known to be correct:
    that interpreter is by definition one that can import this package.
    """
    return shlex.join(_agent_event_argv(executable, activity_directory, _provider(provider)))


def _draws_a_status_line(provider: _HookProvider) -> bool:
    """Whether this provider's settings file carries a `statusLine` this installer wraps.

    Claude alone: its agent draws a status line from a command in the same settings file the
    hooks go into, so the installer owns a third thing there (DEC-076 named two). Codex and
    OpenCode take no status line, and nothing about theirs is touched. Decided here by name,
    where the providers are already named, rather than by a field on `_HookProvider` -- which
    would be the shape if a second provider ever grew one.
    """
    return provider.name == _CLAUDE.name


def _foreign_plugin_files(directory: Path, target: Path) -> list[Path]:
    """Files beside our plugin that this build did not write, and that matter.

    A dotfile or a `.tmp` is not: an editor's, or an atomic write's own leftover from a kill
    between the two, which used to block every later install until the operator deleted it by
    hand (BL-158). Anything else is somebody's, and the refusal names it.
    """
    return [
        item
        for item in sorted(directory.iterdir())
        if item != target and not item.name.startswith(".") and not item.name.endswith(".tmp")
    ]


def _plugin_path(settings_path: Path, provider: _HookProvider) -> Path:
    """Where this provider's generated file lands, derived from the settings file's own home.

    Derived rather than resolved against `Path.home()`, so `--settings` moves both artifacts
    together: the live drill and every test here point at a temporary tree, and a plugin that
    kept landing in the operator's real configuration while its entry went somewhere else would
    be the worst of both.
    """
    assert provider.plugin is not None
    return settings_path.parent / provider.plugin.relative_path


def _refuse_closed_folders(settings_path: Path, provider: _HookProvider) -> None:
    """Ask of every file this provider's install may touch, before any is read or changed."""
    paths = [settings_path]
    if provider.plugin is not None:
        paths.append(_plugin_path(settings_path, provider))
        paths.append(settings_path.parent / provider.plugin.legacy_relative_path)
    for path in paths:
        _refuse_a_path_we_may_not_look_at(path)


def _check_dedicated_hook_path(path: Path, *, create_directory: bool = False) -> None:
    # Only what this installer owns is checked: the file, its hook directory and the Grok
    # root above it. A link higher up (a symlinked `/tmp`, `/var` or home) is the host's.
    absolute = path.absolute()
    if any(part.is_symlink() for part in (absolute, absolute.parent, absolute.parent.parent)):
        raise HookInstallError(f"refusing a symlink at the hook path {path}")
    if path.exists() and (not path.is_file() or path.stat().st_size > 1024 * 1024):
        raise HookInstallError(f"expected a regular hook file of at most 1 MiB at {path}")
    if create_directory and not path.parent.exists():
        try:
            path.parent.mkdir(mode=0o700, exist_ok=True)
        except OSError as error:
            raise HookInstallError(
                f"cannot create hook directory at {path.parent}: {error.strerror}"
            ) from error


def grok_hook_state(path: Path) -> str:
    """Whether the owned entry is there for every event the Grok licence reads, and runnable.

    `out_of_date` is one that reports still, by another command than this build would write."""
    try:
        _refuse_closed_folders(path, GROK_PROVIDER)
        _check_dedicated_hook_path(path)
        if not path.exists():
            return "missing"
        doc = read_hook_document(path, GROK_PROVIDER)
        declared = doc.get("hooks", {})
        owned = []
        for event in GROK_PROVIDER.installed_events:
            groups = declared.get(event, [])
            if any(_mentions_our_subcommand(group, GROK_PROVIDER) for group in groups):
                return "unusable"
            mine = [group for group in groups if _is_our_group(group, GROK_PROVIDER)]
            if len(mine) > 1 or any(len(group["hooks"]) != 1 for group in mine):
                return "unusable"
            owned.extend(mine)
        if not owned:
            return "missing"
        # A turn that never starts, ends or cancels in the spool: a partial entry is unusable.
        if len(owned) != len(GROK_PROVIDER.installed_events):
            return "unusable"
        for group in owned:
            binary = Path(shlex.split(group["hooks"][0]["command"])[0])
            if binary != Path(sys.executable) or not binary.is_file():
                return "unusable"
            if not os.access(binary, os.X_OK):
                return "unusable"
        written = agent_event_command(Path(sys.executable), provider=GROK_PROVIDER.name)
        commands = {shlex.join(shlex.split(group["hooks"][0]["command"])) for group in owned}
        return "installed" if commands == {written} else "out_of_date"
    except (OSError, ValueError, TypeError, AttributeError, KeyError, HookInstallError):
        return "unusable"


def hook_state(provider: str, path: Path) -> HookState:
    """What is installed for `provider` at its settings file, for `doctor`, whichever shape it
    takes. Stale is ours, and not what this build would write: one that reports to a folder the
    service does not read is that too. Installing again replaces it.
    Edited runs our command in a group the installer does not claim: it would add a second."""
    selected = _provider(provider)
    try:
        _refuse_closed_folders(path, selected)
        if selected.named_entry is not None:
            return named_entry_state(
                path, selected, agent_event_command(Path(sys.executable), provider=provider)
            )
        if selected.owned_file is not None:
            return _owned_file_state(
                path, selected.owned_file, _agent_event_argv(Path(sys.executable), None, selected)
            )
        if selected.dedicated_file:
            _check_dedicated_hook_path(path)
        if not path.exists():
            return HookState.MISSING
        document = read_hook_document(path, selected)
    except (HookInstallError, OSError):
        return HookState.UNREADABLE
    if selected.plugin is not None:
        return _plugin_state(path, document, selected)
    declared = {
        event: groups
        for event, groups in (document.get("hooks") or {}).items()
        if isinstance(groups, list)
    }
    if any(
        _runs_ours_unclaimed(group, selected) for groups in declared.values() for group in groups
    ):
        return HookState.EDITED
    ours = {
        event: [group for group in groups if _is_our_group(group, selected)]
        for event, groups in declared.items()
    }
    if not any(ours.values()):
        return HookState.MISSING
    if any(len(ours.get(event, ())) != 1 for event in selected.installed_events) or any(
        ours.get(event) for event in selected.retired_events
    ):
        return HookState.STALE
    entries = {event: group["hooks"] for event, groups in ours.items() for group in groups}
    if any(len(entry) != 1 for entry in entries.values()):
        return HookState.STALE
    if any(ours[event][0]["hooks"][0].get("timeout") != s for event, s in selected.timeouts):
        return HookState.STALE
    written = agent_event_command(Path(sys.executable), provider=provider)
    current = os.access(sys.executable, os.X_OK) and all(
        shlex.join(shlex.split(entry[0]["command"])) == hook_command_for(event, written, selected)
        for event, entry in entries.items()
    )
    return HookState.INSTALLED if current else HookState.STALE


def _owned_file_state(path: Path, owned: _OwnedFile, written: list[str]) -> HookState:
    def current(text: str) -> bool:
        return os.access(sys.executable, os.X_OK) and owned.render(written) == text

    _check_dedicated_hook_path(path)
    state = _plugin_file_state(path, owned.marker, current)
    if state is None:
        return HookState.MISSING
    return {"current": HookState.INSTALLED, "out_of_date": HookState.STALE}.get(
        state, HookState.UNREADABLE
    )


def _plugin_state(path: Path, document: Mapping[str, object], provider: _HookProvider) -> HookState:
    """The plugin file and the entry that names it: a file nothing points at is not loaded."""
    file = opencode_plugin_state(path)
    if file == "not_ours":
        return HookState.UNREADABLE
    assert provider.plugin is not None
    target = _plugin_path(path, provider)
    entries = [
        entry
        for key in (provider.plugin.key, provider.plugin.native_key)
        for entry in document.get(key) or ()
    ]
    named = [e for e in entries if _is_our_plugin_entry(e, provider, target)]
    if file is None or not named:
        return HookState.MISSING
    current = file == "current" and named == [target.parent.as_uri()]
    return HookState.INSTALLED if current else HookState.STALE


def _runs_ours_unclaimed(group: object, provider: _HookProvider) -> bool:
    """A group that runs our command and is not ours as written: narrowed, shared or wrapped."""
    if _is_our_group(group, provider) or not isinstance(group, dict):
        return False
    entries = group.get("hooks")
    commands = [
        entry.get("command")
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict)
    ]
    runs = ["-m remote_agents agent-event"]
    if provider.step_events:
        runs.append("-m remote_agents.step_event")
    return any(isinstance(c, str) and any(each in c for each in runs) for c in commands)


def install_agent_hooks(
    settings_path: Path,
    *,
    executable: Path | None = None,
    activity_directory: Path | None = None,
    provider: str = "claude",
) -> HookInstallOutcome:
    """Add one group per event — or one plugin entry — replacing any left behind previously."""
    _refuse_a_spool_others_can_reach(activity_directory)
    selected = _provider(provider)
    _refuse_closed_folders(settings_path, selected)
    if selected.named_entry is not None:
        interpreter = Path(sys.executable) if executable is None else executable
        command = shlex.join(_agent_event_argv(interpreter, activity_directory, selected))
        changed, summary = install_named_entry(settings_path, selected, command)
        return HookInstallOutcome(settings_path, changed, summary)
    if selected.owned_file is not None:
        interpreter = Path(sys.executable) if executable is None else executable
        source = selected.owned_file.render(
            _agent_event_argv(interpreter, activity_directory, selected)
        )
        _check_dedicated_hook_path(settings_path)
        changed = _write_owned_file(settings_path, source, selected.owned_file.marker)
        said = "installed the" if changed else "already current: the"
        return HookInstallOutcome(
            settings_path, changed, f"{said} {selected.name} activity extension at {settings_path}"
        )
    if selected.dedicated_file:
        _check_dedicated_hook_path(settings_path, create_directory=True)
    if selected.plugin is not None:
        # Before the settings file is even read: this refusal is about where generated code
        # would land, and an operator with a link standing at that name should hear about the
        # link rather than about their JSON.
        target = _plugin_path(settings_path, selected)
        _refuse_a_planted_plugin_path(target)
        if target.parent.is_dir() and not target.parent.is_symlink():
            foreign = _foreign_plugin_files(target.parent, target)
            if foreign:
                raise HookInstallError(
                    f"{foreign[0].name} is not ours in {target.parent}; refusing to register it "
                    "as a plugin package"
                )
    settings = _read_settings(settings_path, selected)
    interpreter = Path(sys.executable) if executable is None else executable
    argv = _agent_event_argv(interpreter, activity_directory, selected)
    our_plugin = _plugin_path(settings_path, selected) if selected.plugin is not None else None
    ours = our_plugin.parent.as_uri() if our_plugin is not None else shlex.join(argv)
    draws_a_status_line = _draws_a_status_line(selected)
    base = _without_ours(settings.document, selected, our_plugin, draws_a_status_line)
    plugin_key = selected.plugin.config_key(settings.document) if selected.plugin else None
    installed = _with_ours(
        base, ours, selected, interpreter if draws_a_status_line else None, plugin_key
    )
    _refuse_when_removal_would_not_restore(
        settings, base, installed, selected, our_plugin, draws_a_status_line
    )
    content = settings.style.render(installed)
    # Reported on both paths. Re-running the installer is exactly what an operator does when
    # they are trying to work out why every event arrives twice, and answering "already
    # current" while saying nothing about the variant that is doubling them is the least
    # helpful moment to stay quiet.
    note = _foreign_variant_note(base, selected, our_plugin)
    if draws_a_status_line:
        note += _foreign_status_line_note(base)
    if content == settings.content:
        # The config entry names a path and never a version, so it is byte-identical across an
        # upgrade that rewrote the plugin. Whether anything changed is therefore the plugin's
        # answer here, not the config's.
        refreshed = selected.plugin is not None and _write_plugin(
            _plugin_path(settings_path, selected),
            selected.plugin.render(argv),
            selected.plugin.marker,
        )
        if selected.plugin is not None:
            refreshed = (
                _remove_plugin(
                    settings_path.parent / selected.plugin.legacy_relative_path, selected
                )
                or refreshed
            )
        if not refreshed:
            return HookInstallOutcome(
                settings_path, False, f"agent hooks already current in {settings_path}{note}"
            )
        return HookInstallOutcome(
            settings_path,
            True,
            f"refreshed the {selected.name} activity plugin beside {settings_path}{note}",
        )
    _refuse_if_changed_since_it_was_read(settings_path, settings.content)
    if selected.plugin is not None:
        # The file before the entry that names it: an entry pointing at a file that is not there
        # yet is a load error in the operator's next session, while a file nothing points at is
        # inert. Ordered for the failure that costs less -- and safe to order that way only
        # because `_remove_plugin` deletes by marker without needing a config entry to exist, so
        # an interrupted install between these two writes is recoverable by `--remove` alone.
        # That invariant is load-bearing for this ordering; an edit to `_remove_plugin` that made
        # deletion conditional on the entry would strand the file this line writes.
        _write_plugin(
            _plugin_path(settings_path, selected),
            selected.plugin.render(argv),
            selected.plugin.marker,
        )
        summary = f"installed the {selected.name} activity plugin in {settings_path}"
    else:
        summary = (
            f"installed {len(selected.installed_events)} {selected.name} agent hooks "
            f"in {settings_path}"
        )
        # The third thing this write owns is named when it changed: the runbook promises the
        # wrap, and a summary that counted only the hook groups undercounted what the owner's
        # file just gained.
        if _draws_a_status_line(selected) and installed.get("statusLine") != base.get("statusLine"):
            summary += " and wrapped the statusLine in the status-line hop"
    _write_atomically(
        settings_path, content, settings.mode, follow_symlink=not selected.dedicated_file
    )
    if selected.plugin is not None:
        _remove_plugin(settings_path.parent / selected.plugin.legacy_relative_path, selected)
    return HookInstallOutcome(settings_path, True, summary + note)


def remove_agent_hooks(settings_path: Path, *, provider: str = "claude") -> HookInstallOutcome:
    """Delete only this installer's own groups, leaving anything sharing an event alone.

    **Two artifacts, and the second one is collected whatever the first says.** Every refusal and
    early return below was written when the settings file was the only thing an install produced,
    so each of them aborted before the generated plugin was even considered — and a close-out
    evaluator proved what that costs on the ordinary path: install writes the plugin file *first*,
    so a config write that fails on a fresh host leaves executable code in the operator's
    configuration, and `--remove` then answered `no settings file at <path>` and exited 0 over the
    top of it. A missing config, an unparseable one and a concurrently-changed one all did the
    same. DEC-076 names "removal deletes by marker without requiring the entry to exist" as the
    invariant that makes install's ordering safe; it is implemented here rather than assumed.
    """
    return _remove_hooks(settings_path, _provider(provider))


def hook_provider_that_replaced(name: str) -> str | None:
    """The provider whose installer took over the retired `name`, or None for any other name."""
    for provider in _PROVIDERS.values():
        if any(name == file.name for file in provider.retired_files):
            return provider.name
    return None


def remove_retired_hook_files(home: Path, *, provider: str) -> str:
    """Take our entry out of each file `provider` no longer installs into, and say what changed.

    Takes the home and not a settings path, because the files are the operator's real ones: a
    caller pointed at some other settings file has no business in them. A file holding nothing
    of ours is neither rewritten nor mentioned, whatever its shape. One that cannot be read, or
    that holds our command and cannot be rewritten exactly, is named and left alone -- the hooks
    the operator asked for do not depend on it.
    """
    notes = []
    for file in _provider(provider).retired_files:
        path = home / file.configuration_relative_path
        try:
            if _may_hold_our_command(path, file):
                notes.append(_remove_hooks(path, file).summary)
        except HookInstallError as error:
            notes.append(f"a retired {file.name} hook may be left: {error}")
    return "".join(f"\n{note}" for note in notes)


def _may_hold_our_command(path: Path, file: _HookProvider) -> bool:
    """Whether a retired file holds an entry of ours, or is broken and names our command.

    Asked before `_read_settings`, whose refusals are for a file about to be rewritten.
    """
    try:
        # `stat`, not `exists`: a folder this user may not search is not an absent file. And a
        # regular file only, because reading a pipe would wait for a writer that never comes.
        if not stat.S_ISREG(path.stat().st_mode):
            raise HookInstallError(f"{path} is not a regular file")
        content = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as error:
        raise HookInstallError(f"cannot read {path}: {error}") from error
    try:
        document = json.loads(content)
    except (ValueError, RecursionError):
        return b"-m remote_agents agent-event" in content
    return isinstance(document, dict) and _holds_our_groups(document, file, None)


def _remove_hooks(settings_path: Path, selected: _HookProvider) -> HookInstallOutcome:
    """`remove_agent_hooks`, for a provider value: a retired file's is in no table of names."""
    _refuse_closed_folders(settings_path, selected)
    if selected.named_entry is not None:
        changed, summary = remove_named_entry(settings_path, selected)
        return HookInstallOutcome(settings_path, changed, summary)
    if selected.owned_file is not None:
        _check_dedicated_hook_path(settings_path)
        removed = _remove_owned_file(settings_path, selected.owned_file.marker)
        said = "removed the" if removed else "there is no"
        summary = f"{said} {selected.name} activity extension at {settings_path}"
        if not removed and settings_path.exists():
            summary += "; the file there was not written by this project and was left alone"
        return HookInstallOutcome(settings_path, removed, summary)
    if selected.dedicated_file:
        _check_dedicated_hook_path(settings_path)
    our_plugin = _plugin_path(settings_path, selected) if selected.plugin is not None else None

    def remove_files() -> bool:
        if selected.plugin is None or our_plugin is None:
            return False
        deleted = _remove_plugin(our_plugin, selected)
        return (
            _remove_plugin(settings_path.parent / selected.plugin.legacy_relative_path, selected)
            or deleted
        )

    if not settings_path.exists():
        # Not an error: uninstalling from a machine that was never installed to, and from one
        # whose settings file has since been deleted, should look the same and cost nothing --
        # except that the second of those two may still have our plugin file sitting beside it.
        if remove_files():
            return HookInstallOutcome(
                settings_path,
                True,
                f"removed the {selected.name} activity plugin beside {settings_path}, which had "
                "no settings file left to name it",
            )
        return HookInstallOutcome(settings_path, False, f"no settings file at {settings_path}")
    try:
        settings = _read_settings(settings_path, selected)
    except HookInstallError as error:
        # NOT collected here, and the difference from the branch above is the whole rule: a
        # missing config can never name our file again, while an unreadable one still holds the
        # entry and the operator is going to repair it. Deleting the plugin now would hand them a
        # repaired config naming a file that is gone. So the refusal grows a sentence instead.
        if our_plugin is not None and our_plugin.is_file():
            raise HookInstallError(
                f"{error} The {selected.name} activity plugin at {our_plugin} was therefore left "
                "in place too; repair the file and run this again, or delete both by hand."
            ) from error
        raise
    content = settings.style.render(
        _without_ours(settings.document, selected, our_plugin, _draws_a_status_line(selected))
    )
    if content != settings.content:
        # The config write is deliberately NOT wrapped to collect the plugin on failure. The
        # entry survives a failed write, so deleting the file it names would strand it -- which
        # is exactly the defect the ordering below was reversed to fix, reintroduced one branch
        # over. `test_a_removal_that_cannot_write_the_config_has_not_yet_deleted_the_plugin`
        # caught a first draft of this repair doing precisely that.
        _refuse_if_changed_since_it_was_read(settings_path, settings.content)
        _write_atomically(
            settings_path, content, settings.mode, follow_symlink=not selected.dedicated_file
        )
    # The entry first, the file second -- the mirror of install's order, and safe for the same
    # reason. An adversarial review found this the other way round and demonstrated the cost: a
    # removal that deleted the file and then failed to write the config left an entry naming a
    # file that is gone, which is a load error in the operator's next session, while
    # `_refuse_if_changed_since_it_was_read` was still telling them "Nothing was lost". Reversed,
    # a failure between the two leaves an orphaned file that nothing points at -- inert, and
    # collected by a re-run, because `_remove_plugin` deletes by marker and needs no entry.
    #
    # Attempted whatever the config said. The two artifacts can legitimately disagree -- a
    # hand-removed entry leaving the file, an interrupted install leaving the file before the
    # entry -- and a removal that only ran when the entry was present would leave executable
    # code in the operator's configuration with nothing left that knows how to take it out.
    deleted = remove_files()
    # The status line this installer would not touch is named on the way out too: `--remove`
    # is when an operator is looking, and a note that only install carried told them nothing
    # about the entry still standing after it.
    note = _foreign_status_line_note(settings.document) if _draws_a_status_line(selected) else ""
    if content != settings.content:
        return HookInstallOutcome(
            settings_path, True, f"removed agent hooks from {settings_path}{note}"
        )
    if not deleted:
        return HookInstallOutcome(settings_path, False, f"no agent hooks in {settings_path}{note}")
    return HookInstallOutcome(
        settings_path,
        True,
        f"removed the {selected.name} activity plugin beside {settings_path}",
    )


def _publish_inventory_capability(reader: object, answer: AgentLimits) -> AgentLimits:
    if getattr(reader, "reports_reset_inventory", False):
        return replace(answer, reports_reset_inventory=True)
    return answer


def opencode_server_containment(
    home: Path, state_directory: Path | None = None
) -> SharedServerContainment | None:
    """OpenCode's shared-server containment (DEC-182), or None off Linux or without `busctl`.

    Here rather than in the composition, because only this module may import a provider's
    package (`test_a_provider_lives_in_one_package`).
    """
    if not sys.platform.startswith("linux") or shutil.which("busctl") is None:
        return None
    return SharedServerContainment(
        home,
        origin_file=(
            None
            if state_directory is None
            else state_directory / "opencode-containment-origins.json"
        ),
    )
