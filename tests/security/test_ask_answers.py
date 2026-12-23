"""Nothing but the owner's own press answers an agent's permission ask."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from ask_phone import ANSWERED, asked_phone
from ask_rule import ask_rule
from claude_ask import BASH, ClaudePane, ended, run_hook, until
from codex_ask import ASK, AskingDaemon, asking, codex_answers
from interrupt_pane import FIXTURES, InterruptPane

from remote_agents.adapters.agents.claude.ask_answer import ClaudeAskAnswers
from remote_agents.adapters.agents.cursor.ask_answer import GrokAskAnswers
from remote_agents.adapters.agents.turn_markers import FileTurnMarkers
from remote_agents.application.ask_answers import AskOutcome
from remote_agents.domain.models import SessionId, SessionState
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.agent_control import PermissionAnswer

SESSION = SessionId.new()


class _Closing(ClaudePane):
    """Closes its question as soon as an answer is left, as Claude does."""

    def __init__(self, activity: Path) -> None:
        super().__init__()
        self.ask = activity / "asks" / f"{SESSION}.ask"

    async def shows_dialog(self, _session_id) -> bool:
        return self.ask.exists()


async def test_claude_prints_a_decision_for_one_press_on_the_ask_that_was_shown(tmp_path) -> None:
    """Through the application rule: reading answers nothing, a press on an ask that has been
    replaced answers nothing, and the second press on the right one is dropped."""
    held = tmp_path / "asks" / f"{SESSION}.ask"
    FileTurnMarkers(tmp_path).start(str(SESSION), owner=BASH["session_id"])
    rule = ask_rule(ClaudeAskAnswers(tmp_path, _Closing(tmp_path), closed_within=1.0))

    first = run_hook(tmp_path, SESSION)
    until(held.exists)
    old = (await rule.read(SESSION)).pending
    number = held.stat().st_ino
    second = run_hook(tmp_path, SESSION, {**BASH, "tool_input": {"command": "rm -r c"}})
    until(lambda: held.exists() and held.stat().st_ino != number)
    try:
        assert ended(first) == b""
        assert await rule.answer(SESSION, old, PermissionAnswer.ONCE) is AskOutcome.GONE
        new = (await rule.read(SESSION)).pending
        assert new.resources == ("rm -r c",) and second.poll() is None

        assert await rule.answer(SESSION, new, PermissionAnswer.REJECT) is AskOutcome.ANSWERED
        assert await rule.answer(SESSION, new, PermissionAnswer.ONCE) is not AskOutcome.ANSWERED
        decision = json.loads(ended(second))["hookSpecificOutput"]["decision"]
        assert decision["behavior"] == "deny"
    finally:
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.communicate()
    assert not list((tmp_path / "asks").iterdir()), "no answer is left for a later ask"


async def test_codex_gets_one_reply_for_one_press_on_the_request_that_was_shown() -> None:
    async with AskingDaemon(ASK) as daemon:
        rule = ask_rule(codex_answers(daemon))
        old = (await rule.read(SESSION)).pending
        daemon.asks = [{**asking(command="rm -r c", itemId="c2"), "id": 4}]
        assert await rule.answer(SESSION, old, PermissionAnswer.ONCE) is AskOutcome.GONE
        new = (await rule.read(SESSION)).pending
        assert new.resources[-1] == "rm -r c" and daemon.replies == []

        assert await rule.answer(SESSION, new, PermissionAnswer.REJECT) is AskOutcome.ANSWERED
        assert await rule.answer(SESSION, new, PermissionAnswer.ONCE) is not AskOutcome.ANSWERED
        assert daemon.replies == [{"id": 4, "result": {"decision": "decline"}}]


async def test_grok_gets_one_key_for_one_press_on_the_card_that_was_shown(tmp_path) -> None:
    def screen(name: str) -> str:
        return (FIXTURES / "grok_migration" / f"permission_card_{name}_100.txt").read_text()

    pane = InterruptPane(tmp_path, "cursor-agent", screen("command"), screen("refused"))
    session, report = pane.session_id, 7

    async def newest(_session):
        return ActivityKind.NEEDS_ANSWER, report

    rule = ask_rule(GrokAskAnswers(pane.terminal, newest, gone_within=0.4))
    old = (await rule.read(session)).pending
    pane.before, report = screen("lines"), 8
    assert await rule.answer(session, old, PermissionAnswer.ONCE) is AskOutcome.GONE
    new = (await rule.read(session)).pending
    assert new.resources[-1].endswith("rm c.txt") and pane.keys == []

    assert await rule.answer(session, new, PermissionAnswer.REJECT) is AskOutcome.ANSWERED
    assert await rule.answer(session, new, PermissionAnswer.ONCE) is not AskOutcome.ANSWERED
    assert pane.keys == ["3"]


async def _another_user(phone, token) -> None:
    update = phone.chat.press(token)
    update.effective_user.id += 1
    await phone.boundary.callback(update, None)


async def _another_message(phone, token) -> None:
    """A button's data sent from a message that never carried it."""
    other = await phone.chat.bot.send_message(chat_id=phone.chat.chat_id, text="another")
    await phone.boundary.callback(phone.chat.press(token, on=other.message_id), None)


async def _after_its_ask_ended(phone, token) -> None:
    phone.sessions.agent.pending = None
    await phone.later()
    await phone.press(token)


async def _after_a_restart(phone, token) -> None:
    """The token still resolves; the ask it was minted for is known to nobody."""
    phone.boundary.notifier._asks.keep(())  # noqa: SLF001
    await phone.press(token)


async def _after_the_session_closed(phone, token) -> None:
    phone.sessions.record = replace(phone.sessions.record, state=SessionState.ENDED)
    await phone.press(token)


@pytest.mark.parametrize("profile", ANSWERED)
@pytest.mark.parametrize("label", ("Allow", "Deny"))
@pytest.mark.parametrize(
    "press",
    (
        _another_user,
        _another_message,
        _after_its_ask_ended,
        _after_a_restart,
        _after_the_session_closed,
    ),
)
async def test_a_press_that_is_not_the_owners_on_a_waiting_ask_reaches_no_agent(
    profile, label, press
) -> None:
    phone = await asked_phone(profile)
    await press(phone, phone.buttons[label])

    assert phone.sessions.agent.told == []


@pytest.mark.parametrize("profile", ANSWERED)
async def test_the_journal_never_holds_the_command(profile, caplog) -> None:
    """Whatever comes of the press, an agent that fails with the command in its words included."""
    caplog.set_level(logging.DEBUG)
    for failure in (None, RuntimeError("could not run rm -rf build")):
        phone = await asked_phone(profile)
        phone.sessions.agent.failure = failure
        await phone.press(phone.buttons["Allow"])
        await phone.later()
        phone.sessions.agent.unread = failure
        await phone.later()

    assert "rm -rf build" not in caplog.text
