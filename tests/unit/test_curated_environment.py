"""The launch environment a managed pane gets, and the one field that was missing from it."""

from __future__ import annotations

from remote_agents.composition.tui import _curated_environment


def test_a_composer_with_no_terminal_still_hands_the_agent_a_colour_capable_term() -> None:
    """The bug this exists for: the bot is a systemd service, and a service has no TERM.

    `execvpe` replaces the environment rather than adding to it, so an absent TERM reached the
    agent as an absent TERM — and every agent CLI's colour detection answers "no capability" to
    that. Sessions launched from the bot rendered white; the identical session launched from the
    TUI, which always has a terminal, rendered in colour.
    """
    curated = _curated_environment({"HOME": "/home/owner", "PATH": "/usr/bin"})

    assert curated["TERM"] == "xterm-256color"


def test_a_composer_with_a_terminal_keeps_the_one_it_has() -> None:
    """The default is a floor for the case with no answer, never an override of a real one."""
    curated = _curated_environment({"HOME": "/home/owner", "TERM": "screen-256color"})

    assert curated["TERM"] == "screen-256color"


def test_a_terminal_that_announces_it_knows_nothing_is_treated_as_absent() -> None:
    """`dumb` is what a process reports when it has no terminal information, which is this case."""
    curated = _curated_environment({"TERM": "dumb"})

    assert curated["TERM"] == "xterm-256color"


def test_colorterm_is_carried_when_the_composer_has_one() -> None:
    curated = _curated_environment({"TERM": "xterm-256color", "COLORTERM": "truecolor"})

    assert curated["COLORTERM"] == "truecolor"


def test_colorterm_is_never_invented() -> None:
    """A truecolour claim is the terminal's to make; a service with no terminal cannot make it."""
    assert "COLORTERM" not in _curated_environment({"HOME": "/home/owner"})


def test_nothing_outside_the_allowlist_reaches_the_agent() -> None:
    """This mapping is the whole environment the pane gets, so a leak here is a leak into it."""
    curated = _curated_environment(
        {"HOME": "/home/owner", "AWS_SECRET_ACCESS_KEY": "not-this", "TERM": "xterm"}
    )

    assert set(curated) == {"HOME", "TERM"}


_LOGIN_SESSION = {
    "XDG_RUNTIME_DIR": "/run/user/1000",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    "DISPLAY": ":0",
    "WAYLAND_DISPLAY": "wayland-0",
    "XAUTHORITY": "/run/user/1000/.mutter-Xwaylandauth.ABC123",
    "SSH_AUTH_SOCK": "/run/user/1000/keyring/ssh",
}


def test_the_owners_login_session_reaches_the_agent_by_address() -> None:
    """Without these a pane had no user bus, no keyring, no desktop dialog and no SSH agent.

    `systemctl --user` failed with "Failed to connect to bus", and `gh` could not read its
    token, in a session whose service had every one of these variables. Each is the address of
    a socket or file the owner's user can already open, which is why it may pass and a
    credential may not.
    """
    curated = _curated_environment({"HOME": "/home/owner", **_LOGIN_SESSION})

    assert {name: curated[name] for name in _LOGIN_SESSION} == _LOGIN_SESSION


def test_a_login_session_address_is_never_invented() -> None:
    """A composer started before the desktop exported its display has none to pass on."""
    curated = _curated_environment({"HOME": "/home/o", "SSH_AUTH_SOCK": "/tmp/agent.sock"})

    assert set(curated) == {"HOME", "TERM", "SSH_AUTH_SOCK"}


def test_pi_plan_continuation_switches_pass_through_when_set() -> None:
    """BL-201: a Pi started from a managed pane continues its plan like a terminal Pi."""
    curated = _curated_environment(
        {
            "HOME": "/home/owner",
            "PI_PLAN_CONTINUE": "1",
            "PI_PLAN_CONTINUE_MAX": "3",
            "PI_PLAN_CONTINUE_HOOK_TIMEOUT": "9",
        }
    )

    assert curated["PI_PLAN_CONTINUE"] == "1"
    assert curated["PI_PLAN_CONTINUE_MAX"] == "3"
    assert curated["PI_PLAN_CONTINUE_HOOK_TIMEOUT"] == "9"


def test_pi_plan_continuation_switches_are_not_invented() -> None:
    curated = _curated_environment({"HOME": "/home/owner"})

    assert "PI_PLAN_CONTINUE" not in curated
    assert "PI_PLAN_CONTINUE_MAX" not in curated
    assert "PI_PLAN_CONTINUE_HOOK_TIMEOUT" not in curated


def test_an_export_of_the_services_own_reaches_no_pane() -> None:
    """So the variables of `telemetry_launch` are the only ones a pane has of an export."""
    curated = _curated_environment(
        {
            "HOME": "/home/owner",
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "OTEL_LOGS_EXPORTER": "otlp",
            "OTEL_LOG_USER_PROMPTS": "1",
        }
    )

    assert set(curated) == {"HOME", "TERM"}
