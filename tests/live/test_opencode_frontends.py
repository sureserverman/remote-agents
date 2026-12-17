"""Real OpenCode 2 and local model. Fake Telegram transport and Textual's headless pilot."""

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from backends import backend_for
from fake_telegram import FakeChat
from opencode_parity import EvidenceWriter, cli_version, measured_controls
from textual.widgets import Input, OptionList
from tui_feedback import announcements

from live import test_opencode_parity as drill
from remote_agents.adapters.agents.opencode.control import OpenCodeControl
from remote_agents.adapters.agents.opencode.server import OpenCodeServer
from remote_agents.adapters.agents.registry import install_agent_hooks
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.migrations import MIGRATIONS
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.tmux.fake import FakeTerminal
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import SessionService
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.profiles import closed_profiles
from remote_agents.ports.agent_control import PermissionAnswer

pytestmark = pytest.mark.live_acceptance

_EXISTING = CatalogProject("opaque-existing", "existing", "infra", "Registered")


def _app(sessions: SessionService) -> RemoteAgentsTui:
    backend = backend_for(
        sessions=sessions,  # type: ignore[arg-type]
        projects=object(),  # type: ignore[arg-type]
        refresh_catalogue=lambda: (_EXISTING,),
        catalogue=(_EXISTING,),
    )
    return RemoteAgentsTui(
        TuiContext(
            backend=backend,
            profiles=(ProfileAvailability("opencode", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


def _rows(app: RemoteAgentsTui) -> list[str]:
    return [str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options]


async def run(root, *, queue_only=False):
    home = root / "home"
    project = root / "project"
    home.mkdir(mode=0o700)
    project.mkdir()
    env = {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        "TMUX_TMPDIR": str(root),
    }
    exe = Path(shutil.which("opencode"))
    version = cli_version(exe)
    assert version == "opencode v2.5.1"
    profile = ProfileId("opencode")
    sid = SessionId.new()
    model = drill._Model()
    mock = ThreadingHTTPServer(("127.0.0.1", 0), model.handler())
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    config = drill._settings(home, mock.server_port)
    spool = home / "activity"
    install_agent_hooks(
        config, provider="opencode", executable=Path(sys.executable), activity_directory=spool
    )
    definition = next(p for p in closed_profiles() if p.profile_id == profile)
    owner = OpenCodeServer(exe, home, env)
    db = open_database(root / "state.sqlite3", migrations=MIGRATIONS)
    store = SQLiteSessionStore(db)
    writes = []
    measurements = []

    class Control(OpenCodeControl):
        async def answer_form(self, session_id, form_id, answer, *, expected):
            writes.append(("submit", form_id, dict(answer)))
            return await super().answer_form(session_id, form_id, answer, expected=expected)

        async def cancel_form(self, session_id, form_id, *, expected):
            writes.append(("cancel", form_id, {}))
            return await super().cancel_form(session_id, form_id, expected=expected)

        async def answer_permission(self, session_id, request_id, answer, *, expected):
            writes.append(("decide", request_id, answer))
            return await super().answer_permission(
                session_id, request_id, answer, expected=expected
            )

    control = Control(owner, spool)
    service = SessionService(store, FakeTerminal(), control={profile: control})
    await store.save(
        SessionRecord(
            sid,
            ProjectId("p" * 24),
            profile,
            SessionDisplayIdentity("Probe", "OpenCode", "regular", 1),
            SessionState.RUNNING,
            datetime.now(UTC),
        )
    )

    def tmux(*args):
        return subprocess.run(
            ["tmux", "-S", str(root / "test.sock"), *args],
            cwd=project,
            env=env,
            capture_output=True,
            timeout=12,
        )

    async def send(prompt):
        assert tmux("send-keys", prompt, "Enter").returncode == 0

    async def idle():
        await drill._wait(lambda: idle_now(), timeout=20, why="not idle")
        await asyncio.sleep(0.55)

    async def idle_now():
        return await control.working(sid) is False

    async def form():
        await send("form")
        current = await drill._wait(
            lambda: control.pending_form(sid), timeout=20, why="form missing"
        )
        assert len(current.fields) == 2
        return current

    async def telegram():
        chat = FakeChat(chat_id=11, owner_id=7)
        bot = build_private_bot(
            7,
            11,
            backend=replace(backend_for(sessions=service), sessions=service),
            profiles=(ProfileAvailability("opencode", True, None),),
        )
        await bot.sessions_command(chat.message_update("/sessions"), None)
        anchor = chat.content_messages[0].message_id

        async def press(label):
            for row in chat.messages[anchor].reply_markup.inline_keyboard:
                for button in row:
                    if label in button.text:
                        await bot.callback(chat.press(button.callback_data), None)
                        return unescape(chat.messages[anchor].text)
            raise AssertionError("button absent: " + label)

        press.detail = await press("Probe")
        press.labels = [
            button.text
            for row in chat.messages[anchor].reply_markup.inline_keyboard
            for button in row
        ]

        async def type_answer(text):
            await bot.text(chat.message_update(text), None)
            return unescape(chat.messages[anchor].text)

        press.type_answer = type_answer
        return press

    try:
        launch = build_launch_profile(definition, exe, sid, env, version=version)
        address = await owner.ensure(sid, project, launch.environment)
        assert address
        launch = build_launch_profile(definition, exe, sid, env, version=version, server=address)
        env = launch.environment
        assert tmux("new-session", "-d", "-x", "100", "-y", "30", *launch.argv).returncode == 0
        await asyncio.sleep(2)
        if queue_only:
            return await _queue_checks(sid, service, control, telegram, tmux, model)
        await send("ask")
        first = await drill._wait(
            lambda: control.pending_permission(sid), timeout=20, why="ask missing"
        )
        stale = await telegram()
        valid = await telegram()
        assert "Answered:" in await valid("Allow once")
        await idle()
        await send("ask again")
        second = await drill._wait(
            lambda: control.pending_permission(sid), timeout=20, why="replacement missing"
        )
        assert second.request_id != first.request_id and second.resources == first.resources
        refusal = await stale("Allow once")
        assert "Nothing was sent" in refusal
        stale_wrote_nothing = len(writes) == 1
        untouched = await control.pending_permission(sid) == second
        assert stale_wrote_nothing and untouched
        valid = await telegram()
        assert "Answered:" in await valid("Allow once")
        assert len(writes) == 2 and writes[-1][1] == second.request_id
        measurements.append(
            (
                "actions.stale_replacement",
                "telegram",
                {
                    "stale_refusal": "Nothing was sent" in refusal,
                    "zero_write": stale_wrote_nothing,
                    "replacement_untouched": untouched,
                },
            )
        )
        await idle()
        writes.clear()
        request = await form()
        stale = await telegram()
        await stale("Answer question")
        press = await telegram()
        assert "Question 1 of 2" in await press("Answer question")
        assert "Question 2 of 2" in await press("Local machine")
        assert "Review your answers" in await press("Alpha")
        assert "Question 2 of 2" in await press("‹ Back")
        back_safe = not writes and request == await control.pending_form(sid)
        assert back_safe
        review = await press("Beta")
        assert "Beta" in review and "Local machine" in review
        assert "Answered." in await press("Submit answers")
        assert writes == [
            (
                "submit",
                request.form_id,
                {
                    request.fields[0].key: request.fields[0].options[0].value,
                    request.fields[1].key: request.fields[1].options[1].value,
                },
            )
        ]
        measurements.append(
            (
                "actions.form_paging",
                "telegram",
                {
                    "all_fields_reachable": len(writes[0][2]) == 2,
                    "back_submits_nothing": back_safe,
                },
            )
        )
        await idle()
        writes.clear()
        current = await form()
        assert current.form_id != request.form_id
        refusal = await stale("Dismiss question")
        assert (
            "Nothing was sent" in refusal
            and not writes
            and current == await control.pending_form(sid)
        )
        measurements.append(
            (
                "actions.form_dismiss",
                "telegram",
                {
                    "dismiss_settles_nothing": not writes,
                    "replacement_untouched": current == await control.pending_form(sid),
                },
            )
        )
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()

            async def choose(name):
                await app.screen.choose(name)
                await pilot.pause()

            await choose("form")
            assert "Question 1 of 2" in str(app.screen.query_one("#status").content)
            await choose("pick.0")
            await choose("pick.1")
            assert any("Beta" in row for row in _rows(app))
            await choose("reviewback")
            assert "Question 2 of 2" in str(app.screen.query_one("#status").content)
            back_safe = not writes and current == await control.pending_form(sid)
            assert back_safe
            await choose("pick.0")
            await choose("submit")
        expected = {f.key: f.options[0].value for f in current.fields}
        assert writes == [("submit", current.form_id, expected)]
        assert await control.pending_form(sid) is None
        measurements.append(
            (
                "actions.form_paging",
                "console",
                {
                    "all_fields_reachable": len(writes[0][2]) == 2,
                    "back_submits_nothing": back_safe,
                },
            )
        )
        await idle()
        writes.clear()
        old = await form()
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()
            await app.screen.choose("form")
            await pilot.pause()
            dismiss = await telegram()
            await dismiss("Answer question")
            assert "Dismissed the question." in await dismiss("Dismiss question")
            assert writes == [("cancel", old.form_id, {})]
            assert await control.pending_form(sid) is None
            await idle()
            new = await form()
            assert new.form_id != old.form_id
            await app.screen.choose("dismiss")
            await pilot.pause()
            assert "Nothing was sent" in str(app.screen.query_one("#status").content)
            untouched = await control.pending_form(sid) == new and len(writes) == 1
            assert untouched
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()
            await app.screen.choose("form")
            await pilot.pause()
            await app.screen.choose("dismiss")
            await pilot.pause()
        assert writes == [("cancel", old.form_id, {}), ("cancel", new.form_id, {})]
        assert await control.pending_form(sid) is None
        measurements.append(
            (
                "actions.form_dismiss",
                "console",
                {
                    "dismiss_settles_nothing": all(w[0] == "cancel" for w in writes),
                    "replacement_untouched": untouched,
                },
            )
        )
        for surface in ("telegram", "console"):
            await idle()
            writes.clear()
            entry = await form()
            assert entry.fields[0].custom
            value = "x" * 1000
            if surface == "telegram":
                press = await telegram()
                await press("Answer question")
                await press("Type your own answer")
                assert "up to 1000 characters" in await press.type_answer(value + "x")
                assert not writes
                # An invalid one-shot reply consumes its text binding. Reopen the live form.
                assert await control.pending_form(sid) == entry
                press = await telegram()
                await press("Answer question")
                await press("Type your own answer")
                assert "Question 2 of 2" in await press.type_answer(value)
                assert "Review your answers" in await press("Alpha")
                assert not writes and "Answered." in await press("Submit answers")
            else:
                app = _app(service)
                async with app.run_test() as pilot:
                    await app.show_detail(str(sid))
                    await pilot.pause()
                    await app.screen.choose("form")
                    await pilot.pause()
                    await app.screen.choose("type")
                    await pilot.pause()
                    field = app.screen.query_one("#filter", Input)
                    field.value = value + "x"
                    await pilot.press("enter")
                    await pilot.pause()
                    assert not writes
                    assert any(
                        "up to 1000 characters" in w for w in announcements(app, severity="warning")
                    )
                    await app.screen.choose("type")
                    await pilot.pause()
                    field = app.screen.query_one("#filter", Input)
                    field.value = value
                    await pilot.press("enter")
                    await pilot.pause()
                    assert "Question 2 of 2" in str(app.screen.query_one("#status").content)
                    await app.screen.choose("pick.0")
                    await pilot.pause()
                    assert not writes
                    await app.screen.choose("submit")
                    await pilot.pause()
            assert writes == [
                (
                    "submit",
                    entry.form_id,
                    {
                        entry.fields[0].key: value,
                        entry.fields[1].key: entry.fields[1].options[0].value,
                    },
                )
            ]
            assert await control.pending_form(sid) is None
            measurements.append(
                (
                    "actions.form_custom_entry",
                    surface,
                    {
                        "typed_answer_bound": writes[0][1] == entry.form_id,
                        "max_1000": len(writes) == 1
                        and len(writes[0][2][entry.fields[0].key]) == 1000,
                    },
                )
            )
        await idle()
        writes.clear()
        await send("multi form")
        multi = await drill._wait(
            lambda: control.pending_form(sid), timeout=15, why="multi missing"
        )
        assert multi.fields[0].type == "multiselect"
        press = await telegram()
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()
            rows = _rows(app)
        pane = {
            "telegram": "answer it in the pane" in await press("Answer question"),
            "console": any("answer it in its pane" in row for row in rows)
            and not any("Answer question" in row for row in rows),
        }
        for surface, only in pane.items():
            assert only and not writes and await control.pending_form(sid) == multi, (
                surface,
                press.detail,
                press.labels,
                rows,
            )
            measurements.append(
                (
                    "actions.form_multi_select_pane_only",
                    surface,
                    {"pane_only": only, "no_keyed_guess": not writes},
                )
            )
        assert await service.cancel_form(sid, multi.form_id, expected=multi)
        await idle()
        writes.clear()

        def capture():
            return tmux("capture-pane", "-p").stdout.decode()

        async def shown(text):
            await drill._wait(
                lambda: asyncio.sleep(0, result=text in capture()),
                timeout=12,
                why="native prompt missing " + text,
            )
            return capture()

        async def pending(text):
            await send(text)
            ask = await drill._wait(
                lambda: control.pending_permission(sid), timeout=15, why="missing approval"
            )
            await shown("Permission required")
            return ask

        async def decide(*keys):
            assert tmux("send-keys", *keys, "Enter").returncode == 0
            await idle()
            assert await control.pending_permission(sid) is None

        huge = await pending("huge ask")
        assert len(huge.resources[0]) > 1500
        press = await telegram()
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()
            rows = _rows(app)
        for surface, labels, only in (
            ("telegram", press.labels, "Open the pane" in press.detail),
            ("console", rows, "Permission required" in capture()),
        ):
            no_buttons = not any(
                choice in label
                for label in labels
                for choice in ("Allow once", "Always allow", "Reject")
            )
            assert only and no_buttons and not writes
            measurements.append(
                (
                    "actions.incomplete_or_oversized_command",
                    surface,
                    {"pane_only": only, "no_buttons": no_buttons},
                )
            )
        await decide("Right", "Right")
        once = await pending("ask native")
        review = await shown("$ echo proof")
        assert "Allow once" in review and once.resources[0] == "echo proof"
        await decide()
        await shown("ask final")
        replacement = await pending("ask new")
        assert replacement.request_id != once.request_id
        stale = await service.answer_permission(
            sid, once.request_id, PermissionAnswer.ONCE, expected=once
        )
        untouched = await control.pending_permission(sid) == replacement
        assert not stale and untouched and not writes
        measurements.append(
            (
                "actions.stale_replacement",
                "console",
                {
                    "stale_refusal": not stale,
                    "zero_write": not writes,
                    "replacement_untouched": untouched,
                },
            )
        )
        measurements.append(
            (
                "actions.permission_once",
                "console",
                {
                    "decision_once": replacement.request_id != once.request_id,
                    "stale_zero_write": not writes,
                    "full_review": once.resources[0] in review,
                },
            )
        )
        await decide("Right", "Right")
        reject = await pending("reject")
        assert reject.resources[0] in await shown("$ touch rejected-sentinel")
        await decide("Right", "Right")
        rejected = await shown("interrupted")
        assert not (project / "rejected-sentinel").exists()
        measurements.append(
            (
                "actions.permission_reject",
                "console",
                {
                    "decision_reject": "interrupted" in rejected,
                    "zero_side_effect": not (project / "rejected-sentinel").exists(),
                },
            )
        )
        always = await pending("always")
        assert always.resources[0] in await shown("$ echo always")
        assert tmux("send-keys", "Right").returncode == 0
        save = await shown("following patterns")
        assert always.save and all(pattern in save for pattern in always.save)
        await decide()
        await shown("always final")
        await send("ask saved rule")
        await drill._wait(
            lambda: asyncio.sleep(0, result=any("ask saved rule" in line for line in model.seen)),
            timeout=12,
            why="follow-up missing",
        )
        await idle()
        saved_rule = await control.pending_permission(sid) is None and "ask final" in capture()
        assert saved_rule and any("ask saved rule" in text for text in model.tool_results)
        measurements.append(
            (
                "actions.permission_always",
                "console",
                {
                    "decision_always": saved_rule,
                    "save_pattern_shown": always.save[0] in save,
                },
            )
        )
    finally:
        model.release_slow.set()
        tmux("kill-server")
        await owner.stop(sid)
        mock.shutdown()
        mock.server_close()
        db.close()
        assert not owner._path(sid).exists()
    return measurements


async def test_live_frontend_decisions():
    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires installed OpenCode")
    with tempfile.TemporaryDirectory(prefix="oc-forms-") as scratch:
        measured = await run(Path(scratch))
    output = os.environ.get("RA_OPENCODE_PARITY_EVIDENCE")
    if not output:
        return
    writer = EvidenceWriter(Path(output), cli=drill.VERSION)
    for case, surface, facts in measured:
        assert all(facts.values())
        negative_key = {
            "actions.permission_once": "stale_zero_write",
            "actions.permission_always": "save_pattern_shown",
            "actions.permission_reject": "zero_side_effect",
            "actions.stale_replacement": "zero_write",
            "actions.form_multi_select_pane_only": "no_keyed_guess",
            "actions.incomplete_or_oversized_command": "no_buttons",
            "actions.form_paging": "back_submits_nothing",
            "actions.form_dismiss": "replacement_untouched",
            "actions.form_custom_entry": "max_1000",
        }[case]
        writer.write(
            case,
            surface,
            facts,
            controls=measured_controls(
                positive=all(value for key, value in facts.items() if key != negative_key),
                negative=facts[negative_key],
            ),
        )


async def _queue_checks(sid, service, control, telegram, tmux, model):
    from unittest.mock import patch

    from remote_agents.adapters.agents.opencode.api import OpenCodeApi
    from remote_agents.application.session_queue import QueueMutation

    def draft():
        return "saved draft" in tmux("capture-pane", "-p").stdout.decode()

    assert tmux("send-keys", "slow", "Enter").returncode == 0
    await drill._wait(
        lambda: asyncio.sleep(0, result=model.started_slow.is_set()),
        timeout=15,
        why="turn not held",
    )
    assert await control.working(sid) is True
    assert tmux("send-keys", "saved draft").returncode == 0
    await drill._wait(lambda: asyncio.sleep(0, result=draft()), timeout=5, why="draft missing")

    async def queued(token):
        assert await control.enqueue(sid, "old " + token, token=token, delivery="queue")
        rows = await service.queued(sid)
        assert rows and rows[-1].text == "old " + token
        return rows[-1]

    item = await queued("firstqueue")
    sibling = await queued("secondqueue")
    assert item.item_id != sibling.item_id
    api, root = await control._target(sid)
    assert isinstance(api, OpenCodeApi)
    code, listings = await api._request("GET", "/api/command")
    assert code == 200
    rows = listings["data"] if isinstance(listings, dict) else listings
    assert any(row["name"] == "review" for row in rows)
    mutable = all(set(row) == {"name", "description"} for row in rows)
    assert mutable
    route = f"/api/session/{root}/command"
    unknown, _ = await api._request(
        "POST", route, {"name": "no-such-provider-action", "text": "unused"}
    )
    invalid, _ = await api._request("POST", route, {"name": "review", "text": 17})
    assert (unknown, invalid) == (404, 400)
    assert draft()
    attempted = []
    original = api._request

    async def record(method, path, body=None):
        if method != "GET":
            attempted.append((method, path))
        return await original(method, path, body)

    api._request = record

    # A real held turn offers Cancel only. Inject a stale idle presentation below to
    # reach the replacement form without letting OpenCode drain the underlying queue.
    press = await telegram()
    assert not any("Replace" in label for label in press.labels)
    app = _app(service)
    async with app.run_test() as pilot:
        await app.show_detail(str(sid))
        await pilot.pause()
        assert not any("Replace queued" in label for label in _rows(app))

    async def replace_from(surface, value):
        if surface == "telegram":
            press = await telegram()
            await press("Replace it")
            said = await press.type_answer(value)
            return said, value in said
        app = _app(service)
        async with app.run_test() as pilot:
            await app.show_detail(str(sid))
            await pilot.pause()
            assert any("Replace queued" in label for label in _rows(app))
            await app.screen.choose("queue-replace")
            await pilot.pause()
            field = app.screen.query_one("#filter", Input)
            field.value = value
            await pilot.press("enter")
            await pilot.pause()
            return " ".join(announcements(app, severity="warning")), field.value == value

    async def idle(_):
        return False

    async def withheld():
        assert not attempted and await service.queued(sid) == (item, sibling)

    kept = []
    slash = []
    with patch.object(control, "working", idle):
        for surface in ("telegram", "console"):
            result, saved = await replace_from(surface, "withheld replacement")
            assert "could not be confirmed" in result and saved, result
            kept.append(saved)
            await withheld()
            result, _ = await replace_from(surface, "/review unused")
            assert "replacement was not sent" in result and draft(), result
            slash.append(draft())
            await withheld()
    steer = await service.replace_queued(sid, replace(item, delivery="steer"), "no steer")
    assert steer.mutation == QueueMutation.NOT_ATTEMPTED
    await withheld()
    no_surface_calls = not attempted
    mismatched = await service.cancel_queued(sid, replace(item, text="other"))
    assert mismatched.mutation == QueueMutation.CHANGED and not attempted
    cancelled = await service.cancel_queued(sid, item)
    matched = attempted == [("DELETE", f"/api/session/{root}/inbox/{item.item_id}")]
    assert (
        matched
        and cancelled.mutation == QueueMutation.UNCERTAIN
        and await service.queued(sid) == (sibling,)
    )
    assert "no longer listed" in cancelled.reason
    # OpenCode itself has no affirmative cancel. Fault-inject only that capability,
    # the idle read and a failed enqueue to exercise the shared partial-failure path.
    # The two actual DELETEs and both absence checks use the disposable server.
    more = await queued("thirdqueue")
    failures = []

    async def fail_enqueue(session, text, *, token, delivery):
        failures.append((session, text, delivery))
        return False

    partial = []
    with (
        patch.object(control, "working", idle),
        patch.object(control, "affirmative_cancellation", True),
        patch.object(control, "enqueue", fail_enqueue),
    ):
        for surface, expected in (("telegram", sibling), ("console", more)):
            value = "replacement " + surface
            said, saved = await replace_from(surface, value)
            assert (
                "old message was removed" in said and "replacement was not sent" in said and saved
            ), said
            assert attempted[-1] == ("DELETE", f"/api/session/{root}/inbox/{expected.item_id}")
            assert failures[-1] == (sid, value, "queue")
            partial.append(saved)
    assert len(failures) == 2 and await service.queued(sid) == () and draft()
    assert (
        attempted
        == [
            ("DELETE", f"/api/session/{root}/inbox/{item.item_id}"),
            ("POST", f"/api/session/{root}/prompt"),
            ("DELETE", f"/api/session/{root}/inbox/{sibling.item_id}"),
            ("DELETE", f"/api/session/{root}/inbox/{more.item_id}"),
        ]
        and model.started_slow.is_set()
        and await control.working(sid) is True
    )
    model.release_slow.set()
    await drill._wait(lambda: _idle(control, sid), timeout=15, why="queue did not settle")
    await asyncio.sleep(0.5)
    silent = not any(
        any(
            marker in line
            for marker in ("replacement", "no steer", "unused", "old ", "saved draft")
        )
        for line in model.seen
    )
    assert silent and draft()
    return {
        "queue.provider_cancel_uncertain": {
            "uncertain_not_cancelled": cancelled.mutation == QueueMutation.UNCERTAIN,
            "matched_item_only": matched,
            "no_prompt_duplication": silent,
        },
        "queue.provider_replace_withheld": {
            "withheld_before_delete": no_surface_calls,
            "text_kept_both_surfaces": all(kept),
            "steer_never_replaced": steer.mutation == QueueMutation.NOT_ATTEMPTED,
        },
        "queue.partial_failure": {
            "removed_not_replaced_reported": len(failures) == 2,
            "text_kept": all(partial),
        },
        "queue.preserved_draft": {
            "draft_preserved_on_refusal": draft(),
            "slash_refused_on_replacement": all(slash),
        },
        "queue.command_refusal_exception": {
            "measured": mutable,
            "no_surface_routes_command": no_surface_calls,
            "positive_covered": False,
            "refusal_exception": all(slash),
            "negative_controls_pass": (unknown, invalid) == (404, 400) and silent,
        },
    }


async def _idle(control, sid):
    return await control.working(sid) is False


async def test_live_queue_refusals(request):
    from opencode_parity import report_measurement

    if os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") != "1" or not shutil.which("opencode"):
        pytest.skip("requires installed OpenCode")
    with tempfile.TemporaryDirectory(prefix="oc-queue-") as scratch:
        measured = await run(Path(scratch), queue_only=True)
    for case, facts in measured.items():
        assert all(value for name, value in facts.items() if name != "positive_covered")
        report_measurement(
            request,
            case,
            facts,
            positive=measured["queue.provider_cancel_uncertain"]["matched_item_only"],
            negative=measured["queue.command_refusal_exception"]["negative_controls_pass"],
        )
