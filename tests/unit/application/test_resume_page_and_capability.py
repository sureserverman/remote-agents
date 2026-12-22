"""One resume page size, and no frontend that reads the catalogue or its capabilities itself.

The page size was written three times: a constant in the local surface's old resume screen, a
second one nothing read, and a bare positional `10` in the bot's catalogue query. The filter on
which agents may be offered was written three times too, twice as an unnamed comprehension. So
these sweeps look for those shapes and not only for a definition.

**Named for its subject rather than for `application/resume_flow.py`**, which is the module
it covers: `tests/contract/adapters/telegram/test_resume_flow.py` already holds that basename,
and neither directory is a package, so pytest resolves both to the same module name and
refuses to collect the pair.
"""

from __future__ import annotations

import ast
import pathlib
import re

from remote_agents.application.resume_flow import (
    RESUME_PAGE_SIZE,
)

_ADAPTERS = pathlib.Path(__file__).resolve().parents[3] / "src" / "remote_agents" / "adapters"
_FRONTENDS = (_ADAPTERS / "telegram", _ADAPTERS / "tui")


def _frontend_sources() -> list[pathlib.Path]:
    """Every module of the two driver adapters, or a failure rather than an empty sweep."""
    for tree in _FRONTENDS:
        assert tree.is_dir(), f"{tree} must exist or these sweeps pass over nothing"
    return sorted(path for tree in _FRONTENDS for path in tree.rglob("*.py"))


# How large a page is -------------------------------------------------------------------------


def test_the_page_size_is_ten() -> None:
    """Pinned directly, because every other assertion here compares one surface to another.

    Both surfaces asking for the same page size is satisfied by both asking for the wrong
    one. This is the independent statement of the value, in the same spirit as
    `test_the_policy_is_what_both_surfaces_are_being_compared_against` in the resume-offer
    contract.
    """
    assert RESUME_PAGE_SIZE == 10


def test_the_page_size_is_a_page_the_query_will_accept() -> None:
    """`ConversationCatalogueQuery` rejects anything outside 1..50 in `__post_init__`.

    A shared constant that the shared query refuses would fail on both surfaces at once,
    which is the failure mode consolidating it introduces and the one worth a line.
    """
    assert 1 <= RESUME_PAGE_SIZE <= 50


def test_no_frontend_keeps_a_resume_page_size_of_its_own() -> None:
    """The name-shaped half of the sweep, and it found a third copy nobody was reading.

    `adapters/tui/app.py` carried `_RESUME_PAGE_SIZE = 10` that no line in that module used —
    left behind when the resume screens were extracted into `screens/resume.py`. Dead, so
    nothing could have gone wrong yet, and exactly the kind of copy that gets picked up and
    used the next time someone needs a page size in that file.
    """
    offenders = []
    for path in _frontend_sources():
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        for node in ast.walk(tree):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
                if isinstance(node, ast.AnnAssign)
                else []
            )
            for target in targets:
                if isinstance(target, ast.Name) and re.fullmatch(r"_?RESUME_PAGE_SIZE", target.id):
                    offenders.append(f"{path.relative_to(_ADAPTERS).as_posix()}:{node.lineno}")
    assert offenders == [], (
        "a frontend defined its own resume page size; there is one, in "
        f"application/resume_flow.py, and these are the copies of it: {offenders}"
    )


def test_no_frontend_reads_a_conversation_catalogue_itself() -> None:
    """The shape-shaped half: a re-introduced literal argument has no name to forbid.

    The bot's copy was `ConversationCatalogueQuery(page, 10, ...)`, a bare positional constant
    no sweep over identifiers can see. Both surfaces draw `application/project_sessions` now,
    so neither has a query to give a size to.
    """
    offenders = [
        path.relative_to(_ADAPTERS).as_posix()
        for path in _frontend_sources()
        if "ConversationCatalogueQuery" in path.read_text("utf-8")
    ]
    assert offenders == [], (
        "a frontend reads the conversation catalogue itself, which is how the two surfaces "
        f"came to page differently in the first place: {offenders}"
    )


# Which agents may be offered -----------------------------------------------------------------


def test_no_frontend_names_the_capability_flags_itself() -> None:
    """The anonymous-comprehension guard, and the reason this task needed one at all.

    Two of the three copies of this predicate were unnamed — `capability.catalogue_available
    and capability.selected_resume_available` inline inside a generator expression, once in
    two places on the local surface's old agent choice. A sweep
    forbidding a *definition* would have protected neither, which is precisely how Stage 2's
    guard came to cover two of the three things that stage merged.

    Scoped to the two frontend trees rather than all of `adapters/`, matching
    `test_no_frontend_decides_for_itself_which_sessions_are_listed`: a provider adapter
    building a `ProfileResumeCapability` has to name its fields, and a sweep that fails on
    the thing constructing the value is one somebody adds an exemption to and then stops
    trusting.
    """
    flags = ("catalogue_available", "selected_resume_available")
    offenders = {
        path.relative_to(_ADAPTERS).as_posix(): sorted(found)
        for path, found in (
            (path, {flag for flag in flags if flag in path.read_text("utf-8")})
            for path in _frontend_sources()
        )
        if found
    }
    assert offenders == {}, (
        "a frontend read the resume capability flags directly; a project's history asks every "
        "agent at once, in application/project_sessions.py"
    )
