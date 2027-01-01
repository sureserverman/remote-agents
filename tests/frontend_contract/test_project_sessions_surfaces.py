"""Both surfaces draw the same project's screen: its rows, their order, names and notes.

Which rows there are is decided once (`application/project_sessions.py`, DEC-043). This file asks
what each surface makes of it: every row is read back off what was drawn, the bot's buttons and
the terminal's list, and compared with rows written out here. A surface that drops, reorders or
renames one is red on its own.

What is each surface's own is not compared: the bot turns pages where the terminal scrolls
(DEC-050), the bot writes the note in the message where the terminal has a line in the list, and
the agent choice's buttons are capitalised.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from html import unescape

import pytest
from backends import SessionUseCaseDouble, backend_for
from fake_telegram import FakeChat
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.telegram.presenters import unpadded
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.launch import ProfilesScreen
from remote_agents.adapters.tui.screens.project_sessions import ProjectSessionsScreen
from remote_agents.application.backend import Backend
from remote_agents.application.permission_presets import PermissionSettings
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.project_sessions import NEW_SESSION
from remote_agents.domain.cli_generation import CliGeneration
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
from remote_agents.domain.profiles import PermissionPreset, closed_profiles

NOW = datetime.now(UTC)
PROJECT = CatalogProject("p-demo", "demo", "infra", "Registered")

#: Every curated profile by the name an owner knows it by, written out so that a surface showing
#: a stored id is red.
SHOWN = {
    "claude": "claude",
    "codex": "codex",
    "cursor-agent": "grok",
    "opencode": "opencode",
    "pi": "pi",
    "agy": "agy",
}
PROFILES = tuple(SHOWN)

#: More than two of the bot's pages, so an order that only holds on the first one is seen.
HISTORY = tuple((PROFILES[n % len(PROFILES)], n + 1, f"task number {n + 1}") for n in range(23))


@dataclass(frozen=True, slots=True)
class Drawn:
    """What a surface shows for the project, with its own wording around the facts removed."""

    rows: tuple[tuple[str, ...], ...]
    note: str | None
    #: What `New session` opens: the agents, then the rows beside them.
    choice: tuple[str, ...]


class _Sessions(SessionUseCaseDouble):
    def __init__(self, records: tuple[SessionRecord, ...]) -> None:
        self.records = records

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self):
        return self.records


class _Conversations:
    def __init__(self, rows: tuple[ConversationSummary, ...], unanswered: tuple[str, ...]) -> None:
        self.page = ConversationCataloguePage(
            rows, 1, 1, unanswered=tuple(ProfileId(name) for name in unanswered)
        )

    async def catalogue(self, _query) -> ConversationCataloguePage:
        return self.page


class _AskMe:
    async def read(self, profile_id) -> PermissionPreset:
        return PermissionPreset.ASK

    async def write(self, profile_id, value) -> None:
        raise AssertionError(f"nothing here chooses a permission, and {value} was written")


def _session(profile: str, sequence: int) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId(PROJECT.opaque_id),
        ProfileId(profile),
        SessionDisplayIdentity("demo", profile, "regular", sequence),
        SessionState.RUNNING,
        NOW,
        # A pane verified to run Grok; one that is not shows the stored id on purpose (DEC-177).
        cli_generation=CliGeneration("grok") if profile == "cursor-agent" else None,
    )


def _past(profile: str, hours: int, description: str) -> ConversationSummary:
    return ConversationSummary(
        ConversationReference(f"c-{hours:020d}"),
        ProfileId(profile),
        ProjectId(PROJECT.opaque_id),
        ConversationState.RESUMABLE,
        NOW - timedelta(hours=hours, minutes=1),
        description,
    )


def _backend(
    running: tuple[str, ...] = PROFILES,
    history: tuple[tuple[str, int, str], ...] = HISTORY,
    unanswered: tuple[str, ...] = (),
) -> Backend:
    backend = backend_for(
        sessions=_Sessions(tuple(_session(name, n) for n, name in enumerate(running, 1))),
        projects=object(),
        conversations=_Conversations(tuple(_past(*row) for row in history), unanswered),
        catalogue=(PROJECT,),
        refresh_catalogue=lambda: (PROJECT,),
        schedules=object(),
    )
    # Pi has no permission modes, so no surface may offer it a choice.
    choosers = {ProfileId(name): tuple(PermissionPreset) for name in PROFILES if name != "pi"}
    presets = PermissionSettings(
        _AskMe(),
        profiles=choosers,
        names={ProfileId(name): shown for name, shown in profile_names().items()},
    )
    return replace(backend, permission_presets=presets)


#: Every agent is on this host but the last, so an agent that cannot start is in the choice too.
AVAILABLE = tuple(
    ProfileAvailability(name, name != "opencode", None if name != "opencode" else "not installed")
    for name in PROFILES
)


#: A mark per profile for the bot's buttons, which name an agent by its icon alone.
GLYPHS = {name: f"[{name}]" for name in PROFILES}


def _bot_agent(label: str) -> tuple[str, str]:
    """The agent an icon-led button is for, and the rest of its label."""
    glyph, rest = label.split(" ", 1)
    return SHOWN[glyph.strip("[]")], rest


def _bot_session_row(label: str) -> tuple[str, ...]:
    agent, rest = _bot_agent(label)
    number = re.match(r"#(\d+) · running · ", rest)
    assert number is not None, label
    return ("session", number[1], agent)


def _session_row(text: str) -> tuple[str, ...]:
    """`#sequence` and the agent, off a row that also carries marks each surface draws its way."""
    number, agent = re.search(r"#(\d+)", text), re.search(r"demo · (\S+)", text)
    assert number is not None and agent is not None, text
    return ("session", number[1], agent[1])


async def _telegram(backend: Backend) -> Drawn:
    bot = build_private_bot(
        7, 11, backend=backend, profiles=AVAILABLE, names=profile_names(), glyphs=GLYPHS
    )
    chat = FakeChat(chat_id=11, owner_id=7)
    await bot.projects_command(chat.message_update("/projects"), None)

    def buttons() -> list[tuple[str, str]]:
        keyboard = chat.messages[bot.view.anchor()].reply_markup.inline_keyboard
        return [(unpadded(item.text), item.callback_data) for row in keyboard for item in row]

    async def press(label: str) -> None:
        token = next(data for text, data in buttons() if text == label)
        await bot.callback(chat.press(token, on=bot.view.anchor()), None)

    await press("📁 demo")
    new_session = f"➕ {NEW_SESSION}"
    rows: list[tuple[str, ...]] = []
    turning = True
    while turning:
        labels = [text for text, _data in buttons()]
        fixed = labels.index(new_session)
        if not rows:
            rows += [*map(_bot_session_row, labels[:fixed]), (NEW_SESSION,)]
        for text in labels[fixed + 1 :]:
            if text not in {"‹ Newer", "Older ›", "‹ Projects"}:
                agent, rest = _bot_agent(text)
                rows.append(("history", agent, *rest.split(" · ", 1)))
        turning = "Older ›" in labels
        if turning:
            await press("Older ›")
    lines = unescape(chat.messages[bot.view.anchor()].text).splitlines()
    said = lines[-1] if re.search(r"did not answer$|^No earlier sessions$", lines[-1]) else None
    history = sum(row[0] == "history" for row in rows)
    if history:
        assert f"{history} earlier" in lines[1], lines
    elif said is None:
        # Sessions are open and the count line leaves the zero part out: that is how the bot
        # says there are no earlier ones.
        assert lines[1] == f"{len(rows) - 1} open", lines
        said = "No earlier sessions"

    await press(new_session)
    agents = [_bot_agent(text)[1] for text, _data in buttons() if text.startswith("[")]
    others = [text for text, _data in buttons() if not text.startswith(("[", "‹"))]
    assert others == ["🛡️ Permissions", "⏰ Schedule"], others
    await press("🛡️ Permissions")
    picks = []
    for text, _data in buttons():
        if text != "‹ New session":
            name, value = _bot_agent(text)[1].split(": ", 1)
            picks.append(f"{name} launch permissions {value}")
    return Drawn(tuple(rows), said, _choice((*agents, *picks, "⏰ Schedule")))


async def _tui(backend: Backend) -> Drawn:
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=AVAILABLE,
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
            names=profile_names(),
        )
    )
    async with app.run_test(size=(160, 60)) as pilot:
        await pilot.pause()
        await app.screen.choose(PROJECT.opaque_id)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, ProjectSessionsScreen)
        choices = app.screen.query_one("#choices", OptionList)
        shown = 0
        while shown != choices.option_count:
            shown = choices.option_count
            await pilot.press("end")
            await pilot.pause()

        options = [(str(item.prompt).rstrip(), item.disabled) for item in choices.options]
        texts = [text for text, _disabled in options]
        fixed = texts.index(NEW_SESSION)
        rows = [*map(_session_row, texts[:fixed]), (NEW_SESSION,)]
        rows += [
            ("history", *text.split(maxsplit=2))
            for text, disabled in options[fixed + 1 :]
            if not disabled and text not in {"All schedules", "Back"}
        ]
        notes = [text for text, disabled in options if disabled]
        assert len(notes) <= 1, notes

        await app.screen.choose("launch")
        await pilot.pause()
        assert isinstance(app.screen, ProfilesScreen)
        listed = app.screen.query_one("#choices", OptionList).options
        choice = tuple(str(item.prompt).rstrip() for item in listed)
    return Drawn(
        tuple(rows),
        notes[0] if notes else None,
        # The terminal names an agent that cannot start, with the reason; the bot leaves it out.
        _choice(tuple(row for row in choice if row != "Back" and "(unavailable" not in row)),
    )


def _choice(labels: tuple[str, ...]) -> tuple[str, ...]:
    """The rows by what they are for: `Grok` and `grok` are one agent, `⏰ Schedule` and
    `Schedule a session` one row, and a permission row is read without its separator."""
    kinds = []
    for label in labels:
        word = label.casefold().removeprefix("⏰ ")
        if "permissions" in word:
            word = re.sub(r": | · ", " ", word)
        kinds.append("schedule" if word.startswith("schedule") else word)
    return tuple(kinds)


Draw = Callable[[Backend], Awaitable[Drawn]]
SURFACES = surface_pairs(telegram=_telegram, tui=_tui)


def test_the_names_written_here_cover_every_curated_profile() -> None:
    assert set(SHOWN) == {str(profile.profile_id) for profile in closed_profiles()}


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_the_same_rows_in_the_same_order_to_the_last_one(surface: str, draw: Draw) -> None:
    drawn = await draw(_backend())

    ages = {hours: "1d" if hours == 24 else f"{hours}h" for hours in range(1, 25)}
    assert drawn.rows == (
        ("session", "1", "claude"),
        ("session", "2", "codex"),
        ("session", "3", "grok"),
        ("session", "4", "opencode"),
        ("session", "5", "pi"),
        ("session", "6", "agy"),
        (NEW_SESSION,),
        *(("history", SHOWN[name], ages[hours], said) for name, hours, said in HISTORY),
    ), surface
    assert drawn.note is None, surface


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_new_session_offers_the_same_agents_and_only_the_bot_offers_a_permission(
    surface: str, draw: Draw
) -> None:
    """The one row that differs is the owner's choice (DEC-212, against DEC-033)."""
    drawn = await draw(_backend())

    picks = (
        "claude launch permissions ask me",
        "codex launch permissions ask me",
        "grok launch permissions ask me",
        "antigravity launch permissions ask me",
    )
    assert drawn.choice == (
        "claude",
        "codex",
        "grok",
        "pi",
        "antigravity",
        *(picks if draw is _telegram else ()),
        "schedule",
    ), surface


@pytest.mark.parametrize("silent", PROFILES)
@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_an_agent_that_does_not_answer_is_named_and_the_others_are_listed(
    surface: str, draw: Draw, silent: str
) -> None:
    answered = tuple(row for row in HISTORY[:8] if row[0] != silent)

    drawn = await draw(_backend((), answered, (silent,)))

    assert drawn.note == f"{SHOWN[silent]} did not answer", surface
    assert [row[1] for row in drawn.rows[1:]] == [SHOWN[name] for name, _, _ in answered], surface


@pytest.mark.parametrize("surface,draw", SURFACES)
async def test_a_project_with_no_sessions_says_so_and_offers_a_new_one(
    surface: str, draw: Draw
) -> None:
    drawn = await draw(_backend((), ()))

    assert drawn.rows == ((NEW_SESSION,),), surface
    assert drawn.note == "No earlier sessions", surface


# --- The row of a conversation the agent's daemon has loaded (BL-212) ----------------------------

LOADED = (
    "Loaded on Codex's daemon. It may be open in another pane, which would take this session's "
    "permissions."
)


class _Resumes(_Sessions):
    def __init__(self) -> None:
        super().__init__(())
        self.commands = []

    async def resume(self, command):
        from remote_agents.application.services import ResumeOutcome

        self.commands.append(command)
        return ResumeOutcome(_session("codex", 1), created=True)


class _Loaded(_Conversations):
    """Two Codex conversations, the older one loaded on the daemon."""

    def __init__(self, *, loaded: bool = True) -> None:
        rows = (_past("codex", 1, "still at rest"), _past("codex", 2, "open somewhere"))
        super().__init__(rows, ())
        if loaded:
            self.page = replace(self.page, loaded=frozenset({rows[1].reference}))

    async def resolve_for_resume(self, reference):
        from remote_agents.domain.conversations import ProviderConversationId, ResolvedConversation

        (row,) = (row for row in self.page.conversations if row.reference == reference)
        return ResolvedConversation(row, ProviderConversationId("thread-2"))


def _loaded_backend(*, loaded: bool = True) -> tuple[Backend, _Resumes]:
    sessions = _Resumes()
    backend = replace(_backend((), ()), sessions=sessions, conversations=_Loaded(loaded=loaded))
    return backend, sessions


async def _bot_page(backend: Backend, press: str | None) -> tuple[str, dict[str, str]]:
    bot = build_private_bot(
        7, 11, backend=backend, profiles=AVAILABLE, names=profile_names(), glyphs=GLYPHS
    )
    chat = FakeChat(chat_id=11, owner_id=7)
    await bot.projects_command(chat.message_update("/projects"), None)

    def page():
        return chat.messages[bot.view.anchor()]

    async def tap(part: str) -> None:
        buttons = [item for row in page().reply_markup.inline_keyboard for item in row]
        (token,) = [item.callback_data for item in buttons if part in item.text]
        await bot.callback(chat.press(token, on=bot.view.anchor()), None)

    await tap("demo")
    said = " ".join(unescape(re.sub(r"<[^>]+>", "", page().text)).split())
    labels = [unpadded(item.text) for row in page().reply_markup.inline_keyboard for item in row]
    rows = {name: label for label in labels for name in ("at rest", "open some") if name in label}
    if press is not None:
        await tap(press)
    return said, rows


async def _console_page(backend: Backend, press: str | None) -> tuple[str, dict[str, str]]:
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=AVAILABLE,
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
            names=profile_names(),
        )
    )
    # Narrow on purpose: the whole sentence is there on a console pane too.
    async with app.run_test(size=(60, 40)) as pilot:
        await pilot.pause()
        await app.screen.choose(PROJECT.opaque_id)
        await app.workers.wait_for_complete()
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        width = choices.scrollable_content_region.width
        rows = {}
        keys = {}
        for item in choices.options:
            for name in ("at rest", "open some"):
                if name in str(item.prompt):
                    rows[name], keys[name] = str(item.prompt), item.id
                    assert all(len(line) <= width for line in str(item.prompt).splitlines())
        if press is not None:
            await app.screen.choose(keys[press])
            await pilot.pause()
    return " ".join(rows.get("open some", "").split()), rows


LOADED_PAGES = surface_pairs(telegram=_bot_page, tui=_console_page)


@pytest.mark.parametrize("surface,page", LOADED_PAGES)
async def test_the_row_of_a_loaded_conversation_says_so_in_the_same_words(surface, page) -> None:
    said, rows = await page(_loaded_backend()[0], None)
    assert said.count(LOADED) == 1, surface
    assert "⚠" in rows["open some"] and "⚠" not in rows["at rest"], surface


@pytest.mark.parametrize("surface,page", LOADED_PAGES)
async def test_a_page_with_no_loaded_conversation_is_as_it_was(surface, page) -> None:
    said, rows = await page(_loaded_backend(loaded=False)[0], None)
    assert "Loaded on" not in said and "⚠" not in "".join(rows.values()), surface


@pytest.mark.parametrize("surface,page", LOADED_PAGES)
async def test_one_press_on_the_warned_row_resumes_it(surface, page) -> None:
    """DEC-169: the warning is the row's own words, so nothing asks first."""
    backend, sessions = _loaded_backend()
    await page(backend, "open some")
    (command,) = sessions.commands
    assert str(command.conversation.summary.reference) == f"c-{2:020d}", surface
