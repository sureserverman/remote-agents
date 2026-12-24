"""Antigravity's account limits, asked of its own program: `agy usage --json` (DEC-061, DEC-167).

It answers in about three seconds, spends nothing and names no account
(`docs/acceptance-agy-files.md` § Usage rows). The program uses its own login with its own
server; this project reads no credential and sends nothing itself. Only `limits_source.py` asks
this reader, and only while the owner's switch is on.

`--log-file /dev/null`, because each run otherwise leaves a log of 15 KB in Antigravity's own
folder; `--no-server`, as every launch of it here. The program is run from `/` with stdin closed
and a plain environment, within ten seconds.

**Only the measured answer is a reading**: groups of models with weekly limits. One group was
measured; of several in that same shape the most spent is shown, and the stamp names it. Any other
shape or a failed run is `UNREADABLE`, never an invented window, and `limits` never raises. A
program with no login also carries `LimitsNote.SIGN_IN`. The figures are shown and start or lift
no limit stop, so the reading is not `live` (DEC-118).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from remote_agents.adapters.agents.executables import resolve_profile_executable
from remote_agents.adapters.agents.usage_command import (
    MAX_OUTPUT_BYTES,
    AskedAside,
    Runner,
    plain_environment,
    run_bounded,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import (
    AgentLimits,
    AgentUsage,
    LimitsAbsence,
    LimitsNote,
    UsageQuery,
    UsageWindow,
)
from remote_agents.ports.agent_usage_support import _instant, _loads, _window

PROFILE = ProfileId("agy")

_ARGUMENTS = ("--no-server", "--log-file", "/dev/null", "usage", "--json")

_USAGE_SECONDS = 10.0

#: The sentence a program with no login prints, with exit status 1.
_SIGNED_OUT = b"Please sign in"

#: Antigravity's names for a limit's length and the label this project renders.
_WINDOWS = {"weekly": "week"}

_STAMP = "agy usage"

#: Of a group's name in the stamp.
_LONGEST_NAME = 40


class _NotTheMeasuredAnswer(Exception):
    pass


class AgyUsageReader:
    """Ask Antigravity's program what is left of the account's limits."""

    profiles = frozenset({PROFILE})

    limits_profile = PROFILE

    def __init__(
        self,
        *,
        home: Path | None = None,
        locate: Callable[[], str | None] | None = None,
        run: Runner | None = None,
        now: object = None,
    ) -> None:
        self._home = home if home is not None else Path.home()
        self._locate = locate if locate is not None else self._launched
        self._run = run if run is not None else run_bounded
        self._now = now
        self._asked: AskedAside[AgentLimits] = AskedAside(self._ask, name="agy-usage", now=now)

    def read(self, query: UsageQuery) -> AgentUsage:  # noqa: ARG002 - the answer is constant
        """Nothing: a running session draws its context on its screen (`context.py`)."""
        return AgentUsage()

    def limits(self) -> AgentLimits:
        # Not answered yet is no failure.
        late = AgentLimits(PROFILE, absence=LimitsAbsence.NO_READING, stale_source=_STAMP)
        return self._asked.answer(late=late)

    def _launched(self) -> str | None:
        found = resolve_profile_executable("agy", self._home)
        return str(found) if found is not None else None

    def _ask(self, asked_at: datetime) -> AgentLimits:
        try:
            program = self._locate()
            if program is None:
                return _unreadable()
            code, out, err = self._run(
                (program, *_ARGUMENTS), _USAGE_SECONDS, plain_environment(self._home)
            )
            if code != 0:
                signed_out = _SIGNED_OUT in out or _SIGNED_OUT in err
                return _unreadable(LimitsNote.SIGN_IN if signed_out else None)
            if len(out) > MAX_OUTPUT_BYTES:
                return _unreadable()
            windows, stamp = _windows(_loads(out), self._now)
        except Exception:  # noqa: BLE001 -- a reader never takes a screen down
            return _unreadable()
        if not windows:
            return AgentLimits(PROFILE, absence=LimitsAbsence.NO_READING, stale_source=_STAMP)
        return AgentLimits(PROFILE, windows, observed_at=asked_at, stale_source=stamp)


def _unreadable(note: LimitsNote | None = None) -> AgentLimits:
    return AgentLimits(PROFILE, absence=LimitsAbsence.UNREADABLE, stale_source=_STAMP, note=note)


def _windows(document: object, now: object) -> tuple[tuple[UsageWindow, ...], str]:
    """Each limit of the most spent group as its share spent and its reset, and where it was read;
    one whose reset has passed is dropped.

    `remaining_fraction` is what is left, from 0 to 1. A reset that cannot be read keeps the
    figure without a countdown.
    """
    if not isinstance(document, dict) or document.get("status") != "SUCCESS":
        raise _NotTheMeasuredAnswer
    groups = document["command"]["data"]["groups"]
    if not isinstance(groups, list) or not groups:
        raise _NotTheMeasuredAnswer
    read = [_group(group, now) for group in groups]
    if len(read) == 1:
        return read[0], _STAMP
    spent = [max((window.used_percent for window in windows), default=-1.0) for windows in read]
    most = spent.index(max(spent))
    name = "".join(sign for sign in str(groups[most]["name"]) if sign.isprintable())
    return read[most], f"{_STAMP}, {name[:_LONGEST_NAME]}"


def _group(group: dict, now: object) -> tuple[UsageWindow, ...]:
    windows: dict[str, UsageWindow | None] = {}
    if not group["buckets"]:
        raise _NotTheMeasuredAnswer
    for bucket in group["buckets"]:
        label, left = _WINDOWS[bucket["window"]], bucket["remaining_fraction"]
        if label in windows or isinstance(left, bool) or not 0 <= left <= 1:
            raise _NotTheMeasuredAnswer
        spent = round((1 - left) * 100, 4)
        windows[label] = _window(label, spent, _instant(bucket.get("reset_time")), now=now)
    return tuple(window for window in windows.values() if window is not None)
