"""Projects, one project, New session and Schedules, held to the redesign's goldens byte for byte.

Each screen is opened through the bot, over fake backends holding what the golden shows.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from backends import SessionUseCaseDouble, backend_for
from bot_goldens import golden_keys, golden_text, keys
from fake_telegram import FakeChat
from schedule_fakes import MemoryScheduleStore

from remote_agents.adapters.agents.registry import (
    profile_glyphs,
    profile_names,
    provider_descriptors,
)
from remote_agents.adapters.telegram import launch_resume
from remote_agents.adapters.telegram.service import PrivateBotBoundary, build_private_bot
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.schedule_book import ScheduleBook
from remote_agents.composition.limits_source import ConfigPermissionSetting
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.provider_descriptor import ComposerScreen
from remote_agents.ports.schedules import Repeat, Schedule, Weekday

OWNER, CHAT = 7, 11
BERLIN = ZoneInfo("Europe/Berlin")
#: An evening, so that the 03:00 run is tonight's.
EVENING = datetime(2026, 10, 2, 18, 0, tzinfo=UTC)
NAMES = (
    "remote-agents",
    "dotfiles",
    "homelab",
    "api-gateway",
    "notes-site",
    "infra-scripts",
    "backup-tools",
    "status-page",
    "ninth",
    "tenth",
    "eleventh",
)
CATALOGUE = tuple(CatalogProject(f"p-{name}", name, "dev/infra", "Registered") for name in NAMES)
AGENTS = ("claude", "codex", "opencode", "cursor-agent", "pi", "agy")


class _Sessions(SessionUseCaseDouble):
    def __init__(self, *records: SessionRecord) -> None:
        self.records = records

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self):
        return self.records


class _Conversations:
    def __init__(self, *rows: ConversationSummary) -> None:
        self.rows = rows

    async def catalogue(self, query) -> ConversationCataloguePage:
        return ConversationCataloguePage(self.rows, 1, 1)


class _Projects:
    def available_areas(self) -> tuple[str, ...]:
        return ("dev/infra",)


def _bot(*, permission_presets=None, **parts) -> PrivateBotBoundary:
    size = parts.pop("project_page_size", 10)
    parts.setdefault("sessions", _Sessions())
    backend = backend_for(catalogue=CATALOGUE, **parts)
    return build_private_bot(
        OWNER,
        CHAT,
        backend=replace(backend, permission_presets=permission_presets),
        profiles=tuple(ProfileAvailability(agent, True) for agent in AGENTS),
        names=profile_names(),
        glyphs=profile_glyphs(),
        project_page_size=size,
    )


async def _open(bot: PrivateBotBoundary, action: str, entity: str):
    chat = FakeChat(chat_id=CHAT, owner_id=OWNER)
    await bot.sessions_command(chat.message_update("/sessions"), None)
    anchor = bot.view.anchor()
    token = bot.callbacks.create(action, entity, OWNER, CHAT, anchor)
    await bot.callback(chat.press(token, on=anchor), None)
    return chat.messages[bot.view.anchor()]


def _check(message, name: str) -> None:
    assert message.text == golden_text(name)
    assert keys(message.reply_markup.inline_keyboard) == golden_keys(name)


async def test_projects_is_the_golden() -> None:
    bot = _bot(projects=_Projects(), project_page_size=8)

    _check(await _open(bot, "projects.open", "projects"), "projects")


def _session(sequence: int, state: SessionState, hours: int) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("p-remote-agents"),
        ProfileId("claude"),
        SessionDisplayIdentity("remote-agents", "claude", "regular", sequence),
        state,
        datetime.now(UTC) - timedelta(hours=hours, minutes=1),
    )


def _past(number: int, profile: str, days: int, description: str) -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{number:020d}"),
        ProfileId(profile),
        ProjectId("p-remote-agents"),
        ConversationState.RESUMABLE,
        datetime.now(UTC) - timedelta(days=days, minutes=1),
        description,
    )


async def test_one_project_is_the_golden(monkeypatch) -> None:
    # The golden shows four of the fourteen earlier sessions; the bot shows ten a page.
    monkeypatch.setattr(launch_resume, "RESUME_PAGE_SIZE", 4)
    history = _Conversations(
        _past(1, "claude", 2, "Re-take the limits golden files"),
        _past(2, "codex", 3, "Fix the rollover stop when busy"),
        _past(3, "claude", 6, "Bot navigation: fixed bar, no Home"),
        _past(4, "opencode", 9, "Parity evidence, shared service"),
        *(_past(n, "claude", 10 + n, f"older {n}") for n in range(5, 15)),
    )
    bot = _bot(
        sessions=_Sessions(
            _session(7, SessionState.RUNNING, 3), _session(5, SessionState.FAILED, 10)
        ),
        conversations=history,
    )

    _check(await _open(bot, "projects.show", "p-remote-agents"), "project")


async def _presets(tmp_path) -> PermissionSettings:
    defaults = {
        "claude": "ask",
        "codex": "approve_for_me",
        "opencode": "ask",
        "cursor-agent": "provider_default",
        "agy": "ask",
    }
    path = tmp_path / "config.toml"
    path.write_text("")
    settings = PermissionSettings(
        ConfigPermissionSetting(path),
        profiles={
            descriptor.profile_id: descriptor.permission_presets
            for descriptor in provider_descriptors()
            if str(descriptor.profile_id) in defaults
        },
        names={ProfileId(agent): name for agent, name in profile_names().items()},
    )
    for agent, value in defaults.items():
        await settings.set(ProfileId(agent), PermissionPreset(value))
    return settings


def _book(*schedules: Schedule) -> ScheduleBook:
    return ScheduleBook(
        MemoryScheduleStore(*schedules),
        composers={"claude": ComposerScreen(composer=r"(?P<draft>.*)\Z")},
        projects=lambda: tuple(ProjectId(project.opaque_id) for project in CATALOGUE),
        zone=lambda: BERLIN,
        now=lambda: EVENING,
    )


async def test_new_session_is_the_golden(tmp_path) -> None:
    bot = _bot(permission_presets=await _presets(tmp_path), schedules=_book())

    _check(await _open(bot, "launch.agents", "p-remote-agents"), "new-session")


def _schedule(number: int, agent: str, project: str, when, prompt: str, **state) -> Schedule:
    return Schedule(
        id=f"s{number}",
        project_id=ProjectId(f"p-{project}"),
        profile_id=ProfileId(agent),
        prompt=prompt,
        when=when,
        created_at=EVENING.replace(minute=number),
        **state,
    )


async def test_schedules_is_the_golden() -> None:
    tonight = datetime(2026, 10, 3, 1, 0, tzinfo=UTC)  # 03:00 in Berlin
    bot = _bot(
        schedules=_book(
            _schedule(
                1,
                "claude",
                "remote-agents",
                Repeat.daily(time(3, 0)),
                "Continue the backlog sweep",
                paused=False,
                next_fire_at=tonight,
            ),
            _schedule(
                2,
                "codex",
                "homelab",
                Repeat(frozenset({Weekday.MON, Weekday.WED, Weekday.FRI}), time(9, 0)),
                "Run the benchmarks and report",
                paused=True,
                next_fire_at=None,
            ),
        )
    )

    _check(await _open(bot, "schedules.open", "schedules"), "schedules")
