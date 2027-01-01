"""Typed state for the Remote Control actions -- Claude's pane toggle and Codex's host one.

Two subjects, one vocabulary. Claude's Remote Control is a property of a live owned pane
(DEC-003); Codex's is a property of the shared app-server daemon this machine runs, so it has
no session to hang off. Both render the same `RemoteControlState`, which is why the host
snapshot *derives* its state from the daemon's connection rather than carrying an
independent one: a surface that can already say "on / off / unknown" needs no second word
for the same fact (DEC-007).
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class RemoteControlState(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    UNKNOWN = "unknown"


class RemoteControlDefault(StrEnum):
    """Whether a provider's sessions should start with Remote Control on, for this machine.

    A sibling of `RemoteControlState` and deliberately not the same type, because the two
    answer different questions. `RemoteControlState` is *what is true of this pane or this
    daemon right now*, read by capturing or probing. This is *what the owner has asked for
    next time*, read from the provider's own settings file -- a stored intention, which is
    why it has a member `RemoteControlState` has no room for.

    That member is `PROVIDER_DEFAULT`, and it is a real third state rather than a missing
    value. Claude resolves an unset `remoteControlAtStartup` against an account-level default
    served remotely, and on this owner's account that default is **on**: measured twice, no
    flag and no keys (`docs/acceptance-2026-09-11-surface-refresh.md` section 8). So the three
    states are genuinely distinct outcomes --

    - `ON` -- every session starts connected, because the owner said so;
    - `OFF` -- none does, because the owner said so;
    - `PROVIDER_DEFAULT` -- whatever the provider decides, which this project does not know
      and must not claim to.

    Collapsing the third into `OFF` is the specific error this type exists to prevent: it
    would render *off* over a pane that is connected, which is the direction of wrongness
    DEC-003's fail-closed rule is about -- the one an owner acts on by not acting.
    """

    ON = "on"
    OFF = "off"
    PROVIDER_DEFAULT = "provider_default"


class HostConnection(StrEnum):
    """What the Codex app-server daemon reports about its remote-control enrollment.

    `DAEMON_ABSENT` is this project's own member, not the daemon's: `codex app-server daemon
    version` answers with a connect failure when nothing is listening, and that is a fact
    about the host worth rendering rather than an error worth raising.
    """

    DAEMON_ABSENT = "daemon_absent"
    """Nothing is listening on the daemon's control socket.

    Deliberately NOT read as "off". Codex persists the enrollment preference in its own
    state database -- the CLI's own wording for the daemon-scoped enable is that it takes
    effect *for future starts* -- so a host whose flag is on but whose daemon happens to be
    down is one daemon start away from being reachable by the phone again. Rendering that
    "off" would tell the owner this machine is not remote-controllable when the only true
    statement is
    that it is not remote-controllable *right now*, and "off" is the direction of wrongness
    that matters: it is the one an owner acts on by not acting."""
    DISABLED = "disabled"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    ERRORED = "errored"
    """The daemon answered, and what it said was that its own connection is broken.

    Its words are "remote control is enabled on <name> but the connection is errored" --
    enrollment ON, socket down. Not to be confused with UNREACHABLE below, which is this
    project failing to have the conversation at all."""

    UNREACHABLE = "unreachable"
    """This project could not talk to `codex`, so it has no reading to report.

    A distinct member because collapsing it into ERRORED told the owner something specific
    and false. On a host where `codex` is not installed, every path -- the proxy RPC and the
    probe that would otherwise answer DAEMON_ABSENT -- fails the same way, and the surface
    rendered "errored", whose documented meaning is a fact the daemon stated. The owner could
    press the toggle forever and never be told the reason was that the binary is missing.

    Kept separate from DAEMON_ABSENT too: that one is a *successful* conversation with a
    definite answer ("nothing is listening on the socket"), and this one is no conversation."""


#: The one derivation, in the domain because the adapter, the application policy and both
#: surfaces must agree on it and none of them may import another (DEC-001). CONNECTING is
#: ACTIVE because the enable has already taken and only the websocket is still settling;
#: DAEMON_ABSENT is UNKNOWN because the persisted preference outlives the process that
#: serves it, so a stopped daemon says nothing about whether this host is enrolled;
#: ERRORED is UNKNOWN because the daemon reports enrollment ON with a broken connection --
#: its own words are "remote control is enabled ... but the connection is errored" -- so
#: neither "on" nor "off" is honest, which is exactly what the third word is for. (An earlier
#: version of this comment said the daemon "declined to say". It does not; it says something
#: that does not fit two words.)
_DERIVED_STATE: dict[HostConnection, RemoteControlState] = {
    HostConnection.CONNECTED: RemoteControlState.ACTIVE,
    HostConnection.CONNECTING: RemoteControlState.ACTIVE,
    HostConnection.DISABLED: RemoteControlState.INACTIVE,
    HostConnection.DAEMON_ABSENT: RemoteControlState.UNKNOWN,
    HostConnection.ERRORED: RemoteControlState.UNKNOWN,
    HostConnection.UNREACHABLE: RemoteControlState.UNKNOWN,
}


@dataclass(frozen=True, slots=True)
class HostRemoteControlStatus:
    """One reading of this host's Remote Control, as the provider's daemon reported it.

    `server_name` is the daemon's name for this machine -- the string the phone shows, and a
    string this project did not decode, so every surface passes it through the presentation
    boundary encoder before rendering it (DEC-014).

    `reason` is why there is no answer, where the provider's vertical can say, in this project's
    words and never the program's, for a surface to draw in place of the reading's explanation.
    """

    state: RemoteControlState
    connection: HostConnection
    server_name: str | None
    reason: str | None = None
    age_seconds: float | None = None
    """How long before the answer was taken this reading was last observed, where a provider
    reads a panel only on demand and serves that last reading between presses."""
    note: str | None = None
    """A provider-supplied fact about how a reading was obtained or what it means, in this
    project's words, shown beside the reading without changing the state it reports."""

    def __post_init__(self) -> None:
        derived = _DERIVED_STATE.get(self.connection)
        if derived is None:
            # This project runs no type checker, so a plain string or a typo reaches here as
            # a value rather than as a diagnostic. Answering in the domain's own vocabulary
            # keeps a caller's `except ValueError` from being silently bypassed by a KeyError.
            raise ValueError(
                f"{self.connection!r} is not a connection this project knows -- "
                f"one of {[member.value for member in HostConnection]}"
            )
        if self.state is not derived:
            raise ValueError(
                f"{self.connection} derives {derived}, not {self.state} -- a status whose "
                "state contradicts its connection would render one word while meaning "
                "another"
            )

    @classmethod
    def observed(
        cls,
        connection: HostConnection,
        *,
        server_name: str | None,
        reason: str | None = None,
        note: str | None = None,
    ) -> "HostRemoteControlStatus":
        """The snapshot for a connection the daemon reported, with its state derived."""
        return cls(
            state=_DERIVED_STATE[connection],
            connection=connection,
            server_name=server_name,
            reason=reason,
            note=note,
        )


@dataclass(frozen=True, slots=True)
class PairingRequest:
    """A phone that asks to control this computer, as the agent's own screen showed it.

    `key` names this one look at it and carries nothing of it, so a button may hold it. `code` is
    what the phone shows too: for the owner to compare, once, and in no store, log or `repr`.
    """

    key: str
    device: str
    code: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PairingLook:
    """The phones that ask now. `problem` is why some or all could not be read, in our words."""

    requests: tuple[PairingRequest, ...] = ()
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class PairingAnswer:
    """What became of one approval or refusal of `device`. `why` is set where it was not read back
    as done."""

    done: bool
    why: str | None = None
    device: str = ""


@dataclass(frozen=True, slots=True, repr=False)
class PairingCode:
    """A short-lived manual pairing code, rendered once and never stored (DEC-013).

    The type refuses to print itself. A `repr` is not a rendering decision anyone makes on
    purpose -- it arrives through a log record, an f-string in an exception, a debugger dump
    -- so the redaction lives on the value rather than in the discipline of every caller.
    Reading the secret takes asking for `.code`, which is one grep away from every site that
    does it.
    """

    code: str
    expires_at: datetime

    def __post_init__(self) -> None:
        if not self.code:
            raise ValueError("a pairing code with no value pairs nothing")

    def __repr__(self) -> str:
        return f"PairingCode(code=<redacted>, expires_at={self.expires_at!r})"

    def __str__(self) -> str:
        return self.__repr__()
