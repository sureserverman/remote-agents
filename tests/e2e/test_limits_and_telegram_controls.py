"""Drive the owner controls through Telegram, Textual, SQLite and a private tmux socket."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from backends import backend_for
from fake_telegram import FakeChat
from owned_sockets import owned_socket
from test_telegram_fake_backend import _button
from textual.widgets import OptionList

from remote_agents.adapters.agents.catalogue import ProfileConversationCatalogue
from remote_agents.adapters.agents.codex import descriptor
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.panes import LimitsPane
from remote_agents.application.commands import LaunchCommand
from remote_agents.application.conversations import ConversationService
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import SessionService
from remote_agents.domain.models import ProfileId, ProjectId, SessionState
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_usage import (
    AgentLimits,
    LimitsAbsence,
    ResetGrant,
    ResetInventory,
    UsageWindow,
)


async def test_controls_keep_the_neighbor_alive_through_a_guarded_replacement(tmp_path):
    profile = ProfileId("codex")
    project = ProjectId("fixture")
    folder = tmp_path / "project"
    folder.mkdir()
    flag = tmp_path / "ask-on-start"
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "panes" / "codex"
    agent = Path(__file__).parent / "fake_agents" / "fresh_codex.py"
    menu = fixtures / "dialog_hooks_review_0171.txt"
    runner = AsyncTmuxRunner()
    socket = owned_socket()
    gateway = TmuxGateway(socket, runner, intent_directory=tmp_path / "intents")
    codex = descriptor()
    keys = next(p.graceful_keys for p in closed_profiles() if p.profile_id == profile)

    async def current_set(path, count):
        # 4 is the review's own set; 0 is the read-back after a trust (nothing left pending).
        assert path == folder and count in (4, 0)
        return "fixture-configured-set" if count else "fixture-nothing-pending"

    hook = replace(codex.composer.hook_review, current_set=current_set)
    terminal = TmuxTerminal(
        gateway,
        {project: folder},
        {},
        startup_timeout=5.0,
        composers={"codex": replace(codex, composer=replace(codex.composer, hook_review=hook))},
        profile_factories={
            profile: lambda sid, remote, _server: LaunchProfile(
                sys.executable,
                (sys.executable, str(agent), str(flag), str(menu)),
                {"PATH": os.environ["PATH"]},
                "READY",
                keys,
            )
        },
    )
    db = open_database(tmp_path / "sessions.sqlite")
    service = SessionService(SQLiteSessionStore(db), terminal, project_paths={project: folder})

    async def limits():
        due = datetime(2027, 1, 1, 12, tzinfo=UTC)
        grants = (ResetGrant("Weekly", 2, due, True), ResetGrant("Session", 1, None, True))
        return (
            AgentLimits(
                profile, inventory=ResetInventory(datetime.now(UTC), "fixture", 3, grants, True)
            ),
        )

    backend = backend_for(
        sessions=service,
        limits=limits,
        projects=object(),
        conversations=ConversationService(ProfileConversationCatalogue({})),
        catalogue=(CatalogProject(str(project), "Demo", "tests", "Registered"),),
    )
    bot = build_private_bot(7, 11, backend=backend)
    chat = FakeChat()

    def board():
        return chat.messages[bot.view.anchor()]

    async def press(label):
        await bot.callback(chat.press(_button(board(), label)), None)

    try:
        source, neighbor = [
            (await service.launch(LaunchCommand(project, profile, key))).record
            for key in ("source", "neighbor")
        ]
        await bot.text(chat.message_update("Sessions"), None)
        keyboard = next(
            m.reply_markup.to_dict()
            for m in chat.bot_messages
            if hasattr(m.reply_markup, "keyboard")
        )
        assert keyboard["is_persistent"] and keyboard["resize_keyboard"]
        assert [[k["text"] for k in row] for row in keyboard["keyboard"]] == [
            ["🗂️ Sessions", "📊 Limits"],
            ["📁 Projects", "⚙️ Settings"],
        ]
        print("Keyboard", json.dumps(keyboard, ensure_ascii=False))
        await press("Demo · Codex · regular · #1")
        await press("More")
        await press("Rename")
        await bot.text(chat.message_update("Limits"), None)
        phone = board().text
        app = LimitsPane(TuiContext(backend=backend, profiles=(), attach_argv=lambda _: ()))
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            pane = app.screen.query_one("#limits-pane", OptionList)

            def paint() -> str:
                return "\n".join(pane.render_line(i).text.rstrip() for i in range(pane.size.height))

            closed = paint()
            # Closed, a row says nothing of its inventory; Enter on it opens the grants (R12).
            row = f"limits:row:{profile}"
            pane.focus()
            pane.highlighted = pane.get_option_index(row)
            await pilot.press("enter")
            await pilot.pause()
            painted = paint()
        assert "3 resets" not in closed and "banked" not in closed
        for fact in ("Weekly × 2", "Session", "no expiry", "3 resets"):
            assert fact in painted
        # The phone words a grant of one without the count: `• no expiry — Session`.
        for fact in ("Weekly × 2", "no expiry — Session", "3 banked resets"):
            assert fact in phone
        print("TUI pane", closed.strip(), painted.strip(), sep="\n")
        print("Telegram Limits", phone, sep="\n")
        await press("Return to input")
        await bot.text(chat.message_update("Work in progress"), None)
        assert (
            await service.fresh_source(source.session_id)
        ).display.custom_label == "Work in progress"
        await bot.text(chat.message_update("Sessions"), None)
        await press("Demo · Codex · regular · #1")
        # One press acts (DEC-169): the card's button replaces, and its result names the
        # folder and the permissions the question used to show.
        flag.touch()
        await press("More")
        confirm = _button(board(), "Fresh session")
        await bot.callback(chat.press(confirm), None)
        result = board().text
        assert str(folder) in result and "ermissions" in result
        assert "4 hooks are new or changed" in result
        records = await service.list_sessions()
        assert len(records) == 3 and all(r.state is SessionState.RUNNING for r in records)
        successor = next(
            r for r in records if r.session_id not in {source.session_id, neighbor.session_id}
        )
        await bot.callback(chat.press(confirm), None)
        answered = Path(f"{flag}.answered")
        trust = _button(board(), "Trust all and continue")
        await bot.callback(chat.press(trust), None)
        assert "Codex trusted the reviewed hooks" in board().text
        assert answered.read_text() == "2\n"
        print("Trust", board().text.split("\n")[0])
        await bot.callback(chat.press(trust), None)
        assert answered.read_text() == "2\n"
        finish = _button(board(), "Finish replacement")
        await bot.callback(chat.press(finish), None)
        assert "closed" in board().text and "#3" in board().text
        await bot.callback(chat.press(finish), None)
        # A second session started on a review, answered the other way.
        extra = (await service.launch(LaunchCommand(project, profile, "extra"))).record
        await bot.text(chat.message_update("Sessions"), None)
        await press(f"Demo · Codex · regular · #{extra.display.sequence}")
        assert "4 hooks are new or changed" in board().text
        decline = _button(board(), "Continue without trusting")
        await bot.callback(chat.press(decline), None)
        assert "continued without trusting" in board().text
        assert answered.read_text() == "2\n3\n"
        print("Decline", board().text.split("\n")[0])
        await bot.callback(chat.press(decline), None)
        assert answered.read_text() == "2\n3\n"
        states = {r.session_id: r.state for r in await service.list_sessions()}
        assert states == {
            source.session_id: SessionState.ENDED,
            neighbor.session_id: SessionState.RUNNING,
            successor.session_id: SessionState.RUNNING,
            extra.session_id: SessionState.RUNNING,
        }
        for record in (neighbor, successor, extra):
            assert await terminal.pane_idle(record.session_id)
        print("Session outcomes", {str(k): v.value for k, v in states.items()})
    finally:
        for record in await service.list_sessions():
            if await terminal.inspect(record.session_id):
                await gateway.destroy(record.session_id)
        db.close()


def test_operator_guidance_exposes_the_current_hook_and_fresh_routes():
    guide = (Path(__file__).resolve().parents[2] / "docs/operator-runbook.md").read_text()
    assert "Telegram cannot approve, deny, or otherwise answer it" not in guide
    for label in ("Continue without trusting", "Finish replacement", "Fresh session…"):
        assert label in guide


async def test_opencode_account_limits_render_on_phone_and_console_without_hiding_neighbors():
    import re
    from html import unescape

    now = datetime.now(UTC)
    resets = now + timedelta(hours=1)
    weekly_reset = now + timedelta(days=2)
    budget_reset = now + timedelta(days=5)

    async def limits():
        return (
            AgentLimits(ProfileId("codex"), absence=LimitsAbsence.UNREADABLE),
            AgentLimits(
                ProfileId("opencode"),
                (
                    UsageWindow("rolling", 12.0, resets),
                    UsageWindow("weekly", 61.0, weekly_reset),
                    UsageWindow("Console budget", 25.0, budget_reset),
                ),
                observed_at=now,
                stale_source="OpenCode API",
                live=True,
            ),
        )

    backend = backend_for(
        sessions=object(),
        projects=object(),
        catalogue=(),
        refresh_catalogue=lambda: (),
        limits=limits,
    )
    bot = build_private_bot(
        7,
        11,
        backend=backend,
        profiles=(
            ProfileAvailability("codex", True),
            ProfileAvailability("opencode", True),
        ),
    )
    chat = FakeChat()
    await bot.limits_command(chat.message_update("/limits"), None)
    phone = unescape(re.sub(r"<[^>]+>", "", chat.messages[bot.view.anchor()].text))
    assert "opencode" in phone and "via OpenCode API" in phone
    assert "rolling" in phone and "12%" in phone and "weekly" in phone and "61%" in phone
    assert "Console budget" in phone and "25%" in phone and "↻" in phone
    assert "codex" in phone and "unreadable" in phone

    app = LimitsPane(
        TuiContext(
            backend=backend,
            profiles=(
                ProfileAvailability("codex", True),
                ProfileAvailability("opencode", True),
            ),
            attach_argv=lambda _: (),
        )
    )
    async with app.run_test(size=(120, 32)) as pilot:
        await pilot.pause()
        pane = app.screen.query_one("#limits-pane", OptionList)

        def paint() -> str:
            return "\n".join(pane.render_line(i).text.rstrip() for i in range(pane.size.height))

        pane.focus()
        pane.highlighted = pane.get_option_index("limits:row:opencode")
        await pilot.press("enter")
        await pilot.pause()
        console = paint()
    for fact in (
        "opencode",
        "via OpenCode API",
        "rolling",
        "12%",
        "weekly",
        "61%",
        "Console budget",
        "25%",
        "↻",
        "codex",
        "unreadable",
    ):
        assert fact in console, (fact, console)
