"""A session's age reads in the unit a person would have used, on both surfaces.

`1440m ago` is a day, and nobody reads it as one. This is the test for the humanization —
and, as much, for the fact that there is now one implementation of it. Both surfaces carried
byte-identical copies before this task; the bot's had no test of its own, so a change to the
TUI's would have put the two out of agreement with nothing to say so.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.application.relative_time import age, age_short, span

_NOW = datetime.now(UTC)


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        (timedelta(0), "0s ago"),
        (timedelta(seconds=40), "40s ago"),
        (timedelta(seconds=59), "59s ago"),
        (timedelta(seconds=60), "1m ago"),
        (timedelta(minutes=5), "5m ago"),
        (timedelta(minutes=59), "59m ago"),
        (timedelta(hours=1), "1h ago"),
        (timedelta(hours=5), "5h ago"),
        (timedelta(hours=23, minutes=59), "23h ago"),
        (timedelta(hours=24), "1d ago"),
        (timedelta(days=3), "3d ago"),
        (timedelta(days=90), "90d ago"),
    ],
)
def test_each_span_renders_in_its_own_unit(elapsed: timedelta, expected: str) -> None:
    assert age(datetime.now(UTC) - elapsed) == expected


def test_the_units_do_not_compose() -> None:
    """`5h ago`, never `5h 12m ago`.

    Not a style rule. The compound form would satisfy a reader while defeating this task's
    own gate check, which greps for a bare `m ago` surviving into an hours-or-days age — so
    the check would pass on exactly the output it exists to catch.
    """
    rendered = age(datetime.now(UTC) - timedelta(hours=5, minutes=12))

    assert rendered == "5h ago"
    assert "m ago" not in rendered


def test_a_record_stamped_in_the_future_reads_as_new_rather_than_negative() -> None:
    """Two hosts, two clocks. `-3m ago` reads as a broken session; `0s ago` as a new one."""
    assert age(datetime.now(UTC) + timedelta(minutes=3)) == "0s ago"
    assert age_short(datetime.now(UTC) + timedelta(minutes=3)) == "0s"


@pytest.mark.parametrize(
    ("seconds", "expected"), [(0, "0s"), (1, "1s"), (40, "40s"), (59, "59s"), (60, "1m")]
)
def test_an_age_under_a_minute_reads_in_seconds(seconds: int, expected: str) -> None:
    """BL-149 item 1: an opened row read seconds ago says `read 40s ago`, not `0m ago`."""
    assert age_short(datetime.now(UTC) - timedelta(seconds=seconds)) == expected


@pytest.mark.parametrize(("seconds", "expected"), [(0, "0m"), (40, "0m"), (59, "0m"), (60, "1m")])
def test_a_span_that_is_not_an_age_keeps_minutes(seconds: int, expected: str) -> None:
    """A countdown is not an age: `span(40)` stays `0m` (red if the countdown changes)."""
    assert span(seconds) == expected


def test_both_surfaces_render_an_age_through_the_same_function() -> None:
    """The parity is structural — one function — rather than two files agreeing today.

    Asserted by identity, not by comparing two outputs: two implementations that happen to
    agree on the cases a test lists is exactly the state this task ended, and a
    same-output assertion would have passed throughout it.

    **The bot is no longer asserted directly, because it no longer calls `age` at all.** It
    used to, in `_session_row_label`, which was its only age-rendering site; that function
    moved to `application/session_views.py: session_row` when the two byte-identical row
    copies were merged, and the now-unused import went with it. This test failed on
    `telegram_service.age` at that moment — correctly, since a module-attribute pin outlives
    what it was pinning without saying so.

    So the chain is asserted where it now runs: the shared row builder uses the shared `age`,
    and the bot's row *is* that builder. The claim in the name is if anything stronger than
    before — the two surfaces no longer merely call one function, one of them has no
    age-rendering code left to diverge.

    The local surface's own pin went the same way: only its old conversation rows used it. A
    history row's age is `application/project_sessions.py`'s now, for both surfaces.
    """
    from remote_agents.adapters.telegram import service as telegram_service
    from remote_agents.application import project_sessions, session_views

    assert project_sessions.age_short is age_short
    assert session_views.age is age
    assert telegram_service.session_row is session_views.session_row


def test_neither_surface_kept_a_private_copy() -> None:
    """The old private `_age` is gone from both adapters, not merely unused."""
    from remote_agents.adapters.telegram import service as telegram_service
    from remote_agents.adapters.tui import model as tui_model

    assert not hasattr(telegram_service, "_age")
    assert not hasattr(tui_model, "_age")
