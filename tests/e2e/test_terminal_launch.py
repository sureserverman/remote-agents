"""Dedicated-socket startup readiness outcomes using harmless fake agents."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from remote_agents.adapters.tmux import runtime
from remote_agents.adapters.tmux.gateway import TmuxGateway
from remote_agents.adapters.tmux.profiles import build_launch_profile
from remote_agents.adapters.tmux.runtime import AsyncTmuxRunner, LaunchProfile, TmuxTerminal
from remote_agents.domain.models import ProfileId, ProjectId, SessionId
from remote_agents.domain.profiles import ProfileDefinition
from remote_agents.ports.session_identity import SESSION_ID_VARIABLE

# Startup budgets are split by what the test asserts, because only one direction is
# load-sensitive. `_launch_profile` polls until its deadline and returns the moment the
# readiness marker appears, so a *generous* budget costs nothing when the agent does become
# ready -- and a tight one is a race the machine can lose under load (BL-017). A test
# asserting the agent never becomes ready is the opposite: the budget IS the wait, load can
# only make it give up later, and it cannot be made to wrongly pass. So:
#
#   STARTUP_BUDGET   -- the agent will reach READY; the budget is a safety net, not a subject
#   TIMEOUT_FIRES    -- the timeout firing is what the test asserts; must stay shorter than
#                       READY_DELAY below, by a margin no contention can close
#   NEVER_READY      -- nothing will ever satisfy readiness; the budget bounds giving up
#   READINESS_UNUSED -- the test never consults readiness at all (it asserts the written
#                       intent, which lands before the loop starts), so the budget only
#                       decides how long the test wastes before returning
STARTUP_BUDGET = 5.0
TIMEOUT_FIRES = 0.01
NEVER_READY = 0.05
READINESS_UNUSED = 0.05

# The fake agent's own two clocks, and they are load-sensitive in a way the budgets above
# are not, because a test racing *the agent* cannot be fixed by giving *the test* longer.
#
# READY_DELAY is the window in which "not ready yet" is true. It was 0.05s, and measured,
# that left about 37ms of margin: `confirm_ready` completes ~43ms after launch begins while
# READY lands at interpreter-startup + 50ms. Two tmux round-trips dilating under contention
# is all it takes to invert, and then a test asserting `not live` fails for a reason that has
# nothing to do with what it tests. Widened so the negative assertion has seconds of margin
# rather than milliseconds -- the assertion is about ordering, so the window must be big
# enough that no machine can reorder it.
#
# AGENT_LIFETIME is how long the agent stays alive after READY. It was 1s, which meant any
# test whose sequence outran a second watched its pane die underneath it: test_resilience's
# reconciliation expects three sessions still RUNNING and observed PRESERVED instead. Every
# test kills its own session in a `finally`, so a long life costs nothing and the short one
# was a deadline nobody declared.
READY_DELAY = 2.0
AGENT_LIFETIME = 30

# The pre-trust line `claude`'s profile actually lists as a blocker. Used verbatim so the
# fake agent is stopped on the same string the real profile table is keyed on rather than on
# a stand-in that could drift away from it.
BLOCKER = "Accessing workspace:"

# How long the marker-then-blocker agent waits between the two. Deliberately well under the
# settle the test configures, because what is being asserted is that the settle *outlasts*
# the gap -- a test whose gap could exceed its settle under load would be asserting the
# scheduler rather than the behaviour.
MARKER_TO_BLOCKER = 0.3
SETTLE_OUTLASTS_IT = 3.0

# Long enough that "the launch did not spend the budget" is a real assertion rather
# than a coincidence of a short one.
SLOW_BUDGET = 8.0

# How long `settle_ready` will wait for readiness, expressed as a multiple of the thing it
# is waiting for rather than as a literal -- because the first version of this was a literal
# 200 tries (a 2.0s sleep-only floor) sitting beside READY_DELAY = 2.0, i.e. a wait whose
# budget exactly equalled the delay it had to outlast. It passed only on the tmux round-trip
# time each iteration spends outside the sleep, measured at 130-620ms of real margin under
# 2-4x oversubscription. That is accidental headroom, and it is the same species of thin
# margin this whole change exists to remove -- reintroduced, three lines away, by the commit
# removing it. Deriving the bound is what stops the two drifting back together.
_SETTLE_INTERVAL = 0.01
_SETTLE_TRIES = int(READY_DELAY * 3 / _SETTLE_INTERVAL)  # 3x the delay, sleeps alone


@pytest.mark.parametrize(
    ("mode", "expected_live", "budget"),
    (
        ("ready", True, STARTUP_BUDGET),
        ("delayed", True, STARTUP_BUDGET),
        ("immediate_exit", False, NEVER_READY),
        ("invalid_intent", False, NEVER_READY),
    ),
)
async def test_terminal_launch_reports_real_readiness(
    tmp_path: Path, mode: str, expected_live: bool, budget: float
) -> None:
    terminal, gateway = make_terminal(tmp_path, timeout=budget, mode=mode)
    session_id = SessionId.new()
    try:
        if mode == "invalid_intent":
            terminal.invalidate_next_intent = True

        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )

        assert observation.live is expected_live
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_terminal_launch_times_out_without_claiming_readiness(tmp_path: Path) -> None:
    terminal, gateway = make_terminal(tmp_path, timeout=TIMEOUT_FIRES, mode="delayed")
    session_id = SessionId.new()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )

        assert observation.live is False
        assert observation.detail == "startup_timeout"
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_trust_blocked_launch_answers_at_once_rather_than_at_the_budget(
    tmp_path: Path,
) -> None:
    """The whole of ask 1: a blocked launch stops costing the owner the startup budget.

    The budget here is the generous one, so the assertion is not that the launch is fast --
    it is that the launch *returned before the budget could have expired*, which is only
    possible if the blocker was treated as an answer rather than as a reason to keep polling.
    """
    terminal, gateway = make_terminal(
        tmp_path, timeout=STARTUP_BUDGET, mode="blocked", blockers=(BLOCKER,)
    )
    session_id = SessionId.new()
    started = asyncio.get_running_loop().time()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )
        elapsed = asyncio.get_running_loop().time() - started

        assert observation.awaiting_trust
        assert observation.live
        assert elapsed < STARTUP_BUDGET / 2
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_marker_followed_by_a_dialog_inside_the_settle_is_not_ready(
    tmp_path: Path,
) -> None:
    """claude-remote prints its banner *before* the dialog, so the banner is not the answer.

    Without a settle, the first capture wins a race it should not be in: the marker is on
    screen, no blocker is yet, and the launch reports ready for an agent that is about to
    stop on a question. The settle is the window in which a later blocker can still correct
    the reading.
    """
    terminal, gateway = make_terminal(
        tmp_path,
        timeout=STARTUP_BUDGET,
        mode="marker_then_blocker",
        blockers=(BLOCKER,),
        trust_settle_seconds=SETTLE_OUTLASTS_IT,
    )
    session_id = SessionId.new()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )

        assert observation.awaiting_trust
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_settle_that_sees_no_dialog_still_reports_ready(tmp_path: Path) -> None:
    """The settle must cost a clean launch its correctness, not only its milliseconds."""
    terminal, gateway = make_terminal(
        tmp_path,
        timeout=STARTUP_BUDGET,
        mode="ready",
        blockers=(BLOCKER,),
        trust_settle_seconds=0.2,
    )
    session_id = SessionId.new()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )

        assert observation.live
        assert not observation.awaiting_trust
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_pane_that_dies_inside_the_settle_window_is_not_reported_ready(
    tmp_path: Path,
) -> None:
    """A reading taken before the pane died is not evidence about a pane that is dead now.

    The settle latches a ready observation and keeps polling. If the agent then exits inside
    the window, the latched reading is stale — and returning it reports READY for a launch
    that has already failed. The wider the settle, the wider that window.
    """
    terminal, gateway = make_terminal(
        tmp_path,
        timeout=STARTUP_BUDGET,
        mode="marker_then_exit",
        blockers=(BLOCKER,),
        trust_settle_seconds=SETTLE_OUTLASTS_IT,
    )
    session_id = SessionId.new()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )

        assert not observation.live
        assert observation.detail == "startup_timeout"
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_marker_that_scrolls_away_does_not_cost_the_whole_startup_budget(
    tmp_path: Path,
) -> None:
    """The settle must expire on the clock, not on the banner still being visible.

    An agent whose banner scrolls out of the viewport mid-settle is an ordinary agent, not a
    failing one. Checking the expiry only while the marker is on screen meant the loop ran to
    the startup deadline instead — the exact cost `_settle_launch` exists to remove,
    reintroduced inside it.
    """
    terminal, gateway = make_terminal(
        tmp_path,
        timeout=SLOW_BUDGET,
        mode="marker_then_scroll",
        trust_settle_seconds=0.2,
    )
    session_id = SessionId.new()
    started = asyncio.get_running_loop().time()
    try:
        observation = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake")
        )
        elapsed = asyncio.get_running_loop().time() - started

        assert observation.live
        assert elapsed < SLOW_BUDGET / 2
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_link_planted_at_the_intent_name_refuses_the_launch(tmp_path: Path) -> None:
    """O_NOFOLLOW refusing has to become an observation, not an exception out through the bot.

    The directory guard above this already answers `invalid_intent` for its own class of
    failure; the file open was the one site in this path that still refused by raising, and
    nothing between here and the Telegram handler would have caught it -- leaving the record
    STARTING for reconciliation to find and no launch behind it.
    """
    terminal, _ = make_terminal(tmp_path, timeout=NEVER_READY)
    session_id = SessionId.new()
    intents = tmp_path / "intents"
    intents.mkdir(mode=0o700, parents=True, exist_ok=True)
    (intents / f"{session_id}.json").symlink_to(tmp_path / "elsewhere.json")

    observation = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("fake"))

    assert observation.live is False
    assert observation.detail == "invalid_intent"
    # The link is what it was: refusing means this frame wrote nothing at all, here or at
    # the target the link named.
    assert (intents / f"{session_id}.json").is_symlink()
    assert not (tmp_path / "elsewhere.json").exists()


async def test_an_intent_is_owner_only_before_its_contents_are_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launch environment and argv must never exist in a file anyone else can read.

    `O_CREAT`'s mode applies only when it creates the file, so an intent left behind at a
    looser mode by an older build kept it -- which the code already knew and repaired with a
    `chmod`. The repair ran *after* the write, so the window it was closing was exactly the
    one in which the document was on disk. Observed at the descriptor, which is the only
    place the ordering is visible: by the time the file has been written it reads 0600 either
    way.
    """
    terminal, _ = make_terminal(tmp_path, timeout=NEVER_READY, mode="immediate_exit")
    session_id = SessionId.new()
    intents = tmp_path / "intents"
    intents.mkdir(mode=0o700, parents=True, exist_ok=True)
    stale = intents / f"{session_id}.json"
    stale.write_text("{}", encoding="utf-8")
    stale.chmod(0o644)

    seen: list[int] = []
    real_fdopen = os.fdopen

    def record_mode_at_open(descriptor: int, *args: object, **kwargs: object):
        seen.append(stat.S_IMODE(os.fstat(descriptor).st_mode))
        return real_fdopen(descriptor, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(runtime.os, "fdopen", record_mode_at_open)

    await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("fake"))

    assert seen == [0o600]
    assert stat.S_IMODE(stale.stat().st_mode) == 0o600


async def test_terminal_rechecks_a_timed_out_launch_before_recovering_it(tmp_path: Path) -> None:
    terminal, gateway = make_terminal(tmp_path, timeout=TIMEOUT_FIRES, mode="delayed")
    session_id = SessionId.new()
    try:
        launched = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("fake"))
        assert not launched.live
        assert not (await terminal.confirm_ready(session_id, ProfileId("fake"))).live

        # Waiting on the condition, not on a clock. This was `asyncio.sleep(0.06)` -- chosen
        # to be just past the fake agent's 0.05s delay -- which is the whole margin the test
        # had. Under load the agent needs longer than 60ms to print READY and the recheck
        # below saw `not_ready`: 7 failures in 12 runs of the e2e tree at 2x CPU
        # oversubscription. `confirm_ready` is single-shot, so the polling belongs here.
        #
        # This does weaken the test's temporal guarantee, and that is a deliberate trade
        # rather than a side effect of renaming a constant: it used to assert recovery
        # within ~60ms and now asserts it within the polling bound. What the test is for --
        # that a timed-out launch is rechecked rather than written off -- is unchanged, and
        # the old guarantee was not one the machine could actually keep.
        assert await settle_ready(terminal, session_id, ProfileId("fake"))
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_terminal_builds_a_profile_for_the_actual_generated_session(tmp_path: Path) -> None:
    agent = tmp_path / "fake_agent.py"
    # 30s, not 1s: every test here kills its own session, so the agent only has to
    # outlive the test body. At 1s a loaded run watched the pane die underneath it.
    agent.write_text("import time\nprint('READY', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    session_id = SessionId.new()
    created_for: list[SessionId] = []

    def profile_factory(
        received_session_id: SessionId, remote_control: bool, _server=None
    ) -> LaunchProfile:
        del remote_control
        created_for.append(received_session_id)
        return LaunchProfile(
            sys.executable,
            (sys.executable, str(agent), f"ra-{received_session_id}"),
            {"PATH": os.environ["PATH"]},
            "READY",
        )

    gateway = TmuxGateway(
        f"remote-agents-test-{uuid4().hex}",
        AsyncTmuxRunner(),
        intent_directory=tmp_path / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {},
        startup_timeout=STARTUP_BUDGET,
        profile_factories={ProfileId("fake"): profile_factory},
    )
    try:
        launched = await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("fake"))

        assert launched.live
        assert created_for == [session_id]
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_the_written_intent_carries_the_session_environment(tmp_path: Path) -> None:
    """The hook reads its session from the environment, and the intent is what sets it.

    The pane is started by re-executing the intent document, so a variable that reaches
    `LaunchProfile.environment` but not this file never reaches the agent at all.
    """
    session_id = SessionId.new()

    def profile_factory(
        received_session_id: SessionId, remote_control: bool, _server=None
    ) -> LaunchProfile:
        del remote_control
        return build_launch_profile(
            ProfileDefinition(
                ProfileId("claude"),
                "claude",
                ("claude",),
                ("--version",),
                ("/exit", "Enter"),
                ("claude", "--remote-control", "{managed_name}"),
            ),
            Path(sys.executable),
            received_session_id,
            {"PATH": os.environ["PATH"]},
        )

    gateway = TmuxGateway(
        f"remote-agents-test-{uuid4().hex}",
        AsyncTmuxRunner(),
        intent_directory=tmp_path / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {},
        startup_timeout=READINESS_UNUSED,
        profile_factories={ProfileId("claude"): profile_factory},
    )
    try:
        await terminal.launch(session_id, ProjectId("opaque-editor"), ProfileId("claude"))

        written = json.loads(
            (tmp_path / "intents" / f"{session_id}.json").read_text(encoding="utf-8")
        )
        assert written["environment"][SESSION_ID_VARIABLE] == str(session_id)
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def settle_ready(
    terminal: TmuxTerminal,
    session_id: SessionId,
    profile_id: ProfileId,
    *,
    tries: int = _SETTLE_TRIES,
) -> bool:
    """Poll `confirm_ready` until the pane reports live, or the tries run out.

    The counterpart to `settle()` in `test_tui_snapshots.py`, and it exists for the same
    reason: a single wall-clock wait encodes a guess about how long another process needs,
    and the guess is what the machine's load invalidates. `confirm_ready` is a single-shot
    check by design -- it answers "is it ready *now*" -- so a caller that wants "is it ready
    *yet*" has to do the polling, and doing it here keeps that out of every test.

    The bound is derived from READY_DELAY rather than written as a literal, because the two
    have to stay apart and a pair of independent constants is exactly how they would drift
    back together. See `_SETTLE_TRIES` for why equal values were a bug.
    """
    for _ in range(tries):
        if (await terminal.confirm_ready(session_id, profile_id)).live:
            return True
        await asyncio.sleep(_SETTLE_INTERVAL)
    return False


def make_terminal(
    tmp_path: Path,
    *,
    timeout: float,
    mode: str = "ready",
    blockers: tuple[str, ...] = (),
    trust_settle_seconds: float = 0.0,
) -> tuple[TmuxTerminal, TmuxGateway]:
    agent = tmp_path / "fake_agent.py"
    agent.write_text(
        "import sys, time\n"
        f"if sys.argv[1] == 'delayed': time.sleep({READY_DELAY})\n"
        "if sys.argv[1] == 'blocked':\n"
        f"    print({BLOCKER!r}, flush=True); time.sleep({AGENT_LIFETIME}); sys.exit()\n"
        "if sys.argv[1] == 'marker_then_exit':\n"
        f"    print('READY', flush=True); time.sleep({MARKER_TO_BLOCKER}); sys.exit()\n"
        "if sys.argv[1] == 'marker_then_scroll':\n"
        f"    print('READY', flush=True); time.sleep({MARKER_TO_BLOCKER})\n"
        "    [print('filler line %d' % n, flush=True) for n in range(200)]\n"
        f"    time.sleep({AGENT_LIFETIME}); sys.exit()\n"
        "if sys.argv[1] == 'marker_then_blocker':\n"
        f"    print('READY', flush=True); time.sleep({MARKER_TO_BLOCKER})\n"
        f"    print({BLOCKER!r}, flush=True); time.sleep({AGENT_LIFETIME}); sys.exit()\n"
        "if sys.argv[1] != 'immediate_exit': "
        f"print('READY', flush=True); time.sleep({AGENT_LIFETIME})\n",
        encoding="utf-8",
    )
    socket = f"remote-agents-test-{uuid4().hex}"
    gateway = TmuxGateway(socket, AsyncTmuxRunner(), intent_directory=tmp_path / "intents")
    profile = LaunchProfile(
        sys.executable,
        (sys.executable, str(agent), mode),
        {"PATH": os.environ["PATH"]},
        "READY",
        ("C-c",),
        blockers,
        trust_settle_seconds,
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {ProfileId("fake"): profile},
        startup_timeout=timeout,
    )
    return terminal, gateway


async def test_a_launch_asks_the_factory_for_the_remote_control_variant(tmp_path: Path) -> None:
    """The flag reaches the factory, and the argv it returns is what actually gets executed.

    Asserted through the written intent rather than through the factory's return value alone,
    because the intent document *is* the launch: the pane is started by re-executing it, so an
    argv that reaches `LaunchProfile` and not this file never reaches the agent.
    """
    agent = tmp_path / "fake_agent.py"
    agent.write_text("import time\nprint('READY', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    session_id = SessionId.new()
    asked: list[tuple[SessionId, bool]] = []

    def profile_factory(
        received_session_id: SessionId, remote_control: bool, _server=None
    ) -> LaunchProfile:
        asked.append((received_session_id, remote_control))
        argv = [sys.executable, str(agent), f"ra-{received_session_id}"]
        if remote_control:
            argv.insert(2, "--remote-control")
        return LaunchProfile(sys.executable, tuple(argv), {"PATH": os.environ["PATH"]}, "READY")

    gateway = TmuxGateway(
        f"remote-agents-test-{uuid4().hex}",
        AsyncTmuxRunner(),
        intent_directory=tmp_path / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {},
        startup_timeout=STARTUP_BUDGET,
        profile_factories={ProfileId("fake"): profile_factory},
    )
    try:
        launched = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake"), remote_control=True
        )

        assert launched.live
        assert asked == [(session_id, True)]
        document = json.loads(
            (tmp_path / "intents" / f"{session_id}.json").read_text(encoding="utf-8")
        )
        assert document["argv"] == [
            sys.executable,
            str(agent),
            "--remote-control",
            f"ra-{session_id}",
        ]
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_launch_that_asks_for_no_remote_control_says_so_to_the_factory(
    tmp_path: Path,
) -> None:
    """The default is the unconnected launch, and the factory is told which it is.

    `False` is not the absence of an answer -- it is the answer the Settings row's *off* and
    *Claude's default* both produce (acceptance section 8 part C: the flag overrides the
    settings file, so passing it would contradict a row the owner set).
    """
    agent = tmp_path / "fake_agent.py"
    agent.write_text("import time\nprint('READY', flush=True)\ntime.sleep(30)\n", encoding="utf-8")
    session_id = SessionId.new()
    asked: list[tuple[SessionId, bool]] = []

    def profile_factory(
        received_session_id: SessionId, remote_control: bool, _server=None
    ) -> LaunchProfile:
        asked.append((received_session_id, remote_control))
        return LaunchProfile(
            sys.executable,
            (sys.executable, str(agent), f"ra-{received_session_id}"),
            {"PATH": os.environ["PATH"]},
            "READY",
        )

    gateway = TmuxGateway(
        f"remote-agents-test-{uuid4().hex}",
        AsyncTmuxRunner(),
        intent_directory=tmp_path / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {},
        startup_timeout=STARTUP_BUDGET,
        profile_factories={ProfileId("fake"): profile_factory},
    )
    try:
        launched = await terminal.launch(
            session_id, ProjectId("opaque-editor"), ProfileId("fake"), remote_control=False
        )

        assert launched.live
        assert asked == [(session_id, False)]
    finally:
        try:
            await gateway.destroy(session_id)
        except RuntimeError:
            pass


async def test_a_remote_control_launch_refuses_a_prebuilt_profile_that_cannot_carry_the_flag(
    tmp_path: Path,
) -> None:
    """A static profile has one argv, so it cannot answer a request for the other one.

    Refused rather than quietly launched plain. Launching plain would report a live session
    the owner believes is connected -- the pane comes up, nothing is wrong to look at, and the
    flag it was asked for is simply gone. `invalid_intent` is the same answer this adapter
    already gives for a profile it cannot resolve at all.

    Production wires `profiles={}` and resolves everything through factories
    (`composition/tui.py:143-149`), so this path is reachable only where a test hands the
    terminal a prebuilt profile -- which is exactly where an unnoticed plain launch would be
    mistaken for the variant.
    """
    session_id = SessionId.new()
    gateway = TmuxGateway(
        f"remote-agents-test-{uuid4().hex}",
        AsyncTmuxRunner(),
        intent_directory=tmp_path / "intents",
    )
    terminal = TmuxTerminal(
        gateway,
        {ProjectId("opaque-editor"): tmp_path},
        {
            ProfileId("fake"): LaunchProfile(
                sys.executable, (sys.executable, "-c", "pass"), {}, "READY"
            )
        },
        startup_timeout=READINESS_UNUSED,
    )

    refused = await terminal.launch(
        session_id, ProjectId("opaque-editor"), ProfileId("fake"), remote_control=True
    )

    assert refused.live is False
    assert refused.detail == "invalid_intent"
