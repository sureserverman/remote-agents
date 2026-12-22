"""Grok's past sessions, listed from the one record it keeps per session (Task 1.1).

Each record is `~/.grok/agent-host/sessions/<id>/meta.json`. `session.sqlite` sits beside it and
is never opened: opening it, even read-only, creates two files next to it (2026-12-21).
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.cursor import descriptor, grok_conversations
from remote_agents.adapters.agents.cursor.grok_conversations import GrokConversations
from remote_agents.adapters.agents.cursor.sessions import CursorSessionCatalogue
from remote_agents.domain.conversations import ConversationCataloguePage, ConversationReference
from remote_agents.domain.models import ProfileId, ProjectId

FIXTURES = Path(__file__).parents[4] / "fixtures" / "grok_migration" / "sessions"
MEASURED = Path(__file__).parents[5] / "docs" / "acceptance-2026-12-21-grok-session-list.md"
GROK = ProfileId("cursor-agent")
ALPHA, BETA = ProjectId("alpha"), ProjectId("beta")
PROJECTS = {ALPHA: Path("/srv/work/alpha"), BETA: Path("/srv/work/beta")}


def session(number: int) -> str:
    return f"0000000{number}-0000-4000-8000-00000000000{number}"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES, sessions_of(tmp_path))
    return tmp_path


def sessions_of(home: Path) -> Path:
    return home / ".grok" / "agent-host" / "sessions"


def catalogue(home: Path, *, grok: bool = True, projects=PROJECTS, **options):
    return CursorSessionCatalogue(
        GrokConversations(home, alias_is_grok=lambda: grok), projects, **options
    )


async def listed(
    source: CursorSessionCatalogue, project: ProjectId | None = ALPHA, *, page=1, page_size=10
) -> ConversationCataloguePage:
    return await source.list_conversations(
        profile_id=GROK, project_id=project, page=page, page_size=page_size
    )


async def ids(source: CursorSessionCatalogue, page: ConversationCataloguePage) -> list[str]:
    found = []
    for summary in page.conversations:
        resolved = await source.resolve_conversation(summary.reference)
        assert resolved is not None and resolved.summary == summary
        found.append(resolved.provider_conversation_id.value)
    return found


def add(home: Path, number: int, **overrides: object) -> Path:
    """Another finished session in alpha, newer than every fixture unless told otherwise."""
    record = json.loads((sessions_of(home) / session(1) / "meta.json").read_text("utf-8"))
    name = f"{number:08x}-0000-4000-8000-000000000000"
    record |= {"sessionId": name, "updatedAtMs": 1797500000000 + number} | overrides
    folder = sessions_of(home) / name
    folder.mkdir()
    (folder / "meta.json").write_text(json.dumps(record), encoding="utf-8")
    return folder / "meta.json"


async def test_finished_sessions_of_the_project_are_listed_newest_first(home: Path) -> None:
    source = catalogue(home)

    page = await listed(source)

    assert page.unavailable_reason is None
    assert await ids(source, page) == [session(2), session(1), session(7)]
    newest, oldest = page.conversations[0], page.conversations[-1]
    assert (newest.profile_id, newest.project_id) == (GROK, ALPHA)
    assert newest.description == "Write the release notes"
    assert newest.updated_at == datetime.fromtimestamp(1797300000, UTC)
    assert oldest.description is None


async def test_every_project_is_listed_when_none_is_named(home: Path) -> None:
    source = catalogue(home)

    page = await listed(source, None)

    assert await ids(source, page) == [session(2), session(3), session(1), session(7)]
    assert page.conversations[1].project_id == BETA


async def test_unfinished_archived_and_two_folder_sessions_are_not_listed(home: Path) -> None:
    source = catalogue(home)

    found = await ids(source, await listed(source, None))

    assert not {session(4), session(5), session(6)} & set(found)


@pytest.mark.parametrize("updated", [None, True, "1797500000000", -(10**30), 10**30, 1.5])
async def test_a_time_that_is_not_one_hides_only_its_own_record(
    home: Path, updated: object
) -> None:
    add(home, 32, updatedAtMs=updated)
    source = catalogue(home)

    assert await ids(source, await listed(source)) == [session(2), session(1), session(7)]


@pytest.mark.parametrize(
    "body",
    ["not json", "[]", "{" * 60_000, json.dumps({"pad": " " * 70_000})],
    ids=["text", "a list", "deep nesting", "oversized"],
)
async def test_a_malformed_or_oversized_record_is_skipped(home: Path, body: str) -> None:
    add(home, 32).write_text(body, encoding="utf-8")
    source = catalogue(home)

    assert await ids(source, await listed(source)) == [session(2), session(1), session(7)]


async def test_a_linked_record_or_session_folder_is_skipped(home: Path) -> None:
    linked_file, linked_folder = add(home, 32), add(home, 33)
    linked_file.rename(home / "elsewhere.json")
    linked_file.symlink_to(home / "elsewhere.json")
    linked_folder.parent.rename(home / "elsewhere")
    linked_folder.parent.symlink_to(home / "elsewhere")
    source = catalogue(home)

    assert await ids(source, await listed(source)) == [session(2), session(1), session(7)]


async def test_a_record_that_names_another_session_is_skipped(home: Path) -> None:
    add(home, 32, sessionId=session(1))
    source = catalogue(home)

    assert await ids(source, await listed(source)) == [session(2), session(1), session(7)]


async def test_a_worktree_session_is_filed_under_its_project_and_folder(home: Path) -> None:
    worktree = home / "alpha-topic"
    worktree.mkdir()
    add(home, 32, workspacePaths=[str(worktree)])

    async def worktrees(project: ProjectId) -> tuple[Path, ...]:
        return (worktree,) if project == ALPHA else ()

    source = catalogue(home, worktree_folders=worktrees)
    page = await listed(source)

    resolved = await source.resolve_conversation(page.conversations[0].reference)
    assert resolved is not None
    assert (resolved.summary.project_id, resolved.folder) == (ALPHA, worktree)
    assert resolved.project_root == PROJECTS[ALPHA].resolve()


async def test_the_list_is_paged_and_capped_at_the_newest_250(home: Path) -> None:
    for number in range(256, 256 + 260):
        add(home, number)
    source = catalogue(home)

    first = await listed(source, page=1, page_size=50)
    last = await listed(source, page=5, page_size=50)

    assert first.page_count == last.page_count == 5
    assert (await ids(source, first))[0] == f"{256 + 259:08x}-0000-4000-8000-000000000000"
    assert (await ids(source, last))[-1] == f"{256 + 10:08x}-0000-4000-8000-000000000000"
    with pytest.raises(ValueError):
        await listed(source, page=6, page_size=50)


_opened: list[str] | None = None


def _note_opens(event: str, arguments: tuple[object, ...]) -> None:
    if _opened is not None and event in ("open", "sqlite3.connect"):
        _opened.append(str(arguments[0]))


sys.addaudithook(_note_opens)  # cannot be removed; records only while a test asks


async def test_nothing_but_the_records_is_opened_and_nothing_is_written(home: Path) -> None:
    global _opened
    for folder in sessions_of(home).iterdir():
        if folder.is_dir():
            (folder / "session.sqlite").write_bytes(b"SQLite format 3\0")
    before = sorted(home.rglob("*"))
    source = catalogue(home)

    _opened = []
    try:
        page = await listed(source, None)
    finally:
        opened, _opened = _opened, None

    inside = [Path(name) for name in opened if name.startswith(str(home))]
    assert len(page.conversations) == 4 and inside
    assert {path.name for path in inside} == {"meta.json"}
    assert sorted(home.rglob("*")) == before


async def test_a_reference_never_listed_resolves_to_nothing(home: Path) -> None:
    source = catalogue(home)
    await listed(source)

    assert await source.resolve_conversation(ConversationReference("c-0123456789abcdef")) is None


async def test_a_home_where_grok_never_ran_has_an_empty_list(tmp_path: Path) -> None:
    page = await listed(catalogue(tmp_path))

    assert (page.conversations, page.unavailable_reason) == ((), None)


async def test_a_sessions_folder_that_cannot_be_read_is_a_failure_not_an_empty_list(
    tmp_path: Path,
) -> None:
    sessions_of(tmp_path).parent.mkdir(parents=True)
    sessions_of(tmp_path).write_text("a file", encoding="utf-8")

    assert (await listed(catalogue(tmp_path))).unavailable_reason == "catalogue_unavailable"


async def test_an_alias_that_is_not_grok_lists_nothing_and_offers_nothing(home: Path) -> None:
    """Another program under the alias would read the id as one of its own chats."""
    source = catalogue(home, grok=False)

    page = await listed(source)
    (capability,) = await source.resume_capabilities()

    # Not a failure: a project's history would otherwise say `grok did not answer` every time.
    assert (page.conversations, page.unavailable_reason) == ((), None)
    assert (capability.catalogue_available, capability.selected_resume_available) == (False, False)
    assert capability.reason == "catalogue_unavailable"


async def test_an_alias_that_could_not_say_what_it_is_did_not_answer(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No program answered `--version`, which is not the same as another program did."""
    monkeypatch.setattr(grok_conversations, "_locate", lambda _home: None)
    source = CursorSessionCatalogue(GrokConversations(home), PROJECTS)

    page = await listed(source)
    (capability,) = await source.resume_capabilities()

    assert (page.conversations, page.unavailable_reason) == ((), "catalogue_unavailable")
    assert capability.selected_resume_available is False


async def test_opening_a_second_project_leaves_the_first_ones_rows_resumable(home: Path) -> None:
    """The phone can hold two projects' histories at once, each with its buttons."""
    source = catalogue(home)
    first = await listed(source, ALPHA)
    await listed(source, BETA)

    assert len(await ids(source, first)) == len(first.conversations) > 0


async def test_a_session_that_left_the_list_is_no_longer_resumable(home: Path) -> None:
    source = catalogue(home)
    gone = (await listed(source)).conversations[0]
    shutil.rmtree(sessions_of(home))
    await listed(source)

    assert await source.resolve_conversation(gone.reference) is None


async def test_grok_s_sessions_are_offered_for_resume_as_the_live_measurement_found(
    home: Path,
) -> None:
    """The record of one real session, listed and then reopened, decides the flag (Task 1.2)."""
    (verdict,) = re.findall(r"^Verdict: (.+)$", MEASURED.read_text("utf-8"), re.MULTILINE)
    (capability,) = await catalogue(home).resume_capabilities()

    assert capability.profile_id == GROK
    assert capability.catalogue_available
    assert capability.selected_resume_available is (verdict == "resumes")
    assert capability.reason is None


async def test_another_agent_or_project_is_not_answered_for(home: Path) -> None:
    source = catalogue(home)

    other = await source.list_conversations(
        profile_id=ProfileId("claude"), project_id=ALPHA, page=1, page_size=10
    )
    assert other.unavailable_reason == "profile_not_supported"
    assert (await listed(source, ProjectId("gone"))).unavailable_reason == "project_not_available"
    with pytest.raises(ValueError):
        await listed(source, page=0)


async def test_the_descriptor_builds_the_catalogue_over_its_home_and_projects(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(GrokConversations, "alias_is_grok", lambda self: True)
    factory = descriptor(home=home).sessions
    assert factory is not None

    page = await listed(factory(PROJECTS))

    assert len(page.conversations) == 3
