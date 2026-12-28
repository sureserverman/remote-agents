"""Codex's session-addressed live permission declaration."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest

from remote_agents.adapters.agents.codex import _CodexLivePermissions
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.thread_permissions import ThreadPermissionsError

SESSION = SessionId(UUID("6f1c2a52-3b7e-4c1d-9a57-0d2f6f1b8e01"))


class _Daemon:
    def __init__(self, failure: str | None = None) -> None:
        self.failure = failure
        self.calls: list[tuple[str, PermissionPreset]] = []

    async def apply(self, thread_id, preset, *, writable_roots=()) -> None:
        self.calls.append((thread_id, preset))
        if self.failure is not None:
            raise ThreadPermissionsError(self.failure)


def _live(*, thread: str | None = "thread-1", daemon: _Daemon | None = None):
    async def present_conversation(_session_id):
        return thread

    return _CodexLivePermissions(
        daemon or _Daemon(),
        SimpleNamespace(
            activity_directory=None,
            pane=None,
            present_conversation=present_conversation,
            servers={},
        ),
    )


async def test_it_applies_the_declared_preset_to_the_present_conversation() -> None:
    daemon = _Daemon()
    live = _live(thread="thread-1", daemon=daemon)
    assert tuple(live.choices) == (
        PermissionPreset.APPROVE_FOR_ME,
        PermissionPreset.ASK,
        PermissionPreset.FULL_ACCESS,
    )

    outcome = await live.apply(SESSION, PermissionPreset.ASK)

    assert outcome.changed and outcome.reason is None
    assert daemon.calls == [("thread-1", PermissionPreset.ASK)]


async def test_a_preset_outside_the_declared_choices_is_refused() -> None:
    daemon = _Daemon()
    outcome = await _live(daemon=daemon).apply(SESSION, PermissionPreset.PROVIDER_DEFAULT)
    assert not outcome.changed and "not a live Codex choice" in outcome.reason
    assert daemon.calls == []


async def test_a_session_whose_conversation_cannot_be_read_is_refused() -> None:
    daemon = _Daemon()
    outcome = await _live(thread=None, daemon=daemon).apply(SESSION, PermissionPreset.ASK)
    assert not outcome.changed and "could not be read" in outcome.reason
    assert daemon.calls == []


@pytest.mark.parametrize("reason", ["no Codex daemon", "the thread settings were refused"])
async def test_a_daemon_refusal_is_returned_as_the_reason(reason: str) -> None:
    daemon = _Daemon(reason)
    outcome = await _live(daemon=daemon).apply(SESSION, PermissionPreset.FULL_ACCESS)
    assert not outcome.changed and outcome.reason == reason
    assert daemon.calls == [("thread-1", PermissionPreset.FULL_ACCESS)]
