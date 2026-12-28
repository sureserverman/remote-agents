from pathlib import Path

import pytest

from remote_agents.adapters.tmux.profiles import build_resume_profile
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import closed_profiles


@pytest.mark.parametrize(
    ("profile_id", "expected"),
    (
        ("claude", ("--resume", "source-123")),
        ("codex", ("resume", "source-123")),
        ("opencode", ("--session", "source-123")),
        ("pi", ("--session", "source-123")),
        # The launch's own arguments too: without them a resumed session has no context mark, and
        # could run its turns on Antigravity's shared server (DEC-126).
        (
            "agy",
            (
                "--no-server",
                "--settings",
                '{"usageIndicators":["context"]}',
                "--conversation",
                "source-123",
            ),
        ),
    ),
)
def test_resume_profile_uses_only_closed_provider_argv(profile_id, expected) -> None:
    definition = next(
        profile for profile in closed_profiles() if str(profile.profile_id) == profile_id
    )
    profile = build_resume_profile(
        definition,
        Path(f"/tools/{profile_id}"),
        SessionId.new(),
        ProviderConversationId("source-123"),
        {"PATH": "/tools"},
    )
    assert profile.argv == (f"/tools/{profile_id}", *expected)


def test_cursor_agent_resumes_grok_s_exact_session_with_its_hooks_kept_apart() -> None:
    """Grok 2.0.13 reopens `--resume <uuid>` in its own recorded folder (measured 2026-12-08).
    Only an id Grok's own record holds reaches this (`GrokConversations`): one a restart resume
    confirmed, or one its catalogue listed."""
    definition = next(
        profile for profile in closed_profiles() if profile.profile_id == ProfileId("cursor-agent")
    )
    profile = build_resume_profile(
        definition,
        Path("/tools/cursor-agent"),
        SessionId.new(),
        ProviderConversationId("14a0dfa5-4139-4c13-a3b8-acb22b9eded9"),
        {"PATH": "/tools"},
    )
    assert profile.argv == (
        "/tools/cursor-agent",
        "--resume",
        "14a0dfa5-4139-4c13-a3b8-acb22b9eded9",
    )
    assert profile.environment["GROK_CLAUDE_HOOKS_ENABLED"] == "0"
