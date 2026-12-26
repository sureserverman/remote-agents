"""The config-backed settings ports: `ConfigChoiceSetting` for every limits switch a vertical
declares (ARCH-10), and the launch, resume, early-reset and rollover settings beside it, each
over `config`'s readers and its writers.

**Why this is in `composition/` and not beside each provider's adapters.** The obvious home for
a limits switch is its vertical, next to the reader router that consults it on every account
read -- and a vertical may not import `remote_agents.config`, which is where both the reader
and the writer live. `check_imports.py` enforces it: only the two *driver*
adapters (`telegram`, `tui`) may reach the package root, and `agents` is not one of them.
Sub-plan 01 met the same wall on the read side and answered it the same way, by handing the
adapter a switch built from the root (`limits_switch_from_config`) rather than letting the
package open a file. This is that answer for the write side, given a name and a shape.

So the rule it observes is DEC-015's, not a workaround of it: composition is where a file path
and an adapter are allowed to meet, and the `composition` package is an enumerated member of
the closed set that may do it.

**A refused write is a log line, which is the port's contract and not a courtesy.** A read of a file
that cannot be read raises, and the row says so, where it would otherwise state a default nobody
chose. Where the read answers that default all the same, the write raises (`_raise_if_unreadable`).
`write_limits_key` refuses in more shapes than any other writer in this project -- a file that
does not parse, a missing `[limits]` table, a value outside the closed set, a file changed since
it was read, a `[limits]` value whose continuation lines cannot be re-scanned -- and every one of
those is something an owner can produce by hand-editing their own config. None of them may reach a
screen as a traceback. The Settings row finds out the same way it finds out about a refused Claude
write: it reads back, and its intention is not there.

**Both verbs go through `asyncio.to_thread`.** The read is a small parse, but the write is a
read, a re-parse of its own output, an fsync and a rename, and neither surface may block its
event loop on the disk during a keypress -- the same rule `Backend.limits` observes for the
directory sweep behind it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from functools import partial
from pathlib import Path
from typing import Concatenate

from remote_agents.config import (
    ConfigError,
    permission_key,
    read_auto_rollover,
    read_early_reset_notice,
    read_limits_choice,
    read_permission_default,
    read_resume_after_limit,
    read_resume_interrupted,
    read_start_connected,
    require_readable,
    write_config_key,
    write_limits_key,
)
from remote_agents.domain.models import ProfileId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.domain.remote_control import RemoteControlDefault
from remote_agents.ports.provider_descriptor import LimitsSourceSpec

_LOG = logging.getLogger(__name__)


class ConfigPermissionSetting:
    """Each agent's launch default through the existing atomic config writer."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self, profile_id: ProfileId) -> PermissionPreset:
        return PermissionPreset(
            await asyncio.to_thread(read_permission_default, self._path, str(profile_id))
        )

    async def write(self, profile_id: ProfileId, value: PermissionPreset) -> None:
        table, key = permission_key(str(profile_id))
        await asyncio.to_thread(write_config_key, self._path, table, key, value.value)


def _stated[**P, T](
    path: Path, read: Callable[Concatenate[Path, P], T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """What the file says, or `ConfigError` where it cannot be read: no default is stated for it."""
    require_readable(path)
    return read(path, *args, **kwargs)


async def _raise_if_unreadable(path: Path) -> None:
    """After a refused write, for a choice whose read answers its default over a broken file: read
    back, that default would be told as what the file holds, which counts again once repaired."""
    await asyncio.to_thread(require_readable, path)


def limits_switch_from_config(
    path: Path, table: str = "limits"
) -> Callable[[LimitsSourceSpec], Callable[[], str]]:
    """The factory the registry builds every declared limits switch with (BL-164, ARCH-10).

    Given a vertical's spec, it answers the switch that reads that spec's key from `path` on
    each call. It raises where the file cannot be read, so that a row does not say "off" for a
    switch nobody could read; each vertical takes that for no permission to ask. The registry
    cannot take the path itself: `adapters/agents` may not import `remote_agents.config`, so the
    reading half stays here, and no composition module names a provider's switch. A provider
    account's switch is read the same way from a `table` of its own.
    """

    def switch_for(spec: LimitsSourceSpec) -> Callable[[], str]:
        return partial(
            _stated,
            path,
            read_limits_choice,
            spec.config_key,
            spec.cycle,
            spec.default,
            table=table,
        )

    return switch_for


class ConfigChoiceSetting:
    """`ports.limits_source.LimitsSourcePort` over one key of the operator's `config.toml`
    (DEC-088): every limits switch a vertical declares, by its key, its closed set and its
    default (ARCH-10). An agent's key is in `[limits]`, a provider account's in
    `[limit_accounts]` (DEC-200).

    One class for the three switches that were three near-identical classes; what told them
    apart was data, and the data is now the vertical's `LimitsSourceSpec`.
    """

    def __init__(
        self,
        path: Path,
        key: str,
        allowed: Collection[str],
        default: str,
        *,
        table: str = "limits",
    ) -> None:
        self._path = path
        self._table = table
        self._key = key
        self._allowed = tuple(allowed)
        self._default = default

    async def read(self) -> str:
        """What the file says now, read afresh rather than remembered.

        No cache, deliberately. The bot and the terminal are separate processes over one file
        (DEC-005's accepted multi-writer world), so a value held from the last read is a value
        the other surface may have changed -- and the row's whole job is to say what the
        selector will actually consult on its next account read.
        """
        return await asyncio.to_thread(
            _stated,
            self._path,
            read_limits_choice,
            self._key,
            self._allowed,
            self._default,
            table=self._table,
        )

    async def write(self, value: str) -> None:
        """Record the choice through `config`'s one limits writer, or log why it could not be
        recorded. Never raises.

        `ConfigError` is caught by name because it is the refusal the writer is *designed* to
        make -- the owner's file is in a shape this project declines to rewrite -- and it is
        logged at warning, since a flip the owner asked for and did not get is worth a line.
        The broad clause under it is for the shapes `write_limits_key` cannot promise about
        (a path that became a directory, a full disk); those are debug, because the row is
        already about to tell the owner by reading back.
        """
        name = f"{self._table}.{self._key}"
        try:
            if value not in self._allowed:
                raise ConfigError(f"{name} has no such value")
            await asyncio.to_thread(write_config_key, self._path, self._table, self._key, value)
        except ConfigError as error:
            _LOG.warning("%s could not be written to %s: %s", name, self._path, error)
        except Exception:
            _LOG.debug("%s could not be written", name, exc_info=True)


class ConfigResumeSetting:
    """`ports.resume_setting.ResumeSettingPort` over the operator's `config.toml`.

    `ConfigChoiceSetting`'s sibling for `limits.resume_after_limit`, in this module for its reason:
    a file path meeting a port is composition's business, and both switches go through the
    same one writer. Read afresh on every call, since the bot and the terminal are two writers
    over one file. It is the Settings rows' read; the service reads the switch itself, stricter
    (`composition.telegram._resume_switch`).
    """

    _KEY = "resume_after_limit"

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self) -> bool:
        return await asyncio.to_thread(_stated, self._path, read_resume_after_limit)

    async def write(self, value: bool) -> None:
        """Record the choice, or log why it could not be recorded. Never raises."""
        try:
            await asyncio.to_thread(write_limits_key, self._path, self._KEY, value)
        except ConfigError as error:
            _LOG.warning("the resume switch could not be written to %s: %s", self._path, error)
        except Exception:
            _LOG.debug("the resume switch could not be written", exc_info=True)


class ConfigEarlyResetSetting:
    """`ports.early_reset_setting.EarlyResetSettingPort` over the operator's `config.toml`.

    `ConfigResumeSetting`'s twin for `limits.early_reset_notice`, in this module for its
    reason, and through the same one writer. Read afresh on every call: it is the Settings
    rows' read and the limits watch's, which asks it on every pass.
    """

    _KEY = "early_reset_notice"

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self) -> str:
        return await asyncio.to_thread(read_early_reset_notice, self._path)

    async def write(self, value: str) -> None:
        """Record the choice, or log why not. Raises only where the file cannot be read."""
        try:
            await asyncio.to_thread(write_limits_key, self._path, self._KEY, value)
        except ConfigError as error:
            _LOG.warning(
                "the early-reset notice choice could not be written to %s: %s", self._path, error
            )
            await _raise_if_unreadable(self._path)
        except Exception:
            _LOG.debug("the early-reset notice choice could not be written", exc_info=True)


class ConfigRolloverSetting:
    """`ports.rollover_setting.RolloverSettingPort` over the operator's `config.toml`.

    `ConfigResumeSetting`'s twin for `rollover.auto_rollover`, in this module for its reason,
    and through the same one writer. Read afresh on every call: it is the Settings rows' read
    and the rollover pass's, which asks it on every run. Off is both the default and the answer
    to every doubt, so one read serves both.
    """

    _TABLE = "rollover"
    _KEY = "auto_rollover"

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self) -> bool:
        return await asyncio.to_thread(read_auto_rollover, self._path)

    async def write(self, value: bool) -> None:
        """Record the choice, or log why not. Raises only where the file cannot be read."""
        try:
            await asyncio.to_thread(write_config_key, self._path, self._TABLE, self._KEY, value)
        except ConfigError as error:
            _LOG.warning("the rollover switch could not be written to %s: %s", self._path, error)
            await _raise_if_unreadable(self._path)
        except Exception:
            _LOG.debug("the rollover switch could not be written", exc_info=True)


class ConfigRestartResumeSetting:
    """`ports.restart_resume_setting.RestartResumeSettingPort` over the operator's `config.toml`.

    `ConfigRolloverSetting`'s twin for `restart.resume_interrupted`, in this module for its
    reason, and through the same one writer. Read afresh on every call, since the bot and the
    terminal are two writers over one file. It is the Settings rows' read; the startup pass
    reads the switch itself, stricter (`composition.telegram`).
    """

    _TABLE = "restart"
    _KEY = "resume_interrupted"

    def __init__(self, path: Path) -> None:
        self._path = path

    async def read(self) -> bool:
        return await asyncio.to_thread(_stated, self._path, read_resume_interrupted)

    async def write(self, value: bool) -> None:
        """Record the choice, or log why it could not be recorded. Never raises."""
        try:
            await asyncio.to_thread(write_config_key, self._path, self._TABLE, self._KEY, value)
        except ConfigError as error:
            _LOG.warning(
                "the restart-resume switch could not be written to %s: %s", self._path, error
            )
        except Exception:
            _LOG.debug("the restart-resume switch could not be written", exc_info=True)


class ConfigRemoteControlDefault:
    """`ports.remote_control_default.RemoteControlDefaultPort` over the operator's `config.toml`.

    For an agent with no setting of its own to keep it in (`RemoteControlDefaultSpec.config_key`).
    The launch and the Settings rows read the one instance. A file that cannot be read is off for
    both, and that is what the row should say: no session starts connected while it is so.
    """

    _TABLE = "remote_control"

    def __init__(self, path: Path, key: str) -> None:
        self._path = path
        self._key = key

    async def read(self) -> RemoteControlDefault:
        stored = await asyncio.to_thread(read_start_connected, self._path, self._key)
        return RemoteControlDefault.ON if stored else RemoteControlDefault.OFF

    async def write(self, value: RemoteControlDefault) -> None:
        """Record the choice, or log why it could not be recorded.

        A refusal is raised where the read-back would tell it wrong: over a file that cannot be
        read, and where a refused file reads as the value that was asked for.
        """
        if value not in (RemoteControlDefault.ON, RemoteControlDefault.OFF):
            raise ValueError(f"{self._TABLE}.{self._key} is on or off, not {value!r}")
        try:
            await asyncio.to_thread(
                write_config_key,
                self._path,
                self._TABLE,
                self._key,
                value is RemoteControlDefault.ON,
            )
        except ConfigError as error:
            _LOG.warning(
                "%s.%s could not be written to %s: %s", self._TABLE, self._key, self._path, error
            )
            await _raise_if_unreadable(self._path)
            if await self.read() is value:
                raise
        except Exception:
            _LOG.debug("%s.%s could not be written", self._TABLE, self._key, exc_info=True)
