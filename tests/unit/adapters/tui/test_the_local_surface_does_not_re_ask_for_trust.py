"""The local surface never offers "Trust this project", and that is the intended behaviour.

The owner is already looking at the dialog. DEC-040 has the console exchange its left pane
with the agent's, so the Claude Code trust prompt is on screen on this surface and is
answered by typing into it. A row re-asking it would be duplication — and worse than
redundant, since it would put a second, differently-worded route to a security-relevant
answer beside the real one. On Telegram there is no pane, so the bot's twin path is not
duplication and stays. That asymmetry is DEC-047, which supersedes DEC-016's "both
surfaces" clause.

**This file used to say the opposite, and the story is the point.** It was written as
`test_trust_row_bl005.py`, to hold a *defect* in place: DEC-016's closing sentence was read
as requiring parity, so a surface not offering the row looked broken. Its own docstring
instructed the next reader to **delete this file** once somebody "fixed" BL-005. The owner's
reasoning — that a pane you are looking at needs no second question — had simply never been
written down, so four artifacts argued the other way for a day: DEC-016's clause, the
backlog entry, `_observed_trust`'s docstring, and this file.

So the assertions below are unchanged and their meaning is inverted. **Do not delete this
file.** It is not standing in the way of a repair; it is what stops one. A change that makes
these fail is adding a second answer path to a security question, and it needs DEC-047
superseded first.

**The code is now gone, not merely inert.** For a day this pinned a row that existed and could
never render, because `_observed_trust` returned `UNKNOWN` outright. The row, its dispatch arm,
`SessionDetailScreen.answer_trust` and `RemoteAgentsTui.answer_trust` were all deleted once
DEC-047 settled that they should not exist — describing dead code is not the same as removing
it. What is left for this file to assert is therefore stronger: not "the row is suppressed" but
"nothing here builds one". The assertions did not have to change to say it, which is the useful
property of having written them against the drawn rows rather than against the implementation.

The three assertions still earn their place together: the row is absent for a `claude`
session whose pane really is showing the dialog; the backend is never asked, so nothing is
reaching for a trust state behind the scenes; and the policy *would* offer the row for that
record, which is what stops the first two passing for an unrelated reason.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from backends import SessionUseCaseDouble, backend_for
from textual.widgets import OptionList

from remote_agents.domain.models import (
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.trust import TrustState

TRUST_ROW = "Trust this project"


def _awaiting_record() -> SessionRecord:
    """A `claude` session, RUNNING — the exact record `trust_available` says may be asked.

    RUNNING rather than a blocked-looking state on purpose: `_observed_trust` documents that
    a trust-blocked `claude-remote` launch lands RUNNING because its readiness marker is
    observed before the dialog renders. State is not evidence about the dialog; the pane is.
    """
    return SessionRecord(
        SessionId(UUID(int=1)),
        ProjectId("a" * 24),
        ProfileId("claude"),
        SessionDisplayIdentity("Demo", "Claude", "regular", 1),
        SessionState.RUNNING,
        datetime(2026, 8, 22, tzinfo=UTC),
    )


class _PaneIsAwaitingTrust(SessionUseCaseDouble):
    """A session use case that answers the trust question — and is never asked it."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.asked = 0

    async def refresh_readiness(self):
        return (self.record,)

    async def list_sessions(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def trust_state(self, _session_id) -> TrustState:
        self.asked += 1
        return TrustState.AWAITING


def _app(launcher: _PaneIsAwaitingTrust):
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    return RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=launcher,
                projects=object(),
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


async def _rendered_rows(launcher: _PaneIsAwaitingTrust) -> list[str]:
    app = _app(launcher)
    async with app.run_test() as pilot:
        await app.show_detail(str(launcher.record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        return [str(option.prompt) for option in choices.options]


async def test_the_trust_row_is_absent_even_when_the_pane_is_showing_the_dialog() -> None:
    """The defect itself, asserted on the rendered screen rather than on a predicate.

    Read off the drawn rows for the same reason the parity contract does: `detail_entries`
    would answer this question correctly if asked with `AWAITING`, and asking it directly
    would pass whether or not the surface ever obtains that value. What is broken is the
    obtaining, so what is asserted is the screen.
    """
    launcher = _PaneIsAwaitingTrust(_awaiting_record())

    rows = await _rendered_rows(launcher)

    # Absence proves nothing about a screen that drew nothing. A detail view broken for an
    # unrelated reason renders zero rows, and "Trust this project" is not among zero rows —
    # so without this the pin below would go green on a surface that had stopped working.
    assert rows, "the session detail rendered no rows at all; the assertion below is vacuous"
    assert TRUST_ROW not in rows, (
        "the local surface now offers Trust this project. DEC-047 says it should not: the "
        "owner is looking at the dialog in the console's own pane, and a second, "
        "differently-worded route to a security answer is not a feature. If this is "
        "intended, supersede DEC-047 first and re-read the bot's twin path in the same "
        "change -- do not delete this file to make it pass."
    )


async def test_the_surface_never_even_asks_the_backend() -> None:
    """Names *why* the row is missing, so a future repair is not aimed at the wrong half.

    There are two ways this row could stay dark: the surface asks and is told UNKNOWN, or
    the surface never asks. It is the second, and the difference decides where the fix goes.
    Without this, a reader seeing only the assertion above would reasonably conclude the
    pane read was returning the wrong answer, and go looking in the tmux adapter.
    """
    launcher = _PaneIsAwaitingTrust(_awaiting_record())

    await _rendered_rows(launcher)

    assert launcher.asked == 0, (
        "the surface now reaches the backend's trust_state. Nothing on this surface should "
        "need it: the pane is on screen (DEC-040) and the dialog is answered there. If a "
        "real need has appeared, it is a decision -- supersede DEC-047"
    )


async def test_the_row_is_not_missing_because_the_policy_refuses_it() -> None:
    """The third way it could be dark, ruled out: the policy really does allow this record.

    Keeps the two assertions above from passing for a reason that has nothing to do with
    the trust row — a `claude` record the policy had stopped answering for would make them
    both green while saying nothing.
    """
    from remote_agents.adapters.agents.registry import profile_trust_dialogs
    from remote_agents.application.session_actions import trust_available

    assert trust_available(_awaiting_record(), TrustState.AWAITING, profile_trust_dialogs()), (
        "the record this file pins is no longer one the policy would offer the row for, so "
        "the assertions above no longer say anything about the trust row"
    )


DECLINE_ROW = "Don't trust — close it"


def _untrusted_record() -> SessionRecord:
    """The same session, in the state a trust-blocked launch now lands in.

    The record above is RUNNING because that is what `trust_available` reads; this one is
    UNTRUSTED because that is what `decline_trust_available` reads. Two records, because the
    two affordances turn on different fields — and both must be absent here.
    """
    from dataclasses import replace

    return replace(_awaiting_record(), state=SessionState.UNTRUSTED)


async def test_neither_answer_is_offered_for_an_untrusted_session() -> None:
    """DEC-047 extended to the state that made the question visible in the first place.

    The trust row was the temptation when this file was written. The decline row is the new
    one, and it is the more dangerous of the two: it ends a session **without a confirmation
    step** (DEC-078), so putting it on this surface would place an unconfirmed kill one
    keypress from a resting cursor — which is precisely the shape DEC-052 and DEC-062 weighed
    and bounded for the row keys, and which DEC-078 was only ever granted on the bot, where a
    press is on a message naming one session.

    The owner is looking at the dialog: the console has exchanged the agent's pane into its
    left slot and answers go there. That is still the whole argument, and it now has a second
    beneficiary.
    """
    launcher = _PaneIsAwaitingTrust(_untrusted_record())

    rows = await _rendered_rows(launcher)

    assert rows, "the session detail rendered no rows at all; the assertions below are vacuous"
    assert TRUST_ROW not in rows
    assert DECLINE_ROW not in rows, (
        "the local surface now offers an unconfirmed end to a session. DEC-047 keeps the "
        "trust question off this surface entirely, and DEC-078 granted the unconfirmed "
        "ending on the bot alone, where the press is on a message naming exactly one "
        "session. Supersede both before changing this."
    )
    assert not any("trust" in row.lower() for row in rows), (
        "some row on this surface now says 'trust'; the word belongs to the state, not to "
        "an action offered here"
    )


async def test_refresh_on_the_page_sees_a_folder_trusted_in_the_pane() -> None:
    """Red if Refresh reads the record alone: the page then says `untrusted`, and refuses a stop
    for it, until the service's next pass."""

    from dataclasses import replace

    class TrustedInThePane(_PaneIsAwaitingTrust):
        trusted = False

        async def refresh_readiness(self):
            if self.trusted:
                self.record = replace(self.record, state=SessionState.RUNNING)
            return (self.record,)

    launcher = TrustedInThePane(_untrusted_record())
    app = _app(launcher)
    async with app.run_test() as pilot:
        await app.show_detail(str(launcher.record.session_id))
        await pilot.pause()
        said = app.screen._status_text()
        assert "waiting for you to trust" in said

        launcher.trusted = True
        await pilot.press("f5")
        await pilot.pause()
        said = app.screen._status_text()
        assert "waiting for you to trust" not in said and "The agent is running" in said


def test_the_decline_row_is_not_missing_because_the_policy_refuses_it() -> None:
    """The same guard the trust assertions have: rule out passing for an unrelated reason.

    `decline_trust_available` really does say yes for this record — the bot draws the row
    from it. So the absence above is this surface's decision and not the policy's.
    """
    from remote_agents.application.session_actions import decline_trust_available

    assert decline_trust_available(_untrusted_record()), (
        "the record this file pins is no longer one the policy would offer a decline for, "
        "so the assertion above no longer says anything"
    )
