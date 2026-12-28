"""Antigravity's earlier conversations, off its own list (`docs/acceptance-agy-files.md`)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.domain.models import ProfileId, ProjectId

PROJECT = ProjectId("opaque-editor")
AGY = ProfileId("agy")
IDS = [f"5b0f6d1e-7c63-4711-a131-d7756313a5a{digit}" for digit in range(10)]
#: The table as 1.6.3 makes it, without the columns nothing here names.
TABLE = """CREATE TABLE `conversation_summaries` (`conversation_id` text,
`title` text NOT NULL DEFAULT "",`preview` text NOT NULL DEFAULT "",
`step_count` integer NOT NULL DEFAULT 0,`last_modified_time` datetime NOT NULL,
`workspace_uris` text NOT NULL,`parent_conversation_id` text NOT NULL DEFAULT "",
`nesting_depth` integer NOT NULL DEFAULT 0,PRIMARY KEY (`conversation_id`))"""


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Where Antigravity keeps its files, in this test's home."""
    made = tmp_path / "home" / ".gemini" / "antigravity-cli"
    made.mkdir(parents=True)
    return made


@pytest.fixture
def running(folder: Path) -> Iterator[sqlite3.Connection]:
    """An open `agy`: what it writes stays in the `-wal` until it ends."""
    database = folder / "conversation_summaries.db"
    # A test may checkpoint it from the thread the catalogue reads on.
    with closing(sqlite3.connect(database, check_same_thread=False)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(TABLE)
        connection.commit()
        yield connection


@pytest.fixture
def project(tmp_path: Path) -> Path:
    made = tmp_path / "work" / "my project"
    made.mkdir(parents=True)
    return made


def held(
    agy: sqlite3.Connection, number: int, *folders: Path, minute: int = 0, **columns: object
) -> None:
    row = {
        "conversation_id": IDS[number],
        "title": f"title {number}",
        "step_count": 4,
        "last_modified_time": f"2026-12-23 20:{minute:02}:51.481072212+00:00",
        "workspace_uris": json.dumps([f"file://{quote(str(each))}" for each in folders]),
    } | columns
    names, marks = ",".join(row), ",".join("?" * len(row))
    agy.execute(f"INSERT INTO conversation_summaries ({names}) VALUES ({marks})", [*row.values()])
    agy.commit()


def catalogue(home: Path, project: Path, *worktrees: Path):
    async def live(_project_id: ProjectId) -> tuple[Path, ...]:
        return worktrees

    (agy,) = [each for each in provider_descriptors(agy_home=home) if each.profile_id == AGY]
    return agy.sessions({PROJECT: project}, live, version="1.6.3")


async def ask(source, page: int = 1, size: int = 50, profile=AGY, project_id=PROJECT):
    return await source.list_conversations(
        profile_id=profile, project_id=project_id, page=page, page_size=size
    )


async def listed(source) -> list[tuple[int, str | None]]:
    page = await ask(source)
    assert page.unavailable_reason is None
    found = [await source.resolve_conversation(row.reference) for row in page.conversations]
    return [
        (IDS.index(one.provider_conversation_id.value), one.summary.description) for one in found
    ]


def beside(folder: Path) -> list[tuple[str, int, int]]:
    return sorted(
        (each.name, each.stat().st_size, each.stat().st_mtime_ns) for each in folder.rglob("*")
    )


async def test_a_projects_conversations_are_listed_newest_first_with_their_titles(
    tmp_path, running, project
) -> None:
    held(running, 0, project, minute=1)
    held(running, 1, project, minute=3, title="fix the\n  build")
    held(running, 2, project, minute=2, title="", preview="its first words")
    held(running, 3, project, title="")
    held(running, 4, tmp_path / "work" / "another")

    source = catalogue(tmp_path / "home", project)

    assert await listed(source) == [
        (1, "fix the build"),
        (2, "its first words"),
        (0, "title 0"),
        (3, None),
    ]
    newest = (await ask(source)).conversations[0]
    assert newest.updated_at.isoformat() == "2026-12-23T20:03:51.481072+00:00"


async def test_a_conversation_still_in_the_log_is_listed_and_nothing_is_left_or_changed(
    tmp_path, folder, running, project
) -> None:
    running.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    held(running, 0, project)
    in_place = f"file:{folder}/conversation_summaries.db?mode=ro&immutable=1"
    with closing(sqlite3.connect(in_place, uri=True)) as plain:
        assert plain.execute("SELECT * FROM conversation_summaries").fetchall() == []
    before = beside(folder)

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]

    assert beside(folder) == before


async def test_only_a_copy_is_ever_opened_and_it_is_gone_afterwards(
    tmp_path, folder, running, project, monkeypatch
) -> None:
    from remote_agents.adapters.agents.agy import conversations as module

    held(running, 0, project)
    opened: list[Path] = []
    connect = sqlite3.connect

    def noted(path, *arguments, **named):
        opened.append(Path(path))
        assert opened[-1].parent.stat().st_mode & 0o077 == 0, "others could read the copy"
        return connect(path, *arguments, **named)

    monkeypatch.setattr(module.sqlite3, "connect", noted)
    source = catalogue(tmp_path / "home", project)
    assert await listed(source) == [(0, "title 0")]
    assert await listed(source) == [(0, "title 0")]

    (copy,) = opened  # the second listing found both files as they were
    assert folder not in copy.parents and not copy.parent.exists()
    held(running, 1, project, minute=5)
    assert [number for number, _title in await listed(source)] == [1, 0]


async def test_a_file_that_changes_while_it_is_copied_is_copied_again(
    tmp_path, folder, running, project, monkeypatch
) -> None:
    """The last `agy` may end between the two copies, which moves the log into the database."""
    from remote_agents.adapters.agents.agy import conversations as module

    held(running, 0, project)
    copy = module.shutil.copyfile
    copied: list[str] = []

    def checkpointed(source, target):
        copy(source, target)
        copied.append(Path(source).name)
        if len(copied) == 1:
            running.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    monkeypatch.setattr(module.shutil, "copyfile", checkpointed)

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]
    assert copied.count("conversation_summaries.db") == 2


async def test_a_file_that_never_holds_still_is_said_to_be_unavailable(
    tmp_path, folder, running, project, monkeypatch
) -> None:
    from remote_agents.adapters.agents.agy import conversations as module

    held(running, 0, project)
    copy = module.shutil.copyfile

    def written_meanwhile(source, target):
        copy(source, target)
        with (folder / "conversation_summaries.db-wal").open("ab") as log:
            log.write(b"x")

    monkeypatch.setattr(module.shutil, "copyfile", written_meanwhile)

    page = await ask(catalogue(tmp_path / "home", project))
    assert (page.conversations, page.unavailable_reason) == ((), "catalogue_unavailable")


async def test_a_locked_database_is_listed_all_the_same(tmp_path, running, project) -> None:
    held(running, 0, project)
    running.execute("PRAGMA locking_mode=EXCLUSIVE")
    held(running, 1, project, minute=1)
    database = tmp_path / "home/.gemini/antigravity-cli/conversation_summaries.db"
    with (
        closing(sqlite3.connect(database, timeout=0)) as other,
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        other.execute("SELECT * FROM conversation_summaries")

    assert await listed(catalogue(tmp_path / "home", project)) == [
        (1, "title 1"),
        (0, "title 0"),
    ]


async def test_a_host_where_antigravity_was_never_used_has_an_empty_history(
    tmp_path, project
) -> None:
    source = catalogue(tmp_path / "home", project)

    assert await listed(source) == []
    assert not (tmp_path / "home").exists(), "a listing makes nothing"
    (capability,) = await source.resume_capabilities()
    assert capability.profile_id == AGY and capability.selected_resume_available


@pytest.mark.parametrize("kind", ["words", "another table", "a folder"])
async def test_a_file_that_cannot_be_read_is_said_to_be_unavailable(
    tmp_path, folder, project, kind
) -> None:
    database = folder / "conversation_summaries.db"
    if kind == "words":
        database.write_text("not a database, and long enough to be looked at " * 40)
    elif kind == "a folder":
        database.mkdir()
    else:
        with closing(sqlite3.connect(database)) as other:
            other.execute("CREATE TABLE renamed (a)")

    page = await ask(catalogue(tmp_path / "home", project))
    assert (page.conversations, page.unavailable_reason) == ((), "catalogue_unavailable")


async def test_what_is_not_a_conversation_to_go_back_to_is_left_out(
    tmp_path, running, project
) -> None:
    held(running, 0, project)
    held(running, 1, project, parent_conversation_id=IDS[0], nesting_depth=1)
    held(running, 2, project, step_count=0, last_modified_time="0001-01-01 00:00:00+00:00")

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]


@pytest.mark.parametrize(
    "broken",
    [
        {"workspace_uris": "not json"},
        {"workspace_uris": "[]"},
        {"workspace_uris": "[7]"},
        {"workspace_uris": "{}"},
        {"workspace_uris": "[" * 100_000},
        {"last_modified_time": "yesterday"},
        {"conversation_id": "--dangerously-skip-permissions"},
        {"conversation_id": "a b"},
        {"conversation_id": "a" * 257},
        {"conversation_id": None},
        {"conversation_id": b"\xff"},
    ],
)
async def test_a_row_that_cannot_be_read_costs_only_itself(
    tmp_path, running, project, broken
) -> None:
    held(running, 0, project)
    held(running, 1, project, **broken)

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]


@pytest.mark.parametrize(
    "changed",
    [
        {"workspace_uris": '[{"uri": "file:///home/owner/project"}]'},
        {"workspace_uris": '["file://"]'},
        {"workspace_uris": '["file:///home/%00/project"]'},
        {"last_modified_time": 1766500000.5},
        {"last_modified_time": 1701011234},
    ],
    ids=[
        "folders as objects",
        "no folder",
        "a folder no path can hold",
        "times as numbers",
        "a number like a date",
    ],
)
async def test_a_list_of_which_no_row_can_be_read_is_unavailable_and_not_empty(
    tmp_path, running, project, changed
) -> None:
    """As after an update of Antigravity that writes a folder or a time in another way."""
    held(running, 0, project, **changed)
    held(running, 1, project, **changed)
    source = catalogue(tmp_path / "home", project)

    page = await ask(source)
    assert (page.conversations, page.unavailable_reason) == ((), "catalogue_unavailable")

    held(running, 2, project)
    assert await listed(source) == [(2, "title 2")]


@pytest.mark.parametrize(
    "changed",
    [{"workspace_uris": '[{"uri": "file:///home"}]'}, {"last_modified_time": 1766500000.5}],
    ids=["a folder nobody can name", "this project's folder and no time"],
)
async def test_what_can_be_read_of_another_project_does_not_make_this_one_empty(
    tmp_path, running, project, changed
) -> None:
    other = tmp_path / "work" / "another"
    held(running, 0, project, **changed)
    held(running, 1, other)

    page = await ask(catalogue(tmp_path / "home", project))
    assert (page.conversations, page.unavailable_reason) == ((), "catalogue_unavailable")
    assert await listed(catalogue(tmp_path / "home", other)) == [(1, "title 1")]


async def test_a_row_that_is_surely_not_this_project_s_leaves_it_empty(
    tmp_path, running, project
) -> None:
    held(running, 0, tmp_path / "work" / "another", last_modified_time="yesterday")
    held(running, 1, workspace_uris="[]")

    assert await listed(catalogue(tmp_path / "home", project)) == []


async def test_a_list_of_nothing_to_go_back_to_is_empty(tmp_path, running, project) -> None:
    held(running, 1, project, parent_conversation_id=IDS[0], nesting_depth=1)
    held(running, 2, project, step_count=0, last_modified_time="0001-01-01 00:00:00+00:00")

    assert await listed(catalogue(tmp_path / "home", project)) == []


async def test_no_parent_may_be_written_as_nothing_at_all(tmp_path, running, project) -> None:
    """1.6.3 writes an empty text and forbids NULL; a later table may not."""
    running.execute("DROP TABLE conversation_summaries")
    running.execute(TABLE.replace(" NOT NULL", ""))
    held(running, 0, project, parent_conversation_id=None, nesting_depth=None)
    held(running, 1, project, parent_conversation_id=IDS[0], nesting_depth=None)

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]


async def test_a_folder_reached_through_a_link_is_the_same_folder(
    tmp_path, running, project
) -> None:
    link, loop = tmp_path / "linked", tmp_path / "loop"
    link.symlink_to(project)
    loop.symlink_to(loop)
    held(running, 0, link, minute=1)
    held(running, 1, project)
    held(running, 2, loop)

    for registered in (link, project):
        source = catalogue(tmp_path / "home", registered)
        assert await listed(source) == [(0, "title 0"), (1, "title 1")]


async def test_a_conversation_deleted_after_it_was_listed_is_not_opened(
    tmp_path, folder, running, project
) -> None:
    """Antigravity opens a new, empty conversation for an id it does not hold, and says nothing."""
    held(running, 0, project, minute=1)
    held(running, 1, project)
    source = catalogue(tmp_path / "home", project)
    deleted, kept = (await ask(source)).conversations

    running.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", [IDS[0]])
    running.commit()

    assert await source.resolve_conversation(deleted.reference) is None
    found = await source.resolve_conversation(kept.reference)
    assert found is not None and found.provider_conversation_id.value == IDS[1]

    running.execute("UPDATE conversation_summaries SET last_modified_time = 1766500000.5")
    running.commit()
    assert await source.resolve_conversation(kept.reference) == found

    (folder / "conversation_summaries.db-wal").unlink()
    (folder / "conversation_summaries.db").write_text("no list, so nothing says it is gone")
    assert await source.resolve_conversation(kept.reference) == found


async def test_a_conversation_belongs_to_the_first_of_its_folders(
    tmp_path, running, project
) -> None:
    other = tmp_path / "other"
    held(running, 0, project, other)
    held(running, 1, other, project)

    assert await listed(catalogue(tmp_path / "home", project)) == [(0, "title 0")]


async def test_each_live_worktree_is_listed_with_the_folder_its_resume_starts_in(
    tmp_path, running, project
) -> None:
    live, removed = tmp_path / "trees" / "live", tmp_path / "trees" / "removed"
    live.mkdir(parents=True)
    for number, each in enumerate((project, live, removed)):
        held(running, number, each)
    source = catalogue(tmp_path / "home", project, live)

    page = await ask(source)
    found = [await source.resolve_conversation(row.reference) for row in page.conversations]

    assert {IDS.index(one.provider_conversation_id.value): one.folder for one in found} == {
        0: None,
        1: live,
    }


async def test_pages_projects_and_other_agents(tmp_path, running, project) -> None:
    for number in range(3):
        held(running, number, project, minute=number)
    source = catalogue(tmp_path / "home", project)

    assert [len((await ask(source, page, 2)).conversations) for page in (1, 2)] == [2, 1]
    assert (await ask(source, 2, 2)).page_count == 2
    other = await ask(source, profile=ProfileId("codex"))
    assert other.unavailable_reason == "profile_not_supported"
    gone = await ask(source, project_id=ProjectId("other"))
    assert gone.unavailable_reason == "project_not_available"
    assert len((await ask(source, project_id=None)).conversations) == 3
