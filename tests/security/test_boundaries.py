"""Security contracts for authorization, filesystem, capture, and exact tmux ownership."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from stop_results import (
    a_reader_for,
    a_verified_force_stop,
)

from remote_agents.adapters.telegram.callbacks import CallbackStateStore
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.adapters.telegram.stops import StopController
from remote_agents.adapters.tmux.codec import exact_session_target
from remote_agents.application.captures import render_capture
from remote_agents.application.stops import execute_stop
from remote_agents.config import ConfigError
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.production import ProductionPaths


async def test_unauthorized_callback_is_denied_before_the_callback_payload_is_handled() -> None:
    """Asserted on `PrivateBotBoundary.permits`, the check the running bot makes.

    Every registered handler is swept the same way in
    `test_no_registered_handler_serves_anyone_but_the_owner`.
    """

    class _UnreadQuery:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"a stranger's press was read: {name}")

    boundary = build_private_bot(7, 11)
    press = SimpleNamespace(
        effective_user=SimpleNamespace(id=8),
        effective_chat=SimpleNamespace(id=11, type="private"),
        effective_message=None,
        callback_query=_UnreadQuery(),
    )

    assert not boundary.permits(press)
    await boundary.callback(press, None)

    press.effective_user = SimpleNamespace(id=7)
    assert boundary.permits(press)
    with pytest.raises(AssertionError, match="was read"):
        await boundary.callback(press, None)


def test_symlinked_telegram_environment_file_is_rejected(tmp_path) -> None:
    paths = ProductionPaths.for_home(tmp_path)
    paths.ensure_directories()
    target = tmp_path / "outside.env"
    target.write_text("REMOTE_AGENTS_TELEGRAM_BOT_TOKEN=secret\n", encoding="utf-8")
    os.chmod(target, 0o600)
    paths.environment_path.symlink_to(target)

    with pytest.raises(ConfigError, match="owned regular file"):
        paths.require_private_environment()


def test_pane_capture_removes_control_sequences_before_returning_it() -> None:
    """Asserted against the path a frontend's bytes actually take (BL-007).

    This asserted the same property against `adapters/tmux/capture.sanitize_capture`, which
    had **no caller in `src/`** — a security test guarding a boundary the product never
    crossed, which is the DEC-019 shape in the file where it is least welcome. The function is
    deleted; `application/captures.render_capture` is where a capture is bounded and sanitized
    for both surfaces.

    The properties are not identical, and the difference is why this is two assertions rather
    than a repointed one. The old function passed NUL to the sanitizer, which stripped it and
    returned the text. The production path **refuses** a capture containing NUL outright and
    renders nothing — strictly stronger, and the assertion below would have quietly become a
    weaker claim had the input simply been carried over.
    """
    rendered = render_capture(b"\x1b[31mred\x1b[0m", max_lines=2, max_bytes=100)
    assert rendered.text == "red", "an ANSI escape reached a surface"

    binary = render_capture(b"\x1b[31mred\x1b[0m\x00", max_lines=2, max_bytes=100)
    assert binary.text is None, "a capture holding NUL was rendered instead of refused"


async def test_force_stop_rechecks_the_current_record_before_dispatch() -> None:
    session_id = SessionId.new()
    profile_id = ProfileId("claude")
    callbacks = CallbackStateStore()
    controller = StopController(callbacks)
    token = controller.offer_confirmed_force(
        session_id, profile_id, SessionState.RUNNING, None, 7, 11
    )
    assert token is not None
    callbacks.bind_pending(11, 1)
    request = controller.claim(token, 7, 11, 1)
    assert request is not None
    service = RecordingForceService()
    changed = replace(_record(session_id, profile_id), state=SessionState.ENDED)

    accepted = await execute_stop(
        request.action,
        request.session_id,
        sessions=service,
        read_record=a_reader_for(changed),
        profile_id=request.profile_id,
    )

    # `.dispatched`, never the outcome itself: `StopOutcome` refuses to be a bool precisely
    # so this line cannot quietly stop checking anything, which is what it did for one commit.
    # The guarantee is inherited from the `StopResult` this merge retired, not reinvented.
    assert not accepted.dispatched
    assert service.calls == 0


def test_tmux_target_requires_a_managed_canonical_session_id() -> None:
    with pytest.raises(ValueError, match="managed session name"):
        exact_session_target("default")


def _record(session_id: SessionId, profile_id: ProfileId) -> SessionRecord:
    return SessionRecord(
        session_id,
        ProjectId("opaque-editor"),
        profile_id,
        SessionDisplayIdentity("opaque-editor", "claude", "regular", 1),
        SessionState.RUNNING,
        datetime.now(UTC),
    )


class RecordingForceService:
    def __init__(self) -> None:
        self.calls = 0

    async def force_stop(self, command: object):
        self.calls += 1
        del command
        return a_verified_force_stop()
