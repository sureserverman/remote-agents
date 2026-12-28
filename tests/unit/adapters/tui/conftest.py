"""What every test of the console's screens runs under."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from textual.pilot import Pilot
from textual.screen import ModalScreen

from remote_agents.adapters.tui.app import RemoteAgentsTui


@pytest.fixture(autouse=True)
def _a_failure_under_a_modal_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that fails with a modal open leaves a handler waiting for its answer, and closing
    the app waits for that handler. So the test would hang until the time limit, which then
    hides what went wrong. The modals are answered first."""
    run_test = RemoteAgentsTui.run_test

    @asynccontextmanager
    async def released(app: RemoteAgentsTui, *args, **options) -> AsyncIterator[Pilot]:
        async with run_test(app, *args, **options) as pilot:
            try:
                yield pilot
            except BaseException:
                for _ in range(10):
                    if not isinstance(app.screen, ModalScreen):
                        break
                    app.screen.dismiss(None)
                    await asyncio.sleep(0.05)
                raise

    monkeypatch.setattr(RemoteAgentsTui, "run_test", released)
