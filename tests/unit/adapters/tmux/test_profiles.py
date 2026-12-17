"""The curated environment and the identity and capability variables added at launch."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from remote_agents.adapters.tmux.profiles import (
    build_launch_profile,
    build_resume_profile,
    supervisor_id_command,
)
from remote_agents.domain.conversations import ProviderConversationId
from remote_agents.domain.models import ProfileId, SessionId
from remote_agents.domain.profiles import (
    ProfileDefinition,
    ProfileError,
    closed_profiles,
    opencode_session_id,
)
from remote_agents.ports.agent_server import AgentServerAddress
from remote_agents.ports.session_identity import (
    HANDOFF_VERSIONS_VARIABLE,
    SESSION_ID_VARIABLE,
    SUPERVISOR_ID_COMMAND_VARIABLE,
)

_CURATED = {"HOME": "/home/operator", "LANG": "C.UTF-8", "PATH": "/usr/bin", "TERM": "xterm"}


def _claude() -> ProfileDefinition:
    return ProfileDefinition(
        ProfileId("claude"),
        "claude",
        ("claude",),
        ("--version",),
        ("/exit", "Enter"),
        ("claude", "--remote-control", "{managed_name}"),
    )


def test_a_launch_environment_names_the_session_being_started() -> None:
    session_id = SessionId.new()

    profile = build_launch_profile(_claude(), Path("/usr/bin/claude"), session_id, dict(_CURATED))

    assert profile.environment[SESSION_ID_VARIABLE] == str(session_id)
    assert profile.environment[HANDOFF_VERSIONS_VARIABLE] == "1,2"


def test_a_resume_environment_names_the_session_being_started() -> None:
    session_id = SessionId.new()

    profile = build_resume_profile(
        _claude(),
        Path("/usr/bin/claude"),
        session_id,
        ProviderConversationId("abc-123"),
        dict(_CURATED),
    )

    assert profile.environment[SESSION_ID_VARIABLE] == str(session_id)
    assert profile.environment[HANDOFF_VERSIONS_VARIABLE] == "1,2"


def test_the_launch_environment_gains_those_three_variables_and_no_other() -> None:
    profile = build_launch_profile(
        _claude(), Path("/usr/bin/claude"), SessionId.new(), dict(_CURATED)
    )

    assert set(profile.environment) == set(_CURATED) | {
        HANDOFF_VERSIONS_VARIABLE,
        SESSION_ID_VARIABLE,
        SUPERVISOR_ID_COMMAND_VARIABLE,
    }


def test_the_resume_environment_gains_those_three_variables_and_no_other() -> None:
    profile = build_resume_profile(
        _claude(),
        Path("/usr/bin/claude"),
        SessionId.new(),
        ProviderConversationId("abc-123"),
        dict(_CURATED),
    )

    assert set(profile.environment) == set(_CURATED) | {
        HANDOFF_VERSIONS_VARIABLE,
        SESSION_ID_VARIABLE,
        SUPERVISOR_ID_COMMAND_VARIABLE,
    }


def test_every_profile_launch_and_resume_carries_the_supervisor_id_command() -> None:
    """Every reviewed profile, launched or resumed, names the same identity command (DEC-128).

    The command, not a variable, answers who the session is, so the value is one string for
    every provider (DEC-122) and its first word is the running interpreter by absolute path:
    an older `remote-agents` earlier on the pane's `PATH` must not be the one that answers.
    The shared curated mapping is handed to every profile, so it must never gain the variable.
    """
    command = supervisor_id_command()
    first_word = shlex.split(command)[0]
    assert Path(first_word).is_absolute(), command
    assert os.access(first_word, os.X_OK), command

    curated = dict(_CURATED)
    launches = 0
    resumes = 0
    for definition in closed_profiles():
        executable = Path(f"/usr/bin/{definition.executable}")
        profile_id = str(definition.profile_id)
        for remote_control in (False, True):
            launched = build_launch_profile(
                definition, executable, SessionId.new(), curated, remote_control=remote_control
            )
            assert launched.environment[SUPERVISOR_ID_COMMAND_VARIABLE] == command, profile_id
            launches += 1
        try:
            resumed = build_resume_profile(
                definition,
                executable,
                SessionId.new(),
                ProviderConversationId("conversation"),
                curated,
            )
        except ProfileError:
            continue
        assert resumed.environment[SUPERVISOR_ID_COMMAND_VARIABLE] == command, profile_id
        resumes += 1

    assert launches == 2 * len(closed_profiles())
    assert resumes >= 3
    assert SUPERVISOR_ID_COMMAND_VARIABLE not in curated
    assert curated == _CURATED


def test_two_sessions_do_not_share_one_environment_mapping() -> None:
    """The caller hands the same curated dict to every session, so it must not be mutated."""
    curated = dict(_CURATED)
    first = SessionId.new()
    second = SessionId.new()

    earlier = build_launch_profile(_claude(), Path("/usr/bin/claude"), first, curated)
    later = build_launch_profile(_claude(), Path("/usr/bin/claude"), second, curated)

    assert earlier.environment[SESSION_ID_VARIABLE] == str(first)
    assert later.environment[SESSION_ID_VARIABLE] == str(second)
    assert SESSION_ID_VARIABLE not in curated


def test_the_settle_each_agent_gets_is_the_one_that_was_measured_for_it() -> None:
    """Pins the measured values, and fails if the table stops being consulted at all.

    **Measured 2026-09-08 in wall-clock** (`docs/acceptance-2026-09-08-untrusted-launch.md`,
    section 1), because a sample index converted at the sleep interval is not an elapsed time.

    `codex` carries the only non-zero value, and it is the assertion that gives this test
    teeth: 0.1 differs from `LaunchProfile.trust_settle_seconds`'s default and from the `.get`
    fallback, so an implementation that deleted `_TRUST_SETTLE_SECONDS` outright would fail
    here. The earlier version of this test asserted only zeros and passed under exactly that
    deletion.

    Codex earns it on the measurement rather than on caution: its banner *is* its readiness
    marker and its dialog follows 0.081-0.084 s later, five launches out of five, so a capture
    landing in that window reports a ready agent that is about to stop. The gap has grown with
    each redraw since: 0.247-0.263 s on 0.158, and 0.262-0.460 s on 0.162 over 30 launches
    (`docs/acceptance-2026-10-09-codex-trust-settle.md`), hence 0.75 s.

    `claude` is 0.0 because ten launches raised no dialog on this host -- an *undefined* gap,
    not a zero one. On a host that does ask, this is the first thing to re-measure. (The same
    measurement covered `claude-remote`, the same binary under a second curated id, retired in
    0.41.0.)
    """
    session_id = SessionId.new()

    # Graceful keys come from the curated table `ProfileDefinition` validates against, so
    # they are part of each fixture rather than a shared constant -- codex takes a second
    # Enter that Claude does not.
    for profile_id, executable, argv, graceful, variant, expected in (
        (
            "claude",
            "claude",
            ("claude",),
            ("/exit", "Enter"),
            ("claude", "--remote-control", "{managed_name}"),
            0.0,
        ),
        ("codex", "codex", ("codex",), ("/exit", "Enter", "Enter"), None, 0.75),
        # Cursor's one-time startup tip holds its `Cursor` marker and comes 0.155-0.22 s
        # before the dialog (2026-12-08), hence 0.35 s by Codex's 1.6x rule.
        (
            "cursor-agent",
            "cursor-agent",
            ("cursor-agent",),
            ("/quit", "Enter", "Enter"),
            None,
            0.35,
        ),
    ):
        definition = ProfileDefinition(
            ProfileId(profile_id), executable, argv, ("--version",), graceful, variant
        )

        launched = build_launch_profile(
            definition, Path(f"/usr/bin/{executable}"), session_id, dict(_CURATED)
        )

        assert launched.trust_settle_seconds == expected


def test_an_unmeasured_agent_is_absent_from_the_table_rather_than_zero_in_it() -> None:
    """The table's stated rationale, enforced: a measured zero is not an unmeasured one."""
    from remote_agents.adapters.tmux.profiles import _TRUST_SETTLE_SECONDS

    assert set(_TRUST_SETTLE_SECONDS) == {"claude", "codex", "cursor-agent"}
    assert "opencode" not in _TRUST_SETTLE_SECONDS


def test_cursors_one_time_tip_shows_ready_before_its_trust_dialog() -> None:
    """Why `cursor-agent` has a settle at all, on the frames measured 2026-12-08.

    The first launch after Cursor's `hasShownAgentCommandTip` flag is unset draws only its
    tip, and the tip names the Cursor CLI: the launch marker is met while nothing yet says the
    agent will stop. The next frame is the trust dialog, which the launch must still see.
    """
    from remote_agents.adapters.agents.registry import provider_descriptors
    from remote_agents.adapters.tmux.trust import classify_trust_capture
    from remote_agents.domain.trust import TrustState

    fixtures = Path(__file__).parents[3] / "fixtures" / "grok_migration"
    tip = (fixtures / "legacy_tip_before_trust_100.txt").read_text(encoding="utf-8")
    dialog = (fixtures / "legacy_trust_after_tip_100.txt").read_text(encoding="utf-8")
    profile = build_launch_profile(
        ProfileDefinition(
            ProfileId("cursor-agent"),
            "cursor-agent",
            ("cursor-agent",),
            ("--version",),
            ("/quit", "Enter", "Enter"),
            None,
        ),
        Path("/usr/bin/cursor-agent"),
        SessionId.new(),
        dict(_CURATED),
    )
    (cursor,) = (item for item in provider_descriptors() if str(item.profile_id) == "cursor-agent")

    assert profile.shows_ready(tip)
    assert classify_trust_capture(tip, cursor.trust_dialog) is not TrustState.AWAITING
    assert classify_trust_capture(dialog, cursor.trust_dialog) is TrustState.AWAITING
    assert profile.trust_settle_seconds > 0.22


def test_the_settle_is_read_from_one_table_by_both_constructions() -> None:
    """Launch and resume must not be able to disagree about the same agent's settle.

    Asserted on **codex**, the one profile whose value differs from the default: on `claude`
    the two agree at 0.0 whether or not either construction consults the table at all, so the
    earlier version of this test proved nothing.

    A resumed profile carries no readiness marker, so *any* live pane counts as ready -- which
    makes a settle worth strictly more there than at launch, not less. Two constructions
    reading two tables is the shape that lets the more exposed one keep the default forever.
    """
    session_id = SessionId.new()
    definition = ProfileDefinition(
        ProfileId("codex"), "codex", ("codex",), ("--version",), ("/exit", "Enter", "Enter")
    )

    launched = build_launch_profile(definition, Path("/usr/bin/codex"), session_id, dict(_CURATED))
    resumed = build_resume_profile(
        definition,
        Path("/usr/bin/codex"),
        session_id,
        ProviderConversationId("conversation"),
        dict(_CURATED),
    )

    assert launched.trust_settle_seconds == 0.75
    assert resumed.trust_settle_seconds == launched.trust_settle_seconds


def test_only_codex_waits_for_a_daemon_handshake_and_both_constructions_agree() -> None:
    """Codex's launches and resumes are held until its footer is drawn (BL-037); an agent
    with no shared daemon is never held."""
    session_id = SessionId.new()
    codex = ProfileDefinition(
        ProfileId("codex"), "codex", ("codex",), ("--version",), ("/exit", "Enter", "Enter")
    )
    for definition, expected in ((codex, True), (_claude(), False)):
        profile_id = str(definition.profile_id)
        executable = definition.executable
        launched = build_launch_profile(
            definition, Path(f"/usr/bin/{executable}"), session_id, dict(_CURATED)
        )
        resumed = build_resume_profile(
            definition,
            Path(f"/usr/bin/{executable}"),
            session_id,
            ProviderConversationId("conversation"),
            dict(_CURATED),
        )
        assert (launched.handshake_marker is not None) is expected, profile_id
        assert resumed.handshake_marker == launched.handshake_marker, profile_id


def test_a_readiness_marker_is_a_string_the_agent_actually_draws() -> None:
    """**This one shipped broken and a live drill found it.**

    `_READINESS_MARKERS` is what `TmuxTerminal` waits to see before it calls a launch ready. The
    entry for opencode was `Ask anything...` — three ASCII full stops — and opencode draws
    `Ask anything…`, one U+2026. They never matched, so every opencode launch burned the whole
    20-second startup budget and landed in `startup_error`. Observed on the owner's own service
    on 2026-09-10 (session `35e1e810`: `startup_error`, 20 s after launch), while running a
    drill for something else entirely.

    Nothing caught it because the marker was only ever compared against itself. It is compared
    against a **real capture** here — the same committed pane dumps the trust parser is driven
    over, so the assertion is about what the agent draws rather than about what somebody typed.

    **All four providers, and getting there took the drill.** The first version of this checked
    claude and opencode only, because the captures this repository had for codex and
    cursor-agent were of their *folder-trust dialogs* — a screen that appears instead of the
    banner — and there was no way to launch either past that dialog without answering it. The
    review that read this said so plainly: the two markers left unchecked were in the same
    coverage gap that let the opencode bug ship. What closed it was the owner's live drill on
    2026-09-10, which trusted `basic-harness` for both agents; their ready screens could then be
    captured for the first time (`tests/fixtures/ready_screens/`).

    Every marker in the table is now compared against the screen its own agent draws.
    """
    from remote_agents.adapters.tmux.profiles import _READINESS_MARKERS

    captures = Path(__file__).resolve().parents[3] / "fixtures" / "ready_screens"
    for profile in ("claude", "codex", "cursor-agent", "opencode"):
        screen = profile
        drawn = (captures / f"{screen}.txt").read_text(encoding="utf-8")
        marker = _READINESS_MARKERS[profile]

        assert marker in drawn, (
            f"{profile} is launched waiting for {marker!r}, which is not on the screen it "
            "actually draws when it is ready — every launch will burn the whole startup "
            "budget and report a failure for an agent that came up fine"
        )


def test_the_identity_command_refuses_a_relative_interpreter(monkeypatch) -> None:
    """A relative interpreter would be looked up on the pane's `PATH`, which is what the
    absolute path exists to avoid."""
    monkeypatch.setattr("sys.executable", "python3")

    try:
        supervisor_id_command()
    except ValueError:
        return
    raise AssertionError("a relative interpreter was accepted")


def test_an_owned_server_replaces_the_private_one() -> None:
    """With an address this service chose, the pane is only a client of that server."""
    from remote_agents.ports.agent_server import AgentServerAddress

    definition = next(p for p in closed_profiles() if str(p.profile_id) == "opencode")
    address = AgentServerAddress("http://127.0.0.1:41000", "minted-password")

    profile = build_launch_profile(
        definition,
        Path("/tools/opencode"),
        SessionId.new(),
        {"PATH": "/tools"},
        version="opencode v2.5.1",
        server=address,
    )

    assert profile.argv[1:3] == ("--server", "http://127.0.0.1:41000")
    assert profile.argv[3] == "--session"
    assert profile.environment["OPENCODE_PASSWORD"] == "minted-password"

    private = build_launch_profile(
        definition,
        Path("/tools/opencode"),
        SessionId.new(),
        {"PATH": "/tools"},
        version="opencode v2.5.1",
    )
    assert private.argv[1] == "--standalone"
    assert "OPENCODE_PASSWORD" not in private.environment


def test_a_served_resume_names_its_conversation_and_the_server() -> None:
    from remote_agents.domain.conversations import ProviderConversationId
    from remote_agents.ports.agent_server import AgentServerAddress

    definition = next(p for p in closed_profiles() if str(p.profile_id) == "opencode")

    profile = build_resume_profile(
        definition,
        Path("/tools/opencode"),
        SessionId.new(),
        ProviderConversationId("ses_conversation"),
        {"PATH": "/tools"},
        version="opencode v2.5.1",
        server=AgentServerAddress("http://127.0.0.1:41001", "pw"),
    )

    assert profile.argv[1:] == (
        "--server",
        "http://127.0.0.1:41001",
        "--session",
        "ses_conversation",
    )


def test_an_opencode_resume_names_the_conversation_it_reopens() -> None:
    """The variable `OpenCodeServer.ensure` reads to adopt the engine already serving it.

    Measured 2026-12-16: the successor must launch against the conversation the predecessor
    ran, because that is what its server record is matched on and what the control addresses
    before the first mark exists. A fresh launch names its own root instead.
    """
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    fresh, resumed = SessionId.new(), SessionId.new()

    launch = build_launch_profile(
        definition, Path("/usr/bin/opencode"), fresh, dict(_CURATED), version="opencode v2.5.1"
    )
    profile = build_resume_profile(
        definition,
        Path("/usr/bin/opencode"),
        resumed,
        ProviderConversationId("ses_source-conversation"),
        dict(_CURATED),
        version="opencode v2.5.1",
    )

    assert launch.environment["REMOTE_AGENTS_OPENCODE_SESSION"] == opencode_session_id(str(fresh))
    assert profile.environment["REMOTE_AGENTS_OPENCODE_SESSION"] == "ses_source-conversation", (
        "a resume names the conversation it reopens, which is what the engine is matched on"
    )
    assert profile.environment[SESSION_ID_VARIABLE] == str(resumed)


def _opencode_profiles(server: AgentServerAddress | None, environment: dict[str, str]):
    """A launch and a resume of OpenCode 2 under one address, with the ids they name."""
    definition = next(p for p in closed_profiles() if p.profile_id == ProfileId("opencode"))
    session = SessionId.new()
    launch = build_launch_profile(
        definition,
        Path("/usr/bin/opencode"),
        session,
        environment,
        version="opencode v2.5.1",
        server=server,
    )
    resume = build_resume_profile(
        definition,
        Path("/usr/bin/opencode"),
        session,
        ProviderConversationId("ses_source-conversation"),
        environment,
        version="opencode v2.5.1",
        server=server,
    )
    return (launch, opencode_session_id(str(session))), (resume, "ses_source-conversation")


def test_a_shared_pane_names_its_conversation_and_carries_no_identity() -> None:
    """The pane restarts a stopped service with its own environment, so every session on the
    host would then inherit whatever this one carries. Measured on 2.5.1 in
    `tests/live/test_opencode_shared_service.py`.

    The curated environment holds all four here, as it would if the service itself had been
    started from a managed pane.
    """
    identity = {
        "OPENCODE_PASSWORD": "leaked",
        SESSION_ID_VARIABLE: "leaked",
        "REMOTE_AGENTS_OPENCODE_SESSION": "leaked",
        HANDOFF_VERSIONS_VARIABLE: "leaked",
    }
    address = AgentServerAddress("http://127.0.0.1:49374", "service-password", shared=True)

    for profile, conversation in _opencode_profiles(address, _CURATED | identity):
        assert profile.argv == ("/usr/bin/opencode", "--session", conversation)
        assert not identity.keys() & profile.environment.keys()
        assert "service-password" not in repr((profile.argv, profile.environment))
        assert profile.environment[SUPERVISOR_ID_COMMAND_VARIABLE] == supervisor_id_command()
        assert _CURATED.items() <= profile.environment.items()


def test_an_owned_or_absent_server_keeps_the_pane_it_had() -> None:
    owned = AgentServerAddress("http://127.0.0.1:41000", "minted")

    for server, arguments, password in (
        (None, ("--standalone", "--session"), {}),
        (
            owned,
            ("--server", "http://127.0.0.1:41000", "--session"),
            {"OPENCODE_PASSWORD": "minted"},
        ),
    ):
        for profile, conversation in _opencode_profiles(server, dict(_CURATED)):
            session = profile.environment[SESSION_ID_VARIABLE]
            assert SessionId.parse(session)
            assert profile.argv == ("/usr/bin/opencode", *arguments, conversation)
            assert profile.environment == _CURATED | password | {
                "REMOTE_AGENTS_OPENCODE_SESSION": conversation,
                SESSION_ID_VARIABLE: session,
                HANDOFF_VERSIONS_VARIABLE: "1,2",
                SUPERVISOR_ID_COMMAND_VARIABLE: supervisor_id_command(),
            }


def test_a_shared_address_changes_no_other_agent() -> None:
    address = AgentServerAddress("http://127.0.0.1:49374", "pw", shared=True)
    session = SessionId.new()
    for definition in closed_profiles():
        if definition.profile_id == ProfileId("opencode"):
            continue
        executable = Path(f"/usr/bin/{definition.executable}")
        assert build_launch_profile(
            definition, executable, session, dict(_CURATED), server=address
        ) == build_launch_profile(definition, executable, session, dict(_CURATED))
