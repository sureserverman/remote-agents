"""What Pi's reports mean: Stage 1's saved events, through the extension and then the spool."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

import pytest
from pi_extension import run_extension, saved

from remote_agents.adapters.agents.activity_spool import spool_agent_event
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.pi.hooks import HOOK_LICENCE, INSTALLED_EVENTS
from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers
from remote_agents.application.activity import drain_activity
from remote_agents.ports.agent_activity import ActivityKind, AgentActivity
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

pytestmark = pytest.mark.requires_node

SESSION = "01234567-89ab-cdef-0123-456789abcdef"
OLD, NEW = "conversation-old", "conversation-new"


class Service:
    """The service's side of the spool: what is left of each report."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._spool = root / "spool"
        self._spool.mkdir(mode=0o700)
        self._second = count()

    def told(self, *steps: dict) -> tuple[AgentActivity, ...]:
        return self.given(*run_extension(self._fresh(), list(steps)).reports)

    def given(self, *reports: dict) -> tuple[AgentActivity, ...]:
        for report in reports:
            moment = datetime(2026, 12, 23, tzinfo=UTC) + timedelta(seconds=next(self._second))
            spool_agent_event(
                io.BytesIO(json.dumps(report).encode()),
                activity_directory=self._spool,
                licence=lambda: hook_licence("pi"),
                hook_name="pi",
                environment={SESSION_ID_VARIABLE: SESSION},
                now=lambda moment=moment: moment,
            )
        return tuple(drain_activity(self._spool))

    @property
    def turn_runs(self) -> bool:
        return FileTurnMarkers(self._spool).sessions() == (SESSION,)

    @property
    def conversation(self) -> str | None:
        return FileConversationMarks(self._spool).latest(SESSION)

    def _fresh(self) -> Path:
        folder = self._root / f"run-{next(self._second)}"
        folder.mkdir()
        return folder


@pytest.fixture
def service(tmp_path: Path) -> Service:
    return Service(tmp_path)


def _in(conversation: str, *names: str, session_file: Path | None = None) -> list[dict]:
    steps = [saved(name, session_file=session_file) for name in names]
    for step in steps:
        step["context"]["session_id"] = conversation
    return steps


def test_the_start_of_a_turn_marks_it_and_says_nothing(service: Service) -> None:
    assert service.told(*_in(NEW, "agent_start")) == ()
    assert service.turn_runs


def test_a_settled_turn_is_finished_and_carries_the_last_words(service: Service) -> None:
    (finished,) = service.told(*_in(NEW, "agent_start", "agent_end_stop", "agent_settled"))

    assert finished.kind is ActivityKind.COMPLETED
    assert finished.detail == "The stand-in model answered."
    assert not service.turn_runs


@pytest.mark.parametrize("end", ["agent_end_length", "agent_end_with_queued_messages"])
def test_an_answer_cut_at_the_model_s_limit_or_after_more_messages_is_finished(
    service: Service, end: str
) -> None:
    (finished,) = service.told(*_in(NEW, "agent_start", end, "agent_settled"))

    assert finished.kind is ActivityKind.COMPLETED


@pytest.mark.parametrize("end", ["agent_end_aborted", "agent_end_command_aborted"])
def test_a_turn_ended_by_escape_is_interrupted_and_not_finished(service: Service, end: str) -> None:
    (interrupted,) = service.told(*_in(NEW, "agent_start", end, "agent_settled"))

    assert interrupted.kind is ActivityKind.INTERRUPTED
    assert interrupted.detail is None
    assert not service.turn_runs


def test_a_turn_the_model_failed_ends_and_is_not_called_finished(service: Service) -> None:
    assert service.told(*_in(NEW, "agent_start", "agent_end_error", "agent_settled")) == ()
    assert not service.turn_runs


def test_the_end_of_one_try_means_nothing_whoever_reports_it(service: Service) -> None:
    """The extension sends none; a file changed by hand might."""
    started = service.told(*_in(NEW, "agent_start", "agent_end_stop"))
    by_hand = {"hook_event_name": "agent_end", "session_id": NEW, "reason": "finished"}

    assert (started, service.given(by_hand)) == ((), ())
    assert service.turn_runs
    assert service.conversation is None


@pytest.mark.parametrize(
    "reason", ["startup_by_id", "new", "resume", "fork", "reload"], ids=lambda reason: reason
)
def test_a_conversation_pi_can_resume_is_recorded_as_it_opens(
    service: Service, tmp_path: Path, reason: str
) -> None:
    written = tmp_path / "session.jsonl"
    written.touch()
    name = "session_start_" + reason.removeprefix("startup_")

    assert service.told(*_in(NEW, name, session_file=written)) == ()
    assert service.conversation == NEW
    assert not service.turn_runs


@pytest.mark.parametrize("name", ["session_start_startup", "session_start_new"])
@pytest.mark.parametrize("end", ["agent_end_stop", "agent_end_aborted", "agent_end_error"])
def test_a_new_conversation_is_recorded_with_its_first_answer_and_not_before(
    service: Service, name: str, end: str
) -> None:
    service.told(*_in(OLD, "agent_start", "agent_end_stop", "agent_settled"))

    service.told(*_in(NEW, name, "agent_start"))
    assert service.conversation == OLD, "nothing can be resumed by the new id yet"

    service.told(*_in(NEW, end, "agent_settled"))
    assert service.conversation == NEW
    assert not service.turn_runs


def test_a_conversation_id_is_kept_in_no_record(service: Service) -> None:
    (finished,) = service.told(*_in(NEW, "agent_start", "agent_end_stop", "agent_settled"))

    assert NEW not in repr(finished)


@pytest.mark.parametrize("event", ["session_shutdown", "tool_call", "Stop", "session.idle", ""])
def test_an_event_the_licence_does_not_name_is_dropped(service: Service, event: str) -> None:
    service.told(*_in(OLD, "agent_start"))
    report = {"hook_event_name": event, "session_id": OLD, "reason": "finished", "detail": "x"}

    assert service.given(report) == ()
    assert service.turn_runs
    assert service.conversation is None


def test_the_licence_names_what_the_extension_sends_and_claims_no_more() -> None:
    assert set(HOOK_LICENCE.events) == set(INSTALLED_EVENTS)
    assert HOOK_LICENCE.reports == {ActivityKind.COMPLETED, ActivityKind.INTERRUPTED}
