"""The Sessions list, the card with its two keyboards, and Limits, as the redesign drew them."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from backends import SessionUseCaseDouble, backend_for
from bot_goldens import golden_keys, golden_text, keys
from test_limits_golden import READ_AT
from test_limits_golden import ROWS as LIMITS

from remote_agents.adapters.telegram import sessions as sessions_module
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.telegram.sessions import SessionScreens, fact_lines
from remote_agents.application.ask_answers import AskReading
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.session_actions import NOTE_ROLLOVER, ROLLOVER, StopFailure
from remote_agents.application.session_views import LimitRow, SessionGit
from remote_agents.domain.cli_generation import CliGeneration
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.ports.agent_control import PendingPermission
from remote_agents.ports.agent_usage import AgentUsage, ContextWindow, SessionSpend
from remote_agents.ports.chat_view import GuidedEntry
from remote_agents.ports.git_checkout import GitSummary

OWNER, CHAT = 7, 11
GLYPHS = {"claude": "✳️", "codex": "🔷", "opencode": "🔺", "cursor-agent": "🔶"}
NAMES = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode", "cursor-agent": "Grok"}
LOADED = datetime.now(UTC)
SAID = "Tests pass on the rollover branch. Next I will re-take the limits golden files."


def _record(number: int, project: str, agent: str, state: SessionState, **age: int):
    return SessionRecord(
        SessionId.new(),
        ProjectId(project),
        ProfileId(agent),
        SessionDisplayIdentity(project, NAMES[agent], "regular", number),
        state,
        LOADED - timedelta(**age, seconds=1),
    )


CARD = replace(
    _record(7, "remote-agents", "claude", SessionState.RUNNING, hours=3),
    remote_control_state=RemoteControlState.ACTIVE,
)
ASKING = _record(8, "dotfiles", "codex", SessionState.RUNNING, minutes=12)
#: In the store's order, which is not the list's.
RECORDS = (
    CARD,
    _record(3, "homelab", "codex", SessionState.UNTRUSTED, minutes=3),
    ASKING,
    replace(
        _record(9, "api-gateway", "cursor-agent", SessionState.STARTING, minutes=1),
        cli_generation=CliGeneration("grok"),
    ),
    _record(5, "remote-agents", "claude", SessionState.FAILED, hours=10),
    _record(4, "dotfiles", "opencode", SessionState.PRESERVED, hours=15),
    _record(2, "homelab", "claude", SessionState.ORPHANED, days=2),
)
ASK = PendingPermission(
    "r1", "shell command", ("git push origin rollover-limit",), save=("git push *",)
)


class _Sessions(SessionUseCaseDouble):
    def __init__(self, records=RECORDS, ask: PendingPermission | None = None) -> None:
        # Aged from this test on: a long run draws these minutes after the file was loaded.
        waited = datetime.now(UTC) - LOADED
        self.records = tuple(replace(r, created_at=r.created_at + waited) for r in records)
        self.ask = ask

    async def list_sessions(self):
        return self.records

    async def refresh_readiness(self):
        return self.records

    async def running_turn(self, session_id):
        return datetime.now(UTC) if session_id == CARD.session_id else None

    async def working(self, session_id):
        return session_id == CARD.session_id

    async def waiting_ask(self, session_id, *, shown=None):
        return AskReading(self.ask if session_id == ASKING.session_id else None)

    def compacts(self, _profile_id):
        return True


class _Relay:
    def pending(self, _session_id):
        return None


class _Permissions:
    profiles = frozenset()

    def live_choices(self, _profile_id):
        return ("any",)


class _Rollovers:
    async def offered(self, _record, _switch):
        return (ROLLOVER, NOTE_ROLLOVER)

    async def marks(self, *_args, **_kwargs):
        return {}


async def _usage(session_id):
    if session_id != CARD.session_id:
        raise OSError("no figure")  # a failed read draws no line; None would say there is none yet
    return AgentUsage(ContextWindow(124_000, 200_000, limit_declared=True))


async def _git(session_id):
    if session_id != CARD.session_id:
        return None
    return SessionGit(GitSummary("ra/3f2a1b2c", 6, 182, 74, 0, False), shared=False)


async def _words(session_ids):
    return {str(CARD.session_id): SAID} if str(CARD.session_id) in session_ids else {}


async def _reason(session_id):
    return "a question" if session_id == ASKING.session_id else None


def _bot(monkeypatch, sessions: _Sessions | None = None, limits=LIMITS, **backend):
    bot = build_private_bot(
        OWNER,
        CHAT,
        backend=replace(
            backend_for(
                sessions=sessions or _Sessions(),
                usage=_usage,
                git_summary=_git,
                last_words=_words,
                waiting_reason=_reason,
                rollovers=_Rollovers(),
                schedules=object(),
            ),
            permission_presets=_Permissions(),
            **backend,
        ),
        profiles=(ProfileAvailability("claude", True, None),),
        glyphs=GLYPHS,
        message_relay=_Relay(),
        relayable=frozenset({"claude", "codex"}),
    )

    async def rows(self):
        return limits

    async def attachable(self, record):
        return record.session_id == CARD.session_id

    monkeypatch.setattr(SessionScreens, "_account_rows", rows)
    monkeypatch.setattr(SessionScreens, "_attach_row_is_offered", attachable)
    monkeypatch.setattr(sessions_module, "read_time", lambda: READ_AT)
    return bot


async def test_a_card_with_a_spend_is_the_golden_and_one_line(monkeypatch) -> None:
    async def usage(session_id):
        return replace(await _usage(session_id), spend=SessionSpend(412_000, 38_000, 1.84))

    screen = await _bot(monkeypatch, usage=usage).sessions._detail_reply(str(CARD.session_id))

    above = "<code>         124k / 200k declared</code>\n"
    used = "<code>Used: 412k in, 38k out · $1.84</code>\n"
    assert screen.text == golden_text("session-card").replace(above, above + used)
    assert keys(screen.keyboard) == golden_keys("session-card")


async def test_the_sessions_list_is_the_golden(monkeypatch) -> None:
    fifth = LimitRow("pi", (), None, None, absence="no reading yet")
    screen = await _bot(monkeypatch, limits=(*LIMITS, fifth)).sessions._sessions_reply()

    assert screen.text == golden_text("sessions")
    assert keys(screen.keyboard) == golden_keys("sessions")


async def test_the_list_pages_with_its_page_in_the_title_and_attention_first(monkeypatch) -> None:
    bot = _bot(monkeypatch)
    bot.session_page_size = 3

    first = await bot.sessions._sessions_reply()
    second = await bot.sessions._sessions_reply(2)

    title = "🗂️ <b>Sessions</b> · 7 · page"
    assert first.text.startswith(f"{title} 1/3\n\n🔴 <b>Needs attention</b> · 3\n")
    assert "Active" not in first.text
    assert keys(first.keyboard)[-2:] == ["Next ›", "⏰ Schedules"]
    # The heading counts the whole listing, not the page.
    assert second.text.startswith(f"{title} 2/3\n\n🟢 <b>Active</b> · 2\n")
    assert keys(second.keyboard)[-2:] == ["‹ Prev | Next ›", "⏰ Schedules"]


async def test_an_empty_list_keeps_its_limits_and_schedules(monkeypatch) -> None:
    screen = await _bot(monkeypatch, _Sessions(())).sessions._sessions_reply()

    assert screen.text.startswith("🗂️ <b>Sessions</b> · 0\n\nNothing is running.\n\n<b>Limits</b>")
    assert keys(screen.keyboard) == ["⏰ Schedules"]


async def test_no_live_reading_leaves_the_limits_lines_out(monkeypatch) -> None:
    silent = tuple(replace(row, stale_for="3h") for row in LIMITS)
    screen = await _bot(monkeypatch, limits=silent).sessions._sessions_reply()

    assert "Limits" not in screen.text


async def test_a_renamed_session_keeps_its_name_in_the_list_and_on_the_card(monkeypatch) -> None:
    named = replace(CARD, display=replace(CARD.display, custom_label="a <b> & c"))
    bot = _bot(monkeypatch, _Sessions((named,)))

    listed = await bot.sessions._sessions_reply()
    card = await bot.sessions._detail_reply(str(named.session_id))

    assert "✳️ <b>#7 remote-agents · a &lt;b&gt; &amp; c</b> — 3h" in listed.text
    assert "✳️ <b>remote-agents</b> · Claude · a &lt;b&gt; &amp; c <b>#7</b>\n" in card.text
    assert keys(listed.keyboard)[0] == "✳️ #7 remote-agents"


async def test_the_card_and_its_second_keyboard_are_the_goldens(monkeypatch) -> None:
    async def origin(self, _session_id):
        return None

    monkeypatch.setattr(_Sessions, "fresh_origin", origin)
    bot = _bot(monkeypatch)
    value = str(CARD.session_id)

    card = await bot.sessions._detail_reply(value)
    more = await bot.sessions._detail_reply(value, more=True)

    assert card.text == golden_text("session-card")
    assert keys(card.keyboard) == golden_keys("session-card")
    assert more.text == golden_text("session-card-more")
    assert keys(more.keyboard) == golden_keys("session-card-more")


async def test_a_card_with_a_permission_request_is_the_golden(monkeypatch) -> None:
    bot = _bot(monkeypatch, _Sessions(ask=ASK))

    card = await bot.sessions._detail_reply(str(ASKING.session_id))

    assert card.text == golden_text("session-card-ask")
    assert keys(card.keyboard) == golden_keys("session-card-ask")


@pytest.mark.parametrize("record", RECORDS, ids=lambda record: str(record.state))
async def test_the_state_is_explained_for_every_state_but_a_running_one(
    monkeypatch, record
) -> None:
    from html import escape

    from remote_agents.application.session_actions import explain_state

    card = await _bot(monkeypatch).sessions._detail_reply(str(record.session_id))

    said = escape(explain_state(record.state, record.orphan_provenance)) in card.text
    assert said is (record.state is not SessionState.RUNNING)


def test_a_long_fact_breaks_at_a_separator_and_a_short_one_does_not() -> None:
    assert fact_lines("git", "main · clean") == ["git      main · clean"]
    assert fact_lines("git", "a" * 20 + " · " + "b" * 20 + " · c") == [
        "git      " + "a" * 20,
        "         " + "b" * 20 + " · c",
    ]
    # Nothing to break at: the phone wraps it.
    assert fact_lines("folder", "x" * 60) == ["folder   " + "x" * 60]


async def test_the_limits_screen_is_the_golden(monkeypatch) -> None:
    screen = await _bot(monkeypatch).sessions.limits_reply()

    local = READ_AT.astimezone().strftime("%H:%M")
    assert screen.text == golden_text("limits").replace("read 22:36", f"read {local}")
    assert keys(screen.keyboard) == golden_keys("limits")


async def test_force_stop_asks_first_as_the_golden_does(monkeypatch) -> None:
    bot = _bot(monkeypatch)
    more = await bot.sessions._detail_reply(str(CARD.session_id), more=True)
    (force,) = [b for row in more.keyboard for b in row if "Force stop" in b.text]

    asked = await bot.sessions._force_confirm_reply(force.callback_data, 5)

    assert asked.text == golden_text("confirm-force-stop")
    assert keys(asked.keyboard) == golden_keys("confirm-force-stop")


async def test_force_stop_still_says_what_is_known_of_a_session_that_is_not_running(
    monkeypatch,
) -> None:
    from html import escape

    from remote_agents.application.session_actions import explain_state

    failed = RECORDS[4]
    bot = _bot(monkeypatch)
    more = await bot.sessions._detail_reply(str(failed.session_id), more=True)
    (force,) = [b for row in more.keyboard for b in row if "Force stop" in b.text]

    asked = await bot.sessions._force_confirm_reply(force.callback_data, 5)

    assert asked.text.endswith("\n" + escape(explain_state(failed.state, None)))


async def test_a_stop_leads_the_list_with_what_it_did(monkeypatch) -> None:
    left = _Sessions(tuple(record for record in RECORDS if record is not CARD))
    ended = await _bot(monkeypatch, left).sessions._stop_outcome_landing("graceful", CARD)
    failure = StopFailure("graceful_timeout", "The agent did not exit in time.", "Try Force stop.")
    kept = await _bot(monkeypatch).sessions._stop_outcome_landing("graceful", CARD, failure)

    lead, _, _ = golden_text("result-stopped").partition("\n<i>")
    assert ended.text.startswith(f"{lead}\n\n🔴 <b>Needs attention</b>")
    assert kept.text.startswith(golden_text("result-not-stopped") + "\n\n🗂️ <b>Sessions</b> · 7")


async def test_an_old_button_is_told_so_over_the_screen_as_it_is(monkeypatch) -> None:
    sessions = _bot(monkeypatch).sessions
    lead = golden_text("result-stale") + "\n\n"

    assert (await sessions._stale_reply()).text.startswith(lead + "🗂️ <b>Sessions</b>")
    card = await sessions._stale_reply(str(CARD.session_id))
    assert card.text == lead + golden_text("session-card")
    gone = await sessions._stale_reply(str(SessionId.new()))
    assert gone.text.startswith("⚠️ <b>That session has ended.</b>\n\n🗂️ <b>Sessions</b>")


async def test_the_rename_step_and_the_wait_for_a_stop_are_the_goldens(monkeypatch) -> None:
    bot, value = _bot(monkeypatch), str(CARD.session_id)
    step = await bot._entry_screen(GuidedEntry("session.rename", value))
    waits = await bot._pending_screen("graceful", f"{value}:claude")

    assert step.text == golden_text("step-rename") and keys(step.keyboard) == golden_keys(
        "step-rename"
    )
    assert waits.text == golden_text("pending-stop") and waits.keyboard == ()
