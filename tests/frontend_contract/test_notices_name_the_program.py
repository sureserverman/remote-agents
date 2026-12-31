"""An owner-facing sentence names the program an alias runs, never the id it is stored under.

`cursor-agent` is the stored key and runs Grok. A session's sentence takes the label its own
screens show (`display.agent_label`); a schedule, which has no session yet, takes the token the
launch list shows (`launch_token`). Found at a gate: a schedule skipped for a limit still said
`cursor-agent is at its usage limit` beside a limits block that said `grok`.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from remote_agents.adapters.agents.registry import profile_names, provider_descriptors
from remote_agents.adapters.telegram.labels import AgentIcons
from remote_agents.adapters.telegram.restart_notifications import restart_message
from remote_agents.adapters.telegram.rollover_notifications import rollover_message
from remote_agents.adapters.telegram.schedule_notifications import schedule_message
from remote_agents.adapters.telegram.schedules import ScheduleScreens
from remote_agents.application.permission_apply import permissions_notice
from remote_agents.application.rollover import RolloverReport, program_unverified
from remote_agents.application.schedules import FireOutcome, FireReport
from remote_agents.application.session_folders import FreshTarget, fresh_sentence
from remote_agents.application.session_views import schedule_lines
from remote_agents.application.thread_binding import unbound_notice
from remote_agents.domain.cli_generation import CliGeneration, controls_key
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.rollover import RolloverState
from remote_agents.ports.rollover_store import Rollover
from remote_agents.ports.schedules import Repeat, Schedule

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ID = "cursor-agent"
#: A subject names its agent by icon alone, and Grok's is the one the stored key is drawn with.
ICONS = AgentIcons(glyphs={ID: "🔶"})


def _record() -> SessionRecord:
    record = SessionRecord(
        SessionId("5c1d7bb0-3f0e-4c69-9f0a-0d6a5a1f0c11"),
        ProjectId("p"),
        ProfileId(ID),
        SessionDisplayIdentity("p", ID, "regular", 3, None),
        SessionState.RUNNING,
        NOW,
        cli_generation=CliGeneration("grok"),
    )
    assert record.display.agent_label == "grok"
    return record


def _schedule() -> Schedule:
    return Schedule(
        id="s1",
        project_id=ProjectId("p"),
        profile_id=ProfileId(ID),
        prompt="reply with OK",
        when=Repeat.daily(time(9, 0)),
        paused=False,
        next_fire_at=NOW,
        created_at=NOW,
    )


def _rollover(predecessor: SessionRecord | None) -> str:
    row = Rollover(
        id="r1",
        handoff_id="h-0123456789abcdef0123",
        predecessor_session_id=_record().session_id,
        successor_session_id=None,
        project_id=ProjectId("p"),
        profile_id=ProfileId(ID),
        reason="workflow",
        plan=None,
        state=RolloverState.FAILED,
        failure_code="not-typed",
        failure_detail=None,
        requested_at=NOW,
        updated_at=NOW,
    )
    report = RolloverReport(row, predecessor, None)
    return rollover_message(report, project_name="demo", icons=ICONS)


def _restart() -> str:
    report = SimpleNamespace(record=_record(), outcome="skipped:not_ready")
    return restart_message(
        (report,),  # type: ignore[arg-type]
        unchecked=0,
        project_name=lambda _id: "demo",
        icons=ICONS,
    )


def _heading() -> str:
    draft = SimpleNamespace(profile_id=ID, project_id="p")
    screens = SimpleNamespace(
        catalogue=(), icons=AgentIcons(), _provider_name=profile_names(provider_descriptors()).get
    )
    screens._schedule_subject = partial(ScheduleScreens._schedule_subject, screens)
    return ScheduleScreens._schedule_heading(screens, draft)  # type: ignore[arg-type]


def _fresh() -> str:
    target = FreshTarget(Path("/work/demo"), None)
    return fresh_sentence(_record().display, target, None)


SENTENCES = {
    "fresh": _fresh,
    "schedule skipped for a limit": lambda: schedule_message(
        FireReport(_schedule(), FireOutcome.SKIPPED_LIMIT, NOW), project_name="demo"
    ),
    "schedule line": lambda: schedule_lines((_schedule(),), (), UTC, NOW)[0].facts,
    "schedule heading": _heading,
    "rollover": lambda: _rollover(_record()),
    "rollover of a session no longer stored": lambda: _rollover(None),
    "restart": _restart,
    "unbound": lambda: unbound_notice(_record(), "demo"),
    "permissions": lambda: permissions_notice(_record(), "demo", "refused"),
}


@pytest.mark.parametrize("sentence", SENTENCES)
def test_an_owner_facing_sentence_names_the_program_not_the_stored_id(sentence: str) -> None:
    text = SENTENCES[sentence]()

    drawn = {
        "rollover": "🔶 #3",
        "restart": "🔶 #3",
        "rollover of a session no longer stored": "🔶 demo",
        "schedule heading": "Grok in p",
    }
    named = drawn.get(sentence, "grok")
    assert named in text, text
    assert ID not in text, text


@pytest.mark.parametrize("label", [ID, "grok"], ids=["stored-default", "renamed"])
def test_a_program_nobody_verified_is_called_what_the_sessions_screens_call_it(label: str) -> None:
    """Which program the pane runs is not known then, so the profile's own name is the honest one,
    unless the session's row already carries the program's."""
    display = replace(_record().display, agent_label=label)
    record = replace(_record(), cli_generation=None, display=display)
    assert controls_key(record.profile_id, record.cli_generation) is None

    assert program_unverified(record) == f"{label}'s program is not verified"
