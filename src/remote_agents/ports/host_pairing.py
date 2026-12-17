"""OpenCode's host-level pairing: verified service state, route, and reversible operations.

The host subject is the machine-wide OpenCode background service. Three facts are read
independently, because they can disagree and an owner acts on each differently:

* **Configured state** -- whether the operator's own settings declare the service disabled.
  A disabled configuration outranks a status line and a Start must never override it.
* **Availability** -- whether a *verified* service process is serving, stopped, absent, or
  whether a foreign listener occupies the fixed address, or the answer cannot be read.
* **Remote route** -- whether the settings carry a valid route value. A remote object alone
  proves no route: an empty or malformed object is broken, not configured.

The overall `PairingState` is the surface vocabulary derived from those facts; the fields
remain present so a surface can state the independent facts precisely (DEC-071, DEC-084,
DEC-092). The port carries no owner wording -- surfaces state the impact in their own words
(DEC-043).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol
from urllib.parse import urlsplit


class PairingState(Enum):
    """What the host's OpenCode pairing looks like as one reading."""

    SERVING = "serving"
    """The verified service is up and answering; a local link can be minted now."""
    STOPPED = "stopped"
    """Configured enabled, not running: nothing is served and no phone can reach this host."""
    DISABLED = "disabled"
    """The operator's settings declare the shared service off; Start must not override it."""
    ABSENT = "absent"
    """The OpenCode executable or service installation is absent on this host."""
    FOREIGN_LISTENER = "foreign_listener"
    """Something not this host's verified service occupies the fixed listener."""
    BROKEN_ROUTE = "broken_route"
    """The service is readable, but the stored remote route is malformed or incomplete."""
    UNREADABLE = "unreadable"
    """Settings, status, identity or probe could not be read; never reported as "off"."""


class ServiceConfiguration(Enum):
    """The configured enabled state from the operator's settings file."""

    ENABLED = "enabled"
    DISABLED = "disabled"
    UNREADABLE = "unreadable"


class ServiceAvailability(Enum):
    """What the host's service listener actually is, independently of configuration."""

    SERVING = "serving"
    """A verified service identity answered its health probe."""
    STOPPED = "stopped"
    """The service is not running and nothing else is listening on its address."""
    ABSENT = "absent"
    """The executable or service installation is absent."""
    FOREIGN_LISTENER = "foreign_listener"
    """The address is occupied or answers as something other than the recorded service."""
    UNREADABLE = "unreadable"
    """The status command failed, timed out, or answered in a shape this project rejects."""


class RemoteRouteState(Enum):
    """What the stored remote-access route says, independent of service availability."""

    NONE = "none"
    """No remote route is configured."""
    CONFIGURED = "configured"
    """A non-empty route value is stored; this states configuration, not live reachability."""
    BROKEN = "broken"
    """A remote object exists but carries no valid route; a remote object alone is not a route."""
    UNREADABLE = "unreadable"
    """The settings file could not be read or parsed."""


#: Internet exposure is held until the separately authorized OD-11 disposable-host check qualifies
#: it and the security review signs it off. Local pairing and revocation stay available.
REMOTE_EXPOSURE_QUALIFIED = False


class PairingFailure(Enum):
    """A structured reason a proposed or attempted pairing transition did not happen."""

    NOT_CONFIRMED = "not_confirmed"
    STALE_STATE = "stale_state"
    DISABLED_CONFIGURATION = "disabled_configuration"
    UNREADABLE_STATE = "unreadable_state"
    SERVICE_NOT_SERVING = "service_not_serving"
    FOREIGN_LISTENER = "foreign_listener"
    ROUTE_NOT_VALID = "route_not_valid"
    CLEANUP_UNVERIFIED = "cleanup_unverified"
    CLEANUP_FAILED = "cleanup_failed"
    EXPOSURE_HELD = "exposure_held"
    ALREADY_IN_STATE = "already_in_state"
    LOCK_UNAVAILABLE = "lock_unavailable"
    MUTATION_FAILED = "mutation_failed"
    SESSIONS_IN_USE = "sessions_in_use"
    """Managed sessions run on the service: a stop would cut them off, and not even hold."""


@dataclass(frozen=True, slots=True)
class ServiceIdentity:
    """The recorded identity a service process must prove before it is trusted.

    Contains no credential: the record's password is read for the health probe and never
    placed here, logged, or returned to a surface.
    """

    verified: bool = False
    service_id: str | None = None
    version: str | None = None
    pid: int | None = None
    url: str | None = None


@dataclass(frozen=True, slots=True)
class PairingReading:
    """One reading of the host pairing, with the independent facts retained.

    The first two fields keep the original positional shape so existing surfaces and test
    doubles remain valid; new decisions use `configured`, `availability`, `route` and
    `identity`.
    """

    state: PairingState
    remote_route: bool
    """Legacy boolean: True only for a valid configured route, never for an empty object."""
    configured: ServiceConfiguration = ServiceConfiguration.ENABLED
    availability: ServiceAvailability = ServiceAvailability.UNREADABLE
    route: RemoteRouteState = RemoteRouteState.NONE
    identity: ServiceIdentity | None = None

    @property
    def identity_verified(self) -> bool:
        """Whether a recorded service identity answered and matched its own record."""
        return self.identity is not None and self.identity.verified

    def accepts_local_link(self, url: str) -> bool:
        """Accept one connect token on the same verified loopback origin only."""
        if not self.identity_verified or not self.identity or not self.identity.url:
            return False
        origin = self.identity.url.rstrip("/")
        if not re.fullmatch(r"https?://(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]+)?", origin):
            return False
        try:
            if urlsplit(origin).port == 0:
                return False
        except ValueError:
            return False
        prefix = origin + "/auth/connect/"
        if not url.startswith(prefix):
            return False
        token = url[len(prefix) :]
        return token not in (".", "..") and re.fullmatch(r"[A-Za-z0-9._~-]+", token) is not None


class HostPairingCleanupError(Exception):
    """A remote pairing attempt failed and its cleanup could not be verified."""


class HostPairingLockError(Exception):
    """The cross-process host-pairing mutation lock could not be acquired."""


@dataclass(frozen=True, slots=True)
class PairingLink:
    """A one-time link. It expires by the provider's own rule and is shown once."""

    url: str = field(repr=False)
    """The link itself: a credential. `repr=False`, so no log line or traceback carries it."""


class HostPairing(Protocol):
    """One provider's host-level pairing, read and changed by the surface that shows it.

    Mutations are serialized across processes by the adapter. Every remote exposure requires
    a fresh `confirmed=True` on that call -- a previous remote pairing or a stored consent
    flag never stands in for the owner's current decision. `pair` answers None when the
    service or route is not valid, when an attempted remote route could not be verified, or
    when cleanup cannot be verified; it never returns a hollow credential.
    """

    async def reading(self) -> PairingReading:
        """What the host pairing is doing now, from its own settings, record and probe."""
        ...

    async def enable(self) -> bool:
        """Start the shared service, refusing to override a disabled configuration.

        True only when a re-read verifies a serving identity; a process that fails to answer
        or a status command that claims success without that proof answers False.
        """
        ...

    async def disable(self) -> bool:
        """Stop the shared service and answer whether a re-read verifies it is down.

        Stopping the process is not revocation of credentials already granted.
        """
        ...

    async def pair(self, *, remote: bool, confirmed: bool = False) -> PairingLink | None:
        """Mint a one-time link once, or None when pairing must be refused.

        Local pairing needs a verified serving service. Remote pairing additionally requires
        this call's fresh explicit confirmation, a valid/creatable route and a verified
        cleanup path; no credential is issued when cleanup cannot be verified.
        """
        ...

    async def cleanup_ready(self) -> bool:
        """Whether the provider-specific revocation procedure can be verified from here."""
        ...

    async def disable_route(self) -> bool:
        """Remove the provider's remote route and verify it is gone; does not stop service."""
        ...

    async def revoke_clients(self) -> bool:
        """Invalidate granted client access and verify the credential changed.

        Distinct from stopping the process (which leaves granted tokens valid) and from
        disabling the remote route (which removes exposure but not already issued access).
        """
        ...
