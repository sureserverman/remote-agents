"""Live: the owner's relay hands Pi a message once, through our extension or its composer.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Pi runs in the throwaway home of
`pi_drill` on the stand-in model, with the extension the installer writes. The relay, its queue and
the chooser are composed as the service composes them. Nothing here reaches a provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pi_drill import PI, PROJECT, Drill, pi_drill
from pi_stand_in import ANSWER, TAKE_YOUR_TIME

from remote_agents.adapters.agents.pi.extension import EXTENSION_FILE, EXTENSION_VERSION
from remote_agents.adapters.agents.registry import (
    message_inboxes,
    message_routes,
    profiles_with_finished_events,
    provider_descriptors,
)
from remote_agents.adapters.sqlite.database import open_ui_database
from remote_agents.adapters.sqlite.queued_prompt_store import SQLiteQueuedPromptStore
from remote_agents.application.activity import drain_activity
from remote_agents.application.message_delivery import MessageDelivery
from remote_agents.application.prompt_relay import PromptRelay
from remote_agents.domain.models import (
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.ports.agent_activity import ActivityKind
from remote_agents.ports.message_relay import RelayOutcome
from remote_agents.ports.message_route import MessageRouteContext

pytestmark = pytest.mark.live_acceptance

DRAFT = "unsent"


class Owner:
    """The owner's relay to one Pi session, counting what is typed into the pane."""

    def __init__(
        self,
        drill: Drill,
        session_id: SessionId,
        relay: PromptRelay,
        delivery: MessageDelivery,
        pastes: list[str],
    ):
        self.drill = drill
        self.session_id = session_id
        self.relay = relay
        self.delivery = delivery
        self.pastes = pastes
        self.ready_file = message_inboxes(drill.spool)[PI].folder(session_id) / "ready"

    async def finished(self) -> None:
        """Wait for the end of the running turn, as the extension reports it."""
        for _ in range(400):
            if any(
                event.kind is ActivityKind.COMPLETED for event in drain_activity(self.drill.spool)
            ):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("Pi never said that the turn finished")

    async def once(self, text: str) -> str:
        """Send `text` through the extension, and return the screen once a second copy of it, or
        a paste, would have shown."""
        before, typed = len(self.drill.model.prompts), len(self.pastes)
        result = await self.relay.submit(self.session_id, text)
        assert result.outcome is RelayOutcome.SENT, result
        await self.finished()
        await asyncio.sleep(1)
        assert self.drill.model.prompts[before:] == [text]
        assert len(self.pastes) == typed
        return await self.drawn(text)

    async def drawn(self, words: str) -> str:
        """The pane once it shows `words`, with a draft in its input or not."""
        shown = ""
        for _ in range(100):
            shown = await self.drill.gateway.capture(self.session_id)
            if words in shown:
                return shown
            await asyncio.sleep(0.1)
        raise AssertionError(f"Pi never showed {words!r}:\n{shown}")

    def _marked_at(self) -> int | None:
        with contextlib.suppress(FileNotFoundError):
            return self.ready_file.stat().st_mtime_ns
        return None

    async def command(self, text: str) -> None:
        """Type one of Pi's own commands that loads the extension again."""
        earlier = self._marked_at()
        assert (await self.relay.submit(self.session_id, text)).outcome is not RelayOutcome.REFUSED
        assert self.pastes[-1] == text
        await _until(
            lambda: self._marked_at() not in (None, earlier),
            f"{text} never loaded the extension again",
        )
        await self.drill.screen(self.session_id, lambda _: True)


async def _until(holds: Callable[[], bool], otherwise: str) -> None:
    for _ in range(200):
        if holds():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(otherwise)


@contextlib.asynccontextmanager
async def _owner(drill: Drill, root: Path) -> AsyncIterator[Owner]:
    session_id = SessionId.new()
    launched = await drill.terminal.launch(session_id, PROJECT, PI)
    assert launched.live, launched.detail
    await drill.screen(session_id, lambda _: True)
    record = SessionRecord(
        session_id,
        PROJECT,
        PI,
        SessionDisplayIdentity("Pi", "pi", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )

    class OneSession:
        async def get(self, _session_id: SessionId) -> SessionRecord:
            return record

    async def nothing(_session_id: SessionId) -> Any:
        raise AssertionError("Pi's route reads its inbox alone")

    pastes: list[str] = []
    paste = drill.terminal.send_prompt

    async def counted(to: SessionId, text: str) -> Any:
        pastes.append(text)
        return await paste(to, text)

    drill.terminal.send_prompt = counted  # type: ignore[method-assign]
    descriptors = tuple(d for d in provider_descriptors(pi_home=drill.home) if d.profile_id == PI)
    context = MessageRouteContext(drill.spool, nothing, {}, nothing, nothing)
    finishing = profiles_with_finished_events(descriptors)
    connection = open_ui_database(root / "ui.sqlite3")
    delivery = MessageDelivery(drill.terminal, message_routes(context, descriptors))
    try:
        relay = PromptRelay(
            drill.terminal,
            SQLiteQueuedPromptStore(connection),
            OneSession(),  # type: ignore[arg-type]
            queues_for=lambda profile: str(profile) in finishing,
            turn_markers=drill.markers,
            busy_outside_a_turn=lambda profile: str(profile) == str(PI),
            delivery=delivery,
        )
        yield Owner(drill, session_id, relay, delivery, pastes)
    finally:
        connection.close()


async def test_each_message_is_one_turn_in_the_conversation_the_pane_shows(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        async with _owner(drill, tmp_path) as owner:
            assert json.loads(owner.ready_file.read_text())["version"] == EXTENSION_VERSION
            said = await owner.delivery.route_words(owner.session_id)
            assert said == "through this project's extension"
            assert ANSWER in await owner.once("the first message")

            await drill.gateway.send_keys(owner.session_id, tuple(DRAFT))
            await owner.drawn(DRAFT)
            assert DRAFT in await owner.once("a message beside a draft")
            await drill.gateway.send_keys(owner.session_id, ("C-u",))
            await drill.screen(owner.session_id, lambda shown: DRAFT not in shown)

            await owner.command("/reload")
            await owner.once("a message after a reload")

            await owner.command("/new")
            shown = await owner.once("a message after new")
            assert "the first message" not in shown

            assert (
                await owner.relay.submit(owner.session_id, "/quit")
            ).outcome is not RelayOutcome.REFUSED
            await _until(lambda: not owner.ready_file.exists(), "Pi quit and left its mark")


async def test_a_message_held_while_a_turn_runs_goes_once_after_it(tmp_path: Path) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        async with _owner(drill, tmp_path) as owner:
            session_id = owner.session_id
            started = await owner.relay.submit(session_id, TAKE_YOUR_TIME)
            assert started.outcome is RelayOutcome.SENT
            await _until(
                lambda: drill.markers.started_at(str(session_id)) is not None,
                "no turn was marked as started",
            )

            held = await owner.relay.submit(session_id, "held until then")
            assert held.outcome is RelayOutcome.QUEUED, held
            await owner.finished()
            assert drill.model.prompts == [TAKE_YOUR_TIME]

            sent = await owner.relay.retry(session_id)
            assert sent is not None and sent.outcome is RelayOutcome.SENT, sent
            await owner.finished()
            await asyncio.sleep(1)
            assert await owner.relay.retry(session_id) is None
            assert drill.model.prompts == [TAKE_YOUR_TIME, "held until then"]
            assert owner.pastes == []


@pytest.mark.parametrize("extension", ["none", "earlier"])
async def test_a_pane_without_this_releases_extension_has_it_typed(
    extension: str, tmp_path: Path
) -> None:
    async with pi_drill(tmp_path) as drill:
        drill.report()
        installed = drill.home / ".pi" / "agent" / EXTENSION_FILE
        if extension == "none":
            installed.unlink()
        else:
            text = installed.read_text()
            assert EXTENSION_VERSION in text
            installed.write_text(text.replace(EXTENSION_VERSION, "0" * 12))
        async with _owner(drill, tmp_path) as owner:
            assert owner.ready_file.exists() is (extension == "earlier")
            assert await owner.delivery.route_words(owner.session_id) is None
            result = await owner.relay.submit(owner.session_id, "typed as before")
            assert result.outcome is RelayOutcome.SENT, result
            await drill.screen(owner.session_id, lambda shown: ANSWER in shown)
            await asyncio.sleep(1)
            assert drill.model.prompts == owner.pastes == ["typed as before"]
