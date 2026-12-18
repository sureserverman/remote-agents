"""Cursor's limits, read only when the owner's switch says so -- consulted per read.

`CursorUsageApiReader` reads the Cursor CLI's login and calls Cursor's server, which DEC-061
and DEC-087 make opt-in. This router is what the descriptor registers as Cursor's `usage`
capability when a switch is wired (DEC-070 -- one package, one descriptor field), and it asks
the switch on every account read, so the owner flipping `limits.cursor_limits_source` needs no
restart.

The switch is a callable the composition root hands in (DEC-046): an adapter may not import
`remote_agents.config`. Only the one literal below reaches the API. Every other answer -- a
callable that raises, an empty string, a word this build does not know -- is off, and off
makes no call and opens no file.

Off answers `NOT_REPORTED` with `LimitsNote.OFF`. Cursor still publishes nothing this project
may read without the owner's say, which is `NOT_REPORTED`; the note says a switch would change
that, which the bare answer from `CursorUsageReader` never claims.

A session's usage is not a question the switch bears on: `read` goes to the constant reader.

**After the channel switch, the Cursor API first and then Grok (OD-1, owner 2026-12-08).**
Once `cursor-agent` runs Grok Build nothing renews the Cursor CLI's login, so the API reading
lapses at that login's expiry. With the switch on, an API answer that says the login is
unusable (`LimitsNote.SIGN_IN`) is handed to the `fallback`: `GrokUsageReader`, which asks
Grok's own CLI with Grok's own login. It answers `None` when the alias does not run Grok, and
then the Cursor answer stands, whose "sign in" is the right advice before the switch. Any
other API fault -- the network, a body -- is not the login lapsing and falls back to nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    LimitsNote,
    UsageQuery,
)
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

#: The switch value that routes to the usage API; every other value is off. Spelled here
#: rather than imported from `config` because an adapter may not import that module; that it
#: is a member of the config's closed set is pinned by
#: `test_the_selector_literal_for_cursor_limits_source_is_in_the_closed_set`.
USAGE_API = "usage-api"

#: Cursor's limits switch as both Settings screens draw it (ARCH-10, DEC-122). Named for the
#: provider and not "source": Cursor has one place its limits can be read from, so the choice is
#: whether to read at all. Off is the default, so its label is the short one; the on label says
#: the two things the row cannot show afterwards. Turning it on asks first, naming the outbound
#: call and the local login token, because on is the one state that does something outside this
#: machine with a credential this project does not own. Turning it off asks nothing.
LIMITS_SOURCE = LimitsSourceSpec(
    title="Cursor limits",
    labels={
        "off": "off",
        USAGE_API: "on (reads your Cursor login, calls Cursor)",
    },
    cycle=("off", USAGE_API),
    config_key="cursor_limits_source",
    default="off",
    confirm_value=USAGE_API,
    confirm_question=(
        "Turn on Cursor limits?\n"
        "This service will read the login token the Cursor CLI keeps on this machine and send it "
        "to Cursor's server to ask for your usage, at most once a minute from each surface. "
        "It never changes or refreshes that token. Once that login is unusable, it runs "
        "`cursor-agent --version`, and if that is Grok, `cursor-agent usage --json`, which uses "
        "and may renew Grok's own login. "
        "Nothing is read or sent while this is off."
    ),
    confirm_label="Yes, turn on Cursor limits",
)


class LimitsReader(Protocol):
    def limits(self) -> AgentLimits: ...


class FallbackReader(Protocol):
    def limits(self) -> AgentLimits | None: ...


class SessionReader(Protocol):
    def read(self, query: UsageQuery) -> AgentUsage | None: ...


class CursorLimitsSource:
    """Route the account read by the switch; hand the session read to the constant reader."""

    profiles = frozenset({ProfileId("cursor-agent")})

    limits_profile = ProfileId("cursor-agent")

    def __init__(
        self,
        read_switch: Callable[[], str],
        api_reader: LimitsReader,
        session_reader: SessionReader,
        *,
        fallback: FallbackReader | None = None,
    ) -> None:
        self._read_switch = read_switch
        self._api = api_reader
        self._sessions = session_reader
        self._fallback = fallback

    def read(self, query: UsageQuery) -> AgentUsage | None:
        return self._sessions.read(query)

    def limits(self) -> AgentLimits:
        try:
            chosen = self._read_switch()
        except Exception:  # noqa: BLE001 -- a switch that cannot be read is off, never a screen down
            chosen = None
        if isinstance(chosen, str) and chosen == USAGE_API:
            answer = self._api.limits()
            if self._fallback is None or answer.note is not LimitsNote.SIGN_IN:
                return answer
            second = self._fallback.limits()
            return answer if second is None else second
        return AgentLimits(
            self.limits_profile, absence=LimitsAbsence.NOT_REPORTED, note=LimitsNote.OFF
        )
