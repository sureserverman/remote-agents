"""Console operations are named methods over codec-generated targets, like every other.

No free-text target reaches the runner, because no method takes one: each builds its own
argv from typed identifiers through the codec (DEC-001). This file used to open by saying
the generic `mutate` entry "still refuses everything it refused" — that entry is gone, its
guard having been circular (the only thing needing an allow-list was the entry point that
carried it), and the shape that replaced it is asserted in
`tests/architecture/test_the_agent_is_addressed_by_pane.py`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.domain.models import ProfileId, ProjectId, SessionId

_SESSION = SessionId.parse("01234567-89ab-cdef-0123-456789abcdef")
_EXACT = "ra-01234567-89ab-cdef-0123-456789abcdef:"
_BASE = ("tmux", "-L", "remote-agents-test-console")


class RecordingRunner:
    def __init__(self, output: str = "", error: RuntimeError | None = None) -> None:
        self.output = output
        self.error = error
        self.calls: list[tuple[str, ...]] = []

    async def run(self, *argv: str) -> str:
        self.calls.append(argv)
        if self.error is not None:
            raise self.error
        return self.output


def gateway(runner: RecordingRunner) -> TmuxGateway:
    return TmuxGateway("remote-agents-test-console", runner)


async def test_console_exists_asks_has_session_and_reads_an_absent_server_as_no() -> None:
    runner = RecordingRunner()
    assert await gateway(runner).console_exists() is True
    assert runner.calls == [(*_BASE, "has-session", "-t", "ra-console:")]

    absent = RecordingRunner(error=RuntimeError("no server running on /tmp/tmux-1000/x"))
    assert await gateway(absent).console_exists() is False

    gone = RecordingRunner(error=RuntimeError("can't find session: ra-console"))
    assert await gateway(gone).console_exists() is False


async def test_create_console_runs_the_dashboard_command_detached(tmp_path: Path) -> None:
    runner = RecordingRunner()
    await gateway(runner).create_console((sys.executable, "-m", "remote_agents"), tmp_path)
    assert runner.calls == [
        (
            *_BASE,
            "new-session",
            "-d",
            "-s",
            "ra-console",
            "-c",
            str(tmp_path),
            sys.executable,
            "-m",
            "remote_agents",
        )
    ]


async def test_create_console_refuses_an_empty_command_or_a_bad_directory(
    tmp_path: Path,
) -> None:
    runner = RecordingRunner()
    with pytest.raises(ValueError):
        await gateway(runner).create_console((), tmp_path)
    with pytest.raises(ValueError):
        await gateway(runner).create_console(("cmd",), Path("relative/dir"))
    assert runner.calls == []


async def test_the_status_flash_uses_a_generated_target_only() -> None:
    """What is left of this once the tab mechanism's focus and switch operations are gone.

    `select-window`, `switch-client -t <session>` and `switch-client -t ra-console:` were the
    console's three ways to move a client between windows and sessions. All three retired
    with the tabs (Task 2.4): the console has one window, and it reaches an agent by
    exchanging panes rather than by moving the client anywhere.
    """
    runner = RecordingRunner()
    await gateway(runner).display_message("agent finished: opaque-editor")
    assert runner.calls == [
        (*_BASE, "display-message", "-l", "--", "agent finished: opaque-editor"),
    ]


async def test_the_console_binding_is_installed_on_our_socket_with_a_validated_key() -> None:
    """Both actions of the key budget, on our socket, with the key validated either way.

    `select-window 0` was what *every* binding did under the tab model. It cannot be that
    now: under the swap model the owner is already on window 0, and what they need is the
    projects surface exchanged back into the left slot — which tmux cannot decide on its own,
    because it cannot read our pane marks. So the projects key runs our program instead.
    """
    from remote_agents.ports.console import ConsoleBindingAction

    runner = RecordingRunner()
    projects = ("/usr/bin/python3", "-m", "remote_agents", "console", "projects")
    await gateway(runner).install_console_binding(
        "F12", ConsoleBindingAction.SHOW_PROJECTS, projects
    )
    await gateway(runner).install_console_binding(
        "C-a", ConsoleBindingAction.SHOW_PROJECTS, projects
    )
    for call, key in zip(
        (call for call in runner.calls if call[3] == "bind-key"), ("F12", "C-a"), strict=True
    ):
        assert call[:-1] == (
            *_BASE,
            "bind-key",
            "-n",
            "-N",
            "remote-agents: show_projects",
            key,
            "run-shell",
        )
        assert "/usr/bin/python3 -m remote_agents console projects" in call[-1]
    for key in ("", "two words", "a;b", "$(rm)", "péché", "C-", "C-;"):
        with pytest.raises(ValueError):
            await gateway(runner).install_console_binding(
                key, ConsoleBindingAction.SHOW_PROJECTS, projects
            )


async def test_the_tagged_keys_are_read_from_one_table_on_our_socket() -> None:
    from remote_agents.ports.console import ConsoleKeyTable

    runner = RecordingRunner(
        "C-b     Send the prefix key\nh       remote-agents: toggle_panes\nM-w     mine\n"
    )
    tagged = await gateway(runner).tagged_console_bindings(ConsoleKeyTable.PREFIX)
    assert tagged == frozenset({"h"})
    assert runner.calls == [(*_BASE, "list-keys", "-N", "-T", "prefix")]


async def test_a_retired_key_is_unbound_on_our_socket_with_a_validated_key() -> None:
    from remote_agents.ports.console import ConsoleKeyTable

    runner = RecordingRunner()
    await gateway(runner).remove_console_binding(ConsoleKeyTable.ROOT, "F3")
    assert runner.calls == [(*_BASE, "unbind-key", "-T", "root", "F3")]
    with pytest.raises(ValueError):
        await gateway(runner).remove_console_binding(ConsoleKeyTable.ROOT, "F3;kill-server")


async def test_a_projects_binding_with_nothing_to_run_is_refused() -> None:
    """Not hypothetical: the composer's projects command defaulted to empty for one commit
    of this branch, and every console built without one failed to come up at all."""
    from remote_agents.ports.console import ConsoleBindingAction

    runner = RecordingRunner()
    with pytest.raises(ValueError, match="needs the command"):
        await gateway(runner).install_console_binding("F12", ConsoleBindingAction.SHOW_PROJECTS)
    assert runner.calls == [], "a refused binding must not reach tmux at all"


async def test_a_command_with_a_space_in_its_path_stays_one_command() -> None:
    """`run-shell` takes one shell string, so an unquoted join is a different command.

    The composition root builds this from `sys.executable`, which on a real host is exactly
    the kind of path that turns out to have a space in it.
    """
    from remote_agents.ports.console import ConsoleBindingAction

    runner = RecordingRunner()
    await gateway(runner).install_console_binding(
        "F12",
        ConsoleBindingAction.SHOW_PROJECTS,
        ("/home/a b/python", "-m", "remote_agents", "console", "projects"),
    )
    import shlex

    script = shlex.split(runner.calls[-1][-1])[-1]
    assert "'/home/a b/python' -m remote_agents console projects" in script


async def test_a_command_bearing_a_hash_never_reaches_tmux_own_format_engine() -> None:
    """`/bin/sh` is not the only reader of a `run-shell` string — tmux expands it first.

    The mirror of the space-in-path test above, for the second interpreter. Probed on real
    tmux 3.4 rather than read off the manual: `run-shell "echo '#{pane_id}'"` printed `%0`,
    and `run-shell "echo '#(id -u)'"` printed nothing, because tmux ran the `#(...)` through
    its own format engine. `shlex.quote` leaves `#` alone — it is not a shell metacharacter
    there — so without doubling it, a path containing `#{` or `#(` would be substituted away
    or would execute. The same probe confirms `##` is the escape: `##{pane_id}` came back as
    the literal `#{pane_id}`.

    Not reachable from today's caller, which builds a fixed tuple from `sys.executable`. It
    is closed now because the next binding built from a project path or a profile name would
    reintroduce it silently.
    """
    from remote_agents.ports.console import ConsoleBindingAction

    runner = RecordingRunner()
    await gateway(runner).install_console_binding(
        "F12",
        ConsoleBindingAction.SHOW_PROJECTS,
        ("/opt/py#{pane_id}/bin/python", "-m", "remote_agents", "console", "projects"),
    )
    command = runner.calls[-1][-1]
    assert "##{pane_id}" in command, "an unescaped # is a tmux format, not a path"
    assert "/opt/py#{pane_id}" not in command, "the path must escape its format"

    runner = RecordingRunner()
    await gateway(runner).install_console_binding(
        "F12", ConsoleBindingAction.SHOW_PROJECTS, ("/opt/#(id -u)/python", "-m", "remote_agents")
    )
    assert "##(id -u)" in runner.calls[-1][-1], "#(...) runs a command through tmux's engine"


async def test_a_gone_target_is_typed_for_every_single_target_console_operation() -> None:
    """The race capture()/mutate() were built for — the object vanishing between the
    caller's decision and the call landing — gets the same TerminalTargetMissing typing
    on every new single-target operation, so existing handlers catch it uniformly."""
    from remote_agents.ports.console import ConsolePaneSlot
    from remote_agents.ports.terminal import TerminalTargetMissing

    gone = RuntimeError("can't find session: whatever")
    with pytest.raises(TerminalTargetMissing):
        await gateway(RecordingRunner(error=gone)).mark_console_slot("%3", ConsolePaneSlot.FEED)
    with pytest.raises(TerminalTargetMissing):
        await gateway(RecordingRunner(error=gone)).split_console_pane(
            "%1", ("true",), Path("/tmp"), vertical=True, percent=33
        )


async def test_a_broken_tmux_is_never_misread_as_an_absent_console() -> None:
    """The unmatched-error branch: anything that is not an absent server or target keeps
    its type and propagates — the failure mode the inventory docstring warns about."""
    broken = RuntimeError("server exited unexpectedly")
    with pytest.raises(RuntimeError, match="server exited unexpectedly"):
        await gateway(RecordingRunner(error=broken)).console_exists()
    with pytest.raises(RuntimeError, match="server exited unexpectedly"):
        await gateway(RecordingRunner(error=broken)).console_zoomed_pane()


async def test_the_zoom_probe_parses_and_degrades_per_branch() -> None:
    """Every branch of the flash's guard, which reads a zoom flag now rather than a window.

    An unzoomed console, garbage, an absent console and an absent server all answer "nothing
    is hiding the feed" — the honest reading, and the one that leaves the flash silent rather
    than firing on a probe that failed. A genuinely broken tmux keeps its error type, so it
    is not misread as a console that simply is not zoomed.
    """
    assert await gateway(RecordingRunner(output="1|%4\n")).console_zoomed_pane() == "%4"
    assert await gateway(RecordingRunner(output="0|%4\n")).console_zoomed_pane() is None
    assert await gateway(RecordingRunner(output="garbage")).console_zoomed_pane() is None
    assert await gateway(RecordingRunner(output="1|notapane")).console_zoomed_pane() is None
    for message in ("no server running on /tmp/x", "can't find session: ra-console"):
        absent = RecordingRunner(error=RuntimeError(message))
        assert await gateway(absent).console_zoomed_pane() is None
    with pytest.raises(RuntimeError, match="server exited"):
        await gateway(
            RecordingRunner(error=RuntimeError("server exited unexpectedly"))
        ).console_zoomed_pane()


async def test_launch_stamps_identity_on_the_pane_and_leaves_the_session_bare(
    tmp_path: Path,
) -> None:
    """Every identity option `-p`, and not one of them at session scope.

    The absence is the load-bearing half. tmux resolves `#{@option}` by falling back
    pane → session, so a session-scoped twin keeps answering with the agent's identity
    after the agent's pane has moved out — and whatever pane takes its place inherits it.
    Probed on tmux 3.4 (2026-08-19) and pinned live in
    `tests/contract/adapters/tmux/test_feature_probe.py`.
    """
    runner = RecordingRunner()
    await gateway(runner).launch(
        _SESSION, ProjectId("opaque-editor"), ProfileId("claude"), tmp_path
    )

    identity = (
        "@remote_agents_schema",
        "@remote_agents_id",
        "@remote_agents_project_id",
        "@remote_agents_profile",
    )
    marks = [call for call in runner.calls if any(option in call for option in identity)]
    # Schema last: it is the commit record the skip gate reads, so it must not become true
    # before the three fields it certifies have landed. See `codec.pane_mark_args`.
    assert [call[3:] for call in marks] == [
        ("set-option", "-p", "-t", _EXACT, "@remote_agents_id", str(_SESSION)),
        ("set-option", "-p", "-t", _EXACT, "@remote_agents_project_id", "opaque-editor"),
        ("set-option", "-p", "-t", _EXACT, "@remote_agents_profile", "claude"),
        ("set-option", "-p", "-t", _EXACT, "@remote_agents_schema", "2"),
    ]
    assert all(call[:3] == _BASE for call in marks)
    assert not [call for call in marks if "-p" not in call]


async def test_launch_still_makes_the_pane_survive_its_agent(tmp_path: Path) -> None:
    """`remain-on-exit` is set on the **pane**, so the protection travels with the agent.

    It is a window option, and a window option does not move with a pane: armed at window
    scope, an agent swapped into another window lands unprotected, and its exit destroys the
    pane outright — no `pane_dead` evidence for DEC-021's read-only attach, and the host
    window losing its last pane takes that session with it. An earlier draft of this test
    asserted the session-scoped form and explained that identity could not be inherited from
    it, which was true and beside the point: the question is not what can be inherited but
    what travels. Pinned live as Claim 9."""
    runner = RecordingRunner()
    await gateway(runner).launch(
        _SESSION, ProjectId("opaque-editor"), ProfileId("claude"), tmp_path
    )

    assert (*_BASE, "set-option", "-p", "-t", _EXACT, "remain-on-exit", "on") in runner.calls


async def test_publishing_a_selection_writes_the_console_session_option() -> None:
    """One writer, on the console session, so three reader processes see one answer."""
    runner = RecordingRunner()
    session_id = SessionId.new()

    await gateway(runner).publish_selection(session_id)

    assert runner.calls == [
        (
            *_BASE,
            "set-option",
            "-t",
            "ra-console:",
            "@remote_agents_selected_session",
            str(session_id),
        )
    ]


async def test_publishing_nothing_writes_an_empty_value_rather_than_skipping() -> None:
    """A cleared cursor is a publication. Not writing it leaves the last one standing.

    That is the stale selection a chord pressed in another pane would then act on, and two of
    those chords end a session with no confirmation (DEC-018, DEC-052, DEC-062).
    """
    runner = RecordingRunner()

    await gateway(runner).publish_selection(None)

    assert runner.calls[0][-2:] == ("@remote_agents_selected_session", "")


async def test_reading_a_selection_decodes_the_session_it_names() -> None:
    session_id = SessionId.new()
    runner = RecordingRunner(output=f"{session_id}\n")

    assert await gateway(runner).read_selection() == session_id
    assert runner.calls == [
        (*_BASE, "show-options", "-qv", "-t", "ra-console:", "@remote_agents_selected_session")
    ]


async def test_an_unset_or_malformed_option_reads_as_no_selection() -> None:
    """`-q` makes an unset option the empty string, so "never published" needs no branch.

    And a value this process did not write decodes to nothing rather than to something
    addressable — the chord layer acts on whatever comes back.
    """
    assert await gateway(RecordingRunner(output="")).read_selection() is None
    assert await gateway(RecordingRunner(output="\n")).read_selection() is None
    assert await gateway(RecordingRunner(output="ra-console")).read_selection() is None


#: One `list-panes -a` line: session, window, pane index, pane id, schema, identity, slot.
def _arrangement_line(
    session_name: str, pane_id: str, *, schema: str = "", identity: str = "", slot: str = ""
) -> str:
    return "|".join((session_name, "0", "0", pane_id, schema, identity, slot))


_AGENT_SESSION = "ra-01234567-89ab-cdef-0123-456789abcdef"


@pytest.mark.parametrize(
    ("name", "line", "holds"),
    [
        (
            "a console pane, on the console and carrying its slot mark",
            _arrangement_line("ra-console", "%1", slot="sessions"),
            True,
        ),
        (
            "the projects pane exiled by a DEC-040 exchange: keeps its mark, is not on the console",
            _arrangement_line(_AGENT_SESSION, "%1", slot="main"),
            False,
        ),
        (
            "a displaced agent's pane hosted by the console: on the console, no mark of ours",
            _arrangement_line("ra-console", "%1", schema="2", identity=_AGENT_SESSION[3:]),
            False,
        ),
        (
            "some other pane on our server, neither on the console nor marked",
            _arrangement_line("ra-scratch", "%1"),
            False,
        ),
    ],
)
async def test_the_read_side_gate_needs_both_the_mark_and_the_console(
    name: str, line: str, holds: bool
) -> None:
    """`holds_console_slot` is the authorization behind two unconfirmed stops, so it is pinned.

    Two facts, and each is load-bearing on its own. The **mark** alone is not enough because it
    travels with the pane (DEC-038): `swap-pane -d` parks the projects pane in an agent's own
    window and it keeps the slot it was given, which is hazard case (b) — a surface reading the
    real console's selection from a window that is not one of its panes. The **console** alone
    is not enough because the console window hosts a displaced agent's pane, which is on
    `ra-console` and is emphatically not ours.

    Driven through the real codec's wire format rather than a fake, because what is being
    asserted is a decoding as much as a filter: `on_console` and `console_slot` are the first
    and last fields of `ARRANGEMENT_FORMAT`, and a test built on a hand-made `HostedPane` would
    keep passing if that decoding drifted.
    """
    runner = RecordingRunner(output=line)

    assert await gateway(runner).holds_console_slot("%1") is holds, name


async def test_the_gate_refuses_a_pane_the_arrangement_does_not_mention() -> None:
    """A pane id nobody lists is not one of the console's, and an absent server lists nothing.

    `pane_arrangement` answers an absent server with an empty arrangement rather than raising,
    so this is the same branch as "the console is gone" — and refusal is the right answer to
    both. The safe side of a question whose wrong answer is a stop against a session in
    somebody else's console.
    """
    listed = RecordingRunner(output=_arrangement_line("ra-console", "%1", slot="sessions"))
    absent = RecordingRunner(
        error=RuntimeError("no server running on /tmp/tmux-1000/remote-agents")
    )

    assert await gateway(listed).holds_console_slot("%9") is False
    assert await gateway(absent).holds_console_slot("%1") is False


async def test_kill_console_names_the_console_session_and_reads_a_gone_console_as_done() -> None:
    """The port's one destructive verb, at argv level: `kill-session` against the console.

    **A session target rather than a pane id, and the split in `TmuxGateway`'s own docstring
    is why.** `destroy` names a pane because it acts on *the agent*, which moves between
    windows; this acts on a container the owner navigates, and the container is the whole
    point — there is no agent to miss, because `ConsoleComposer.close()` has already sent one
    home and refused to call this at all if it could not (DEC-040).

    **Gone is done, not an error.** A second press of F10 arrives at a console that is already
    dead, and so does the deploy's `console close` run twice; both mean the thing this verb
    exists to achieve. An absent server says the same thing more loudly — the dedicated server
    holds the console, so no server is no console.
    """
    runner = RecordingRunner()
    await gateway(runner).kill_console()
    assert runner.calls == [
        (*_BASE, "display-message", "-p", "-t", "ra-console:", "#{window_zoomed_flag}|#{pane_id}"),
        (*_BASE, "kill-session", "-t", "ra-console:"),
    ]

    gone = RecordingRunner(error=RuntimeError("can't find session: ra-console"))
    await gateway(gone).kill_console()

    absent = RecordingRunner(error=RuntimeError("no server running on /tmp/tmux-1000/x"))
    await gateway(absent).kill_console()


async def test_kill_console_lets_a_real_tmux_failure_through() -> None:
    """Anything that is not "already gone" keeps its type, so a broken tmux is not success.

    The failure direction that matters for a destructive verb is the inverse of the usual one:
    swallowing an error here reports a console closed while it is still standing, and the
    caller flashes nothing and exits zero.
    """
    broken = RecordingRunner(error=RuntimeError("lost server"))
    with pytest.raises(RuntimeError, match="lost server"):
        await gateway(broken).kill_console()


# --- console facelift sub-plan 2 Task 1.5: the bar's three publications -----------------------


async def test_the_bar_publications_are_issued_on_our_socket_through_the_codec() -> None:
    from bar_console import NIGHT

    from remote_agents.adapters.tmux.codec import (
        remote_control_words_args,
        session_selected_args,
        typing_args,
    )
    from remote_agents.ports.console import RemoteControlMark, RemoteControlTone

    marks = (RemoteControlMark("codex", "on", RemoteControlTone.ON),)
    runner = RecordingRunner()
    tmux = gateway(runner)

    await tmux.publish_session_selected(True)
    await tmux.publish_typing(None)
    await tmux.publish_remote_control(marks, NIGHT)
    await tmux.publish_remote_control(None, NIGHT)

    assert runner.calls == [
        (*_BASE, *session_selected_args(True)),
        (*_BASE, *typing_args(None)),
        *((*_BASE, *argv) for argv in remote_control_words_args(marks, NIGHT)),
        *((*_BASE, *argv) for argv in remote_control_words_args(None, NIGHT)),
    ]


async def test_status_bar_install_sets_the_console_session_options_and_nothing_wider() -> None:
    """Sub-plan 2 Task 2.1: the bar is issued on our socket, on the console session only."""
    from bar_console import NIGHT

    from remote_agents.adapters.tmux.codec import (
        console_background_hook_args,
        console_bar_click_args,
        console_clients_args,
        status_format_args,
    )
    from remote_agents.adapters.tui.keys import status_bar_keys

    runner = RecordingRunner()
    await gateway(runner).install_status_bar(status_bar_keys(), NIGHT)

    assert runner.calls == [
        *((*_BASE, *argv) for argv in status_format_args(status_bar_keys(), NIGHT)),
        *((*_BASE, *argv) for argv in console_background_hook_args(NIGHT.window)),
        (*_BASE, *console_clients_args()),
        (*_BASE, *console_bar_click_args(status_bar_keys())),
    ]
    # Two things are server-wide, and on purpose: the detach hook that puts the terminal's own
    # background back, which a session hook would miss when F10 kills the session, and the
    # click, because tmux has no key table of one session; its condition names the console.
    click = runner.calls.pop()
    assert click[len(_BASE)] == "bind-key"
    wide = [call for call in runner.calls if "-g" in call]
    assert [call[len(_BASE) + 2] for call in wide] == ["client-detached[1]"]
    for call in runner.calls:
        if call not in wide:
            assert call[call.index("-t") + 1] == "ra-console:"


async def test_status_bar_install_paints_the_terminals_already_attached() -> None:
    """A theme switch reaches a terminal attached before it; its attach hook had the old colour."""
    from bar_console import NIGHT

    from remote_agents.adapters.tmux.codec import paint_client_args
    from remote_agents.adapters.tui.keys import status_bar_keys

    runner = RecordingRunner(output="/dev/pts/5\n/dev/pts/9\n")
    await gateway(runner).install_status_bar(status_bar_keys(), NIGHT)

    assert runner.calls[-3:-1] == [
        (*_BASE, *paint_client_args("/dev/pts/5", NIGHT.window)),
        (*_BASE, *paint_client_args("/dev/pts/9", NIGHT.window)),
    ]


async def test_status_bar_install_lets_a_tmux_failure_through_for_the_composer_to_log() -> None:
    from bar_console import NIGHT

    from remote_agents.adapters.tui.keys import status_bar_keys

    with pytest.raises(RuntimeError):
        await gateway(RecordingRunner(error=RuntimeError("tmux said no"))).install_status_bar(
            status_bar_keys(), NIGHT
        )


_NOTES = Path(__file__).resolve().parents[3] / "fixtures/tmux/list_keys_notes_prefix_3.4.txt"


def test_list_keys_notes_parse() -> None:
    """`list-keys -N` prints the key, padding, then the note (tmux 3.4, captured with no config).

    So the key is the first whitespace-separated token and the note is the rest, which holds for
    every one of tmux's own noted defaults -- punctuation keys included. None of them carries
    the `remote-agents:` prefix the composer tags its bindings with, so a reconcile that reads
    the prefix cannot take tmux's defaults for ours (BL-096, Task 3.1).
    """
    lines = [line for line in _NOTES.read_text(encoding="utf-8").splitlines() if line.strip()]
    parsed = dict(line.split(None, 1) for line in lines)

    assert len(parsed) == len(lines) == 83, "a key was split into more than one token"
    assert parsed["C-b"] == "Send the prefix key"
    assert parsed['"'] == "Split window vertically"
    assert parsed["PPage"].startswith("Enter copy mode")
    assert not any(note.startswith("remote-agents:") for note in parsed.values())


# --- the boot read waits out a server caught exiting (BL-136, DEC-141) ------------------------

_EXITING = RuntimeError("server exited unexpectedly")


class ScriptedRunner:
    """Answers each call with the next scripted outcome: an error to raise, or output."""

    def __init__(self, *outcomes: RuntimeError | str) -> None:
        self.outcomes = list(outcomes)
        self.calls = 0

    async def run(self, *argv: str) -> str:
        self.calls += 1
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, RuntimeError):
            raise outcome
        return outcome


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    from remote_agents.adapters.tmux import gateway as gateway_module

    monkeypatch.setattr(gateway_module, "_EXITING_PAUSE_SECONDS", 0)


async def test_a_server_caught_exiting_then_gone_reads_as_no_server(no_pause: None) -> None:
    runner = ScriptedRunner(_EXITING, _EXITING, RuntimeError("no server running on /tmp/x"))

    assert await TmuxGateway("remote-agents-test-console", runner).server_started_at() is None
    assert runner.calls == 3


async def test_a_server_caught_exiting_then_up_reads_its_start(no_pause: None) -> None:
    runner = ScriptedRunner(_EXITING, "1795069997\n")

    started = await TmuxGateway("remote-agents-test-console", runner).server_started_at()

    assert started is not None and int(started.timestamp()) == 1795069997


async def test_a_server_that_keeps_saying_it_exited_is_still_an_error(no_pause: None) -> None:
    """Past the bound the phrase is raised, never read as an absent server."""
    from remote_agents.adapters.tmux.gateway import _EXITING_RETRIES

    runner = ScriptedRunner(_EXITING)

    with pytest.raises(RuntimeError, match="server exited unexpectedly"):
        await TmuxGateway("remote-agents-test-console", runner).server_started_at()
    assert runner.calls == _EXITING_RETRIES + 1


async def test_any_other_error_is_raised_at_once_with_no_second_call(no_pause: None) -> None:
    runner = ScriptedRunner(RuntimeError("protocol version mismatch"))

    with pytest.raises(RuntimeError, match="protocol version mismatch"):
        await TmuxGateway("remote-agents-test-console", runner).server_started_at()
    assert runner.calls == 1


async def test_inventory_still_raises_the_phrase_on_its_first_call() -> None:
    runner = ScriptedRunner(_EXITING)

    with pytest.raises(RuntimeError, match="server exited unexpectedly"):
        await TmuxGateway("remote-agents-test-console", runner).inventory()
    assert runner.calls == 1
