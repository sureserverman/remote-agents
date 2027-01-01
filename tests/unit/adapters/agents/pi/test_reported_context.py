"""How full a Pi session's context is, as its extension left it, and the footer where it did not.

The file is the extension's own (`test_extension.py`). These are the reader's side of it, and the
one usage path both surfaces ask (`composition.backend._usage_reader`).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.pi import descriptor
from remote_agents.adapters.agents.pi.extension import CONTEXT_FILE
from remote_agents.adapters.agents.pi.message_route import INBOX_DIRECTORY
from remote_agents.adapters.agents.registry import provider_descriptors, usage_readers
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.composition.backend import _usage_reader
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend, UsageQuery
from remote_agents.ports.message_inbox import MessageInboxes

PI = ProfileId("pi")
FIGURE = {"tokens": 1280, "window": 128_000}
REPORTED = ContextWindow(1_280, 128_000)
FOOTER = ContextWindow(64_000, 128_000)


@pytest.fixture
def session_id() -> SessionId:
    return SessionId.new()


@pytest.fixture
def activity(tmp_path: Path) -> Path:
    folder = tmp_path / "activity"
    folder.mkdir(mode=0o700)
    return folder


def _leave(activity: Path, session_id: SessionId, text: str | None = None, mode: int = 0o600):
    """The file as the extension writes it, in the inbox a launch makes."""
    inboxes = MessageInboxes(activity / INBOX_DIRECTORY)
    folder = inboxes.folder(session_id)
    if not folder.exists():
        assert inboxes.make(session_id) is not None
    path = folder / CONTEXT_FILE
    path.write_text(json.dumps(FIGURE) if text is None else text, encoding="utf-8")
    path.chmod(mode)
    return path


def _filed(activity: Path | None, session_id: SessionId | None) -> AgentUsage:
    reader = descriptor(home=Path("/nowhere"), activity_directory=activity).usage
    named = None if session_id is None else str(session_id)
    query = UsageQuery(PI, Path("/project"), datetime.now(UTC), session_id=named)
    return reader.read(query)  # type: ignore[union-attr]


def test_the_figure_the_extension_left_is_read_with_when_it_was_written(
    activity: Path, session_id: SessionId
) -> None:
    path = _leave(activity, session_id)

    usage = _filed(activity, session_id)

    assert usage.context == REPORTED
    assert usage.context.seen_at is None, "Pi reported it; nobody read it off a screen"
    assert usage.observed_at == datetime.fromtimestamp(path.stat().st_mtime, UTC)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        "null",
        "{}",
        '{"tokens": 1280}',
        '{"tokens": "1280", "window": 128000}',
        '{"tokens": true, "window": 128000}',
        '{"tokens": 12.5, "window": 128000}',
        '{"tokens": -1, "window": 128000}',
        '{"tokens": 0, "window": 0}',
        '{"tokens": NaN, "window": 128000}',
        " " * 4096 + json.dumps(FIGURE),
        "[" * 1000,
    ],
    ids=lambda text: text.strip()[:40] or "nothing",
)
def test_a_file_the_extension_would_not_write_is_not_read(
    activity: Path, session_id: SessionId, text: str
) -> None:
    _leave(activity, session_id, text)

    assert _filed(activity, session_id) == AgentUsage()


SPENT = {"input": 412_000, "output": 38_000, "cost": 1.84}


def test_what_the_session_used_is_read_beside_its_context(
    activity: Path, session_id: SessionId
) -> None:
    _leave(activity, session_id, json.dumps(FIGURE | SPENT))

    usage = _filed(activity, session_id)

    assert usage.context == REPORTED
    assert usage.spend == SessionSpend(412_000, 38_000, 1.84)


def test_either_figure_stands_without_the_other(activity: Path, session_id: SessionId) -> None:
    """The older extension leaves no totals, and after `/compact` Pi states no context."""
    _leave(activity, session_id)
    older = _filed(activity, session_id)
    assert (older.context, older.spend) == (REPORTED, None)

    _leave(activity, session_id, json.dumps(SPENT))
    compacted = _filed(activity, session_id)
    assert (compacted.context, compacted.spend) == (None, SessionSpend(412_000, 38_000, 1.84))


@pytest.mark.parametrize(
    "wrong",
    [
        {"input": "412"},
        {"input": -1},
        {"input": True},
        {"output": None},
        {"cost": "1.84"},
        {"cost": -1},
        {"cost": True},
        {"cost": float("nan")},
        {"cost": float("inf")},
        {"input": 0, "output": 0},
    ],
    ids=str,
)
def test_totals_the_extension_would_not_write_cost_the_totals_alone(
    activity: Path, session_id: SessionId, wrong: dict
) -> None:
    _leave(activity, session_id, json.dumps(FIGURE | SPENT | wrong))

    usage = _filed(activity, session_id)

    assert (usage.context, usage.spend) == (REPORTED, None)


def test_a_provider_with_no_price_states_no_cost(activity: Path, session_id: SessionId) -> None:
    _leave(activity, session_id, json.dumps(SPENT | {"cost": 0}))

    assert _filed(activity, session_id).spend == SessionSpend(412_000, 38_000)


def test_a_file_that_others_may_write_is_not_believed(
    activity: Path, session_id: SessionId
) -> None:
    _leave(activity, session_id, mode=0o666)

    assert _filed(activity, session_id) == AgentUsage()


def test_a_file_of_another_user_is_not_believed(
    activity: Path, session_id: SessionId, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _leave(activity, session_id)
    real = os.fstat

    def anothers(opened: int) -> object:
        about = real(opened)
        if about.st_ino != path.stat().st_ino:
            return about
        return SimpleNamespace(
            st_mode=about.st_mode, st_uid=about.st_uid + 1, st_mtime=about.st_mtime
        )

    monkeypatch.setattr(os, "fstat", anothers)

    assert _filed(activity, session_id) == AgentUsage()


def test_no_link_pipe_or_folder_in_its_place_is_read(
    activity: Path, session_id: SessionId, tmp_path: Path
) -> None:
    path = _leave(activity, session_id)
    path.rename(tmp_path / "elsewhere")

    path.symlink_to(tmp_path / "elsewhere")
    assert _filed(activity, session_id) == AgentUsage()

    path.unlink()
    os.mkfifo(path, 0o600)
    assert _filed(activity, session_id) == AgentUsage()

    path.unlink()
    path.mkdir(mode=0o600)
    assert _filed(activity, session_id) == AgentUsage()


def test_nothing_is_read_for_no_session_an_unknown_one_or_no_folder(
    activity: Path, session_id: SessionId
) -> None:
    _leave(activity, session_id)

    assert _filed(activity, None) == AgentUsage()
    assert _filed(activity, SessionId.new()) == AgentUsage()
    assert _filed(None, session_id) == AgentUsage()


# --- the one path both surfaces ask ----------------------------------------------------------


class _Surfaces:
    """A running session of Pi's, asked for its context as either surface asks."""

    def __init__(self, activity: Path, session_id: SessionId) -> None:
        self.looks = 0
        self.footer: ContextWindow | None = FOOTER
        record = SessionRecord(
            session_id,
            ProjectId("opaque-editor"),
            PI,
            SessionDisplayIdentity("opaque-editor", "pi", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )

        async def get(_session_id: SessionId) -> SessionRecord:
            return record

        async def folder(*_: object) -> Path:
            return Path("/project")

        async def look(_session_id: SessionId) -> ContextWindow | None:
            self.looks += 1
            return self.footer

        built = provider_descriptors(pi_home=activity, activity_directory=activity)
        self._read = _usage_reader(
            SimpleNamespace(get=get),  # type: ignore[arg-type]
            folder,
            usage_readers(built),
            screen_context=look,
            on_screen=frozenset({"pi"}),
        )
        self._session_id = session_id

    async def context(self) -> ContextWindow | None:
        usage = await self._read(self._session_id)
        assert usage is not None
        return usage.context


async def test_what_pi_reports_is_shown_though_the_footer_says_nothing(
    activity: Path, session_id: SessionId
) -> None:
    surfaces = _Surfaces(activity, session_id)
    surfaces.footer = None
    _leave(activity, session_id)

    assert await surfaces.context() == REPORTED
    assert surfaces.looks == 0, "the pane is captured only for a figure that nobody reported"


async def test_the_figure_stays_through_the_first_step_of_a_turn(
    activity: Path, session_id: SessionId
) -> None:
    """Nothing new is written before the step ends, and Pi still states the last count itself."""
    surfaces = _Surfaces(activity, session_id)
    surfaces.footer = None
    path = _leave(activity, session_id)
    os.utime(path, (1, 1))
    FileTurnMarkers(activity).start(str(session_id), "conversation")

    assert await surfaces.context() == REPORTED


async def test_a_pane_with_an_earlier_extension_shows_its_footers_figure(
    activity: Path, session_id: SessionId
) -> None:
    surfaces = _Surfaces(activity, session_id)

    context = await surfaces.context()

    assert (context.used_tokens, context.limit_tokens) == (64_000, 128_000)
    assert context.seen_at is not None, "and says that it was read off the screen"


async def test_an_old_footer_does_not_come_back_after_a_figure_pi_reported(
    activity: Path, session_id: SessionId
) -> None:
    """Seen at 50 %, then compacted and reported at 1 %: the 50 % is not the conversation's."""
    surfaces = _Surfaces(activity, session_id)
    await surfaces.context()
    path = _leave(activity, session_id)
    assert await surfaces.context() == REPORTED
    path.unlink()
    surfaces.footer = None

    assert await surfaces.context() is None
