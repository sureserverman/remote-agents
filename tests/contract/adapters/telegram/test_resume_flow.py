"""Resume callbacks keep provider identity server-side through confirmation."""

from __future__ import annotations

from datetime import UTC, datetime

from backends import SessionUseCaseDouble, backend_for

from remote_agents.adapters.agents.registry import profile_names
from remote_agents.adapters.telegram.service import build_private_bot
from remote_agents.application.conversations import ConversationService
from remote_agents.application.profiles import ProfileAvailability
from remote_agents.application.project_catalog import CatalogProject
from remote_agents.application.services import ResumeOutcome
from remote_agents.domain.conversations import (
    ConversationCataloguePage,
    ConversationReference,
    ConversationState,
    ConversationSummary,
    ProfileResumeCapability,
    ProviderConversationId,
    ResolvedConversation,
)
from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)


class Catalogue:
    def __init__(self, resolved: ResolvedConversation) -> None:
        self.resolved = resolved

    async def list_conversations(self, **_kwargs) -> ConversationCataloguePage:
        return ConversationCataloguePage((self.resolved.summary,), 1, 1)

    async def resolve_conversation(self, reference: ConversationReference):
        return self.resolved if reference == self.resolved.summary.reference else None

    async def resume_capabilities(self):
        return (
            ProfileResumeCapability(ProfileId("claude"), True, True),
            ProfileResumeCapability(
                ProfileId("cursor-agent"), False, False, "structured_catalogue_unavailable"
            ),
        )


class Launcher(SessionUseCaseDouble):
    def __init__(self) -> None:
        self.commands = []

    async def list_sessions(self):
        return ()

    async def resume(self, command):
        self.commands.append(command)
        return ResumeOutcome(
            SessionRecord(
                SessionId.new(),
                command.project_id,
                command.profile_id,
                SessionDisplayIdentity(str(command.project_id), "claude", "resumed", 1),
                SessionState.RUNNING,
                datetime.now(UTC),
            ),
            created=True,
        )


async def test_resume_picker_is_opaque_paginated_and_is_a_single_mutating_press() -> None:
    project = CatalogProject("a" * 24, "opaque-editor", "writing", "Registered")
    summary = ConversationSummary(
        ConversationReference("c-0123456789abcdef"),
        ProfileId("claude"),
        ProjectId(project.opaque_id),
        ConversationState.RESUMABLE,
        datetime(2026, 8, 2, 18, 30, tzinfo=UTC),
    )
    resolved = ResolvedConversation(summary, ProviderConversationId("provider-private-id"))
    launcher = Launcher()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(project,),
            sessions=launcher,
            conversations=ConversationService(Catalogue(resolved)),
        ),
        profiles=(ProfileAvailability("claude", True), ProfileAvailability("cursor-agent", True)),
        names=profile_names(),
    )

    profiles = await boundary.launch_resume._resume_profiles_reply(project.opaque_id)
    catalogue = await boundary.launch_resume._resume_catalogue_reply(
        f"{project.opaque_id}|claude|1"
    )
    selection = catalogue.keyboard[0][0].callback_data
    boundary.callbacks.bind_pending(11, 1)
    selection_state = boundary.callbacks.resolve(selection, owner_id=7, chat_id=11, message_id=1)

    assert "Grok (structured_catalogue_unavailable)" in profiles.text
    assert selection_state is not None and selection_state.action == "resume.confirm"
    assert "provider-private-id" not in catalogue.text + selection

    # One press, not two: the row carries the mutation rather than opening a review.
    result = await boundary.launch_resume._resume_reply(selection_state.entity_id, selection, 1)

    assert "Session resumed" in result["text"]
    assert "opaque-editor" in result["text"] and project.opaque_id not in result["text"]
    assert len(launcher.commands) == 1
    assert launcher.commands[0].conversation == resolved
    replayed = await boundary.launch_resume._resume_reply(selection_state.entity_id, selection, 1)
    assert replayed["text"] == "That action has already run."


async def test_resume_picker_renders_a_bounded_provider_title_without_its_source_id() -> None:
    project = CatalogProject("a" * 24, "opaque-editor", "writing", "Registered")
    summary = ConversationSummary(
        ConversationReference("c-0123456789abcdef"),
        ProfileId("claude"),
        ProjectId(project.opaque_id),
        ConversationState.RESUMABLE,
        datetime(2026, 8, 2, 18, 30, tzinfo=UTC),
        "A useful title that comfortably identifies this conversation",
    )
    resolved = ResolvedConversation(summary, ProviderConversationId("provider-private-id"))
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(project,),
            sessions=Launcher(),
            conversations=ConversationService(Catalogue(resolved)),
        ),
        profiles=(ProfileAvailability("claude", True),),
        names=profile_names(),
    )

    catalogue = await boundary.launch_resume._resume_catalogue_reply(
        f"{project.opaque_id}|claude|1"
    )

    assert catalogue.keyboard[0][0].text.startswith(
        "A useful title that comfortably identifies this"
    )
    assert "provider-private-id" not in catalogue.keyboard[0][0].text


async def test_an_existing_resume_without_a_verified_pane_reports_a_named_hold():
    class HeldLauncher(Launcher):
        async def resume(self, command):
            result = await super().resume(command)
            return ResumeOutcome(result.record, created=False, pane_unavailable=True)

    project = CatalogProject("a" * 24, "opaque-editor", "writing", "Registered")
    summary = ConversationSummary(
        ConversationReference("c-0123456789abcdef"),
        ProfileId("claude"),
        ProjectId(project.opaque_id),
        ConversationState.RESUMABLE,
        datetime.now(UTC),
    )
    resolved = ResolvedConversation(summary, ProviderConversationId("provider-private-id"))
    launcher = HeldLauncher()
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(project,),
            sessions=launcher,
            conversations=ConversationService(Catalogue(resolved)),
        ),
        profiles=(ProfileAvailability("claude", True),),
        names=profile_names(),
    )
    token = boundary.callbacks.create(
        "resume.confirm", str(summary.reference), 7, 11, mutation=True
    )
    boundary.callbacks.bind_pending(11, 100)
    reply = await boundary.launch_resume._resume_reply(str(summary.reference), token, 100)
    assert "resume is on hold" in reply["text"].casefold()
    assert "nothing new was started" in reply["text"].casefold()
    assert "Session resumed" not in reply["text"]
    assert len(launcher.commands) == 1
