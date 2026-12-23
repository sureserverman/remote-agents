"""Pi's past sessions, listed from the files Pi keeps (`docs/acceptance-pi-events.md`)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.domain.models import ProfileId, ProjectId

PROJECT = ProjectId("opaque-editor")
FIXTURE = Path(__file__).parents[4] / "provider_contract/fixtures/pi/session.jsonl"
IDS = [f"01a2a33e-7c63-7711-a131-d7756313a5a{digit}" for digit in range(10)]


def pi_folder(home: Path, folder: Path) -> Path:
    """Pi's own rule (`getDefaultSessionDirPath`, 0.85.1), not the code's spelling of it."""
    name = str(folder.resolve()).removeprefix("/")
    for mark in "/\\:":
        name = name.replace(mark, "-")
    return home / ".pi" / "agent" / "sessions" / f"--{name}--"


def session(
    home: Path,
    folder: Path,
    number: int,
    *records: object,
    age: int = 0,
    said: str | None = "hello",
    filed_under: Path | None = None,
) -> Path:
    """One session file held in `folder`, last written `age` minutes before a fixed time."""
    header = {"type": "session", "version": 3, "id": IDS[number], "cwd": str(folder)}
    message = {"role": "user", "content": [{"type": "text", "text": said}]}
    lines = [header, *([{"type": "message", "message": message}] if said else []), *records]
    file = pi_folder(home, filed_under or folder) / f"2026-12-23T14-11-51-012Z_{IDS[number]}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines))
    written = datetime(2026, 12, 23, 12, tzinfo=UTC).timestamp() - age * 60
    os.utime(file, (written, written))
    return file


def named(name: str) -> dict[str, str]:
    return {"type": "session_info", "id": "x", "name": name}


def catalogue(home: Path, project: Path, *worktrees: Path):
    async def live(_project_id: ProjectId) -> tuple[Path, ...]:
        return worktrees

    (pi,) = [d for d in provider_descriptors(pi_home=home) if d.profile_id == ProfileId("pi")]
    return pi.sessions({PROJECT: project}, live, version="0.85.1")


async def listed(source, project_id: ProjectId | None = PROJECT):
    page = await source.list_conversations(
        profile_id=ProfileId("pi"), project_id=project_id, page=1, page_size=50
    )
    assert page.unavailable_reason is None
    rows = []
    for row in page.conversations:
        found = await source.resolve_conversation(row.reference)
        rows.append((IDS.index(found.provider_conversation_id.value), row.description))
    return rows


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "my-project"
    folder.mkdir(parents=True)
    return folder


async def test_sessions_are_listed_newest_first_by_the_name_pi_keeps(tmp_path, project) -> None:
    session(tmp_path, project, 0, named("first name"), named("a better name"), age=30)
    session(tmp_path, project, 1, age=10, said="fix the\n  build")
    session(tmp_path, project, 2, named("gone"), named(""), age=20, said="no name now")

    assert await listed(catalogue(tmp_path, project)) == [
        (1, "fix the build"),
        (2, "no name now"),
        (0, "a better name"),
    ]


async def test_a_session_file_the_real_pi_wrote_is_read(tmp_path) -> None:
    """The file is Pi's own; only its folder is this test's."""
    project = tmp_path / "project"
    project.mkdir()
    text = FIXTURE.read_text(encoding="utf-8")
    assert '"cwd":"/home/owner/project"' in text
    file = pi_folder(tmp_path, project) / "2026-12-23T14-11-51-012Z_x.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text(text.replace("/home/owner/project", str(project)))

    source = catalogue(tmp_path, project)
    page = await source.list_conversations(profile_id=None, project_id=PROJECT, page=1, page_size=5)

    (row,) = page.conversations
    found = await source.resolve_conversation(row.reference)
    assert found.provider_conversation_id.value == "01a2a33e-7c63-7711-a131-d7756313a5aa"
    assert row.description == "a better name"


async def test_each_live_worktree_is_listed_with_the_folder_its_resume_starts_in(
    tmp_path, project
) -> None:
    live, removed = tmp_path / "trees" / "live", tmp_path / "trees" / "removed"
    live.mkdir(parents=True)
    removed.mkdir()
    session(tmp_path, project, 0)
    session(tmp_path, live, 1)
    session(tmp_path, removed, 2)
    source = catalogue(tmp_path, project, live)

    page = await source.list_conversations(
        profile_id=None, project_id=PROJECT, page=1, page_size=50
    )
    found = [await source.resolve_conversation(row.reference) for row in page.conversations]

    assert {IDS.index(one.provider_conversation_id.value): one.folder for one in found} == {
        0: None,
        1: live,
    }


async def test_a_session_of_another_folder_is_not_listed(tmp_path) -> None:
    """`/a/b-c` and `/a-b/c` have one folder name in Pi: the first line says whose a file is."""
    mine, other = tmp_path / "a" / "b-c", tmp_path / "a-b" / "c"
    mine.mkdir(parents=True)
    other.mkdir(parents=True)
    assert pi_folder(tmp_path, mine) == pi_folder(tmp_path, other)
    session(tmp_path, mine, 0)
    session(tmp_path, other, 1)

    assert await listed(catalogue(tmp_path, mine)) == [(0, "hello")]


async def test_no_sessions_folder_is_an_empty_list(tmp_path, project) -> None:
    assert await listed(catalogue(tmp_path, project)) == []
    assert not (tmp_path / ".pi").exists(), "listing makes nothing in Pi's folder"


@pytest.mark.parametrize(
    "first",
    [
        '{"type":"session","id":"01a2',
        "[]",
        "null",
        "\x00\x01",
        '{"type":"message"}',
        '{"type":"session","id":7,"cwd":"/x"}',
        '{"type":"session","id":"-rf","cwd":"FOLDER"}',
        '{"type":"session","id":"01a2"}',
        "[" * 100_000,
        "",
    ],
)
async def test_a_file_with_a_broken_first_line_costs_only_itself(tmp_path, project, first) -> None:
    session(tmp_path, project, 0)
    broken = session(tmp_path, project, 1)
    rest = broken.read_text().split("\n", 1)[1]
    broken.write_text(first.replace("FOLDER", str(project)) + "\n" + rest)

    assert await listed(catalogue(tmp_path, project)) == [(0, "hello")]


@pytest.mark.parametrize("planted", ["/tmp/other", "..\\other", "other.jsonl", "a b", ""])
async def test_an_id_pi_would_open_as_a_file_is_not_listed(tmp_path, project, planted) -> None:
    file = session(tmp_path, project, 0)
    file.write_text(file.read_text().replace(IDS[0], json.dumps(planted)[1:-1]))
    session(tmp_path, project, 1)

    assert await listed(catalogue(tmp_path, project)) == [(1, "hello")]


async def test_a_file_is_read_again_only_when_it_has_changed(
    tmp_path, project, monkeypatch
) -> None:
    """Every row's name is looked for backwards through its file, and most have none."""
    from remote_agents.adapters.agents.pi import sessions as module

    looked: list[Path] = []
    describe = module._description
    monkeypatch.setattr(module, "_description", lambda f: looked.append(f) or describe(f))
    source = catalogue(tmp_path, project)
    session(tmp_path, project, 0, age=1)
    changing = session(tmp_path, project, 1)
    await listed(source)
    await listed(source)
    assert len(looked) == 2

    session(tmp_path, project, 1, named("renamed"))
    assert await listed(source) == [(1, "renamed"), (0, "hello")]
    assert looked[2:] == [changing]


async def test_only_files_are_opened(tmp_path, project) -> None:
    """A named pipe under a session's name would hold its reader for ever."""
    file = session(tmp_path, project, 0)
    os.mkfifo(file.with_name(f"2026_{IDS[1]}.jsonl"))
    file.with_name(f"2026_{IDS[2]}.jsonl").mkdir()
    file.with_name(f"2026_{IDS[3]}.jsonl").symlink_to(tmp_path / "gone")
    file.with_name("notes.txt").write_text(file.read_text())

    assert await listed(catalogue(tmp_path, project)) == [(0, "hello")]


async def test_a_name_far_from_both_ends_of_a_long_session_is_found(tmp_path, project) -> None:
    """Across the blocks the file is read in, wherever the line falls."""
    filler = {"type": "message", "message": {"role": "assistant", "content": "y" * 99_991}}
    session(tmp_path, project, 0, *[filler] * 12, named("in the middle"), *[filler] * 25)

    assert await listed(catalogue(tmp_path, project)) == [(0, "in the middle")]


async def test_words_of_a_message_are_not_taken_for_a_name(tmp_path, project) -> None:
    quoted = '\n{"type":"session_info","name":"not a name"}'
    session(tmp_path, project, 0, named("the name"), said=quoted)
    session(tmp_path, project, 1, age=5, said=quoted)

    rows = await listed(catalogue(tmp_path, project))

    assert rows == [(0, "the name"), (1, quoted.strip())]


async def test_a_session_without_a_word_from_the_owner_has_no_description(
    tmp_path, project
) -> None:
    session(tmp_path, project, 0, said=None)

    assert await listed(catalogue(tmp_path, project)) == [(0, None)]


async def test_pages_projects_and_other_agents(tmp_path, project) -> None:
    for number in range(3):
        session(tmp_path, project, number, age=number)
    source = catalogue(tmp_path, project)

    async def ask(profile="pi", key=PROJECT, page=1):
        return await source.list_conversations(
            profile_id=ProfileId(profile), project_id=key, page=page, page_size=2
        )

    assert [len((await ask(page=page)).conversations) for page in (1, 2)] == [2, 1]
    assert (await ask(page=2)).page_count == 2
    assert (await ask(profile="codex")).unavailable_reason == "profile_not_supported"
    assert (await ask(key=ProjectId("other"))).unavailable_reason == "project_not_available"
    assert len(await listed(source, None)) == 3
    (capability,) = await source.resume_capabilities()
    assert capability.profile_id == ProfileId("pi") and capability.selected_resume_available
