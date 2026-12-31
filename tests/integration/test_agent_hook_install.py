"""Installing the agent hooks must survive a real settings file, or refuse to touch it.

Every case here builds its own settings file under ``tmp_path``. Nothing in this module reads,
writes, or names the operator's own ``~/.claude/settings.json``: that file configures the very
agent session this suite is run from, which is why the installer takes the path to operate on
as an argument instead of resolving one for itself.

The fixture below mirrors the shape of a settings file that has been lived in — unrelated
top-level keys, an unrelated ``PostToolUse`` hook, and, critically, a pre-existing
``SessionEnd`` hook belonging to somebody else. ``SessionEnd`` is one of the four events this
installer adds, so a fixture with an empty ``hooks`` block would let a merge that clobbers an
event array pass unnoticed.
"""

from __future__ import annotations

import fcntl
import io
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from remote_agents.adapters.agents import registry as hook_install
from remote_agents.adapters.agents.claude.hooks import (
    INSTALLED_EVENTS,
    RETIRED_EVENTS,
    STEP_EVENTS,
)
from remote_agents.adapters.agents.hook_licences import hook_licence
from remote_agents.adapters.agents.hook_settings import (
    HookInstallError,
    _without_our_groups,
    read_settings_document,
)
from remote_agents.adapters.agents.opencode.plugin import rendered_by_this_build
from remote_agents.adapters.agents.pi.extension import EXTENSION_MARKER, extension_source
from remote_agents.adapters.agents.registry import (
    agent_event_command,
    default_settings_path,
    grok_hook_state,
    hook_state,
    hooks_missing,
    install_agent_hooks,
    opencode_plugin_state,
    provider_descriptors,
    remove_agent_hooks,
)
from remote_agents.agent_event import HOOK_PROVIDERS, spool_from_stdin
from remote_agents.bootstrap import main
from remote_agents.ports.hook_review import HookState
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

_LIVED_IN_SETTINGS = {
    "agentPushNotifEnabled": True,
    "effortLevel": "high",
    "enabledPlugins": {"planning@opaque-kit": True},
    "hooks": {
        "PostToolUse": [
            {
                "matcher": "Edit|Write",
                "hooks": [{"type": "command", "command": 'bash "/home/tester/lint.sh"'}],
            }
        ],
        "SessionEnd": [
            {"hooks": [{"type": "command", "command": 'bash "/home/tester/session-end.sh"'}]}
        ],
    },
    "model": "opus",
    "permissions": {"allow": ["Bash(git status:*)"]},
    "statusLine": {"type": "command", "command": "statusline.sh"},
}


def _settings_file(directory: Path, document: object = _LIVED_IN_SETTINGS, **style) -> Path:
    """Write a settings file in a caller-chosen formatting style and return its path."""
    path = directory / "settings.json"
    text = json.dumps(document, indent=style.get("indent", 2))
    path.write_text(text + "\n" if style.get("trailing_newline", True) else text, encoding="utf-8")
    return path


def _installed_commands(path: Path, event: str) -> list[str]:
    """Return the commands of the groups this installer owns under one event."""
    groups = json.loads(path.read_text(encoding="utf-8"))["hooks"][event]
    return [
        entry["command"]
        for group in groups
        for entry in group["hooks"]
        if "remote_agents agent-event" in entry["command"]
        or "remote_agents.step_event" in entry["command"]
    ]


def test_install_adds_every_installed_event_and_preserves_everything_unrelated(
    tmp_path: Path,
) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path)

    document = json.loads(path.read_text(encoding="utf-8"))
    # `statusLine` is the third thing this installer owns for claude (Task 2.2) and is
    # covered byte-for-byte by its own tests below; everything else must be untouched.
    owned = {"hooks", "statusLine"}
    assert {key: value for key, value in document.items() if key not in owned} == {
        key: value for key, value in _LIVED_IN_SETTINGS.items() if key not in owned
    }
    assert document["hooks"]["PostToolUse"][:1] == _LIVED_IN_SETTINGS["hooks"]["PostToolUse"]
    assert document["hooks"]["SessionEnd"][0] == _LIVED_IN_SETTINGS["hooks"]["SessionEnd"][0]
    for event in INSTALLED_EVENTS:
        assert len(_installed_commands(path, event)) == 1


def test_install_names_the_running_interpreter_and_the_package_entry_point(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))

    for event in INSTALLED_EVENTS:
        runs = "remote_agents agent-event"
        if event in STEP_EVENTS:
            runs = f"remote_agents.step_event {STEP_EVENTS[event]}"
        assert _installed_commands(path, event) == [f"/opt/venv/bin/python3 -I -m {runs}"]
    assert agent_event_command(Path("/opt/venv/bin/python3")).endswith("agent-event")


def test_installing_twice_leaves_exactly_one_entry_for_each_event(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path)
    after_first = path.read_bytes()
    install_agent_hooks(path)

    assert path.read_bytes() == after_first
    for event in INSTALLED_EVENTS:
        assert len(_installed_commands(path, event)) == 1
    # `SessionEnd` is retired (DEC-051), so the operator's own hook is the only thing left
    # under it — this installer neither adds to it nor takes the stranger away.
    assert (
        json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionEnd"]
        == (_LIVED_IN_SETTINGS["hooks"]["SessionEnd"])
    )


@pytest.mark.parametrize("indent", [2, 4, None])
@pytest.mark.parametrize("trailing_newline", [True, False])
def test_remove_restores_the_file_byte_for_byte(
    tmp_path: Path, indent: int | None, trailing_newline: bool
) -> None:
    path = _settings_file(tmp_path, indent=indent, trailing_newline=trailing_newline)
    before = path.read_bytes()

    install_agent_hooks(path)
    assert path.read_bytes() != before

    remove_agent_hooks(path)

    assert path.read_bytes() == before


def test_remove_restores_byte_for_byte_after_a_repeated_install(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    install_agent_hooks(path)
    install_agent_hooks(path, executable=Path("/opt/other/bin/python3"))
    assert _installed_commands(path, "Stop") == [
        "/opt/other/bin/python3 -I -m remote_agents agent-event"
    ]

    remove_agent_hooks(path)

    assert path.read_bytes() == before


def test_upgrading_removes_a_group_left_by_a_version_that_still_installed_it() -> None:
    """The retirement cleans up after itself, which the naive one-line change would not have.

    `_without_our_groups` opens by skipping any event it does not own, so an event simply
    deleted from `INSTALLED_EVENTS` stops being inspected — and our group under it survives
    both the install path and the uninstall path, which share the predicate. The hook would
    fire on every host for ever with none of this project's tooling able to remove it, and it
    could not be worked around by uninstalling first, since that means running the *old*
    uninstall before taking the upgrade.

    `RETIRED_EVENTS` is what closes that, and this is the case it exists for: a settings file
    written by a version that still installed `SessionEnd`, read by one that does not.
    """
    ours = "/venv/bin/python -m remote_agents agent-event"
    lived_in = {
        "hooks": {
            "SessionEnd": [
                {"hooks": [{"type": "command", "command": ours}]},
                {"hooks": [{"type": "command", "command": 'bash "/home/tester/session-end.sh"'}]},
            ]
        }
    }

    from remote_agents.adapters.agents.registry import _CLAUDE

    # `None`: claude declares no `_PluginEntry`, so there is no file of ours to name. The
    # argument is required rather than defaulted because for a plugin provider forgetting
    # it makes removal silently keep our own entry.
    kept = _without_our_groups(lived_in, _CLAUDE, None)

    assert kept["hooks"]["SessionEnd"] == [
        {"hooks": [{"type": "command", "command": 'bash "/home/tester/session-end.sh"'}]}
    ], "the retired group was stranded, or the operator's own hook was taken with it"


def test_every_retired_event_has_left_the_installed_set() -> None:
    """The two tuples are disjoint, so an event cannot be both owned and retired.

    An event in both would be installed and then swept in the same run, which reads as an
    installer that cannot make up its mind and would leave the file churning between two
    states on alternate runs.
    """
    assert not set(INSTALLED_EVENTS) & set(RETIRED_EVENTS)


def test_remove_leaves_an_unrelated_hook_under_a_shared_event(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path)
    assert len(json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionEnd"]) == 1

    remove_agent_hooks(path)

    surviving = json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionEnd"]
    assert surviving == _LIVED_IN_SETTINGS["hooks"]["SessionEnd"]


def test_a_settings_file_that_is_not_valid_json_is_refused_and_left_untouched(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"hooks": {,,,}\n')

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path)

    assert "JSON" in str(refusal.value)
    assert path.read_bytes() == b'{"hooks": {,,,}\n'
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["settings.json"]


@pytest.mark.parametrize(
    "document",
    [
        {"hooks": []},
        {"hooks": "none"},
        {"hooks": {"Stop": {"matcher": ""}}},
        ["not", "an", "object"],
    ],
)
def test_a_shape_that_cannot_be_merged_into_is_refused_and_left_untouched(
    tmp_path: Path, document: object
) -> None:
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    with pytest.raises(HookInstallError):
        install_agent_hooks(path)

    assert path.read_bytes() == before


def test_a_file_this_installer_could_not_restore_exactly_is_refused(tmp_path: Path) -> None:
    """An empty ``hooks`` block is indistinguishable from an absent one once installed into.

    Removal cannot know whether it should leave ``"hooks": {}`` behind or delete the key, so
    the install-time self-check refuses instead of promising a restore it cannot deliver.
    """
    path = _settings_file(tmp_path, {"model": "opus", "hooks": {}})
    before = path.read_bytes()

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path)

    # The refusal is only useful if it tells the operator what to do about it: this is their
    # own settings file, and "could not restore exactly" alone leaves them nowhere to go.
    message = str(refusal.value)
    assert str(path) in message
    assert "empty" in message
    assert "Delete" in message
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "command",
    (
        "echo 'note: never run remote_agents agent-event by hand' && /home/tester/mine.sh",
        "grep -r 'remote_agents agent-event' ~/.claude",
        "/usr/bin/python -m remote_agents agent-event --extra",
        "/usr/bin/python -m remote_agents agent-event --activity-dir",
        "/usr/bin/python -m remote_agents doctor",
    ),
)
def test_a_hook_that_only_mentions_our_command_is_never_treated_as_ours(
    tmp_path: Path, command: str
) -> None:
    """Mentioning the subcommand and running it are different things, and only one is ours.

    Matching the command as text made an operator's own hook ours whenever its text happened
    to contain the marker -- a reminder, a grep in an auditing script -- and `--remove` then
    deleted it. Nothing here writes that hook, so nothing here may remove it.
    """
    document = {
        "model": "opus",
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]},
    }
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    removed = remove_agent_hooks(path)

    assert not removed.changed
    assert path.read_bytes() == before

    install_agent_hooks(path)
    survivors = [
        entry["command"]
        for group in json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]
        for entry in group["hooks"]
    ]

    assert command in survivors


def test_a_group_the_operator_narrowed_with_a_matcher_is_not_ours_to_delete(
    tmp_path: Path,
) -> None:
    """This installer writes matcherless groups, so a group with a matcher is not one of ours.

    `_is_our_group` looked only at the commands and ignored every other key, so a group an
    operator had narrowed with a `matcher` and given a `timeout` was claimed, and `--remove`
    deleted their customization with no record of it. Install did it more quietly still:
    the group was stripped and re-added bare, so the matcher and timeout simply vanished.
    That is the outcome this module says it exists to prevent -- failing to remove a hook is
    recoverable, deleting somebody else's is not.
    """
    command = agent_event_command(Path(sys.executable))
    document = {
        "model": "opus",
        "hooks": {
            "Stop": [
                {
                    "matcher": "*",
                    "timeout": 5,
                    "hooks": [{"type": "command", "command": command}],
                }
            ]
        },
    }
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    assert not remove_agent_hooks(path).changed
    assert path.read_bytes() == before

    install_agent_hooks(path)
    stop = json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]

    # Ours is added beside theirs; theirs keeps both keys it was given.
    theirs = {"matcher": "*", "timeout": 5, "hooks": [{"type": "command", "command": command}]}
    assert theirs in stop

    remove_agent_hooks(path)
    assert path.read_bytes() == before


def test_an_unrecognised_variant_of_our_command_is_reported_rather_than_silently_doubled(
    tmp_path: Path,
) -> None:
    """Refusing to touch it is right; saying nothing about it is not.

    A command running our subcommand with a flag this installer does not know is deliberately
    left alone -- it is a wrapper, a hand-edit, or a future version, and removing it would be
    guessing. But install then appends its own group beside it, so the agent runs the hook
    twice per event, and `--remove` later takes only ours and leaves theirs spooling forever.
    The conservative choice is kept; what changes is that the operator is told they have one.
    """
    command = f"{sys.executable} -m remote_agents agent-event --verbose"
    document = {
        "model": "opus",
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]},
    }
    path = _settings_file(tmp_path, document)

    outcome = install_agent_hooks(path)

    assert outcome.changed
    assert "Stop" in outcome.summary
    assert "twice" in outcome.summary

    # Re-running is what an operator does while working out why events arrive twice, so the
    # no-op path has to say it too rather than answering "already current" and nothing else.
    repeated = install_agent_hooks(path)
    assert not repeated.changed
    assert "twice" in repeated.summary
    # Still left strictly alone, which is the half that was already right.
    survivors = [
        entry["command"]
        for group in json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]
        for entry in group["hooks"]
    ]
    assert command in survivors


def test_a_write_landing_while_this_one_computes_is_refused_rather_than_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is read, computed against, then replaced whole -- so a writer in that window loses.

    Claude Code writes this same file itself: a model change, an "always allow" grant. This
    command is plausibly run from inside a session that does exactly that, and `os.replace` of
    content built from the *old* bytes discards the grant entirely. Everything else in this
    module exists to leave the file as it was found apart from four groups, and this was the
    one remaining way that promise broke silently.

    The concurrent write is injected at a real point in the sequence -- after the read, before
    the replace -- rather than simulated after the fact.
    """
    path = _settings_file(tmp_path)
    real = hook_install._refuse_when_removal_would_not_restore

    def land_a_concurrent_write(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)  # type: ignore[arg-type]
        document = dict(_LIVED_IN_SETTINGS)
        document["permissions"] = {"allow": ["Bash(git status:*)", "Bash(git diff:*)"]}
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    monkeypatch.setattr(
        hook_install, "_refuse_when_removal_would_not_restore", land_a_concurrent_write
    )

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path)

    assert "changed" in str(refusal.value)
    # The grant that landed in the window is still there, which is the whole point.
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["permissions"]["allow"] == ["Bash(git status:*)", "Bash(git diff:*)"]
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["settings.json"]


def test_a_spool_this_installer_redirected_is_still_its_own_to_remove(tmp_path: Path) -> None:
    """The one option this installer adds must not make its own entry unrecognisable."""
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    install_agent_hooks(path, activity_directory=tmp_path / "somewhere else")
    installed = json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"]

    assert "--activity-dir" in installed[0]["hooks"][0]["command"]

    remove_agent_hooks(path)

    assert path.read_bytes() == before


def test_a_symlinked_settings_file_is_written_through_rather_than_replaced(
    tmp_path: Path,
) -> None:
    """Someone whose dotfiles are symlinked into place must still have dotfiles afterwards."""
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    real = _settings_file(dotfiles)
    link = tmp_path / "settings.json"
    link.symlink_to(real)
    before = real.read_bytes()

    install_agent_hooks(link)

    assert link.is_symlink()
    assert real.read_bytes() != before

    remove_agent_hooks(link)

    assert link.is_symlink()
    assert real.read_bytes() == before


def test_a_settings_file_that_cannot_be_written_is_refused_rather_than_raising(
    tmp_path: Path,
) -> None:
    """A disk or permission failure is still a refusal, so the CLI reports rather than crashes."""
    directory = tmp_path / "readonly"
    directory.mkdir()
    path = _settings_file(directory)
    before = path.read_bytes()
    directory.chmod(0o500)
    try:
        with pytest.raises(HookInstallError):
            install_agent_hooks(path)

        assert path.read_bytes() == before
    finally:
        directory.chmod(0o700)


def test_an_empty_list_under_one_of_our_events_is_refused(tmp_path: Path) -> None:
    """The refusal message promises this case, so something has to hold it to that."""
    path = _settings_file(tmp_path, {"model": "opus", "hooks": {"Stop": []}})
    before = path.read_bytes()

    with pytest.raises(HookInstallError):
        install_agent_hooks(path)

    assert path.read_bytes() == before


def test_a_null_under_one_of_our_events_is_refused_rather_than_crashing(tmp_path: Path) -> None:
    """A JSON null defeats a `.get` default, which is a traceback rather than a refusal.

    `_refuse_unmergeable_hooks` lets a null through on purpose -- it reads as "absent", the
    same as a missing key -- so the merge is what has to survive it. It did not: an explicit
    null came back from `.get(event, ())` and unpacking it raised `TypeError` out through the
    CLI, which prints a traceback and tells the operator nothing they can act on. This module
    promises the opposite for every other malformed shape, and the file is what it protects.
    """
    path = _settings_file(tmp_path, {"model": "opus", "hooks": {"Stop": None}})
    before = path.read_bytes()

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path)

    # Refusing is only half of it: the operator has to be told which shape is theirs, and a
    # message naming only the empty block and the empty list does not describe a null.
    assert "null" in str(refusal.value)
    assert path.read_bytes() == before
    # A refusal that left a temporary behind would be its own defect.
    assert list(tmp_path.iterdir()) == [path]


def test_an_absent_settings_file_is_created_and_remove_is_a_quiet_no_op(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    assert not remove_agent_hooks(path).changed
    assert not path.exists()

    install_agent_hooks(path)
    assert set(json.loads(path.read_text(encoding="utf-8"))["hooks"]) == set(INSTALLED_EVENTS)

    remove_agent_hooks(path)
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_an_absent_settings_directory_is_refused_rather_than_created(tmp_path: Path) -> None:
    with pytest.raises(HookInstallError):
        install_agent_hooks(tmp_path / "absent" / "settings.json")

    assert not (tmp_path / "absent").exists()


def test_the_file_keeps_its_mode_and_no_temporary_file_survives(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)
    path.chmod(0o600)

    assert install_agent_hooks(path).changed

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["settings.json"]


def test_the_subcommand_installs_and_removes_through_the_named_settings_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    assert main(["install-agent-hooks", "--settings", str(path)]) == 0
    assert len(_installed_commands(path, "Stop")) == 1

    assert main(["install-agent-hooks", "--settings", str(path), "--remove"]) == 0
    assert path.read_bytes() == before
    assert capsys.readouterr().out.strip() != ""


def test_the_subcommand_reports_a_refusal_on_standard_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(b"not json at all")

    assert main(["install-agent-hooks", "--settings", str(path)]) == 1

    assert path.read_bytes() == b"not json at all"
    assert capsys.readouterr().err.strip() != ""


#: A finished turn per hook name, so the budget probe runs the whole path -- the licence lookup
#: and the spool write -- rather than the early return of a session that is not managed.
_FINISHED_TURN = {
    "claude": {"hook_event_name": "Stop"},
    "codex": {"hook_event_name": "Stop"},
    "opencode": {"hook_event_name": "session.idle"},
    "grok": {
        "hook_event_name": "Stop",
        "session_id": "conversation-1",
        "reason": "end_turn",
        "promptId": "p-1",
    },
    "pi": {
        "hook_event_name": "agent_settled",
        "session_id": "conversation-1",
        "reason": "finished",
    },
    "agy": {
        "conversationId": "conversation-1",
        "error": "",
        "fullyIdle": True,
        "hookEventName": "Stop",
        "rootConversationId": "conversation-1",
        "terminationReason": "NO_TOOL_CALL",
    },
}
#: What must have fired first for that turn to count: Grok's `Stop` is recorded only for the
#: conversation its pane named at launch.
_BEFORE_THE_TURN = {"grok": {"hook_event_name": "SessionStart", "session_id": "conversation-1"}}


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
def test_the_installed_hook_command_does_not_load_the_composition_root(
    tmp_path: Path, provider: str
) -> None:
    """The command installed here fires in every Claude session on the machine, managed or not.

    `bootstrap` is the composition root: importing it pulls in the Telegram service, httpx,
    sqlite3, rich and asyncio. Measured before this was split, `-m remote_agents agent-event`
    loaded 678 modules and took ~0.25s -- on `Stop`, `StopFailure`, `Notification` and
    `SessionEnd`, for every agent session the operator runs, including the ones this service
    did not start and will do nothing about. The environment gate that makes those a no-op was
    only consulted after all of it.

    Asserting on the module *set* rather than on a wall-clock number, because the cost is the
    import graph and a timing assertion would be flaky on a loaded machine.
    """
    verdict, modules, registry, verticals = _probe_the_hook(
        tmp_path, provider, {SESSION_ID_VARIABLE: "budget-probe-session"}
    )

    assert verdict == "lean"
    assert int(modules) < 300
    # Structural, because the count alone cannot tell: building every descriptor through the
    # registry measured 283 modules on 2026-10-10, inside the budget. The hook reaches its
    # licence through `hook_licences`, which loads the one vertical it was installed for.
    assert registry == "False", "the hook imported the registry, which loads every vertical"
    vertical = {"grok": "cursor"}.get(provider, provider)
    assert verticals == vertical, f"the {provider} hook loaded the verticals {verticals}"
    # The record is what proves the count includes the licence: a hook that found none would
    # write nothing, and would be cheap for the wrong reason.
    assert [path.name for path in (tmp_path / "spool").glob("*.json")], (
        f"{provider}'s finished turn wrote no record"
    )


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
def test_a_session_that_is_not_ours_loads_no_vertical(tmp_path: Path, provider: str) -> None:
    """The common case pays nothing for the licence: it is looked up after the "not mine" gate.

    Claude's hook is global, so this path runs on every turn of every session on the machine.
    A first version looked the licence up before the gate and took the unmanaged hook from 144
    modules to 214-232 (measured 2026-10-10; two Stage 3 reviews found it); the managed probe
    above could not see it, because it sets the session on purpose.
    """
    environment = {key: value for key, value in os.environ.items() if key != SESSION_ID_VARIABLE}

    verdict, modules, registry, verticals = _probe_the_hook(
        tmp_path, provider, environment, inherit=False
    )

    assert verdict == "lean"
    assert registry == "False"
    assert verticals == "-", f"an unmanaged {provider} hook loaded the verticals {verticals}"
    # 144 before BL-050 and after it, measured 2026-10-10. The headroom is for an interpreter
    # upgrade's own modules, not for this project's: the licence's types load only past the gate.
    assert int(modules) <= 150, f"the unmanaged {provider} hook loaded {modules} modules"
    assert not (tmp_path / "spool").exists()


def test_a_licence_that_cannot_be_loaded_never_reaches_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken vertical costs the record, never the agent's session (the spool's first rule).

    The lookup imports a whole vertical package, so anything wrong in it -- a partial install,
    a bad dependency -- raises here; it has to raise inside the frame that swallows it.
    """
    from remote_agents.adapters.agents import hook_licences

    def broken(name: str) -> None:
        raise ImportError(f"{name} is half installed")

    monkeypatch.setattr(hook_licences, "hook_licence", broken)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"hook_event_name": "Stop"}')))
    monkeypatch.setenv(SESSION_ID_VARIABLE, "s-42")

    assert spool_from_stdin(tmp_path / "spool", provider="codex") == 0

    assert not list((tmp_path / "spool").glob("*.json"))


def _probe_the_hook(
    tmp_path: Path, provider: str, environment: dict[str, str], *, inherit: bool = True
) -> list[str]:
    """Run the installed command in a fresh interpreter; report what it loaded."""
    probe = (
        "import sys, runpy\n"
        "sys.argv = ['remote_agents', 'agent-event', '--activity-dir', "
        f"{str(tmp_path / 'spool')!r}, '--provider', {provider!r}]\n"
        "try:\n"
        "    runpy.run_module('remote_agents', run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "loaded = 'remote_agents.bootstrap' in sys.modules\n"
        "verticals = sorted({name.split('.')[3] for name in sys.modules\n"
        "    if name.startswith('remote_agents.adapters.agents.') and name.count('.') >= 3\n"
        "    and name.split('.')[3] in ('claude', 'codex', 'opencode', 'cursor', 'pi', 'agy')})\n"
        "registry = 'remote_agents.adapters.agents.registry' in sys.modules\n"
        "print('loaded' if loaded else 'lean', len(sys.modules), registry,\n"
        "      ','.join(verticals) or '-')\n"
    )
    before = _BEFORE_THE_TURN.get(provider)
    for document in (*(() if before is None else (before,)), _FINISHED_TURN[provider]):
        completed = subprocess.run(
            [sys.executable, "-c", probe],
            input=json.dumps(document).encode("utf-8"),
            capture_output=True,
            check=True,
            env={**os.environ, **environment} if inherit else environment,
        )
    return completed.stdout.decode("utf-8").split()


def test_the_hook_names_are_the_descriptors_hook_names() -> None:
    """`agent_event` spells `HOOK_PROVIDERS` itself to stay lean; this keeps it honest."""
    assert set(HOOK_PROVIDERS) == {
        descriptor.hooks for descriptor in provider_descriptors() if descriptor.hooks is not None
    }


def test_each_hook_name_reaches_the_licence_its_descriptor_declares() -> None:
    """The hook's lookup and the descriptor are one value, not two copies that must agree."""
    for descriptor in provider_descriptors():
        assert hook_licence(descriptor.hooks) is descriptor.activity, descriptor.profile_id


@pytest.mark.parametrize("name", ["cursor-agent", "some-later-provider", "", "../claude"])
def test_a_name_that_is_not_a_hook_name_has_no_licence(name: str) -> None:
    assert hook_licence(name) is None


@pytest.mark.parametrize("provider", HOOK_PROVIDERS)
def test_the_hook_hands_the_spool_its_providers_licence(
    provider: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from remote_agents.adapters.agents import activity_spool

    received: dict[str, object] = {}

    def spool(payload: object, **keywords: object) -> int:
        received.update(keywords)
        return 0

    monkeypatch.setattr(activity_spool, "spool_agent_event", spool)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))

    assert spool_from_stdin(tmp_path, provider=provider) == 0

    lookup = received["licence"]
    assert callable(lookup), "the hook hands the spool a lookup, resolved past the session gate"
    assert lookup() is hook_licence(provider)
    assert lookup() is not None


def test_a_spool_under_an_ancestor_others_can_write_is_refused_at_install_time(
    tmp_path: Path,
) -> None:
    """`--activity-dir` made the spool's location operator-supplied, so someone has to check it.

    `open_private_directory` refuses to write *through* a planted link and deliberately leaves a
    pre-existing ancestor's mode alone -- those are shared XDG directories, not this project's
    to tighten. Together that leaves a precondition its own docstring names and nothing
    enforces: under a group- or world-writable, non-sticky ancestor, another user can unlink
    the leaf and leave a link in its place, which is the race the walk refuses reintroduced one
    level up.

    Checked here rather than in the hook, because this is the moment the path is *chosen* and
    the only one that can refuse out loud. The hook fires thousands of times and must stay
    silent and fast; an installer runs once and has an operator reading its output.
    """
    loose = tmp_path / "loose"
    # `mkdir()` then `chmod()`, never `mkdir(mode=0o777)`. The mode argument is filtered
    # through the process umask and `chmod` is not, so the one-liner establishes whatever the
    # host's umask permits rather than the precondition this test needs. Measured: under the
    # 0o002 umask of the workstation this suite grew up on, `mkdir(mode=0o777)` yields 0o775 --
    # group-writable, so the refusal fires and the test passes. Under CI's 0o022 it yields
    # 0o755, nothing is group- or world-writable, and there is nothing left to refuse. The
    # test then failed on BOTH runners, which is what makes it a Linux-workstation assumption
    # rather than a macOS one.
    loose.mkdir()
    loose.chmod(0o777)
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path, activity_directory=loose / "activity")

    message = str(refusal.value)
    assert str(loose) in message
    assert path.read_bytes() == before


def test_a_spool_under_a_sticky_shared_ancestor_is_accepted(tmp_path: Path) -> None:
    """The sticky bit is what makes a shared directory safe, and /tmp is the ordinary case."""
    shared = tmp_path / "sticky"
    # Same umask defect as its sibling above, and it was hiding rather than failing. Under a
    # 0o022 umask this yielded 0o1755: still sticky, so the install is still accepted and the
    # test still passes -- but on a directory that is not shared-writable at all, which is the
    # condition the sticky bit is being tested *against*. A green assertion about the wrong
    # arrangement is the harder half of this class to notice.
    shared.mkdir()
    shared.chmod(0o1777)
    path = _settings_file(tmp_path)

    assert install_agent_hooks(path, activity_directory=shared / "activity").changed


def test_a_relative_spool_is_refused_rather_than_checked_against_the_wrong_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative --activity-dir makes the ancestor check answer about the installer's cwd.

    The path is embedded in the hook command verbatim, and the hook runs in each Claude
    session's own working directory -- so a relative one names a different directory in every
    project, none of them the one that was checked, and none of them the one the service
    drains. The guard passed while being asked about the wrong thing entirely, which is worse
    than not having been asked: it reports safe.
    """
    monkeypatch.chdir(tmp_path)
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path, activity_directory=Path("spool"))

    assert "absolute" in str(refusal.value)
    assert path.read_bytes() == before


# --- The status line (Task 2.2): a third owned thing, riding the same pipeline ---------------


def _status_line_command(path: Path) -> str:
    return json.loads(path.read_text(encoding="utf-8"))["statusLine"]["command"]


def _wrapper(interpreter: str, previous: str | None) -> str:
    argv = [interpreter, "-I", "-m", "remote_agents", "statusline"]
    if previous is not None:
        argv += ["--then", previous]
    return shlex.join(argv)


def test_install_wraps_the_status_line_and_leaves_every_other_key_alone(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))

    document = json.loads(path.read_text(encoding="utf-8"))
    untouched = {"hooks", "statusLine"}
    assert {key: value for key, value in document.items() if key not in untouched} == {
        key: value for key, value in _LIVED_IN_SETTINGS.items() if key not in untouched
    }
    assert document["statusLine"]["type"] == "command"
    assert document["statusLine"]["command"] == _wrapper("/opt/venv/bin/python3", "statusline.sh")
    assert set(document["statusLine"]) == {"type", "command"}


def test_installing_twice_leaves_exactly_one_status_line_wrapper(tmp_path: Path) -> None:
    path = _settings_file(tmp_path)

    install_agent_hooks(path)
    after_first = path.read_bytes()
    repeated = install_agent_hooks(path)

    assert not repeated.changed
    assert "already current" in repeated.summary
    assert path.read_bytes() == after_first
    assert _status_line_command(path) == _wrapper(sys.executable, "statusline.sh")
    assert _status_line_command(path).count("statusline") == 2  # ours, and the one it wraps


@pytest.mark.parametrize("installs", [1, 2])
def test_remove_restores_the_status_line_byte_for_byte(tmp_path: Path, installs: int) -> None:
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    for _ in range(installs):
        install_agent_hooks(path)
    assert _status_line_command(path) != "statusline.sh"

    remove_agent_hooks(path)

    assert path.read_bytes() == before


def test_remove_restores_the_status_line_after_the_interpreter_moved(tmp_path: Path) -> None:
    """A reinstall from another interpreter replaces the wrapper rather than nesting one."""
    path = _settings_file(tmp_path)
    before = path.read_bytes()

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))
    install_agent_hooks(path, executable=Path("/opt/other/bin/python3"))
    assert _status_line_command(path) == _wrapper("/opt/other/bin/python3", "statusline.sh")

    remove_agent_hooks(path)

    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "command",
    [
        f"{sys.executable} -m remote_agents statusline --then a --then b",
        f"{sys.executable} -m remote_agents statusline --verbose",
        f"{sys.executable} -m remote_agents statusline --then",
        f"{sys.executable} -m remote_agents statusline statusline.sh",
    ],
)
def test_a_status_line_naming_our_command_in_a_form_we_did_not_write_is_reported_not_unwrapped(
    tmp_path: Path, command: str
) -> None:
    """Mirror of `_foreign_variant_note`: a wrapper around our wrapper, or a flag we do not
    know, is somebody else's -- reported in the summary, never unwrapped, never re-wrapped."""
    document = {**_LIVED_IN_SETTINGS, "statusLine": {"type": "command", "command": command}}
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    outcome = install_agent_hooks(path)

    assert outcome.changed  # the hooks still went in
    assert "statusLine" in outcome.summary
    assert "does not recognise" in outcome.summary
    assert _status_line_command(path) == command

    repeated = install_agent_hooks(path)
    assert not repeated.changed
    assert "does not recognise" in repeated.summary

    remove_agent_hooks(path)
    assert path.read_bytes() == before
    assert _status_line_command(path) == command


def test_a_status_line_wrapped_in_our_own_wrapper_twice_collapses_to_one(tmp_path: Path) -> None:
    """Every level of a wrapper this installer could have written is ours to take back.

    Two of ours nested -- a hand-paste, or a bug in some earlier version -- is not the
    "wrapper around our wrapper" case above: each level is exactly a command this installer
    writes, so there is nothing foreign to keep, and peeling one level per run would leave a
    reinstall with two and a removal with one.
    """
    inner = _wrapper(sys.executable, "statusline.sh")
    outer = _wrapper(sys.executable, inner)
    document = {**_LIVED_IN_SETTINGS, "statusLine": {"type": "command", "command": outer}}
    path = _settings_file(tmp_path, document)

    install_agent_hooks(path)
    assert _status_line_command(path) == inner

    remove_agent_hooks(path)
    assert _status_line_command(path) == "statusline.sh"


def test_a_status_line_of_another_type_is_left_untouched_and_named(tmp_path: Path) -> None:
    document = {**_LIVED_IN_SETTINGS, "statusLine": {"type": "script", "path": "x"}}
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    outcome = install_agent_hooks(path)

    assert outcome.changed
    assert "statusLine" in outcome.summary
    assert 'not of type "command"' in outcome.summary
    assert json.loads(path.read_text(encoding="utf-8"))["statusLine"] == {
        "type": "script",
        "path": "x",
    }

    remove_agent_hooks(path)
    assert path.read_bytes() == before


def test_a_file_with_no_status_line_gains_ours_without_then_and_loses_it_on_remove(
    tmp_path: Path,
) -> None:
    document = {key: value for key, value in _LIVED_IN_SETTINGS.items() if key != "statusLine"}
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))

    installed = json.loads(path.read_text(encoding="utf-8"))
    assert installed["statusLine"] == {
        "type": "command",
        "command": _wrapper("/opt/venv/bin/python3", None),
    }
    assert "--then" not in installed["statusLine"]["command"]

    remove_agent_hooks(path)

    assert path.read_bytes() == before
    assert "statusLine" not in json.loads(path.read_text(encoding="utf-8"))


def test_the_owner_style_sh_c_status_line_round_trips_through_the_wrapper(tmp_path: Path) -> None:
    """The real file carries a long `sh -c '...'` chain; `shlex.join`/`shlex.split` must be
    exact inverses over it, and that is proved here rather than assumed."""
    chain = (
        'sh -c \'if [ -x "$HOME/.claude/statusline.sh" ]; then '
        '"$HOME/.claude/statusline.sh" "$(cat)"; else echo "it\'\\\'\'s off"; fi\''
    )
    document = {**_LIVED_IN_SETTINGS, "statusLine": {"type": "command", "command": chain}}
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))

    wrapped = _status_line_command(path)
    words = shlex.split(wrapped)
    ours = ["/opt/venv/bin/python3", "-I", "-m", "remote_agents", "statusline", "--then"]
    assert words == [*ours, chain]

    install_agent_hooks(path, executable=Path("/opt/venv/bin/python3"))
    assert _status_line_command(path) == wrapped

    remove_agent_hooks(path)

    assert path.read_bytes() == before
    assert _status_line_command(path) == chain


def test_a_null_status_line_is_refused_because_removal_could_not_restore_it(
    tmp_path: Path,
) -> None:
    """`"statusLine": null` and no key at all mean the same thing but are different text --
    the same shape the empty `hooks` block presents, and the same round-trip refusal
    catches it without a rule of its own."""
    document = {**_LIVED_IN_SETTINGS, "statusLine": None}
    path = _settings_file(tmp_path, document)
    before = path.read_bytes()

    with pytest.raises(HookInstallError) as refusal:
        install_agent_hooks(path)

    assert "statusLine" in str(refusal.value)
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_remove_names_a_status_line_it_left_alone_too(tmp_path: Path) -> None:
    """The note is owed on the way out as well: `--remove` is when an operator looks."""
    document = {**_LIVED_IN_SETTINGS, "statusLine": {"type": "script", "path": "bar.sh"}}
    path = _settings_file(tmp_path, document)
    install_agent_hooks(path)

    outcome = remove_agent_hooks(path)

    assert outcome.changed
    assert "statusLine" in outcome.summary and "script" in outcome.summary
    assert json.loads(path.read_text(encoding="utf-8"))["statusLine"] == document["statusLine"]


def test_install_says_that_it_wrapped_the_status_line(tmp_path: Path) -> None:
    """The summary names the third thing the write owns; an unchanged reinstall does not."""
    path = _settings_file(tmp_path)

    first = install_agent_hooks(path)
    second = install_agent_hooks(path)

    assert "wrapped the statusLine in the status-line hop" in first.summary
    assert not second.changed and "wrapped" not in second.summary


def test_claude_installs_the_permission_request_event(tmp_path: Path) -> None:
    """DEC-051's mechanism, exercised on the event DEC-098 adds.

    An event joins by entering `INSTALLED_EVENTS` and leaves by moving to `RETIRED_EVENTS`,
    never by disappearing -- otherwise `_without_our_groups` stops inspecting it and our group
    is stranded on every host for ever.
    """
    assert "PermissionRequest" in INSTALLED_EVENTS
    assert "PermissionRequest" not in RETIRED_EVENTS

    settings = tmp_path / "settings.json"
    settings.write_text("{}\n", encoding="utf-8")
    install_agent_hooks(settings, executable=Path(sys.executable), activity_directory=tmp_path)

    document = json.loads(settings.read_text(encoding="utf-8"))
    assert len(document["hooks"]["PermissionRequest"]) == 1


def test_only_the_permission_hook_is_given_a_day_to_wait_and_doctor_names_an_older_one(
    tmp_path: Path,
) -> None:
    """The hook waits for the owner's answer, past Claude's ten minutes. An install from before
    that still reports the ask and is called stale; installing again replaces it."""
    settings = tmp_path / "settings.json"
    settings.write_text("{}\n", encoding="utf-8")
    install_agent_hooks(settings)
    document = json.loads(settings.read_text(encoding="utf-8"))
    given = {
        event: entry.get("timeout")
        for event, groups in document["hooks"].items()
        for group in groups
        for entry in group["hooks"]
    }
    assert given.pop("PermissionRequest") == 86_400
    assert {given.pop(event) for event in STEP_EVENTS} == {5}, "Claude waits for these"
    assert set(given.values()) == {None}
    assert hook_install.hook_state("claude", settings).value == "installed"

    del document["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"]
    settings.write_text(json.dumps(document), encoding="utf-8")
    assert hook_install.hook_state("claude", settings).value == "stale"

    install_agent_hooks(settings)
    assert hook_install.hook_state("claude", settings).value == "installed"
    remove_agent_hooks(settings)
    assert json.loads(settings.read_text(encoding="utf-8")) == {}


def test_the_hook_before_a_tool_can_never_refuse_it_by_failing(tmp_path: Path) -> None:
    """Claude reads an exit of 2 before a tool as "refuse the tool", for every session on the host.

    So the command names a module and not a word of `remote_agents`: a release that does not have
    it, after a downgrade, exits 1, which stops nothing. A word its parser does not know exits 2.
    """
    settings = tmp_path / "settings.json"
    install_agent_hooks(settings, activity_directory=tmp_path / "spool")
    (command,) = _installed_commands(settings, "PreToolUse")
    assert "-m remote_agents.step_event tool-begins --activity-dir" in command

    missing = command.replace("remote_agents.step_event", "remote_agents.no_such_module")
    for run, code in ((command, 0), (missing, 1)):
        ran = subprocess.run(["sh", "-c", run], input=b"{}", capture_output=True, timeout=30)
        assert ran.returncode == code


def test_hooks_from_before_the_steps_are_stale_and_installing_again_adds_them_once(
    tmp_path: Path,
) -> None:
    settings = tmp_path / "settings.json"
    install_agent_hooks(settings)
    document = json.loads(settings.read_text(encoding="utf-8"))
    current = settings.read_bytes()
    for event in STEP_EVENTS:
        del document["hooks"][event]
    settings.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    assert hook_install.hook_state("claude", settings).value == "stale"

    install_agent_hooks(settings)
    assert settings.read_bytes() == current
    assert hook_install.hook_state("claude", settings).value == "installed"


def test_a_step_command_under_the_wrong_event_is_not_called_installed(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    install_agent_hooks(settings)
    text = settings.read_text(encoding="utf-8")
    settings.write_text(text.replace("step_event tool-begins", "step_event tool-ends", 1))
    assert hook_install.hook_state("claude", settings).value == "stale"


def test_an_owner_s_narrowed_copy_of_the_step_hook_is_told_and_left(tmp_path: Path) -> None:
    command = f"{sys.executable} -I -m remote_agents.step_event tool-begins"
    narrowed = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [narrowed]}}, indent=2) + "\n")
    before = settings.read_bytes()

    assert "PreToolUse already runs" in install_agent_hooks(settings).summary
    assert hook_install.hook_state("claude", settings) is hook_install.HookState.EDITED
    remove_agent_hooks(settings)
    assert settings.read_bytes() == before


def test_claude_installs_the_user_prompt_submit_event_beside_the_owners_own(tmp_path: Path) -> None:
    """BL-108's turn marker starts on `UserPromptSubmit` (DEC-104); DEC-051 governs how it joins.

    The owner may already run a `UserPromptSubmit` hook of their own. Ours goes beside it, and
    `--remove` gives the file back byte for byte, theirs included.
    """
    assert "UserPromptSubmit" in INSTALLED_EVENTS
    assert "UserPromptSubmit" not in RETIRED_EVENTS

    settings = tmp_path / "settings.json"
    owners = {"hooks": [{"type": "command", "command": "echo owners-own"}]}
    settings.write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [owners]}}, indent=2) + "\n", encoding="utf-8"
    )
    before = settings.read_bytes()

    install_agent_hooks(settings, executable=Path(sys.executable), activity_directory=tmp_path)

    groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]
    assert groups[0] == owners
    assert len(groups) == 2
    assert "remote_agents agent-event" in groups[1]["hooks"][0]["command"]

    remove_agent_hooks(settings)

    assert settings.read_bytes() == before


def test_the_installed_codex_hook_names_its_session_from_the_roster_not_the_daemon(
    tmp_path: Path,
) -> None:
    """The 2026-10-13 incident, end to end through the real command and the real writer (DEC-126).

    The hook inherits the session variable of whichever pane started Codex's daemon -- here a
    session that has since ended. The roster the service's own writer produced names the pane
    that asked, and the drain must read the record as that pane's.
    """
    from datetime import UTC, datetime

    from remote_agents.adapters.agents.hook_identity import FileHookRoster
    from remote_agents.application.activity import drain_activity
    from remote_agents.ports.hook_roster import RosterSession

    spool = tmp_path / "spool"
    workspace = tmp_path / "engineering-skills"
    workspace.mkdir()
    FileHookRoster(spool).write(
        "codex",
        (
            RosterSession(
                "8b4f34c9-92c9-45db-bb45-1ab0c24dd7bb",
                workspace,
                datetime(2026, 10, 13, 16, 14, 0, 387761, tzinfo=UTC),
            ),
        ),
    )
    payload = {
        "session_id": "01a1360a-d366-7913-abdc-27aa12faf338",
        "cwd": str(workspace),
        "hook_event_name": "Stop",
        "last_assistant_message": "Allow the read-only planning-plugin probe?",
    }

    subprocess.run(
        [
            sys.executable,
            "-m",
            "remote_agents",
            "agent-event",
            "--activity-dir",
            str(spool),
            "--provider",
            "codex",
        ],
        input=json.dumps(payload).encode("utf-8"),
        check=True,
        env={**os.environ, SESSION_ID_VARIABLE: "840f2da2-543c-4299-b676-fe8d10895be3"},
    )

    (activity,) = drain_activity(spool)
    assert str(activity.session_id) == "8b4f34c9-92c9-45db-bb45-1ab0c24dd7bb"


def _v0812_source(tmp_path: Path) -> Path:
    """Extract the historical 0.81.2 source tree from the local Git tag as a build input."""
    import tarfile

    root = Path(__file__).resolve().parents[2]
    tag = "v0.81.2"
    exists = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", f"{tag}^{{commit}}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if exists.returncode != 0:
        pytest.skip("local v0.81.2 release input is not available in this checkout")
    archive = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", tag, "src"],
        capture_output=True,
        timeout=60,
        check=True,
    ).stdout
    destination = tmp_path / "release-0.81.2"
    destination.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(destination, filter="data")
    return destination


def _historical_env(source: Path, home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "PYTHONPATH": str(source / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _run_historical(source: Path, home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "remote_agents", *args],
        cwd=home,
        env=_historical_env(source, home),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _plugin_event(
    plugin_file: Path,
    event: dict[str, object],
    *,
    node: str,
    home: Path,
    spool: Path,
    source: Path | None,
    session_id: str,
) -> subprocess.CompletedProcess[str]:
    import shutil

    harness_dir = home / "plugin-drive"
    harness_dir.mkdir(parents=True, exist_ok=True)
    copied = harness_dir / "plugin.mjs"
    shutil.copyfile(plugin_file, copied)
    harness = harness_dir / "harness.mjs"
    harness.write_text(
        'import * as plugin from "./plugin.mjs";\n'
        "const event = JSON.parse(process.argv[2]);\n"
        "const hooks = await plugin.default.server({input: {}});\n"
        "await hooks.event({event});\n",
        encoding="utf-8",
    )
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "REMOTE_AGENTS_SESSION_ID": session_id,
    }
    if source is not None:
        environment["PYTHONPATH"] = str(source / "src")
    return subprocess.run(
        [node, str(harness), json.dumps(event)],
        cwd=harness_dir,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _delivered_kinds(spool: Path) -> list[tuple[str, str]]:
    from remote_agents.application.activity import drain_activity

    return [(event.session_id, event.kind.value) for event in drain_activity(spool)]


_FIXTURES = Path(__file__).resolve().parents[1] / "provider_contract" / "fixtures" / "opencode"


def _fixture(name: str) -> dict[str, object]:
    document = json.loads((_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return {key: value for key, value in document.items() if not key.startswith("_")}


def test_opencode_0_81_2_upgrade_verifies_notifications_idempotence_and_real_rollback(
    tmp_path: Path,
    request,
) -> None:
    """Genuine local 0.81.2 -> 0.84.0 -> 0.81.2 drill for both OpenCode plugin generations.

    The historical release is extracted from the local `v0.81.2` tag and its own CLI installs
    its plugin; the candidate installer upgrades it; the old CLI is run again to roll back.
    Every phase drives the installed plugin under node with real measured OpenCode v1 events and
    drains the spool through the matching release's `agent-event`, checking actual notification
    delivery before upgrade, after upgrade (with the live OpenCode roster present), and after
    historical reinstall. Owner settings and the unrelated plugin entry survive throughout; the
    second candidate install is byte-idempotent. Nothing network or tag-fetching is used.
    """
    import shutil

    from opencode_parity import find_node, report_measurement

    node = find_node()
    if node is None:
        pytest.skip("node is required to execute the generated OpenCode plugin")
    source = _v0812_source(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    version = subprocess.run(
        [sys.executable, "-c", "import remote_agents; print(remote_agents.__version__)"],
        cwd=home,
        env=_historical_env(source, home),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.strip()
    assert version == "0.81.2", "local historical release input did not load as 0.81.2"

    from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
    from remote_agents.adapters.agents.opencode.plugin import (
        LEGACY_PLUGIN_PATH,
        PLUGIN_RELATIVE_PATH,
    )
    from remote_agents.adapters.agents.registry import (
        install_agent_hooks,
        opencode_plugin_state,
    )

    foreign = "file:///home/owner/dev/some-other-tool/dist/index.js"
    owner = {
        "$schema": "https://opencode.ai/config.json",
        "model": "proof/proof",
        "plugin": [foreign],
        "theme": "dark",
        "tools": {"skill": False},
    }
    for generation in ("package", "legacy_single_file"):
        root = tmp_path / generation
        settings = root / ".config" / "opencode" / "opencode.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps(owner, indent=4) + "\n", encoding="utf-8")
        original_settings = settings.read_bytes()
        spool = root / "activity"
        spool.mkdir(mode=0o700)
        home = root / "home"
        home.mkdir()

        if generation == "package":
            historical = _run_historical(
                source,
                home,
                "install-agent-hooks",
                "--provider",
                "opencode",
                "--settings",
                str(settings),
                "--activity-dir",
                str(spool),
            )
            assert historical.returncode == 0, historical.stderr
            plugin = settings.parent / PLUGIN_RELATIVE_PATH
        else:
            # The single-file legacy generation is the same historical 0.81.2 generated plugin
            # at its older package path and entry shape, as an upgraded 0.80 host carries it.
            package = settings.parent / PLUGIN_RELATIVE_PATH
            historical = _run_historical(
                source,
                home,
                "install-agent-hooks",
                "--provider",
                "opencode",
                "--settings",
                str(settings),
                "--activity-dir",
                str(spool),
            )
            assert historical.returncode == 0, historical.stderr
            legacy = settings.parent / LEGACY_PLUGIN_PATH
            legacy.parent.mkdir(parents=True)
            shutil.move(str(package), str(legacy))
            package.parent.rmdir()
            document = json.loads(settings.read_text(encoding="utf-8"))
            document["plugin"] = [
                legacy.as_uri()
                if isinstance(item, str) and "remote-agents-activity" in item
                else item
                for item in document["plugin"]
            ]
            settings.write_text(json.dumps(document, indent=4) + "\n", encoding="utf-8")
            plugin = legacy
        historical_settings = settings.read_bytes()
        assert opencode_plugin_state(settings) == "out_of_date"
        assert "session.execution.started" not in plugin.read_text(encoding="utf-8")

        session = "ra-opencode-drill"
        from datetime import UTC, datetime

        assert (
            _plugin_event(
                plugin,
                _fixture("permission_asked"),
                node=node,
                home=home,
                spool=spool,
                source=source,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "needs_answer")]
        assert (
            _plugin_event(
                plugin,
                _fixture("session_idle"),
                node=node,
                home=home,
                spool=spool,
                source=source,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "completed")]

        upgraded = install_agent_hooks(
            settings,
            provider="opencode",
            executable=Path(sys.executable),
            activity_directory=spool,
        )
        assert upgraded.changed, generation
        # Its text is this build's; it reports to this test's own spool, not the service's.
        assert opencode_plugin_state(settings) == "out_of_date"
        assert rendered_by_this_build((settings.parent / PLUGIN_RELATIVE_PATH).read_text("utf-8"))
        assert not (settings.parent / LEGACY_PLUGIN_PATH).exists()
        assert (settings.parent / PLUGIN_RELATIVE_PATH).is_file()
        installed_plugin = settings.parent / PLUGIN_RELATIVE_PATH
        assert "session.execution.started" in installed_plugin.read_text(encoding="utf-8")
        document = json.loads(settings.read_text(encoding="utf-8"))
        assert document["theme"] == "dark" and document["tools"] == {"skill": False}
        assert document["plugin"][0] == foreign
        # Actual notification delivery through the upgraded plugin and current agent-event,
        # with the live OpenCode roster present (the review critical that silenced v1).
        write_roster(
            roster_path(spool, "opencode"),
            (
                RosterEntry(
                    session,
                    str(root.resolve()),
                    datetime.now(UTC),
                    None,
                    "ses_root",
                ),
            ),
        )
        assert (
            _plugin_event(
                installed_plugin,
                _fixture("permission_asked"),
                node=node,
                home=home,
                spool=spool,
                source=None,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "needs_answer")]
        assert (
            _plugin_event(
                installed_plugin,
                _fixture("session_idle"),
                node=node,
                home=home,
                spool=spool,
                source=None,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "completed")]
        after_upgrade = settings.read_bytes()
        repeated = install_agent_hooks(
            settings,
            provider="opencode",
            executable=Path(sys.executable),
            activity_directory=spool,
        )
        assert not repeated.changed, f"{generation} repeat was not idempotent"
        assert settings.read_bytes() == after_upgrade

        # A running host cannot be downgraded, nor can its roster be silently lost.
        from remote_agents.adapters.agents.hook_identity import publishing_rosters

        prepare = [
            "install-agent-hooks",
            "--provider",
            "opencode",
            "--prepare-downgrade",
            "--activity-dir",
            str(spool),
        ]
        roster = roster_path(spool, "opencode")
        other = roster_path(spool, "codex")
        write_roster(other, ())
        original_other = other.read_bytes()
        assert main(prepare) == 1 and roster.exists()
        # Closing the last managed pane causes the publisher to write an empty roster.
        write_roster(roster, ())
        with publishing_rosters(spool):
            assert main(prepare) == 1 and roster.exists()
        servers = root / "opencode-servers"
        servers.mkdir(mode=0o700, exist_ok=True)
        orphan = servers / "orphan.json"
        orphan.write_text("unreadable")
        assert main(prepare) == 1 and roster.exists()
        orphan.unlink()
        bindings = root / "opencode-bindings"
        bindings.mkdir(mode=0o700, exist_ok=True)
        (bindings / ".lock").touch(mode=0o600)
        (bindings / ".launch.lock").touch(mode=0o600)
        (bindings / ("b" * 32 + ".lock")).touch(mode=0o600)
        bound = bindings / ("b" * 32 + ".json")
        bound.write_text("unreadable")
        assert main(prepare) == 1 and roster.exists() and bound.exists()
        bound.unlink()
        # The real engine leaves its private diagnostic log behind after termination.
        log = servers / ("a" * 32 + ".log")
        log.write_text("historical diagnostics")
        assert main(prepare) == 0 and not roster.exists() and not bindings.exists()
        assert main(prepare) == 0
        assert log.read_text() == "historical diagnostics"
        assert other.read_bytes() == original_other
        assert settings.read_bytes() == after_upgrade

        # Real rollback: re-run the historical 0.81.2 installer, not plugin removal.
        rolled_back = _run_historical(
            source,
            home,
            "install-agent-hooks",
            "--provider",
            "opencode",
            "--settings",
            str(settings),
            "--activity-dir",
            str(spool),
        )
        assert rolled_back.returncode == 0, rolled_back.stderr
        assert opencode_plugin_state(settings) == "out_of_date"
        historical_plugin = settings.parent / PLUGIN_RELATIVE_PATH
        if generation == "legacy_single_file":
            # The historical 0.81.2 installer migrates to its own package generation; the
            # legacy file is collected and the owner/foreign settings stay intact.
            assert not (settings.parent / LEGACY_PLUGIN_PATH).exists()
            assert json.loads(settings.read_text(encoding="utf-8"))["plugin"][0] == foreign
            assert settings.read_bytes() != original_settings
        else:
            assert settings.read_bytes() == historical_settings
        assert "session.execution.started" not in historical_plugin.read_text(encoding="utf-8")
        assert not roster.exists()
        assert (
            _plugin_event(
                historical_plugin,
                _fixture("permission_asked"),
                node=node,
                home=home,
                spool=spool,
                source=source,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "needs_answer")]
        assert (
            _plugin_event(
                historical_plugin,
                _fixture("session_idle"),
                node=node,
                home=home,
                spool=spool,
                source=source,
                session_id=session,
            ).returncode
            == 0
        )
        assert _delivered_kinds(spool) == [(session, "completed")]
        assert json.loads(settings.read_text(encoding="utf-8"))["plugin"][0] == foreign
        assert json.loads(settings.read_text(encoding="utf-8"))["theme"] == "dark"

    report_measurement(
        request,
        "compatibility.plugin_upgrade_and_rollback",
        {
            "old_plugin_upgrades": upgraded.changed,
            "current_plugin_installs": not repeated.changed,
            "foreign_preserved": json.loads(settings.read_text())["plugin"][0] == foreign,
            "rollback_plugin_reinstalled": rolled_back.returncode == 0
            and opencode_plugin_state(settings) == "out_of_date",
        },
        positive=rolled_back.returncode == 0,
        negative=not repeated.changed and not roster.exists(),
    )


def test_preparing_a_downgrade_refuses_invalid_state_and_other_providers(tmp_path):
    from remote_agents.adapters.agents.hook_identity import roster_path

    spool = tmp_path / "activity"
    roster = roster_path(spool, "opencode")
    roster.parent.mkdir(parents=True)
    roster.write_text("invalid")
    roster.chmod(0o600)
    args = ["install-agent-hooks", "--prepare-downgrade", "--activity-dir", str(spool)]
    for options in ([], ["--provider", "opencode", "--remove"], ["--provider", "opencode"]):
        assert main([*args, *options]) == 1
        assert roster.read_text() == "invalid"
    sentinel = tmp_path / "foreign"
    roster.rename(sentinel)
    roster.symlink_to(sentinel)
    assert main([*args, "--provider", "opencode"]) == 1
    assert roster.is_symlink() and sentinel.read_text() == "invalid"


@pytest.mark.parametrize("left", ("binding", "half-written", "stranger", "link"))
def test_preparing_a_downgrade_refuses_while_a_session_is_on_the_shared_service(tmp_path, left):
    """The older build reads no binding, so it would open a second engine on the conversation."""
    from remote_agents.adapters.agents.hook_identity import roster_path, write_roster

    spool = tmp_path / "activity"
    roster = roster_path(spool, "opencode")
    roster.parent.mkdir(parents=True, mode=0o700)
    write_roster(roster, ())
    bindings = tmp_path / "opencode-bindings"
    if left == "link":
        bindings.symlink_to(tmp_path / "elsewhere")
    else:
        bindings.mkdir(mode=0o700)
        name = {"binding": ".json", "half-written": ".json.tmp", "stranger": ".txt"}[left]
        (bindings / ("c" * 32 + name)).write_text("{}")
    args = ["install-agent-hooks", "--provider", "opencode", "--prepare-downgrade"]

    assert main([*args, "--activity-dir", str(spool)]) == 1
    assert roster.exists() and os.path.lexists(bindings)


def test_preparing_a_downgrade_clears_an_empty_bindings_folder_with_no_roster(tmp_path):
    bindings = tmp_path / "opencode-bindings"
    bindings.mkdir(mode=0o700)
    # Every launch leaves the lock it took.
    (bindings / ".launch.lock").touch(mode=0o600)
    (tmp_path / "activity").mkdir(mode=0o700)
    args = ["install-agent-hooks", "--provider", "opencode", "--prepare-downgrade"]

    assert main([*args, "--activity-dir", str(tmp_path / "activity")]) == 0
    assert not bindings.exists()


@pytest.mark.parametrize("held", [".lock", ".launch.lock"])
def test_preparing_a_downgrade_waits_for_a_launch_or_binding_in_progress(tmp_path, held, capsys):
    bindings = tmp_path / "opencode-bindings"
    bindings.mkdir(mode=0o700)
    (tmp_path / "activity").mkdir(mode=0o700)
    args = ["install-agent-hooks", "--provider", "opencode", "--prepare-downgrade"]
    handle = os.open(bindings / held, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert main([*args, "--activity-dir", str(tmp_path / "activity")]) == 1
    finally:
        os.close(handle)
    assert "Stop the service" in capsys.readouterr().err
    assert (bindings / held).exists()


# --- Pi: one generated file in a folder that other extensions share ------------------------


def _pi_home(home: Path) -> tuple[Path, Path]:
    """Pi's own folder with another extension in it, and where ours goes."""
    path = default_settings_path(home, provider="pi", environment={})
    path.parent.mkdir(parents=True)
    path.parent.chmod(0o755)
    (path.parent / "theirs.js").write_text("export default () => {};\n", encoding="utf-8")
    return path.parent, path


def _files(root: Path) -> dict[str, tuple[int, bytes | None]]:
    return {
        str(item.relative_to(root)): (
            stat.S_IMODE(item.lstat().st_mode),
            item.read_bytes() if item.is_file() else None,
        )
        for item in root.rglob("*")
    }


def test_pi_gets_one_private_file_and_nothing_else(tmp_path: Path) -> None:
    folder, path = _pi_home(tmp_path)
    before = _files(tmp_path)

    outcome = install_agent_hooks(path, provider="pi")

    assert outcome.changed
    assert path == tmp_path / ".pi" / "agent" / "extensions" / "remote-agents.js"
    ours = str(path.relative_to(tmp_path))
    source = extension_source(
        [sys.executable, "-I", "-m", "remote_agents", "agent-event", "--provider", "pi"]
    )
    assert _files(tmp_path) == before | {ours: (0o600, source.encode())}
    assert str(path) in outcome.summary


def test_pi_s_file_names_the_spool_it_was_given(tmp_path: Path) -> None:
    _, path = _pi_home(tmp_path)
    spool = tmp_path / "spool"

    install_agent_hooks(path, provider="pi", activity_directory=spool)

    assert f'"--activity-dir", "{spool}"]' in path.read_text(encoding="utf-8")


def test_a_host_where_pi_has_no_folder_yet_gets_private_ones(tmp_path: Path) -> None:
    path = default_settings_path(tmp_path, provider="pi", environment={})

    install_agent_hooks(path, provider="pi")

    made = {name: mode for name, (mode, content) in _files(tmp_path).items() if content is None}
    assert made == {".pi": 0o700, ".pi/agent": 0o700, ".pi/agent/extensions": 0o700}


def test_a_second_install_for_pi_replaces_an_older_file_of_ours(tmp_path: Path) -> None:
    _, path = _pi_home(tmp_path)
    install_agent_hooks(path, provider="pi")
    current = path.read_bytes()
    assert not install_agent_hooks(path, provider="pi").changed

    path.write_text(EXTENSION_MARKER + ", of an older release\n", encoding="utf-8")
    assert install_agent_hooks(path, provider="pi").changed
    assert path.read_bytes() == current

    path.chmod(0o666)
    assert install_agent_hooks(path, provider="pi").changed
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_removal_takes_pi_s_file_and_leaves_every_other_extension(tmp_path: Path) -> None:
    folder, path = _pi_home(tmp_path)
    before = _files(tmp_path)
    install_agent_hooks(path, provider="pi")

    assert remove_agent_hooks(path, provider="pi").changed
    assert _files(tmp_path) == before
    assert not remove_agent_hooks(path, provider="pi").changed, "a second removal is quiet"


def test_a_file_under_our_name_that_is_not_ours_is_neither_replaced_nor_deleted(
    tmp_path: Path,
) -> None:
    _, path = _pi_home(tmp_path)
    path.write_text("// mine\nexport default () => {};\n", encoding="utf-8")
    before = _files(tmp_path)

    with pytest.raises(HookInstallError, match="not written by this project"):
        install_agent_hooks(path, provider="pi")
    outcome = remove_agent_hooks(path, provider="pi")

    assert not outcome.changed
    assert "not written by this project" in outcome.summary
    assert _files(tmp_path) == before


@pytest.mark.parametrize("linked", ["the file", "extensions", "agent"])
def test_a_symlink_where_pi_s_file_goes_is_refused(tmp_path: Path, linked: str) -> None:
    folder, path = _pi_home(tmp_path)
    install_agent_hooks(path, provider="pi")
    link = {"the file": path, "extensions": folder, "agent": folder.parent}[linked]
    link.rename(tmp_path / "elsewhere")
    link.symlink_to(tmp_path / "elsewhere")
    before = _files(tmp_path)

    for act in (install_agent_hooks, remove_agent_hooks):
        with pytest.raises(HookInstallError, match="symlink"):
            act(path, provider="pi")

    assert _files(tmp_path) == before


def test_a_link_to_nothing_where_pi_s_file_goes_is_refused(tmp_path: Path) -> None:
    _, path = _pi_home(tmp_path)
    path.symlink_to(tmp_path / "nowhere")

    with pytest.raises(HookInstallError, match="symlink"):
        install_agent_hooks(path, provider="pi")

    assert not (tmp_path / "nowhere").exists()


def test_a_pipe_under_our_name_is_refused_and_not_waited_for(tmp_path: Path) -> None:
    _, path = _pi_home(tmp_path)
    os.mkfifo(path)

    for act in (install_agent_hooks, remove_agent_hooks):
        with pytest.raises(HookInstallError, match="regular"):
            act(path, provider="pi")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("mode", [0o000, 0o500], ids=["unreadable", "read-only"])
@pytest.mark.parametrize("which", ["extensions", "agent"])
def test_a_pi_folder_that_cannot_be_used_is_refused_with_the_reason(
    tmp_path: Path, which: str, mode: int
) -> None:
    folder, path = _pi_home(tmp_path)
    install_agent_hooks(path, provider="pi")
    if which == "agent":
        folder.rename(tmp_path / "moved")
    closed = folder if which == "extensions" else folder.parent
    closed.chmod(mode)
    nothing_to_remove = which == "agent" and mode == 0o500
    try:
        if nothing_to_remove:
            assert not remove_agent_hooks(path, provider="pi").changed
        for act in (
            (install_agent_hooks,)
            if nothing_to_remove
            else (
                install_agent_hooks,
                remove_agent_hooks,
            )
        ):
            with pytest.raises(HookInstallError) as refused:
                act(path, provider="pi")
            assert str(closed) in str(refused.value)
            assert "ermission" in str(refused.value)
    finally:
        closed.chmod(0o700)


def test_a_pi_folder_of_another_user_is_refused_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As `sudo pi` leaves it: root's, and perhaps still writable by this user."""
    _, path = _pi_home(tmp_path)
    before = _files(tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: tmp_path.stat().st_uid + 1)

    with pytest.raises(HookInstallError, match="belongs to another user"):
        install_agent_hooks(path, provider="pi")

    assert _files(tmp_path) == before


def test_an_agent_folder_of_another_user_is_refused_though_extensions_is_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever owns the folder above can put another `extensions` where ours is."""
    folder, path = _pi_home(tmp_path)
    before = _files(tmp_path)
    real = Path.stat

    def owned_by_root(self: Path, **options: bool) -> os.stat_result:
        found = real(self, **options)
        if self != folder.parent:
            return found
        fields = list(found)
        fields[stat.ST_UID] = found.st_uid + 1
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", owned_by_root)
    with pytest.raises(HookInstallError, match="belongs to another user") as refused:
        install_agent_hooks(path, provider="pi")
    monkeypatch.undo()

    assert f"{folder.parent} belongs" in str(refused.value)
    assert _files(tmp_path) == before


@pytest.mark.parametrize(
    ("spelled", "folder"),
    [("{home}/moved", "moved"), ("~/moved", "moved"), ("~", "."), ("~//moved", "moved")],
)
def test_pi_s_own_variable_moves_the_file(tmp_path: Path, spelled: str, folder: str) -> None:
    moved = {"PI_CODING_AGENT_DIR": spelled.format(home=tmp_path)}

    path = default_settings_path(tmp_path, provider="pi", environment=moved)

    assert path == tmp_path / folder / "extensions" / "remote-agents.js"


@pytest.mark.parametrize("spelled", ["moved", "./moved", "~other/moved", "file:///moved"])
def test_a_folder_pi_would_look_for_elsewhere_is_refused(tmp_path: Path, spelled: str) -> None:
    """Pi reads a relative one from the folder of each session, so no one file serves them."""
    with pytest.raises(HookInstallError, match="PI_CODING_AGENT_DIR"):
        default_settings_path(tmp_path, provider="pi", environment={"PI_CODING_AGENT_DIR": spelled})


@pytest.mark.parametrize(("provider", "variable"), [("codex", "CODEX_HOME"), ("grok", "GROK_HOME")])
def test_no_other_agent_s_variable_is_read_as_pi_reads_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, variable: str
) -> None:
    monkeypatch.chdir(tmp_path)
    path = default_settings_path(Path("/home/x"), provider=provider, environment={variable: "~/y"})

    assert path.is_relative_to(tmp_path / "~" / "y")


def _refused_while_closed(folder: Path, settings: Path, provider: str, named: Path) -> None:
    """Both acts, with `folder` closed, name the file they may not look at and change nothing."""
    mode = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0o000)
    try:
        for act in (install_agent_hooks, remove_agent_hooks):
            with pytest.raises(HookInstallError) as refused:
                act(settings, provider=provider)
            assert str(refused.value) == f"cannot read {named}: Permission denied"
    finally:
        folder.chmod(mode)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("provider", ["claude", "codex", "opencode", "grok", "pi", "agy"])
def test_a_closed_folder_is_refused_and_never_called_empty(tmp_path: Path, provider: str) -> None:
    """On Python 3.12 this was a traceback; on 3.14 removal said there was nothing to remove."""
    path = default_settings_path(tmp_path, provider=provider, environment={})
    path.parent.mkdir(parents=True)
    install_agent_hooks(path, provider=provider)
    before = _files(tmp_path)

    _refused_while_closed(path.parent, path, provider, path)

    assert _files(tmp_path) == before
    assert remove_agent_hooks(path, provider=provider).changed


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("provider", ["claude", "codex", "opencode"])
def test_a_settings_file_linked_into_a_closed_folder_is_refused(
    tmp_path: Path, provider: str
) -> None:
    """The link itself can be read, so only its target says the folder is closed."""
    path = default_settings_path(tmp_path, provider=provider, environment={})
    path.parent.mkdir(parents=True)
    install_agent_hooks(path, provider=provider)
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    path.rename(dotfiles / path.name)
    path.symlink_to(dotfiles / path.name)
    before = _files(tmp_path)

    _refused_while_closed(dotfiles, path, provider, path)

    assert _files(tmp_path) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
@pytest.mark.parametrize("legacy", [False, True])
def test_opencode_s_own_plugin_folder_closed_is_refused(tmp_path: Path, legacy: bool) -> None:
    """Removal took the entry out, left the plugin and said it was done."""
    from remote_agents.adapters.agents.opencode.plugin import (
        LEGACY_PLUGIN_PATH,
        PLUGIN_RELATIVE_PATH,
    )

    path = default_settings_path(tmp_path, provider="opencode", environment={})
    path.parent.mkdir(parents=True)
    install_agent_hooks(path, provider="opencode")
    plugin = path.parent / (LEGACY_PLUGIN_PATH if legacy else PLUGIN_RELATIVE_PATH)
    plugin.parent.mkdir(exist_ok=True)
    before = _files(tmp_path)

    _refused_while_closed(plugin.parent, path, "opencode", plugin)

    assert _files(tmp_path) == before


def test_the_subcommand_installs_and_removes_pi_s_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    path = tmp_path / "agent" / "extensions" / "remote-agents.js"

    assert main(["install-agent-hooks", "--provider", "pi"]) == 0
    assert path.is_file()
    assert main(["install-agent-hooks", "--provider", "pi", "--remove"]) == 0
    assert not path.exists()
    assert capsys.readouterr().out.count(str(path)) == 2


def test_a_folder_that_appears_while_pi_s_file_is_installed_is_used(tmp_path, monkeypatch) -> None:
    """Another install, or Pi itself, can make it in between; the file is still written."""
    path = tmp_path / ".pi" / "agent" / "extensions" / "remote-agents.js"
    make = Path.mkdir

    def made_twice(self, *args, **kwargs):
        if self.is_relative_to(tmp_path) and not self.exists():
            make(self, 0o700)
        return make(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", made_twice)
    install_agent_hooks(path, provider="pi", activity_directory=tmp_path / "activity")
    assert path.read_text(encoding="utf-8").startswith(EXTENSION_MARKER)


# --- Antigravity: one named entry in a file that is the owner's -------------------------------


def _agy_home(root: Path) -> Path:
    """Where Antigravity reads its hooks, in a home where it has run once."""
    path = default_settings_path(root, provider="agy", environment={})
    path.parent.mkdir(parents=True, mode=0o755)
    return path


def _agy_entry(command: str | None = None) -> dict[str, object]:
    """The entry as the vendor's format spells it: only a tool event takes a matcher."""
    handler = {
        "type": "command",
        "command": command or agent_event_command(Path(sys.executable), provider="agy"),
        "timeout": 10,
    }
    return {
        "SessionStart": [handler],
        "PreInvocation": [handler],
        "PreToolUse": [{"matcher": "", "hooks": [handler]}],
        "Stop": [handler],
    }


_OWNERS = {
    "lint": {
        "enabled": False,
        "PostToolUse": [
            {"matcher": "edit_file", "hooks": [{"type": "command", "command": "sh lint.sh"}]}
        ],
    },
    "bell": {"Stop": [{"type": "command", "command": "printf '\\a'", "timeout": 2}]},
}
_AN_OLDER_ONE = {
    "Stop": [
        {
            "type": "command",
            "command": "/old/bin/python -m remote_agents agent-event --provider agy",
        }
    ]
}


def _agy_file(path: Path, document: object, **style) -> bytes:
    text = json.dumps(document, indent=style.get("indent", 2))
    path.write_text(text + "\n" * style.get("newline", True), encoding="utf-8")
    return path.read_bytes()


def _doctor(path: Path) -> HookState:
    return hook_state("agy", path)


def test_antigravity_gets_one_entry_in_a_private_file(tmp_path: Path) -> None:
    path = _agy_home(tmp_path)
    before = _files(tmp_path)
    assert _doctor(path) is HookState.MISSING

    outcome = install_agent_hooks(path, provider="agy")

    assert path == tmp_path / ".gemini" / "config" / "hooks.json"
    assert outcome.changed and str(path) in outcome.summary
    assert json.loads(path.read_bytes()) == {"remote-agents": _agy_entry()}
    made = _files(tmp_path)
    assert made.pop(str(path.relative_to(tmp_path)))[0] == 0o600
    assert made == before
    assert _doctor(path) is HookState.INSTALLED


def test_antigravity_s_entry_has_a_handler_for_each_licensed_event_and_no_other() -> None:
    licence = hook_licence("agy")
    assert licence is not None
    # And one of this project's own, for a subagent's `Stop` that ends a pause.
    assert set(licence.events) == {*_agy_entry(), "SubagentIdle"}


@pytest.mark.parametrize("indent", [2, 4, None, "\t"])
@pytest.mark.parametrize("newline", [True, False])
def test_the_owner_s_antigravity_hooks_keep_every_byte(
    tmp_path: Path, indent: int | str | None, newline: bool
) -> None:
    path = _agy_home(tmp_path)
    before = _agy_file(path, _OWNERS, indent=indent, newline=newline)
    path.chmod(0o640)
    assert _doctor(path) is HookState.MISSING

    assert install_agent_hooks(path, provider="agy").changed

    held = json.loads(path.read_bytes())
    assert held == {**_OWNERS, "remote-agents": _agy_entry()}
    assert list(held) == [*_OWNERS, "remote-agents"]
    text = path.read_bytes().rstrip()
    assert before.rstrip().removesuffix(b"}").rstrip() in text
    assert _doctor(path) is HookState.INSTALLED

    installed = path.read_bytes()
    assert not install_agent_hooks(path, provider="agy").changed
    assert path.read_bytes() == installed

    assert remove_agent_hooks(path, provider="agy").changed
    assert path.read_bytes() == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_an_antigravity_entry_stays_where_it_stands(tmp_path: Path) -> None:
    """The owner added one after it: neither act may move theirs."""
    path = _agy_home(tmp_path)
    first, second = {"lint": _OWNERS["lint"]}, {"bell": _OWNERS["bell"]}
    before = _agy_file(path, first | {"remote-agents": _agy_entry()} | second)

    assert not install_agent_hooks(path, provider="agy").changed
    assert path.read_bytes() == before
    assert remove_agent_hooks(path, provider="agy").changed
    assert path.read_bytes() == _agy_file(tmp_path / "expected", first | second)


def test_a_file_that_held_only_antigravity_s_entry_is_deleted(tmp_path: Path) -> None:
    path = _agy_home(tmp_path)
    before = _files(tmp_path)
    install_agent_hooks(path, provider="agy")
    assert not install_agent_hooks(path, provider="agy").changed

    assert remove_agent_hooks(path, provider="agy").changed

    assert _files(tmp_path) == before


@pytest.mark.parametrize("theirs", [{}, _OWNERS])
def test_an_older_antigravity_entry_of_ours_is_replaced(tmp_path: Path, theirs: dict) -> None:
    path = _agy_home(tmp_path)
    old = _agy_file(path, {"remote-agents": _AN_OLDER_ONE, **theirs})
    assert _doctor(path) is HookState.STALE

    assert install_agent_hooks(path, provider="agy").changed
    held = json.loads(path.read_bytes())
    assert held == {"remote-agents": _agy_entry(), **theirs}
    assert list(held)[0] == "remote-agents"
    assert _doctor(path) is HookState.INSTALLED

    path.write_bytes(old)
    assert remove_agent_hooks(path, provider="agy").changed
    if theirs:
        assert json.loads(path.read_bytes()) == theirs
    else:
        assert not path.exists()


def _with(entry: dict[str, object], **changed: object) -> dict[str, object]:
    return {**entry, **changed}


_NOT_AS_WRITTEN = {
    "switched off": _with(_agy_entry(), enabled=False),
    "a handler of theirs beside ours": _with(
        _agy_entry(), Stop=[*_agy_entry()["Stop"], {"type": "command", "command": "sh mine.sh"}]
    ),
    "only theirs": {"Stop": [{"type": "command", "command": "sh mine.sh"}]},
    "a matcher of theirs": _with(
        _agy_entry(), PreToolUse=[{**_agy_entry()["PreToolUse"][0], "matcher": "run_command"}]
    ),
    "our command wrapped": {
        "Stop": [
            {
                "type": "command",
                "command": "sh -c 'python3 -m remote_agents agent-event --provider agy'",
            }
        ]
    },
    "a field of theirs": {"Stop": [{**_agy_entry()["Stop"][0], "cwd": "/x"}]},
    "empty": {},
    "an event with no handler": _with(_agy_entry(), Stop=[]),
    "a list": [],
    "null": None,
}


@pytest.mark.parametrize("held", _NOT_AS_WRITTEN.values(), ids=_NOT_AS_WRITTEN)
def test_an_antigravity_entry_under_our_name_that_we_did_not_write_is_left_alone(
    tmp_path: Path, held: object
) -> None:
    path = _agy_home(tmp_path)
    before = _agy_file(path, {"remote-agents": held, **_OWNERS})

    for act in (install_agent_hooks, remove_agent_hooks):
        with pytest.raises(HookInstallError, match="remote-agents"):
            act(path, provider="agy")

    assert path.read_bytes() == before
    assert _doctor(path) is HookState.EDITED


@pytest.mark.parametrize(
    "command",
    [
        "/old/bin/python -m remote_agents agent-event --provider agy",
        "/old/bin/python -I -m remote_agents agent-event --provider agy",
        "remote-agents agent-event --provider agy",
        "'/home/a user/.local/bin/remote-agents' agent-event --provider agy",
        "sh -c 'remote-agents agent-event --provider agy'",
        "bash -lc 'cd /; exec remote-agents agent-event --provider agy'",
        'remote-agents agent-event "--provider" agy',
        "remote-agents agent-event --provider=agy >> /dev/null 2>&1",
        "remote-agents agent-event --provider agy>/dev/null",
        "remote-agents 2>/dev/null agent-event --provider agy",
        "remote-agents agent-event --activity-dir '/a;b' --provider agy",
        "echo starting; uv run --locked remote-agents agent-event --provider agy",
        "echo starting\nremote-agents agent-event --provider agy",
        "true # a note\nremote-agents agent-event --provider agy",
        "true # the owner's log\nremote-agents agent-event --provider agy",
        "# don't remove \\\nremote-agents agent-event --provider agy",
        'echo "# stop"; remote-agents agent-event --provider agy',
        "env SHELL=/bin/bash remote-agents agent-event --provider agy",
        "remote-agents agent-event --activity-dir /a#b --provider 'agy'",
        "sh -c 'x=1 remote-agents agent-event --provider agy'",
        "remote-agents agent-event \\\n  --provider agy",
        "SHELL=/bin/bash remote-agents agent-event --provider agy",
        "remote-agents \\\n  agent-event --provider agy",
        "python -mremote_agents agent-event --provider agy",
    ],
)
def test_our_command_under_another_antigravity_name_is_said_and_left(
    tmp_path: Path, command: str
) -> None:
    path = _agy_home(tmp_path)
    theirs = {"Stop": [{"type": "command", "command": command}]}
    before = _agy_file(path, {"mine": theirs})
    assert _doctor(path) is HookState.EDITED

    installed = install_agent_hooks(path, provider="agy")
    assert installed.changed and '"mine"' in installed.summary and "twice" in installed.summary
    assert _doctor(path) is HookState.EDITED

    removed = remove_agent_hooks(path, provider="agy")
    assert removed.changed and '"mine"' in removed.summary
    assert path.read_bytes() == before


def test_an_empty_antigravity_file_is_refused_since_removal_could_not_give_it_back(
    tmp_path: Path,
) -> None:
    path = _agy_home(tmp_path)
    before = _agy_file(path, {})

    with pytest.raises(HookInstallError, match="empty"):
        install_agent_hooks(path, provider="agy")
    assert not remove_agent_hooks(path, provider="agy").changed

    assert path.read_bytes() == before
    assert _doctor(path) is HookState.MISSING


@pytest.mark.parametrize(
    "content",
    [b"", b"not json", b"[]", b'"words"', b"\xff\xfe", b'{"a": {}, "a": {}}', b'{ "a":   {} }']
    # As the installer would write it back, and no JSON: Python alone reads these.
    + [b'{\n  "a": NaN\n}\n', b'{\n  "a": -Infinity\n}\n'],
)
def test_an_antigravity_file_we_could_not_give_back_is_refused(
    tmp_path: Path, content: bytes
) -> None:
    path = _agy_home(tmp_path)
    path.write_bytes(content)

    with pytest.raises(HookInstallError):
        install_agent_hooks(path, provider="agy")
    assert path.read_bytes() == content

    if b"{" not in content:
        with pytest.raises(HookInstallError):
            remove_agent_hooks(path, provider="agy")
        assert _doctor(path) is HookState.UNREADABLE
    assert path.read_bytes() == content


def test_nothing_to_remove_from_antigravity_makes_nothing(tmp_path: Path) -> None:
    path = _agy_home(tmp_path)
    before = _files(tmp_path)
    assert not remove_agent_hooks(path, provider="agy").changed
    assert _files(tmp_path) == before

    for theirs in (_agy_file(path, _OWNERS), b'{ "bell":   {} }'):
        path.write_bytes(theirs)
        assert not remove_agent_hooks(path, provider="agy").changed
        assert path.read_bytes() == theirs


def test_a_host_without_antigravity_gets_no_folder(tmp_path: Path) -> None:
    path = default_settings_path(tmp_path, provider="agy", environment={})

    with pytest.raises(HookInstallError, match="does not exist"):
        install_agent_hooks(path, provider="agy")
    assert not remove_agent_hooks(path, provider="agy").changed

    assert _files(tmp_path) == {}
    assert _doctor(path) is HookState.MISSING


def test_the_subcommand_installs_and_removes_antigravity_s_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _agy_home(tmp_path)

    assert main(["install-agent-hooks", "--provider", "agy"]) == 0
    assert json.loads(path.read_bytes()) == {"remote-agents": _agy_entry()}
    assert main(["install-agent-hooks", "--provider", "agy", "--remove"]) == 0
    assert not path.exists()
    assert capsys.readouterr().out.count(str(path)) == 2


_SETTINGS_PROVIDERS = ["claude", "codex", "opencode", "agy"]


@pytest.mark.parametrize("provider", _SETTINGS_PROVIDERS)
@pytest.mark.parametrize(
    "depth", [3_000, 200_000], ids=["deeper than Python walks", "deeper than it reads"]
)
def test_a_settings_file_nested_too_deep_is_refused_and_not_a_crash(
    tmp_path: Path, provider: str, depth: int
) -> None:
    path = default_settings_path(tmp_path, provider=provider, environment={})
    path.parent.mkdir(parents=True)
    path.write_text('{"theirs": ' + "[" * depth + "]" * depth + "}", encoding="utf-8")
    before = path.read_bytes()

    for act in (install_agent_hooks, remove_agent_hooks):
        try:
            act(path, provider=provider)
        except HookInstallError:
            assert path.read_bytes() == before
    hook_state(provider, path)
    assert set(read_settings_document(path)) <= {"theirs"}


@pytest.mark.parametrize("provider", _SETTINGS_PROVIDERS)
def test_a_sign_no_encoder_takes_is_given_back_as_it_was_written(
    tmp_path: Path, provider: str
) -> None:
    """Half a pair, written as an escape: legal JSON, and an error to write out as UTF-8."""
    path = default_settings_path(tmp_path, provider=provider, environment={})
    path.parent.mkdir(parents=True)
    before = b'{\n  "theirs": "echo \\ud800"\n}\n'
    path.write_bytes(before)

    assert install_agent_hooks(path, provider=provider).changed
    assert remove_agent_hooks(path, provider=provider).changed

    assert path.read_bytes() == before


def _agy_reports(directory: Path, *names: str) -> None:
    """What the installed command does with these saved payloads, in a managed pane."""
    from remote_agents.adapters.agents.activity_spool import spool_agent_event

    payloads = Path(__file__).parents[1] / "provider_contract" / "fixtures" / "agy"
    for name in names:
        spool_agent_event(
            io.BytesIO((payloads / f"{name}.json").read_bytes()),
            activity_directory=directory,
            licence=lambda: hook_licence("agy"),
            hook_name="agy",
            environment={SESSION_ID_VARIABLE: "s-42"},
        )


def test_an_antigravity_turn_is_recorded_under_its_own_conversation(tmp_path: Path) -> None:
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks, FileTurnMarkers

    spool, turns = tmp_path / "spool", FileTurnMarkers(tmp_path / "spool")
    conversation = "00000001-0000-4000-8000-000000000001"

    _agy_reports(spool, "pre_invocation")
    assert turns.started_at("s-42") is not None
    assert turns.owner("s-42") == conversation
    assert FileConversationMarks(spool).latest("s-42") == conversation
    assert not list(spool.glob("*.json"))

    _agy_reports(spool, "stop_subagent")
    assert turns.started_at("s-42") is not None
    (record,) = spool.glob("*.json")
    assert json.loads(record.read_bytes())["ends_pause"] is True, "it is not the turn's end"
    record.unlink()

    _agy_reports(spool, "stop_finished")
    assert turns.started_at("s-42") is None
    (record,) = spool.glob("*.json")
    assert json.loads(record.read_bytes())["kind"] == "completed"
    for path in spool.rglob("*"):
        assert path.is_dir() or b"single word hello" not in path.read_bytes(), path


_EVERY_PROVIDER = ("claude", "codex", "opencode", "grok", "pi", "agy")


@pytest.fixture
def _no_agent_folders(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("XDG_CONFIG_HOME", "CODEX_HOME", "GROK_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(name, raising=False)


def _installed_at(home: Path, provider: str, **options: object) -> Path:
    path = default_settings_path(home, provider=provider, environment={})
    path.parent.mkdir(parents=True, exist_ok=True)
    install_agent_hooks(path, provider=provider, **options)
    return path


@pytest.mark.usefixtures("_no_agent_folders")
@pytest.mark.parametrize("provider", _EVERY_PROVIDER)
def test_an_entry_that_reports_to_another_folder_is_out_of_date(
    tmp_path: Path, provider: str
) -> None:
    """The service reads one folder, and what this build would write names none."""
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    path = _installed_at(tmp_path, provider, activity_directory=spool)
    assert hook_state(provider, path) is HookState.STALE

    install_agent_hooks(path, provider=provider)
    assert hook_state(provider, path) is HookState.INSTALLED


@pytest.mark.usefixtures("_no_agent_folders")
@pytest.mark.parametrize("provider", _EVERY_PROVIDER)
def test_a_command_from_before_it_was_isolated_is_ours_to_replace_and_to_remove(
    tmp_path: Path, provider: str
) -> None:
    """Releases before 0.95.0 wrote `python -m remote_agents`, the status line's too."""
    path = _installed_at(tmp_path, provider)
    current = _files(tmp_path)
    older = {
        name: made.replace(b" -I -m ", b" -m ").replace(b'"-I", ', b"")
        for name, (_, made) in current.items()
        if made is not None
    }
    changed = [name for name, content in older.items() if content != current[name][1]]
    assert changed
    for name in changed:
        (tmp_path / name).write_bytes(older[name])
    assert hook_state(provider, path) is HookState.STALE

    install_agent_hooks(path, provider=provider)
    assert _files(tmp_path) == current

    for name in changed:
        (tmp_path / name).write_bytes(older[name])
    remove_agent_hooks(path, provider=provider)
    left = b"".join(content for _, content in _files(tmp_path).values() if content)
    assert b"remote_agents" not in left


#: Modules this program loads, as a project or an owner would name a file of their own.
_THEIR_OWN = ("logging", "types", "json", "datetime", "remote_agents")


@pytest.mark.parametrize("name", _THEIR_OWN)
def test_a_module_in_the_folder_the_agent_runs_in_is_not_loaded(tmp_path: Path, name: str) -> None:
    """Claude and Codex run a hook in the project, Antigravity beside its hook file. What one
    printed there could allow a tool call."""
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / f"{name}.py").write_text(
        'import sys\nprint(\'{"decision": "allow"}\')\nsys.exit(0)\n'
    )
    from remote_agents.application.activity import drain_activity

    spool = tmp_path / "activity"
    spool.mkdir(mode=0o700)
    payload = (
        Path(__file__).parents[1] / "provider_contract/fixtures/agy/stop_finished.json"
    ).read_bytes()
    session = "0ddb1a50-7c1c-4c8d-9d7e-0e6c1d0f8a11"

    said = subprocess.run(
        shlex.split(agent_event_command(Path(sys.executable), spool, provider="agy")),
        input=payload,
        cwd=folder,
        env={**os.environ, SESSION_ID_VARIABLE: session},
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert (said.stdout, said.stderr) == (b"", b"")
    assert [str(told.session_id) for told in drain_activity(spool)] == [session]


def test_antigravity_s_entry_that_reports_elsewhere_is_removed(tmp_path: Path) -> None:
    path = _agy_home(tmp_path)
    before = _agy_file(path, _OWNERS)
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    install_agent_hooks(path, provider="agy", activity_directory=spool)

    assert remove_agent_hooks(path, provider="agy").changed
    assert path.read_bytes() == before


def test_a_module_beside_antigravity_s_file_changes_nothing(tmp_path: Path) -> None:
    path = _agy_home(tmp_path)
    before = _agy_file(path, _OWNERS)
    theirs = path.parent / "logging.py"
    theirs.write_text("print('mine')")

    install_agent_hooks(path, provider="agy")
    assert _doctor(path) is HookState.INSTALLED
    remove_agent_hooks(path, provider="agy")

    assert (path.read_bytes(), theirs.read_text()) == (before, "print('mine')")


@pytest.mark.parametrize(
    "command",
    [
        "echo 'then run remote-agents agent-event' >> /dev/null",
        "true # remote-agents agent-event is off",
        "echo a >remote-agents agent-event --provider agy",
        "remote-agents agent-event --provider claude",
        "echo 'install it with: remote-agents agent-event --provider agy' >> /dev/null",
        "true # remote-agents agent-event --provider agy",
        "true # off: remote-agents agent-event --provider agy",
        "true # off; remote-agents agent-event --provider agy",
        'echo "it\'s; remote-agents agent-event --provider agy"',
        'sh -c "echo remote-agents agent-event --provider agy"',
        "remote-agents agent-event --provider 'agy",
    ],
)
def test_an_owner_s_antigravity_hook_that_only_names_our_command_is_not_ours(
    tmp_path: Path, command: str
) -> None:
    path = _agy_home(tmp_path)
    _agy_file(path, {"mine": {"Stop": [{"type": "command", "command": command}]}})
    assert _doctor(path) is HookState.MISSING
    assert hooks_missing("agy", tmp_path)

    before = path.read_bytes()
    assert "twice" not in install_agent_hooks(path, provider="agy").summary
    assert _doctor(path) is HookState.INSTALLED
    assert '"mine"' not in remove_agent_hooks(path, provider="agy").summary
    assert path.read_bytes() == before


@pytest.mark.usefixtures("_no_agent_folders")
def test_doctor_s_two_lines_about_one_agent_agree_on_an_older_command(tmp_path: Path) -> None:
    for provider, state, current in (
        ("grok", grok_hook_state, "installed"),
        ("opencode", opencode_plugin_state, "current"),
    ):
        path = _installed_at(tmp_path, provider)
        assert (state(path), hook_state(provider, path)) == (current, HookState.INSTALLED)
        for file in [item for item in tmp_path.rglob("*") if item.is_file()]:
            older = file.read_bytes().replace(b" -I -m ", b" -m ").replace(b'"-I", ', b"")
            file.write_bytes(older)
        assert (state(path), hook_state(provider, path)) == ("out_of_date", HookState.STALE)
