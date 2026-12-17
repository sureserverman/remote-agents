"""Managed sessions on OpenCode's shared background service, which this project does not own.

OpenCode's own pairing reaches the sessions its shared service runs and no others, so a session
a paired phone should control has to run there (measured on 2.5.1,
`tests/live/test_opencode_shared_service.py`). One service carries every session on the host,
the owner's own included.

**What this keeps is a binding, not a server.** For each session: its conversation, its folder
and that folder's identity. Never the password: OpenCode records the running service's in its
own private file, and `address` reads it there each time, so a restart or a rotated password is
picked up instead of being answered from memory.

**It never stops the service.** `stop` and `sweep` remove bindings and nothing else, and
`end_turn` interrupts one conversation. Ending one session must not end the others, and this
class has no code that signals a process.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import stat
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from remote_agents.adapters.agents.opencode.api import OpenCodeApi
from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing, ServingService
from remote_agents.adapters.agents.opencode.server import (
    _CONVERSATION_VARIABLE,
    _file_lock,
    _folder_identity,
    recorded_sessions,
    transfer_owner,
)
from remote_agents.adapters.agents.turn_markers import FileConversationOwners
from remote_agents.domain.models import SessionId
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.host_pairing import HostPairingLockError
from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

_LOG = logging.getLogger(__name__)

#: The subdirectory of the private state directory the bindings live in.
BINDINGS_DIRECTORY = "opencode-bindings"

_MAXIMUM_BINDING_BYTES = 64 * 1024

#: A binding younger than this may belong to a launch whose pane does not exist yet.
_LAUNCHING_SECONDS = 30.0

#: How long an interrupted turn has to leave the service's active map (measured: under 0.1 s).
_END_TURN_SECONDS = 5.0

#: How long nothing may run before a turn counts as ended. A subagent that is interrupted wakes
#: its parent, which then starts a turn of its own (measured: within 0.01 s).
_QUIET_SECONDS = 0.3

#: When to interrupt again what still runs: the same conversation may have started a new turn.
_INTERRUPT_AGAIN_SECONDS = 1.0


def binding_path(state_directory: Path, session_id: SessionId) -> Path:
    """Where this session's place on the shared service is recorded."""
    return state_directory / BINDINGS_DIRECTORY / f"{session_id.value.hex}.json"


@dataclass(frozen=True, slots=True)
class Binding:
    """One session's place on the shared service. Holds no credential."""

    conversation: str
    folder: str
    folder_identity: tuple[int, int]

    def matches_folder(self, folder: Path) -> bool:
        """Whether this is still the same directory, not another one at the same path."""
        return self.folder == str(folder) and self.folder_identity == _folder_identity(folder)


@dataclass
class SharedOpenCodeServers:
    """The shared service as the engine of the sessions bound to it."""

    pairing: OpenCodePairing
    state_directory: Path
    activity_directory: Path | None = None
    """Where conversation owners are recorded; the production sibling `<state>/activity`."""
    busy: Callable[[SessionId], Awaitable[bool | None]] | None = None
    """Whether a session has work running, or None when that cannot be learned."""
    _gate: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self._activity = self.activity_directory or self.state_directory / "activity"
        self._owners = FileConversationOwners(self._activity)

    # -- the bindings ----------------------------------------------------

    @property
    def _directory(self) -> Path:
        return self.state_directory / BINDINGS_DIRECTORY

    def _path(self, session_id: SessionId) -> Path:
        return binding_path(self.state_directory, session_id)

    @contextlib.asynccontextmanager
    async def _locked(self):
        """Hold every binding still across processes. Yields False when that is impossible."""
        directory = open_private_directory(self._directory)
        if directory is None:
            yield False
            return
        async with self._gate, contextlib.AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(_file_lock(directory / ".lock"))
            except OSError:
                yield False
                return
            yield True

    def _write(self, session_id: SessionId, binding: Binding) -> bool:
        """Replace the binding whole, so a reader never sees half of one."""
        path = self._path(session_id)
        temporary = path.with_suffix(".json.tmp")
        try:
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                os.fchmod(descriptor, 0o600)
                json.dump(
                    {
                        "conversation": binding.conversation,
                        "folder": binding.folder,
                        "folder_identity": binding.folder_identity,
                    },
                    handle,
                )
                handle.flush()
                os.fsync(descriptor)
            os.replace(temporary, path)
        except OSError:
            _LOG.exception("could not record a session's place on the OpenCode service")
            with contextlib.suppress(OSError):
                temporary.unlink()
            return False
        return True

    def bound(self) -> frozenset[SessionId] | None:
        """Every session with a binding, readable or not. None when they cannot be named."""
        return recorded_sessions(self._directory)

    def binds(self, session_id: SessionId) -> bool:
        """Whether this session has a binding, readable or not."""
        return os.path.lexists(self._path(session_id))

    def holds(self, conversation: str, besides: SessionId | None = None) -> bool | None:
        """Whether a session, `besides` one, is bound to it. None if a binding is unreadable."""
        if not os.path.lexists(self._directory):
            return False
        bindings = self._others(besides)
        if bindings is None:
            return None
        return any(binding.conversation == conversation for binding in bindings.values())

    def _others(self, session_id: SessionId | None) -> dict[Path, Binding] | None:
        """Every other session's binding, or None when one of them cannot be read."""
        found = {}
        try:
            paths = [path for path in self._directory.iterdir() if path.suffix == ".json"]
        except OSError:
            return None
        for path in paths:
            if session_id is not None and path == self._path(session_id):
                continue
            binding = _read(path)
            if binding is None:
                return None
            found[path] = binding
        return found

    def _allows(
        self, session_id: SessionId, wanted: Binding, live: Collection[SessionId] | None
    ) -> tuple[bool, SessionId | None]:
        """Whether this session may take this conversation, and the lost session it comes from.

        The lost one is the session bound to it here, or else its recorded owner, whose private
        server `OpenCodeEngines` found gone. Either must be known to have no running agent.
        """
        path, refused = self._path(session_id), (False, None)
        others = self._others(session_id) if os.path.lexists(self._directory) else {}
        if others is None or (os.path.lexists(path) and _read(path) != wanted):
            return refused
        holders = [p for p, other in others.items() if other.conversation == wanted.conversation]
        owner = self._owners.owner(wanted.conversation)
        try:
            lost = {SessionId.parse(str(uuid.UUID(holder.stem))) for holder in holders}
            if owner is not None and owner != str(session_id):
                lost.add(SessionId.parse(owner))
            if any(time.time() - p.stat().st_mtime < _LAUNCHING_SECONDS for p in holders):
                return refused
        except (OSError, ValueError):
            return refused
        if not lost:
            return True, None
        if live is None or len(lost) != 1 or any(others[p] != wanted for p in holders):
            return refused
        (predecessor,) = lost
        return refused if predecessor in live else (True, predecessor)

    def _release(self, session_id: SessionId) -> None:
        """Forget one session: its binding, and the conversation if it is still its owner's."""
        binding = _read(self._path(session_id))
        if binding is not None and self._owners.owner(binding.conversation) == str(session_id):
            self._owners.forget(binding.conversation)
        self._unbind(session_id)

    def _unbind(self, session_id: SessionId) -> None:
        with contextlib.suppress(OSError):
            self._path(session_id).unlink()

    # -- the port --------------------------------------------------------

    async def ensure(
        self,
        session_id: SessionId,
        folder: Path,
        environment: Mapping[str, str],
        *,
        live: Collection[SessionId] | None = None,
    ) -> AgentServerAddress | None:
        """Bind this session to the running service, starting it when it is stopped.

        None holds the launch: the service could not be verified, or another session has this
        conversation. A session known to have lost its pane gives it up, and its marks with it.
        A second launch at the same moment waits on the pairing adapter's own lock and finds the
        service the first one started.
        """
        conversation = safe_session_id(environment.get(_CONVERSATION_VARIABLE))
        identity = _folder_identity(folder)
        if conversation is None or identity is None:
            return None
        wanted = Binding(conversation, str(folder), identity)
        # Asked again under the lock, which decides. This one keeps a launch that will be
        # refused from starting the owner's service.
        if not self._allows(session_id, wanted, live)[0]:
            _LOG.error("the OpenCode bindings do not allow %s its conversation", session_id)
            return None
        try:
            if not await self.pairing.enable():
                return None
        except HostPairingLockError:
            _LOG.error("another process is changing the OpenCode service; holding %s", session_id)
            return None
        async with self._locked() as locked:
            if not locked:
                _LOG.error("could not lock the OpenCode bindings; holding %s", session_id)
                return None
            fresh = not self.binds(session_id)
            allowed, predecessor = self._allows(session_id, wanted, live)
            if not allowed:
                _LOG.error("the OpenCode bindings do not allow %s its conversation", session_id)
                return None
            # Written again on a relaunch too: a new file is what keeps a sweep off it.
            if not self._write(session_id, wanted):
                return None
            address, moved = None, False
            try:
                moved = transfer_owner(self._activity, conversation, predecessor, session_id)
                if moved:
                    address = await self.address(session_id)
            finally:
                if address is not None:
                    if predecessor is not None:
                        self._unbind(predecessor)
                elif predecessor is not None:
                    if not moved or transfer_owner(
                        self._activity, conversation, session_id, predecessor
                    ):
                        self._unbind(session_id)
                elif fresh:
                    self._release(session_id)
            return address

    async def address(self, session_id: SessionId) -> AgentServerAddress | None:
        binding = _read(self._path(session_id))
        if binding is None or not binding.matches_folder(Path(binding.folder)):
            return None
        service = await self.pairing.serving()
        if service is None:
            return None
        return AgentServerAddress(service.url, service.password, _instance(service), shared=True)

    async def conversation(self, session_id: SessionId) -> str | None:
        binding = _read(self._path(session_id))
        return None if binding is None else binding.conversation

    async def end_turn(self, session_id: SessionId) -> bool:
        """Interrupt what runs of this session, and confirm that nothing of it runs any more.

        Its subagents are interrupted too: each has a conversation of its own that an interrupt
        of the parent leaves running. False when that cannot be confirmed. A service that does
        not answer is one of those cases: OpenCode continues an interrupted turn when its
        service comes back.
        """
        address, conversation = await self.address(session_id), await self.conversation(session_id)
        if address is None or conversation is None:
            return False
        if self._owners.owner(conversation) not in (None, str(session_id)):
            return False
        api = OpenCodeApi(address)
        asked: dict[str, float] = {}
        quiet = False
        deadline = time.monotonic() + _END_TURN_SECONDS
        while True:
            found = await api.at_work(conversation)
            if found == () and quiet:
                return True
            quiet = found == ()
            for each in found or ():
                if time.monotonic() - asked.get(each, float("-inf")) >= _INTERRUPT_AGAIN_SECONDS:
                    await api.interrupt(each)
                    asked[each] = time.monotonic()
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(_QUIET_SECONDS if quiet else 0.05)

    async def stop(self, session_id: SessionId, *, failed_launch: bool = False) -> None:
        """Remove this session's binding, unless its turn is known to be running still.

        Without the binding another engine could take the conversation beside that turn, and
        the turn's notices would name no session. The sweep removes it once the turn is over.

        A failed launch interrupted nothing, and the conversation it took over may be at work.
        So its binding goes only when that is known to be over.
        """
        working = False if self.busy is None else await self.busy(session_id)
        if working is True or (failed_launch and working is None):
            return
        async with self._locked() as locked:
            if locked:
                self._release(session_id)
            else:
                _LOG.error("could not lock the OpenCode bindings; keeping %s", session_id)

    def set_work_probe(self, probe: Callable[[SessionId], Awaitable[bool | None]]) -> None:
        self.busy = probe

    async def sweep(self, live: Collection[SessionId] | None, grace: float = 120.0) -> None:
        """Remove old bindings whose session is not live and is known to have no work running.

        The service outlives a lost pane, and so does a turn on it. That turn's notices are
        attributed through the owner record the binding stands for, so only a plain "nothing
        is running" lets it go. `live` is None when the inventory failed, which removes nothing.
        """
        if live is None or self.busy is None:
            return
        try:
            paths = [path for path in self._directory.iterdir() if path.suffix == ".json"]
        except OSError:
            return
        cutoff = time.time() - grace
        for path in paths:
            try:
                session = SessionId.parse(str(uuid.UUID(path.stem)))
                seen = path.stat()
                if session in live or seen.st_mtime > cutoff:
                    continue
                if await self.busy(session) is not False:
                    continue
                async with self._locked() as locked:
                    # A relaunch may have replaced the file while the answer was awaited.
                    if locked and _same_file(path.stat(), seen):
                        self._release(session)
            except Exception:  # noqa: BLE001 - one unreadable binding must not end the pass
                continue


def _same_file(one: os.stat_result, other: os.stat_result) -> bool:
    return (one.st_ino, one.st_mtime_ns) == (other.st_ino, other.st_mtime_ns)


def _read(path: Path) -> Binding | None:
    """A binding this user wrote privately and whole, or None."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            meta = os.fstat(descriptor)
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_uid != os.geteuid()
                or stat.S_IMODE(meta.st_mode) != 0o600
            ):
                return None
            raw = stream.read(_MAXIMUM_BINDING_BYTES + 1)
        document = json.loads(raw) if len(raw) <= _MAXIMUM_BINDING_BYTES else None
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    conversation = safe_session_id(document.get("conversation"))
    folder = document.get("folder")
    identity = document.get("folder_identity")
    if (
        conversation is None
        or not isinstance(folder, str)
        or not isinstance(identity, list)
        or len(identity) != 2
        or any(type(part) is not int for part in identity)
    ):
        return None
    return Binding(conversation, folder, (identity[0], identity[1]))


def _instance(service: ServingService) -> str:
    """Which run of the service this is. A restart changes it even when the password stays."""
    named = json.dumps((service.service_id, service.pid, service.started))
    return hashlib.sha256(named.encode()).hexdigest()
