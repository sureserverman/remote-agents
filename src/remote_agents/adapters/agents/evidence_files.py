"""Evidence an agent's hook kept about a stop nobody has measured, and the screen beside it.

One private folder under the activity directory. The hook writes `<session>-<time>.json`, already
redacted by the agent's own vertical; the service, which can see the pane, adds
`<session>-<time>.screen.txt` on its next pass. The drain reads only the activity directory's own
files, so nothing here becomes a notice. For a developer to read (BL-112), never the product.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

from remote_agents.domain.models import SessionId
from remote_agents.ports.private_directory import open_private_directory

_LOG = logging.getLogger(__name__)

EVIDENCE_DIRECTORY = "limit-evidence"
#: A stopped agent retries, and each try ends the same way.
_ONE_PER_SESSION = timedelta(hours=1)
_MAXIMUM_KEPT = 20
#: Past this the pane may show another turn: the service was not running at the stop.
_SCREEN_IS_THE_STOP_S = timedelta(minutes=1)
_SCREEN = ".screen.txt"
_STAMP = "%Y%m%dT%H%M%SZ"
_NAME = re.compile(r"(?P<session>[A-Za-z0-9_][A-Za-z0-9_-]{0,127})-(?P<stamp>\d{8}T\d{6}Z)\.json")


class FileEvidence:
    """The evidence folder of one activity directory."""

    def __init__(self, activity_directory: Path) -> None:
        self._folder = activity_directory / EVIDENCE_DIRECTORY

    def keep(self, session_id: str, document: Mapping[str, object], at: datetime) -> None:
        """Write one record, unless this session left one within the hour."""
        moment = at.astimezone(UTC)
        for held, taken, _name in self._records():
            if held == session_id and abs(moment - taken) < _ONE_PER_SESSION:
                return
        name = f"{session_id}-{moment.strftime(_STAMP)}.json"
        if open_private_directory(self._folder) is None:
            return
        self._write(name, json.dumps(document, indent=1, sort_keys=True, ensure_ascii=False))
        self._prune()

    def without_screen(self) -> tuple[tuple[str, str], ...]:
        """Each record no screen stands beside yet: its session, and its name."""
        return tuple(
            (session, name)
            for session, _taken, name in self._records()
            if not self._screen_of(name).exists()
        )

    def add_screen(self, name: str, text: str) -> None:
        """Put the screen beside the record called `name`."""
        self._write(self._screen_of(name).name, text)

    @staticmethod
    def taken_at(name: str) -> datetime | None:
        """When the record called `name` was written."""
        found = _NAME.fullmatch(name)
        if found is None:
            return None
        return datetime.strptime(found["stamp"], _STAMP).replace(tzinfo=UTC)

    def _screen_of(self, name: str) -> Path:
        return self._folder / (name.removesuffix(".json") + _SCREEN)

    def _records(self) -> list[tuple[str, datetime, str]]:
        """Every record, oldest first; a file not named by `keep` is not one."""
        found: list[tuple[str, datetime, str]] = []
        for path in self._folder.glob("*.json"):
            named = _NAME.fullmatch(path.name)
            taken = self.taken_at(path.name)
            if named is not None and taken is not None:
                found.append((named["session"], taken, path.name))
        return sorted(found, key=lambda record: (record[1], record[2]))

    def _write(self, name: str, text: str) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(self._folder / name, flags, 0o600), "w", encoding="utf-8") as file:
            file.write(text)

    def _prune(self) -> None:
        for _session, _taken, name in self._records()[:-_MAXIMUM_KEPT]:
            self._screen_of(name).unlink(missing_ok=True)
            (self._folder / name).unlink(missing_ok=True)


async def add_screens(
    evidence: FileEvidence,
    look: Callable[[SessionId], Awaitable[str | None]],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Put a screen beside each record that has none, saying how long after the stop it was seen.

    One look per record: a pane that is gone, or seen too late, is written down as that."""
    for session, name in await asyncio.to_thread(evidence.without_screen):
        try:
            await _add_screen(evidence, look, now, session, name)
        except Exception:
            # Tried again next pass, until it is too late to be the stop's screen.
            _LOG.exception("keeping the screen of a usage limit failed")


async def _add_screen(
    evidence: FileEvidence,
    look: Callable[[SessionId], Awaitable[str | None]],
    now: Callable[[], datetime],
    session: str,
    name: str,
) -> None:
    taken = evidence.taken_at(name)
    late = timedelta(0) if taken is None else now() - taken
    if late > _SCREEN_IS_THE_STOP_S:
        screen = "no screen: too late\n"
    else:
        screen = await look(SessionId.parse(session)) or "no screen: no pane to read\n"
    text = f"{int(late.total_seconds())} s after the stop\n{screen}"
    await asyncio.to_thread(evidence.add_screen, name, text)
