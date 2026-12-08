"""Grok's exact resume after a restart: only an id Grok holds for that folder (Task 4.2).

Measured on Grok 2.0.13 on 2026-12-08 (a sandboxed home, private tmux, no prompt sent):
`--session-id <uuid>` creates `~/.grok/agent-host/sessions/<uuid>/meta.json` with
`sessionId` and `workspacePaths` before any turn; `--resume <uuid>` reopens it in its own
recorded folder even when started elsewhere; an unknown id or a title opens Grok's
"Resume session" picker in the pane instead of failing. So a resume is launched only for an
id whose record names the folder it is resumed in, and only while the alias runs Grok.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.cursor.sessions import CursorSessionCatalogue
from remote_agents.domain.models import ProfileId

ID = "14a0dfa5-4139-4c13-a3b8-acb22b9eded9"


def grok_home(tmp_path: Path, folder: Path, *, conversation: str = ID, **overrides: object):
    meta = {
        "schemaVersion": 1,
        "sessionId": conversation,
        "origin": "host-native",
        "createdAtMs": 1,
        "isArchived": False,
        "workspacePaths": [str(folder)],
        "latestRootBlobIdHex": "00",
    }
    meta.update(overrides)
    directory = tmp_path / ".grok" / "agent-host" / "sessions" / conversation
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return directory / "meta.json"


def conversations(tmp_path: Path, *, grok: bool = True) -> GrokConversations:
    return GrokConversations(tmp_path, alias_is_grok=lambda: grok)


def test_an_id_grok_holds_for_this_folder_is_held(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    grok_home(tmp_path, folder)

    assert conversations(tmp_path).holds(ID, folder) is True


def test_the_folder_is_compared_resolved(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder)
    grok_home(tmp_path, link)

    assert conversations(tmp_path).holds(ID, folder) is True


def test_another_folder_is_not_held(tmp_path: Path) -> None:
    """Grok would reopen it in its own folder, not the one the session was recorded in."""
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    grok_home(tmp_path, other)

    assert conversations(tmp_path).holds(ID, mine) is False


def test_nothing_is_held_while_the_alias_is_not_grok(tmp_path: Path) -> None:
    """Legacy Cursor would read the id as one of its own chats, or as nothing."""
    folder = tmp_path / "project"
    folder.mkdir()
    grok_home(tmp_path, folder)

    assert conversations(tmp_path, grok=False).holds(ID, folder) is False


@pytest.mark.parametrize(
    "conversation",
    [
        "",
        "my-title",
        "14A0DFA5-4139-4C13-A3B8-ACB22B9EDED9",
        "14a0dfa5-4139-4c13-a3b8-acb22b9eded",
        "../14a0dfa5-4139-4c13-a3b8-acb22b9eded9",
        "-14a0dfa5-4139-4c13-a3b8-acb22b9eded9",
        "14a0dfa5413941c3a3b8acb22b9eded9",
    ],
)
def test_anything_but_a_grok_session_uuid_is_not_held(tmp_path: Path, conversation: str) -> None:
    """`--resume` also takes a title: free text would open a picker or another session."""
    folder = tmp_path / "project"
    folder.mkdir()
    grok_home(tmp_path, folder)

    assert conversations(tmp_path).holds(conversation, folder) is False


def test_an_id_grok_has_no_record_of_is_not_held(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()

    assert conversations(tmp_path).holds(ID, folder) is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"sessionId": "00000000-0000-4000-8000-000000000001"},
        {"workspacePaths": []},
        {"workspacePaths": "not-a-list"},
        {"workspacePaths": [7]},
        {"workspacePaths": ["relative/project"]},
        {"workspacePaths": ["."]},
    ],
)
def test_a_record_that_does_not_name_this_session_and_folder_is_not_held(
    tmp_path: Path, overrides: dict[str, object]
) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    grok_home(tmp_path, folder, **overrides)

    assert conversations(tmp_path).holds(ID, folder) is False


@pytest.mark.parametrize("body", ["not json", "[]", "{" * 100_000, " " * (70 * 1024)])
def test_a_record_that_cannot_be_read_is_not_held(tmp_path: Path, body: str) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    grok_home(tmp_path, folder).write_text(body, encoding="utf-8")

    assert conversations(tmp_path).holds(ID, folder) is False


def test_a_record_naming_several_folders_is_not_held_even_for_its_first(tmp_path: Path) -> None:
    """Only a one-folder record was measured; which folder Grok would reopen is unknown."""
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    grok_home(tmp_path, mine, workspacePaths=[str(mine), str(other)])

    assert conversations(tmp_path).holds(ID, mine) is False
    assert conversations(tmp_path).holds(ID, other) is False


def test_a_linked_record_is_not_followed(tmp_path: Path) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    meta = grok_home(tmp_path, folder)
    real = tmp_path / "elsewhere.json"
    meta.rename(real)
    meta.symlink_to(real)

    assert conversations(tmp_path).holds(ID, folder) is False


def test_the_alias_probe_is_the_real_locator_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    alias = bin_dir / "cursor-agent"
    alias.write_text('#!/bin/sh\necho "grok 2.0.13 (x) [unified]"\n', encoding="utf-8")
    alias.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin:/bin")

    assert GrokConversations(tmp_path).alias_is_grok() is True

    alias.write_text('#!/bin/sh\necho "2026.12.04-3564be9"\n', encoding="utf-8")
    assert GrokConversations(tmp_path).alias_is_grok() is False

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert GrokConversations(tmp_path).alias_is_grok() is False


def test_the_alias_probe_asks_the_file_a_launch_would_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launch prefers `~/.local/bin` to PATH (`resolve_profile_executable`); so does the probe."""
    local = tmp_path / ".local" / "bin"
    local.mkdir(parents=True)
    (local / "cursor-agent").write_text('#!/bin/sh\necho "2026.12.04-3564be9"\n', encoding="utf-8")
    (local / "cursor-agent").chmod(0o700)
    on_path = tmp_path / "bin"
    on_path.mkdir()
    (on_path / "cursor-agent").write_text('#!/bin/sh\necho "grok 2.0.13 (x)"\n', encoding="utf-8")
    (on_path / "cursor-agent").chmod(0o700)
    monkeypatch.setenv("PATH", f"{on_path}{os.pathsep}/usr/bin:/bin")

    assert GrokConversations(tmp_path).alias_is_grok() is False


def test_the_alias_answer_is_remembered_briefly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launch menu, doctor and the restart snapshot each ask; one probe serves them."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    count = tmp_path / "count"
    alias = bin_dir / "cursor-agent"
    alias.write_text(f'#!/bin/sh\necho x >> "{count}"\necho "grok 2.0.13 (x)"\n', encoding="utf-8")
    alias.chmod(0o700)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin:/bin")
    probe = GrokConversations(tmp_path)

    assert probe.alias_is_grok() is True
    assert probe.alias_is_grok() is True
    assert count.read_text(encoding="utf-8").count("x") == 1


async def test_cursor_reopens_a_known_conversation_only_while_the_alias_runs_grok(
    tmp_path: Path,
) -> None:
    """No catalogue either way: Grok lists nothing in a structured form (stage-4 Premise 4)."""
    (on,) = await CursorSessionCatalogue(conversations(tmp_path)).resume_capabilities()
    (off,) = await CursorSessionCatalogue(conversations(tmp_path, grok=False)).resume_capabilities()
    (bare,) = await CursorSessionCatalogue().resume_capabilities()

    assert on.profile_id == ProfileId("cursor-agent")
    assert (on.catalogue_available, on.selected_resume_available) == (False, True)
    assert (off.catalogue_available, off.selected_resume_available) == (False, False)
    assert (bare.catalogue_available, bare.selected_resume_available) == (False, False)
    assert on.reason == off.reason == "structured_catalogue_unavailable"


def test_the_descriptor_confirms_cursor_resumes_through_grok_s_own_record(tmp_path: Path) -> None:
    from remote_agents.adapters.agents import cursor
    from remote_agents.adapters.agents.registry import profile_resume_checks, provider_descriptors

    descriptor = cursor.descriptor(home=tmp_path)
    assert descriptor.confirm_resume is not None

    checks = profile_resume_checks(provider_descriptors())
    assert set(checks) == {"cursor-agent"}, "only Grok's resume needs Grok's own record"
