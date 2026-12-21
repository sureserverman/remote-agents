"""Verified OpenCode host pairing readings and reversible shared-service operations.

Measured on 2.5.1 inside a disposable home (`docs/acceptance-opencode-pairing-scope.md`,
`docs/acceptance-2026-12-14-opencode-events.md`):

- `opencode service status` prints the service URL while running and `stopped` when it is
  not. The service listens on the fixed port 49374 unless `port` is configured.
- A running service records its identity (id, version, url, pid, password) in
  `$XDG_STATE_HOME/opencode/service.json`; the password is used only for the local health
  probe and never leaves this module.
- `opencode service start` starts even when the operator set `disabled: true`. This adapter
  refuses to run it while the configuration is disabled: Start must not override the owner's
  declaration.
- `opencode service set remote false` removes the stored route; `opencode service unset
  password` followed by a restart mints a new password and invalidates previously granted
  client tokens; stopping the process does neither.
- `opencode pair` prints a one-time `/auth/connect/<token>` link. `--remote` needs `--yes`
  and exposes the server; every remote call requires fresh explicit confirmation and a
  verified cleanup path.

The runner can be faked, so these decisions are tested without a service or a network. Every
child process gets a small allowlisted environment and its output is bounded.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import http.client
import json
import os
import re
import socket
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from remote_agents.adapters.agents.opencode.server import holds_listener, process_identity
from remote_agents.ports.host_pairing import (
    REMOTE_EXPOSURE_QUALIFIED,
    HostPairingCleanupError,
    HostPairingLockError,
    PairingLink,
    PairingReading,
    PairingState,
    RemoteRouteState,
    ServiceAvailability,
    ServiceConfiguration,
    ServiceIdentity,
)
from remote_agents.ports.private_directory import open_private_directory

#: The bound on every provider command.
CALL_TIMEOUT_SECONDS = 10.0

#: Bound on the service's own identity probe, which answers from memory.
PROBE_TIMEOUT_SECONDS = 1.0

#: Bound on a listener check for the fixed address.
LISTENER_TIMEOUT_SECONDS = 0.3

#: How long one mutation waits for the cross-process lock before reporting it unavailable.
LOCK_TIMEOUT_SECONDS = 5.0

#: The fixed port OpenCode's background service uses unless configured otherwise.
DEFAULT_PORT = 49374

#: The largest settings or state file this module will parse.
MAXIMUM_SETTINGS_BYTES = 64 * 1024

#: The most provider output retained; anything beyond is discarded.
MAXIMUM_OUTPUT_CHARACTERS = 64 * 1024

#: The only environment entries a provider command may inherit. Anything else in the
#: caller's environment -- tokens, session identities, unrelated secrets -- is dropped.
_ENVIRONMENT_KEYS = (
    "PATH",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "ALL_PROXY",
)

#: The connect URL and nothing else. The route is the contract, not the first URL printed.
_LINK = re.compile(r"https?://[^\s]*/auth/connect/[^\s]+")

#: Any URL at all: `service status` answers with the service's own address when it is up.
_ANY_URL = re.compile(r"https?://[^\s]+")

#: One command's (exit status, stdout+stderr), so a test can answer without a process.
Run = Callable[[tuple[str, ...], Mapping[str, str]], Awaitable[tuple[int, str]]]

#: The local health probe: (url, password, expected pid, expected version) -> verified.
IdentityProbe = Callable[[str, str, int, str], Awaitable[bool]]


class _ProbeOutcome(Enum):
    VERIFIED = "verified"
    REJECTED = "rejected"
    UNREACHABLE = "unreachable"
    NOT_ASKED = "not asked"
    """The recorded process does not hold the port. Says nothing about the credential."""


@dataclass(frozen=True, slots=True)
class ServingService:
    """The verified running service, with the credential that reaches it."""

    url: str
    password: str = field(repr=False)
    service_id: str
    pid: int
    started: float
    """When its process was created, which tells two runs apart if the pid is reused."""


#: Whether a TCP listener answers on (host, port); used to spot a foreign listener.
ListenerProbe = Callable[[str, int], Awaitable[bool]]


@dataclass
class OpenCodePairing:
    executable: Path
    settings_path: Path
    state_path: Path | None = None
    timeout: float = CALL_TIMEOUT_SECONDS
    lock_timeout: float = LOCK_TIMEOUT_SECONDS
    run: Run | None = field(default=None)
    probe: IdentityProbe | None = field(default=None)
    listener: ListenerProbe | None = field(default=None)
    environment: Mapping[str, str] | None = field(default=None)
    lock_path: Path | None = field(default=None)
    cleanup_check: Callable[[], bool] | None = field(default=None)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    # -- paths and environment -------------------------------------------

    def _home(self) -> Path:
        parents = self.settings_path.parents
        if len(parents) >= 3 and parents[1].name == ".config":
            return parents[2]
        if len(parents) >= 2:
            return parents[1]
        return self.settings_path.parent

    def _state_record_path(self) -> Path:
        if self.state_path is not None:
            return self.state_path
        supplied = self.environment or {}
        declared = supplied.get("XDG_STATE_HOME")
        if isinstance(declared, str) and declared and Path(declared).is_absolute():
            return Path(declared) / "opencode" / "service.json"
        return self._home() / ".local" / "state" / "opencode" / "service.json"

    def _lock_file(self) -> Path:
        if self.lock_path is not None:
            return self.lock_path
        return self.settings_path.parent / ".remote-agents-pairing.lock"

    def _child_environment(self) -> dict[str, str]:
        source: Mapping[str, str] = self.environment or {}
        environment = {key: source[key] for key in _ENVIRONMENT_KEYS if key in source}
        if self.environment is None:
            # A bare adapter (tests, no composition) keeps the process's allowlisted safe
            # variables. A composed adapter trusts the environment it was handed.
            for key in (
                "PATH",
                "TMPDIR",
                "LANG",
                "LC_ALL",
                "LC_CTYPE",
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "NO_PROXY",
                "ALL_PROXY",
            ):
                if key not in environment and key in os.environ:
                    environment[key] = os.environ[key]
        home = self._home()
        config_home = (
            self.settings_path.parents[1]
            if len(self.settings_path.parents) >= 2
            else home / ".config"
        )
        state_path = self._state_record_path()
        state_home = (
            state_path.parents[1] if len(state_path.parents) >= 2 else home / ".local/state"
        )
        environment["HOME"] = str(home)
        environment["XDG_CONFIG_HOME"] = str(config_home)
        environment["XDG_STATE_HOME"] = str(state_home)
        environment.setdefault("XDG_DATA_HOME", str(home / ".local" / "share"))
        environment.setdefault("XDG_CACHE_HOME", str(home / ".cache"))
        return environment

    # -- provider calls --------------------------------------------------

    async def _run(self, *arguments: str) -> tuple[int, str]:
        argv = (str(self.executable), *arguments)
        environment = self._child_environment()
        if self.run is not None:
            status, output = await self.run(argv, environment)
        else:
            status, output = await asyncio.to_thread(_run_sync, argv, self.timeout, environment)
        return int(status), str(output)[:MAXIMUM_OUTPUT_CHARACTERS]

    async def _verify_identity(
        self, url: str, password: str, pid: int, version: str
    ) -> _ProbeOutcome:
        if self.probe is not None:
            return (
                _ProbeOutcome.VERIFIED
                if bool(await self.probe(url, password, pid, version))
                else _ProbeOutcome.REJECTED
            )
        return await asyncio.to_thread(
            _probe_identity_sync, url, password, pid, version, PROBE_TIMEOUT_SECONDS
        )

    async def _listening(self, host: str, port: int) -> bool:
        if self.listener is not None:
            return bool(await self.listener(host, port))
        return await asyncio.to_thread(_listener_sync, host, port)

    # -- files -----------------------------------------------------------

    def _read_json_object(self, path: Path) -> tuple[dict | None, bool, bool]:
        """Return (document, missing, unreadable) for a bounded JSON object file."""
        try:
            if path.is_symlink():
                return None, False, True
            with path.open("rb") as handle:
                raw_bytes = handle.read(MAXIMUM_SETTINGS_BYTES + 1)
        except FileNotFoundError:
            return None, True, False
        except (OSError, ValueError):
            return None, False, True
        if len(raw_bytes) > MAXIMUM_SETTINGS_BYTES:
            return None, False, True
        try:
            raw = raw_bytes.decode("utf-8")
            document = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return None, False, True
        if not isinstance(document, dict):
            return None, False, True
        return document, False, False

    def _parse_settings(
        self, document: dict | None, missing: bool, unreadable: bool
    ) -> tuple[ServiceConfiguration, RemoteRouteState, int]:
        if unreadable or (document is None and not missing):
            return (
                ServiceConfiguration.UNREADABLE,
                RemoteRouteState.UNREADABLE,
                DEFAULT_PORT,
            )
        if missing or document is None:
            return ServiceConfiguration.ENABLED, RemoteRouteState.NONE, DEFAULT_PORT
        disabled = document.get("disabled", False)
        configured = (
            ServiceConfiguration.DISABLED
            if disabled is True
            else ServiceConfiguration.ENABLED
            if disabled is False
            else ServiceConfiguration.UNREADABLE
        )
        remote = document.get("remote")
        if "remote" not in document or remote is None:
            route = RemoteRouteState.NONE
        elif (
            isinstance(remote, dict)
            and isinstance(remote.get("route"), str)
            and remote["route"].strip() != ""
        ):
            route = RemoteRouteState.CONFIGURED
        else:
            route = RemoteRouteState.BROKEN
        port = document.get("port", DEFAULT_PORT)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            configured = ServiceConfiguration.UNREADABLE
            port = DEFAULT_PORT
        return configured, route, port

    def _settings(
        self,
    ) -> tuple[ServiceConfiguration, RemoteRouteState, int, dict | None, bool]:
        document, missing, unreadable = self._read_json_object(self.settings_path)
        configured, route, port = self._parse_settings(document, missing, unreadable)
        return configured, route, port, document, unreadable

    def _state_record(self) -> tuple[dict | None, bool]:
        """Return (record, unreadable). Missing answers (None, False)."""
        document, missing, unreadable = self._read_json_object(self._state_record_path())
        if missing:
            return None, False
        if unreadable or document is None:
            return None, True
        service_id = document.get("id")
        version = document.get("version")
        url = document.get("url")
        pid = document.get("pid")
        password = document.get("password")
        if (
            not isinstance(service_id, str)
            or not service_id
            or not isinstance(version, str)
            or not version
            or not isinstance(url, str)
            or _host_port(url) is None
            or isinstance(pid, bool)
            or not isinstance(pid, int)
            or pid <= 0
            or not isinstance(password, str)
            or not password
        ):
            return None, True
        return document, False

    # -- reading ---------------------------------------------------------

    async def reading(self) -> PairingReading:
        configured, route, port, _document, unreadable_settings = self._settings()
        status, output = await self._run("service", "status")
        availability = ServiceAvailability.UNREADABLE
        identity: ServiceIdentity | None = None
        if status == 127:
            availability = ServiceAvailability.ABSENT
        elif status != 0:
            availability = ServiceAvailability.UNREADABLE
        else:
            urls = _ANY_URL.findall(output)
            url = urls[0].rstrip("/") if urls else None
            stopped = "stopped" in output.lower()
            if url is not None:
                availability, identity = await self._running_availability(url)
            elif stopped:
                if await self._listening("127.0.0.1", port):
                    # OpenCode says "stopped" when it cannot read its own state, while its
                    # service still listens: whose listener it is cannot then be told.
                    _record, malformed = self._state_record()
                    availability = (
                        ServiceAvailability.UNREADABLE
                        if malformed
                        else ServiceAvailability.FOREIGN_LISTENER
                    )
                else:
                    availability = ServiceAvailability.STOPPED
            else:
                availability = ServiceAvailability.UNREADABLE
        state = _derive_state(configured, availability, route)
        return PairingReading(
            state,
            route is RemoteRouteState.CONFIGURED,
            configured=configured,
            availability=availability,
            route=route,
            identity=identity,
        )

    async def _running_availability(
        self, status_url: str
    ) -> tuple[ServiceAvailability, ServiceIdentity | None]:
        record, malformed = self._state_record()
        if malformed:
            return ServiceAvailability.UNREADABLE, None
        if record is None:
            host_port = _host_port(status_url)
            if host_port is not None and await self._listening(*host_port):
                return ServiceAvailability.FOREIGN_LISTENER, None
            return ServiceAvailability.UNREADABLE, None
        record_url = str(record["url"]).rstrip("/")
        if _host_port(record_url) is None:
            # A recorded URL outside loopback is refused before any credential is sent.
            return ServiceAvailability.UNREADABLE, None
        identity = ServiceIdentity(
            verified=False,
            service_id=str(record["id"]),
            version=str(record["version"]),
            pid=int(record["pid"]),
            url=record_url,
        )
        if record_url != status_url:
            host_port = _host_port(record_url) or _host_port(status_url)
            if host_port is not None and await self._listening(*host_port):
                return ServiceAvailability.FOREIGN_LISTENER, identity
            return ServiceAvailability.UNREADABLE, identity
        outcome = await self._verify_identity(
            record_url,
            str(record["password"]),
            int(record["pid"]),
            str(record["version"]),
        )
        if outcome is _ProbeOutcome.VERIFIED:
            return (
                ServiceAvailability.SERVING,
                ServiceIdentity(
                    verified=True,
                    service_id=identity.service_id,
                    version=identity.version,
                    pid=identity.pid,
                    url=identity.url,
                ),
            )
        host_port = _host_port(record_url)
        listening = host_port is not None and await self._listening(*host_port)
        if outcome is _ProbeOutcome.UNREACHABLE:
            # A listener is there but the recorded service did not answer its health probe:
            # that is unreadable, not proof that a foreign process owns the port.
            return (
                ServiceAvailability.UNREADABLE if listening else ServiceAvailability.STOPPED,
                identity,
            )
        if listening:
            return ServiceAvailability.FOREIGN_LISTENER, identity
        return ServiceAvailability.STOPPED, identity

    async def serving(self) -> ServingService | None:
        """The recorded service, once its process and its answer both prove it is that one.

        Reads the record afresh and runs no provider command, so a control can ask before every
        action.
        """
        record, _unreadable = self._state_record()
        if record is None:
            return None
        pid = int(record["pid"])
        before = process_identity(pid)
        if before is None or before.created is None:
            return None
        url = str(record["url"]).rstrip("/")
        password = str(record["password"])
        outcome = await self._verify_identity(url, password, pid, str(record["version"]))
        if outcome is not _ProbeOutcome.VERIFIED or process_identity(pid) != before:
            return None
        return ServingService(url, password, str(record["id"]), pid, before.created)

    # -- mutations -------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _mutation_slot(self) -> AsyncIterator[None]:
        async with self._lock:
            handle = await _acquire_lock(self._lock_file(), self.lock_timeout)
            if handle is None:
                raise HostPairingLockError("the host pairing mutation lock is unavailable")
            try:
                yield
            finally:
                try:
                    await asyncio.to_thread(_release_lock, handle)
                except OSError:
                    pass

    async def enable(self) -> bool:
        async with self._mutation_slot():
            configured, _route, _port, _document, _unreadable = self._settings()
            if configured is not ServiceConfiguration.ENABLED:
                # A disabled configuration outranks any status and must never be overridden
                # by Start; an unreadable file is refused before touching the provider.
                return False
            before = await self.reading()
            if before.configured is not ServiceConfiguration.ENABLED:
                return False
            if before.availability is ServiceAvailability.SERVING and before.identity_verified:
                return True
            if before.availability is not ServiceAvailability.STOPPED:
                return False
            status, _output = await self._run("service", "start")
            if status != 0:
                return False
            after = await self.reading()
            return (
                after.configured is ServiceConfiguration.ENABLED
                and after.availability is ServiceAvailability.SERVING
                and after.identity_verified
            )

    async def disable(self) -> bool:
        async with self._mutation_slot():
            configured, _route, _port, _document, _unreadable = self._settings()
            if configured is ServiceConfiguration.UNREADABLE:
                return False
            before = await self.reading()
            if before.availability is ServiceAvailability.STOPPED:
                return True
            if before.availability in {
                ServiceAvailability.ABSENT,
                ServiceAvailability.FOREIGN_LISTENER,
                ServiceAvailability.UNREADABLE,
            }:
                return False
            status, _output = await self._run("service", "stop")
            if status != 0:
                return False
            after = await self.reading()
            return (
                after.configured is not ServiceConfiguration.UNREADABLE
                and after.availability is ServiceAvailability.STOPPED
            )

    async def cleanup_ready(self) -> bool:
        if self.cleanup_check is not None:
            return bool(self.cleanup_check())
        if self.run is None and not os.access(self.executable, os.X_OK):
            return False
        parent = self.settings_path.parent
        try:
            if parent.is_symlink() or not parent.is_dir():
                return False
            if not os.access(parent, os.W_OK | os.X_OK):
                return False
            if self.settings_path.exists() and not os.access(self.settings_path, os.W_OK):
                return False
            state_parent = self._state_record_path().parent
            nearest = state_parent
            while not nearest.exists() and nearest != nearest.parent:
                nearest = nearest.parent
            if not os.access(nearest, os.W_OK | os.X_OK):
                return False
        except OSError:
            return False
        return True

    async def _rollback_remote_locked(self) -> bool:
        """Drop any route and revoke any credential a failed remote attempt may have created."""
        route_disabled = False
        revoked = False
        try:
            route_disabled = await self._disable_route_locked()
        except Exception:  # noqa: BLE001 - cleanup reports failure rather than escaping
            route_disabled = False
        try:
            revoked = await self._revoke_clients_locked()
        except Exception:  # noqa: BLE001 - cleanup reports failure rather than escaping
            revoked = False
        return route_disabled and revoked

    def _remote_exposure_allowed(self) -> bool:
        """Production guard; only the test-only qualification subclass overrides this."""
        return REMOTE_EXPOSURE_QUALIFIED

    async def pair(self, *, remote: bool, confirmed: bool = False) -> PairingLink | None:
        async with self._mutation_slot():
            before = await self.reading()
            if (
                before.configured is not ServiceConfiguration.ENABLED
                or before.availability is not ServiceAvailability.SERVING
                or not before.identity_verified
            ):
                return None
            if remote:
                if not self._remote_exposure_allowed():
                    return None
                if not confirmed:
                    # A previous remote pairing or stored consent never replaces this
                    # call's explicit decision.
                    return None
                if before.route in {
                    RemoteRouteState.BROKEN,
                    RemoteRouteState.UNREADABLE,
                }:
                    return None
                if not await self.cleanup_ready():
                    return None
                status, output = await self._run("pair", "--remote", "--yes")
                if status == 0:
                    after = await self.reading()
                    found = _LINK.search(output)
                    if (
                        after.configured is ServiceConfiguration.ENABLED
                        and after.availability is ServiceAvailability.SERVING
                        and after.identity_verified
                        and after.route is RemoteRouteState.CONFIGURED
                        and found is not None
                    ):
                        return PairingLink(found.group(0))
                if not await self._rollback_remote_locked():
                    raise HostPairingCleanupError(
                        "the failed remote pairing attempt could not be cleaned up"
                    )
                return None
            status, output = await self._run("pair")
            if status != 0:
                return None
            after = await self.reading()
            if (
                after.configured is not ServiceConfiguration.ENABLED
                or after.availability is not ServiceAvailability.SERVING
                or not after.identity_verified
            ):
                return None
            links = _LINK.findall(output)
            if after != before or len(links) != 1 or not after.accepts_local_link(links[0]):
                return None
            return PairingLink(links[0])

    async def _disable_route_locked(self) -> bool:
        configured, route, _port, _document, _unreadable = self._settings()
        if configured is ServiceConfiguration.UNREADABLE or route is RemoteRouteState.UNREADABLE:
            return False
        if route is RemoteRouteState.NONE:
            return True
        before = await self.reading()
        if before.availability is ServiceAvailability.FOREIGN_LISTENER:
            return False
        status, _output = await self._run("service", "set", "remote", "false")
        if status != 0:
            return False
        after_settings = self._settings()
        if after_settings[0] is ServiceConfiguration.UNREADABLE:
            return False
        if after_settings[1] is not RemoteRouteState.NONE:
            return False
        if before.availability is ServiceAvailability.SERVING:
            restarted, _output = await self._run("service", "restart")
            if restarted != 0:
                return False
            after = await self.reading()
            return (
                after.route is RemoteRouteState.NONE
                and after.availability is ServiceAvailability.SERVING
                and after.identity_verified
            )
        return True

    async def disable_route(self) -> bool:
        """Disable the remote route; restart a running service so a live tunnel drops too."""
        async with self._mutation_slot():
            return await self._disable_route_locked()

    async def _revoke_clients_locked(self) -> bool:
        before = await self.reading()
        if before.configured is ServiceConfiguration.UNREADABLE:
            return False
        if before.availability in {
            ServiceAvailability.ABSENT,
            ServiceAvailability.FOREIGN_LISTENER,
            ServiceAvailability.UNREADABLE,
        }:
            return False
        if not await self.cleanup_ready():
            return False
        _configured, _route, _port, document, _unreadable = self._settings()
        old_password = document.get("password") if isinstance(document, dict) else None
        if not isinstance(old_password, str) or not old_password:
            record, _malformed = self._state_record()
            old_password = record.get("password") if isinstance(record, dict) else None
        if not isinstance(old_password, str) or not old_password:
            return False
        status, _output = await self._run("service", "unset", "password")
        if status != 0:
            return False
        after_unset = self._settings()
        if after_unset[0] is ServiceConfiguration.UNREADABLE:
            return False
        after_doc = after_unset[3] or {}
        if after_doc.get("password"):
            return False
        if before.availability is ServiceAvailability.SERVING:
            restarted, _output = await self._run("service", "restart")
            if restarted != 0:
                return False
            after = await self.reading()
            if (
                after.availability is not ServiceAvailability.SERVING
                or not after.identity_verified
                or after.identity is None
            ):
                return False
            final_doc = self._settings()[3] or {}
            new_password = final_doc.get("password")
            if not isinstance(new_password, str) or not new_password:
                return False
            if new_password == old_password:
                return False
            # The old credential must now be refused by the verified service itself.
            rejected = await self._verify_identity(
                str(after.identity.url),
                old_password,
                int(after.identity.pid or 0),
                str(after.identity.version or ""),
            )
            return rejected is _ProbeOutcome.REJECTED
        after = await self.reading()
        return after.availability is ServiceAvailability.STOPPED

    async def revoke_clients(self) -> bool:
        """Rotate the service password and verify old credentials no longer authenticate."""
        async with self._mutation_slot():
            return await self._revoke_clients_locked()


def _derive_state(
    configured: ServiceConfiguration,
    availability: ServiceAvailability,
    route: RemoteRouteState,
) -> PairingState:
    if (
        configured is ServiceConfiguration.UNREADABLE
        or availability is ServiceAvailability.UNREADABLE
        or route is RemoteRouteState.UNREADABLE
    ):
        return PairingState.UNREADABLE
    if configured is ServiceConfiguration.DISABLED:
        return PairingState.DISABLED
    if availability is ServiceAvailability.ABSENT:
        return PairingState.ABSENT
    if availability is ServiceAvailability.FOREIGN_LISTENER:
        return PairingState.FOREIGN_LISTENER
    if availability is ServiceAvailability.STOPPED:
        return PairingState.STOPPED
    if route is RemoteRouteState.BROKEN:
        return PairingState.BROKEN_ROUTE
    if availability is ServiceAvailability.SERVING:
        return PairingState.SERVING
    return PairingState.UNREADABLE


def _host_port(url: str) -> tuple[str, int] | None:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = parsed.hostname
    if host is None or host not in ("127.0.0.1", "localhost", "::1"):
        return None
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        return None
    return ("127.0.0.1" if host == "localhost" else host, port)


def _listener_sync(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=LISTENER_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is not this probe's business; refusing keeps the credential on loopback."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        return None


def _probe_identity_sync(
    url: str, password: str, expected_pid: int, expected_version: str, timeout: float
) -> _ProbeOutcome:
    address = _host_port(url)
    if address is None:
        # Never put the service password on the wire to a non-loopback address.
        return _ProbeOutcome.REJECTED
    holds = holds_listener(expected_pid, *address)
    if holds is None:
        return _ProbeOutcome.UNREACHABLE
    if not holds:
        return _ProbeOutcome.NOT_ASKED
    credential = base64.b64encode(f"opencode:{password}".encode()).decode()
    request = urllib.request.Request(
        url.rstrip("/") + "/api/info",
        headers={"Authorization": f"Basic {credential}"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as answer:
            if answer.status != 200:
                return _ProbeOutcome.REJECTED
            raw = answer.read(MAXIMUM_SETTINGS_BYTES)
    except urllib.error.HTTPError as error:
        try:
            code = int(error.code)
        except (TypeError, ValueError):
            code = 500
        return _ProbeOutcome.UNREACHABLE if code >= 500 else _ProbeOutcome.REJECTED
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return _ProbeOutcome.UNREACHABLE
    try:
        document = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return _ProbeOutcome.REJECTED
    if (
        isinstance(document, dict)
        and document.get("pid") == expected_pid
        and document.get("version") == expected_version
    ):
        return _ProbeOutcome.VERIFIED
    return _ProbeOutcome.REJECTED


def _decode_output(chunks: list[bytes]) -> str:
    return b"".join(chunks).decode("utf-8", "replace")


def _run_sync(
    argv: tuple[str, ...], timeout: float, environment: Mapping[str, str]
) -> tuple[int, str]:
    """One bounded command with an allowlisted environment and bounded captured output."""
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=dict(environment),
        )
    except FileNotFoundError:
        return 127, ""
    except OSError:
        return 126, ""
    chunks: list[bytes] = []
    kept = 0
    assert process.stdout is not None

    def drain() -> None:
        nonlocal kept
        stream = process.stdout
        if stream is None:
            return
        try:
            while True:
                block = stream.read(4096)
                if not block:
                    return
                if kept < MAXIMUM_OUTPUT_CHARACTERS:
                    take = block[: MAXIMUM_OUTPUT_CHARACTERS - kept]
                    chunks.append(take)
                    kept += len(take)
        except OSError:
            return

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    timed_out = False
    deadline = time.monotonic() + timeout
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        process.wait(timeout=1)
    reader.join(timeout=max(0.1, deadline - time.monotonic()))
    if process.stdout is not None:
        with contextlib.suppress(OSError):
            process.stdout.close()
    return (124 if timed_out else int(process.returncode or 0), _decode_output(chunks))


async def _acquire_lock(path: Path, timeout: float) -> int | None:
    """Poll from the task itself: a thread would go on to take the lock after a cancellation."""
    parent = path.parent
    descriptor: int | None = None
    try:
        if parent.is_symlink():
            return None
        if not parent.exists():
            if open_private_directory(parent) is None:
                return None
        elif not parent.is_dir():
            return None
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(descriptor)
            return None
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return descriptor
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(descriptor)
                    return None
                await asyncio.sleep(0.01)
    except asyncio.CancelledError:
        if descriptor is not None:
            os.close(descriptor)
        raise
    except OSError:
        if descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(descriptor)
        return None


def _release_lock(descriptor: int) -> None:
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
