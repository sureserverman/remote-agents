"""Check each new agent version's screens, and tell the owner when remote-agents can't read them.

Codex 0.174 changed its screen on 2026-12-04 and every message to it was refused until the owner
tried the bot. This pass finds that on the day it happens: it reads each agent's version, and
for a (agent, agent version, remote-agents version) it has not seen, runs one screen check
(`ports.screen_check`). A FAIL is checked once more at once, so a slow start is not news; a
confirmed FAIL is offered to the notifier on every pass, which tells the owner once, naming the
agent and version, and a later PASS for that agent removes the message. A NOT_CHECKED learned
nothing about the screen and is tried again next pass. It reports and never gates (DEC-002): no
launch waits on it and no agent is marked unavailable by it.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.ports.provider_descriptor import ProviderDescriptor
from remote_agents.ports.screen_check import (
    NO_COMPOSER,
    NO_RECIPE,
    NOT_ON_THIS_PLATFORM,
    STOPPED,
    InstalledAgent,
    ScreenChecker,
    ScreenCheckLedger,
    ScreenCheckOutcome,
    ScreenCheckRecord,
)

_LOG = logging.getLogger(__name__)

#: `not checked` answers no rerun can change while the agent and this service keep their
#: versions: the descriptor's own declaration, or the platform. Started again only when a
#: version changes.
SETTLED = frozenset({NO_RECIPE, NOT_ON_THIS_PLATFORM, NO_COMPOSER})

#: How long any other `not checked` (a tmux that failed, a folder not made) waits before the
#: hourly pass starts an agent for it again. A check stopped with the service runs at the next
#: start.
NOT_CHECKED_RETRY = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class ScreenCheckAlert:
    """One agent version whose screens remote-agents could not read."""

    profile: str
    name: str
    version: str
    own_version: str
    captures: Path | None
    step: str | None = None
    """The step that did not read (`open`, `idle`, `draft`, ...), as the check named it."""


#: Why a profile whose alias may run several programs was not checked this pass.
UNTOLD = "the program its alias runs could not be told from its `--version`"


def installed_screens(
    descriptor: ProviderDescriptor, agent: InstalledAgent
) -> tuple[ProviderDescriptor | None, str | None]:
    """The screens to check the installed alias with, or None and why it is not checked.

    A profile with one program is its own descriptor. One whose vertical declares several
    (BL-154) is told apart by the patterns each declares for its `--version` line: the program
    that matches is checked with its own screens and recipe, and its own one with no recipe is
    `needs a login`, as before. A line no pattern matches is never guessed (BL-155)."""
    programs = descriptor.programs
    if programs is None:
        return descriptor, None
    line = agent.version_line.strip()
    for program in programs.others:
        if program.version_line is not None and re.match(program.version_line, line):
            return program.screens, None
    if programs.own_version_line is not None and re.match(programs.own_version_line, line):
        if descriptor.screen_check is None:
            return None, NO_RECIPE
        return descriptor, None
    return None, UNTOLD


def screen_check_notice(alert: ScreenCheckAlert) -> str:
    """The owner's message, plain text: the sender escapes it once (DEC-014)."""
    text = (
        f"⚠ {alert.name} {alert.version} changed its screen. remote-agents {alert.own_version} "
        f"can't read it, so messages to {alert.name} sessions will be refused until "
        "remote-agents is updated."
    )
    if alert.step is not None:
        text += f" It failed at the {alert.step} step."
    if alert.captures is not None:
        text += f" Screens saved in {alert.captures}."
    return text


class ScreenCheckPass:
    """One pass over the agents; the service runs it soon after start and then hourly."""

    def __init__(
        self,
        *,
        descriptors: tuple[ProviderDescriptor, ...],
        installed: Callable[[], Mapping[str, InstalledAgent]],
        checker: ScreenChecker,
        ledger: ScreenCheckLedger,
        own_version: str,
        notify: Callable[[ScreenCheckAlert], Awaitable[None]],
        resolve: Callable[[str], Awaitable[None]],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._descriptors = descriptors
        self._installed = installed
        self._checker = checker
        self._ledger = ledger
        self._own_version = own_version
        self._notify = notify
        self._resolve = resolve
        self._now = now
        #: One check at a time, even if two passes overlap.
        self._running = asyncio.Lock()

    def cancel(self) -> None:
        """The service is stopping: end a check running in its thread at its next poll."""
        self._checker.cancel()

    async def run_once(self) -> None:
        async with self._running:
            installed = await asyncio.to_thread(self._installed)
            for descriptor in self._descriptors:
                profile = str(descriptor.profile_id)
                agent = installed.get(profile)
                if agent is None:
                    continue
                try:
                    screens, unchecked = installed_screens(descriptor, agent)
                    if unchecked is not None:
                        await self._record_unchecked(descriptor, profile, agent, unchecked)
                        continue
                    if screens is None or screens.screen_check is None:
                        continue
                    # The program's own name, only where the alias may run more than one.
                    named = None if descriptor.programs is None else screens.name
                    await self._check(screens, profile, agent, named)
                except Exception:
                    # One agent, logged; the next is still checked, and this one is tried
                    # again next pass because nothing was recorded for it.
                    _LOG.exception("the screen check of %s %s failed", profile, agent.version)

    async def _check(
        self,
        descriptor: ProviderDescriptor,
        profile: str,
        agent: InstalledAgent,
        named: str | None = None,
    ) -> None:
        last = (await asyncio.to_thread(self._ledger.read)).get(profile)
        if (
            last is not None
            and last.agent_version == agent.version
            and last.remote_agents_version == self._own_version
            and last.outcome is ScreenCheckOutcome.NOT_CHECKED
            and not self._worth_another_check(last)
        ):
            return
        if (
            last is not None
            and last.agent_version == agent.version
            and last.remote_agents_version == self._own_version
            and last.outcome is not ScreenCheckOutcome.NOT_CHECKED
        ):
            if last.outcome is ScreenCheckOutcome.FAIL:
                # Offered again each pass: the notifier tells once, and a notice a restart lost
                # before it was sent is sent now.
                captures = None if last.captures is None else Path(last.captures)
                await self._notify(self._alert(descriptor, agent, captures, last.step))
            elif last.outcome is ScreenCheckOutcome.PASS:
                # Resolved again each pass, for the same reason: a restart between the passing
                # check and its notice's removal would otherwise leave the notice standing. A
                # notice already gone is not touched twice.
                await self._resolve(profile)
            return
        result = await asyncio.to_thread(
            self._checker.check, descriptor, agent.executable, agent.version
        )
        if result.outcome is ScreenCheckOutcome.FAIL:
            _LOG.info("screen check of %s %s failed; checking once more", profile, agent.version)
            result = await asyncio.to_thread(
                self._checker.check, descriptor, agent.executable, agent.version
            )
        record = ScreenCheckRecord(
            profile=profile,
            agent_version=agent.version,
            remote_agents_version=self._own_version,
            outcome=result.outcome,
            checked_at=self._now(),
            reason=result.reason,
            step=result.step,
            captures=None if result.captures is None else str(result.captures),
            agent_name=named,
        )
        await asyncio.to_thread(self._ledger.write, record)
        _LOG.info(
            "screen check of %s %s: %s%s",
            profile,
            agent.version,
            result.outcome.value,
            "" if result.reason is None else f" ({result.step}: {result.reason})",
        )
        if result.outcome is ScreenCheckOutcome.FAIL:
            await self._notify(self._alert(descriptor, agent, result.captures, result.step))
        elif result.outcome is ScreenCheckOutcome.PASS:
            await self._resolve(profile)

    def _worth_another_check(self, last: ScreenCheckRecord) -> bool:
        """Whether a `not checked` at the same versions may start an agent again now."""
        if last.reason in SETTLED:
            return False
        if last.reason == STOPPED:
            return True
        return self._now() - last.checked_at >= NOT_CHECKED_RETRY

    async def _record_unchecked(
        self, descriptor: ProviderDescriptor, profile: str, agent: InstalledAgent, reason: str
    ) -> None:
        """A profile whose alias may run several programs, and runs one with no check (or one
        that cannot be told): recorded NOT_CHECKED, so `doctor` says why, never a failure.

        A notice standing for the program it ran before is retracted, once: the program that
        could not be read is no longer what the alias runs."""
        last = (await asyncio.to_thread(self._ledger.read)).get(profile)
        record = ScreenCheckRecord(
            profile=profile,
            agent_version=agent.version,
            remote_agents_version=self._own_version,
            outcome=ScreenCheckOutcome.NOT_CHECKED,
            checked_at=self._now(),
            reason=reason,
            agent_name=None,
        )
        await asyncio.to_thread(self._ledger.write, record)
        if last is not None and last.outcome is ScreenCheckOutcome.FAIL:
            await self._resolve(profile)

    def _alert(
        self,
        descriptor: ProviderDescriptor,
        agent: InstalledAgent,
        captures: Path | None,
        step: str | None,
    ) -> ScreenCheckAlert:
        return ScreenCheckAlert(
            str(descriptor.profile_id),
            descriptor.name,
            agent.version,
            self._own_version,
            captures,
            step,
        )
