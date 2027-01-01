"""Every action a surface renders is exactly the set `available_actions(state, provenance)` allows.

This is the test that catches a surface drifting from the shared policy. It is written
against the *rendered* buttons rather than the policy call, because a surface that asks the
policy and then adds or filters a button afterwards is precisely the defect the two former
Telegram copies were. Both surfaces are now pinned; see SURFACES below.

The limit of that claim is `_LABEL_TO_ACTION`. Comparing a rendered surface to a set of
action ids means decoding each label on screen back through `ACTION_LABELS`, and a row whose
label is not a known action label decodes to nothing — it is filtered out of the rendered
set before the comparison, so it cannot make the equality fail. What this test therefore
catches is a surface rendering the *wrong* action: a row that collides with a known action
label, in a state whose policy does not permit it, or a permitted row that is missing. What
it does not catch is a surface growing an extra row whose label collides with nothing —
another button, a menu entry, a heading — because such a row is invisible on both sides of
the assertion. That is a deliberate limit and not an oversight; see DEC-019, which declined
an allow-list of recognized rows on the grounds that it must be kept current and fails
noisily when it is not.

**This file carries a second contract the paragraphs above do not mention.**
`test_both_surfaces_offer_the_same_remote_control_directions` compares the Remote Control
direction rows across both surfaces, against `remote_control_directions`, and it fails
separately from everything described so far. Named here because a reader taking this
docstring as the file's inventory would not know that check lives in it — the understatement
predates the shared-use-cases sub-plan and survived its Task 2.4 re-read, and was found by
the Stage 2 gate's evaluator.

**Last answer is the bot's alone, on purpose.** The console draws a session's own pane beside its
list, so the answer is already on that screen; `test_only_the_bot_offers_the_last_answer` holds it.

**And a third, at the end of the file:** the Rollover now / Cancel rollover rows, compared
against `rollover_actions` over a real `RolloverBook`, plus what pressing each does -- one row
written or cancelled, nothing stopped, the same outcome words on both surfaces.

What this test does NOT check: whether the policy itself is right. Both sides of the
assertion derive from `available_actions`, so changing it moves them together and this file
stays green — verified by mutation, not assumed. The policy's own correctness is pinned by
the hardcoded table in `tests/unit/application/test_session_actions.py`, which is the only
place a state's classification is written down independently. Keep it that way: replacing
that table with a call to `available_actions` would leave the classification untested
everywhere.
"""

from __future__ import annotations

import html
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from backends import CODEX_HOST, SessionUseCaseDouble, backend_for, codex_host
from bot_screens import card_rows
from surfaces import surface_pairs
from textual.widgets import OptionList

from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.rollover_store import SQLiteRolloverStore
from remote_agents.adapters.telegram.service import build_private_bot, unmarked
from remote_agents.application.host_remote_control import (
    HOST_REMOTE_CONTROL_LABELS as _HOST_LABELS,
)
from remote_agents.application.host_remote_control import (
    host_remote_control_directions,
    pair_available,
)
from remote_agents.application.rollover_book import RolloverBook
from remote_agents.application.session_actions import (
    ACTION_LABELS,
    CANCEL_ROLLOVER,
    NOTE_ROLLOVER,
    ROLLOVER,
    ROLLOVER_ACTION_LABELS,
    ROLLOVER_UNAVAILABLE,
    available_actions,
    rollover_actions,
    rollover_outcome,
)
from remote_agents.domain.models import (
    OrphanProvenance,
    ProfileId,
    ProjectId,
    SessionDisplayIdentity,
    SessionId,
    SessionRecord,
    SessionState,
)
from remote_agents.domain.remote_control import (
    HostConnection,
    HostRemoteControlStatus,
    RemoteControlState,
)
from remote_agents.domain.rollover import RolloverState

# One decoder for both surfaces. This used to be a hand-written table mapping the bot's
# title-cased spellings back to action ids, which existed only because the two surfaces
# named the same buttons differently — the drift this file is meant to catch, sitting
# unremarked in its own fixtures. Both now render `ACTION_LABELS`, so decoding is its
# inverse and a surface inventing a label of its own falls out of the sets below.
_LABEL_TO_ACTION = {label: action for action, label in ACTION_LABELS.items()}


def _record(
    state: SessionState, orphan_provenance: OrphanProvenance | None = None
) -> SessionRecord:
    return SessionRecord(
        SessionId.new(),
        ProjectId("opaque-editor"),
        ProfileId("claude"),
        SessionDisplayIdentity("opaque-editor", "claude", "regular", 1),
        state,
        datetime.now(UTC),
        orphan_provenance=orphan_provenance,
    )


# A *situation*, not a state. DEC-020 split ORPHANED into two, and only one of them offers a
# destructive row -- so a parametrization over `SessionState` alone would leave the branch
# that carries a kill button compared on neither surface. That is exactly the divergence this
# file exists to catch, and it would have been invisible to it.
SITUATIONS: list[tuple[SessionState, OrphanProvenance | None]] = [
    *((state, None) for state in SessionState),
    (SessionState.ORPHANED, OrphanProvenance.AMBIGUOUS),
    (SessionState.ORPHANED, OrphanProvenance.ADOPTED),
]


class _Launcher(SessionUseCaseDouble):
    def __init__(self, record: SessionRecord) -> None:
        self.record = record

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def inspect(self, _query):
        return None


async def _telegram_rendered_actions(record: SessionRecord) -> set[str]:
    """The stop actions the bot's detail view actually puts on screen."""
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=_Launcher(record)))
    rows = await card_rows(boundary, record.session_id)
    # `unmarked` strips the bot's own mark (`⏹ Stop and close` → `Stop and close`): the mark is
    # this surface's presentation and the word behind it is what the policy pins.
    return {
        _LABEL_TO_ACTION[unmarked(button.text)]
        for row in rows
        for button in row
        if unmarked(button.text) in _LABEL_TO_ACTION
    }


async def _tui_rendered_actions(record: SessionRecord) -> set[str]:
    """The stop actions the local terminal's detail view actually puts on screen."""
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    class _Launcher(SessionUseCaseDouble):
        async def refresh_readiness(self):
            return (record,)

        async def list_sessions(self):
            return (record,)

        async def copy_attach(self, _session_id):
            return None

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_Launcher(),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        # Still the *rendered* rows, which is this file's whole premise (see the module
        # docstring). The widget changed from a list of mounted `Label`s to an `OptionList`,
        # so the read is `Option.prompt` off `.options` rather than a DOM query — but it is
        # the same question asked of the same artifact: what the detail view actually put on
        # screen. Reading `_detail_entries` or `available_actions` here instead would satisfy
        # every assertion below vacuously, for every state, while catching nothing.
        #
        # Read off `app.screen` rather than `app` since the surface gained a real screen
        # stack. That is a strengthening, not a workaround: `App.query_one` resolves against
        # the *bottom* of the stack, so with the detail pushed on top the old spelling would
        # have returned the project list's rows — every state would render zero actions and
        # the equality below would hold vacuously for the states whose policy set is empty.
        # `app.screen` is the position actually on screen, which is what this file asks about.
        choices = app.screen.query_one("#choices", OptionList)
        rows = [str(option.prompt) for option in choices.options]
    return {_LABEL_TO_ACTION[row] for row in rows if row in _LABEL_TO_ACTION}


# Both surfaces are pinned here. The parametrization is what makes adding a surface without
# pinning it to the policy impossible to do quietly.
SURFACES = surface_pairs(telegram=_telegram_rendered_actions, tui=_tui_rendered_actions)


@pytest.mark.parametrize("surface_name,render", SURFACES)
@pytest.mark.parametrize(("state", "provenance"), SITUATIONS)
async def test_surface_renders_exactly_the_policy_actions(
    surface_name: str, render, state: SessionState, provenance: OrphanProvenance | None
) -> None:
    rendered = await render(_record(state, provenance))
    assert rendered == set(available_actions(state, provenance)), (
        f"{surface_name} diverged from the policy at state {state.value} "
        f"with provenance {provenance}"
    )


@pytest.mark.parametrize("surface_name,render", SURFACES)
async def test_surface_adds_no_action_of_its_own(surface_name: str, render) -> None:
    for state in SessionState:
        rendered = await render(_record(state))
        assert rendered <= {"graceful", "cleanup", "force"}, surface_name


@pytest.mark.parametrize("surface_name,render", SURFACES)
async def test_the_policy_is_actually_exercised_by_this_test(surface_name: str, render) -> None:
    """Guards the parity assertion from passing vacuously on an all-empty render.

    Parametrized over both surfaces: a renderer that silently returned nothing would
    satisfy the equality above for every state whose policy set is empty.
    """
    rendered = await render(_record(SessionState.RUNNING))
    assert rendered, f"{surface_name}: a RUNNING session must render at least one action"


async def _telegram_remote_control(record: SessionRecord) -> list[str]:
    """The Remote Control rows the bot's detail view actually puts on screen."""
    from remote_agents.application.profiles import ProfileAvailability

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_Launcher(record)),
        profiles=(ProfileAvailability("claude", True, None),),
    )
    rows = await card_rows(boundary, record.session_id)
    return [
        unmarked(button.text) for row in rows for button in row if "Remote Control" in button.text
    ]


async def _terminal_remote_control(record: SessionRecord) -> list[str]:
    """The same rows on the local surface, read from its own entry table."""
    from remote_agents.adapters.tui.screens.sessions import remote_control_entries

    return [label for _key, label in remote_control_entries(record)]


@pytest.mark.parametrize(
    "observed",
    [None, RemoteControlState.ACTIVE, RemoteControlState.INACTIVE, RemoteControlState.UNKNOWN],
)
@pytest.mark.parametrize(
    ("surface", "rows"),
    [("telegram", _telegram_remote_control), ("terminal", _terminal_remote_control)],
)
async def test_both_surfaces_offer_the_same_remote_control_directions(
    observed, surface, rows
) -> None:
    """One button, the same one, on both surfaces — whatever this record last observed.

    This check used to be parametrized over the *answer* as well as the surface, because the
    stored observation picked the direction and the two surfaces had to pick it alike. They
    no longer pick: the pane is read when the owner presses, and the confirmation is what
    names a direction. So the surviving parity claim is narrower and stronger — one row,
    one wording, independent of a stored state that may be stale.
    """
    record = replace(_record(SessionState.RUNNING), remote_control_state=observed)

    assert await rows(record) == ["Remote Control"], f"{surface} disagrees for observed={observed}"


async def test_only_the_bot_offers_the_last_answer() -> None:
    """The console has no such row: the pane that shows the answer is beside it."""
    from remote_agents.adapters.tui import screens
    from remote_agents.application.last_answer import LAST_ANSWER_LABEL

    record = _record(SessionState.RUNNING)
    boundary = build_private_bot(7, 11, backend=backend_for(sessions=_Launcher(record)))
    rows = await card_rows(boundary, record.session_id)
    console = Path(screens.__file__).parents[1]

    assert LAST_ANSWER_LABEL in {unmarked(button.text) for row in rows for button in row}
    assert [
        str(path) for path in console.rglob("*.py") if "LAST_ANSWER_LABEL" in path.read_text()
    ] == []


# --- The host action -------------------------------------------------------------------
#
# A second `surface_pairs`, because the host toggle is a second vocabulary the two surfaces
# must render identically -- and it is a *different* one. Everything above is keyed by a
# `SessionRecord` and answers "what may this session be asked to do"; nothing here has a
# session at all. The pairing was written twice rather than generalised for the same reason
# `HostRemoteControlCommand` is a separate type: a record that is sometimes meaningful is a
# field every reader has to ask about.


async def _telegram_host_offer(status) -> tuple[frozenset[str], bool]:
    """What the bot puts on screen for this reading: directions offered, and pairing."""
    from backends import FakeHostRemoteControl

    from remote_agents.adapters.telegram.presenters import unpadded

    control = FakeHostRemoteControl(status.connection)
    bot = build_private_bot(7, 11, backend=backend_for(host_remote_controls=codex_host(control)))
    screen = await bot.settings.host_reply()
    labels = [unmarked(unpadded(button.text)) for row in screen.keyboard for button in row]
    words = frozenset(_HOST_LABELS.values())
    offered = frozenset(label for label in labels if label in words)
    return offered, any("Pair" in label for label in labels)


class _HostLauncher(SessionUseCaseDouble):
    """Just enough session use case for the dashboard to draw itself without complaining."""

    async def refresh_readiness(self) -> None:
        return None

    async def list_sessions(self):
        return ()


async def _tui_host_offer(status) -> tuple[frozenset[str], bool]:
    """What the terminal offers for this reading, observed by driving the real flow.

    **Deliberately not a question to the screen.** An accessor that returned the policy stood
    here once, and a surface that consulted it and then declined to act still reported the
    full set: an early `return` after the call passed every
    assertion in this file while the terminal offered nothing. A parity test that asks a
    surface what it would do, rather than watching what it does, cannot see the divergence it
    exists to catch.

    So this drives the Settings Codex row's press, `press_host_remote_control` -- the one
    terminal press that sets the host toggle; the dashboard's `h` key opens that row -- and
    reads what actually happens: one open direction acts on the press (DEC-169), so the daemon
    is asked for it; several open the chooser, whose rows are read; neither means none were
    offered.
    """
    import asyncio

    from backends import FakeHostRemoteControl
    from textual.widgets import OptionList as _OptionList

    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.adapters.tui.screens.confirm import HostRemoteControlDirectionModal
    from remote_agents.application.host_remote_control import HOST_REMOTE_CONTROL_LABELS
    from remote_agents.application.profiles import ProfileAvailability
    from remote_agents.domain.remote_control import RemoteControlState

    words = frozenset(HOST_REMOTE_CONTROL_LABELS.values())
    control = FakeHostRemoteControl(status.connection)
    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_HostLauncher(),
                projects=object(),
                refresh_catalogue=tuple,
                host_remote_controls=codex_host(control),
            ),
            profiles=(ProfileAvailability("codex", True),),
            attach_argv=lambda session_id: ("tmux",),
        )
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        dashboard = app.screen
        await app.show_settings()
        await pilot.pause()
        await app.workers.wait_for_complete()
        settings = app.screen

        asking = asyncio.create_task(settings.press_host_remote_control(ProfileId("codex")))
        offered: frozenset[str] = frozenset()
        try:
            for _ in range(60):
                await pilot.pause()
                screen = app.screen
                if isinstance(screen, HostRemoteControlDirectionModal):
                    options = screen.query_one("#choices", _OptionList)
                    offered = (
                        frozenset(
                            str(options.get_option_at_index(index).prompt)
                            for index in range(options.option_count)
                        )
                        & words
                    )
                    break
                acted = [
                    RemoteControlState(call.removeprefix("set_state:"))
                    for call in control.calls
                    if call.startswith("set_state:")
                ]
                if acted:
                    offered = frozenset(HOST_REMOTE_CONTROL_LABELS[d] for d in acted)
                    break
                if asking.done():
                    break
            if isinstance(app.screen, HostRemoteControlDirectionModal):
                await pilot.press("escape")
                await pilot.pause()
        finally:
            asking.cancel()
            await asyncio.gather(asking, return_exceptions=True)
        # The press may have changed the machine; pairing is asked of the reading under test.
        control.connection = status.connection
        # Pairing is the dashboard's key, so the probe returns there first.
        while app.screen is not dashboard:
            await app.pop_screen()
            await pilot.pause()

        pairing = asyncio.create_task(dashboard.confirm_host_pair())
        try:
            for _ in range(60):
                await pilot.pause()
                if control.calls.count("pair"):
                    break
            paired = control.calls.count("pair") > 0
            if paired:
                await pilot.press("escape")
                await pilot.pause()
        finally:
            pairing.cancel()
            await asyncio.gather(pairing, return_exceptions=True)

    return offered, paired


HOST_SURFACES = surface_pairs(telegram=_telegram_host_offer, tui=_tui_host_offer)


@pytest.mark.parametrize("surface_name,offer", HOST_SURFACES)
@pytest.mark.parametrize("connection", list(HostConnection), ids=lambda c: c.value)
async def test_both_surfaces_offer_exactly_the_host_policy_s_directions(
    surface_name: str, offer, connection: HostConnection
) -> None:
    """DEC-007 for the host action: one policy, one vocabulary, two renderers.

    Written over every `HostConnection` rather than over the interesting ones, because the
    readings that diverged in practice were the two nobody thought were interesting --
    `ERRORED` and `UNREACHABLE`, where the policy declines to say which way the host is set
    and therefore offers both.
    """
    status = HostRemoteControlStatus.observed(connection, server_name=None)
    expected = frozenset(
        _HOST_LABELS[direction] for direction in host_remote_control_directions(status)
    )
    offered, _ = await offer(status)
    assert offered == expected, f"{surface_name} disagrees with the policy on {connection}"


@pytest.mark.parametrize("surface_name,offer", HOST_SURFACES)
@pytest.mark.parametrize("connection", list(HostConnection), ids=lambda c: c.value)
async def test_both_surfaces_offer_pairing_under_the_same_predicate(
    surface_name: str, offer, connection: HostConnection
) -> None:
    status = HostRemoteControlStatus.observed(connection, server_name=None)
    _, pairing = await offer(status)
    assert pairing is pair_available(status, CODEX_HOST), (
        f"{surface_name} offers pairing where the policy does not, on {connection}"
    )


# --- Rollover now and Cancel rollover (DEC-007, DEC-046) --------------------------------
#
# A third vocabulary, and the first whose availability needs more than the record: the switch
# (`Backend.auto_rollover`) and the session's open rollover (`Backend.rollovers`). So every
# situation below is a real `RolloverBook` over a real store, and each surface is read off what
# it actually drew -- the bot's detail keyboard, the terminal's detail rows.

_ROLLABLE = frozenset({ProfileId("claude")})
_NOTE_ROLLABLE = frozenset({ProfileId("claude"), ProfileId("codex")})
_ROLLOVER_WORDS = {label: action for action, label in ROLLOVER_ACTION_LABELS.items()}
_HANDOFF = "h-0123456789abcdef0042"


class _Switch:
    """`ports.rollover_setting`, answering one fixed position."""

    def __init__(self, on: bool) -> None:
        self.on = on

    async def read(self) -> bool:
        return self.on

    async def write(self, value: bool) -> None:
        self.on = value


class _Stops(SessionUseCaseDouble):
    """A session use case that records every stop or launch anything asks of it."""

    def __init__(self, record: SessionRecord) -> None:
        self.record = record
        self.acted: list[str] = []

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def inspect(self, _query):
        return None

    async def copy_attach(self, _session_id):
        return None

    async def graceful_stop(self, *_args, **_kwargs):
        self.acted.append("graceful_stop")

    async def force_stop(self, *_args, **_kwargs):
        self.acted.append("force_stop")

    async def cleanup(self, *_args, **_kwargs):
        self.acted.append("cleanup")

    async def launch(self, *_args, **_kwargs):
        self.acted.append("launch")


def _rollover_record(state: SessionState, profile: str) -> SessionRecord:
    return replace(_record(state), profile_id=ProfileId(profile))


async def _book_with(
    tmp_path, record: SessionRecord, open_state: RolloverState | None
) -> tuple[RolloverBook, object]:
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteRolloverStore(connection)
    book = RolloverBook(store, rollable=_ROLLABLE, note_rollable=_NOTE_ROLLABLE)
    if open_state is RolloverState.REQUESTED:
        assert await book.request(
            record.session_id, project_id=record.project_id, profile_id=record.profile_id
        )
    elif open_state is RolloverState.HANDOFF_READY:
        assert await store.open_for_ready(
            record.session_id,
            _HANDOFF,
            project_id=record.project_id,
            profile_id=record.profile_id,
            plan=None,
            at=datetime.now(UTC),
        )
    return book, connection


def _rollover_backend(sessions, book, switch_on: bool):
    return backend_for(sessions=sessions, rollovers=book, auto_rollover=_Switch(switch_on))


async def _telegram_rollover_rows(record, book, switch_on) -> set[str]:
    boundary = build_private_bot(7, 11, backend=_rollover_backend(_Stops(record), book, switch_on))
    rows = await card_rows(boundary, record.session_id)
    return {
        _ROLLOVER_WORDS[unmarked(button.text)]
        for row in rows
        for button in row
        if unmarked(button.text) in _ROLLOVER_WORDS
    }


def _tui_app(sessions, book, switch_on: bool):
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    backend = _rollover_backend(sessions, book, switch_on)
    return RemoteAgentsTui(
        TuiContext(
            backend=replace(backend, projects=object(), refresh_catalogue=tuple),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )


async def _tui_rollover_rows(record, book, switch_on) -> set[str]:
    app = _tui_app(_Stops(record), book, switch_on)
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        choices = app.screen.query_one("#choices", OptionList)
        rows = [str(option.prompt) for option in choices.options]
    return {_ROLLOVER_WORDS[row] for row in rows if row in _ROLLOVER_WORDS}


ROLLOVER_SURFACES = surface_pairs(telegram=_telegram_rollover_rows, tui=_tui_rollover_rows)

ROLLOVER_SITUATIONS: list[tuple[SessionState, str, bool, RolloverState | None]] = [
    (SessionState.RUNNING, "claude", True, None),
    (SessionState.RUNNING, "claude", False, None),
    (SessionState.RUNNING, "claude", True, RolloverState.REQUESTED),
    (SessionState.RUNNING, "claude", False, RolloverState.REQUESTED),
    (SessionState.RUNNING, "claude", True, RolloverState.HANDOFF_READY),
    (SessionState.RUNNING, "codex", True, None),
    (SessionState.RUNNING, "codex", False, None),
    (SessionState.RUNNING, "opencode", True, None),
    (SessionState.RUNNING, "opencode", False, None),
    *((state, "claude", True, None) for state in SessionState if state is not SessionState.RUNNING),
    (SessionState.PRESERVED, "claude", True, RolloverState.REQUESTED),
]


@pytest.mark.parametrize("surface_name,render", ROLLOVER_SURFACES)
@pytest.mark.parametrize(("state", "profile", "switch_on", "open_state"), ROLLOVER_SITUATIONS)
async def test_both_surfaces_offer_exactly_the_policy_s_rollover_actions(
    tmp_path, surface_name, render, state, profile, switch_on, open_state
) -> None:
    record = _rollover_record(state, profile)
    book, connection = await _book_with(tmp_path, record, open_state)
    try:
        rendered = await render(record, book, switch_on)
    finally:
        connection.close()

    expected = rollover_actions(
        state,
        ProfileId(profile),
        _ROLLABLE,
        switch_on=switch_on,
        open_state=open_state,
        note_rollable=_NOTE_ROLLABLE,
    )
    assert rendered == set(expected), (
        f"{surface_name} diverged from the rollover policy at {state.value}/{profile}, "
        f"switch {'on' if switch_on else 'off'}, open {open_state}"
    )


@pytest.mark.parametrize("surface_name,render", ROLLOVER_SURFACES)
async def test_the_rollover_parity_is_not_vacuous(tmp_path, surface_name, render) -> None:
    """Both ends of the equality above come from the policy, so an all-empty render would pass
    every situation that offers nothing. These two offer something on every surface."""
    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _book_with(tmp_path, record, None)
    try:
        assert await render(record, book, True) == {ROLLOVER, NOTE_ROLLOVER}, surface_name
        assert await render(record, book, False) == {NOTE_ROLLOVER}, surface_name
        await book.request(
            record.session_id, project_id=record.project_id, profile_id=record.profile_id
        )
        assert await render(record, book, True) == {CANCEL_ROLLOVER}, surface_name
    finally:
        connection.close()


def _rollover_rows(connection) -> list[str]:
    return [state for (state,) in connection.execute("SELECT state FROM rollovers")]


async def _telegram_press(record, book, switch_on, action: str) -> tuple[str, list[str]]:
    """Press the drawn button (or, when it is not drawn, the press a stale one would make)."""
    sessions = _Stops(record)
    boundary = build_private_bot(7, 11, backend=_rollover_backend(sessions, book, switch_on))
    rows = await card_rows(boundary, record.session_id)
    label = ROLLOVER_ACTION_LABELS[action]
    tokens = [
        button.callback_data for row in rows for button in row if unmarked(button.text) == label
    ]
    callback = {
        ROLLOVER: "session.rollover",
        NOTE_ROLLOVER: "session.rollover.note",
        CANCEL_ROLLOVER: "session.rollover.cancel",
        "retry-rollover": "session.rollover.retry",
    }[action]
    token = (
        tokens[0] if tokens else boundary._callback(callback, str(record.session_id), mutation=True)
    )
    reply = await boundary._reply_for(callback, str(record.session_id), token=token)
    return html.unescape(str(reply["text"])), sessions.acted


async def _tui_press(record, book, switch_on, action: str) -> tuple[str, list[str]]:
    """Drive the detail the way the row key does: open it with the action to perform."""
    from tui_feedback import announcements

    sessions = _Stops(record)
    app = _tui_app(sessions, book, switch_on)
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id), action)
        for _ in range(60):
            await pilot.pause()
            said = announcements(app)
            if said:
                break
    return " ".join(said), sessions.acted


PRESS_SURFACES = surface_pairs(telegram=_telegram_press, tui=_tui_press)


@pytest.mark.parametrize("surface_name,press", PRESS_SURFACES)
async def test_rollover_now_writes_one_requested_row_and_stops_nothing(
    tmp_path, surface_name, press
) -> None:
    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _book_with(tmp_path, record, None)
    try:
        said, acted = await press(record, book, True, ROLLOVER)
        assert _rollover_rows(connection) == ["requested"], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(ROLLOVER, done=True) in said, (surface_name, said)

        said, acted = await press(record, book, True, ROLLOVER)
        assert _rollover_rows(connection) == ["requested"], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(ROLLOVER, done=False) in said, (surface_name, said)
    finally:
        connection.close()


@pytest.mark.parametrize("surface_name,press", PRESS_SURFACES)
async def test_cancel_rollover_cancels_the_one_request_and_stops_nothing(
    tmp_path, surface_name, press
) -> None:
    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _book_with(tmp_path, record, RolloverState.REQUESTED)
    try:
        said, acted = await press(record, book, True, CANCEL_ROLLOVER)
        assert _rollover_rows(connection) == ["cancelled"], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(CANCEL_ROLLOVER, done=True) in said, (surface_name, said)

        said, acted = await press(record, book, True, CANCEL_ROLLOVER)
        assert _rollover_rows(connection) == ["cancelled"], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(CANCEL_ROLLOVER, done=False) in said, (surface_name, said)
    finally:
        connection.close()


@pytest.mark.parametrize("surface_name,press", PRESS_SURFACES)
async def test_a_stale_rollover_now_with_the_switch_off_writes_nothing(
    tmp_path, surface_name, press
) -> None:
    """The press re-reads the policy at issue time (DEC-007): a button or key from before the
    switch went off asks for nothing."""
    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _book_with(tmp_path, record, None)
    try:
        said, acted = await press(record, book, False, ROLLOVER)
        assert _rollover_rows(connection) == [], surface_name
        assert acted == [], surface_name
        assert ROLLOVER_UNAVAILABLE in said, (surface_name, said)
    finally:
        connection.close()


@pytest.mark.parametrize("surface_name,press", PRESS_SURFACES)
@pytest.mark.parametrize("switch_on", [True, False])
async def test_rollover_with_a_note_writes_one_requested_note_row_and_stops_nothing(
    tmp_path, surface_name, press, switch_on
) -> None:
    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _book_with(tmp_path, record, None)
    try:
        said, acted = await press(record, book, switch_on, NOTE_ROLLOVER)
        rows = connection.execute("SELECT state, kind FROM rollovers").fetchall()
        assert rows == [("requested", "note")], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(NOTE_ROLLOVER, done=True) in said, (surface_name, said)

        said, acted = await press(record, book, switch_on, NOTE_ROLLOVER)
        rows = connection.execute("SELECT state, kind FROM rollovers").fetchall()
        assert rows == [("requested", "note")], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(NOTE_ROLLOVER, done=False) in said, (surface_name, said)
    finally:
        connection.close()


# --- A fourth contract: Interrupt, and only while a turn is verified running --------------
#
# Not part of the stop sets above, and deliberately not: an interrupt performs no state
# transition, so it is asked about beside the lifecycle table rather than inside it. What both
# surfaces must agree on is the *condition* -- `interrupt_offered`, fed from the provider's own
# answer to "is a turn running now" -- and the words. The label is its own constant rather than
# an `ACTION_LABELS` entry, so these two renderers read it directly instead of decoding it.

from remote_agents.application.session_actions import (  # noqa: E402
    INTERRUPT_ALL_LABEL,
    INTERRUPT_LABEL,
    interrupt_all_offered,
    interrupt_offered,
)


class _WorkingLauncher(SessionUseCaseDouble):
    """The detail's reads, with a provider that answers the turn question."""

    def __init__(
        self, record: SessionRecord, working: bool | None, family: bool | None = None
    ) -> None:
        self.record = record
        self.working_value = working
        self.family_value = family

    async def list_sessions(self):
        return (self.record,)

    async def refresh_readiness(self):
        return (self.record,)

    async def copy_attach(self, _session_id):
        return None

    async def working(self, _session_id):
        return self.working_value

    async def running_turn(self, _session_id):
        return datetime(2026, 12, 16, 12, 0, tzinfo=UTC) if self.working_value is True else None

    async def at_work(self, _session_id):
        return self.family_value

    async def family_at_work(self, _session_id):
        if self.family_value is True:
            return ("ses_family",)
        return () if self.family_value is False else None


async def _telegram_offers_interrupt(record: SessionRecord, working: bool | None) -> bool:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(sessions=_WorkingLauncher(record, working)),  # type: ignore[arg-type]
    )
    rows = await card_rows(boundary, record.session_id)
    return any(unmarked(button.text) == INTERRUPT_LABEL for row in rows for button in row)


async def _tui_offers_interrupt(record: SessionRecord, working: bool | None) -> bool:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_WorkingLauncher(record, working),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]
    return INTERRUPT_LABEL in rows


INTERRUPT_SURFACES = surface_pairs(telegram=_telegram_offers_interrupt, tui=_tui_offers_interrupt)


@pytest.mark.parametrize("surface_name,offers", INTERRUPT_SURFACES)
@pytest.mark.parametrize("working", [True, False, None])
@pytest.mark.parametrize("state", [SessionState.RUNNING, SessionState.PRESERVED])
async def test_both_surfaces_offer_interrupt_only_for_a_verified_running_turn(
    surface_name: str, offers, state: SessionState, working: bool | None
) -> None:
    record = _record(state)
    expected = interrupt_offered(
        state,
        working is True,
        None if working is not True else datetime(2026, 12, 16, 12, 0, tzinfo=UTC),
    )
    assert await offers(record, working) is expected, (
        f"{surface_name} offered Interrupt={not expected} at {state.value} "
        f"with a provider answering {working!r}"
    )


async def _telegram_offers_interrupt_all(
    record: SessionRecord, working: bool | None, family: bool | None
) -> tuple[bool, bool]:
    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            sessions=_WorkingLauncher(record, working, family)  # type: ignore[arg-type]
        ),
    )
    rows = await card_rows(boundary, record.session_id)
    labels = [unmarked(button.text) for row in rows for button in row]
    return INTERRUPT_LABEL in labels, INTERRUPT_ALL_LABEL in labels


async def _tui_offers_interrupt_all(
    record: SessionRecord, working: bool | None, family: bool | None
) -> tuple[bool, bool]:
    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=_WorkingLauncher(record, working, family),  # type: ignore[arg-type]
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        rows = [
            str(option.prompt) for option in app.screen.query_one("#choices", OptionList).options
        ]
    return INTERRUPT_LABEL in rows, INTERRUPT_ALL_LABEL in rows


INTERRUPT_ALL_SURFACES = surface_pairs(
    telegram=_telegram_offers_interrupt_all, tui=_tui_offers_interrupt_all
)


@pytest.mark.parametrize("surface_name,offers", INTERRUPT_ALL_SURFACES)
@pytest.mark.parametrize("working", [True, False, None])
@pytest.mark.parametrize("family", [True, False, None])
@pytest.mark.parametrize("state", [SessionState.RUNNING, SessionState.PRESERVED])
async def test_both_surfaces_offer_interrupt_all_exactly_while_the_family_works(
    surface_name: str, offers, state: SessionState, working: bool | None, family: bool | None
) -> None:
    record = _record(state)
    expected = interrupt_all_offered(state, family)
    plain, all_offered = await offers(record, working, family)
    assert all_offered is expected, (
        f"{surface_name} offered Interrupt all={not expected} at {state.value} "
        f"with family={family!r}"
    )
    assert plain is interrupt_offered(
        state,
        working is True,
        None if working is not True else datetime(2026, 12, 16, 12, 0, tzinfo=UTC),
    )
    if expected and not plain:
        assert all_offered, "Interrupt all must not be offered only beside Interrupt"


# --- R10: an owner's Stop on either surface cancels the open rollover first --------------


async def _stopping_service(tmp_path):
    """A real session service over a real store, its rollover book wired as composition wires
    it, a launched session, and its "Rollover now" request still open."""
    from fake_tmux import FakeTerminal

    from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
    from remote_agents.application.commands import LaunchCommand
    from remote_agents.application.services import SessionService

    connection = open_database(tmp_path / "sessions.sqlite3")
    claude = ProfileId("claude")
    book = RolloverBook(SQLiteRolloverStore(connection), rollable=frozenset({claude}))
    service = SessionService(SQLiteSessionStore(connection), FakeTerminal())
    record = (
        await service.launch(LaunchCommand(ProjectId("r10-parity"), claude, "r10-parity"))
    ).record
    assert await book.request(record.session_id, project_id=record.project_id, profile_id=claude)
    return connection, service, book, record


async def _telegram_stop(service, book, record) -> str:
    from remote_agents.application.project_catalog import CatalogProject

    boundary = build_private_bot(
        7,
        11,
        backend=backend_for(
            catalogue=(CatalogProject(str(record.project_id), "r10", "tests", "Registered"),),
            sessions=service,
            rollovers=book,
        ),
    )
    token = boundary.stops.offer(
        record.session_id, record.profile_id, record.state, None, "graceful", 7, 11
    )
    assert token is not None, "the bot offered no Stop, so nothing was exercised"
    boundary.callbacks.bind_pending(11, 100)
    reply = await boundary.sessions._stop_reply("graceful", token, 100)
    return html.unescape(str(reply["text"]))


async def _tui_stop(service, book, record) -> str:
    from tui_feedback import announcements

    from remote_agents.adapters.tui.app import RemoteAgentsTui
    from remote_agents.adapters.tui.context import TuiContext
    from remote_agents.application.profiles import ProfileAvailability

    app = RemoteAgentsTui(
        TuiContext(
            backend=backend_for(
                sessions=service,
                rollovers=book,
                projects=object(),  # type: ignore[arg-type]
                refresh_catalogue=tuple,
            ),
            profiles=(ProfileAvailability("claude", True),),
            attach_argv=lambda session_id: ("tmux", "attach-session", "-t", f"={session_id}"),
        )
    )
    async with app.run_test() as pilot:
        await app.show_detail(str(record.session_id))
        await pilot.pause()
        rows = app.screen.query_one("#choices", OptionList)
        assert "graceful" in [option.id for option in rows.options], "no Stop was offered"
        await app.screen.choose("graceful")
        said: list[str] = []
        for _ in range(40):
            await pilot.pause()
            said = announcements(app)
            if said:
                break
    return " ".join(said)


STOP_PRESSES = surface_pairs(telegram=_telegram_stop, tui=_tui_stop)


@pytest.mark.parametrize("surface_name,stop", STOP_PRESSES)
async def test_R10_an_owner_stop_cancels_the_open_rollover_on_both_surfaces(
    tmp_path, surface_name, stop
) -> None:
    connection, service, book, record = await _stopping_service(tmp_path)
    try:
        from remote_agents.application.stops import ROLLOVER_CANCELLED

        said = await stop(service, book, record)

        assert ROLLOVER_CANCELLED in said, (surface_name, said)
        assert _rollover_rows(connection) == ["cancelled"], surface_name
        (rollover_id,) = [row for (row,) in connection.execute("SELECT rollover_id FROM rollovers")]
        details = [
            event.detail for event in await SQLiteRolloverStore(connection).events(rollover_id)
        ]
        assert "owner stopped the session" in details, (surface_name, details)
        (after,) = [s for s in await service.list_sessions() if s.session_id == record.session_id]
        assert after.state is not SessionState.RUNNING, f"{surface_name}: the stop did not run"
    finally:
        connection.close()


# R11: Retry rollover on both surfaces -----------------------------------------------------


async def _failed_book(tmp_path, record: SessionRecord, *notes: str):
    from remote_agents.ports.rollover_store import HANDOFF_KEPT

    book, connection = await _book_with(tmp_path, record, None)
    store = book._store
    opened = await store.open_for_ready(
        record.session_id,
        _HANDOFF,
        project_id=record.project_id,
        profile_id=record.profile_id,
        plan=None,
        at=datetime.now(UTC),
    )
    failed = await store.advance(
        opened.id,
        RolloverState.FAILED,
        at=datetime.now(UTC),
        failure_code="predecessor-not-idle",
    )
    for note in (HANDOFF_KEPT, *notes):
        await store.note(failed.id, note, at=datetime.now(UTC))
    return book, connection


@pytest.mark.parametrize("surface_name,render", ROLLOVER_SURFACES)
@pytest.mark.parametrize("spent", [None, "accepted", "plan-missing"])
async def test_R11_both_surfaces_offer_retry_only_for_an_unspent_handoff(
    tmp_path, surface_name, render, spent
) -> None:
    from remote_agents.application.session_actions import RETRY_ROLLOVER
    from remote_agents.ports.rollover_store import HANDOFF_SPENT

    record = _rollover_record(SessionState.RUNNING, "claude")
    notes = () if spent is None else (HANDOFF_SPENT + spent,)
    book, connection = await _failed_book(tmp_path, record, *notes)
    try:
        rendered = await render(record, book, True)
    finally:
        connection.close()
    if spent is None:
        assert rendered == {RETRY_ROLLOVER, ROLLOVER, NOTE_ROLLOVER}, surface_name
    else:
        assert RETRY_ROLLOVER not in rendered, f"{surface_name} offered a spent handoff ({spent})"


@pytest.mark.parametrize("surface_name,press", PRESS_SURFACES)
async def test_R11_retry_reopens_the_one_failed_rollover_and_stops_nothing(
    tmp_path, surface_name, press
) -> None:
    from remote_agents.application.session_actions import RETRY_ROLLOVER

    record = _rollover_record(SessionState.RUNNING, "claude")
    book, connection = await _failed_book(tmp_path, record)
    try:
        said, acted = await press(record, book, True, RETRY_ROLLOVER)
        assert _rollover_rows(connection) == ["handoff_ready"], surface_name
        assert acted == [], f"{surface_name} acted on the session: {acted}"
        assert rollover_outcome(RETRY_ROLLOVER, done=True) in said, (surface_name, said)
    finally:
        connection.close()


# Task 3.2 (backlog-sweep): both surfaces offer Rollover now on a cursor-agent session by the
# program its pane runs, read through the one book, so the two can never disagree about it.


@pytest.mark.parametrize("surface_name,render", ROLLOVER_SURFACES)
@pytest.mark.parametrize(
    ("program", "offered"),
    [("grok", {ROLLOVER}), ("cursor", set()), (None, set())],
    ids=["grok", "legacy-cursor", "unverified"],
)
async def test_both_surfaces_offer_rollover_now_on_cursor_agent_by_its_program(
    tmp_path, surface_name, render, program, offered
) -> None:
    from remote_agents.adapters.agents.registry import profiles_that_roll_over
    from remote_agents.domain.cli_generation import CliGeneration

    record = replace(
        _rollover_record(SessionState.RUNNING, "cursor-agent"),
        cli_generation=None if program is None else CliGeneration(program),
    )
    connection = open_database(tmp_path / "sessions.sqlite3")
    book = RolloverBook(SQLiteRolloverStore(connection), rollable=profiles_that_roll_over())
    try:
        assert await render(record, book, True) == offered, surface_name
    finally:
        connection.close()


# Task 2.3 (backlog-sweep Sub-plan 7): both surfaces offer Rollover now on a Pi and an
# Antigravity session exactly when its profile is in the rollable set, read through the one book.


@pytest.mark.parametrize("surface_name,render", ROLLOVER_SURFACES)
@pytest.mark.parametrize("profile", ["pi", "agy"])
async def test_both_surfaces_offer_rollover_now_on_pi_and_antigravity_when_rollable(
    tmp_path, surface_name, render, profile: str
) -> None:
    from remote_agents.adapters.agents.registry import profiles_that_roll_over

    record = _rollover_record(SessionState.RUNNING, profile)
    connection = open_database(tmp_path / "sessions.sqlite3")
    store = SQLiteRolloverStore(connection)
    rollable = profiles_that_roll_over()
    assert ProfileId(profile) in rollable
    try:
        assert await render(record, RolloverBook(store, rollable=rollable), True) == {ROLLOVER}, (
            surface_name,
            profile,
        )
        assert await render(record, RolloverBook(store, rollable=frozenset()), True) == set(), (
            surface_name,
            profile,
        )
    finally:
        connection.close()
