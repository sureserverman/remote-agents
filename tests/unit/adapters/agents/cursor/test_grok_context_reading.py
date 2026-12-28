"""One look at a verified Grok pane, and the last reading kept when the header is not drawn.

The look is `TmuxTerminal.screen_context`; what is kept is `composition.backend._usage_reader`'s.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from cursor_generation import runs_grok

from remote_agents.adapters.agents.registry import profile_composers, profiles_read_off_the_screen
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import TmuxTerminal
from remote_agents.composition.backend import _usage_reader
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow

_CAPTURES = Path(__file__).parents[4] / "fixtures" / "grok_migration"
WITH_HEADER = (_CAPTURES / "signed_in_quoted_prompt_100.txt").read_text(encoding="utf-8")
PLAN_CARD = (_CAPTURES / "signed_in_plan_approval_100.txt").read_text(encoding="utf-8")


class Pane:
    """One managed pane on a fake server, counting the captures taken of it."""

    def __init__(self, screen: str, profile: str = "cursor-agent", *, listed: bool = True) -> None:
        self.session_id = SessionId.new()
        self.screen = screen
        self.profile = profile
        self.listed = listed
        self.captures = 0

    async def run(self, *argv: str) -> str:
        if "list-panes" in argv:
            session = str(self.session_id)
            row = (f"ra-{session}", "$1", "%1", "100", "0", "", "2", session, "opaque-editor")
            return "|".join((*row, self.profile)) if self.listed else ""
        if "capture-pane" in argv:
            self.captures += 1
            return self.screen
        return ""

    async def feed(self, _data: str, *argv: str) -> str:
        return await self.run(*argv)


def _look(pane: Pane, generation_of=runs_grok) -> ContextWindow | None:
    terminal = TmuxTerminal(
        TmuxGateway("remote-agents-test-grok-context", pane),
        {},
        {},
        startup_timeout=0.05,
        composers=profile_composers(),
        generation_of=generation_of,
    )
    return asyncio.run(terminal.screen_context(pane.session_id))


def test_a_verified_pane_answers_its_window_from_one_capture() -> None:
    pane = Pane(WITH_HEADER)

    context = _look(pane)

    assert context is not None
    assert (context.used_tokens, context.limit_tokens) == (17_000, 256_000)
    assert pane.captures == 1


def test_an_unverified_pane_is_not_read() -> None:
    async def nobody_knows(_session_id):
        return None

    for lookup in (nobody_knows, None):
        pane = Pane(WITH_HEADER)
        assert _look(pane, lookup) is None
        assert pane.captures == 0


def test_an_agent_whose_context_is_not_on_its_screen_is_not_captured() -> None:
    for profile in ("claude", "codex", "opencode"):
        pane = Pane(WITH_HEADER, profile)
        assert _look(pane) is None
        assert pane.captures == 0


def test_a_pane_that_is_gone_has_no_reading() -> None:
    assert _look(Pane(WITH_HEADER, listed=False)) is None


# --- what the usage read keeps ---------------------------------------------------------------


class _Store:
    def __init__(self, profile: str, state: SessionState = SessionState.RUNNING) -> None:
        self.record = SessionRecord(
            SessionId.new(),
            ProjectId("opaque-editor"),
            ProfileId(profile),
            SessionDisplayIdentity("opaque-editor", profile, "regular", 1),
            state,
            datetime.now(UTC),
        )

    async def get(self, _session_id):
        return self.record


class _Files:
    def __init__(self, answer: AgentUsage | None) -> None:
        self.answer = answer

    def read(self, _query):
        return self.answer


class _Screen:
    def __init__(self, *readings: ContextWindow | None | Exception) -> None:
        self.readings = list(readings)
        self.looks = 0

    async def __call__(self, _session_id):
        self.looks += 1
        reading = self.readings.pop(0)
        if isinstance(reading, Exception):
            raise reading
        return reading


def _reads(
    store: _Store,
    screen: _Screen,
    count: int,
    files: AgentUsage | None = AgentUsage(),
    *,
    conversations: tuple[str, ...] = (),
    folder_known: bool = True,
):
    async def folder(_session_id, _project_id):
        if not folder_known:
            raise KeyError("the project left the registry")
        return Path("/fixture/workspace")

    named = iter(conversations)

    read = _usage_reader(
        store,  # type: ignore[arg-type]
        folder,
        _Files(files),  # type: ignore[arg-type]
        screen_context=screen,
        on_screen=profiles_read_off_the_screen(),
        conversation_of=lambda _session_id: next(named, None),
    )

    async def run():
        return [await read(store.record.session_id) for _ in range(count)]

    return asyncio.run(run())


def test_only_grok_pi_and_antigravity_are_read_off_the_screen() -> None:
    assert profiles_read_off_the_screen() == {"cursor-agent", "pi", "agy"}


def test_a_running_grok_session_answers_its_context_and_when_it_was_seen() -> None:
    before = datetime.now(UTC)
    screen = _Screen(ContextWindow(17_000, 256_000))

    (usage,) = _reads(_Store("cursor-agent"), screen, 1)

    assert usage.context.used_fraction == 17 / 256
    assert before <= usage.context.seen_at <= datetime.now(UTC)
    assert screen.looks == 1


def test_a_screen_with_no_header_keeps_the_last_reading_and_its_time() -> None:
    screen = _Screen(ContextWindow(17_000, 256_000), None, RuntimeError("tmux is gone"))

    first, covered, failed = _reads(_Store("cursor-agent"), screen, 3)

    assert covered.context == first.context, "the figure and the moment it was seen"
    assert failed.context == first.context


def test_a_new_conversation_does_not_inherit_the_last_one_s_figure() -> None:
    """`/new` leaves the pane on the welcome screen, which has no header."""
    full = ContextWindow(217_000, 256_000)
    screen = _Screen(full, None, None, ContextWindow(0, 256_000))

    first, same, new, fresh = _reads(
        _Store("cursor-agent"), screen, 4, conversations=("one", "one", "two", "two")
    )

    assert same.context == first.context
    assert new == AgentUsage(awaits_screen=True)
    assert fresh.context.used_tokens == 0


def test_a_session_never_seen_with_a_header_says_what_it_waits_for() -> None:
    assert _reads(_Store("cursor-agent"), _Screen(None), 1) == [AgentUsage(awaits_screen=True)]


def test_the_look_needs_no_folder() -> None:
    screen = _Screen(ContextWindow(17_000, 256_000))

    (usage,) = _reads(_Store("cursor-agent"), screen, 1, folder_known=False)

    assert usage.context is not None


def test_a_session_that_is_not_running_is_not_looked_at() -> None:
    screen = _Screen()

    assert _reads(_Store("cursor-agent", SessionState.ENDED), screen, 1) == [AgentUsage()]
    assert screen.looks == 0


def test_an_agent_that_keeps_its_own_figures_is_never_looked_at() -> None:
    for files in (None, AgentUsage(context=ContextWindow(5, 10))):
        screen = _Screen()
        assert _reads(_Store("claude"), screen, 1, files) == [files]
        assert screen.looks == 0
